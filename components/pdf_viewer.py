import asyncio
from difflib import SequenceMatcher
from pathlib import Path
import re
import sys

import flet as ft

import theme as t
from components.accessibility import sr, sr_heading
from components.interleaved_session import InterleavedController, load_course_documents
from components.study_modes import (
	BlurtController,
	ClozeController,
	CornellController,
	FeynmanController,
	FlashcardsController,
	PomodoroController,
	SQ3RController,
	open_pdf_export_dialog,
)
from database import (
	add_material,
	get_courses,
	get_material,
	get_material_progress,
	get_materials,
	get_quizzes,
	update_material_progress,
)
from file_handler import (
	DocumentSection,
	HIGHLIGHT_COLORS,
	HighlightEntry,
	ParsedDocument,
	SUPPORTED_REVIEW_MODES,
	append_question_to_quiz,
	get_pdf_outline,
	get_pdf_page_count,
	get_pdf_page_size,
	new_id,
	parse_document,
	pdf_render_available,
	python_index_from_utf16_offset,
	render_pdf_page_png,
	resolve_source_pdf,
	save_quiz,
	save_reviewer,
	unique_file_path,
)

_MODE_META = [
	("page", "Document / PDF", ft.Icons.PICTURE_AS_PDF),
	("study", "Study Notes", ft.Icons.AUTO_STORIES),
	("cloze", "Cloze Recall", ft.Icons.PSYCHOLOGY_OUTLINED),
	("cornell", "Cornell Notes", ft.Icons.VIEW_COLUMN_OUTLINED),
	("cards", "Flashcards", ft.Icons.STYLE_OUTLINED),
	("mixed", "Mixed Review", ft.Icons.SHUFFLE),
	("blurt", "Blurting", ft.Icons.RECORD_VOICE_OVER_OUTLINED),
	("feynman", "Feynman Mode", ft.Icons.SCHOOL_OUTLINED),
	("sq3r", "SQ3R", ft.Icons.MENU_BOOK_OUTLINED),
]
_VALID_MODES = {mode_id for mode_id, _, _ in _MODE_META}

# Study modes grouped by learning stage (Read / Practice / Explain).
_MODE_GROUPS = [
	("Read", ("page", "study", "cornell", "sq3r")),
	("Practice", ("cloze", "cards", "mixed")),
	("Explain", ("blurt", "feynman")),
]


def empty_document(file_path: str = "", preferred_mode: str = "study") -> ParsedDocument:
	base_name = Path(file_path).stem if file_path else "Untitled reviewer"
	document = ParsedDocument(
		base_name,
		"REVX",
		[DocumentSection("Section 1", ["Start writing your notes here."])],
		preferred_mode=preferred_mode if preferred_mode in SUPPORTED_REVIEW_MODES else "study",
	)
	document.sync_annotations()
	return document


def resolve_reviewer_path(file_path: str, reviewers_dir: Path) -> Path:
	if not file_path:
		return reviewers_dir / "Untitled reviewer.revx"
	path = Path(file_path)
	if path.suffix.lower() == ".pdf":
		return path.with_suffix(".revx")
	return path


def load_best_document(file_path: str, reviewer_path: Path) -> tuple[ParsedDocument, bool, str]:
	"""Load the companion .revx if available, otherwise fall back to file_path."""
	if not file_path:
		return empty_document(""), False, "Ready to create a new reviewer."

	candidates: list[tuple[Path, str]] = []
	if reviewer_path.exists():
		candidates.append((reviewer_path, f"Loaded saved reviewer: {reviewer_path.name}."))
	source_path = Path(file_path)
	if source_path != reviewer_path and source_path.exists():
		candidates.append((source_path, "Ready to review."))

	errors: list[str] = []
	for path, message in candidates:
		try:
			document = parse_document(str(path))
			if not document.source_pdf and source_path.suffix.lower() == ".pdf":
				document.source_pdf = source_path.name
			document.sync_annotations()
			if errors:
				message = f"{errors[0]} Falling back to {path.name}."
			return document, True, message
		except (OSError, ValueError) as error:
			errors.append(f"Could not open {path.name}: {error}")

	if errors:
		return empty_document(file_path), False, " ".join(errors)
	return empty_document(file_path), False, "File not found. Started a new reviewer."


def _remap_lines_and_ids(
	base_lines: list[str],
	base_ids: list[str],
	new_lines: list[str],
) -> list[str]:
	"""Keep stable line IDs on equal and paired edited lines."""
	result = [""] * len(new_lines)
	matcher = SequenceMatcher(None, base_lines, new_lines, autojunk=False)
	for tag, i1, i2, j1, j2 in matcher.get_opcodes():
		if tag == "equal":
			for offset in range(i2 - i1):
				result[j1 + offset] = base_ids[i1 + offset]
		elif tag == "replace":
			paired = min(i2 - i1, j2 - j1)
			for offset in range(paired):
				result[j1 + offset] = base_ids[i1 + offset]
			for offset in range(paired, j2 - j1):
				result[j1 + offset] = new_id("ln")
		elif tag == "insert":
			for offset in range(j2 - j1):
				result[j1 + offset] = new_id("ln")
	return [lid or new_id("ln") for lid in result]


def _build_line_spans(
	line: str,
	entries: list[HighlightEntry],
	search_ranges: list[tuple[int, int]],
	active_search_range: tuple[int, int] | None,
	paper_cfg: dict,
) -> list[ft.TextSpan] | None:
	"""Boundary-sweep merge of full-line highlights, partial highlights, and search matches."""
	if not line:
		return None
	is_dark = paper_cfg["dark"]
	text_color = paper_cfg["text"]
	line_len = len(line)
	partials = [
		e for e in entries
		if not e.is_full_line and e.start is not None and e.end is not None and 0 <= e.start < e.end <= line_len
	]
	full_entries = [e for e in entries if e.is_full_line]
	if not partials and not search_ranges and active_search_range is None:
		return None

	cuts = {0, line_len}
	for e in partials:
		cuts.add(e.start)
		cuts.add(e.end)
	for s, e in search_ranges:
		cuts.add(max(0, min(s, line_len)))
		cuts.add(max(0, min(e, line_len)))
	if active_search_range:
		cuts.add(max(0, min(active_search_range[0], line_len)))
		cuts.add(max(0, min(active_search_range[1], line_len)))
	sorted_cuts = sorted(cuts)

	full_bg = None
	if full_entries:
		pal = t.HIGHLIGHT_PALETTE.get(full_entries[-1].color, t.HIGHLIGHT_PALETTE["yellow"])
		full_bg = pal[1] if is_dark else pal[0]

	raw_segments: list[tuple[str, str | None, bool]] = []
	for a, b in zip(sorted_cuts, sorted_cuts[1:]):
		if a >= b:
			continue
		bg = full_bg
		bold = bool(full_entries)
		for p in partials:
			if p.start <= a and b <= p.end:
				pal = t.HIGHLIGHT_PALETTE.get(p.color, t.HIGHLIGHT_PALETTE["yellow"])
				bg = pal[1] if is_dark else pal[0]
				bold = True
		for s, e in search_ranges:
			if s <= a and b <= e:
				bg = t.alpha(t.PRIMARY, 0.28)
		if active_search_range and active_search_range[0] <= a and b <= active_search_range[1]:
			bg = t.alpha(t.PRIMARY, 0.62)
			bold = True
		chunk = line[a:b]
		if raw_segments and raw_segments[-1][1] == bg and raw_segments[-1][2] == bold:
			prev_text, _, _ = raw_segments[-1]
			raw_segments[-1] = (prev_text + chunk, bg, bold)
		else:
			raw_segments.append((chunk, bg, bold))

	return [
		ft.TextSpan(
			text=chunk,
			style=ft.TextStyle(
				bgcolor=bg,
				color=text_color,
				weight=ft.FontWeight.W_600 if bold else ft.FontWeight.W_400,
			),
		)
		for chunk, bg, bold in raw_segments
	]


def _color_swatch(color_name: str, selected: bool, on_click, size: int = 20, ink: str | None = None) -> ft.Container:
	accent = t.HIGHLIGHT_PALETTE.get(color_name, t.HIGHLIGHT_PALETTE["yellow"])[2]
	ink = ink or t.TEXT
	return ft.Container(
		width=size,
		height=size,
		border_radius=size // 2,
		bgcolor=accent,
		border=ft.Border.all(2.5 if selected else 1, ink if selected else t.alpha(ink, 0.35)),
		tooltip=f"{color_name.title()} highlight",
		ink=True,
		on_click=on_click,
	)


def build_view(
	page: ft.Page,
	file_path: str = "",
	on_close=None,
	material_id: int | None = None,
	initial_mode: str | None = None,
	initial_section_id: str | None = None,
) -> ft.Control:
	assets_dir = Path(__file__).parent.parent / "assets"
	reviewers_dir = assets_dir / "reviewers"
	exports_dir = assets_dir / "exports"
	quizzes_dir = assets_dir / "quizzes"
	reviewer_path = resolve_reviewer_path(file_path, reviewers_dir)
	has_target_path = bool(file_path)

	document, loaded_existing, initial_status = load_best_document(file_path, reviewer_path)
	source_pdf = resolve_source_pdf(file_path, reviewer_path, document)
	missing_pdf_notice = source_pdf is None and bool(document.source_pdf)
	if missing_pdf_notice:
		initial_status = "PDF file not bundled — re-link source PDF."
	render_ok, render_hint = pdf_render_available()
	pdf_available = source_pdf is not None and render_ok
	pdf_page_count = 0
	pdf_outline: list[tuple[str, int]] = []
	if source_pdf is not None and render_ok:
		try:
			pdf_page_count = get_pdf_page_count(str(source_pdf))
			pdf_outline = get_pdf_outline(str(source_pdf))
		except Exception:
			pdf_available = False
			pdf_page_count = 0
			pdf_outline = []

	saved_progress = get_material_progress(material_id) if material_id is not None else {
		"last_page": 1,
		"last_mode": "",
		"last_section_id": None,
	}

	def _max_pages() -> int:
		if pdf_page_count > 0:
			return pdf_page_count
		if document.is_paginated:
			return len(document.sections)
		return max(1, len(document.sections))

	def _mode_available(mode: str | None) -> bool:
		return mode in _VALID_MODES and (mode != "page" or pdf_available)

	def _resolve_initial_mode() -> str:
		if _mode_available(initial_mode):
			return initial_mode
		last_mode = str(saved_progress.get("last_mode") or "").strip().lower()
		if _mode_available(last_mode):
			return last_mode
		if _mode_available(document.preferred_mode):
			return document.preferred_mode
		if pdf_available:
			return "page"
		return "study"

	narrow = [(page.width or 1000) < 760]
	last_resize_width = [page.width or 1000]
	is_closed = [False]
	dirty = [False]

	view_mode = [_resolve_initial_mode()]
	edit_mode = [not loaded_existing and view_mode[0] == "study"]
	show_all_sections = [not document.is_paginated]
	highlighter_mode = [False]
	active_color = ["yellow"]
	paper_theme_key = [t.reader_theme()]
	font_size = [15 if not narrow[0] else 16]
	zoom_percent = [100]
	current_page = [max(1, min(saved_progress["last_page"], _max_pages()))]
	drawer_open = [False]
	drawer_tab = ["outline"]
	highlight_filter = ["all"]
	expanded_partial_ids: set[str] = set()
	section_edit_baselines: dict[int, tuple[list[str], list[str], dict[str, tuple[int | None, int | None, str]]]] = {}
	content_field_refs: dict[int, ft.TextField] = {}
	png_cache: dict[tuple[int, int, int], bytes] = {}
	render_token = [0]
	selection_apply_token = [0]

	# Search state
	search_open = [False]
	search_query = [""]
	search_matches: list[tuple[DocumentSection, int, int, int]] = []
	search_index = [0]

	# Strategy controllers
	cloze_ctrl = ClozeController()
	cornell_ctrl = CornellController()
	cards_ctrl = FlashcardsController(page, material_id)
	mixed_material_key = material_id if material_id is not None else 0
	mixed_extra_docs: dict[int, ParsedDocument] = {}

	if initial_section_id:
		_target_section = next((sec for sec in document.sections if sec.id == initial_section_id), None)
		if _target_section is not None and document.is_paginated and _target_section.page_number:
			current_page[0] = max(1, min(int(_target_section.page_number), _max_pages()))
	blurt_ctrl = BlurtController(page, material_id)
	feynman_ctrl = FeynmanController(page, material_id)
	sq3r_ctrl = SQ3RController(
		page,
		material_id,
		quizzes_dir=quizzes_dir,
		course_id_getter=lambda: _current_course_id(),
	)

	def material_mixed_documents() -> dict[int, ParsedDocument]:
		docs: dict[int, ParsedDocument] = dict(mixed_extra_docs)
		docs[mixed_material_key] = document
		return docs

	def section_has_mix_items(section: DocumentSection) -> bool:
		return any((entry.quote or "").strip() for entry in section.entries)

	mixed_ctrl = InterleavedController(
		material_mixed_documents,
		scope_type="material",
		on_open_section=lambda mid, sid: jump_to_mixed_source(sid, mid),
		on_switch_to_cards=lambda: set_view_mode("cards"),
		on_switch_to_cloze=lambda: set_view_mode("cloze"),
		on_pull_course=lambda: pull_course_into_mix(),
		on_change_sections=lambda: open_mix_sections_dialog(),
	)

	# Preserve & restore page-level handlers cleanly
	prev_on_resize = page.on_resize
	prev_on_keyboard = page.on_keyboard_event

	# ── Shared controls ────────────────────────────────────────────────────
	status = ft.Text(initial_status, color=t.MUTED, size=13, expand=True)

	# Inline save-state chip: Saved / Unsaved changes / N highlights need relinking.
	_dark_pal = t.for_paper(None)
	save_dot = ft.Container(width=8, height=8, border_radius=4, bgcolor=_dark_pal["success_fg"])
	save_text = ft.Text("Saved", size=11, weight=ft.FontWeight.W_600, color=_dark_pal["success_fg"])
	save_chip = ft.Container(
		content=ft.Row([save_dot, save_text], spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		padding=ft.Padding.symmetric(horizontal=9, vertical=4),
		border_radius=20,
		bgcolor=_dark_pal["success_bg"],
		border=ft.Border.all(1, _dark_pal["success_fg"]),
		tooltip="Save state",
	)

	title_field = t.text_field("Reviewer title", value=document.title, expand=True, dense=True)
	page_input = ft.TextField(
		value=str(current_page[0]),
		width=58,
		dense=True,
		text_align=ft.TextAlign.CENTER,
		border_color=t.LINE,
		bgcolor=t.RAISED,
		filled=True,
	)
	page_total_label = ft.Text(f"/ {_max_pages()}", color=t.MUTED, size=13)
	zoom_label = ft.Text(f"{zoom_percent[0]}%", color=t.TEXT, size=13, width=48, text_align=ft.TextAlign.CENTER)
	font_base = 15 if not narrow[0] else 16
	font_size[0] = font_base

	search_field = t.text_field("Find in document...", dense=True, expand=True)
	search_count_label = ft.Text("", color=t.MUTED, size=12)
	search_bar = ft.Container(
		visible=False,
		content=ft.Row([
			ft.Icon(ft.Icons.SEARCH, size=18, color=t.MUTED),
			search_field,
			search_count_label,
			t.icon_button(ft.Icons.KEYBOARD_ARROW_UP, "Previous match", lambda _: jump_to_match(search_index[0] - 1)),
			t.icon_button(ft.Icons.KEYBOARD_ARROW_DOWN, "Next match", lambda _: jump_to_match(search_index[0] + 1)),
			t.icon_button(ft.Icons.CLOSE, "Close search", lambda _: toggle_search()),
		], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		padding=ft.Padding.symmetric(horizontal=12, vertical=6),
		bgcolor=t.PANEL,
		border_radius=12,
		border=ft.Border.all(1, t.LINE),
	)

	
	header_row = ft.Row(spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER)
	header_actions_row = ft.Row(spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
	header_host = ft.Column([header_row], spacing=8)
	sub_toolbar = ft.Container(
		padding=ft.Padding.symmetric(horizontal=14, vertical=8),
		bgcolor=t.PANEL,
		border_radius=12,
		border=ft.Border.all(1, t.LINE),
	)
	content_area = ft.Column(
		spacing=12,
		expand=True,
		scroll=ft.ScrollMode.AUTO,
		horizontal_alignment=ft.CrossAxisAlignment.CENTER,
	)
	page_image_holder = ft.Container(alignment=ft.Alignment(0, 0), padding=8)
	page_note_field = ft.TextField(
		label="Page note",
		multiline=True,
		min_lines=2,
		max_lines=5,
		filled=True,
		bgcolor=t.RAISED,
		border_color=t.LINE,
		focused_border_color=t.PRIMARY,
		expand=True,
	)
	page_view_scroll_h = ft.Row([page_image_holder], scroll=ft.ScrollMode.AUTO, alignment=ft.MainAxisAlignment.CENTER)
	page_view_container = ft.Column(
		spacing=12,
		expand=True,
		scroll=ft.ScrollMode.AUTO,
		horizontal_alignment=ft.CrossAxisAlignment.CENTER,
	)
	drawer_container = ft.Container(
		width=320,
		visible=False,
		bgcolor=t.PANEL,
		border_radius=14,
		border=ft.Border.all(1, t.LINE),
		padding=12,
	)
	highlight_badge = ft.Text("", size=11, color=t.PRIMARY, weight=ft.FontWeight.W_600)

	def set_status(message: str, update_now: bool = False):
		status.value = message
		if update_now:
			try:
				status.update()
			except Exception:
				pass

	def refresh_save_chip(update_now: bool = False):
		if dirty[0]:
			orphans = count_total_orphans()
			if orphans > 0:
				label, tone = f"{orphans} highlight(s) need relinking", "danger"
			else:
				label, tone = "Unsaved changes", "warn"
		else:
			label, tone = "Saved", "success"
		fg = _dark_pal[f"{tone}_fg"]
		save_text.value = label
		save_text.color = fg
		save_dot.bgcolor = fg
		save_chip.bgcolor = _dark_pal[f"{tone}_bg"]
		save_chip.border = ft.Border.all(1, fg)
		if update_now:
			try:
				save_chip.update()
			except Exception:
				pass

	def set_dirty(flag: bool = True, update_now: bool = False):
		dirty[0] = flag
		refresh_save_chip(update_now=update_now)

	pomodoro = PomodoroController(
		page,
		material_id=material_id,
		get_mode=lambda: view_mode[0],
		initial_preset=document.pomodoro_preset,
		on_preset_change=lambda preset: (setattr(document, "pomodoro_preset", preset), set_dirty(True, update_now=True)),
		on_status=lambda msg: set_status(msg, update_now=True),
	)

	def _section_for_page(page_num: int) -> DocumentSection | None:
		for sec in document.sections:
			if sec.page_number == page_num:
				return sec
		if 1 <= page_num <= len(document.sections):
			return document.sections[page_num - 1]
		return document.sections[0] if document.sections else None

	def persist_progress():
		if material_id is None:
			return
		active_sec = _section_for_page(current_page[0])
		try:
			update_material_progress(
				material_id,
				last_page=current_page[0],
				last_mode=view_mode[0],
				last_section_id=active_sec.id if active_sec else None,
			)
		except Exception:
			pass

	def capture_edit_baselines():
		section_edit_baselines.clear()
		for section in document.sections:
			section.ensure_line_ids()
			section_edit_baselines[id(section)] = (
				list(section.content),
				list(section.line_ids),
				{e.id: (e.start, e.end, e.quote) for e in section.entries},
			)

	if edit_mode[0]:
		capture_edit_baselines()

	def reconcile_section_entries(section: DocumentSection) -> int:
		section.ensure_line_ids()
		baseline = section_edit_baselines.get(id(section))
		base_lines = baseline[0] if baseline else []
		base_ids = baseline[1] if baseline else []
		base_map = dict(zip(base_ids, base_lines))
		id_to_text = dict(zip(section.line_ids, section.content))
		orphaned = 0
		for entry in section.entries:
			if entry.line_id not in id_to_text:
				orphaned += 1
				continue
			new_text = id_to_text[entry.line_id]
			if entry.is_full_line:
				continue
			if base_map.get(entry.line_id) == new_text and entry.start is not None and entry.end is not None and entry.end <= len(new_text):
				continue
			if entry.start is not None and entry.end is not None and 0 <= entry.start < entry.end <= len(new_text) and new_text[entry.start:entry.end] == entry.quote:
				continue
			if entry.quote:
				pos = new_text.find(entry.quote)
				if pos >= 0 and new_text.find(entry.quote, pos + 1) < 0:
					entry.start = pos
					entry.end = pos + len(entry.quote)
					continue
			orphaned += 1
		return orphaned

	def prune_orphaned_entries() -> int:
		removed = 0
		for section in document.sections:
			section.ensure_line_ids()
			id_to_text = dict(zip(section.line_ids, section.content))
			kept: list[HighlightEntry] = []
			for entry in section.entries:
				if entry.line_id not in id_to_text:
					removed += 1
					continue
				text = id_to_text[entry.line_id]
				if entry.is_full_line:
					entry.quote = text
					kept.append(entry)
					continue
				if entry.quote:
					pos = text.find(entry.quote)
					if entry.start is not None and entry.end is not None and 0 <= entry.start < entry.end <= len(text) and text[entry.start:entry.end] == entry.quote:
						kept.append(entry)
						continue
					if pos >= 0 and text.find(entry.quote, pos + 1) < 0:
						entry.start = pos
						entry.end = pos + len(entry.quote)
						kept.append(entry)
						continue
				elif entry.start is not None and entry.end is not None and 0 <= entry.start < entry.end <= len(text):
					entry.quote = text[entry.start:entry.end]
					kept.append(entry)
					continue
				removed += 1
			section.entries = kept
		return removed

	def count_total_orphans() -> int:
		return sum(reconcile_section_entries(sec) for sec in document.sections)

	refresh_save_chip()

	def refresh_badge():
		count = document.annotation_count()
		highlight_badge.value = str(count) if count else ""

	def _current_course_id() -> int | None:
		if material_id is None:
			return None
		mat = get_material(material_id)
		return mat[1] if mat else None

	# ── Cleanup & close ────────────────────────────────────────────────────
	def finalize_close(_=None):
		is_closed[0] = True
		render_token[0] += 1
		pomodoro.dispose()
		blurt_ctrl.dispose()
		feynman_ctrl.dispose()
		sq3r_ctrl.dispose()
		persist_progress()
		page.on_resize = prev_on_resize
		page.on_keyboard_event = prev_on_keyboard
		if on_close:
			on_close(None)

	def request_close(_=None):
		if not dirty[0]:
			finalize_close()
			return

		def save_and_close(_):
			page.pop_dialog()
			perform_save(on_success=finalize_close)

		def discard_and_close(_):
			page.pop_dialog()
			finalize_close()

		page.show_dialog(t.dialog_shell(
			"Unsaved changes",
			ft.Text("You have unsaved highlights, notes, cues, cards, or edits. Save before leaving?", color=t.MUTED, width=t.dialog_content_width(page, 360)),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.danger_button("Discard", ft.Icons.DELETE_OUTLINE, discard_and_close),
				t.primary_button("Save & back", ft.Icons.SAVE, save_and_close),
			],
		))

	# ── Save & reload ──────────────────────────────────────────────────────
	def _write_reviewer_to_disk(on_success=None):
		nonlocal reviewer_path, has_target_path
		document.title = (title_field.value or "").strip() or (document.title or "").strip() or "Untitled reviewer"
		for section in document.sections:
			section.ensure_line_ids()
			id_to_text = dict(zip(section.line_ids, section.content))
			for entry in section.entries:
				entry.note = entry.note.strip()
				if entry.is_full_line and entry.line_id in id_to_text:
					entry.quote = id_to_text[entry.line_id]
			section.cue_questions = [q.strip() for q in section.cue_questions if q.strip()]
			section.summary = section.summary.strip()
		document.page_notes = {k: v.strip() for k, v in document.page_notes.items() if v.strip()}
		document.sync_annotations()
		try:
			target_path = (
				reviewer_path
				if has_target_path
				else unique_file_path(reviewers_dir, document.title, ".revx", fallback="Untitled reviewer")
			)
			save_reviewer(document, str(target_path))
			reviewer_path = target_path
			has_target_path = True
			set_dirty(False)
			if edit_mode[0]:
				capture_edit_baselines()
			persist_progress()
			set_status(f"Saved reviewer to {reviewer_path.name}.")
			if on_success:
				on_success()
				return
		except OSError as error:
			set_status(f"Save failed: {error}")
		refresh_badge()
		if not is_closed[0]:
			page.update()

	def perform_save(_=None, on_success=None):
		orphans = count_total_orphans()
		if orphans > 0:
			def confirm_prune(_):
				page.pop_dialog()
				prune_orphaned_entries()
				_write_reviewer_to_disk(on_success=on_success)

			page.show_dialog(t.dialog_shell(
				"Remove unlinked highlights?",
				ft.Text(
					f"{orphans} highlight(s)/note(s) were attached to deleted or rewritten text and can no longer be linked. Remove them and save?",
					color=t.MUTED,
					width=t.dialog_content_width(page, 360),
				),
				[
					t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
					t.danger_button("Remove & save", ft.Icons.SAVE, confirm_prune),
				],
			))
			return
		_write_reviewer_to_disk(on_success=on_success)

	def _do_reload():
		nonlocal document, source_pdf, pdf_available, pdf_page_count, pdf_outline
		target = file_path or (str(reviewer_path) if reviewer_path.exists() else "")
		document, _, message = load_best_document(target, reviewer_path)
		source_pdf = resolve_source_pdf(file_path, reviewer_path, document)
		png_cache.clear()
		if source_pdf is not None and render_ok:
			try:
				pdf_page_count = get_pdf_page_count(str(source_pdf))
				pdf_outline = get_pdf_outline(str(source_pdf))
				pdf_available = True
			except Exception:
				pdf_available = False
				pdf_page_count = 0
				pdf_outline = []
		else:
			pdf_available = False
			pdf_page_count = 0
			pdf_outline = []
		title_field.value = document.title
		current_page[0] = max(1, min(current_page[0], _max_pages()))
		expanded_partial_ids.clear()
		content_field_refs.clear()
		mixed_extra_docs.clear()
		mixed_ctrl.reset()
		cards_ctrl.reset()
		feynman_ctrl.reset()
		sq3r_ctrl.reset()
		blurt_ctrl.reset()
		cloze_ctrl.reset()
		cornell_ctrl.reset()
		set_dirty(False)
		if edit_mode[0]:
			capture_edit_baselines()
		else:
			section_edit_baselines.clear()
		if search_query[0]:
			run_search(search_query[0], jump=False)
		set_status(message)
		render_all()

	def request_reload(_=None):
		if not dirty[0]:
			_do_reload()
			return

		def confirm_reload(_):
			page.pop_dialog()
			_do_reload()

		page.show_dialog(t.dialog_shell(
			"Discard unsaved changes?",
			ft.Text("Reloading from disk will discard your unsaved changes.", color=t.MUTED, width=t.dialog_content_width(page, 360)),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.danger_button("Discard & reload", ft.Icons.REFRESH, confirm_reload),
			],
		))

	def on_title_change(event):
		value = (event.control.value or "").strip()
		if value:
			document.title = value
		set_dirty(True, update_now=True)

	title_field.on_change = on_title_change

	# ── Search / Find ──────────────────────────────────────────────────────
	def run_search(query: str, jump: bool = True):
		search_query[0] = query
		search_matches.clear()
		search_index[0] = 0
		needle = query.strip()
		if needle:
			pattern = re.compile(re.escape(needle), re.IGNORECASE)
			for section in document.sections:
				for line_idx, line in enumerate(section.content):
					for match in pattern.finditer(line):
						search_matches.append((section, line_idx, match.start(), match.end()))
		if search_matches:
			search_count_label.value = f"1 of {len(search_matches)}"
			if jump:
				jump_to_match(0)
				return
		elif needle:
			search_count_label.value = "0 matches"
		else:
			search_count_label.value = ""
		render_content_only()

	def jump_to_match(idx: int):
		if not search_matches:
			return
		search_index[0] = idx % len(search_matches)
		search_count_label.value = f"{search_index[0] + 1} of {len(search_matches)}"
		sec, line_idx, _, _ = search_matches[search_index[0]]
		if view_mode[0] == "page" and sec.page_number:
			current_page[0] = sec.page_number
			set_status(f"Match on Page {sec.page_number}: {sec.content[line_idx][:70]}")
			render_all()
			return
		if view_mode[0] not in {"study", "page"}:
			view_mode[0] = "study"
		if document.is_paginated and not show_all_sections[0] and sec.page_number:
			current_page[0] = sec.page_number
		render_all()
		_schedule_scroll(f"line-{sec.line_ids[line_idx]}")

	def toggle_search(_=None, force_open: bool = False):
		search_open[0] = True if force_open else (not search_open[0])
		search_bar.visible = search_open[0]
		if search_open[0]:
			page.update()
			try:
				search_field.focus()
			except Exception:
				pass
		else:
			search_query[0] = ""
			search_field.value = ""
			search_matches.clear()
			search_count_label.value = ""
			render_content_only()

	search_field.on_change = lambda e: run_search(e.control.value, jump=True)
	search_field.on_submit = lambda _: jump_to_match(search_index[0] + 1)

	def _schedule_scroll(scroll_key: str):
		async def _do_scroll():
			await asyncio.sleep(0.05)
			try:
				await content_area.scroll_to(scroll_key=scroll_key, duration=250)
			except Exception:
				pass
		try:
			page.run_task(_do_scroll)
		except Exception:
			pass

	# ── Quiz-from-highlights bridge ────────────────────────────────────────
	def open_quiz_bridge_dialog(section: DocumentSection, entry: HighlightEntry):
		line_idx = section.line_index_by_id(entry.line_id)
		line_text = section.content[line_idx] if line_idx is not None else ""
		default_answer = (entry.quote or line_text).strip()
		default_question = entry.note.strip()

		current_course_id = _current_course_id()
		course_names = {c[0]: c[1] for c in get_courses()}
		quizzes = list(get_quizzes())
		quizzes.sort(key=lambda q: (0 if q[1] == current_course_id else 1, -q[0]))

		target_mode = ft.RadioGroup(
			value="existing" if quizzes else "new",
			content=ft.Row([
				ft.Radio(value="existing", label="Existing quiz", disabled=not quizzes),
				ft.Radio(value="new", label="New quiz"),
			], wrap=True),
		)
		quiz_dropdown = t.dropdown(
			"Choose quiz",
			value=str(quizzes[0][0]) if quizzes else None,
			options=[
				ft.dropdown.Option(str(q[0]), f"{q[2]} ({course_names.get(q[1], 'Recent')})")
				for q in quizzes
			],
			expand=True,
		)
		new_quiz_title = t.text_field("New quiz title", value=f"{document.title} Quiz", visible=not quizzes)
		quiz_dropdown.visible = bool(quizzes)

		def on_target_change(_):
			use_existing = target_mode.value == "existing" and bool(quizzes)
			quiz_dropdown.visible = use_existing
			new_quiz_title.visible = not use_existing
			page.update()

		target_mode.on_change = on_target_change

		q_type = t.dropdown(
			"Question type",
			value="identification",
			options=[
				ft.dropdown.Option("identification", "Identification"),
				ft.dropdown.Option("multiple_choice", "Multiple choice"),
			],
		)
		q_prompt = t.text_field(
			"Question prompt",
			value=default_question,
			hint_text="e.g., What term describes ...?",
			multiline=True,
			min_lines=2,
			max_lines=4,
		)
		q_answer = t.text_field("Correct answer", value=default_answer)
		opt_fields = [t.text_field(f"Option {i}", value=default_answer if i == 1 else "") for i in range(1, 5)]
		opts_col = ft.Column(opt_fields, spacing=6, visible=False)
		err_text = ft.Text("", color=t.DANGER, size=12, visible=False)

		q_type.on_select = lambda _: (setattr(opts_col, "visible", q_type.value == "multiple_choice"), page.update())

		def submit_quiz_question(_):
			prompt = (q_prompt.value or "").strip()
			answer = (q_answer.value or "").strip()
			if not prompt or not answer:
				err_text.value = "Enter both a question prompt and a correct answer."
				err_text.visible = True
				page.update()
				return
			payload: dict = {"type": q_type.value, "question": prompt, "answer": answer}
			if q_type.value == "multiple_choice":
				options = [(f.value or "").strip() for f in opt_fields if (f.value or "").strip()]
				if len(options) < 2 or not any(o.casefold() == answer.casefold() for o in options):
					err_text.value = "Provide at least 2 options, with one matching the answer."
					err_text.visible = True
					page.update()
					return
				payload["options"] = options

			try:
				if target_mode.value == "existing" and quizzes:
					chosen_id = int(quiz_dropdown.value)
					chosen = next((q for q in quizzes if q[0] == chosen_id), None)
					if not chosen:
						raise ValueError("Selected quiz no longer exists.")
					append_question_to_quiz(chosen[4], payload)
					msg = f"Added question to '{chosen[2]}'."
				else:
					title = (new_quiz_title.value or "").strip()
					if not title:
						err_text.value = "Enter a title for the new quiz."
						err_text.visible = True
						page.update()
						return
					quizzes_dir.mkdir(parents=True, exist_ok=True)
					path = unique_file_path(quizzes_dir, title, ".json", fallback="Untitled quiz")
					save_quiz(title, [payload], str(path))
					add_material(current_course_id, title, "quiz", str(path))
					msg = f"Created quiz '{title}' with this highlight."
				page.pop_dialog()
				set_status(msg)
				page.update()
			except (OSError, ValueError) as error:
				err_text.value = str(error)
				err_text.visible = True
				page.update()

		page.show_dialog(t.dialog_shell(
			"Turn highlight into quiz question",
			ft.Container(
				content=ft.Column([
					target_mode,
					quiz_dropdown,
					new_quiz_title,
					q_type,
					q_prompt,
					q_answer,
					opts_col,
					err_text,
				], spacing=10, scroll=ft.ScrollMode.AUTO, tight=True),
				width=t.dialog_content_width(page, 420),
				height=min(430, max(200, int((page.height or 720) * 0.7))),
			),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.primary_button("Add to quiz", ft.Icons.QUIZ, submit_quiz_question),
			],
		))

	# ── PDF Page View rendering ────────────────────────────────────────────
	def _compute_page_display_width() -> int:
		total_w = page.width or 1000
		if drawer_open[0] and not narrow[0]:
			total_w -= 336
		base = max(280, min(920, total_w - (40 if narrow[0] else 96)))
		return max(200, int(base * (zoom_percent[0] / 100.0)))

	def _render_page_view_async():
		if not pdf_available or source_pdf is None:
			return
		pnum = current_page[0]
		display_w = _compute_page_display_width()
		cache_key = (pnum, zoom_percent[0], display_w // 40)

		render_token[0] += 1
		token = render_token[0]

		if cache_key in png_cache:
			page_image_holder.content = ft.Image(src=png_cache[cache_key], width=display_w)
			try:
				page_image_holder.update()
			except Exception:
				pass
			return

		page_image_holder.content = ft.Container(
			content=ft.Column([
				ft.ProgressRing(color=t.PRIMARY),
				ft.Text(f"Rendering page {pnum}...", color=t.MUTED, size=13),
			], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=10),
			width=display_w,
			height=320,
			alignment=ft.Alignment(0, 0),
		)
		try:
			page_image_holder.update()
		except Exception:
			pass

		async def _worker():
			try:
				pdf_w, _ = await asyncio.to_thread(get_pdf_page_size, str(source_pdf), pnum)
				scale = max(0.8, min(3.5, (display_w / max(pdf_w, 1.0)) * 1.35))
				png_bytes = await asyncio.to_thread(render_pdf_page_png, str(source_pdf), pnum, scale)
			except Exception as error:
				if token != render_token[0] or is_closed[0]:
					return
				page_image_holder.content = t.empty_state(ft.Icons.ERROR_OUTLINE, "Could not render page", str(error))
				page.update()
				return

			if token != render_token[0] or is_closed[0]:
				return
			png_cache[cache_key] = png_bytes
			if len(png_cache) > 12:
				png_cache.pop(next(iter(png_cache)))
			page_image_holder.content = ft.Image(src=png_bytes, width=display_w)
			try:
				page_image_holder.update()
			except Exception:
				page.update()

		page.run_task(_worker)

	def go_to_page(page_num: int):
		target = max(1, min(page_num, _max_pages()))
		current_page[0] = target
		page_input.value = str(target)
		persist_progress()
		render_all()

	def on_page_input_submit(event):
		raw = (event.control.value or "").strip()
		if raw.isdigit():
			go_to_page(int(raw))
		else:
			page_input.value = str(current_page[0])
			page.update()

	page_input.on_submit = on_page_input_submit

	def toggle_bookmark(_=None):
		pnum = current_page[0]
		if pnum in document.bookmarks:
			document.bookmarks.remove(pnum)
			set_status(f"Removed bookmark from page {pnum}.")
		else:
			document.bookmarks.append(pnum)
			document.bookmarks.sort()
			set_status(f"Bookmarked page {pnum}.")
		set_dirty(True)
		refresh_badge()
		render_all()

	def on_page_note_change(event):
		key = str(current_page[0])
		val = event.control.value or ""
		if val.strip():
			document.page_notes[key] = val
		else:
			document.page_notes.pop(key, None)
		set_dirty(True, update_now=True)
		refresh_badge()

	page_note_field.on_change = on_page_note_change

	# ── Mixed review (cross-section interleaving) ──────────────────────────
	def jump_to_mixed_source(section_id: str, material_id: int | None = None):
		if material_id is not None and int(material_id) != mixed_material_key:
			set_status("That item comes from another reviewer. Open that reviewer from the library.")
			page.update()
			return
		sec = next((item for item in document.sections if item.id == section_id), None)
		if sec is None:
			set_status("That section is no longer in this reviewer.")
			page.update()
			return
		view_mode[0] = "study"
		edit_mode[0] = False
		if document.is_paginated and sec.page_number:
			current_page[0] = max(1, min(int(sec.page_number), _max_pages()))
		persist_progress()
		render_all()
		if sec.line_ids:
			_schedule_scroll(f"line-{sec.line_ids[0]}")
		set_status(f"Jumped to section: {sec.heading}")
		page.update()

	def load_course_mate_documents() -> dict[int, ParsedDocument]:
		if material_id is None:
			return {}
		try:
			row = get_material(material_id)
			course_id = row[1] if row else None
		except Exception:
			return {}
		if not course_id:
			return {}
		return load_course_documents(int(course_id), exclude_id=mixed_material_key)

	def pull_course_into_mix():
		try:
			row = get_material(material_id) if material_id is not None else None
		except Exception:
			row = None
		if not row or not row[1]:
			set_status("Add this reviewer to a course first, then pull in its course mates.")
			page.update()
			return
		extras = load_course_mate_documents()
		if not extras:
			set_status("No other reviewers with study items were found in this course.")
			page.update()
			return
		mixed_extra_docs.update(extras)
		mixed_ctrl.start_session(force_new=True)
		set_view_mode("mixed")
		set_status(f"Pulled in {len(extras)} other reviewer(s) from this course.")
		page.update()

	def open_mix_sections_dialog(_=None):
		all_sections = list(document.sections)
		marked = [sec for sec in all_sections if section_has_mix_items(sec)]
		candidate_sections = marked if len(marked) >= 2 else all_sections
		if not candidate_sections:
			set_status("This reviewer has no sections yet.")
			page.update()
			return
		all_check = ft.Checkbox(label="All sections", value=True)
		sec_checks = [ft.Checkbox(label=(sec.heading or sec.id)[:60], value=False, disabled=True) for sec in candidate_sections]
		err = ft.Text("", color=t.DANGER, size=12, visible=False)

		def toggle_all(event):
			for chk in sec_checks:
				chk.disabled = bool(event.control.value)
			page.update()

		all_check.on_change = toggle_all

		def start(_):
			if all_check.value or len(candidate_sections) < 2:
				section_filter = None
			else:
				chosen = {sec.id for sec, chk in zip(candidate_sections, sec_checks) if chk.value}
				if len(chosen) < 2:
					err.value = "Pick at least two sections, or turn on All sections."
					err.visible = True
					page.update()
					return
				section_filter = {mixed_material_key: chosen}
			page.pop_dialog()
			mixed_ctrl.start_session(section_filter=section_filter, force_new=True)
			set_view_mode("mixed")

		page.show_dialog(t.dialog_shell(
			"Mix sections",
			ft.Container(
				content=ft.Column([
					ft.Text(
						"Choose two or more sections, or mix everything. Mixed review hides the source section until you reveal the answer.",
						color=t.MUTED,
						size=12,
						width=t.dialog_content_width(page, 360),
					),
					all_check,
					ft.Column(sec_checks, spacing=2, scroll=ft.ScrollMode.AUTO),
					err,
				], spacing=8, tight=True),
				width=t.dialog_content_width(page, 380),
			),
			[
				t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
				t.primary_button("Start mixed review", ft.Icons.SHUFFLE, start),
			],
		))

	# ── Mode / Zoom / Reading controls ─────────────────────────────────────
	def set_view_mode(mode: str):
		if mode == "page" and not pdf_available:
			set_status(render_hint if source_pdf else ("PDF file not bundled — re-link source PDF." if missing_pdf_notice else "No backing PDF file is linked to this reviewer."))
			page.update()
			return
		if view_mode[0] == "blurt" and mode != "blurt":
			blurt_ctrl.stop_if_recording()
		if view_mode[0] == "feynman" and mode != "feynman":
			feynman_ctrl.stop_if_recording()
		if view_mode[0] == "sq3r" and mode != "sq3r":
			sq3r_ctrl.stop_if_recording()
		if mode == "mixed":
			mixed_ctrl.ensure_started()
		view_mode[0] = mode
		if mode != "study":
			edit_mode[0] = False
			section_edit_baselines.clear()
			content_field_refs.clear()
		persist_progress()
		mode_hints = {
			"page": "Viewing rendered PDF pages.",
			"study": "Study mode: highlight text, add notes, or edit sections.",
			"cloze": "Cloze active recall: click blanks to reveal and grade yourself.",
			"cornell": "Cornell 3-zone notes: add cues on the left and summarize at the bottom.",
			"cards": "Flashcards (FSRS): click card or press Space to flip, then rate 1–4.",
			"mixed": "Mixed review: items from several sections, with the source hidden until you reveal.",
			"blurt": "Blurting: write or speak what you recall, then check missing terms from the material.",
			"feynman": "Feynman mode: explain the section in plain words, then check for jargon and gaps.",
			"sq3r": "SQ3R: Survey, Question, Read, Recite, Review — then send missed questions to Quiz or Flashcards.",
		}
		set_status(mode_hints.get(mode, ""))
		render_all()

	def pin_default_mode(_=None):
		if view_mode[0] not in SUPPORTED_REVIEW_MODES:
			set_status(f"Add \"{view_mode[0]}\" to SUPPORTED_REVIEW_MODES in file_handler.py to pin it.")
			page.update()
			return
		document.preferred_mode = view_mode[0]
		set_dirty(True)
		set_status(f"Set '{view_mode[0].title()}' as this reviewer's default mode (save to keep).")
		render_sub_toolbar()
		page.update()

	def toggle_edit_mode(active: bool):
		edit_mode[0] = active
		if active:
			view_mode[0] = "study"
			highlighter_mode[0] = False
			capture_edit_baselines()
		else:
			count_total_orphans()
			section_edit_baselines.clear()
			content_field_refs.clear()
		render_all()

	def change_zoom(delta: int | None):
		zoom_percent[0] = 100 if delta is None else max(50, min(250, zoom_percent[0] + delta))
		zoom_label.value = f"{zoom_percent[0]}%"
		_render_page_view_async()
		zoom_label.update()

	def set_font_size(size: int):
		font_size[0] = max(12, min(24, int(size)))
		render_all()

	def _font_size_control() -> ft.Control:
		options = [("S", 13), ("M", font_base), ("L", 19)]
		buttons: list[ft.Control] = []
		for label, size in options:
			active = font_size[0] == size
			buttons.append(sr(ft.Container(
				content=ft.Text(label, size=11, weight=ft.FontWeight.W_700, color=t.PRIMARY if active else t.MUTED),
				padding=ft.Padding.symmetric(horizontal=9, vertical=5),
				border_radius=8,
				bgcolor=t.PRIMARY_SOFT if active else None,
				ink=True,
				on_click=lambda _, s=size: set_font_size(s),
			), f"Reading text size {label}" + (" (current)" if active else ""), button=True))
		return ft.Container(
			content=ft.Row([
				ft.Icon(ft.Icons.TEXT_FIELDS, size=16, color=t.MUTED),
				*buttons,
			], spacing=0, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=3, vertical=2),
			border_radius=10,
			bgcolor=t.RAISED,
			border=ft.Border.all(1, t.LINE),
			tooltip="Reading text size",
		)

	def cycle_paper_theme(_=None):
		order = list(t.READER_THEMES)
		if paper_theme_key[0] not in order:
			order.append(paper_theme_key[0])
		paper_theme_key[0] = order[(order.index(paper_theme_key[0]) + 1) % len(order)]
		t.set_reader_theme(paper_theme_key[0])
		render_all()

	def set_active_color(color_name: str):
		active_color[0] = color_name
		set_status(f"Highlight color set to {color_name.title()}.")
		render_sub_toolbar()
		page.update()

	def toggle_highlighter(_=None):
		highlighter_mode[0] = not highlighter_mode[0]
		if highlighter_mode[0]:
			set_status(f"Highlighter ON ({active_color[0]}). Select text to highlight it.", update_now=True)
		else:
			set_status("Highlighter OFF.", update_now=True)
		render_sub_toolbar()
		page.update()

	# ── Selection & annotation handlers ────────────────────────────────────
	def remember_selection(event, section: DocumentSection, line_id: str, line: str):
		if not highlighter_mode[0]:
			return
		selection = event.selection
		if selection is None:
			selection_apply_token[0] += 1
			return
		start = python_index_from_utf16_offset(line, selection.start)
		end = python_index_from_utf16_offset(line, selection.end)
		if start >= end:
			# Cleared selection (for example a tap outside on mobile): cancel any pending highlight.
			selection_apply_token[0] += 1
			return
		quote = line[start:end]
		selection_apply_token[0] += 1
		token = selection_apply_token[0]

		async def _apply_after_pause():
			await asyncio.sleep(0.35)
			if token == selection_apply_token[0] and highlighter_mode[0]:
				apply_partial_highlight(section, line_id, start, end, quote)

		page.run_task(_apply_after_pause)

	def apply_partial_highlight(section: DocumentSection, line_id: str, start: int, end: int, quote: str):
		existing = next(
			(e for e in section.entries if not e.is_full_line and e.line_id == line_id and e.start == start and e.end == end),
			None,
		)
		if existing:
			if existing.color == active_color[0]:
				set_status(f"Highlight already {active_color[0]}.")
				return
			existing.color = active_color[0]
			set_status(f"Recolored highlight to {active_color[0].title()}.")
		else:
			section.entries.append(HighlightEntry(
				line_id=line_id,
				start=start,
				end=end,
				color=active_color[0],
				quote=quote,
			))
			set_status(f"Added {active_color[0]} highlight.")
		set_dirty(True)
		refresh_badge()
		document.sync_annotations()
		render_all()

	def update_entry_note(entry: HighlightEntry, note_text: str):
		entry.note = note_text
		set_dirty(True, update_now=True)
		set_status("Note updated. Press Ctrl+S or Save to persist.", update_now=True)

	def recolor_entry(entry: HighlightEntry, color_name: str):
		entry.color = color_name
		set_dirty(True)
		document.sync_annotations()
		render_all()

	def remove_entry(section: DocumentSection, entry: HighlightEntry):
		if entry in section.entries:
			section.entries.remove(entry)
		expanded_partial_ids.discard(entry.id)
		set_dirty(True)
		refresh_badge()
		document.sync_annotations()
		set_status("Removed highlight.")
		render_all()

	def toggle_partial_note(entry_id: str):
		if entry_id in expanded_partial_ids:
			expanded_partial_ids.remove(entry_id)
		else:
			expanded_partial_ids.add(entry_id)
		render_content_only()

	# ── Section editing handlers ───────────────────────────────────────────
	def update_heading(section: DocumentSection, heading: str):
		section.heading = heading.strip() or "Untitled section"
		set_dirty(True, update_now=True)

	def update_section_content(section: DocumentSection, raw_value: str):
		new_lines = raw_value.split("\n")
		baseline = section_edit_baselines.get(id(section))
		if baseline is None:
			section.ensure_line_ids()
			baseline = (list(section.content), list(section.line_ids), {e.id: (e.start, e.end, e.quote) for e in section.entries})
			section_edit_baselines[id(section)] = baseline
		new_ids = _remap_lines_and_ids(baseline[0], baseline[1], new_lines)
		section.content = new_lines
		section.line_ids = new_ids
		set_dirty(True, update_now=True)

	def add_paragraph(section: DocumentSection):
		section.ensure_line_ids()
		section.content.append("")
		section.line_ids.append(new_id("ln"))
		section_edit_baselines[id(section)] = (
			list(section.content),
			list(section.line_ids),
			{e.id: (e.start, e.end, e.quote) for e in section.entries},
		)
		field = content_field_refs.get(id(section))
		if field is not None:
			field.value = "\n".join(section.content)
			try:
				field.update()
				field.focus()
			except Exception:
				render_content_only()
		else:
			render_content_only()
		set_dirty(True, update_now=True)
		set_status(f"Added a paragraph to {section.heading}.", update_now=True)

	def add_section(_=None):
		new_sec = DocumentSection(f"Section {len(document.sections) + 1}", [""])
		document.sections.append(new_sec)
		if edit_mode[0]:
			section_edit_baselines[id(new_sec)] = (list(new_sec.content), list(new_sec.line_ids), {})
		set_dirty(True)
		set_status("Added a new section.")
		render_all()

	def move_section(idx: int, direction: int):
		target = idx + direction
		if 0 <= target < len(document.sections):
			document.sections[idx], document.sections[target] = document.sections[target], document.sections[idx]
			set_dirty(True)
			render_all()

	def delete_section(section: DocumentSection):
		def _do_delete():
			if section in document.sections:
				document.sections.remove(section)
			sq3r_ctrl.forget_section(section.id)
			content_field_refs.pop(id(section), None)
			section_edit_baselines.pop(id(section), None)
			set_dirty(True)
			refresh_badge()
			set_status(f"Deleted section: {section.heading}.")
			render_all()

		count = len(section.entries)
		if count > 0:
			page.show_dialog(t.dialog_shell(
				"Delete section?",
				ft.Text(f"'{section.heading}' contains {count} highlight(s)/note(s). Delete anyway?", color=t.MUTED, width=t.dialog_content_width(page, 340)),
				[
					t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
					t.danger_button("Delete", ft.Icons.DELETE, lambda _: (page.pop_dialog(), _do_delete())),
				],
			))
		else:
			_do_delete()

	# ── Drawer (Outline / Pages + Highlights & Notes) ──────────────────────
	def jump_to_section(section: DocumentSection, line_id: str | None = None, close_sheet: bool = False):
		if close_sheet:
			try:
				page.pop_dialog()
			except Exception:
				pass
		if section.page_number is not None:
			current_page[0] = section.page_number
		else:
			idx = document.sections.index(section) if section in document.sections else 0
			current_page[0] = idx + 1
		feynman_ctrl.section_id = section.id
		sq3r_ctrl.section_id = section.id
		if blurt_ctrl.scope_id != "__all__":
			blurt_ctrl.scope_id = section.id
		if line_id is not None and view_mode[0] in {"page", "cards", "blurt", "feynman", "sq3r"}:
			if view_mode[0] == "blurt":
				blurt_ctrl.stop_if_recording()
			elif view_mode[0] == "feynman":
				feynman_ctrl.stop_if_recording()
			elif view_mode[0] == "sq3r":
				sq3r_ctrl.stop_if_recording()
			view_mode[0] = "study"
		persist_progress()
		render_all()
		if line_id is not None and view_mode[0] == "study":
			_schedule_scroll(f"line-{line_id}")
		

	def jump_to_pdf_page(page_num: int, close_sheet: bool = False):
		if close_sheet:
			try:
				page.pop_dialog()
			except Exception:
				pass
		go_to_page(page_num)

	def build_drawer_content(in_sheet: bool = False) -> ft.Control:
		def delete_highlight(s: DocumentSection, e: HighlightEntry):
			remove_entry(s, e)
			if in_sheet:
				try:
					page.pop_dialog()
				except Exception:
					pass
				open_mobile_sheet(drawer_tab[0])

		def switch_tab(tab_name: str):
			drawer_tab[0] = tab_name
			if in_sheet:
				page.pop_dialog()
				open_mobile_sheet(tab_name)
			else:
				render_drawer()
				page.update()

		def set_filter(filt: str):
			highlight_filter[0] = filt
			if in_sheet:
				page.pop_dialog()
				open_mobile_sheet(drawer_tab[0])
			else:
				render_drawer()
				page.update()

		outline_active = drawer_tab[0] == "outline"
		tab_row = ft.Row([
			ft.Container(
				content=ft.Text("Outline / Pages", size=12, weight=ft.FontWeight.W_600, color=t.TEXT if outline_active else t.MUTED),
				bgcolor=t.PRIMARY_SOFT if outline_active else None,
				padding=ft.Padding.symmetric(horizontal=10, vertical=7),
				border_radius=8,
				ink=True,
				expand=True,
				alignment=ft.Alignment(0, 0),
				on_click=lambda _: switch_tab("outline"),
			),
			ft.Container(
				content=ft.Text(f"Highlights ({document.annotation_count()})", size=12, weight=ft.FontWeight.W_600, color=t.TEXT if not outline_active else t.MUTED),
				bgcolor=t.PRIMARY_SOFT if not outline_active else None,
				padding=ft.Padding.symmetric(horizontal=10, vertical=7),
				border_radius=8,
				ink=True,
				expand=True,
				alignment=ft.Alignment(0, 0),
				on_click=lambda _: switch_tab("highlights"),
			),
		], spacing=6)

		body_items: list[ft.Control] = []
		if outline_active:
			if document.bookmarks:
				body_items.append(ft.Text("Bookmarks", size=12, weight=ft.FontWeight.W_700, color=t.WARN))
				for bpage in sorted(document.bookmarks):
					body_items.append(ft.Container(
						content=ft.Row([
							ft.Icon(ft.Icons.BOOKMARK, size=16, color=t.WARN),
							ft.Text(f"Page {bpage}", size=13, color=t.TEXT, expand=True),
						], spacing=8),
						padding=ft.Padding.symmetric(horizontal=10, vertical=7),
						border_radius=8,
						bgcolor=t.RAISED if bpage == current_page[0] else None,
						ink=True,
						on_click=lambda _, p=bpage: jump_to_pdf_page(p, close_sheet=in_sheet),
					))
				body_items.append(ft.Divider(color=t.LINE, height=12))

			if pdf_outline:
				body_items.append(ft.Text("PDF Outline", size=12, weight=ft.FontWeight.W_700, color=t.MUTED))
				for title_text, pnum in pdf_outline[:120]:
					body_items.append(ft.Container(
						content=ft.Row([
							ft.Text(title_text, size=12, color=t.TEXT, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
							ft.Text(f"{pnum}", size=11, color=t.MUTED),
						], spacing=6),
						padding=ft.Padding.symmetric(horizontal=8, vertical=5),
						border_radius=6,
						ink=True,
						on_click=lambda _, p=pnum: jump_to_pdf_page(p, close_sheet=in_sheet),
					))
				body_items.append(ft.Divider(color=t.LINE, height=12))

			body_items.append(ft.Text("Sections / Pages", size=12, weight=ft.FontWeight.W_700, color=t.MUTED))
			for idx, sec in enumerate(document.sections):
				pnum = sec.page_number or (idx + 1)
				is_cur = (document.is_paginated or view_mode[0] == "page") and pnum == current_page[0]
				cnt = len(sec.entries)
				meta: list[ft.Control] = []
				if pnum in document.bookmarks:
					meta.append(ft.Icon(ft.Icons.BOOKMARK, size=14, color=t.WARN))
				if cnt:
					meta.append(t.pill(str(cnt), t.PRIMARY))
				body_items.append(ft.Container(
					content=ft.Row([
						ft.Text(sec.heading, size=13, color=t.TEXT if is_cur else t.MUTED, weight=ft.FontWeight.W_600 if is_cur else ft.FontWeight.W_400, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
						*meta,
					], spacing=6),
					padding=ft.Padding.symmetric(horizontal=10, vertical=7),
					border_radius=8,
					bgcolor=t.PRIMARY_SOFT if is_cur else None,
					ink=True,
					on_click=lambda _, s=sec: jump_to_section(s, close_sheet=in_sheet),
				))
		else:
			filter_options = [("all", "All"), ("notes", "Notes"), ("yellow", "Y"), ("green", "G"), ("pink", "P"), ("blue", "B")]
			filter_row = ft.Row([
				ft.Container(
					content=ft.Text(lbl, size=11, weight=ft.FontWeight.W_600, color=t.TEXT if highlight_filter[0] == key else t.MUTED),
					padding=ft.Padding.symmetric(horizontal=8, vertical=4),
					border_radius=12,
					bgcolor=(
						t.alpha(t.HIGHLIGHT_PALETTE[key][2], 0.35)
						if key in t.HIGHLIGHT_PALETTE and highlight_filter[0] == key
						else (t.PRIMARY_SOFT if highlight_filter[0] == key else t.RAISED)
					),
					ink=True,
					on_click=lambda _, k=key: set_filter(k),
				)
				for key, lbl in filter_options
			], spacing=4, wrap=True)
			body_items.append(filter_row)

			if highlight_filter[0] in {"all", "notes"} and document.page_notes:
				body_items.append(ft.Text("Page notes", size=12, weight=ft.FontWeight.W_700, color=t.MUTED))
				for p_key in sorted(document.page_notes.keys(), key=lambda x: int(x) if x.isdigit() else 0):
					p_num = int(p_key) if p_key.isdigit() else 1
					body_items.append(ft.Container(
						content=ft.Column([
							ft.Row([
								ft.Icon(ft.Icons.STICKY_NOTE_2_OUTLINED, size=14, color=t.WARN),
								ft.Text(f"Page {p_num}", size=11, color=t.WARN, weight=ft.FontWeight.W_600, expand=True),
								ft.TextButton("Jump", on_click=lambda _, p=p_num: jump_to_pdf_page(p, close_sheet=in_sheet)),
							]),
							ft.Text(document.page_notes[p_key], size=12, color=t.TEXT, max_lines=3, overflow=ft.TextOverflow.ELLIPSIS),
						], spacing=4),
						padding=10,
						border_radius=10,
						bgcolor=t.RAISED,
						border=ft.Border.all(1, t.LINE),
					))

			shown = 0
			for sec, entry in document.all_entries():
				if highlight_filter[0] == "notes" and not entry.note.strip():
					continue
				if highlight_filter[0] in HIGHLIGHT_COLORS and entry.color != highlight_filter[0]:
					continue
				shown += 1
				accent = t.HIGHLIGHT_PALETTE.get(entry.color, t.HIGHLIGHT_PALETTE["yellow"])[2]
				line_idx = sec.line_index_by_id(entry.line_id)
				snippet = entry.quote or (sec.content[line_idx] if line_idx is not None else "")
				card_controls: list[ft.Control] = [
					ft.Row([
						ft.Text(sec.heading, size=11, color=t.MUTED, weight=ft.FontWeight.W_600, expand=True),
						ft.Text("Line" if entry.is_full_line else "Span", size=10, color=accent),
					]),
					ft.Text(snippet[:140], size=12, color=t.TEXT, max_lines=3, overflow=ft.TextOverflow.ELLIPSIS),
				]
				if entry.note.strip():
					card_controls.append(ft.Text(f"Note: {entry.note.strip()}", size=11, color=t.MUTED, italic=True, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS))
				card_controls.append(ft.Row([
					ft.IconButton(ft.Icons.ARROW_OUTWARD, tooltip="Jump to highlight", icon_size=16, icon_color=t.TEXT, on_click=lambda _, s=sec, lid=entry.line_id: jump_to_section(s, lid, close_sheet=in_sheet)),
					ft.IconButton(ft.Icons.QUIZ, tooltip="Turn into quiz question", icon_size=16, icon_color=t.SUCCESS, on_click=lambda _, s=sec, e=entry: (page.pop_dialog() if in_sheet else None, open_quiz_bridge_dialog(s, e))),
					ft.IconButton(ft.Icons.DELETE_OUTLINE, tooltip="Delete highlight", icon_size=16, icon_color=t.DANGER, on_click=lambda _, s=sec, e=entry: delete_highlight(s, e)),
				], spacing=0))
				body_items.append(ft.Container(
					content=ft.Column(card_controls, spacing=4),
					padding=ft.Padding.only(left=12, right=8, top=8, bottom=4),
					border_radius=10,
					bgcolor=t.RAISED,
					border=ft.Border(
						left=ft.BorderSide(4, accent),
						top=ft.BorderSide(1, t.LINE),
						right=ft.BorderSide(1, t.LINE),
						bottom=ft.BorderSide(1, t.LINE),
					),
				))

			if shown == 0 and not (highlight_filter[0] in {"all", "notes"} and document.page_notes):
				body_items.append(ft.Text("No highlights match this filter yet.", color=t.MUTED, size=12))

		list_col = ft.Column(body_items, spacing=8, scroll=ft.ScrollMode.AUTO, expand=True)
		header = ft.Row([
			tab_row,
			t.icon_button(ft.Icons.CLOSE, "Close panel", lambda _: (page.pop_dialog() if in_sheet else toggle_drawer(drawer_tab[0]))),
		], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER)
		return ft.Column([header, ft.Divider(color=t.LINE, height=6), list_col], expand=True, spacing=8)

	def open_mobile_sheet(tab_name: str):
		drawer_tab[0] = tab_name
		sheet = ft.BottomSheet(
			content=ft.Container(
				content=build_drawer_content(in_sheet=True),
				padding=14,
				height=max(200, min(520, int((page.height or 720) * 0.75))),
				bgcolor=t.PANEL,
			),
			bgcolor=t.PANEL,
		)
		page.show_dialog(sheet)

	def render_drawer():
		if narrow[0] or not drawer_open[0]:
			drawer_container.visible = False
			return
		drawer_container.visible = True
		drawer_container.content = build_drawer_content(in_sheet=False)

	def toggle_drawer(tab_name: str):
		if narrow[0]:
			open_mobile_sheet(tab_name)
			return
		if drawer_open[0] and drawer_tab[0] == tab_name:
			drawer_open[0] = False
		else:
			drawer_tab[0] = tab_name
			drawer_open[0] = True
		render_drawer()
		if view_mode[0] == "page":
			_render_page_view_async()
		page.update()

		# ── Header & Sub-toolbar builders ──────────────────────────────────────
	def _grouped_modes(available_modes):
		by_id = {mid: (mid, label, icon) for mid, label, icon in available_modes}
		groups = []
		for group_name, ids in _MODE_GROUPS:
			group_items = [by_id[m] for m in ids if m in by_id]
			if group_items:
				groups.append((group_name, group_items))
		return groups

	def open_mode_sheet(_=None):
		"""Narrow-screen mode picker: grouped modal sheet (Read/Practice/Explain)."""
		available_modes = [
			item for item in _MODE_META
			if item[0] != "page" or pdf_available
		]
		rows: list[ft.Control] = []
		for group_name, group_items in _grouped_modes(available_modes):
			rows.append(ft.Text(group_name.upper(), size=10, weight=ft.FontWeight.W_700, color=t.MUTED))
			for mode_id, label, icon_name in group_items:
				active = mode_id == view_mode[0]
				rows.append(sr(ft.Container(
					content=ft.Row([
						ft.Icon(icon_name, size=18, color=t.PRIMARY if active else t.MUTED),
						ft.Text(label, size=13, weight=ft.FontWeight.W_600 if active else ft.FontWeight.W_400, color=t.TEXT, expand=True),
						*([ft.Icon(ft.Icons.CHECK, size=16, color=t.PRIMARY)] if active else []),
					], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
					padding=ft.Padding.symmetric(horizontal=12, vertical=12),
					border_radius=10,
					bgcolor=t.PRIMARY_SOFT if active else None,
					ink=True,
					tooltip=f"Switch to {label}",
					on_click=lambda _, m=mode_id: (page.pop_dialog(), open_mix_sections_dialog() if m == "mixed" else set_view_mode(m)),
				), f"{label} study mode" + (" (current)" if active else ""), button=True))
		page.show_dialog(ft.BottomSheet(
			content=ft.Container(
				content=ft.Column([
					ft.Row([
						ft.Text("Study mode", size=15, weight=ft.FontWeight.W_700, color=t.TEXT, expand=True),
						t.icon_button(ft.Icons.CLOSE, "Close mode picker", lambda _: page.pop_dialog()),
					], vertical_alignment=ft.CrossAxisAlignment.CENTER),
					ft.Column(rows, spacing=6, scroll=ft.ScrollMode.AUTO, expand=True),
				], spacing=10, expand=True),
				padding=16,
				height=max(200, min(560, int((page.height or 720) * 0.8))),
				bgcolor=t.PANEL,
			),
			bgcolor=t.PANEL,
		))
		page.update()

	def _export_pdf(_=None):
		open_pdf_export_dialog(
			page,
			document,
			exports_dir,
			course_id=_current_course_id(),
			on_status=lambda msg: set_status(msg, update_now=True),
		)

	def _toggle_edit_from_menu(_=None):
		if edit_mode[0]:
			toggle_edit_mode(False)
		else:
			if view_mode[0] != "study":
				set_view_mode("study")
			toggle_edit_mode(True)

	def render_header():
		available_modes = [
			item for item in _MODE_META
			if item[0] != "page" or pdf_available
		]
		cur_id, cur_label, cur_icon = next(
			(item for item in available_modes if item[0] == view_mode[0]),
			available_modes[0],
		)
		mode_trigger = ft.Container(
			content=ft.Row([
				ft.Icon(cur_icon, size=15, color=t.PRIMARY),
				ft.Text(
					cur_label if not narrow[0] else cur_label.split()[0],
					size=12,
					weight=ft.FontWeight.W_600,
					color=t.TEXT,
				),
				ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=16, color=t.MUTED),
			], spacing=5, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=10, vertical=6),
			border_radius=10,
			bgcolor=t.RAISED,
			border=ft.Border.all(1, t.LINE),
		)
		if narrow[0]:
			mode_picker = sr(ft.Container(
				content=mode_trigger,
				ink=True,
				tooltip="Switch study mode",
				on_click=open_mode_sheet,
			), f"Study mode: {cur_label}. Open to switch study mode.", button=True)
		else:
			menu_items: list[ft.Control] = []
			for group_name, group_items in _grouped_modes(available_modes):
				menu_items.append(ft.PopupMenuItem(
					content=ft.Text(group_name.upper(), size=10, weight=ft.FontWeight.W_700, color=t.MUTED),
					disabled=True,
				))
				for mode_id, label, icon_name in group_items:
					menu_items.append(ft.PopupMenuItem(
						content=f"{'✓ ' if mode_id == cur_id else ''}{label}",
						icon=icon_name,
						on_click=lambda _, m=mode_id: open_mix_sections_dialog() if m == "mixed" else set_view_mode(m),
					))
			mode_picker = sr(ft.PopupMenuButton(
				tooltip="Switch study mode",
				content=mode_trigger,
				items=menu_items,
			), f"Study mode: {cur_label}. Open to switch study mode.", button=True)

		outline_btn = t.icon_button(ft.Icons.TOC, "Outline & Pages", lambda _: toggle_drawer("outline"), color=t.PRIMARY if drawer_open[0] and drawer_tab[0] == "outline" else t.TEXT)
		highlights_btn = ft.Row([
			t.icon_button(ft.Icons.BOOKMARKS_OUTLINED, "Highlights & Notes", lambda _: toggle_drawer("highlights"), color=t.PRIMARY if drawer_open[0] and drawer_tab[0] == "highlights" else t.TEXT),
			highlight_badge,
		], spacing=0)
		overflow_menu = ft.PopupMenuButton(
			icon=ft.Icons.MORE_VERT,
			tooltip="More actions",
			icon_color=t.TEXT,
			items=[
				ft.PopupMenuItem(
					content="Find (Ctrl+F)",
					icon=ft.Icons.SEARCH,
					on_click=lambda _: toggle_search(force_open=True),
				),
				ft.PopupMenuItem(
					content="Done editing" if edit_mode[0] else "Edit notes",
					icon=ft.Icons.EDIT_NOTE,
					on_click=_toggle_edit_from_menu,
				),
				ft.PopupMenuItem(
					content="Export printable PDF",
					icon=ft.Icons.PICTURE_AS_PDF_OUTLINED,
					on_click=_export_pdf,
				),
				ft.PopupMenuItem(
					content="Reload from disk",
					icon=ft.Icons.REFRESH,
					on_click=lambda _: request_reload(),
				),
			],
		)
		overflow_menu = sr(overflow_menu, "More actions: find, edit, export, reload", button=True)
		save_btn = t.primary_button("Save", ft.Icons.SAVE, perform_save) if not narrow[0] else t.icon_button(ft.Icons.SAVE, "Save (Ctrl+S)", perform_save, color=t.PRIMARY)

		if narrow[0]:
			title_row: list[ft.Control] = []
			if on_close:
				title_row.append(t.icon_button(ft.Icons.ARROW_BACK, "Back", request_close, color=t.TEXT))
			title_row.extend([
				sr_heading(ft.Text(document.title, size=16, weight=ft.FontWeight.W_700, color=t.TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True), level=1),
				save_chip,
				save_btn,
			])
			header_actions_row.wrap = False
			header_actions_row.scroll = ft.ScrollMode.AUTO
			header_actions_row.spacing = 4
			header_actions_row.controls = [mode_picker, pomodoro.pill, outline_btn, highlights_btn, overflow_menu]
			header_host.spacing = 4
			header_host.controls = [
				ft.Row(title_row, spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				header_actions_row,
			]
			return

		controls: list[ft.Control] = []
		if on_close:
			controls.append(t.icon_button(ft.Icons.ARROW_BACK, "Back", request_close, color=t.TEXT))
		controls.extend([
			ft.Container(content=title_field, width=210),
			save_chip,
			mode_picker,
			ft.Container(expand=True),
			pomodoro.pill,
			outline_btn,
			highlights_btn,
			overflow_menu,
			save_btn,
		])
		header_row.controls = controls
		header_host.spacing = 8
		header_host.controls = [header_row]

	def _pagination_controls() -> list[ft.Control]:
		is_bm = current_page[0] in document.bookmarks
		max_pages = _max_pages()
		items: list[ft.Control] = [
			ft.Container(width=6),
			t.icon_button(ft.Icons.CHEVRON_LEFT, "Previous page", lambda _: go_to_page(current_page[0] - 1), disabled=current_page[0] <= 1),
			ft.Text(f"p.{current_page[0]}/{max_pages}", size=12, color=t.MUTED),
			t.icon_button(ft.Icons.CHEVRON_RIGHT, "Next page", lambda _: go_to_page(current_page[0] + 1), disabled=current_page[0] >= max_pages),
			t.icon_button(
				ft.Icons.BOOKMARK if is_bm else ft.Icons.BOOKMARK_BORDER,
				"Bookmark page",
				toggle_bookmark,
				color=t.WARN if is_bm else t.MUTED,
			),
		]
		if len(document.sections) <= 30:
			items.append(t.ghost_button(
				"This page" if show_all_sections[0] else "All pages",
				on_click=lambda _: (show_all_sections.__setitem__(0, not show_all_sections[0]), render_all()),
			))
		return items

	def render_sub_toolbar():
		items: list[ft.Control] = []
		is_default = document.preferred_mode == view_mode[0]
		pin_btn = t.icon_button(
			ft.Icons.PUSH_PIN if is_default else ft.Icons.PUSH_PIN_OUTLINED,
			"Default opening mode" if is_default else f"Set {view_mode[0].title()} as default mode",
			pin_default_mode,
			color=t.PRIMARY if is_default else t.MUTED,
		)

		if view_mode[0] == "page" and pdf_available:
			page_input.value = str(current_page[0])
			page_total_label.value = f"/ {_max_pages()}"
			is_bm = current_page[0] in document.bookmarks
			items.extend([
				t.icon_button(ft.Icons.CHEVRON_LEFT, "Previous page", lambda _: go_to_page(current_page[0] - 1), disabled=current_page[0] <= 1),
				page_input,
				page_total_label,
				t.icon_button(ft.Icons.CHEVRON_RIGHT, "Next page", lambda _: go_to_page(current_page[0] + 1), disabled=current_page[0] >= _max_pages()),
				ft.Container(width=8),
				t.icon_button(ft.Icons.ZOOM_OUT, "Zoom out", lambda _: change_zoom(-25)),
				zoom_label,
				t.icon_button(ft.Icons.ZOOM_IN, "Zoom in", lambda _: change_zoom(25)),
				t.ghost_button("Fit", on_click=lambda _: change_zoom(None)),
				t.icon_button(
					ft.Icons.BOOKMARK if is_bm else ft.Icons.BOOKMARK_BORDER,
					"Remove bookmark" if is_bm else "Bookmark page",
					toggle_bookmark,
					color=t.WARN if is_bm else t.MUTED,
				),
				t.secondary_button("Annotate text", ft.Icons.EDIT_NOTE, lambda _: set_view_mode("study")),
				pin_btn,
			])
		elif view_mode[0] in {"cloze", "cornell", "cards", "blurt", "feynman", "mixed"}:
			if view_mode[0] != "cards":
				items.append(_font_size_control())
			_theme_label = t.PAPER_THEMES[paper_theme_key[0]]["label"]
			items.append(t.ghost_button(
				"" if narrow[0] else _theme_label,
				ft.Icons.PALETTE_OUTLINED,
				cycle_paper_theme,
				tooltip=f"Reader theme: {_theme_label}",
			))
			if view_mode[0] in {"cloze", "cornell", "blurt", "feynman"} and document.is_paginated:
				items.extend(_pagination_controls())
			if view_mode[0] == "mixed":
				items.append(t.secondary_button("Sections…", ft.Icons.CHECKLIST, open_mix_sections_dialog))
			else:
				items.append(pin_btn)
		else:
			if edit_mode[0]:
				items.extend([
					t.secondary_button("Add section", ft.Icons.ADD, add_section),
					ft.Switch(label="Edit mode", value=True, on_change=lambda e: toggle_edit_mode(bool(e.control.value))),
					pin_btn,
				])
			else:
				active_accent = t.HIGHLIGHT_PALETTE.get(active_color[0], t.HIGHLIGHT_PALETTE["yellow"])[2]
				color_dd = ft.PopupMenuButton(
					tooltip=f"Highlight color: {active_color[0].title()}",
					padding=0,
					shape=ft.RoundedRectangleBorder(radius=10),
					content=ft.Container(
						content=ft.Row([
							ft.Container(width=18, height=18, border_radius=9, bgcolor=active_accent),
							ft.Icon(ft.Icons.ARROW_DROP_DOWN, size=18, color=t.MUTED),
						], spacing=2, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
						padding=ft.Padding.symmetric(horizontal=10, vertical=7),
						border=ft.Border.all(1, t.LINE),
						border_radius=10,
						bgcolor=t.RAISED,
					),
					items=[
						ft.PopupMenuItem(
							content=ft.Container(
								content=ft.Container(
									width=20,
									height=20,
									border_radius=10,
									bgcolor=t.HIGHLIGHT_PALETTE.get(c, t.HIGHLIGHT_PALETTE["yellow"])[2],
								),
								padding=ft.Padding.all(4),
								border=ft.Border.all(2, t.TEXT) if active_color[0] == c else None,
								border_radius=14,
							),
							tooltip=f"{c.title()} highlight",
							on_click=lambda e, col=c: set_active_color(col),
							padding=ft.Padding.symmetric(horizontal=12, vertical=6),
							height=44,
						)
						for c in HIGHLIGHT_COLORS
					],
				)
				highlighter_btn = ft.IconButton(
					ft.Icons.BORDER_COLOR if highlighter_mode[0] else ft.Icons.BORDER_COLOR_OUTLINED,
					tooltip="Highlighter on — select text to highlight" if highlighter_mode[0] else "Highlighter off — click to turn on",
					on_click=toggle_highlighter,
					icon_color=t.PRIMARY if highlighter_mode[0] else t.MUTED,
					style=ft.ButtonStyle(
						shape=ft.RoundedRectangleBorder(radius=10),
						bgcolor=t.alpha(t.PRIMARY, 0.2) if highlighter_mode[0] else None,
					),
				)
				items.extend([
					color_dd,
					highlighter_btn,
					ft.Container(width=6),
					_font_size_control(),
					t.ghost_button(
						"" if narrow[0] else t.PAPER_THEMES[paper_theme_key[0]]["label"],
						ft.Icons.PALETTE_OUTLINED,
						cycle_paper_theme,
						tooltip="Reader theme: " + t.PAPER_THEMES[paper_theme_key[0]]["label"],
					),
				])
				if document.is_paginated:
					items.extend(_pagination_controls())
				items.append(ft.Switch(label="Edit", value=False, on_change=lambda e: toggle_edit_mode(bool(e.control.value))))
				items.append(pin_btn)

		if narrow[0]:
			sub_toolbar.padding = ft.Padding.symmetric(horizontal=8, vertical=4)
			sub_toolbar.content = ft.Row(
				items,
				spacing=4,
				scroll=ft.ScrollMode.AUTO,
				vertical_alignment=ft.CrossAxisAlignment.CENTER,
			)
		else:
			sub_toolbar.padding = ft.Padding.symmetric(horizontal=14, vertical=8)
			sub_toolbar.content = ft.Row(items, spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)

	# ── Main content rendering ─────────────────────────────────────────────
	def _active_study_sections() -> list[tuple[int, DocumentSection]]:
		if not document.sections:
			return []
		if document.is_paginated and not show_all_sections[0] and not edit_mode[0]:
			sec = _section_for_page(current_page[0])
			if sec is not None:
				return [(document.sections.index(sec), sec)]
		return list(enumerate(document.sections))

	def _render_study_content():
		content_area.controls.clear()
		content_field_refs.clear()

		if not document.sections:
			content_area.controls.append(
				t.empty_state(
					ft.Icons.DESCRIPTION,
					"Nothing to show yet",
					"Add a section to start building this reviewer.",
					action=t.primary_button("Add section", ft.Icons.ADD, add_section),
				)
			)
			return

		if not edit_mode[0] and source_pdf is not None and not render_ok:
			content_area.controls.append(ft.Container(
				content=ft.Row([
					ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=t.WARN),
					ft.Text(render_hint, size=12, color=t.WARN, expand=True),
				], spacing=8),
				padding=10,
				border_radius=10,
				bgcolor=t.alpha(t.WARN, 0.12),
			))

		paper_cfg = t.PAPER_THEMES[paper_theme_key[0]]
		is_dark_paper = paper_cfg["dark"]

		match_map: dict[tuple[str, int], list[tuple[int, int]]] = {}
		active_match_key: tuple[str, int] | None = None
		active_match_range: tuple[int, int] | None = None
		for m_idx, (m_sec, m_line, m_s, m_e) in enumerate(search_matches):
			match_map.setdefault((m_sec.id, m_line), []).append((m_s, m_e))
			if m_idx == search_index[0]:
				active_match_key = (m_sec.id, m_line)
				active_match_range = (m_s, m_e)

		for sec_idx, section in _active_study_sections():
			section.ensure_line_ids()
			document_lines: list[ft.Control] = []
			if edit_mode[0]:
				header_bar = ft.Row([
					t.text_field(
						label="Section heading",
						value=section.heading,
						dense=True,
						expand=True,
						on_change=lambda e, s=section: update_heading(s, e.control.value),
					),
					t.icon_button(ft.Icons.ARROW_UPWARD, "Move up", lambda _, i=sec_idx: move_section(i, -1), disabled=sec_idx == 0),
					t.icon_button(ft.Icons.ARROW_DOWNWARD, "Move down", lambda _, i=sec_idx: move_section(i, 1), disabled=sec_idx >= len(document.sections) - 1),
					t.icon_button(ft.Icons.DELETE_OUTLINE, "Delete section", lambda _, s=section: delete_section(s), color=t.DANGER),
				], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER)
				body_field = t.text_field(
					label="Reviewer content",
					value="\n".join(section.content),
					multiline=True,
					min_lines=6,
					max_lines=28,
					border=ft.InputBorder.OUTLINE,
					on_change=lambda e, s=section: update_section_content(s, e.control.value),
				)
				content_field_refs[id(section)] = body_field
				document_lines.extend([
					header_bar,
					body_field,
					t.ghost_button("Add paragraph", ft.Icons.ADD, lambda _, s=section: add_paragraph(s)),
				])
			else:
				if len(document.sections) > 1 or section.heading not in {"Document", "Content"}:
					document_lines.append(ft.Text(
						section.heading,
						size=font_size[0] + 5,
						weight=ft.FontWeight.W_700,
						color=paper_cfg["text"],
					))

				for line_idx, (line_id, line) in enumerate(zip(section.line_ids, section.content)):
					entries = section.entries_for_line(line_id)
					full_entry = next((e for e in entries if e.is_full_line), None)
					partial_entries = [e for e in entries if not e.is_full_line]
					line_search = match_map.get((section.id, line_idx), [])
					active_sr = active_match_range if active_match_key == (section.id, line_idx) else None

					text_spans = _build_line_spans(line, entries, line_search, active_sr, paper_cfg)
					full_bg = None
					if full_entry:
						pal = t.HIGHLIGHT_PALETTE.get(full_entry.color, t.HIGHLIGHT_PALETTE["yellow"])
						full_bg = pal[1] if is_dark_paper else pal[0]

					text_control = ft.Text(
						value=line if text_spans is None else "",
						spans=text_spans,
						selectable=True,
						on_selection_change=lambda e, s=section, lid=line_id, txt=line: remember_selection(e, s, lid, txt),
						size=font_size[0],
						weight=ft.FontWeight.W_400,
						color=paper_cfg["text"],
						style=ft.TextStyle(
							bgcolor=full_bg,
							height=1.6,
							color=paper_cfg["text"],
							weight=ft.FontWeight.W_600 if full_entry else ft.FontWeight.W_400,
						),
					)
					text_container = ft.Container(
						key=f"line-{line_id}",
						content=text_control,
						padding=ft.Padding.symmetric(horizontal=4, vertical=2),
						border_radius=4,
					)
					block_controls: list[ft.Control] = [text_container]

					if full_entry is not None:
						accent = t.HIGHLIGHT_PALETTE.get(full_entry.color, t.HIGHLIGHT_PALETTE["yellow"])[2]
						swatches = [
							_color_swatch(c, full_entry.color == c, lambda _, e=full_entry, col=c: recolor_entry(e, col), size=14, ink=paper_cfg["text_primary"])
							for c in HIGHLIGHT_COLORS
						]
						block_controls.append(ft.Container(
							content=ft.Column([
								ft.TextField(
									label="Note",
									value=full_entry.note,
									dense=True,
									filled=True,
									bgcolor=paper_cfg["note_bg"],
									color=paper_cfg["text"],
									border_color=accent,
									focused_border_color=paper_cfg["primary_fg"],
									border_radius=8,
									text_size=13,
									label_style=ft.TextStyle(color=paper_cfg["muted"]),
									on_change=lambda e, ent=full_entry: update_entry_note(ent, e.control.value),
								),
								ft.Row([
									ft.Row(swatches, spacing=5),
									ft.Container(expand=True),
									ft.IconButton(ft.Icons.QUIZ, tooltip="Turn into quiz question", icon_size=16, icon_color=t.SUCCESS, on_click=lambda _, s=section, e=full_entry: open_quiz_bridge_dialog(s, e)),
									ft.IconButton(ft.Icons.DELETE_OUTLINE, tooltip="Remove highlight", icon_size=16, icon_color=t.DANGER, on_click=lambda _, s=section, e=full_entry: remove_entry(s, e)),
								], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER),
							], spacing=4),
							padding=ft.Padding.only(left=8, right=4, top=4, bottom=2),
							border=ft.Border(left=ft.BorderSide(3, accent)),
						))

					for p_entry in partial_entries:
						accent = t.HIGHLIGHT_PALETTE.get(p_entry.color, t.HIGHLIGHT_PALETTE["yellow"])[2]
						is_exp = p_entry.id in expanded_partial_ids
						chip_label = p_entry.quote[:40] + ("..." if len(p_entry.quote) > 40 else "")
						chip_children: list[ft.Control] = [
							ft.Row([
								ft.Container(width=8, height=8, border_radius=4, bgcolor=accent),
								ft.Text(f"\"{chip_label}\"", size=11, color=paper_cfg["text"], weight=ft.FontWeight.W_600, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
								ft.Text(f"— {p_entry.note[:28]}" if p_entry.note.strip() and not is_exp else "", size=11, color=paper_cfg["muted"], italic=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True),
								ft.IconButton(ft.Icons.NOTE_ALT_OUTLINED, tooltip="Add/edit note", icon_size=15, icon_color=paper_cfg["muted"], on_click=lambda _, eid=p_entry.id: toggle_partial_note(eid)),
								ft.IconButton(ft.Icons.QUIZ, tooltip="Turn into quiz question", icon_size=15, icon_color=t.SUCCESS, on_click=lambda _, s=section, e=p_entry: open_quiz_bridge_dialog(s, e)),
								ft.IconButton(ft.Icons.CLOSE, tooltip="Remove highlight", icon_size=15, icon_color=t.DANGER, on_click=lambda _, s=section, e=p_entry: remove_entry(s, e)),
							], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER),
						]
						if is_exp:
							swatches = [
								_color_swatch(c, p_entry.color == c, lambda _, e=p_entry, col=c: recolor_entry(e, col), size=14, ink=paper_cfg["text_primary"])
								for c in HIGHLIGHT_COLORS
							]
							chip_children.append(ft.TextField(
								label="Highlight note",
								value=p_entry.note,
								dense=True,
								filled=True,
								bgcolor=paper_cfg["note_bg"],
								color=paper_cfg["text"],
								border_color=accent,
								text_size=12,
								label_style=ft.TextStyle(color=paper_cfg["muted"]),
								on_change=lambda e, ent=p_entry: update_entry_note(ent, e.control.value),
							))
							chip_children.append(ft.Row(swatches, spacing=5))
						block_controls.append(ft.Container(
							content=ft.Column(chip_children, spacing=4),
							padding=ft.Padding.symmetric(horizontal=8, vertical=2),
							border_radius=8,
							bgcolor=t.alpha(accent, 0.14 if is_dark_paper else 0.18),
						))

					document_lines.append(ft.Column(block_controls, spacing=4))

			paper_w = min(860, max(280, int((page.width or 1000) - (380 if drawer_open[0] and not narrow[0] else 64))))
			paper = ft.Container(
				content=ft.Column(document_lines, spacing=10),
				width=paper_w,
				padding=ft.Padding.all(16 if narrow[0] else 28),
				bgcolor=t.PANEL if edit_mode[0] else paper_cfg["bg"],
				border_radius=14,
				border=ft.Border.all(1, t.LINE if edit_mode[0] else paper_cfg["border"]),
				shadow=None if edit_mode[0] or is_dark_paper else ft.BoxShadow(
					blur_radius=24,
					color=t.alpha(t.BG, 0.35),
					offset=ft.Offset(0, 8),
				),
			)
			content_area.controls.append(paper)

	def _render_page_view():
		page_note_field.value = document.page_notes.get(str(current_page[0]), "")
		page_view_container.controls = [
			page_view_scroll_h,
			ft.Container(
				content=ft.Row([
					ft.Icon(ft.Icons.STICKY_NOTE_2_OUTLINED, size=18, color=t.WARN),
					page_note_field,
				], spacing=10, vertical_alignment=ft.CrossAxisAlignment.START),
				padding=12,
				border_radius=12,
				bgcolor=t.PANEL,
				border=ft.Border.all(1, t.LINE),
				width=min(920, max(280, (page.width or 1000) - (40 if narrow[0] else (456 if drawer_open[0] else 120)))),
			),
		]
		_render_page_view_async()

	workspace_panel = ft.Container(
		expand=True,
		bgcolor=t.BG,
		padding=4 if narrow[0] else 12,
		border_radius=16,
		border=ft.Border.all(1, t.LINE),
	)

	def render_content_only():
		refresh_badge()
		paper_cfg = t.PAPER_THEMES[paper_theme_key[0]]
		content_width = max(
			280,
			int((page.width or 1000) - (380 if drawer_open[0] and not narrow[0] else 64)),
		)
		if view_mode[0] == "page" and pdf_available:
			workspace_panel.content = page_view_container
			_render_page_view()
		elif view_mode[0] == "cloze":
			workspace_panel.content = content_area
			active_secs = [sec for _, sec in _active_study_sections()]
			content_area.controls = cloze_ctrl.build(
				active_secs,
				paper_cfg,
				font_size[0],
				narrow[0],
				on_refresh=render_content_only,
				on_switch_study=lambda: set_view_mode("study"),
				on_status=lambda msg: set_status(msg, update_now=True),
				content_width=content_width,
			)
		elif view_mode[0] == "cornell":
			workspace_panel.content = content_area
			active_secs = [sec for _, sec in _active_study_sections()]
			content_area.controls = cornell_ctrl.build(
				document,
				active_secs,
				paper_cfg,
				font_size[0],
				narrow[0],
				on_dirty=lambda: set_dirty(True, update_now=True),
				on_refresh=render_content_only,
				on_switch_study=lambda: toggle_edit_mode(True),
				on_status=lambda msg: set_status(msg, update_now=True),
				content_width=content_width,
			)
		elif view_mode[0] == "cards":
			workspace_panel.content = content_area
			content_area.controls = cards_ctrl.build(
				document,
				paper_cfg,
				narrow[0],
				on_dirty=lambda: set_dirty(True, update_now=True),
				on_refresh=render_content_only,
				on_status=lambda msg: set_status(msg, update_now=True),
				content_width=content_width,
				on_exit=lambda: set_view_mode("study"),
			)
		elif view_mode[0] == "mixed":
			workspace_panel.content = content_area
			content_area.controls = mixed_ctrl.build(
				paper_cfg,
				font_size[0],
				narrow[0],
				on_refresh=render_content_only,
				on_status=lambda msg: set_status(msg, update_now=True),
				content_width=content_width,
				on_exit=lambda: set_view_mode("study"),
			)
		elif view_mode[0] == "blurt":
			workspace_panel.content = content_area
			active_secs = [sec for _, sec in _active_study_sections()]
			content_area.controls = blurt_ctrl.build(
				document,
				active_secs,
				paper_cfg,
				font_size[0],
				narrow[0],
				on_refresh=render_content_only,
				on_status=lambda msg: set_status(msg, update_now=True),
				content_width=content_width,
			)
		elif view_mode[0] == "feynman":
			workspace_panel.content = content_area
			active_secs = [sec for _, sec in _active_study_sections()]
			content_area.controls = feynman_ctrl.build(
				document,
				active_secs,
				paper_cfg,
				font_size[0],
				narrow[0],
				on_dirty=lambda: set_dirty(True, update_now=True),
				on_refresh=render_content_only,
				on_status=lambda msg: set_status(msg, update_now=True),
				content_width=content_width,
			)
		elif view_mode[0] == "sq3r":
			workspace_panel.content = content_area
			active_secs = [sec for _, sec in _active_study_sections()]
			content_area.controls = sq3r_ctrl.build(
				document,
				active_secs,
				paper_cfg,
				font_size[0],
				narrow[0],
				on_dirty=lambda: set_dirty(True, update_now=True),
				on_refresh=render_content_only,
				on_status=lambda msg: set_status(msg, update_now=True),
				content_width=content_width,
			)
		else:
			workspace_panel.content = content_area
			_render_study_content()
		if not is_closed[0]:
			page.update()

	def render_all():
		render_header()
		render_sub_toolbar()
		render_drawer()
		render_content_only()

	# ── Keyboard shortcuts & responsive resize ─────────────────────────────
	def _is_dialog_open() -> bool:
		dialogs = getattr(page, "_dialogs", None)
		stack = getattr(dialogs, "controls", None) if dialogs is not None else None
		if stack and any(getattr(ctrl, "open", False) for ctrl in stack):
			return True
		dlg = getattr(page, "dialog", None)
		if dlg is not None and getattr(dlg, "open", False):
			return True
		overlay = getattr(page, "overlay", None) or []
		return any(
			isinstance(ctrl, (ft.AlertDialog, ft.BottomSheet)) and getattr(ctrl, "open", False)
			for ctrl in overlay
		)

	def on_keyboard(event: ft.KeyboardEvent):
		if is_closed[0]:
			return
		key = str(event.key or "").lower()
		if key == "escape" and _is_dialog_open():
			try:
				page.pop_dialog()
			except Exception:
				pass
			return
		if (event.ctrl or event.meta) and key == "s":
			perform_save()
			return
		if (event.ctrl or event.meta) and key == "f":
			toggle_search(force_open=True)
			return
		if view_mode[0] == "cards" and not search_open[0] and not _is_dialog_open():
			cards_ctrl.handle_key(
				event,
				document,
				on_refresh=render_content_only,
				on_status=lambda msg: set_status(msg, update_now=True),
			)
		if view_mode[0] == "mixed" and not search_open[0] and not _is_dialog_open():
			mixed_ctrl.handle_key(
				event,
				on_refresh=render_content_only,
				on_status=lambda msg: set_status(msg, update_now=True),
			)

	def on_resize(_=None):
		if is_closed[0]:
			return
		w = page.width or 1000
		was_narrow = narrow[0]
		narrow[0] = w < 760
		if narrow[0] != was_narrow or abs(w - last_resize_width[0]) > 48:
			last_resize_width[0] = w
			workspace_panel.padding = 4 if narrow[0] else 12
			main_layout.spacing = 6 if narrow[0] else 10
			status_bar.padding = (
				ft.Padding.symmetric(horizontal=10, vertical=4)
				if narrow[0]
				else ft.Padding.symmetric(horizontal=12, vertical=8)
			)
			render_all()

	page.on_keyboard_event = on_keyboard
	page.on_resize = on_resize

	status_bar = ft.Container(
		content=sr(ft.Row([ft.Icon(ft.Icons.INFO_OUTLINE, size=15, color=t.MUTED), status], spacing=8), "Status message", live_region=True),
		padding=ft.Padding.symmetric(horizontal=12, vertical=8),
		bgcolor=t.PANEL,
		border_radius=10,
		border=ft.Border.all(1, t.LINE),
	)

	body_row = ft.Row(
		[workspace_panel, drawer_container],
		expand=True,
		spacing=12,
		vertical_alignment=ft.CrossAxisAlignment.STRETCH,
	)
	main_layout = ft.Column(
		[header_host, search_bar, sub_toolbar, body_row, status_bar],
		expand=True,
		spacing=6 if narrow[0] else 10,
		horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
	)
	if narrow[0]:
		status_bar.padding = ft.Padding.symmetric(horizontal=10, vertical=4)

	render_all()
	return main_layout


def main(page: ft.Page):
	file_path = sys.argv[1] if len(sys.argv) > 1 else ""
	page.title = "Reviewer Studio"
	t.load_saved_theme()
	t.apply_theme(page)
	page.padding = 12
	page.add(build_view(page, file_path, lambda _: page.window.close()))
	page.update()


if __name__ == "__main__":
	ft.run(main)