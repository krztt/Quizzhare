from dataclasses import dataclass
from datetime import datetime
import asyncio
import inspect
import json
import logging
import os
from pathlib import Path
import subprocess
import sys

import flet as ft

import database
import theme as t
from components.accessibility import sr, sr_heading
from components.analytics_view import build_view as build_analytics_view
from components.backup import (
	BACKUP_EXT,
	MIN_PASSPHRASE_LENGTH,
	create_backup,
	estimate_backup,
	format_bytes,
	preview_backup,
	restore_backup,
)
from components.bluetooth_share import receive_via_bluetooth, send_via_bluetooth
from components.lan_share import ShareServer, download_share_file
from components.peer_share import (
	SHARE_EXT,
	create_share_file,
	import_share_file,
)
from components.pdf_viewer import (
	build_view as build_pdf_view,
	load_best_document,
	resolve_reviewer_path,
)
from components.interleaved_session import build_course_mixed_view
from components.study_modes import open_pdf_export_dialog
from file_handler import (
	DocumentSection,
	Flashcard,
	HighlightEntry,
	ParsedDocument,
	append_question_to_quiz,
	copy_into_storage,
	new_id,
	save_quiz,
	save_reviewer,
	unique_file_path,
)

ASSETS_DIR = Path(__file__).parent / "assets"
REVIEWERS_DIR = ASSETS_DIR / "reviewers"
EXPORTS_DIR = ASSETS_DIR / "exports"
QUIZZES_DIR = ASSETS_DIR / "quizzes"
IMPORTS_DIR = ASSETS_DIR / "imports"

ALLOWED_IMPORT_EXTENSIONS = ["pdf", "revx", "json", "qshare"]
DOC_EXTENSIONS = {".pdf", ".revx"}

REVIEWER_TEMPLATES: list[dict] = [
	{
		"id": "study",
		"label": "Study Notes",
		"badge": "Flexible",
		"description": "Clean multi-section reader with highlighting, inline notes, and edit mode.",
		"icon": ft.Icons.AUTO_STORIES,
	},
	{
		"id": "cornell",
		"label": "Cornell 3-Zone",
		"badge": "Cues + Summary",
		"description": "Left cue column, right notes zone, and bottom summary box.",
		"icon": ft.Icons.VIEW_COLUMN_OUTLINED,
	},
	{
		"id": "cloze",
		"label": "Cloze Active Recall",
		"badge": "Fill-in-the-Blank",
		"description": "Pre-seeded highlighted terms ready for reveal-and-grade blanks.",
		"icon": ft.Icons.PSYCHOLOGY_OUTLINED,
	},
	{
		"id": "cards",
		"label": "Flashcards (FSRS)",
		"badge": "Spaced Repetition",
		"description": "Opens straight into a flashcard deck with starter cards and SRS scheduling.",
		"icon": ft.Icons.STYLE_OUTLINED,
	},
]

_VALID_TEMPLATE_IDS = {item["id"] for item in REVIEWER_TEMPLATES}

_STUDY_TIPS: list[str] = [
	"Recall before you re-read. Try to say the answer first, then check your notes.",
	"Study in short blocks. A 25-minute focus block beats a long, tired session.",
	"Review due flashcards first. Spaced repetition works best when you keep the schedule.",
	"Explain a topic in your own words. If you get stuck, that is the part to review.",
	"Mix topics in one session. Mixed review makes it easier to tell ideas apart on the test.",
	"Highlight only key terms. Fewer highlights make stronger cloze blanks.",
	"Sleep helps memory. Review hard cards again the next day.",
]

logger = logging.getLogger(__name__)


# ── Data models & safe database adapters ───────────────────────────────────
@dataclass
class CourseItem:
	id: int
	name: str


@dataclass
class MaterialItem:
	id: int | None
	course_id: int | None
	title: str
	file_type: str
	file_path: str


def _ensure_dirs() -> None:
	for directory in (ASSETS_DIR, REVIEWERS_DIR, EXPORTS_DIR, QUIZZES_DIR, IMPORTS_DIR):
		directory.mkdir(parents=True, exist_ok=True)


def _open_in_file_manager(path: Path) -> bool:
	try:
		if sys.platform.startswith("win"):
			os.startfile(str(path))
		elif sys.platform == "darwin":
			subprocess.Popen(["open", str(path)])
		else:
			subprocess.Popen(["xdg-open", str(path)])
		return True
	except Exception:
		return False


def _normalize_course(row) -> CourseItem | None:
	if isinstance(row, dict):
		cid, name = row.get("id"), row.get("name") or row.get("title")
	elif isinstance(row, (tuple, list)) and len(row) >= 2:
		cid, name = row[0], row[1]
	else:
		return None
	if cid is None:
		return None
	return CourseItem(id=int(cid), name=str(name or f"Course {cid}"))


def _normalize_material(row) -> MaterialItem | None:
	if isinstance(row, dict):
		mid = row.get("id")
		cid = row.get("course_id")
		title = row.get("title") or row.get("name") or "Untitled"
		ftype = row.get("file_type") or row.get("type") or ""
		fpath = row.get("file_path") or row.get("path") or ""
	elif isinstance(row, (tuple, list)) and len(row) >= 5:
		mid, cid, title, ftype, fpath = row[0], row[1], row[2], row[3], row[4]
	else:
		return None
	return MaterialItem(
		id=int(mid) if mid is not None else None,
		course_id=int(cid) if cid is not None else None,
		title=str(title or "Untitled"),
		file_type=str(ftype or "").lower(),
		file_path=str(fpath or ""),
	)


def _is_quiz_material(item: MaterialItem) -> bool:
	return item.file_type == "quiz" or Path(item.file_path).suffix.lower() == ".json"


def _fetch_courses() -> list[CourseItem]:
	try:
		rows = database.get_courses() or []
	except Exception:
		rows = []
	return [c for c in (_normalize_course(r) for r in rows) if c is not None]


def _fetch_materials(course_id: int | None = None, on_error=None) -> list[MaterialItem]:
	items: list[MaterialItem] = []
	get_mats = getattr(database, "get_materials", None)
	if callable(get_mats):
		try:
			try:
				params = inspect.signature(get_mats).parameters
				if course_id is not None and len(params) >= 1:
					raw = get_mats(course_id) or []
				elif len(params) >= 1 and any(p.default is inspect.Parameter.empty for p in params.values()):
					raw = get_mats(None) or []
				else:
					raw = get_mats() or []
			except TypeError:
				raw = get_mats() or []
		except Exception as error:
			logger.exception("Could not fetch materials from the database")
			if on_error:
				on_error(f"Could not load materials: {error}")
			return []
		items = [m for m in (_normalize_material(r) for r in raw) if m is not None]
	else:
		# Fallback if database.py only exposes type-specific getters
		for getter_name in ("get_reviewers", "get_quizzes"):
			getter = getattr(database, getter_name, None)
			if callable(getter):
				try:
					raw = getter() or []
				except Exception:
					raw = []
				items.extend(m for m in (_normalize_material(r) for r in raw) if m is not None)

	# Deduplicate and filter by course if requested
	seen: set[tuple[int | None, str]] = set()
	deduped: list[MaterialItem] = []
	for item in items:
		if course_id is not None and item.course_id != course_id:
			continue
		key = (item.id, item.file_path)
		if key in seen:
			continue
		seen.add(key)
		deduped.append(item)
	return deduped


def _insert_material(course_id: int | None, title: str, file_type: str, file_path: str) -> int | None:
	result = database.add_material(course_id, title, file_type, file_path)
	if isinstance(result, int):
		return result
	# Look up inserted ID if add_material returns None
	target = str(Path(file_path))
	matches = [m for m in _fetch_materials() if m.file_path == target or m.file_path == file_path]
	if matches:
		valid_ids = [m.id for m in matches if m.id is not None]
		if valid_ids:
			return max(valid_ids)
	return None


def _can_delete_material() -> bool:
	return callable(getattr(database, "delete_material", None))


def _can_delete_course() -> bool:
	return callable(getattr(database, "delete_course", None))


def _safe_progress(material_id: int | None) -> dict:
	if material_id is None:
		return {}
	getter = getattr(database, "get_material_progress", None)
	if not callable(getter):
		return {}
	try:
		return getter(material_id) or {}
	except Exception:
		return {}


def _detect_file_type(path: Path) -> str:
	ext = path.suffix.lower()
	if ext == ".json":
		return "quiz"
	if ext == ".pdf":
		return "pdf"
	return "reviewer"


def _file_badge_label(item: MaterialItem) -> tuple[str, str]:
	if _is_quiz_material(item):
		return "QUIZ", t.SUCCESS
	ext = Path(item.file_path).suffix.lower()
	if ext == ".pdf" or item.file_type == "pdf":
		return "PDF", t.PRIMARY
	if ext == ".revx":
		return "REVX", t.PRIMARY
	return (item.file_type.upper() or "FILE"), t.MUTED


# ── Reviewer strategy templates & dialogs (Part 4 API) ─────────────────────
def _add_phrase_highlight(
	section: DocumentSection,
	line_index: int,
	phrase: str,
	color: str,
	note: str = "",
) -> None:
	section.ensure_line_ids()
	if not (0 <= line_index < len(section.content)):
		return
	line = section.content[line_index]
	start = line.find(phrase)
	if start < 0:
		return
	entry = HighlightEntry(
		line_id=section.line_ids[line_index],
		start=start,
		end=start + len(phrase),
		color=color,
		quote=phrase,
	)
	if note:
		entry.note = note
	section.entries.append(entry)


def build_template_document(title: str, template_id: str) -> ParsedDocument:
	"""Create a starter ParsedDocument pre-configured for the chosen study mode."""
	mode = template_id if template_id in _VALID_TEMPLATE_IDS else "study"
	clean_title = (title or "").strip() or "Untitled reviewer"

	if mode == "cornell":
		sec1 = DocumentSection(
			"Topic 1 — Core Concept",
			[
				"Replace this line with your main lecture or textbook notes.",
				"Keep one clear idea per line so you can highlight or auto-generate cues.",
			],
		)
		sec1.ensure_line_ids()
		sec1.cue_questions = [
			"What is the main idea of this topic?",
			"How would you explain this in one sentence?",
		]
		sec1.summary = ""

		sec2 = DocumentSection(
			"Topic 2 — Key Relationships",
			[
				"List examples, formulas, or cause-and-effect links here.",
				"Toggle 'Cover notes' to quiz yourself from the left cue column.",
			],
		)
		sec2.ensure_line_ids()
		sec2.cue_questions = []
		sec2.summary = ""

		doc = ParsedDocument(clean_title, "REVX", [sec1, sec2], preferred_mode="cornell")

	elif mode == "cloze":
		sec = DocumentSection(
			"Key Terms & Definitions",
			[
				"Active recall strengthens memory by requiring you to retrieve information without looking at the source.",
				"Pair cloze blanks with spaced repetition so missed concepts resurface before you forget them.",
				"Switch to Study mode to highlight more key phrases — they appear automatically as blanks here.",
			],
		)
		_add_phrase_highlight(sec, 0, "Active recall", "yellow", "Core study method")
		_add_phrase_highlight(sec, 0, "retrieve information", "green")
		_add_phrase_highlight(sec, 1, "spaced repetition", "blue", "Scheduling technique")

		doc = ParsedDocument(clean_title, "REVX", [sec], preferred_mode="cloze")

	elif mode == "cards":
		sec = DocumentSection(
			"Deck Notes",
			[
				"Use this section for background context, or highlight terms in Study mode to auto-add cards.",
			],
		)
		sec.ensure_line_ids()
		doc = ParsedDocument(clean_title, "REVX", [sec], preferred_mode="cards")
		doc.cards.extend([
			Flashcard(
				id=new_id("card"),
				front="Sample prompt: Replace this with your first question or term.",
				back="Sample answer: Press 1–4 (Again/Hard/Good/Easy) after flipping to schedule the next review.",
				section_id=sec.id,
				tags=["Starter"],
			),
			Flashcard(
				id=new_id("card"),
				front="How do you add or edit manual cards?",
				back="Click 'Add card' or 'Manage' in the top bar of Flashcards mode.",
				section_id=sec.id,
				tags=["Starter"],
			),
		])

	else:
		sec1 = DocumentSection(
			"Overview",
			["Summarize the scope, objectives, or key themes of this reviewer."],
		)
		sec2 = DocumentSection(
			"Key Concepts",
			["Start typing or paste your notes here, then switch off Edit mode to highlight."],
		)
		doc = ParsedDocument(clean_title, "REVX", [sec1, sec2], preferred_mode="study")

	doc.sync_annotations()
	return doc


def open_new_reviewer_dialog(
	page: ft.Page,
	reviewers_dir: Path | str = REVIEWERS_DIR,
	*,
	courses: list[tuple] | None = None,
	default_course_id: int | None = None,
	on_created=None,
	on_status=None,
) -> None:
	"""Open the strategy template picker modal and save a new .revx reviewer."""
	target_dir = Path(reviewers_dir)
	selected_template = ["study"]

	title_field = t.text_field(
		"Reviewer title",
		hint_text="e.g., Operating Systems — Midterm",
		on_submit=lambda _: handle_create(),
	)

	course_dd: ft.Dropdown | None = None
	if courses:
		valid_ids = {str(c[0]) for c in courses}
		initial_course = (
			str(default_course_id)
			if default_course_id is not None and str(default_course_id) in valid_ids
			else ""
		)
		course_dd = t.dropdown(
			"Course (optional)",
			value=initial_course,
			options=[
				ft.dropdown.Option("", "Recent / Uncategorized"),
				*[ft.dropdown.Option(str(c[0]), str(c[1])) for c in courses],
			],
		)

	err_text = ft.Text("", color=t.DANGER, size=12, visible=False)
	card_refs: dict[str, ft.Container] = {}
	check_refs: dict[str, ft.Icon] = {}
	icon_refs: dict[str, ft.Icon] = {}

	def apply_selection_styles():
		for item in REVIEWER_TEMPLATES:
			tid = item["id"]
			is_sel = selected_template[0] == tid
			card_refs[tid].bgcolor = t.PRIMARY_SOFT if is_sel else t.RAISED
			card_refs[tid].border = ft.Border.all(1.5 if is_sel else 1, t.PRIMARY if is_sel else t.LINE)
			check_refs[tid].visible = is_sel
			icon_refs[tid].color = t.PRIMARY if is_sel else t.MUTED

	def select_template(tid: str):
		selected_template[0] = tid
		apply_selection_styles()
		page.update()

	template_cards: list[ft.Control] = []
	for item in REVIEWER_TEMPLATES:
		tid = item["id"]
		lead_icon = ft.Icon(item["icon"], size=22, color=t.MUTED)
		check_icon = ft.Icon(ft.Icons.CHECK_CIRCLE, size=18, color=t.PRIMARY, visible=False)
		icon_refs[tid] = lead_icon
		check_refs[tid] = check_icon

		card = ft.Container(
			content=ft.Row([
				lead_icon,
				ft.Column([
					ft.Row([
						ft.Text(item["label"], size=13, weight=ft.FontWeight.W_700, color=t.TEXT),
						t.pill(item["badge"], t.PRIMARY),
					], spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
					ft.Text(item["description"], size=12, color=t.MUTED),
				], spacing=3, expand=True),
				check_icon,
			], spacing=12, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=12, vertical=10),
			border_radius=12,
			bgcolor=t.RAISED,
			border=ft.Border.all(1, t.LINE),
			ink=True,
			on_click=lambda _, t_id=tid: select_template(t_id),
		)
		card_refs[tid] = card
		template_cards.append(card)

	apply_selection_styles()

	def handle_create(_=None):
		title = (title_field.value or "").strip()
		if not title:
			err_text.value = "Enter a title for the new reviewer."
			err_text.visible = True
			page.update()
			return

		tmpl_id = selected_template[0]
		try:
			target_dir.mkdir(parents=True, exist_ok=True)
			doc = build_template_document(title, tmpl_id)
			saved_path = unique_file_path(target_dir, title, ".revx", fallback="Untitled reviewer")
			save_reviewer(doc, str(saved_path))
		except (OSError, ValueError) as error:
			err_text.value = f"Could not create reviewer: {error}"
			err_text.visible = True
			page.update()
			return

		chosen_course_id: int | None = None
		if course_dd is not None and (course_dd.value or "").strip().isdigit():
			chosen_course_id = int(course_dd.value)

		page.pop_dialog()
		if on_status:
			on_status(f"Created '{title}' ({tmpl_id.title()} template).")
		if on_created:
			on_created(saved_path, title, tmpl_id, chosen_course_id)

	body_items: list[ft.Control] = [
		title_field,
		*([] if course_dd is None else [course_dd]),
		ft.Text("Choose starting study template", size=12, weight=ft.FontWeight.W_600, color=t.TEXT),
		*template_cards,
		err_text,
	]
	dialog_w = t.dialog_content_width(page, 480)

	page.show_dialog(t.dialog_shell(
		"New Reviewer",
		t.modal_body(page, body_items, width=480, max_height=470, spacing=10),
		[
			t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
			t.primary_button("Create reviewer", ft.Icons.ADD, handle_create),
		],
	))


def open_quick_pdf_export(
	page: ft.Page,
	file_path: str,
	reviewers_dir: Path | str = REVIEWERS_DIR,
	exports_dir: Path | str = EXPORTS_DIR,
	*,
	course_id: int | None = None,
	on_status=None,
) -> None:
	"""Load a material's companion .revx (or source doc) and launch the PDF export modal."""
	raw_path = (file_path or "").strip()
	if not raw_path:
		_show_error_dialog(page, "Cannot export PDF", "No file path is linked to this item.", on_status)
		return

	source_path = Path(raw_path)
	if source_path.suffix.lower() == ".json":
		_show_error_dialog(page, "Cannot export PDF", "Quiz JSON files aren't supported by the study PDF exporter.", on_status)
		return

	reviewer_path = resolve_reviewer_path(raw_path, Path(reviewers_dir))
	if not source_path.exists() and not reviewer_path.exists():
		_show_error_dialog(page, "Cannot export PDF", f"File not found: {source_path.name}", on_status)
		return

	document, loaded_ok, message = load_best_document(raw_path, reviewer_path)
	if not loaded_ok:
		_show_error_dialog(page, "Cannot export PDF", message, on_status)
		return

	open_pdf_export_dialog(
		page,
		document,
		Path(exports_dir),
		course_id=course_id,
		on_status=on_status,
	)


def _show_error_dialog(page: ft.Page, title: str, message: str, on_status=None) -> None:
	if on_status:
		on_status(message)
	page.show_dialog(t.dialog_shell(
		title,
		ft.Text(message, color=t.MUTED, width=t.dialog_content_width(page, 360)),
		[t.primary_button("OK", ft.Icons.CHECK, lambda _: page.pop_dialog())],
	))


# ── Built-in Quiz Runner (used when components/quiz_card.py isn't present) ─
def _read_quiz_payload(file_path: str) -> tuple[str, list[dict]]:
	raw = json.loads(Path(file_path).read_text(encoding="utf-8"))
	if isinstance(raw, list):
		return Path(file_path).stem, [q for q in raw if isinstance(q, dict)]
	if isinstance(raw, dict):
		title = str(raw.get("title") or Path(file_path).stem)
		questions = raw.get("questions") if isinstance(raw.get("questions"), list) else []
		return title, [q for q in questions if isinstance(q, dict)]
	raise ValueError("Unsupported quiz JSON structure.")


def _open_add_question_dialog(page: ft.Page, file_path: str, on_added):
	q_type = t.dropdown(
		"Question type",
		value="multiple_choice",
		options=[
			ft.dropdown.Option("multiple_choice", "Multiple choice"),
			ft.dropdown.Option("identification", "Identification"),
		],
	)
	q_prompt = t.text_field("Question prompt", multiline=True, min_lines=2, max_lines=4)
	q_answer = t.text_field("Correct answer")
	opt_fields = [t.text_field(f"Option {i}") for i in range(1, 5)]
	opts_col = ft.Column(opt_fields, spacing=6, visible=True)
	err = ft.Text("", color=t.DANGER, size=12, visible=False)

	q_type.on_select = lambda _: (
		setattr(opts_col, "visible", q_type.value == "multiple_choice"),
		page.update(),
	)

	def save_q(_):
		prompt = (q_prompt.value or "").strip()
		answer = (q_answer.value or "").strip()
		if not prompt or not answer:
			err.value = "Enter both a question prompt and a correct answer."
			err.visible = True
			page.update()
			return
		payload: dict = {"type": q_type.value, "question": prompt, "answer": answer}
		if q_type.value == "multiple_choice":
			options = [(f.value or "").strip() for f in opt_fields if (f.value or "").strip()]
			if len(options) < 2 or not any(o.casefold() == answer.casefold() for o in options):
				err.value = "Provide at least 2 options, with one matching the answer."
				err.visible = True
				page.update()
				return
			payload["options"] = options
		try:
			append_question_to_quiz(file_path, payload)
		except (OSError, ValueError) as error:
			err.value = str(error)
			err.visible = True
			page.update()
			return
		page.pop_dialog()
		on_added()

	page.show_dialog(t.dialog_shell(
		"Add question",
		t.modal_body(page, [q_type, q_prompt, q_answer, opts_col, err], width=420, max_height=400, spacing=8),
		[
			t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
			t.primary_button("Save question", ft.Icons.CHECK, save_q),
		],
	))


def _build_builtin_quiz_view(page: ft.Page, file_path: str, on_close) -> ft.Control:
	quiz_title = [Path(file_path).stem]
	questions: list[dict] = []
	load_error = [""]
	idx = [0]
	score = [0]
	answered = [False]
	feedback = ["", t.MUTED]
	selected_choice = [""]
	id_input = t.text_field("Type your answer...", dense=True, expand=True)

	body = ft.Column(spacing=14, expand=True, scroll=ft.ScrollMode.AUTO, horizontal_alignment=ft.CrossAxisAlignment.CENTER)
	header_title = ft.Text(quiz_title[0], size=17, weight=ft.FontWeight.W_700, color=t.TEXT, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)
	progress_label = ft.Text("", size=12, color=t.MUTED)

	def load_data():
		try:
			ttl, qs = _read_quiz_payload(file_path)
			quiz_title[0] = ttl
			questions[:] = qs
			load_error[0] = ""
		except (OSError, ValueError, json.JSONDecodeError) as error:
			load_error[0] = str(error)
			questions.clear()
		header_title.value = quiz_title[0]

	def submit_answer(user_answer: str):
		if answered[0] or idx[0] >= len(questions):
			return
		q = questions[idx[0]]
		correct = str(q.get("answer") or "").strip()
		is_right = user_answer.strip().casefold() == correct.casefold()
		answered[0] = True
		selected_choice[0] = user_answer
		if is_right:
			score[0] += 1
			feedback[0], feedback[1] = "Correct!", t.SUCCESS
		else:
			feedback[0], feedback[1] = f"Incorrect — correct answer: {correct}", t.DANGER
		render()

	def next_question(_=None):
		idx[0] += 1
		answered[0] = False
		selected_choice[0] = ""
		feedback[0], feedback[1] = "", t.MUTED
		id_input.value = ""
		render()

	def restart(_=None):
		idx[0] = 0
		score[0] = 0
		answered[0] = False
		selected_choice[0] = ""
		feedback[0], feedback[1] = "", t.MUTED
		id_input.value = ""
		render()

	def reload_after_add():
		load_data()
		render()

	id_input.on_submit = lambda e: submit_answer(e.control.value or "")

	def render():
		body.controls.clear()
		if load_error[0]:
			progress_label.value = ""
			body.controls.append(t.empty_state(ft.Icons.ERROR_OUTLINE, "Could not load quiz", load_error[0]))
			page.update()
			return

		if not questions:
			progress_label.value = "0 questions"
			body.controls.append(t.empty_state(
				ft.Icons.QUIZ_OUTLINED,
				"No questions yet",
				"Add a question here, or highlight text in any reviewer and click the quiz icon.",
				action=t.primary_button("Add question", ft.Icons.ADD, lambda _: _open_add_question_dialog(page, file_path, reload_after_add)),
			))
			page.update()
			return

		if idx[0] >= len(questions):
			progress_label.value = f"{len(questions)} / {len(questions)}"
			pct = round((score[0] / max(1, len(questions))) * 100)
			body.controls.append(ft.Container(
				content=ft.Column([
					ft.Icon(ft.Icons.EMOJI_EVENTS_OUTLINED, size=48, color=t.SUCCESS if pct >= 70 else t.WARN),
					ft.Text(f"Score: {score[0]} / {len(questions)} ({pct}%)", size=24, weight=ft.FontWeight.W_700, color=t.TEXT),
					ft.Row([
						t.primary_button("Retry quiz", ft.Icons.REPLAY, restart),
						t.secondary_button("Add question", ft.Icons.ADD, lambda _: _open_add_question_dialog(page, file_path, reload_after_add)),
					], spacing=10, alignment=ft.MainAxisAlignment.CENTER, wrap=True),
				], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=14),
				padding=32,
				bgcolor=t.PANEL,
				border_radius=16,
				border=ft.Border.all(1, t.LINE),
				width=min(640, max(280, int((page.width or 1000) - 48))),
			))
			page.update()
			return

		q = questions[idx[0]]
		progress_label.value = f"Q {idx[0] + 1} / {len(questions)}  •  Score {score[0]}"
		q_type = str(q.get("type") or "identification").lower()
		options = q.get("options") if isinstance(q.get("options"), list) else []
		correct_txt = str(q.get("answer") or "")

		card_items: list[ft.Control] = [
			ft.Row([
				t.pill("Multiple Choice" if q_type == "multiple_choice" and options else "Identification", t.PRIMARY),
				ft.Container(expand=True),
				ft.Text(f"{idx[0] + 1} of {len(questions)}", size=12, color=t.MUTED),
			]),
			ft.Text(str(q.get("question") or ""), size=18, weight=ft.FontWeight.W_600, color=t.TEXT),
		]

		if q_type == "multiple_choice" and options:
			for opt in options:
				opt_str = str(opt)
				border_col = t.LINE
				bg_col = t.RAISED
				if answered[0]:
					if opt_str.casefold() == correct_txt.casefold():
						border_col = t.SUCCESS
						bg_col = t.SUCCESS_SOFT
					elif opt_str == selected_choice[0]:
						border_col = t.DANGER
						bg_col = t.DANGER_SOFT
				card_items.append(ft.Container(
					content=ft.Text(opt_str, size=14, color=t.TEXT),
					padding=ft.Padding.symmetric(horizontal=14, vertical=12),
					border_radius=10,
					bgcolor=bg_col,
					border=ft.Border.all(1.5, border_col),
					ink=not answered[0],
					on_click=None if answered[0] else (lambda _, val=opt_str: submit_answer(val)),
				))
		else:
			card_items.append(ft.Row([
				id_input,
				t.primary_button("Submit", ft.Icons.CHECK, lambda _: submit_answer(id_input.value or ""), disabled=answered[0]),
			], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER))

		if answered[0]:
			card_items.append(ft.Container(
				content=ft.Row([
					ft.Icon(ft.Icons.CHECK_CIRCLE if feedback[1] == t.SUCCESS else ft.Icons.CANCEL, size=18, color=feedback[1]),
					ft.Text(feedback[0], size=13, weight=ft.FontWeight.W_600, color=feedback[1], expand=True),
					t.primary_button("Next" if idx[0] + 1 < len(questions) else "Finish", ft.Icons.ARROW_FORWARD, next_question),
				], spacing=10, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				padding=12,
				border_radius=10,
				bgcolor=t.alpha(feedback[1], 0.14),
				border=ft.Border.all(1, feedback[1]),
			))

		body.controls.append(ft.ProgressBar(
			value=idx[0] / max(1, len(questions)),
			color=t.PRIMARY,
			bgcolor=t.RAISED,
			bar_height=6,
			width=min(680, max(280, int((page.width or 1000) - 48))),
		))
		body.controls.append(ft.Container(
			content=ft.Column(card_items, spacing=12),
			padding=24,
			bgcolor=t.PANEL,
			border_radius=16,
			border=ft.Border.all(1, t.LINE),
			width=min(680, max(280, int((page.width or 1000) - 48))),
		))
		page.update()

	header = ft.Container(
		content=ft.Row([
			t.icon_button(ft.Icons.ARROW_BACK, "Back to library", lambda _: on_close(None), color=t.TEXT),
			header_title,
			progress_label,
			t.secondary_button("Add question", ft.Icons.ADD, lambda _: _open_add_question_dialog(page, file_path, reload_after_add)),
		], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		padding=ft.Padding.symmetric(horizontal=12, vertical=8),
		bgcolor=t.PANEL,
		border_radius=12,
		border=ft.Border.all(1, t.LINE),
	)

	load_data()
	layout = ft.Column([header, body], expand=True, spacing=14, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
	render()
	return layout


def _load_quiz_view(page: ft.Page, file_path: str, on_close, on_status=None, on_add_question=None) -> ft.Control:
	for mod_name in ("components.quiz_card", "components.quiz_viewer", "components.quiz_taker"):
		try:
			mod = __import__(mod_name, fromlist=["build_view"])
		except ModuleNotFoundError as error:
			missing = error.name or ""
			if missing and not (missing == mod_name or mod_name.startswith(missing + ".")):
				if on_status:
					on_status(f"Quiz module {mod_name} could not load: missing '{missing}'. Using the built-in quiz view.")
				break
			continue
		builder = getattr(mod, "build_view", None)
		if callable(builder):
			try:
				params = inspect.signature(builder).parameters
				kwargs = {"on_close": on_close} if "on_close" in params else {}
				if "on_add_question" in params and on_add_question is not None:
					kwargs["on_add_question"] = on_add_question
				if "file_path" in params:
					return builder(page, file_path=file_path, **kwargs)
				return builder(page, file_path, **kwargs)
			except Exception as error:
				if on_status:
					on_status(f"Fallback quiz view loaded ({mod_name} error: {error})")
				break
	return _build_builtin_quiz_view(page, file_path, on_close)


# ── Main Application ───────────────────────────────────────────────────────
def main(page: ft.Page):
	_ensure_dirs()
	database.init_db()

	page.title = "Quizzhare"
	t.load_saved_theme()
	t.apply_theme(page)
	page.padding = 12

	file_picker = ft.FilePicker()
	if hasattr(page, "services") and file_picker not in page.services:
		page.services.append(file_picker)

	# App state
	selected_course_id: list[int | None] = [None]
	type_filter = ["all"]  # "all" | "docs" | "quizzes"
	search_query = [""]
	narrow = [(page.width or 1000) < 760]
	in_subview = [False]
	courses_cache: list[CourseItem] = []
	materials_cache: list[MaterialItem] = []

	status_text = ft.Text("Ready.", color=t.MUTED, size=13, expand=True)
	search_field = t.text_field("Search courses, reviewers, quizzes...", dense=True)
	_due_map: dict[int, int] = {}
	db_error = [""]

	sidebar_container = ft.Container(
		width=248,
		bgcolor=t.PANEL,
		border_radius=16,
		border=ft.Border.all(1, t.LINE),
		padding=14,
	)
	topbar_row = ft.Row(spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
	topbar_actions_row = ft.Row(spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
	topbar_host = ft.Column([topbar_row], spacing=6)
	topbar_card = ft.Container(
		content=topbar_host,
		padding=ft.Padding.symmetric(horizontal=12, vertical=8),
		bgcolor=t.PANEL,
		border_radius=14,
		border=ft.Border.all(1, t.LINE),
	)
	filter_row = ft.Container()
	hero_host = ft.Container(
		border_radius=16,
		bgcolor=t.PRIMARY_SOFT,
		border=ft.Border.all(1, t.alpha(t.PRIMARY, 0.45)),
	)
	stats_row = ft.Row(spacing=10, wrap=True)
	study_strip = ft.ResponsiveRow(spacing=10, run_spacing=10, visible=False)
	error_banner = ft.Container(visible=False)
	grid_area = ft.Column(spacing=12, expand=True, scroll=ft.ScrollMode.AUTO)
	status_icon = ft.Icon(ft.Icons.INFO_OUTLINE, size=15, color=t.MUTED)
	status_bar = ft.Container(
		content=sr(ft.Row([status_icon, status_text], spacing=8), "Status message", live_region=True),
		padding=ft.Padding.symmetric(horizontal=12, vertical=8),
		bgcolor=t.PANEL,
		border_radius=10,
		border=ft.Border.all(1, t.LINE),
	)

	def show_status(message: str):
		status_text.value = message
		status_bar.visible = True
		try:
			status_bar.update()
			status_text.update()
		except Exception:
			pass

	def _record_db_error(message: str):
		db_error[0] = message
		show_status(message)

	def refresh_data():
		db_error[0] = ""
		courses_cache[:] = _fetch_courses()
		materials_cache[:] = _fetch_materials(None, on_error=_record_db_error)
		valid_course_ids = {c.id for c in courses_cache}
		if selected_course_id[0] is not None and selected_course_id[0] not in valid_course_ids:
			selected_course_id[0] = None

	def course_name_map() -> dict[int, str]:
		return {c.id: c.name for c in courses_cache}

	# ── Navigation & Subview routing ───────────────────────────────────────
	def return_to_library(_=None):
		in_subview[0] = False
		narrow[0] = (page.width or 1000) < 760
		page.on_resize = on_resize
		page.on_keyboard_event = None
		page.controls.clear()
		page.add(root_shell)
		refresh_data()
		render_library()

	def open_reviewer_view(
		file_path: str,
		material_id: int | None = None,
		initial_mode: str | None = None,
		initial_section_id: str | None = None,
	):
		in_subview[0] = True
		page.controls.clear()
		page.add(build_pdf_view(
			page,
			file_path=file_path,
			on_close=return_to_library,
			material_id=material_id,
			initial_mode=initial_mode,
			initial_section_id=initial_section_id,
		))
		page.update()

	def open_mixed_source(material_id: int, section_id: str):
		try:
			row = database.get_material(int(material_id))
		except Exception:
			row = None
		if not row:
			show_status("That reviewer is no longer in the library.")
			return
		open_reviewer_view(
			str(row[4] or ""),
			material_id=int(material_id),
			initial_mode="study",
			initial_section_id=section_id,
		)

	def open_course_mixed_view(course_id: int, course_name: str):
		in_subview[0] = True
		page.controls.clear()
		page.add(build_course_mixed_view(
			page,
			int(course_id),
			course_name,
			on_close=return_to_library,
			on_open_section=open_mixed_source,
		))
		page.update()

	def open_quiz_view(file_path: str):
		def add_question_from_empty(_=None):
			_open_add_question_dialog(page, file_path, lambda: open_quiz_view(file_path))

		in_subview[0] = True
		page.controls.clear()
		page.add(_load_quiz_view(
			page,
			file_path,
			return_to_library,
			on_status=show_status,
			on_add_question=add_question_from_empty,
		))
		page.update()

	def open_material(item: MaterialItem):
		src = Path(item.file_path) if item.file_path else None
		rev_path = resolve_reviewer_path(item.file_path, REVIEWERS_DIR) if item.file_path else None
		exists = bool(src and src.exists()) or bool(rev_path and rev_path.exists())
		if not exists:
			_show_error_dialog(
				page,
				"File not found",
				f"Could not find '{item.title}' on disk:\n{item.file_path}",
				show_status,
			)
			return
		if _is_quiz_material(item):
			open_quiz_view(item.file_path)
		else:
			open_reviewer_view(item.file_path, material_id=item.id, initial_mode=None)

	# ── Course & Material dialogs ──────────────────────────────────────────
	def open_add_course_dialog(_=None):
		name_field = t.text_field("Course name", hint_text="e.g., CS 311 — Software Engineering")
		err = ft.Text("", color=t.DANGER, size=12, visible=False)

		def save_course(_=None):
			name = (name_field.value or "").strip()
			if not name:
				err.value = "Enter a course name."
				err.visible = True
				page.update()
				return
			try:
				new_cid = database.add_course(name)
			except Exception as error:
				err.value = f"Could not add course: {error}"
				err.visible = True
				page.update()
				return
			page.pop_dialog()
			refresh_data()
			if isinstance(new_cid, int):
				selected_course_id[0] = new_cid
			show_status(f"Added course '{name}'.")
			render_library()

		name_field.on_submit = save_course
		page.show_dialog(t.dialog_shell(
			"New Course",
			ft.Container(content=ft.Column([name_field, err], spacing=8, tight=True), width=t.dialog_content_width(page, 380)),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.primary_button("Create course", ft.Icons.ADD, save_course),
			],
		))

	def confirm_delete_course(course: CourseItem):
		fn = getattr(database, "delete_course", None)
		if not callable(fn):
			return

		def do_delete(_):
			try:
				fn(course.id)
			except Exception as error:
				page.pop_dialog()
				_show_error_dialog(page, "Delete failed", str(error), show_status)
				return
			page.pop_dialog()
			if selected_course_id[0] == course.id:
				selected_course_id[0] = None
			refresh_data()
			show_status(f"Deleted course '{course.name}'.")
			render_library()

		page.show_dialog(t.dialog_shell(
			f"Delete '{course.name}'?",
			ft.Text("This removes the course from the library list.", color=t.MUTED, width=t.dialog_content_width(page, 340)),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.danger_button("Delete", ft.Icons.DELETE_OUTLINE, do_delete),
			],
		))

	def confirm_delete_material(item: MaterialItem):
		fn = getattr(database, "delete_material", None)
		if not callable(fn) or item.id is None:
			return
		target: Path | None = None
		if item.file_path:
			try:
				target = Path(item.file_path).resolve()
			except OSError:
				target = None
		assets_root = ASSETS_DIR.resolve()
		in_assets = bool(target and target.is_relative_to(assets_root))

		def _used_by_other(path: Path | None) -> bool:
			if path is None:
				return False
			for row in materials_cache:
				if row.id == item.id or not row.file_path:
					continue
				try:
					if Path(row.file_path).resolve() == path:
						return True
				except OSError:
					continue
			return False

		shared_by_other = _used_by_other(target)
		companion = target.with_suffix(".revx") if target and target.suffix.lower() == ".pdf" else None
		companion_shared = _used_by_other(companion)
		can_delete_disk = in_assets and not shared_by_other
		remove_file_cb = ft.Checkbox(
			label="Also delete file from disk",
			value=False,
			visible=can_delete_disk,
		)
		width = t.dialog_content_width(page, 360)
		notes: list[ft.Control] = [
			ft.Text("This removes the item from your Quizzhare library.", color=t.MUTED, width=width),
		]
		if item.file_path and not in_assets:
			notes.append(ft.Text(
				"The original file is outside the app library. Quizzhare will not delete it.",
				color=t.WARN,
				size=12,
				width=width,
			))
		elif shared_by_other:
			notes.append(ft.Text(
				"Another library item still uses this file. Quizzhare will not delete it.",
				color=t.WARN,
				size=12,
				width=width,
			))
		notes.append(remove_file_cb)

		def do_delete(_):
			try:
				fn(item.id)
			except Exception as error:
				page.pop_dialog()
				_show_error_dialog(page, "Delete failed", str(error), show_status)
				return
			disk_warning = ""
			if remove_file_cb.value and can_delete_disk and target is not None:
				try:
					if target.is_file():
						target.unlink(missing_ok=True)
					if companion is not None and not companion_shared and companion.is_file():
						companion.unlink(missing_ok=True)
				except OSError as exc:
					disk_warning = f" File could not be deleted: {exc}"
			page.pop_dialog()
			refresh_data()
			show_status(f"Removed '{item.title}'.{disk_warning}")
			render_library()

		page.show_dialog(t.dialog_shell(
			f"Remove '{item.title}'?",
			ft.Column(notes, spacing=8, tight=True),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.danger_button("Remove", ft.Icons.DELETE_OUTLINE, do_delete),
			],
			warning=True,
		))

	def handle_new_reviewer(_=None):
		def on_created(saved_path: Path, title: str, template_id: str, course_id: int | None):
			new_material_id = _insert_material(course_id, title, "reviewer", str(saved_path))
			refresh_data()
			open_reviewer_view(str(saved_path), material_id=new_material_id, initial_mode=template_id)

		open_new_reviewer_dialog(
			page,
			REVIEWERS_DIR,
			courses=[(c.id, c.name) for c in courses_cache],
			default_course_id=selected_course_id[0],
			on_created=on_created,
			on_status=show_status,
		)

	def open_new_quiz_dialog(_=None):
		title_field = t.text_field("Quiz title", hint_text="e.g., Operating Systems — Chapter 3")
		course_dd = t.dropdown(
			"Course (optional)",
			value=str(selected_course_id[0]) if selected_course_id[0] is not None else "",
			options=[
				ft.dropdown.Option("", "Recent / Uncategorized"),
				*[ft.dropdown.Option(str(c.id), c.name) for c in courses_cache],
			],
		)
		first_q = t.text_field("First question (optional)", hint_text="Leave blank to add questions later")
		first_a = t.text_field("Answer (if adding first question)")
		err = ft.Text("", color=t.DANGER, size=12, visible=False)

		def create_quiz(_=None):
			title = (title_field.value or "").strip()
			if not title:
				err.value = "Enter a quiz title."
				err.visible = True
				page.update()
				return
			questions: list[dict] = []
			q_txt = (first_q.value or "").strip()
			a_txt = (first_a.value or "").strip()
			if q_txt or a_txt:
				if not q_txt or not a_txt:
					err.value = "Provide both question and answer, or leave both blank."
					err.visible = True
					page.update()
					return
				questions.append({"type": "identification", "question": q_txt, "answer": a_txt})
			try:
				QUIZZES_DIR.mkdir(parents=True, exist_ok=True)
				out_path = unique_file_path(QUIZZES_DIR, title, ".json", fallback="Untitled quiz")
				save_quiz(title, questions, str(out_path))
			except (OSError, ValueError) as error:
				err.value = f"Could not create quiz: {error}"
				err.visible = True
				page.update()
				return

			cid = int(course_dd.value) if (course_dd.value or "").strip().isdigit() else None
			_insert_material(cid, title, "quiz", str(out_path))
			page.pop_dialog()
			refresh_data()
			show_status(f"Created quiz '{title}'.")
			open_quiz_view(str(out_path))

		page.show_dialog(t.dialog_shell(
			"New Quiz",
			t.modal_body(page, [title_field, course_dd, first_q, first_a, err], width=420, max_height=400, spacing=10),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.primary_button("Create quiz", ft.Icons.ADD, create_quiz),
			],
		))

	def open_import_dialog(_=None):
		path_field = t.text_field("File path", hint_text="Browse or paste path to .pdf, .revx, .json, or .qshare", expand=True)
		title_field = t.text_field("Display title (optional)")
		course_dd = t.dropdown(
			"Course (optional)",
			value=str(selected_course_id[0]) if selected_course_id[0] is not None else "",
			options=[
				ft.dropdown.Option("", "Recent / Uncategorized"),
				*[ft.dropdown.Option(str(c.id), c.name) for c in courses_cache],
			],
		)
		copy_cb = ft.Checkbox(label="Copy file into app library (assets/imports/)", value=True)
		err = ft.Text("", color=t.DANGER, size=12, visible=False)
		peer_link = t.text_field("Share link from a peer", hint_text="Example: http://192.168.1.20:50000/a1b2c3d4", expand=True)
		peer_err = ft.Text("", color=t.DANGER, size=12, visible=False)
		bt_recv_hint = ft.Text("", color=t.MUTED, size=11, visible=False)

		def receive_bluetooth(_=None):
			try:
				message = receive_via_bluetooth()
			except Exception as error:
				bt_recv_hint.value = str(error)
				bt_recv_hint.color = t.DANGER
				bt_recv_hint.visible = True
				page.update()
				return
			bt_recv_hint.value = message
			bt_recv_hint.color = t.MUTED
			bt_recv_hint.visible = True
			show_status("Opened Bluetooth file receive.")
			page.update()
		def import_from_peer(_=None):
			raw = (peer_link.value or "").strip()
			if not raw:
				peer_err.value = "Enter the share link from the other learner."
				peer_err.visible = True
				page.update()
				return
			downloaded: Path | None = None
			try:
				downloaded = download_share_file(raw, IMPORTS_DIR)
				summary = import_share_file(
					downloaded,
					reviewers_dir=REVIEWERS_DIR,
					quizzes_dir=QUIZZES_DIR,
					imports_dir=IMPORTS_DIR,
				)
			except Exception as error:
				peer_err.value = str(error)
				peer_err.visible = True
				page.update()
				return
			finally:
				if downloaded is not None:
					try:
						downloaded.unlink(missing_ok=True)
					except OSError:
						pass
			page.pop_dialog()
			refresh_data()
			imported_count = len(summary["imported"])
			skipped_count = len(summary["skipped"])
			message = f"Imported {imported_count} shared item(s) from peer."
			if skipped_count:
				message += f" Skipped {skipped_count} duplicate or invalid item(s)."
			show_status(message)
			render_library()
		async def browse_file_async():
			try:
				picked = await file_picker.pick_files(
					allow_multiple=False,
					file_type=ft.FilePickerFileType.CUSTOM,
					allowed_extensions=ALLOWED_IMPORT_EXTENSIONS,
				)
			except Exception as error:
				err.value = f"File picker unavailable ({error}). Paste the file path manually."
				err.visible = True
				page.update()
				return
			if picked:
				selected = picked[0]
				chosen_path = getattr(selected, "path", None)
				if not chosen_path:
					show_status("Selected file does not have a readable local path — try copying it locally first.")
					return
				path_field.value = str(chosen_path)
				if not (title_field.value or "").strip():
					title_field.value = Path(chosen_path).stem
				err.visible = False
				page.update()

		def confirm_import(_=None):
			raw = (path_field.value or "").strip().strip('"')
			if not raw:
				err.value = "Choose or paste a file path to import."
				err.visible = True
				page.update()
				return
			src = Path(raw)
			if not src.exists() or not src.is_file():
				err.value = f"File not found: {raw}"
				err.visible = True
				page.update()
				return
			ext = src.suffix.lower()
			if ext not in DOC_EXTENSIONS and ext not in {".json", ".qshare"}:
				err.value = f"Unsupported file type '{ext}'. Allowed: {', '.join(ALLOWED_IMPORT_EXTENSIONS)}"
				err.visible = True
				page.update()
				return

			if ext == ".qshare":
				try:
					summary = import_share_file(
						src,
						reviewers_dir=REVIEWERS_DIR,
						quizzes_dir=QUIZZES_DIR,
						imports_dir=IMPORTS_DIR,
					)
				except Exception as error:
					err.value = f"Could not import share file: {error}"
					err.visible = True
					page.update()
					return
				page.pop_dialog()
				refresh_data()
				imported_count = len(summary["imported"])
				skipped_count = len(summary["skipped"])
				message = f"Imported {imported_count} shared item(s)."
				if skipped_count:
					message += f" Skipped {skipped_count} duplicate or invalid item(s)."
				show_status(message)
				render_library()
				return

			dest = src
			if copy_cb.value:
				try:
					dest = copy_into_storage(str(src), IMPORTS_DIR, managed_root=ASSETS_DIR)
				except OSError as error:
					err.value = f"Could not copy file: {error}"
					err.visible = True
					page.update()
					return

			title = (title_field.value or "").strip() or src.stem
			cid = int(course_dd.value) if (course_dd.value or "").strip().isdigit() else None
			ftype = _detect_file_type(dest)
			mid = _insert_material(cid, title, ftype, str(dest))
			page.pop_dialog()
			refresh_data()
			show_status(f"Imported '{title}'.")
			if ftype == "quiz":
				open_quiz_view(str(dest))
			else:
				open_reviewer_view(str(dest), material_id=mid, initial_mode=None)

		page.show_dialog(t.dialog_shell(
			"Import File",
			ft.Container(
				content=ft.Column([
					ft.Row([
						path_field,
						t.secondary_button("Browse", ft.Icons.FOLDER_OPEN, lambda _: page.run_task(browse_file_async)),
					], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
					title_field,
					course_dd,
					copy_cb,
					err,
					ft.Divider(color=t.LINE, height=10),
					ft.Text("Receive from a peer", size=13, weight=ft.FontWeight.W_700, color=t.TEXT),
					ft.Text(
						"Start sharing on the other device, then paste its link here. Both devices need the same Wi-Fi or hotspot.",
						size=11, color=t.MUTED,
					),
					ft.Row([
						peer_link,
						t.secondary_button("Download & import", ft.Icons.DOWNLOAD, import_from_peer),
					], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
					peer_err,
					ft.Row([
						t.secondary_button("Receive via Bluetooth", ft.Icons.BLUETOOTH_SEARCHING, receive_bluetooth),
					], spacing=8, wrap=True),
					bt_recv_hint,
				], spacing=10, scroll=ft.ScrollMode.AUTO, tight=True),
				width=t.dialog_content_width(page, 480),
				height=max(200, min(520, int((page.height or 720) * 0.72))),
			),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.primary_button("Import & open", ft.Icons.UPLOAD_FILE, confirm_import),
			],
		))

	def share_material(item: MaterialItem):
		src = Path(item.file_path) if item.file_path else None
		if not src or not src.is_file():
			rev = resolve_reviewer_path(item.file_path, REVIEWERS_DIR) if item.file_path else None
			if rev and rev.is_file():
				src = rev
		if not src or not src.is_file():
			_show_error_dialog(page, "Share failed", f"Could not find the file for '{item.title}'.", show_status)
			return
		cmap = course_name_map()
		try:
			out = unique_file_path(EXPORTS_DIR, f"{item.title}_share", SHARE_EXT, fallback="shared")
			created = create_share_file(out, [{
				"title": item.title,
				"material_type": "quiz" if _is_quiz_material(item) else "reviewer",
				"file_path": str(src),
				"course_name": cmap.get(item.course_id or -1, ""),
			}])
		except Exception as error:
			_show_error_dialog(page, "Share failed", str(error), show_status)
			return
		show_status(f"Created share file: {created.name}")
		share_state: dict = {"server": None, "link": ""}
		link_text = ft.Text("", color=t.PRIMARY, size=12, selectable=True)
		link_box = ft.Container(
			content=link_text,
			padding=10,
			bgcolor=t.RAISED,
			border_radius=10,
			border=ft.Border.all(1, t.LINE),
			visible=False,
		)
		share_hint = ft.Text("", color=t.MUTED, size=12, visible=False)
		bt_send_hint = ft.Text("", color=t.MUTED, size=12, visible=False)

		def send_bluetooth(_=None):
			try:
				message = send_via_bluetooth(created)
			except Exception as error:
				bt_send_hint.value = str(error)
				bt_send_hint.color = t.DANGER
				bt_send_hint.visible = True
				page.update()
				return
			bt_send_hint.value = message
			bt_send_hint.color = t.MUTED
			bt_send_hint.visible = True
			show_status("Opened Bluetooth file transfer.")
			page.update()

		def stop_share_server():
			server = share_state.get("server")
			if server is not None:
				try:
					server.stop()
				except Exception:
					pass
				share_state["server"] = None

		def start_network_share(_=None):
			if share_state.get("server") is not None:
				return
			try:
				server = ShareServer(created).start()
			except Exception as error:
				share_hint.value = f"Could not start sharing: {error}"
				share_hint.visible = True
				page.update()
				return
			share_state["server"] = server
			share_state["link"] = server.link
			link_text.value = server.link
			link_box.visible = True
			share_hint.value = (
				"Sharing is on while this window stays open. Both devices must use the same Wi-Fi or hotspot. "
				"If Windows asks, allow Quizzhare on private networks."
			)
			share_hint.visible = True
			start_btn.visible = False
			stop_btn.visible = True
			copy_link_btn.visible = True
			show_status(f"Sharing '{item.title}' on the local network.")
			page.update()

		def stop_network_share(_=None):
			stop_share_server()
			link_box.visible = False
			share_hint.value = "Sharing stopped."
			share_hint.visible = True
			start_btn.visible = True
			stop_btn.visible = False
			copy_link_btn.visible = False
			show_status("Local network sharing stopped.")
			page.update()

		def copy_link(_=None):
			link = share_state.get("link") or ""
			if not link:
				return
			try:
				page.clipboard.set(link)
				page.update()
				show_status("Share link copied.")
			except Exception:
				show_status("Could not copy the link. Select it and copy it manually.")

		def copy_path(_=None):
			try:
				page.clipboard.set(str(created))
				page.update()
				show_status("Share file path copied.")
			except Exception:
				show_status("Could not copy the path. Select it and copy it manually.")

		def open_folder(_=None):
			if not _open_in_file_manager(created.parent):
				show_status(f"Open this folder manually: {created.parent}")

		def close_share_dialog(_=None):
			stop_share_server()
			page.pop_dialog()
			page.update()

		start_btn = t.primary_button("Share on local network", ft.Icons.WIFI_TETHERING, start_network_share)
		stop_btn = t.ghost_button("Stop sharing", ft.Icons.STOP_CIRCLE_OUTLINED, stop_network_share)
		stop_btn.visible = False
		copy_link_btn = t.secondary_button("Copy link", ft.Icons.COPY, copy_link)
		copy_link_btn.visible = False

		page.show_dialog(t.dialog_shell(
			"Share file ready",
			ft.Column([
				ft.Text("Send this file to another learner. They can open it with Import in Quizzhare.", color=t.TEXT, size=13),
				ft.Text(str(created), color=t.MUTED, size=12, selectable=True),
				ft.Row([
					t.secondary_button("Copy path", ft.Icons.COPY, copy_path),
					t.secondary_button("Open folder", ft.Icons.FOLDER_OPEN, open_folder),
				], spacing=8, wrap=True),
				ft.Divider(color=t.LINE, height=10),
				ft.Text("Send with Bluetooth", size=13, weight=ft.FontWeight.W_700, color=t.TEXT),
				ft.Text(
					"Opens the system Bluetooth file transfer. Pick the other device, then choose the share file shown above. Both devices must have Bluetooth on and be paired or visible.",
					size=12, color=t.MUTED,
				),
				ft.Row([
					t.secondary_button("Send via Bluetooth", ft.Icons.BLUETOOTH, send_bluetooth),
				], spacing=8, wrap=True),
				bt_send_hint,
				ft.Divider(color=t.LINE, height=10),
				ft.Text("Share with a peer nearby", size=13, weight=ft.FontWeight.W_700, color=t.TEXT),
				ft.Text(
					"Start sharing, then give the link to the other learner. They open Import and use Receive from a peer. No internet is needed.",
					size=12, color=t.MUTED,
				),
				ft.Row([start_btn, stop_btn, copy_link_btn], spacing=8, wrap=True),
				link_box,
				share_hint,
			], spacing=8, tight=True, scroll=ft.ScrollMode.AUTO, width=t.dialog_content_width(page, 460)),
			[t.primary_button("Done", ft.Icons.CHECK, close_share_dialog)],
		))
		page.update()

	def open_analytics_view(_=None):
		in_subview[0] = True
		page.controls.clear()
		page.add(build_analytics_view(page, on_close=return_to_library))
		page.update()

	def open_backup_dialog(_=None):
		inc_pdfs = ft.Checkbox(label="Include source PDFs (larger backup)", value=False)
		size_label = ft.Text("Estimated size: ...", size=12, color=t.MUTED)
		pw_field = t.text_field(f"Backup passphrase (at least {MIN_PASSPHRASE_LENGTH} characters)", password=True, can_reveal_password=True, expand=True)
		pw_confirm = t.text_field("Repeat passphrase", password=True, can_reveal_password=True, expand=True)
		strength_label = ft.Text("", size=11, color=t.MUTED)
		offline_warning = ft.Text(
			"Offline backup: all data stays on this computer. A forgotten passphrase cannot be recovered.",
			size=11, color=t.WARN,
		)
		create_err = ft.Text("", color=t.DANGER, size=12, visible=False)
		restore_path = t.text_field(
			"Backup file (.qzb)",
			hint_text=f"Choose a file or paste a path from {EXPORTS_DIR.name}/",
			expand=True,
		)
		restore_pw = t.text_field("Backup passphrase", password=True, can_reveal_password=True)
		restore_err = ft.Text("", color=t.DANGER, size=12, visible=False)
		busy_row = ft.Row([
			ft.ProgressRing(width=16, height=16, stroke_width=2, color=t.PRIMARY),
			ft.Text("", size=12, color=t.MUTED, expand=True),
		], spacing=8, visible=False, vertical_alignment=ft.CrossAxisAlignment.CENTER)
		busy_label = busy_row.controls[1]

		def set_busy(active: bool, message: str = ""):
			busy_label.value = message if active else ""
			busy_row.visible = active
			for button in (create_btn, browse_btn, preview_btn, close_btn):
				button.disabled = active
			try:
				page.update()
			except Exception:
				pass

		def update_estimate(_=None):
			try:
				info = estimate_backup(include_pdfs=bool(inc_pdfs.value))
				size_label.value = (
					f"Estimated size: {format_bytes(info['uncompressed_bytes'])}"
					f" · {info['file_count']} file(s)"
					+ (f" · {info['pdf_count']} source PDF(s)" if info["pdf_count"] else "")
				)
			except Exception as error:
				size_label.value = f"Estimated size unavailable: {error}"
			try:
				page.update()
			except Exception:
				pass

		inc_pdfs.on_change = update_estimate

		def update_strength(_=None):
			value = pw_field.value or ""
			if not value:
				strength_label.value = ""
				strength_label.color = t.MUTED
			elif len(value) < MIN_PASSPHRASE_LENGTH:
				strength_label.value = f"Weak — use at least {MIN_PASSPHRASE_LENGTH} characters."
				strength_label.color = t.DANGER
			elif len(value) < 12:
				strength_label.value = "Fair — add more characters or use a few words."
				strength_label.color = t.WARN
			else:
				strength_label.value = "Strong passphrase."
				strength_label.color = t.SUCCESS
			try:
				page.update()
			except Exception:
				pass

		pw_field.on_change = update_strength

		async def do_create(_=None):
			pw = pw_field.value or ""
			if len(pw) < MIN_PASSPHRASE_LENGTH:
				create_err.value = f"Use a passphrase with at least {MIN_PASSPHRASE_LENGTH} characters."
				create_err.visible = True
				page.update()
				return
			if pw != (pw_confirm.value or ""):
				create_err.value = "The passphrases do not match."
				create_err.visible = True
				page.update()
				return
			stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
			out = unique_file_path(EXPORTS_DIR, f"quizzhare_backup_{stamp}", BACKUP_EXT, fallback="quizzhare_backup")
			set_busy(True, "Creating encrypted backup...")
			await asyncio.sleep(0)
			try:
				created = await asyncio.to_thread(create_backup, out, pw, include_pdfs=bool(inc_pdfs.value))
			except Exception as error:
				set_busy(False)
				create_err.value = f"Backup failed: {error}"
				create_err.visible = True
				page.update()
				return
			set_busy(False)
			page.pop_dialog()
			show_status(f"Created encrypted backup: {created.name}")
			page.show_dialog(t.dialog_shell(
				"Encrypted backup created",
				ft.Column([
					ft.Text("Keep the passphrase safe. It cannot be recovered.", color=t.MUTED, size=12),
					ft.Text(str(created), color=t.TEXT, size=12, selectable=True),
				], spacing=6, tight=True, width=t.dialog_content_width(page, 420)),
				[t.primary_button("Done", ft.Icons.CHECK, lambda _: page.pop_dialog())],
			))
			page.update()

		async def browse_backup_async():
			try:
				picked = await file_picker.pick_files(
					allow_multiple=False,
					file_type=ft.FilePickerFileType.CUSTOM,
					allowed_extensions=[BACKUP_EXT.lstrip(".")],
				)
			except Exception as error:
				restore_err.value = f"File picker unavailable ({error}). Paste the path manually."
				restore_err.visible = True
				page.update()
				return
			if picked:
				chosen_path = getattr(picked[0], "path", None)
				if not chosen_path:
					restore_err.value = "Selected file has no local path. Copy it locally and choose it again."
					restore_err.visible = True
					page.update()
					return
				restore_path.value = str(chosen_path)
				restore_err.visible = False
				page.update()

		def show_restore_preview(raw: str, pw: str, info: dict):
			manifest = info["manifest"]
			backup_counts = info["backup_counts"]
			current_counts = info["current_counts"]
			labels = [
				("courses", "Courses"),
				("materials", "Materials"),
				("quizzes", "Quizzes"),
				("interleaved_sessions", "Mixed sessions"),
			]
			rows = [
				ft.Row([
					ft.Text(label, size=12, color=t.TEXT, expand=True),
					ft.Text(f"{current_counts.get(key, 0)} → {backup_counts.get(key, 0)}", size=12, color=t.MUTED),
				], spacing=8)
				for key, label in labels
			]
			pdf_status = "Included" if info["includes_pdfs"] else "Not included"
			content = ft.Column([
				ft.Text(f"Created: {info['created_at']}", size=12, color=t.MUTED),
				ft.Text(
					f"Backup format v{manifest['format_version']} · App {manifest.get('app_version', '?')} · "
					f"DB schema v{manifest['db_schema_version']}",
					size=12, color=t.MUTED,
				),
				ft.Text(
					f"Files in backup: {info['file_count']} · Source PDFs: {pdf_status}",
					size=12, color=t.MUTED,
				),
				ft.Divider(color=t.LINE, height=10),
				ft.Text("Current → Backup", size=12, weight=ft.FontWeight.W_700, color=t.TEXT),
				*rows,
				ft.Divider(color=t.LINE, height=10),
				ft.Text(
					"Restoring replaces all current study data and library files with this backup. A temporary safety copy is made first.",
					size=12, color=t.WARN,
				),
			], spacing=6, tight=True, width=t.dialog_content_width(page, 420))

			preview_busy_row = ft.Row([
				ft.ProgressRing(width=16, height=16, stroke_width=2, color=t.PRIMARY),
				ft.Text("", size=12, color=t.MUTED, expand=True),
			], spacing=8, visible=False, vertical_alignment=ft.CrossAxisAlignment.CENTER)
			preview_busy_label = preview_busy_row.controls[1]
			content.controls.append(preview_busy_row)

			async def confirm_replace(_=None):
				preview_busy_label.value = "Restoring backup and checking data..."
				preview_busy_row.visible = True
				cancel_btn.disabled = True
				confirm_btn.disabled = True
				page.update()
				await asyncio.sleep(0)
				try:
					summary = await asyncio.to_thread(restore_backup, raw, pw)
				except Exception as error:
					preview_busy_row.visible = False
					preview_busy_label.value = ""
					cancel_btn.disabled = False
					confirm_btn.disabled = False
					page.update()
					_show_error_dialog(page, "Restore failed", str(error), show_status)
					return
				page.pop_dialog()
				try:
					page.pop_dialog()
				except Exception:
					pass
				if in_subview[0]:
					return_to_library()
				else:
					refresh_data()
					render_library()
				show_status(f"Restored backup. {summary.get('restored_files', 0)} file(s) restored.")
				notes: list[ft.Control] = [
					ft.Text(
						f"Restored {summary['manifest']['counts'].get('materials', 0)} material(s), "
						f"{summary['manifest']['counts'].get('courses', 0)} course(s), "
						f"{summary.get('restored_files', 0)} file(s).",
						color=t.MUTED, size=13, width=t.dialog_content_width(page, 420),
					),
				]
				missing = summary.get("missing_pdfs") or []
				if missing:
					sample = ", ".join(missing[:3]) + ("..." if len(missing) > 3 else "")
					notes.append(ft.Text(
						f"PDF file not bundled — re-link source PDF for {len(missing)} item(s): {sample}",
						color=t.WARN, size=12, width=t.dialog_content_width(page, 420),
					))
				page.show_dialog(t.dialog_shell(
					"Backup restored",
					ft.Column(notes, spacing=6, tight=True),
					[t.primary_button("Done", ft.Icons.CHECK, lambda _: page.pop_dialog())],
				))
				page.update()

			cancel_btn = t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog())
			confirm_btn = t.danger_button("Replace local data", ft.Icons.RESTORE, confirm_replace)
			page.show_dialog(t.dialog_shell(
				"Backup preview",
				content,
				[cancel_btn, confirm_btn],
			))
			page.update()

		async def do_preview(_=None):
			raw = (restore_path.value or "").strip().strip('"')
			pw = restore_pw.value or ""
			if not raw:
				restore_err.value = "Choose or paste a backup file path."
				restore_err.visible = True
				page.update()
				return
			if not pw:
				restore_err.value = "Enter the backup passphrase."
				restore_err.visible = True
				page.update()
				return
			set_busy(True, "Checking backup and passphrase...")
			await asyncio.sleep(0)
			try:
				info = await asyncio.to_thread(preview_backup, raw, pw)
			except Exception as error:
				set_busy(False)
				restore_err.value = str(error)
				restore_err.visible = True
				page.update()
				return
			set_busy(False)
			restore_err.visible = False
			show_restore_preview(raw, pw, info)

		create_btn = t.primary_button("Create backup", ft.Icons.LOCK_OUTLINE, do_create)
		browse_btn = t.secondary_button("Browse...", ft.Icons.FILE_OPEN, browse_backup_async)
		preview_btn = t.secondary_button("Preview backup", ft.Icons.SEARCH, do_preview)
		close_btn = t.ghost_button("Close", on_click=lambda _: page.pop_dialog())
		restore_browse_row = ft.Row([
			restore_path,
			browse_btn,
		], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER)

		page.show_dialog(t.dialog_shell(
			"Backup & Restore",
			ft.Column([
				busy_row,
				ft.Container(
				content=ft.Column([
					ft.Text("Create encrypted backup", size=14, weight=ft.FontWeight.W_700, color=t.TEXT),
					ft.Text(
						"Includes a consistent database snapshot, reviewer files, quizzes, imports, and legacy exports.",
						size=12, color=t.MUTED,
					),
					inc_pdfs,
					size_label,
					ft.Row([pw_field, pw_confirm], spacing=8),
					strength_label,
					offline_warning,
					create_err,
					ft.Row([create_btn], alignment=ft.MainAxisAlignment.END),
					ft.Divider(color=t.LINE, height=14),
					ft.Text("Restore from backup", size=14, weight=ft.FontWeight.W_700, color=t.TEXT),
					ft.Text(
						"Restore is Full Replace. Preview the backup before replacing local data.",
						size=12, color=t.MUTED,
					),
					restore_browse_row,
					restore_pw,
					restore_err,
					ft.Row([preview_btn], alignment=ft.MainAxisAlignment.END),
				], spacing=6, tight=True),
				width=t.dialog_content_width(page, 480),
			),
			], spacing=8, tight=True, width=t.dialog_content_width(page, 480)),
			[close_btn],
		))
		update_estimate()
		page.update()

	# ── Sidebar / Mobile Navigation Drawer ─────────────────────────────────
	def select_course(course_id: int | None, close_sheet: bool = False):
		selected_course_id[0] = course_id
		if close_sheet:
			try:
				page.pop_dialog()
			except Exception:
				pass
		render_library()

	def build_sidebar_content(in_sheet: bool = False) -> ft.Control:
		counts: dict[int | None, int] = {None: len(materials_cache)}
		for mat in materials_cache:
			counts[mat.course_id] = counts.get(mat.course_id, 0) + 1

		all_selected = selected_course_id[0] is None
		nav_items: list[ft.Control] = [
			ft.Container(
				content=ft.Row([
					ft.Icon(ft.Icons.HOME_OUTLINED, size=18, color=t.PRIMARY if all_selected else t.MUTED),
					ft.Text("All Materials", size=13, weight=ft.FontWeight.W_600 if all_selected else ft.FontWeight.W_400, color=t.TEXT if all_selected else t.MUTED, expand=True),
					t.pill(str(counts[None]), t.PRIMARY if all_selected else t.MUTED),
				], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				padding=ft.Padding.symmetric(horizontal=10, vertical=8),
				border_radius=10,
				bgcolor=t.PRIMARY_SOFT if all_selected else None,
				ink=True,
				on_click=lambda _: select_course(None, close_sheet=in_sheet),
			),
			ft.Divider(color=t.LINE, height=10),
			ft.Row([
				ft.Icon(ft.Icons.SCHOOL_OUTLINED, size=14, color=t.MUTED),
				ft.Text("COURSES", size=11, weight=ft.FontWeight.W_700, color=t.MUTED, expand=True),
				t.icon_button(ft.Icons.ADD, "New course", lambda _: ((page.pop_dialog() if in_sheet else None), open_add_course_dialog()), color=t.PRIMARY),
			], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		]

		if not courses_cache:
			nav_items.append(ft.Text("No courses yet. Click + to organize by subject.", size=12, color=t.MUTED, italic=True))
		else:
			can_del = _can_delete_course()
			for course in courses_cache:
				is_sel = selected_course_id[0] == course.id
				row_controls: list[ft.Control] = [
					ft.Icon(ft.Icons.FOLDER_OUTLINED, size=17, color=t.PRIMARY if is_sel else t.MUTED),
					ft.Text(
						course.name,
						size=13,
						weight=ft.FontWeight.W_600 if is_sel else ft.FontWeight.W_400,
						color=t.TEXT if is_sel else t.MUTED,
						max_lines=1,
						overflow=ft.TextOverflow.ELLIPSIS,
						expand=True,
					),
					t.pill(str(counts.get(course.id, 0)), t.PRIMARY if is_sel else t.MUTED),
					sr(ft.IconButton(
						ft.Icons.SHUFFLE,
						icon_size=16,
						tooltip=f"Mixed Review — {course.name}",
						icon_color=t.PRIMARY,
						on_click=lambda _, c=course: ((page.pop_dialog() if in_sheet else None), open_course_mixed_view(c.id, c.name)),
					), f"Mixed Review — {course.name}", button=True, tooltip=f"Mixed Review — {course.name}"),
				]
				if can_del:
					row_controls.append(
						ft.IconButton(
							ft.Icons.CLOSE,
							icon_size=14,
							tooltip=f"Delete {course.name}",
							icon_color=t.MUTED,
							on_click=lambda _, c=course: ((page.pop_dialog() if in_sheet else None), confirm_delete_course(c)),
						)
					)
				nav_items.append(ft.Container(
					content=ft.Row(row_controls, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
					padding=ft.Padding.only(left=10, right=4 if can_del else 10, top=6, bottom=6),
					border_radius=10,
					bgcolor=t.PRIMARY_SOFT if is_sel else None,
					ink=True,
					on_click=lambda _, cid=course.id: select_course(cid, close_sheet=in_sheet),
				))

		nav_items.append(ft.Divider(color=t.LINE, height=10))
		nav_items.append(ft.Container(
			content=sr(ft.Row([
				ft.Icon(ft.Icons.INSIGHTS_OUTLINED, size=18, color=t.PRIMARY),
				ft.Text("Mastery & Progress", size=13, color=t.TEXT, expand=True),
			], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER), "Open Mastery and Progress dashboard", button=True),
			padding=ft.Padding.symmetric(horizontal=10, vertical=8),
			border_radius=10,
			ink=True,
			on_click=lambda _: ((page.pop_dialog() if in_sheet else None), open_analytics_view()),
		))
		nav_items.append(ft.Container(
			content=sr(ft.Row([
				ft.Icon(ft.Icons.SHIELD_OUTLINED, size=18, color=t.PRIMARY),
				ft.Text("Backup & Restore", size=13, color=t.TEXT, expand=True),
			], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER), "Open Backup and Restore dialog", button=True),
			padding=ft.Padding.symmetric(horizontal=10, vertical=8),
			border_radius=10,
			ink=True,
			on_click=lambda _: ((page.pop_dialog() if in_sheet else None), open_backup_dialog()),
		))
		nav_items.append(ft.Container(
			content=sr(ft.Row([
				ft.Icon(ft.Icons.PALETTE_OUTLINED, size=18, color=t.PRIMARY),
				ft.Text("Appearance", size=13, color=t.TEXT, expand=True),
			], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER), "Open Appearance settings dialog", button=True),
			padding=ft.Padding.symmetric(horizontal=10, vertical=8),
			border_radius=10,
			ink=True,
			on_click=lambda _: ((page.pop_dialog() if in_sheet else None), open_appearance_dialog()),
		))

		header = ft.Row([
			ft.Container(
				content=ft.Icon(ft.Icons.MENU_BOOK_ROUNDED, size=21, color=t.ink_on(t.PRIMARY)),
				width=38,
				height=38,
				border_radius=12,
				bgcolor=t.PRIMARY,
				alignment=ft.Alignment(0, 0),
			),
			ft.Column([
				ft.Text("Quizzhare", size=17, weight=ft.FontWeight.W_700, color=t.TEXT),
				ft.Text("Offline study library", size=11, color=t.MUTED),
			], spacing=0, expand=True),
			*(
				[t.icon_button(ft.Icons.CLOSE, "Close menu", lambda _: page.pop_dialog())]
				if in_sheet
				else []
			),
		], spacing=10, vertical_alignment=ft.CrossAxisAlignment.CENTER)

		tip = _STUDY_TIPS[datetime.now().toordinal() % len(_STUDY_TIPS)]
		footer = ft.Container(
			content=ft.Column([
				ft.Divider(color=t.LINE, height=8),
				ft.Container(
					content=ft.Column([
						ft.Row([
							ft.Icon(ft.Icons.LIGHTBULB_OUTLINE, size=14, color=t.WARN),
							ft.Text("Study tip", size=11, weight=ft.FontWeight.W_700, color=t.TEXT),
						], spacing=5, vertical_alignment=ft.CrossAxisAlignment.CENTER),
						ft.Text(tip, size=11, color=t.MUTED, max_lines=3, overflow=ft.TextOverflow.ELLIPSIS),
					], spacing=4),
					padding=10,
					border_radius=10,
					bgcolor=t.RAISED,
					border=ft.Border.all(1, t.LINE),
				),
				ft.Row([
					ft.Icon(ft.Icons.CLOUD_OFF_OUTLINED, size=13, color=t.MUTED),
					ft.Text("Offline-first library", size=11, weight=ft.FontWeight.W_600, color=t.MUTED),
				], spacing=5, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				ft.Row([
					ft.Icon(ft.Icons.FOLDER_OUTLINED, size=13, color=t.MUTED),
					ft.Text(f"Exports: {EXPORTS_DIR.name}/", size=11, color=t.MUTED),
				], spacing=5, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			], spacing=6),
		)

		parts: list[ft.Control] = [
			header,
			ft.Column(nav_items, spacing=6, expand=True, scroll=ft.ScrollMode.AUTO),
		]
		if not in_sheet:
			parts.append(footer)
		return ft.Column(parts, spacing=12, expand=True)

	def open_mobile_menu(_=None):
		sheet = ft.BottomSheet(
			content=ft.Container(
				content=build_sidebar_content(in_sheet=True),
				padding=16,
				height=max(200, min(520, int((page.height or 720) * 0.78))),
				bgcolor=t.PANEL,
			),
			bgcolor=t.PANEL,
		)
		page.show_dialog(sheet)

	# ── Library View rendering ─────────────────────────────────────────────
	def _stat_card(label: str, value: int, icon_name, color: str, hint: str = "", expand=None, compact: bool = False) -> ft.Container:
		tile = 28 if compact else 38
		return ft.Container(
			content=ft.Row([
				ft.Container(
					content=ft.Icon(icon_name, size=14 if compact else 18, color=color),
					width=tile,
					height=tile,
					border_radius=9 if compact else 11,
					bgcolor=t.alpha(color, 0.14),
					alignment=ft.Alignment(0, 0),
				),
				ft.Column([
					ft.Text(str(value), size=15 if compact else 18, weight=ft.FontWeight.W_700, color=t.TEXT),
					ft.Text(label, size=10 if compact else 12, weight=ft.FontWeight.W_600, color=t.MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
					*( [ft.Text(hint, size=10, color=t.MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)] if hint and not compact else [] ),
				], spacing=0, expand=True),
			], spacing=6 if compact else 10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=8 if compact else 12, vertical=8 if compact else 10),
			bgcolor=t.PANEL,
			border_radius=12 if not compact else 10,
			border=ft.Border.all(1, t.LINE),
			expand=expand,
			width=124 if compact else None,
		)

	def render_hero():
		pal = t.for_paper(None)
		hour = datetime.now().hour
		if hour < 12:
			greeting = "Good morning"
		elif hour < 18:
			greeting = "Good afternoon"
		else:
			greeting = "Good evening"
		accent_bright = t.ACCENT_PRESETS[t.ACTIVE_ACCENT]["bright"]
		title_text = ft.Text(f"{greeting}, ready to review?", size=20, weight=ft.FontWeight.W_700, color=pal["text_primary"])
		desc_text = ft.Text(
			"Keep your reviewers, PDFs, and quizzes in one place. Study with flashcards, active recall, and mixed review — all on this device.",
			size=12, color=pal["text_secondary"],
		)
		text_col = ft.Column([
			ft.Row([
				ft.Icon(ft.Icons.CLOUD_OFF_OUTLINED, size=13, color=pal["primary_fg"]),
				ft.Text("Offline-first study hub", size=11, weight=ft.FontWeight.W_700, color=pal["primary_fg"]),
			], spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			title_text,
			desc_text,
			ft.Row([
				t.status_pill("Flashcards + spaced repetition", "success", icon=ft.Icons.STYLE_OUTLINED),
				t.status_pill("Active recall", "warn", icon=ft.Icons.PSYCHOLOGY_OUTLINED),
				t.status_pill("Printable study PDFs", "muted", icon=ft.Icons.PICTURE_AS_PDF_OUTLINED),
			], spacing=6, wrap=True),
		], spacing=8)
		art = ft.Stack([
			ft.Container(
				width=84,
				height=84,
				border_radius=22,
				bgcolor=accent_bright,
				alignment=ft.Alignment(0, 0),
				content=ft.Icon(ft.Icons.AUTO_STORIES, size=40, color=t.ink_on(accent_bright)),
			),
			ft.Container(
				width=32,
				height=32,
				border_radius=16,
				bgcolor=pal["bg_elevated"],
				border=ft.Border.all(1, pal["border_subtle"]),
				alignment=ft.Alignment(0, 0),
				right=-6,
				bottom=-4,
				content=ft.Icon(ft.Icons.LIGHTBULB_OUTLINE, size=17, color=pal["warn_fg"]),
			),
		], width=96, height=96)
		if narrow[0]:
			hero_host.visible = False
		else:
			hero_host.visible = True
			text_col.expand = True
			text_col.spacing = 8
			title_text.size = 20
			desc_text.visible = True
			hero_host.padding = ft.Padding.symmetric(horizontal=18, vertical=16)
			hero_host.content = ft.Row([text_col, art], spacing=16, vertical_alignment=ft.CrossAxisAlignment.CENTER)

	def _strip_card(icon, label, detail, on_click, tone="primary", tooltip=None):
		pal = t.for_paper(None)
		fg = pal[f"{tone}_fg"]
		_compact = narrow[0]
		return ft.Container(
			content=sr(ft.Row([
				ft.Container(
					content=ft.Icon(icon, size=16 if _compact else 18, color=fg),
					width=28 if _compact else 34,
					height=28 if _compact else 34,
					border_radius=8 if _compact else 10,
					bgcolor=pal[f"{tone}_bg"],
					alignment=ft.Alignment(0, 0),
				),
				ft.Column([
					ft.Text(label, size=12 if _compact else 13, weight=ft.FontWeight.W_700, color=pal["text_primary"], max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
					*([] if _compact else [ft.Text(detail, size=11, color=pal["text_muted"], max_lines=1, overflow=ft.TextOverflow.ELLIPSIS)]),
				], spacing=1, expand=True),
				ft.Icon(ft.Icons.CHEVRON_RIGHT, size=16 if _compact else 18, color=pal["text_muted"]),
			], spacing=8 if _compact else 10, vertical_alignment=ft.CrossAxisAlignment.CENTER), label, button=True),
			col={"xs": 12, "md": 4},
			padding=ft.Padding.symmetric(horizontal=10 if _compact else 12, vertical=6 if _compact else 10),
			bgcolor=pal["bg_surface"],
			border_radius=12,
			border=ft.Border.all(1, pal["border_subtle"]),
			ink=True,
			tooltip=tooltip or label,
			on_click=on_click,
		)

	def render_study_strip():
		cards: list[ft.Control] = []
		try:
			sess = database.get_latest_incomplete_interleaved_session()
		except Exception:
			sess = None
		if sess:
			total = len(sess.get("queue") or [])
			pos = min(int(sess.get("cursor") or 0) + 1, total)
			scope_label = "Course" if sess.get("scope_type") == "course" else "Reviewer"

			def resume_mixed(_=None, s=sess):
				if s.get("scope_type") == "course" and s.get("scope_ids"):
					cid = int(s["scope_ids"][0])
					open_course_mixed_view(cid, course_name_map().get(cid, "Course"))
					return
				ids = s.get("scope_ids") or []
				mid = ids[0] if ids else None
				if mid is None:
					queue = s.get("queue") or []
					mid = queue[0].get("material_id") if queue else None
				if mid is None:
					show_status("The mixed review source is no longer in the library.")
					return
				try:
					row = database.get_material(int(mid))
				except Exception:
					row = None
				if not row:
					show_status("The mixed review source is no longer in the library.")
					return
				open_reviewer_view(str(row[4] or ""), material_id=int(mid), initial_mode="mixed")

			cards.append(_strip_card(
				ft.Icons.SHUFFLE,
				"Resume Mixed Review",
				f"{pos} / {total} items · {scope_label}",
				resume_mixed,
				"primary",
				tooltip="Resume the latest incomplete mixed review",
			))
		try:
			due = database.get_due_cards_overview()
		except Exception:
			due = {"due": 0, "by_material": {}, "first_material_id": None}
		if due.get("due"):
			first_mid = due.get("first_material_id")

			def start_due(_=None, mid=first_mid):
				if mid is None:
					return
				try:
					row = database.get_material(int(mid))
				except Exception:
					row = None
				if not row:
					show_status("That reviewer is no longer in the library.")
					return
				open_reviewer_view(str(row[4] or ""), material_id=int(mid), initial_mode="cards")

			cards.append(_strip_card(
				ft.Icons.STYLE_OUTLINED,
				f"Due Today: {due['due']} card(s)",
				f"{len(due.get('by_material') or {})} reviewer(s) ready to review",
				start_due,
				"success",
				tooltip="Start due flashcards",
			))
		try:
			weak = (database.get_analytics_snapshot().get("weak_sections") or [None])[0]
		except Exception:
			weak = None
		if weak:
			pct = round(float(weak.get("score") or 0))
			mat_title = str(weak.get("material_title") or "Reviewer")

			def open_weak(_=None, w=weak):
				open_mixed_source(int(w["material_id"]), str(w.get("section_id") or ""))

			cards.append(_strip_card(
				ft.Icons.TRACK_CHANGES,
				"Weakest Section",
				f"{mat_title} · {pct}% recall",
				open_weak,
				"warn",
				tooltip="Jump to the weakest section",
			))
		study_strip.controls = cards
		study_strip.visible = bool(cards)

	chip_controls: dict[str, ft.Container] = {}
	_filter_defs = [
		("all", "All", ft.Icons.APPS),
		("docs", "Reviewers & PDFs", ft.Icons.DESCRIPTION_OUTLINED),
		("quizzes", "Quizzes", ft.Icons.QUIZ_OUTLINED),
	]

	def _filter_chip(key: str, label: str, icon, compact: bool = False) -> ft.Container:
		active = type_filter[0] == key
		return ft.Container(
			content=ft.Row([
				ft.Icon(icon, size=14 if compact else 15, color=t.PRIMARY if active else t.MUTED),
				ft.Text(label, size=11 if compact else 12, weight=ft.FontWeight.W_600, color=t.TEXT if active else t.MUTED),
			], spacing=4 if compact else 6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=9 if compact else 12, vertical=5 if compact else 6),
			border_radius=16,
			bgcolor=t.PRIMARY_SOFT if active else t.RAISED,
			border=ft.Border.all(1, t.PRIMARY if active else t.LINE),
			ink=True,
			tooltip=f"Filter: {label}" + (" (active)" if active else ""),
			on_click=lambda _, k=key: (type_filter.__setitem__(0, k), render_grid_only()),
		)

	def _filtered_materials() -> list[MaterialItem]:
		q = search_query[0].strip().casefold()
		cmap = course_name_map()
		out: list[MaterialItem] = []
		for item in materials_cache:
			if selected_course_id[0] is not None and item.course_id != selected_course_id[0]:
				continue
			is_quiz = _is_quiz_material(item)
			if type_filter[0] == "docs" and is_quiz:
				continue
			if type_filter[0] == "quizzes" and not is_quiz:
				continue
			if q:
				hay = " ".join([item.title, cmap.get(item.course_id or -1, ""), item.file_type]).casefold()
				if q not in hay:
					continue
			out.append(item)
		return out

	def _grid_columns() -> int:
		if narrow[0]:
			return 2
		w = page.width or 1000
		content_w = w - 260
		if content_w < 540:
			return 1
		if content_w < 900:
			return 2
		return 3

	last_cols = [_grid_columns()]

	def _build_material_card(item: MaterialItem, cmap: dict[int, str]) -> ft.Container:
		is_quiz = _is_quiz_material(item)
		badge_text, badge_color = _file_badge_label(item)
		badge_tone = "success" if badge_text == "QUIZ" else ("primary" if badge_text in {"PDF", "REVX"} else "muted")
		src = Path(item.file_path) if item.file_path else None
		rev_path = resolve_reviewer_path(item.file_path, REVIEWERS_DIR) if item.file_path else None
		missing = not ((src and src.exists()) or (rev_path and rev_path.exists()))

		chips: list[ft.Control] = [t.status_pill(badge_text, badge_tone)]
		if selected_course_id[0] is None and item.course_id is not None and item.course_id in cmap:
			chips.append(t.status_pill(cmap[item.course_id], "muted", icon=ft.Icons.FOLDER_OUTLINED))
		if missing:
			chips.append(t.status_pill("Missing file", "danger", icon=ft.Icons.LINK_OFF))
		else:
			if not is_quiz:
				due_n = _due_map.get(item.id or -1, 0)
				if due_n:
					chips.append(t.status_pill(f"{due_n} due", "success", icon=ft.Icons.STYLE_OUTLINED))
				prog = _safe_progress(item.id)
				last_mode = str(prog.get("last_mode") or "").strip()
				last_page = prog.get("last_page")
				if last_mode:
					lbl = f"Resume: {last_mode.title()}"
					if last_page and last_mode == "page":
						lbl += f" p.{last_page}"
					chips.append(t.status_pill(lbl, "muted", icon=ft.Icons.PLAY_CIRCLE_OUTLINE))

		menu_items: list[ft.PopupMenuItem] = []
		if not is_quiz and not missing:
			menu_items.append(ft.PopupMenuItem(
				content="Export printable study PDF",
				icon=ft.Icons.PICTURE_AS_PDF_OUTLINED,
				on_click=lambda _, fp=item.file_path, cid=item.course_id: open_quick_pdf_export(
					page,
					fp,
					REVIEWERS_DIR,
					EXPORTS_DIR,
					course_id=cid,
					on_status=show_status,
				),
			))
		if not missing:
			menu_items.append(ft.PopupMenuItem(
				content="Create share file",
				icon=ft.Icons.SHARE_OUTLINED,
				on_click=lambda _, m=item: share_material(m),
			))
		if _can_delete_material() and item.id is not None:
			menu_items.append(ft.PopupMenuItem(
				content="Remove from library",
				icon=ft.Icons.DELETE_OUTLINE,
				on_click=lambda _, m=item: confirm_delete_material(m),
			))
		overflow = ft.PopupMenuButton(
			icon=ft.Icons.MORE_HORIZ,
			tooltip=f"More actions for {item.title}",
			icon_color=t.MUTED,
			items=menu_items,
		)
		overflow = sr(overflow, f"More actions for {item.title}", button=True)

		icon_name = ft.Icons.QUIZ_OUTLINED if is_quiz else (
			ft.Icons.PICTURE_AS_PDF if badge_text == "PDF" else ft.Icons.DESCRIPTION_OUTLINED
		)
		_compact_card = narrow[0]
		if _compact_card:
			chips = chips[:1]
			open_btn = None
		else:
			open_btn = t.secondary_button("Open", ft.Icons.OPEN_IN_NEW, lambda _, m=item: open_material(m))
		return sr(ft.Container(
			content=ft.Column([
				ft.Container(height=4, bgcolor=badge_color),
				ft.Container(
					content=ft.Column([
						ft.Row([
							ft.Container(
								content=ft.Icon(icon_name, size=18 if _compact_card else 20, color=badge_color),
								padding=7 if _compact_card else 9,
								border_radius=10,
								bgcolor=t.alpha(badge_color, 0.14),
							),
							ft.Text(
								item.title,
								size=13 if _compact_card else 14,
								weight=ft.FontWeight.W_700,
								color=t.TEXT,
								max_lines=1,
								overflow=ft.TextOverflow.ELLIPSIS,
								expand=True,
							),
							*( [overflow] if _compact_card else [] ),
						], spacing=6 if _compact_card else 10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
						ft.Row(chips, spacing=5, wrap=True),
						*( [] if _compact_card else [ft.Row([
							open_btn,
							ft.Container(expand=True),
							overflow,
						], spacing=2, vertical_alignment=ft.CrossAxisAlignment.CENTER)] ),
					], spacing=6 if _compact_card else 10),
					padding=8 if _compact_card else 14,
				),
			], spacing=0),
			expand=True,
			bgcolor=t.PANEL,
			border_radius=14,
			border=ft.Border.all(1, t.LINE),
			clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
			ink=True,
			on_click=lambda _, m=item: open_material(m),
		), f"Open {item.title}. {badge_text}.", button=True, expand=True)

	def _build_filter_row():
		chip_controls.clear()
		_short_labels = {"all": "All", "docs": "Docs", "quizzes": "Quizzes"}
		_mobile = narrow[0]
		for key, label, icon in _filter_defs:
			chip_controls[key] = _filter_chip(key, _short_labels.get(key, label) if _mobile else label, icon, compact=_mobile)
		chips = list(chip_controls.values())
		search_field.label = "Search..." if _mobile else "Search courses, reviewers, quizzes..."
		if _mobile:
			filter_row.content = ft.Column(
				[ft.Row(chips, spacing=6), search_field],
				spacing=8,
				tight=True,
				horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
			)
		else:
			filter_row.content = ft.Row(
				[*chips, ft.Container(expand=True), ft.Container(content=search_field, width=280)],
				spacing=6,
				vertical_alignment=ft.CrossAxisAlignment.CENTER,
			)
		try:
			filter_row.update()
		except Exception:
			pass

	def _update_chip_styles():
		for key, chip in chip_controls.items():
			active = type_filter[0] == key
			if isinstance(chip.content, ft.Row):
				for child in chip.content.controls:
					if isinstance(child, ft.Icon):
						child.color = t.PRIMARY if active else t.MUTED
					elif isinstance(child, ft.Text):
						child.color = t.TEXT if active else t.MUTED
			elif isinstance(chip.content, ft.Text):
				chip.content.color = t.TEXT if active else t.MUTED
			chip.bgcolor = t.PRIMARY_SOFT if active else t.RAISED
			chip.border = ft.Border.all(1, t.PRIMARY if active else t.LINE)
			try:
				chip.update()
			except Exception:
				pass

	def render_grid_only():
		if in_subview[0]:
			return
		_update_chip_styles()
		cols = _grid_columns()
		last_cols[0] = cols
		items = _filtered_materials()
		cmap = course_name_map()
		nonlocal _due_map
		try:
			_due_map = database.get_due_cards_overview().get("by_material") or {}
		except Exception:
			_due_map = {}
		grid_area.controls.clear()

		if not items:
			searching = bool(search_query[0].strip())
			if searching:
				heading = "No matching items"
				sub = "Try clearing the search query or switching filters."
				def clear_search(_=None):
					search_field.value = ""
					search_query[0] = ""
					render_grid_only()
				action = t.secondary_button("Clear search", ft.Icons.CLEAR, clear_search)
				helper = None
			elif type_filter[0] != "all":
				heading = "No items match this filter"
				sub = "Switch back to All to see everything in this space."
				action = t.secondary_button("Show all", ft.Icons.FILTER_ALT_OFF, lambda _: (type_filter.__setitem__(0, "all"), render_grid_only()))
				helper = None
			else:
				heading = "This space is empty"
				sub = "Import a PDF or reviewer, or start a new quiz or reviewer."
				action = t.primary_button("Import PDF", ft.Icons.UPLOAD_FILE, open_import_dialog)
				helper = "Works offline. Imported files stay on this device."
			grid_area.controls.append(t.empty_state(
				ft.Icons.AUTO_STORIES,
				heading,
				sub,
				action=action,
				helper=helper,
			))
		else:
			cards = [_build_material_card(item, cmap) for item in items]
			for i in range(0, len(cards), cols):
				chunk = cards[i : i + cols]
				while len(chunk) < cols:
					chunk.append(ft.Container(expand=True))
				grid_area.controls.append(
					ft.Row(chunk, spacing=6 if narrow[0] else 12, vertical_alignment=ft.CrossAxisAlignment.START)
				)
		grid_area.update()

	def refresh_theme_controls():
		pal = t.for_paper(None)
		page.bgcolor = pal["bg_canvas"]
		sidebar_container.bgcolor = pal["bg_surface"]
		sidebar_container.border = ft.Border.all(1, pal["border_subtle"])
		topbar_card.bgcolor = pal["bg_surface"]
		topbar_card.border = ft.Border.all(1, pal["border_subtle"])
		status_bar.bgcolor = pal["bg_surface"]
		status_bar.border = ft.Border.all(1, pal["border_subtle"])
		status_text.color = pal["text_muted"]
		status_icon.color = pal["text_muted"]
		search_field.bgcolor = pal["bg_input"]
		search_field.border_color = pal["border_subtle"]
		search_field.focused_border_color = pal["primary_fg"]
		search_field.color = pal["text_primary"]
		search_field.label_style = ft.TextStyle(color=pal["text_muted"])
		search_field.hint_style = ft.TextStyle(color=pal["text_muted"])
		search_field.text_style = ft.TextStyle(color=pal["text_primary"])

	def open_appearance_dialog():
		current = t.current_appearance()
		picked = {
			"theme": current["ui_theme"],
			"accent": current["ui_accent"],
			"reader": current["reader_theme"],
		}
		preview_cards: dict[str, ft.Container] = {}
		accent_dots: dict[str, ft.Container] = {}

		def sync_cards():
			for key, card in preview_cards.items():
				selected = key == picked["theme"]
				if selected:
					border_color = t.ACCENT_PRESETS[picked["accent"]]["bright"]
				else:
					border_color = t.palette(key)["border_strong"]
				card.border = ft.Border.all(2 if selected else 1, border_color)

		def sync_dots():
			for key, dot in accent_dots.items():
				selected = key == picked["accent"]
				dot.border = ft.Border.all(3 if selected else 1, t.TEXT if selected else t.LINE)
				dot.content = ft.Icon(ft.Icons.CHECK, size=16, color=t.ink_on(t.ACCENT_PRESETS[key]["bright"])) if selected else None

		def choose_theme(key: str):
			picked["theme"] = key
			sync_cards()
			page.update()

		def choose_accent(key: str):
			picked["accent"] = key
			sync_dots()
			sync_cards()
			page.update()

		def build_preview_card(key: str, label: str):
			pal = t.palette(key)
			card = ft.Container(
				content=ft.Column([
					ft.Container(
						content=ft.Row([
							ft.Container(width=10, height=10, border_radius=5, bgcolor=pal["primary_fg"]),
							ft.Container(width=34, height=6, border_radius=3, bgcolor=pal["text_muted"]),
						], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
						padding=ft.Padding.symmetric(horizontal=8, vertical=7),
						bgcolor=pal["bg_surface"],
						border_radius=8,
						border=ft.Border.all(1, pal["border_subtle"]),
					),
					ft.Text(label, size=12, weight=ft.FontWeight.W_600, color=pal["text_primary"]),
				], spacing=6, tight=True),
				padding=10,
				border_radius=12,
				bgcolor=pal["bg_canvas"],
				border=ft.Border.all(1, pal["border_strong"]),
				width=96,
				ink=True,
				on_click=lambda _, k=key: choose_theme(k),
			)
			preview_cards[key] = card
			return sr(card, f"{label} app theme", button=True)

		card_row = ft.Row([
			build_preview_card(key, label)
			for key, label in t.APP_THEMES.items()
		], spacing=8, wrap=True)

		for key, preset in t.ACCENT_PRESETS.items():
			accent_dots[key] = ft.Container(
				width=30,
				height=30,
				border_radius=15,
				bgcolor=preset["bright"],
				alignment=ft.Alignment(0, 0),
				border=ft.Border.all(1, t.LINE),
				ink=True,
				on_click=lambda _, k=key: choose_accent(k),
			)
		dot_row = ft.Row([
			sr(accent_dots[key], f"{preset['label']} accent", button=True)
			for key, preset in t.ACCENT_PRESETS.items()
		], spacing=8, wrap=True)

		reader_dd = t.dropdown(
			"Default reader theme",
			value=picked["reader"],
			options=[
				ft.dropdown.Option(key, label)
				for key, label in t.READER_THEMES.items()
			],
			width=t.dialog_content_width(page, 420),
		)
		sync_cards()
		sync_dots()

		def apply_appearance(_=None):
			t.save_theme(
				ui_theme=picked["theme"],
				accent=picked["accent"],
				reader=reader_dd.value or picked["reader"],
			)
			t.apply_theme(page)
			refresh_theme_controls()
			try:
				page.pop_dialog()
			except Exception:
				pass
			show_status("Appearance saved.")
			render_library()

		body = ft.Column([
			ft.Row([
				ft.Icon(ft.Icons.PALETTE_OUTLINED, size=16, color=t.PRIMARY),
				ft.Text("App theme", size=13, weight=ft.FontWeight.W_600, color=t.TEXT),
			], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			card_row,
			ft.Row([
				ft.Icon(ft.Icons.COLOR_LENS_OUTLINED, size=16, color=t.PRIMARY),
				ft.Text("Accent color", size=13, weight=ft.FontWeight.W_600, color=t.TEXT),
			], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			dot_row,
			reader_dd,
		], spacing=10, tight=True, width=t.dialog_content_width(page, 420))
		page.show_dialog(t.dialog_shell(
			"Appearance",
			body,
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.primary_button("Apply theme", ft.Icons.CHECK, apply_appearance),
			],
		))
		page.update()

	def render_library():
		if in_subview[0]:
			return
		cmap = course_name_map()
		active_title = "All Materials" if selected_course_id[0] is None else cmap.get(selected_course_id[0], "Course")
		active_course = next((c for c in courses_cache if c.id == selected_course_id[0]), None)

		sidebar_container.visible = not narrow[0]
		if not narrow[0]:
			sidebar_container.content = build_sidebar_content(in_sheet=False)

		if narrow[0]:
			topbar_row.controls = [
				t.icon_button(ft.Icons.MENU, "Courses & menu", open_mobile_menu, color=t.TEXT),
				sr_heading(ft.Text(active_title, size=18, weight=ft.FontWeight.W_700, color=t.TEXT, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS), level=1),
			]
			topbar_actions_row.controls = [
				t.icon_button(ft.Icons.UPLOAD_FILE, "Import file", open_import_dialog, color=t.TEXT),
				t.icon_button(ft.Icons.QUIZ_OUTLINED, "New quiz", open_new_quiz_dialog, color=t.TEXT),
				*(
					[sr(t.icon_button(ft.Icons.SHUFFLE, f"Mixed Review — {active_course.name}", lambda _: open_course_mixed_view(active_course.id, active_course.name), color=t.PRIMARY), f"Mixed Review — {active_course.name}", button=True, tooltip=f"Mixed Review — {active_course.name}")]
					if active_course is not None
					else []
				),
				t.primary_button("New Reviewer", ft.Icons.ADD, handle_new_reviewer),
			]
			topbar_host.controls = [topbar_row, topbar_actions_row]
		else:
			topbar_row.controls = [
				sr_heading(ft.Text(active_title, size=20, weight=ft.FontWeight.W_700, color=t.TEXT, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS), level=1),
				*(
					[t.tonal_button("Mixed Review", ft.Icons.SHUFFLE, lambda _: open_course_mixed_view(active_course.id, active_course.name), tooltip=f"Mixed Review — {active_course.name}")]
					if active_course is not None
					else []
				),
				ft.Container(width=8),
				t.ghost_button("Backup", ft.Icons.BACKUP_OUTLINED, open_backup_dialog),
				t.ghost_button("Import", ft.Icons.UPLOAD_FILE, open_import_dialog),
				t.secondary_button("New Quiz", ft.Icons.QUIZ_OUTLINED, open_new_quiz_dialog),
				t.primary_button("New Reviewer", ft.Icons.ADD, handle_new_reviewer),
			]
			topbar_host.controls = [topbar_row]

		total_quizzes = sum(1 for m in materials_cache if _is_quiz_material(m))
		total_docs = len(materials_cache) - total_quizzes
		try:
			due_total = int(database.get_due_cards_overview().get("due") or 0)
		except Exception:
			due_total = 0
		render_hero()
		_narrow_stats = narrow[0]
		try:
			main_panel.spacing = 8 if _narrow_stats else 12
		except NameError:
			pass
		stats_row.wrap = False
		stats_row.scroll = ft.ScrollMode.AUTO if _narrow_stats else None
		stats_row.spacing = 8 if _narrow_stats else 10
		stats_row.controls = [
			_stat_card("Courses", len(courses_cache), ft.Icons.FOLDER_OUTLINED, t.PRIMARY, "Study spaces", expand=None if _narrow_stats else True, compact=_narrow_stats),
			_stat_card("Reviewers & PDFs", total_docs, ft.Icons.DESCRIPTION_OUTLINED, t.WARN, "Notes, PDFs, and reviewers", expand=None if _narrow_stats else True, compact=_narrow_stats),
			_stat_card("Quizzes", total_quizzes, ft.Icons.QUIZ_OUTLINED, t.SUCCESS, "Practice question sets", expand=None if _narrow_stats else True, compact=_narrow_stats),
			_stat_card("Due today", due_total, ft.Icons.STYLE_OUTLINED, t.DANGER if due_total else t.MUTED, "Cards ready to review", expand=None if _narrow_stats else True, compact=_narrow_stats),
		]
		if db_error[0]:
			pal = t.for_paper(None)
			error_banner.content = ft.Row([
				ft.Icon(ft.Icons.ERROR_OUTLINE, size=16, color=pal["danger_fg"]),
				ft.Text(db_error[0], size=12, color=pal["danger_fg"], expand=True),
				ft.TextButton(
					"Retry",
					on_click=lambda _: (refresh_data(), render_library()),
					style=ft.ButtonStyle(color=pal["danger_fg"]),
				),
			], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
			error_banner.padding = ft.Padding.symmetric(horizontal=12, vertical=6)
			error_banner.border_radius = 10
			error_banner.bgcolor = pal["danger_bg"]
			error_banner.border = ft.Border.all(1, pal["danger_fg"])
			error_banner.visible = True
		else:
			error_banner.visible = False
		status_bar.visible = (not narrow[0]) or (status_text.value or "").strip() not in ("", "Ready.")
		_build_filter_row()
		render_study_strip()
		render_grid_only()
		page.update()

	def on_search_change(event):
		search_query[0] = event.control.value or ""
		render_grid_only()

	search_field.on_change = on_search_change

	def on_resize(_=None):
		if in_subview[0]:
			return
		was_narrow = narrow[0]
		narrow[0] = (page.width or 1000) < 760
		if narrow[0] != was_narrow or _grid_columns() != last_cols[0]:
			render_library()

	page.on_resize = on_resize

	main_panel = ft.Column(
		[
			topbar_card,
			error_banner,
			hero_host,
			stats_row,
			filter_row,
			study_strip,
			grid_area,
			status_bar,
		],
		expand=True,
		spacing=12,
		horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
	)

	root_shell = ft.Row(
		[sidebar_container, main_panel],
		expand=True,
		spacing=12,
		vertical_alignment=ft.CrossAxisAlignment.STRETCH,
	)

	page.add(root_shell)
	refresh_data()
	render_library()


if __name__ == "__main__":
	ft.run(main)