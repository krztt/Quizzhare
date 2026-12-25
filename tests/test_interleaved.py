from datetime import datetime, timezone

import pytest

import database
from components.interleaved import (
    build_interleaved_queue,
    card_srs_id_for_entry,
    collect_candidates,
)
from components.interleaved_session import InterleavedController, build_course_mixed_view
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
    monkeypatch.setattr(database, "DB_PATH", tmp_path / "local_reviewer.db")
    database.initialize_database()
    return database.DB_PATH


def _doc_two_sections(title: str = "Cells") -> ParsedDocument:
    doc = ParsedDocument(
        title=title,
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
    doc.sections[0].entries.append(HighlightEntry(
        line_id=doc.sections[0].line_ids[0],
        start=4,
        end=16,
        color="yellow",
        quote="mitochondria",
    ))
    doc.sections[1].entries.append(HighlightEntry(
        line_id=doc.sections[1].line_ids[0],
        color="green",
        quote="Mitosis makes two identical cells.",
    ))
    doc.cards = [
        Flashcard(id="c1", front="Powerhouse of the cell?", back="Mitochondria", section_id=doc.sections[0].id),
        Flashcard(id="c2", front="Makes gametes?", back="Meiosis", section_id=doc.sections[1].id),
    ]
    return doc


def _texts(control) -> list[str]:
    out: list[str] = []
    if isinstance(control, (list, tuple)):
        for item in control:
            out.extend(_texts(item))
        return out
    value = getattr(control, "value", None)
    if isinstance(value, str):
        out.append(value)
    content = getattr(control, "content", None)
    if isinstance(content, str):
        out.append(content)
    elif content is not None:
        out.extend(_texts(content))
    for child in getattr(control, "controls", None) or []:
        out.extend(_texts(child))
    return out


# ── Queue algorithm ─────────────────────────────────────────────────────────
def test_build_queue_declumps_prioritizes_and_caps_new():
    candidates = []

    def add(section, item_id, tier, sort_key=0.0, weakness=1.0):
        candidates.append({
            "material_id": 1,
            "section_id": section,
            "item_type": "flashcard",
            "item_id": item_id,
            "tier": tier,
            "sort_key": sort_key,
            "weakness": weakness,
        })

    for index in range(3):
        add("A", f"a-new-{index}", "new")
    for index in range(2):
        add("B", f"b-new-{index}", "new")
    add("B", "b-due", "due", sort_key=1.0)
    add("A", "a-due", "due", sort_key=2.0)
    add("A", "a-weak", "weak", sort_key=-2.0)
    add("B", "b-weak", "weak", sort_key=-1.0)

    queue = build_interleaved_queue(candidates, seed=7, new_limit=2)
    ids = [ref["item_id"] for ref in queue]
    assert ids[:2] == ["b-due", "a-due"]
    assert set(ids[2:4]) == {"a-weak", "b-weak"}
    assert len(ids) == 4 + 2  # new items capped at 2
    assert all(item_id.split("-")[0] in {"a", "b"} for item_id in ids)
    for left, right in zip(queue, queue[1:]):
        assert (left["material_id"], left["section_id"]) != (right["material_id"], right["section_id"])
    assert all(set(ref) == {"material_id", "section_id", "item_type", "item_id"} for ref in queue)
    assert build_interleaved_queue(candidates, seed=7, new_limit=2) == queue
    assert build_interleaved_queue([], seed=1) == []


def test_collect_candidates_marks_tiers_and_cloze_items():
    doc = _doc_two_sections()
    srs_map = {
        "c1": {"mastery": "Reviewing", "due_at": "2020-01-01T00:00:00+00:00", "lapses": 0},
        "c2": {"mastery": "Reviewing", "due_at": "2099-01-01T00:00:00+00:00", "lapses": 2},
    }
    weakness = {doc.sections[0].id: 0.4}
    candidates = collect_candidates(
        {1: doc},
        {1: srs_map},
        {1: weakness},
        now=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    by_id = {cand["item_id"]: cand for cand in candidates}
    assert by_id["c1"]["tier"] == "due"
    assert by_id["c2"]["tier"] == "weak"
    partial_key = card_srs_id_for_entry(doc.sections[0].entries[0].id)
    full_key = card_srs_id_for_entry(doc.sections[1].entries[0].id)
    assert by_id[partial_key]["tier"] == "new"
    assert by_id[partial_key]["item_type"] == "cloze"
    assert by_id[full_key]["item_type"] == "cloze"
    # Future, non-lapsed, strong-section cards are left out of the mixed queue.
    assert collect_candidates(
        {1: doc},
        {1: {"c1": {"mastery": "Mastered", "due_at": "2099-01-01T00:00:00+00:00", "lapses": 0}}},
        now=datetime(2026, 1, 1, tzinfo=timezone.utc),
    )
    assert "c1" not in {
        cand["item_id"] for cand in collect_candidates(
            {1: doc},
            {1: {"c1": {"mastery": "Mastered", "due_at": "2099-01-01T00:00:00+00:00", "lapses": 0}}},
            now=datetime(2026, 1, 1, tzinfo=timezone.utc),
        )
    }


# ── Database sessions and weakness ──────────────────────────────────────────
def test_interleaved_session_crud(temp_db):
    session_id = database.create_interleaved_session("course", [3, 1, 3], 42, [
        {"material_id": 1, "section_id": "s1", "item_type": "flashcard", "item_id": "c1"},
    ])
    saved = database.get_interleaved_session(session_id)
    assert saved["scope_type"] == "course"
    assert saved["scope_ids"] == [1, 3]
    assert saved["seed"] == 42
    assert saved["cursor"] == 0
    assert saved["queue"][0]["item_id"] == "c1"
    assert saved["stats"] == {"sections": {}, "missed": []}

    assert database.update_interleaved_session(
        session_id,
        cursor=1,
        stats={"sections": {"1:s1": {"material_id": 1, "section_id": "s1", "hits": 1, "misses": 0}}, "missed": []},
    )
    saved = database.get_interleaved_session(session_id)
    assert saved["cursor"] == 1
    assert saved["stats"]["sections"]["1:s1"]["hits"] == 1
    assert database.get_latest_interleaved_session("course", [1, 3])["id"] == session_id
    assert database.get_latest_interleaved_session("course", [2]) is None
    assert database.get_latest_interleaved_session("material", [1, 3]) is None
    assert database.delete_interleaved_session(session_id)
    assert database.get_interleaved_session(session_id) is None


def test_section_weakness_from_blurt_and_sq3r(temp_db):
    course_id = database.add_course("Bio")
    material_id = database.add_material(course_id, "Cells", "reviewer", "cells.revx")
    database.log_blurt_attempt(material_id, "s1", "text", matched_count=1, missing_count=3)
    database.log_blurt_attempt(material_id, "s2", "text", matched_count=4, missing_count=0)
    database.save_sq3r_state(material_id, "s1", last_score={"covered": ["a"], "missing": ["b", "c", "d"]})
    weakness = database.get_section_weakness(material_id)
    assert weakness["s1"] == pytest.approx(0.25)
    assert weakness["s2"] == pytest.approx(1.0)
    assert "s3" not in weakness


# ── Controller flow ─────────────────────────────────────────────────────────
def _ensure_materials(count: int) -> list[int]:
    course_id = database.add_course("Test Course")
    return [
        database.add_material(course_id, f"Reviewer {index + 1}", "reviewer", f"reviewer-{index + 1}.revx")
        for index in range(count)
    ]


def test_controller_hides_source_rates_into_fsrs_and_resumes(temp_db):
    _ensure_materials(1)
    docs = {1: _doc_two_sections()}
    controller = InterleavedController(DummyPage(), lambda: docs, scope_type="material")
    controller.start_session()
    assert controller.queue
    assert controller.session_id is not None
    assert all(set(ref) == {"material_id", "section_id", "item_type", "item_id"} for ref in controller.queue)

    controls = controller.build(PAPER_THEMES["paper"], 15, False, on_refresh=lambda: None)
    first = controller._current
    assert first is not None
    assert "Mixed Review" in _texts(controls)
    front_text = " | ".join(_texts(controls))
    assert first["section_heading"] not in front_text
    assert "CELL PARTS" not in front_text

    controller.show_hint = True
    hinted = " | ".join(_texts(controller.build(PAPER_THEMES["paper"], 15, False)))
    assert first["section_heading"] in hinted

    controller.revealed = True
    revealed = " | ".join(_texts(controller.build(PAPER_THEMES["paper"], 15, False)))
    assert first["section_heading"] in revealed
    assert "From " in revealed

    first_id = first["item_id"]
    controller.rate("again")
    assert controller.cursor == 1
    srs_row = database.get_card_srs_map(1).get(first_id)
    assert srs_row is not None
    assert srs_row["lapses"] == 1
    assert srs_row["mastery"] == "Learning"

    saved = database.get_interleaved_session(controller.session_id)
    assert saved["cursor"] == 1
    assert saved["stats"]["missed"][0]["item_id"] == first_id
    assert sum(entry["misses"] for entry in saved["stats"]["sections"].values()) == 1

    resumed = InterleavedController(DummyPage(), lambda: docs, scope_type="material")
    resumed.start_session()
    assert resumed.session_id == controller.session_id
    assert resumed.cursor == 1
    assert resumed.queue == controller.queue
    while resumed.cursor < len(resumed.queue):
        resumed.rate("good")
    end_texts = " | ".join(_texts(resumed.build(PAPER_THEMES["paper"], 15, False)))
    assert "Mixed session complete" in end_texts
    assert "Weakest" in end_texts


def test_controller_skips_deleted_items_and_requeues_missed(temp_db):
    _ensure_materials(1)
    docs = {1: _doc_two_sections()}
    controller = InterleavedController(DummyPage(), lambda: docs, scope_type="material")
    controller.start_session()
    first_ref = controller.queue[0]
    doc = docs[1]
    if first_ref["item_type"] == "flashcard" and not first_ref["item_id"].startswith("hlcard-"):
        doc.cards = [card for card in doc.cards if card.id != first_ref["item_id"]]
    else:
        entry_id = first_ref["item_id"].split("hlcard-", 1)[1]
        for section in doc.sections:
            section.entries = [entry for entry in section.entries if entry.id != entry_id]

    resumed = InterleavedController(DummyPage(), lambda: docs, scope_type="material")
    resumed.start_session()
    controls = resumed.build(PAPER_THEMES["paper"], 15, False)
    assert controls
    assert resumed.cursor == 1
    assert resumed._current is not None
    assert resumed._current["item_id"] != first_ref["item_id"]

    current_ref = dict(resumed.queue[resumed.cursor])
    resumed.rate("again")
    assert resumed.stats["missed"] == [current_ref]
    resumed.requeue_missed()
    assert resumed.queue == [current_ref]
    assert resumed.cursor == 0


def test_controller_single_section_fallback_and_drill(temp_db):
    doc = ParsedDocument(title="One Section", file_type="REVX", sections=[
        DocumentSection("Only Section", ["Alpha is the first letter.", "Beta is the second letter."]),
        DocumentSection("Empty Section", ["Nothing highlighted here."]),
    ])
    doc.sections[0].entries.append(HighlightEntry(
        line_id=doc.sections[0].line_ids[0], color="yellow", quote="Alpha is the first letter.",
    ))
    doc.cards = [
        Flashcard(id="solo", front="First letter?", back="Alpha", section_id=doc.sections[0].id),
    ]
    _ensure_materials(1)
    docs = {1: doc}
    switched: list[str] = []
    controller = InterleavedController(
        DummyPage(),
        lambda: docs,
        scope_type="material",
        on_switch_to_cards=lambda: switched.append("cards"),
        on_switch_to_cloze=lambda: switched.append("cloze"),
    )
    controller.start_session()
    texts = " | ".join(_texts(controller.build(PAPER_THEMES["paper"], 15, False)))
    assert "only one section" in texts
    assert len({(ref["material_id"], ref["section_id"]) for ref in controller.queue}) == 1

    controller.rate("again")
    controller.rate("good")
    end_texts = " | ".join(_texts(controller.build(PAPER_THEMES["paper"], 15, False)))
    assert "Weakest" in end_texts
    controller.drill_section(1, doc.sections[0].id)
    assert controller.cursor == 0
    assert controller.queue
    assert all(ref["section_id"] == doc.sections[0].id for ref in controller.queue)
    assert switched == []


def test_course_mixed_view_spans_reviewers(temp_db, tmp_path):
    course_id = database.add_course("Biology")
    reviewer_a = tmp_path / "cells.revx"
    reviewer_b = tmp_path / "genetics.revx"
    save_reviewer(_doc_two_sections("Cells"), str(reviewer_a))
    save_reviewer(_doc_two_sections("Genetics"), str(reviewer_b))
    material_a = database.add_material(course_id, "Cells", "reviewer", str(reviewer_a))
    material_b = database.add_material(course_id, "Genetics", "reviewer", str(reviewer_b))
    database.add_material(course_id, "Bio Quiz", "quiz", str(tmp_path / "quiz.json"))

    view = build_course_mixed_view(DummyPage(), course_id, "Biology")
    texts = " | ".join(_texts(view))
    assert "Mixed Review — Biology" in texts


def test_course_controller_scope_spans_materials(temp_db):
    docs = {1: _doc_two_sections("Cells"), 2: _doc_two_sections("Genetics")}
    controller = InterleavedController(DummyPage(), lambda: docs, scope_type="course", scope_ids=[9])
    controller.start_session()
    material_ids = {ref["material_id"] for ref in controller.queue}
    assert material_ids == {1, 2}
    first = controller.build(PAPER_THEMES["paper"], 15, False)
    assert first
    assert controller._current is not None
    controller.revealed = True
    revealed = " | ".join(_texts(controller.build(PAPER_THEMES["paper"], 15, False)))
    assert controller._current["document_title"] in revealed
