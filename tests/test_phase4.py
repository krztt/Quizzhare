from datetime import datetime, timezone
import json
from pathlib import Path
import zipfile

import pytest

import database
from components import backup_tools, peer_share, srs_engine
from components.study_modes import ClozeController, FlashcardsController
from file_handler import (
    DocumentSection,
    Flashcard,
    HighlightEntry,
    ParsedDocument,
    save_reviewer,
)
from theme import PAPER_THEMES


class DummyPage:
    width = 1000
    height = 720

    def update(self):
        pass

    def show_dialog(self, *_):
        pass

    def pop_dialog(self):
        pass


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    db_path = tmp_path / "local_reviewer.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    database.initialize_database()
    return db_path


@pytest.fixture(autouse=True)
def fast_kdf(monkeypatch):
    monkeypatch.setattr(backup_tools, "_PBKDF2_ITERATIONS", 500)


def _make_document() -> ParsedDocument:
    document = ParsedDocument(
        title="Cells",
        file_type="REVX",
        sections=[
            DocumentSection("Cell Parts", [
                "The mitochondria makes ATP energy.",
                "The nucleus stores DNA.",
            ]),
            DocumentSection("Cell Division", [
                "Mitosis makes two identical cells.",
                "Meiosis makes gametes.",
            ]),
        ],
    )
    document.sections[0].entries.append(HighlightEntry(
        line_id=document.sections[0].line_ids[0],
        start=4,
        end=16,
        color="yellow",
        quote="mitochondria",
    ))
    document.sections[1].entries.append(HighlightEntry(
        line_id=document.sections[1].line_ids[0],
        color="green",
        quote="Mitosis makes two identical cells.",
    ))
    document.cards = [
        Flashcard(id="c1", front="Powerhouse of the cell?", back="Mitochondria", section_id=document.sections[0].id),
        Flashcard(id="c2", front="Makes gametes?", back="Meiosis", section_id=document.sections[1].id),
        Flashcard(id="c3", front="Stores DNA?", back="Nucleus", section_id=document.sections[0].id),
        Flashcard(id="c4", front="Two identical cells?", back="Mitosis", section_id=document.sections[1].id),
    ]
    return document


def _seed_assets(tmp_path: Path) -> tuple[Path, Path, Path]:
    assets = tmp_path / "assets"
    reviewers = assets / "reviewers"
    quizzes = assets / "quizzes"
    exports = assets / "exports"
    for folder in (reviewers, quizzes, exports):
        folder.mkdir(parents=True, exist_ok=True)
    reviewer = reviewers / "Cells.revx"
    save_reviewer(_make_document(), str(reviewer))
    quiz = quizzes / "bioquiz.json"
    quiz.write_text(json.dumps({
        "title": "Bio Quiz",
        "questions": [{"type": "identification", "question": "Powerhouse?", "answer": "Mitochondria"}],
    }), encoding="utf-8")
    (exports / "guide.pdf").write_bytes(b"%PDF-1.4 test")
    return reviewer, quiz, exports


# ── Encrypted backups ───────────────────────────────────────────────────────
def test_encrypt_decrypt_round_trip_and_failures():
    payload = b"study progress bytes" * 50
    blob = backup_tools.encrypt_bytes(payload, "secret123")
    assert blob[:4] == b"QZB1"
    assert payload not in blob
    assert backup_tools.decrypt_bytes(blob, "secret123") == payload

    with pytest.raises(backup_tools.BackupError):
        backup_tools.encrypt_bytes(payload, "abc")
    with pytest.raises(backup_tools.BackupError):
        backup_tools.decrypt_bytes(blob, "wrongpass")
    with pytest.raises(backup_tools.BackupError):
        backup_tools.decrypt_bytes(b"not a backup", "secret123")
    tampered = bytearray(blob)
    tampered[-1] ^= 0xFF
    with pytest.raises(backup_tools.BackupError):
        backup_tools.decrypt_bytes(bytes(tampered), "secret123")


def test_backup_create_and_restore_round_trip(temp_db, tmp_path):
    course_id = database.add_course("Biology")
    reviewer, quiz, exports = _seed_assets(tmp_path)
    database.add_material(course_id, "Cells", "reviewer", str(reviewer))
    database.add_material(course_id, "Bio Quiz", "quiz", str(quiz))
    assets = tmp_path / "assets"

    backup_path = backup_tools.create_encrypted_backup(
        exports / "backup.qzb",
        "secret123",
        db_path=temp_db,
        assets_dir=assets,
        include_reviewers=True,
        include_exports=True,
    )
    assert backup_path.is_file()

    restore_root = tmp_path / "restore"
    summary = backup_tools.restore_encrypted_backup(
        backup_path,
        "secret123",
        db_path=restore_root / "restored.db",
        assets_dir=restore_root / "assets",
    )
    assert summary["restored_files"] == 3
    assert (restore_root / "assets" / "reviewers" / "Cells.revx").is_file()
    assert (restore_root / "assets" / "quizzes" / "bioquiz.json").is_file()
    assert (restore_root / "assets" / "exports" / "guide.pdf").read_bytes() == b"%PDF-1.4 test"

    original_db = database.DB_PATH
    database.DB_PATH = restore_root / "restored.db"
    try:
        titles = {row[2] for row in database.get_materials()}
        assert titles == {"Cells", "Bio Quiz"}
    finally:
        database.DB_PATH = original_db

    # Restoring over an existing database keeps a safety copy.
    second = backup_tools.restore_encrypted_backup(
        backup_path,
        "secret123",
        db_path=temp_db,
        assets_dir=assets,
    )
    assert second["restored_files"] == 3
    assert temp_db.with_name(temp_db.name + ".before-restore.bak").is_file()


def test_restore_rejects_wrong_password_and_damaged_file(temp_db, tmp_path):
    course_id = database.add_course("Biology")
    reviewer, quiz, exports = _seed_assets(tmp_path)
    database.add_material(course_id, "Cells", "reviewer", str(reviewer))

    backup_path = backup_tools.create_encrypted_backup(
        exports / "backup.qzb", "secret123", db_path=temp_db, assets_dir=tmp_path / "assets",
    )
    with pytest.raises(backup_tools.BackupError):
        backup_tools.restore_encrypted_backup(backup_path, "wrongpass")
    assert any(row[2] == "Cells" for row in database.get_materials())

    damaged = tmp_path / "damaged.qzb"
    data = bytearray(backup_path.read_bytes())
    data[-1] ^= 0xFF
    damaged.write_bytes(bytes(data))
    with pytest.raises(backup_tools.BackupError):
        backup_tools.restore_encrypted_backup(damaged, "secret123")


# ── Share files ─────────────────────────────────────────────────────────────
def test_share_export_import_and_duplicate_skip(temp_db, tmp_path):
    course_id = database.add_course("Biology")
    reviewer, quiz, _ = _seed_assets(tmp_path)
    share_path = tmp_path / "cells.qshare"
    peer_share.create_share_file(share_path, [
        {"title": "Cells", "material_type": "reviewer", "file_path": str(reviewer), "course_name": "Biology"},
        {"title": "Bio Quiz", "material_type": "quiz", "file_path": str(quiz), "course_name": "Biology"},
    ])

    listed = peer_share.inspect_share_file(share_path)
    assert [item["title"] for item in listed] == ["Cells", "Bio Quiz"]

    peer_root = tmp_path / "peer"
    peer_root.mkdir()
    peer_db = peer_root / "peer.db"
    original_db = database.DB_PATH
    database.DB_PATH = peer_db
    database.initialize_database()
    try:
        first = peer_share.import_share_file(
            share_path,
            reviewers_dir=peer_root / "reviewers",
            quizzes_dir=peer_root / "quizzes",
            imports_dir=peer_root / "imports",
        )
        assert len(first["imported"]) == 2
        assert not first["skipped"]
        rows = database.get_materials()
        assert {row[2] for row in rows} == {"Cells", "Bio Quiz"}
        assert all(row[1] == course_id for row in rows)
        for item in first["imported"]:
            assert Path(item["path"]).is_file()

        second = peer_share.import_share_file(
            share_path,
            reviewers_dir=peer_root / "reviewers",
            quizzes_dir=peer_root / "quizzes",
            imports_dir=peer_root / "imports",
        )
        assert not second["imported"]
        assert len(second["skipped"]) == 2
        assert len(database.get_materials()) == 2
    finally:
        database.DB_PATH = original_db


def test_share_import_rejects_bad_files_and_checksum_mismatch(temp_db, tmp_path):
    reviewer, _, _ = _seed_assets(tmp_path)
    share_path = tmp_path / "cells.qshare"
    peer_share.create_share_file(share_path, [
        {"title": "Cells", "material_type": "reviewer", "file_path": str(reviewer)},
    ])

    bad = tmp_path / "bad.qshare"
    bad.write_bytes(b"not a zip file")
    with pytest.raises(peer_share.ShareError):
        peer_share.import_share_file(bad)

    wrong_format = tmp_path / "wrong.qshare"
    with zipfile.ZipFile(wrong_format, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"format": "other", "version": 1, "items": []}))
    with pytest.raises(peer_share.ShareError):
        peer_share.import_share_file(wrong_format)

    # Replace the stored file but keep the old manifest hash.
    with zipfile.ZipFile(share_path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        primary = manifest["items"][0]["primary"]
        entries = [(info, zf.read(info.filename)) for info in zf.infolist()]
    tampered = tmp_path / "tampered.qshare"
    with zipfile.ZipFile(tampered, "w") as zf:
        for info, data in entries:
            zf.writestr(info, b"changed bytes" if info.filename == primary else data)
    summary = peer_share.import_share_file(
        tampered,
        reviewers_dir=tmp_path / "peer" / "reviewers",
        quizzes_dir=tmp_path / "peer" / "quizzes",
        imports_dir=tmp_path / "peer" / "imports",
    )
    assert not summary["imported"]
    assert any("checksum mismatch" in item for item in summary["skipped"])

    with pytest.raises(peer_share.ShareError):
        peer_share.create_share_file(tmp_path / "missing.qshare", [
            {"title": "Missing", "material_type": "reviewer", "file_path": str(tmp_path / "nope.revx")},
        ])


# ── Analytics snapshot ──────────────────────────────────────────────────────
def test_analytics_snapshot_counts_and_weak_areas(temp_db):
    course_id = database.add_course("Biology")
    doc = _make_document()
    sec_a, sec_b = doc.sections[0].id, doc.sections[1].id
    reviewer = temp_db.parent / "Cells.revx"
    save_reviewer(doc, str(reviewer))
    mid = database.add_material(course_id, "Cells", "reviewer", str(reviewer))
    quiz_path = temp_db.parent / "bioquiz.json"
    quiz_path.write_text(json.dumps({"title": "Bio Quiz", "questions": []}), encoding="utf-8")
    database.add_material(course_id, "Bio Quiz", "quiz", str(quiz_path))

    now_iso = datetime.now(timezone.utc).isoformat()
    database.upsert_card_srs(mid, "c1", {"interval_days": 30}, "2099-01-01T00:00:00+00:00", "Mastered", 3, 0, now_iso)
    database.upsert_card_srs(mid, "c2", {"interval_days": 1}, "2020-01-01T00:00:00+00:00", "Learning", 1, 2, now_iso)
    database.log_study_session(mid, "study", "25/5", 25, 5, now_iso)
    # Section A: weak recall (1 of 4 terms). Section B: strong recall (4 of 4 terms).
    database.log_blurt_attempt(mid, sec_a, "some text", "typed", ["nucleus", "energy", "ATP"], 1, 3, "2026-12-20T10:20:00+00:00")
    database.log_blurt_attempt(mid, sec_b, "some text", "typed", [], 4, 0, "2026-12-20T10:30:00+00:00")
    database.save_sq3r_state(
        mid, sec_a,
        step_status={"survey": "t", "question": "t", "read": "t", "recite": "t", "review": "t"},
        questions=[{"prompt": "q", "answer": "a"}],
    )
    database.save_sq3r_state(mid, sec_b, step_status={"survey": "t"})

    snapshot = database.get_analytics_snapshot(days=14)
    overall = snapshot["overall"]
    assert overall["courses"] == 1
    assert overall["materials"] == 2
    assert overall["cards_total"] == 2
    assert overall["cards_mastered"] == 1
    assert overall["cards_due"] == 1
    assert overall["sessions"] == 1
    assert overall["minutes"] == 25
    assert overall["blurt_attempts"] == 2
    assert overall["blurt_score"] == round(5 / 8 * 100)
    assert overall["sq3r_sections"] == 2
    assert overall["sq3r_completed"] == 1

    materials = snapshot["materials"]
    assert len(materials) == 1  # quizzes are counted in overall totals only
    mat = materials[0]
    assert mat["material_id"] == mid
    assert mat["course_name"] == "Biology"
    assert mat["cards"] == {"total": 2, "new": 0, "learning": 1, "reviewing": 0, "mastered": 1, "due": 1}
    assert mat["mastery_percent"] == 50
    assert mat["blurt_score"] == round(5 / 8 * 100)
    assert mat["sq3r_completed"] == 1
    assert mat["last_activity"] >= now_iso

    weak = snapshot["weak_sections"]
    assert [item["section_id"] for item in weak] == [sec_a, sec_b]
    assert weak[0]["score"] == 25
    assert weak[0]["missing"] == 3
    assert weak[1]["score"] == 100
    assert snapshot["weak_cards"][0]["card_id"] == "c2"
    assert snapshot["weak_cards"][0]["lapses"] == 2

    assert len(snapshot["activity"]) == 14
    assert sum(day["minutes"] for day in snapshot["activity"]) == 25
    assert sum(day["reviews"] for day in snapshot["activity"]) == 2


def test_analytics_snapshot_empty_database(temp_db):
    snapshot = database.get_analytics_snapshot()
    assert snapshot["overall"]["materials"] == 0
    assert snapshot["overall"]["cards_total"] == 0
    assert snapshot["overall"]["blurt_score"] is None
    assert snapshot["materials"] == []
    assert snapshot["weak_sections"] == []
    assert snapshot["weak_cards"] == []
    assert len(snapshot["activity"]) == 14
    assert all(day["minutes"] == 0 and day["reviews"] == 0 for day in snapshot["activity"])


# ── Cross-section interleaving ──────────────────────────────────────────────
def _cards(count_a: int, count_b: int, count_c: int = 0) -> list[Flashcard]:
    cards: list[Flashcard] = []
    for prefix, count in (("a", count_a), ("b", count_b), ("c", count_c)):
        for index in range(count):
            cards.append(Flashcard(
                id=f"{prefix}{index}",
                front=f"Front {prefix}{index}",
                back=f"Back {prefix}{index}",
                section_id=f"sec-{prefix}",
            ))
    return cards


def test_interleave_sections_round_robin_and_lossless():
    cards = _cards(3, 2, 1)
    result = srs_engine.interleave_sections(cards)
    assert len(result) == 6
    assert {card.id for card in result} == {card.id for card in cards}
    for left, right in zip(result, result[1:]):
        assert left.section_id != right.section_id
    assert srs_engine.interleave_sections([]) == []


def test_build_study_queue_cross_section_keeps_due_filters():
    cards = _cards(2, 2)
    srs_map = {
        "a0": {"mastery": "Reviewing", "due_at": "2020-01-01T00:00:00+00:00"},
        "b0": {"mastery": "Reviewing", "due_at": "2020-01-01T00:00:00+00:00"},
        "a1": {"mastery": "Mastered", "due_at": "2099-01-01T00:00:00+00:00"},
    }
    queue = srs_engine.build_study_queue(cards, srs_map, cross_section=True)
    assert {card.id for card in queue} == {"a0", "b0", "b1"}
    for left, right in zip(queue, queue[1:]):
        assert left.section_id != right.section_id

    crammed = srs_engine.build_study_queue(cards, srs_map, cram_all=True, cross_section=True)
    assert {card.id for card in crammed} == {"a0", "a1", "b0", "b1"}
    for left, right in zip(crammed, crammed[1:]):
        assert left.section_id != right.section_id


def test_flashcards_controller_mix_sections_rebuilds_queue():
    doc = _make_document()
    controller = FlashcardsController(DummyPage(), None)
    controller.include_highlights = False
    controller.mix_sections = True
    controller._rebuild_queue(doc)
    assert {card.id for card in controller.queue} == {"c1", "c2", "c3", "c4"}
    for left, right in zip(controller.queue, controller.queue[1:]):
        assert left.section_id != right.section_id

    controller.mix_sections = False
    controller._rebuild_queue(doc)
    assert len(controller.queue) == 4


def test_cloze_mix_sections_builds_prompts_from_all_sections():
    doc = _make_document()
    controller = ClozeController()
    plain = controller.build(
        doc.sections, PAPER_THEMES["paper"], 15, False,
        on_refresh=lambda: None,
        on_switch_study=lambda: None,
        on_status=lambda _: None,
    )
    assert len(plain) == 3  # toolbar + 2 section cards

    controller.mix_sections = True
    controller._mix_seed = 11
    mixed = controller.build(
        doc.sections, PAPER_THEMES["paper"], 15, False,
        on_refresh=lambda: None,
        on_switch_study=lambda: None,
        on_status=lambda _: None,
    )
    assert len(mixed) == 3  # toolbar + 2 mixed prompt cards (one per blank)
