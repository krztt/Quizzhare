from difflib import SequenceMatcher
import re
import sys
from pathlib import Path

import flet as ft

import theme as t
from file_handler import (
	DocumentSection,
	ParsedDocument,
	annotation_key_for_text,
	parse_document,
	python_index_from_utf16_offset,
	save_reviewer,
	unique_file_path,
)

LINE_KEY_PREFIX = "line-"
RANGE_KEY_PATTERN = re.compile(r"^range:(\d+):(\d+)-(\d+)$")


def line_key(line_number: int) -> str:
	return f"{LINE_KEY_PREFIX}{line_number}"


def parse_line_key(value: str) -> int | None:
	if not value.startswith(LINE_KEY_PREFIX):
		return None
	suffix = value[len(LINE_KEY_PREFIX):]
	if not suffix.isdigit():
		return None
	line_number = int(suffix)
	return line_number if line_number > 0 else None


def range_key(line_number: int, start: int, end: int) -> str:
	return f"range:{line_number}:{start}-{end}"


def parse_range_key(value: str) -> tuple[int, int, int] | None:
	match = RANGE_KEY_PATTERN.match(value)
	if not match:
		return None
	return int(match.group(1)), int(match.group(2)), int(match.group(3))


def empty_document(file_path: str = "") -> ParsedDocument:
	base_name = Path(file_path).stem if file_path else "Untitled reviewer"
	document = ParsedDocument(base_name, "PDF", [DocumentSection("Page 1", ["Start annotating this page."])])
	document.sync_annotations()
	return document


def resolve_reviewer_path(file_path: str, reviewers_dir: Path) -> Path:
	if not file_path:
		return reviewers_dir / "Untitled reviewer.revx"
	path = Path(file_path)
	if path.suffix.lower() == ".pdf":
		return path.with_suffix(".revx")
	return path


def normalize_document_annotations(document: ParsedDocument):
	"""Convert legacy text-keyed annotations to per-line keys and drop orphans.

	Line keys (``line-N``) stay unique even when several lines contain the same
	text, while range keys tie partial-highlight notes to a specific span.
	"""
	for section in document.sections:
		line_count = len(section.content)
		line_lookup: dict[str, list[int]] = {}
		for index, line in enumerate(section.content, start=1):
			line_lookup.setdefault(annotation_key_for_text(line), []).append(index)

		normalized_ranges: dict[str, list[tuple[int, int]]] = {}
		for raw_line_number, ranges in section.highlight_ranges.items():
			if not str(raw_line_number).isdigit():
				continue
			line_number = int(raw_line_number)
			if not (1 <= line_number <= line_count):
				continue
			line = section.content[line_number - 1]
			valid_ranges = sorted({
				(start, end)
				for start, end in ranges
				if isinstance(start, int) and isinstance(end, int) and 0 <= start < end <= len(line)
			})
			if valid_ranges:
				normalized_ranges[str(line_number)] = valid_ranges
		section.highlight_ranges = normalized_ranges

		normalized_notes: dict[str, str] = {}
		for raw_key, raw_value in section.notes.items():
			value = str(raw_value)
			if not value.strip():
				continue
			key = str(raw_key)
			parsed_range = parse_range_key(key)
			if parsed_range:
				line_number, start, end = parsed_range
				if (start, end) in normalized_ranges.get(str(line_number), []):
					normalized_notes[key] = value
				continue
			line_index = parse_line_key(key)
			if line_index is not None:
				if 1 <= line_index <= line_count:
					normalized_notes[line_key(line_index)] = value
				continue
			normalized_text = annotation_key_for_text(key)
			matched_indexes = line_lookup.get(normalized_text, [])
			if not matched_indexes and normalized_text.isdigit():
				numeric_index = int(normalized_text)
				if 1 <= numeric_index <= line_count:
					matched_indexes = [numeric_index]
			for matched_index in matched_indexes:
				normalized_notes[line_key(matched_index)] = value

		normalized_highlights: set[str] = set()
		for raw_key in section.highlights:
			key = str(raw_key)
			line_index = parse_line_key(key)
			if line_index is not None:
				if 1 <= line_index <= line_count:
					normalized_highlights.add(line_key(line_index))
				continue
			normalized_text = annotation_key_for_text(key)
			matched_indexes = line_lookup.get(normalized_text, [])
			if not matched_indexes and normalized_text.isdigit():
				numeric_index = int(normalized_text)
				if 1 <= numeric_index <= line_count:
					matched_indexes = [numeric_index]
			for matched_index in matched_indexes:
				normalized_highlights.add(line_key(matched_index))

		section.notes = normalized_notes
		section.highlights = normalized_highlights
	document.sync_annotations()


def remap_line_annotations(
	old_lines: list[str],
	new_lines: list[str],
	notes: dict[str, str],
	highlights: set[str],
	highlight_ranges: dict[str, list[tuple[int, int]]],
) -> tuple[dict[str, str], set[str], dict[str, list[tuple[int, int]]]]:
	"""Carry line-indexed annotations across edits.

	Line keys survive in-place edits of a line. Deleted/inserted lines drop or
	inherit nothing, and partial highlight ranges only survive untouched lines.
	"""
	matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
	old_to_new: dict[int, int] = {}
	equal_old_indexes: set[int] = set()
	for tag, i1, i2, j1, j2 in matcher.get_opcodes():
		if tag == "equal":
			for offset in range(i2 - i1):
				old_to_new[i1 + offset] = j1 + offset
				equal_old_indexes.add(i1 + offset)
		elif tag == "replace":
			for offset in range(min(i2 - i1, j2 - j1)):
				old_to_new[i1 + offset] = j1 + offset

	new_ranges: dict[str, list[tuple[int, int]]] = {}
	for old_index in sorted(equal_old_indexes):
		old_key = str(old_index + 1)
		if old_key in highlight_ranges:
			new_index = old_to_new[old_index]
			new_ranges[str(new_index + 1)] = [(start, end) for start, end in highlight_ranges[old_key]]

	new_notes: dict[str, str] = {}
	for key, value in notes.items():
		line_index = parse_line_key(str(key))
		if line_index is not None:
			old_index = line_index - 1
			if old_index in old_to_new:
				new_notes[line_key(old_to_new[old_index] + 1)] = value
			continue
		parsed_range = parse_range_key(str(key))
		if parsed_range:
			old_line, start, end = parsed_range
			old_index = old_line - 1
			if old_index in equal_old_indexes and (start, end) in highlight_ranges.get(str(old_line), []):
				new_index = old_to_new[old_index]
				new_notes[range_key(new_index + 1, start, end)] = value

	new_highlights: set[str] = set()
	for key in highlights:
		line_index = parse_line_key(str(key))
		if line_index is not None:
			old_index = line_index - 1
			if old_index in old_to_new:
				new_highlights.add(line_key(old_to_new[old_index] + 1))

	return new_notes, new_highlights, new_ranges


def remap_highlight_ranges(
	old_lines: list[str],
	new_lines: list[str],
	highlight_ranges: dict[str, list[tuple[int, int]]],
) -> dict[str, list[tuple[int, int]]]:
	"""Preserve partial highlight ranges on unchanged lines and shift their line numbers."""
	_, _, remapped = remap_line_annotations(old_lines, new_lines, {}, set(), highlight_ranges)
	return remapped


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
			normalize_document_annotations(document)
			if errors:
				message = f"{errors[0]} Falling back to {path.name}."
			return document, True, message
		except (OSError, ValueError) as error:
			errors.append(f"Could not open {path.name}: {error}")

	if errors:
		document = empty_document(file_path)
		normalize_document_annotations(document)
		return document, False, " ".join(errors)
	document = empty_document(file_path)
	normalize_document_annotations(document)
	return document, False, "File not found. Started a new reviewer."


def build_view(page: ft.Page, file_path: str = "", on_close=None) -> ft.Control:
	reviewers_dir = Path(__file__).parent.parent / "assets" / "reviewers"
	reviewer_path = resolve_reviewer_path(file_path, reviewers_dir)
	has_target_path = bool(file_path)
	document, loaded_existing, initial_status = load_best_document(file_path, reviewer_path)
	initial_edit_mode = not loaded_existing

	narrow_state = [(page.width or 1000) < 720]
	previous_on_resize = page.on_resize
	dirty = [False]
	pending_selection: list[tuple[DocumentSection, int, int, int]] = []
	section_edit_baselines: dict[int, tuple[list[str], dict[str, list[tuple[int, int]]], dict[str, str], set[str]]] = {}
	section_editors: dict[int, ft.TextField] = {}

	def is_narrow() -> bool:
		return narrow_state[0]

	def mark_dirty():
		dirty[0] = True

	def capture_edit_baselines():
		section_edit_baselines.clear()
		for section in document.sections:
			section_edit_baselines[id(section)] = (
				list(section.content),
				{key: list(ranges) for key, ranges in section.highlight_ranges.items()},
				dict(section.notes),
				set(section.highlights),
			)

	if initial_edit_mode:
		capture_edit_baselines()

	def on_title_change(_):
		mark_dirty()

	status = ft.Text(initial_status, color=t.MUTED, size=16 if is_narrow() else 15, expand=True)
	title_field = t.text_field("Reviewer title", value=document.title, expand=True, dense=True, on_change=on_title_change)
	content_area = ft.Column(spacing=10, expand=True, scroll=ft.ScrollMode.AUTO, horizontal_alignment=ft.CrossAxisAlignment.CENTER)
	highlighter_mode = ft.Ref[ft.Switch]()
	edit_mode = ft.Ref[ft.Switch]()
	content_toolbar = ft.Ref[ft.Row]()
	selection_highlight_button = ft.Ref[ft.OutlinedButton]()
	heading_title = t.page_title("Document reviewer", 20 if is_narrow() else 24)
	content_panel = ft.Container(
		content=content_area,
		expand=True,
		bgcolor="#0E1017",
		padding=4 if is_narrow() else 16,
		border_radius=16,
		border=ft.Border.all(1, t.LINE),
		alignment=ft.Alignment(0.0, 0.0),
	)

	def apply_narrow_layout():
		narrow = is_narrow()
		status.size = 16 if narrow else 15
		heading_title.size = 20 if narrow else 24
		content_panel.padding = 4 if narrow else 16

	def on_edit_mode_change(_):
		pending_selection.clear()
		if edit_mode.current and edit_mode.current.value:
			capture_edit_baselines()
		else:
			section_edit_baselines.clear()
		render_content()

	def set_highlight_button_enabled(enabled: bool):
		if selection_highlight_button.current:
			selection_highlight_button.current.disabled = not enabled
			selection_highlight_button.current.update()

	def remember_selection(event, section: DocumentSection, line_number: int, line: str):
		selected_text = event.selected_text
		if not selected_text:
			# Keep the last selection: clicking the toolbar button can collapse the
			# native selection before its on_click handler runs.
			return
		selection = getattr(event, "selection", None)
		if selection is None:
			return
		start = python_index_from_utf16_offset(line, selection.start)
		end = python_index_from_utf16_offset(line, selection.end)
		lo, hi = sorted((start, end))
		if line[lo:hi] != selected_text:
			found = line.find(selected_text)
			if found < 0:
				pending_selection.clear()
				set_highlight_button_enabled(False)
				status.value = "Could not resolve that selection on this line. Try selecting again."
				status.update()
				return
			lo, hi = found, found + len(selected_text)
		pending_selection[:] = [(section, line_number, lo, hi)]
		set_highlight_button_enabled(True)
		status.value = "Text selected. Choose Highlight selection to apply it."
		status.update()

	def highlight_selection(_):
		if not pending_selection:
			status.value = "Select text in the document before highlighting."
			page.update()
			return
		section, line_number, start, end = pending_selection[0]
		range_line_key = str(line_number)
		ranges = section.highlight_ranges.setdefault(range_line_key, [])
		selected_range = (start, end)
		if selected_range in ranges:
			ranges.remove(selected_range)
			section.notes.pop(range_key(line_number, start, end), None)
			if not ranges:
				section.highlight_ranges.pop(range_line_key, None)
			status.value = f"Removed highlight on {section.heading}."
		else:
			ranges.append(selected_range)
			ranges.sort()
			status.value = f"Highlighted selected text on {section.heading}."
		pending_selection.clear()
		set_highlight_button_enabled(False)
		mark_dirty()
		document.sync_annotations()
		render_content()

	def note_field(value: str, on_change):
		return ft.TextField(
			label="Note",
			filled=True,
			bgcolor="#FFF4CC",
			color=t.PAPER_TEXT,
			border_color=t.WARN,
			focused_border_color=t.PRIMARY,
			border_radius=10,
			text_size=13,
			label_style=ft.TextStyle(color=t.PAPER_MUTED),
			value=value,
			dense=True,
			expand=True,
			on_change=on_change,
		)

	def render_content():
		content_area.controls.clear()
		section_editors.clear()
		editing = bool(edit_mode.current and edit_mode.current.value)

		if not document.sections:
			action = t.primary_button("Add section", ft.Icons.ADD, add_section) if editing else None
			content_area.controls.append(
				t.empty_state(
					ft.Icons.DESCRIPTION,
					"Nothing to show yet",
					"Turn on Edit content and add a section to start building this reviewer." if not editing else "Add a section to start building this reviewer.",
					action=action,
				)
			)
			page.update()
			return

		# Build toolbar
		toolbar_row = content_toolbar.current
		if toolbar_row is None:
			toolbar_row = ft.Row(spacing=10, wrap=True)
			content_toolbar.current = toolbar_row
		if editing:
			toolbar_row.controls = [
				t.secondary_button("Add section", icon=ft.Icons.ADD, on_click=add_section),
			]
		else:
			toolbar_row.controls = [
				t.secondary_button(
					"Highlight selection",
					icon=ft.Icons.HIGHLIGHT_ALT,
					on_click=highlight_selection,
					disabled=not bool(pending_selection),
					ref=selection_highlight_button,
				),
			]
		content_area.controls.append(toolbar_row)

		# Build document content
		for section_index, section in enumerate(document.sections):
			document_lines = []
			if editing:
				up_button = t.icon_button(
					ft.Icons.ARROW_UPWARD,
					"Move section up",
					lambda e, section_ref=section: move_section(section_ref, -1),
					color=t.TEXT,
					disabled=section_index == 0,
				)
				down_button = t.icon_button(
					ft.Icons.ARROW_DOWNWARD,
					"Move section down",
					lambda e, section_ref=section: move_section(section_ref, 1),
					color=t.TEXT,
					disabled=section_index == len(document.sections) - 1,
				)
				delete_button = t.icon_button(
					ft.Icons.DELETE_OUTLINE,
					"Delete section",
					lambda e, section_ref=section: delete_section(section_ref),
					color=t.DANGER,
				)
				heading_field = t.text_field(
					label="Section heading",
					value=section.heading,
					dense=True,
					expand=True,
					on_change=lambda e, section_ref=section: update_heading(section_ref, e.control.value),
				)
				document_lines.append(ft.Row(
					[heading_field, up_button, down_button, delete_button],
					spacing=4,
					vertical_alignment=ft.CrossAxisAlignment.CENTER,
				))
				content_field = t.text_field(
					label="Reviewer content",
					value="\n".join(section.content),
					multiline=True,
					min_lines=8,
					max_lines=30,
					border=ft.InputBorder.OUTLINE,
					on_change=lambda e, section_ref=section: update_section_content(section_ref, e.control.value),
				)
				section_editors[id(section)] = content_field
				document_lines.append(content_field)
				document_lines.append(t.ghost_button(
					"Add paragraph",
					icon=ft.Icons.ADD,
					on_click=lambda e, section_ref=section: add_paragraph(section_ref),
				))
			else:
				if len(document.sections) > 1 or section.heading not in {"Document", "Content"}:
					document_lines.append(
						ft.Text(
							section.heading,
							size=20,
							weight=ft.FontWeight.W_700,
							color=t.PAPER_TEXT,
							text_align=ft.TextAlign.LEFT,
						)
					)
				for line_index, line in enumerate(section.content, start=1):
					current_line_key = line_key(line_index)
					note_value = section.notes.get(current_line_key, "")
					is_highlighted = current_line_key in section.highlights
					highlight_ranges = sorted(section.highlight_ranges.get(str(line_index), []))
					text_spans = []
					if highlight_ranges:
						position = 0
						for start, end in highlight_ranges:
							start = max(position, min(start, len(line)))
							end = min(end, len(line))
							if start >= end:
								continue
							if position < start:
								text_spans.append(ft.TextSpan(text=line[position:start]))
							text_spans.append(ft.TextSpan(
								text=line[start:end],
								style=ft.TextStyle(
									bgcolor=t.WARN if is_highlighted else t.HIGHLIGHT,
									color=t.PAPER_TEXT,
									height=1.6,
								),
							))
							position = end
							if position == len(line):
								break
						if position < len(line):
							text_spans.append(ft.TextSpan(text=line[position:]))
					text_control = ft.Text(
						value=line if not text_spans else "",
						spans=text_spans or None,
						selectable=True,
						on_selection_change=lambda e, section_ref=section, number=line_index, text=line: remember_selection(e, section_ref, number, text),
						size=16 if is_narrow() else 15,
						weight=ft.FontWeight.W_400,
						color=t.PAPER_TEXT,
						style=ft.TextStyle(
							bgcolor=t.HIGHLIGHT if is_highlighted else None,
							height=1.6,
							color=t.PAPER_TEXT,
							weight=ft.FontWeight.W_600 if is_highlighted else ft.FontWeight.W_400,
						),
					)
					text_container = ft.Container(
						content=text_control,
						padding=ft.Padding.only(left=2, right=2, top=2, bottom=2),
						on_click=lambda e, section_ref=section, key=current_line_key: toggle_highlight(section_ref, key, not (key in section_ref.highlights)) if (highlighter_mode.current.value if highlighter_mode.current else False) else None,
					)
					text_block = ft.Column(
						[text_container],
						spacing=4,
					)
					if is_highlighted:
						text_block.controls.append(
							ft.Row([
								note_field(
									note_value,
									lambda e, section_ref=section, key=current_line_key: update_note(section_ref, key, e.control.value),
								),
								ft.TextButton(
									"Remove",
									style=ft.ButtonStyle(color=t.DANGER),
									icon=ft.Icons.DELETE,
									on_click=lambda e, section_ref=section, key=current_line_key: toggle_highlight(section_ref, key, False),
								),
							], spacing=10)
						)
					for start, end in highlight_ranges:
						current_range_key = range_key(line_index, start, end)
						snippet = line[start:end] or "(empty)"
						text_block.controls.append(
							ft.Row([
								t.pill(f'"{snippet}"', color=t.PAPER_MUTED, bg=t.alpha(t.PAPER_TEXT, 0.06)),
								note_field(
									section.notes.get(current_range_key, ""),
									lambda e, section_ref=section, key=current_range_key: update_note(section_ref, key, e.control.value),
								),
								ft.TextButton(
									"Remove",
									style=ft.ButtonStyle(color=t.DANGER),
									icon=ft.Icons.DELETE,
									on_click=lambda e, section_ref=section, number=line_index, target=(start, end): remove_highlight_range(section_ref, number, target),
								),
							], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER)
						)
					if highlight_ranges:
						text_block.controls.append(
							ft.Row([
								ft.TextButton(
									"Clear highlights",
									style=ft.ButtonStyle(color=t.PAPER_MUTED),
									icon=ft.Icons.DELETE,
									on_click=lambda e, section_ref=section, key=str(line_index): clear_line_ranges(section_ref, key),
								),
							])
						)
					document_lines.append(text_block)
			paper = ft.Container(
				content=ft.Column(document_lines, spacing=10),
				col={"xs": 12, "md": 10, "lg": 8},
				padding=ft.Padding.all(16 if is_narrow() else 28),
				bgcolor=t.PANEL if editing else t.PAPER,
				border_radius=14,
				border=ft.Border.all(1, t.LINE if editing else "#E4E1D8"),
				shadow=None if editing else ft.BoxShadow(blur_radius=28, color=t.alpha("#000000", 0.4), offset=ft.Offset(0, 10), spread_radius=0),
			)
			content_area.controls.append(ft.ResponsiveRow(
				[paper],
				columns=12,
				alignment=ft.MainAxisAlignment.CENTER,
				run_spacing=8,
			))

		page.update()

	def find_section_index(section: DocumentSection) -> int | None:
		for index, candidate in enumerate(document.sections):
			if candidate is section:
				return index
		return None

	def update_heading(section: DocumentSection, heading: str):
		section.heading = heading.strip() or "Untitled section"
		mark_dirty()
		document.sync_annotations()

	def update_section_content(section: DocumentSection, content: str):
		new_lines = content.split("\n")
		baseline = section_edit_baselines.get(id(section))
		if baseline is not None:
			base_lines, base_ranges, base_notes, base_highlights = baseline
		else:
			base_lines = list(section.content)
			base_ranges = {key: list(ranges) for key, ranges in section.highlight_ranges.items()}
			base_notes = dict(section.notes)
			base_highlights = set(section.highlights)
			section_edit_baselines[id(section)] = (base_lines, base_ranges, base_notes, base_highlights)
		new_notes, new_highlights, new_ranges = remap_line_annotations(
			base_lines,
			new_lines,
			base_notes,
			base_highlights,
			base_ranges,
		)
		section.content = new_lines
		section.notes = new_notes
		section.highlights = new_highlights
		section.highlight_ranges = new_ranges
		mark_dirty()
		document.sync_annotations()

	def add_paragraph(section: DocumentSection):
		section.content.append("")
		mark_dirty()
		status.value = f"Added a paragraph to {section.heading}."
		editor = section_editors.get(id(section))
		if editor is not None:
			editor.value = "\n".join(section.content)
			document.sync_annotations()
			editor.focus()
			status.update()
			page.update()
		else:
			render_content()

	def add_section(_):
		existing_headings = {section.heading for section in document.sections}
		section_number = len(document.sections) + 1
		heading = f"Section {section_number}"
		while heading in existing_headings:
			section_number += 1
			heading = f"Section {section_number}"
		document.sections.append(DocumentSection(heading, [""]))
		mark_dirty()
		document.sync_annotations()
		status.value = "Added a section. Edit its heading and content."
		render_content()

	def delete_section(section: DocumentSection):
		index = find_section_index(section)
		if index is None:
			return
		document.sections.pop(index)
		section_edit_baselines.pop(id(section), None)
		section_editors.pop(id(section), None)
		mark_dirty()
		document.sync_annotations()
		status.value = "Deleted section."
		render_content()

	def move_section(section: DocumentSection, offset: int):
		index = find_section_index(section)
		if index is None:
			return
		target = index + offset
		if not (0 <= target < len(document.sections)):
			return
		document.sections[index], document.sections[target] = document.sections[target], document.sections[index]
		mark_dirty()
		document.sync_annotations()
		status.value = f"Moved section {section.heading} {'up' if offset < 0 else 'down'}."
		render_content()

	def on_highlighter_change(_):
		active = bool(highlighter_mode.current and highlighter_mode.current.value)
		status.value = f"Highlighter mode {'ON' if active else 'OFF'}"
		status.update()

	def update_note(section: DocumentSection, key: str, note_text: str):
		if note_text.strip():
			section.notes[key] = note_text
		else:
			section.notes.pop(key, None)
		mark_dirty()
		document.sync_annotations()
		status.value = f"Updated note for {section.heading}. Click Save reviewer to persist."
		status.update()

	def toggle_highlight(section: DocumentSection, key: str, active: bool):
		if active:
			section.highlights.add(key)
		else:
			section.highlights.discard(key)
			section.notes.pop(key, None)
		mark_dirty()
		document.sync_annotations()
		status.value = f"{'Highlighted' if active else 'Removed highlight'} on {section.heading}."
		render_content()

	def remove_highlight_range(section: DocumentSection, line_number: int, target: tuple[int, int]):
		line_key_str = str(line_number)
		ranges = section.highlight_ranges.get(line_key_str, [])
		if target in ranges:
			ranges.remove(target)
			section.notes.pop(range_key(line_number, target[0], target[1]), None)
			if not ranges:
				section.highlight_ranges.pop(line_key_str, None)
			mark_dirty()
			document.sync_annotations()
			status.value = f"Removed partial highlight on {section.heading}."
			render_content()

	def clear_line_ranges(section: DocumentSection, range_line_key: str):
		if section.highlight_ranges.pop(range_line_key, None) is not None:
			prefix = f"range:{range_line_key}:"
			for key in [key for key in section.notes if key.startswith(prefix)]:
				section.notes.pop(key, None)
			mark_dirty()
			document.sync_annotations()
			status.value = f"Cleared partial highlights on {section.heading}."
			render_content()

	def save_reviewer_file(_):
		nonlocal reviewer_path, has_target_path
		document.title = (title_field.value or "").strip() or document.title
		title_field.value = document.title
		for section in document.sections:
			line_count = len(section.content)
			valid_line_keys = {line_key(index) for index in range(1, line_count + 1)}
			valid_range_notes: set[str] = set()
			for raw_line_number, ranges in list(section.highlight_ranges.items()):
				if not str(raw_line_number).isdigit():
					section.highlight_ranges.pop(raw_line_number, None)
					continue
				line_number = int(raw_line_number)
				if not (1 <= line_number <= line_count):
					section.highlight_ranges.pop(raw_line_number, None)
					continue
				line = section.content[line_number - 1]
				kept_ranges = sorted({
					(start, end)
					for start, end in ranges
					if 0 <= start < end <= len(line)
				})
				if kept_ranges:
					section.highlight_ranges[str(line_number)] = kept_ranges
					for start, end in kept_ranges:
						valid_range_notes.add(range_key(line_number, start, end))
				else:
					section.highlight_ranges.pop(raw_line_number, None)
			section.notes = {
				key: value.strip()
				for key, value in section.notes.items()
				if (key in valid_line_keys or key in valid_range_notes) and value.strip()
			}
			section.highlights.intersection_update(valid_line_keys)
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
			dirty[0] = False
			if edit_mode.current and edit_mode.current.value:
				capture_edit_baselines()
			status.value = f"Reviewer saved to {reviewer_path.name}."
		except OSError as error:
			status.value = str(error)
		page.update()

	def reload_from_disk(_=None):
		nonlocal document
		target = file_path or (str(reviewer_path) if reviewer_path.exists() else "")
		document, _, message = load_best_document(target, reviewer_path)
		normalize_document_annotations(document)
		title_field.value = document.title
		pending_selection.clear()
		dirty[0] = False
		if edit_mode.current and edit_mode.current.value:
			capture_edit_baselines()
		else:
			section_edit_baselines.clear()
		status.value = message
		render_content()

	def confirm_discard(dialog_title: str, message: str, action):
		def discard(_):
			page.pop_dialog()
			dirty[0] = False
			action()

		def cancel(_):
			page.pop_dialog()
			status.value = "Unsaved changes kept."
			page.update()

		page.show_dialog(t.dialog_shell(
			dialog_title,
			ft.Text(message, color=t.MUTED, width=340),
			[
				t.ghost_button("Cancel", on_click=cancel),
				t.danger_button("Discard changes", ft.Icons.DELETE_OUTLINE, discard),
			],
		))

	def handle_back(event=None):
		if dirty[0]:
			confirm_discard(
				"Discard unsaved changes?",
				"You have unsaved changes to this reviewer. Leave without saving?",
				lambda: finish_back(event),
			)
			return
		finish_back(event)

	def finish_back(event=None):
		restore_resize_handler()
		if on_close:
			on_close(event)

	def request_reload(event=None):
		if dirty[0]:
			confirm_discard(
				"Discard unsaved changes?",
				"You have unsaved changes. Reload the reviewer from disk and lose them?",
				lambda: reload_from_disk(event),
			)
			return
		reload_from_disk(event)

	def restore_resize_handler():
		page.on_resize = previous_on_resize

	def handle_resize(event=None):
		new_narrow = (page.width or 1000) < 720
		changed = new_narrow != narrow_state[0]
		narrow_state[0] = new_narrow
		if callable(previous_on_resize):
			try:
				previous_on_resize(event)
			except TypeError:
				previous_on_resize()
		apply_narrow_layout()
		if changed:
			render_content()
		else:
			page.update()

	toolbar = t.surface(
		ft.ResponsiveRow([
			ft.Container(content=title_field, col={"xs": 12, "md": 5}),
			ft.Container(
				content=ft.Switch(label="Edit content", value=initial_edit_mode, ref=edit_mode, on_change=on_edit_mode_change),
				col={"xs": 6, "sm": 3, "md": 2},
			),
			ft.Container(
				content=ft.Switch(label="Highlighter", value=False, ref=highlighter_mode, on_change=on_highlighter_change),
				col={"xs": 6, "sm": 3, "md": 2},
			),
			ft.Container(
				content=ft.Row([
					t.primary_button("Save reviewer", ft.Icons.SAVE, save_reviewer_file),
					t.ghost_button("Reload", ft.Icons.REFRESH, request_reload),
				], spacing=6, wrap=True),
				col={"xs": 12, "sm": 6, "md": 3},
			),
		], spacing=8, run_spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		padding=ft.Padding.symmetric(horizontal=16, vertical=12),
		radius=14,
	)

	heading_controls = []
	if on_close:
		heading_controls.append(t.icon_button(ft.Icons.ARROW_BACK, "Back", handle_back, color=t.TEXT))
	heading_controls.append(heading_title)
	main_layout = ft.Column(
		[
			ft.Row(heading_controls, spacing=8, wrap=True),
			toolbar,
			ft.Row([ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=t.MUTED), status], spacing=8),
			content_panel,
		],
		expand=True,
		spacing=12,
		horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
	)

	page.on_resize = handle_resize
	render_content()
	return main_layout


def main(page: ft.Page):
	file_path = sys.argv[1] if len(sys.argv) > 1 else ""
	page.title = "Reviewer Studio"
	t.apply_theme(page)
	page.padding = 12
	page.add(build_view(page, file_path, lambda _: page.window.close()))
	page.update()


if __name__ == "__main__":
	ft.run(main)
