from difflib import SequenceMatcher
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


def load_review_document(file_path: str, fallback_title: str | None = None) -> ParsedDocument:
        if not file_path:
                return empty_document(fallback_title or "")
        path = Path(file_path)
        if path.exists():
                return parse_document(str(path))
        if path.suffix.lower() in {".pdf", ".json", ".revx"}:
                return empty_document(str(path))
        return empty_document(fallback_title or "")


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
                        document.sync_annotations()
                        if errors:
                                message = f"{errors[0]} Falling back to {path.name}."
                        return document, True, message
                except (OSError, ValueError) as error:
                        errors.append(f"Could not open {path.name}: {error}")

        if errors:
                return empty_document(file_path), False, " ".join(errors)
        return empty_document(file_path), False, "File not found. Started a new reviewer."


def remap_highlight_ranges(
        old_lines: list[str],
        new_lines: list[str],
        highlight_ranges: dict[str, list[tuple[int, int]]],
) -> dict[str, list[tuple[int, int]]]:
        """Preserve partial highlight ranges on unchanged lines and shift their line numbers."""
        if not highlight_ranges:
                return {}
        remapped: dict[str, list[tuple[int, int]]] = {}
        matcher = SequenceMatcher(None, old_lines, new_lines, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
                if tag == "equal":
                        for offset in range(i2 - i1):
                                old_key = str(i1 + offset + 1)
                                if old_key in highlight_ranges:
                                        remapped[str(j1 + offset + 1)] = [(r[0], r[1]) for r in highlight_ranges[old_key]]
        return remapped


def build_view(page: ft.Page, file_path: str = "", on_close=None) -> ft.Control:
        narrow = (page.width or 1000) < 720
        reviewers_dir = Path(__file__).parent.parent / "assets" / "reviewers"
        reviewer_path = resolve_reviewer_path(file_path, reviewers_dir)
        has_target_path = bool(file_path)
        document, loaded_existing, initial_status = load_best_document(file_path, reviewer_path)
        initial_edit_mode = not loaded_existing

        status = ft.Text(initial_status, color=t.MUTED, size=15 if not narrow else 16, expand=True)
        title_field = t.text_field("Reviewer title", value=document.title, expand=True, dense=True)
        content_area = ft.Column(spacing=10, expand=True, scroll=ft.ScrollMode.AUTO, horizontal_alignment=ft.CrossAxisAlignment.CENTER)
        highlighter_mode = ft.Ref[ft.Switch]()
        edit_mode = ft.Ref[ft.Switch]()
        content_toolbar = ft.Ref[ft.Row]()
        selection_highlight_button = ft.Ref[ft.OutlinedButton]()
        pending_selection: list[tuple[DocumentSection, int, int, int]] = []
        section_edit_baselines: dict[int, tuple[list[str], dict[str, list[tuple[int, int]]]]] = {}

        def capture_edit_baselines():
                section_edit_baselines.clear()
                for section in document.sections:
                        section_edit_baselines[id(section)] = (
                                list(section.content),
                                {key: list(ranges) for key, ranges in section.highlight_ranges.items()},
                        )

        if initial_edit_mode:
                capture_edit_baselines()

        def on_edit_mode_change(_):
                pending_selection.clear()
                if edit_mode.current and edit_mode.current.value:
                        capture_edit_baselines()
                else:
                        section_edit_baselines.clear()
                render_content()

        def remember_selection(event, section: DocumentSection, line_number: int, line: str):
                selected_text = event.selected_text
                if not selected_text:
                        if pending_selection:
                                pending_selection.clear()
                                if selection_highlight_button.current:
                                        selection_highlight_button.current.disabled = True
                                        selection_highlight_button.current.update()
                                status.value = "Selection cleared."
                                status.update()
                        return
                start = python_index_from_utf16_offset(line, event.selection.start)
                end = python_index_from_utf16_offset(line, event.selection.end)
                if line[start:end] != selected_text:
                        start = line.find(selected_text)
                        if start < 0:
                                if pending_selection:
                                        pending_selection.clear()
                                        if selection_highlight_button.current:
                                                selection_highlight_button.current.disabled = True
                                                selection_highlight_button.current.update()
                                return
                        end = start + len(selected_text)
                pending_selection[:] = [(section, line_number, start, end)]
                if selection_highlight_button.current:
                        selection_highlight_button.current.disabled = False
                        selection_highlight_button.current.update()
                status.value = "Text selected. Choose Highlight selection to apply it."
                status.update()

        def highlight_selection(_):
                if not pending_selection:
                        status.value = "Select text in the document before highlighting."
                        page.update()
                        return
                section, line_number, start, end = pending_selection[0]
                range_key = str(line_number)
                ranges = section.highlight_ranges.setdefault(range_key, [])
                selected_range = (start, end)
                if selected_range in ranges:
                        ranges.remove(selected_range)
                        if not ranges:
                                section.highlight_ranges.pop(range_key, None)
                                status.value = f"Removed highlight on {section.heading}."
                else:
                        ranges.append(selected_range)
                        status.value = f"Highlighted selected text on {section.heading}."
                        ranges.sort()
                pending_selection.clear()
                if selection_highlight_button.current:
                        selection_highlight_button.current.disabled = True
                document.sync_annotations()
                render_content()

        def render_content():
                content_area.controls.clear()

                if not document.sections:
                        content_area.controls.append(
                                t.empty_state(ft.Icons.DESCRIPTION, "Nothing to show yet", "Add a section to start building this reviewer.", action=t.primary_button("Add section", ft.Icons.ADD, add_section))
                        )
                        page.update()
                        return

                # Build toolbar
                if not content_toolbar.current:
                        toolbar = ft.Row(spacing=10, wrap=True)
                        content_toolbar.current = toolbar
                content_toolbar.current.controls = [
                        t.secondary_button("Add section", icon=ft.Icons.ADD, on_click=add_section),
                ]
                if not (edit_mode.current and edit_mode.current.value):
                        content_toolbar.current.controls.append(t.secondary_button(
                                "Highlight selection",
                                icon=ft.Icons.HIGHLIGHT_ALT,
                                on_click=highlight_selection,
                                disabled=True,
                                ref=selection_highlight_button,
                        ))
                content_area.controls.append(content_toolbar.current)

                # Build document content
                for section in document.sections:
                        document_lines = []
                        if edit_mode.current and edit_mode.current.value:
                                document_lines.append(t.text_field(
                                        label="Section heading",
                                        value=section.heading,
                                        dense=True,
                                        on_change=lambda e, section_ref=section: update_heading(section_ref, e.control.value),
                                ))
                                document_lines.append(t.text_field(
                                        label="Reviewer content",
                                        value="\n".join(section.content),
                                        multiline=True,
                                        min_lines=8,
                                        max_lines=30,
                                        border=ft.InputBorder.OUTLINE,
                                        on_change=lambda e, section_ref=section: update_section_content(section_ref, e.control.value),
                                ))
                                document_lines.append(t.ghost_button(
                                        "Add paragraph",
                                        icon=ft.Icons.ADD,
                                        on_click=lambda e, section_ref=section: add_paragraph(section_ref),
                                ))
                        elif len(document.sections) > 1 or section.heading not in {"Document", "Content"}:
                                document_lines.append(
                                        ft.Text(
                                                section.heading,
                                                size=20,
                                                weight=ft.FontWeight.W_700,
                                                color=t.PAPER_TEXT,
                                                text_align=ft.TextAlign.LEFT,
                                        )
                                )
                        for line_index, line in enumerate(section.content, start=1) if not (edit_mode.current and edit_mode.current.value) else []:
                                line_key = annotation_key_for_text(line) or f"line-{line_index}"
                                note_value = section.notes.get(line_key, "")
                                is_highlighted = line_key in section.highlights
                                highlight_ranges = section.highlight_ranges.get(str(line_index), [])
                                text_spans = []
                                if highlight_ranges and not is_highlighted:
                                        position = 0
                                        for start, end in sorted(highlight_ranges):
                                                start = max(position, min(start, len(line)))
                                                end = min(end, len(line))
                                                if start >= end:
                                                        continue
                                                if position < start:
                                                        text_spans.append(ft.TextSpan(text=line[position:start]))
                                                text_spans.append(ft.TextSpan(
                                                        text=line[start:end],
                                                        style=ft.TextStyle(bgcolor=t.HIGHLIGHT, color=t.PAPER_TEXT, height=1.6),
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
                                        size=15 if not narrow else 16,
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
                                        on_click=lambda e, section_ref=section, key=line_key: toggle_highlight(section_ref, key, not (key in section_ref.highlights)) if (highlighter_mode.current.value if highlighter_mode.current else False) else None,
                                )
                                text_block = ft.Column(
                                        [text_container],
                                        spacing=4,
                                )
                                if is_highlighted:
                                        text_block.controls.append(
                                                ft.Row([
                                                        ft.TextField(
                                                                label="Note",
                                                                filled=True,
                                                                bgcolor="#FFF4CC",
                                                                color=t.PAPER_TEXT,
                                                                border_color=t.WARN,
                                                                focused_border_color=t.PRIMARY,
                                                                border_radius=10,
                                                                text_size=13,
                                                                label_style=ft.TextStyle(color=t.PAPER_MUTED),
                                                                value=note_value,
                                                                dense=True,
                                                                expand=True,
                                                                on_change=lambda e, section_ref=section, key=line_key: update_note(section_ref, key, e.control.value),
                                                        ),
                                                        ft.TextButton(
                                                                "Remove",
                                                                style=ft.ButtonStyle(color=t.DANGER),
                                                                icon=ft.Icons.DELETE,
                                                                on_click=lambda e, section_ref=section, key=line_key: toggle_highlight(section_ref, key, False),
                                                        ),
                                                ], spacing=10)
                                        )
                                elif highlight_ranges:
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
                        editing = bool(edit_mode.current and edit_mode.current.value)
                        paper_w = min(860, max(280, int((page.width or 1000) - 64)))
                        paper = ft.Container(
                                content=ft.Column(document_lines, spacing=10),
                                width=paper_w,
                                padding=ft.Padding.all(16 if narrow else 28),
                                bgcolor=t.PANEL if editing else t.PAPER,
                                border_radius=14,
                                border=ft.Border.all(1, t.LINE if editing else "#E4E1D8"),
                                shadow=None if editing else ft.BoxShadow(blur_radius=28, color=t.alpha("#000000", 0.4), offset=ft.Offset(0, 10), spread_radius=0),
                        )
                        content_area.controls.append(paper)

                page.update()

        def update_heading(section: DocumentSection, heading: str):
                section.heading = heading.strip() or "Untitled section"
                document.sync_annotations()

        def update_section_content(section: DocumentSection, content: str):
                new_lines = content.splitlines() or [""]
                baseline = section_edit_baselines.get(id(section))
                if baseline is not None:
                        base_lines, base_ranges = baseline
                else:
                        base_lines = section.content
                        base_ranges = {key: list(ranges) for key, ranges in section.highlight_ranges.items()}
                        section_edit_baselines[id(section)] = (list(base_lines), base_ranges)
                section.content = new_lines
                section.highlight_ranges = remap_highlight_ranges(base_lines, new_lines, base_ranges)
                document.sync_annotations()

        def add_paragraph(section: DocumentSection):
                section.content.append("")
                status.value = f"Added a paragraph to {section.heading}."
                render_content()

        def add_section(_):
                document.sections.append(DocumentSection("New section", [""]))
                status.value = "Added a section. Edit its heading and content."
                render_content()

        def on_highlighter_change(_):
                active = bool(highlighter_mode.current and highlighter_mode.current.value)
                status.value = f"Highlighter mode {'ON' if active else 'OFF'}"
                status.update()

        def update_note(section: DocumentSection, line_key: str, note_text: str):
                if note_text.strip():
                        section.notes[line_key] = note_text
                else:
                        section.notes.pop(line_key, None)
                document.annotations[section.heading] = dict(section.notes)
                status.value = f"Updated note for {section.heading} marker. Click Save reviewer to persist."
                status.update()

        def toggle_highlight(section: DocumentSection, line_key: str, active: bool):
                if active:
                        section.highlights.add(line_key)
                else:
                        section.highlights.discard(line_key)
                document.highlights[section.heading] = set(section.highlights)
                status.value = f"{'Highlighted' if active else 'Removed highlight'} on {section.heading}."
                render_content()

        def clear_line_ranges(section: DocumentSection, range_key: str):
                if section.highlight_ranges.pop(range_key, None) is not None:
                        document.sync_annotations()
                        status.value = f"Cleared partial highlights on {section.heading}."
                        render_content()

        def save_reviewer_file(_):
                nonlocal reviewer_path, has_target_path
                document.title = (title_field.value or "").strip() or document.title
                for section in document.sections:
                        valid_keys = {annotation_key_for_text(line) for line in section.content}
                        valid_keys.discard("")
                        valid_keys.update(
                                f"line-{index}"
                                for index, line in enumerate(section.content, start=1)
                                if not annotation_key_for_text(line)
                        )
                        section.notes = {
                                key: value.strip()
                                for key, value in section.notes.items()
                                if key in valid_keys and value.strip()
                        }
                        section.highlights.intersection_update(valid_keys)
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
                        if edit_mode.current and edit_mode.current.value:
                                capture_edit_baselines()
                        status.value = f"Reviewer saved to {reviewer_path.name}."
                except OSError as error:
                        status.value = str(error)
                page.update()

        def load_from_disk(_):
                nonlocal document
                target = file_path or (str(reviewer_path) if reviewer_path.exists() else "")
                document, _, message = load_best_document(target, reviewer_path)
                title_field.value = document.title
                pending_selection.clear()
                if edit_mode.current and edit_mode.current.value:
                        capture_edit_baselines()
                else:
                        section_edit_baselines.clear()
                status.value = message
                render_content()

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
                                        t.ghost_button("Reload", ft.Icons.REFRESH, load_from_disk),
                                ], spacing=6, wrap=True),
                                col={"xs": 12, "sm": 6, "md": 3},
                        ),
                ], spacing=8, run_spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                padding=ft.Padding.symmetric(horizontal=16, vertical=12),
                radius=14,
        )

        content_panel = ft.Container(
                content=content_area,
                expand=True,
                bgcolor="#0E1017",
                padding=4 if narrow else 16,
                border_radius=16,
                border=ft.Border.all(1, t.LINE),
                alignment=ft.Alignment(0.0, 0.0),
        )

        heading_controls = []
        if on_close:
                heading_controls.append(t.icon_button(ft.Icons.ARROW_BACK, "Back", on_close, color=t.TEXT))
        heading_controls.append(t.page_title("Document reviewer", 20 if narrow else 24))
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