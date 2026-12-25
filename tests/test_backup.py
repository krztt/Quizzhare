import json
import sqlite3
import zipfile

import pytest

import database
from components import backup, backup_crypto
from file_handler import DocumentSection, Flashcard, ParsedDocument, save_reviewer


@pytest.fixture(autouse=True)
def fast_kdf(monkeypatch):
    monkeypatch.setattr(backup_crypto, "SCRYPT_N", 1024)


@pytest.fixture
def temp_db(tmp_path, monkeypatch):
    db_path = tmp_path / "local_reviewer.db"
    monkeypatch.setattr(database, "DB_PATH", db_path)
    database.initialize_database()
    return db_path


def _make_doc(title="Cells"):
    doc = ParsedDocument(
        title=title,
        file_type="REVX",
        sections=[DocumentSection("Cell Parts", ["The mitochondria makes ATP energy.", "The nucleus stores DNA."])],
    )
    doc.cards = [Flashcard(id="c1", front="Powerhouse?", back="Mitochondria", section_id=doc.sections[0].id)]
    return doc


def _seed(tmp_path, *, with_pdf=False):
    assets = tmp_path / "assets"
    for folder in ("reviewers", "quizzes", "imports", "exports"):
        (assets / folder).mkdir(parents=True, exist_ok=True)
    reviewer = assets / "reviewers" / "Cells.revx"
    doc = _make_doc()
    if with_pdf:
        pdf = tmp_path / "Cells-source.pdf"
        pdf.write_bytes(b"%PDF-1.4 source pdf bytes")
        doc.source_pdf = str(pdf)
    save_reviewer(doc, str(reviewer))
    quiz = assets / "quizzes" / "bioquiz.json"
    quiz.write_text(json.dumps({"title": "Bio Quiz", "questions": []}), encoding="utf-8")
    imported = assets / "imports" / "note.txt"
    imported.write_text("imported note", encoding="utf-8")
    export_pdf = assets / "exports" / "guide.pdf"
    export_pdf.write_bytes(b"%PDF-1.4 exported guide")
    course_id = database.add_course("Biology")
    reviewer_id = database.add_material(course_id, "Cells", "reviewer", str(reviewer))
    database.add_material(course_id, "Bio Quiz", "quiz", str(quiz))
    database.create_interleaved_session("course", [course_id], 7, [])
    return assets, reviewer_id, reviewer


def _rewrite_zip(backup_path, mutate):
    manifest = None
    payload = backup_crypto.decrypt_bytes(backup_path.read_bytes(), "secret123")
    with zipfile.ZipFile(__import__("io").BytesIO(payload)) as zf:
        entries = {name: zf.read(name) for name in zf.namelist()}
    entries = mutate(entries)
    out = __import__("io").BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    key_path = backup_path.parent / "crafted.qzb"
    key_path.write_bytes(backup_crypto.encrypt_bytes(out.getvalue(), "secret123"))
    return key_path


# ── Encryption envelope ────────────────────────────────────────────────────
def test_envelope_round_trip_and_failures():
    payload = b"study progress bytes" * 50
    blob = backup_crypto.encrypt_bytes(payload, "correct horse battery")
    assert blob[:4] == b"QZB2"
    assert payload not in blob
    assert backup_crypto.decrypt_bytes(blob, "correct horse battery") == payload

    with pytest.raises(backup_crypto.CryptoError) as missing:
        backup_crypto.decrypt_bytes(blob, "wrong passphrase")
    assert missing.value.code == "wrong_password"
    assert str(missing.value) == "Wrong passphrase or damaged backup file."

    with pytest.raises(backup_crypto.CryptoError) as not_backup:
        backup_crypto.decrypt_bytes(b"not a backup", "correct horse battery")
    assert not_backup.value.code == "not_backup"
    assert str(not_backup.value) == "This is not a Quizzhare encrypted backup file."

    tampered_cipher = bytearray(blob)
    tampered_cipher[-1] ^= 0xFF
    with pytest.raises(backup_crypto.CryptoError) as bad_cipher:
        backup_crypto.decrypt_bytes(bytes(tampered_cipher), "correct horse battery")
    assert bad_cipher.value.code == "wrong_password"
    assert str(bad_cipher.value) == str(missing.value)

    tampered_header = bytearray(blob)
    tampered_header[12] ^= 0x01
    with pytest.raises(backup_crypto.CryptoError) as bad_header:
        backup_crypto.decrypt_bytes(bytes(tampered_header), "correct horse battery")
    assert bad_header.value.code == "tampered"


def test_envelope_rejects_newer_version_and_large_payload(monkeypatch):
    header = json.dumps({"format_version": 99, "kdf": {}, "cipher": {}, "payload_length": 0}).encode("utf-8")
    fake = backup_crypto.MAGIC + len(header).to_bytes(4, "big") + header + b"\x00" * 16
    with pytest.raises(backup_crypto.CryptoError) as newer:
        backup_crypto.decrypt_bytes(fake, "passphrase123")
    assert newer.value.code == "unsupported_version"
    assert "newer format" in str(newer.value)

    with pytest.raises(backup_crypto.CryptoError) as empty:
        backup_crypto.encrypt_bytes(b"data", "")
    assert empty.value.code == "missing_password"
    assert str(empty.value) == "Enter the backup passphrase."

    monkeypatch.setattr(backup_crypto, "MAX_PAYLOAD_BYTES", 10)
    with pytest.raises(backup_crypto.CryptoError) as too_large:
        backup_crypto.encrypt_bytes(b"x" * 20, "passphrase123")
    assert too_large.value.code == "too_large"
    assert str(too_large.value) == "Backup is too large. Turn off Include source PDFs and try again."


def test_phase4_qzb1_backup_is_rejected_with_clear_message(tmp_path):
    legacy = b"QZB1" + b"\x00" * 200
    with pytest.raises(backup_crypto.CryptoError) as legacy_error:
        backup_crypto.decrypt_bytes(legacy, "secret123")
    assert legacy_error.value.code == "legacy_phase4"
    message = str(legacy_error.value)
    assert "old Phase 4 backup format" in message
    assert "cannot restore" in message
    assert "older Phase 4 version" in message

    legacy_file = tmp_path / "phase4_backup.qzb"
    legacy_file.write_bytes(legacy)
    with pytest.raises(backup.BackupError) as preview_error:
        backup.preview_backup(legacy_file, "secret123")
    assert preview_error.value.code == "legacy_phase4"
    assert str(preview_error.value) == message

    with pytest.raises(backup.BackupError) as restore_error:
        backup.restore_backup(legacy_file, "secret123")
    assert restore_error.value.code == "legacy_phase4"
    assert str(restore_error.value) == message


# ── Backup creation and manifest ────────────────────────────────────────────
def test_create_backup_writes_manifest_snapshot_and_checksums(temp_db, tmp_path):
    assets, _, _ = _seed(tmp_path, with_pdf=True)
    estimate_plain = backup.estimate_backup(assets_dir=assets, include_pdfs=False)
    estimate_pdfs = backup.estimate_backup(assets_dir=assets, include_pdfs=True)
    assert estimate_plain["includes_pdfs"] is False
    assert estimate_pdfs["uncompressed_bytes"] > estimate_plain["uncompressed_bytes"]
    assert estimate_pdfs["pdf_count"] == 1

    out = tmp_path / "backup.qzb"
    created = backup.create_backup(out, "secret123", assets_dir=assets, include_pdfs=False)
    assert created == out and out.read_bytes()[:4] == b"QZB2"

    payload = backup_crypto.decrypt_bytes(out.read_bytes(), "secret123")
    with zipfile.ZipFile(__import__("io").BytesIO(payload)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        names = set(zf.namelist())
    assert manifest["format_version"] == backup.FORMAT_VERSION
    assert manifest["db_schema_version"] == database.SCHEMA_VERSION
    assert manifest["includes_pdfs"] is False
    assert manifest["created_at"]
    assert manifest["counts"] == {"courses": 1, "materials": 2, "quizzes": 1, "interleaved_sessions": 1}
    assert "local_reviewer.db" in names
    assert "assets/reviewers/Cells.revx" in names
    assert "assets/quizzes/bioquiz.json" in names
    assert "assets/imports/note.txt" in names
    assert "assets/exports/guide.pdf" in names
    assert not any(name.endswith("Cells-source.pdf") for name in names)
    assert set(manifest["files"]) == names - {"manifest.json"}
    for name, digest in manifest["files"].items():
        assert isinstance(digest, str) and len(digest) == 64

    restored_snapshot = tmp_path / "snapshot.sqlite"
    with zipfile.ZipFile(__import__("io").BytesIO(payload)) as zf:
        restored_snapshot.write_bytes(zf.read("local_reviewer.db"))
    conn = sqlite3.connect(restored_snapshot)
    try:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM courses").fetchone()[0] == 1
    finally:
        conn.close()


def test_create_backup_with_pdfs_includes_source_pdf(temp_db, tmp_path):
    assets, _, _ = _seed(tmp_path, with_pdf=True)
    out = backup.create_backup(tmp_path / "with_pdfs.qzb", "secret123", assets_dir=assets, include_pdfs=True)
    payload = backup_crypto.decrypt_bytes(out.read_bytes(), "secret123")
    with zipfile.ZipFile(__import__("io").BytesIO(payload)) as zf:
        manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
        names = set(zf.namelist())
    assert manifest["includes_pdfs"] is True
    assert manifest["pdf_map"]
    for entry in manifest["pdf_map"]:
        assert entry["archive"] in names and entry["archive"].startswith("assets/")


# ── Preview and safe restore ────────────────────────────────────────────────
def test_preview_does_not_modify_local_data(temp_db, tmp_path):
    assets, _, _ = _seed(tmp_path)
    backup_path = backup.create_backup(tmp_path / "backup.qzb", "secret123", assets_dir=assets)
    database.add_course("Later course")
    info = backup.preview_backup(backup_path, "secret123")
    assert info["backup_counts"]["courses"] == 1
    assert info["current_counts"]["courses"] == 2
    assert "manifest" in info
    assert {row[1] for row in database.get_courses()} == {"Biology", "Later course"}

    with pytest.raises(backup.BackupError) as wrong:
        backup.preview_backup(backup_path, "wrong password")
    assert wrong.value.code == "wrong_password"
    assert str(wrong.value) == "Wrong passphrase or damaged backup file."


def test_restore_full_replace_with_assets(temp_db, tmp_path):
    assets, _, _ = _seed(tmp_path)
    backup_path = backup.create_backup(tmp_path / "backup.qzb", "secret123", assets_dir=assets)

    database.add_course("Later course")
    extra = assets / "reviewers" / "extra.revx"
    extra.write_text("extra", encoding="utf-8")
    (assets / "reviewers" / "Cells.revx").write_text("changed", encoding="utf-8")

    summary = backup.restore_backup(backup_path, "secret123", assets_dir=assets)
    assert summary["restored_files"] == 4
    assert {row[1] for row in database.get_courses()} == {"Biology"}
    assert not extra.exists()
    assert "Cell Parts" in (assets / "reviewers" / "Cells.revx").read_text(encoding="utf-8")
    assert summary["missing_pdfs"] == []
    assert not list(tmp_path.glob(".quizzhare-*"))


def test_restore_with_bundled_pdf_rewrites_paths(temp_db, tmp_path):
    assets, reviewer_id, reviewer = _seed(tmp_path, with_pdf=True)
    source_pdf = tmp_path / "Cells-source.pdf"
    backup_path = backup.create_backup(tmp_path / "with_pdfs.qzb", "secret123", assets_dir=assets, include_pdfs=True)
    source_pdf.unlink()

    restore_root = tmp_path / "other_device"
    restored_db = restore_root / "local_reviewer.db"
    restored_assets = restore_root / "assets"
    summary = backup.restore_backup(
        backup_path,
        "secret123",
        db_path=restored_db,
        assets_dir=restored_assets,
    )
    restored_pdf = restored_assets / "pdfs" / "Cells-source.pdf"
    assert restored_pdf.is_file()
    assert summary["missing_pdfs"] == []

    conn = sqlite3.connect(restored_db)
    try:
        rows = conn.execute("SELECT file_path FROM materials WHERE material_type = 'reviewer'").fetchall()
    finally:
        conn.close()
    restored_reviewer = restored_assets / "reviewers" / "Cells.revx"
    assert rows and rows[0][0] == str(restored_reviewer)
    payload = json.loads(restored_reviewer.read_text(encoding="utf-8"))
    assert (restored_reviewer.parent / payload["source_pdf"]).resolve() == restored_pdf.resolve()


def test_restore_without_bundled_pdf_reports_missing(temp_db, tmp_path):
    assets, _, _ = _seed(tmp_path, with_pdf=True)
    backup_path = backup.create_backup(tmp_path / "no_pdfs.qzb", "secret123", assets_dir=assets, include_pdfs=False)
    (tmp_path / "Cells-source.pdf").unlink()
    summary = backup.restore_backup(backup_path, "secret123", assets_dir=assets)
    assert "Cells" in summary["missing_pdfs"]


def test_restore_rejects_wrong_password_tamper_checksum_and_unsafe_paths(temp_db, tmp_path):
    assets, _, _ = _seed(tmp_path)
    backup_path = backup.create_backup(tmp_path / "backup.qzb", "secret123", assets_dir=assets)
    database.add_course("Current course")

    with pytest.raises(backup.BackupError) as wrong:
        backup.restore_backup(backup_path, "wrong password")
    assert wrong.value.code == "wrong_password"
    assert str(wrong.value) == "Wrong passphrase or damaged backup file."

    damaged = tmp_path / "damaged.qzb"
    data = bytearray(backup_path.read_bytes())
    data[-1] ^= 0xFF
    damaged.write_bytes(bytes(data))
    with pytest.raises(backup.BackupError):
        backup.restore_backup(damaged, "secret123")

    def break_checksum(entries):
        entries["assets/quizzes/bioquiz.json"] = b"changed quiz"
        return entries

    crafted = _rewrite_zip(backup_path, break_checksum)
    with pytest.raises(backup.BackupError) as checksum:
        backup.restore_backup(crafted, "secret123")
    assert checksum.value.code == "checksum"

    def add_slip(entries):
        entries["../escape.txt"] = b"evil"
        return entries

    slip = _rewrite_zip(backup_path, add_slip)
    with pytest.raises(backup.BackupError) as unsafe:
        backup.restore_backup(slip, "secret123")
    assert unsafe.value.code == "unsafe_path"
    assert not (tmp_path / "escape.txt").exists()

    def newer_manifest(entries):
        manifest = json.loads(entries["manifest.json"])
        manifest["format_version"] = 99
        entries["manifest.json"] = json.dumps(manifest).encode("utf-8")
        return entries

    newer = _rewrite_zip(backup_path, newer_manifest)
    with pytest.raises(backup.BackupError) as version_error:
        backup.restore_backup(newer, "secret123")
    assert version_error.value.code == "unsupported_version"
    assert "newer format" in str(version_error.value)
    assert {row[1] for row in database.get_courses()} == {"Biology", "Current course"}


def test_restore_removes_stale_wal_sidecars(temp_db, tmp_path):
    assets, _, _ = _seed(tmp_path)
    backup_path = backup.create_backup(tmp_path / "backup.qzb", "secret123", assets_dir=assets)
    target_db = tmp_path / "fresh" / "local_reviewer.db"
    target_db.parent.mkdir(parents=True, exist_ok=True)
    stale_wal = target_db.with_name(target_db.name + "-wal")
    stale_shm = target_db.with_name(target_db.name + "-shm")
    stale_wal.write_bytes(b"old wal")
    stale_shm.write_bytes(b"old shm")
    backup.restore_backup(
        backup_path,
        "secret123",
        db_path=target_db,
        assets_dir=tmp_path / "fresh_assets",
    )
    assert target_db.is_file()
    assert not stale_wal.exists() and not stale_shm.exists()


def test_restore_rolls_back_when_migration_fails(temp_db, tmp_path, monkeypatch):
    assets, _, _ = _seed(tmp_path)
    backup_path = backup.create_backup(tmp_path / "backup.qzb", "secret123", assets_dir=assets)

    database.add_course("Current course")
    before_reviewer = (assets / "reviewers" / "Cells.revx").read_text(encoding="utf-8")
    (assets / "reviewers" / "extra.revx").write_text("extra", encoding="utf-8")

    def fail_init():
        raise RuntimeError("migration boom")

    monkeypatch.setattr(database, "initialize_database", fail_init)
    with pytest.raises(backup.BackupError) as failed:
        backup.restore_backup(backup_path, "secret123", assets_dir=assets)
    assert failed.value.code == "restore_failed"
    assert "rolled back" in str(failed.value)
    assert {row[1] for row in database.get_courses()} == {"Biology", "Current course"}
    assert (assets / "reviewers" / "extra.revx").is_file()
    assert (assets / "reviewers" / "Cells.revx").read_text(encoding="utf-8") == before_reviewer


def test_create_requires_strong_passphrase_and_existing_database(temp_db, tmp_path):
    assets, _, _ = _seed(tmp_path)
    with pytest.raises(backup.BackupError) as weak:
        backup.create_backup(tmp_path / "x.qzb", "short", assets_dir=assets)
    assert weak.value.code == "weak_passphrase"
    assert str(weak.value) == "Use a passphrase with at least 8 characters."
    with pytest.raises(backup.BackupError) as missing:
        backup.create_backup(tmp_path / "x.qzb", "", assets_dir=assets)
    assert missing.value.code == "missing_password"
    assert str(missing.value) == "Enter the backup passphrase."
    with pytest.raises(backup.BackupError) as no_db:
        backup.create_backup(tmp_path / "x.qzb", "secret123", db_path=tmp_path / "missing.db", assets_dir=assets)
    assert no_db.value.code == "missing_file"
    with pytest.raises(backup.BackupError) as not_found:
        backup.restore_backup(tmp_path / "nope.qzb", "secret123")
    assert not_found.value.code == "missing_file"
