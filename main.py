import json
from pathlib import Path

import flet as ft

import theme as t
from database import (
    add_material,
    add_course,
    delete_course,
    delete_material,
    get_courses,
    get_material_counts_by_course,
    get_materials,
    initialize_database,
    rename_course,
    touch_material_opened,
    update_material,
)
from file_handler import (
    DocumentSection,
    ParsedDocument,
    copy_into_storage,
    parse_document,
    parse_quiz,
    save_reviewer,
    unique_file_path,
)

# label, icon, accent color for each material type
MATERIAL_KINDS = {
    "quiz": ("Quiz", ft.Icons.QUIZ, t.SUCCESS),
    "pdf": ("PDF", ft.Icons.PICTURE_AS_PDF, t.DANGER),
    "revx": ("Reviewer", ft.Icons.EDIT_NOTE, t.PRIMARY),
    "json": ("Reviewer", ft.Icons.EDIT_NOTE, t.PRIMARY),
}


def plural(count, word):
    return f"{count} {word}" if count == 1 else f"{count} {word}s"


def main(page: ft.Page):
    page.title = "Quizzhare"
    t.apply_theme(page)
    page.padding = 0
    initialize_database()

    active_course_id = [None]
    active_course_title = [""]
    current_view = ["courses"]
    compact = [False]
    narrow = [False]
    in_subview = [False]
    search_query = [""]
    active_filter = ["all"]
    assets_dir = Path(__file__).parent / "assets"
    imports_dir = assets_dir / "imports"
    file_picker = ft.FilePicker()

    # ── Shared controls ────────────────────────────────────────────────────
    status_text = ft.Text("Ready.", color=t.MUTED, size=13, expand=True)
    status_bar = ft.Container(
        content=ft.Row([ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=t.MUTED), status_text], spacing=10),
        padding=ft.Padding.symmetric(horizontal=14, vertical=10),
        bgcolor=t.PANEL,
        border_radius=12,
        border=ft.Border.all(1, t.LINE),
    )
    page_heading = t.page_title("My courses")
    page_subtitle = t.subtitle("")
    back_link = t.ghost_button("All courses", ft.Icons.ARROW_BACK, lambda _: show_courses(), visible=False)

    # Search + filter bar (Section A). No expand=True on the field so it never
    # conflicts with non-flex containers or Row(wrap=True); it gets a fixed
    # width from its wrapper container in render_grid_only().
    search_field = t.text_field("Search courses, reviewers, quizzes...", dense=True)
    search_field.on_change = lambda e: on_search_change(e.control.value)
    filter_row = ft.Container()

    course_grid = ft.GridView(max_extent=300, child_aspect_ratio=1.5, spacing=16, run_spacing=16, expand=True)
    material_list = ft.ListView(spacing=10, expand=True, visible=False)
    empty_holder = ft.Container(visible=False)
    grid_area = ft.Column(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True, visible=False)

    def set_heading(title, sub=""):
        page_heading.value = title
        page_subtitle.value = sub
        page_subtitle.visible = bool(sub)

    # ── Dialogs ────────────────────────────────────────────────────────────
    def open_rename_dialog(dialog_title, current_title, on_save):
        title_field = t.text_field("Name", value=current_title, autofocus=True)
        error_label = ft.Text("", color=t.DANGER, size=12, visible=False)

        def show_error(message):
            error_label.value = message
            error_label.visible = True
            page.update()

        def save_title(_):
            title = (title_field.value or "").strip()
            if not title:
                show_error("Enter a name.")
                return
            error = on_save(title)
            if error:
                show_error(error)
                return
            page.pop_dialog()
            page.update()

        title_field.on_submit = save_title

        page.show_dialog(t.dialog_shell(
            dialog_title,
            ft.Column([title_field, error_label], tight=True, spacing=6, width=340),
            [
                t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
                t.primary_button("Save", ft.Icons.SAVE, save_title),
            ],
        ))

    def confirm_delete(dialog_title, message, on_confirm):
        def delete_record(_):
            page.pop_dialog()
            on_confirm()

        page.show_dialog(t.dialog_shell(
            dialog_title,
            ft.Text(message, color=t.MUTED, width=340),
            [
                t.ghost_button("Cancel", on_click=lambda _: page.pop_dialog()),
                t.danger_button("Delete", ft.Icons.DELETE, delete_record),
            ],
        ))

    # ── Navigation state ───────────────────────────────────────────────────
    nav_refs = {}
    compact_hidden = []

    def nav_item(key, icon, label, on_click):
        icon_control = ft.Icon(icon, size=20, color=t.MUTED)
        text_control = ft.Text(label, size=14, weight=ft.FontWeight.W_500, color=t.MUTED)
        compact_hidden.append(text_control)
        box = ft.Container(
            content=ft.Row([icon_control, text_control], spacing=12),
            padding=ft.Padding.symmetric(horizontal=12, vertical=11),
            border_radius=10,
            ink=True,
            on_click=on_click,
        )
        nav_refs[key] = (box, icon_control, text_control)
        return box

    bottom_refs = {}

    def bottom_item(key, icon, label, on_click):
        icon_control = ft.Icon(icon, size=22, color=t.MUTED)
        text_control = ft.Text(label, size=11, weight=ft.FontWeight.W_500, color=t.MUTED)
        box = ft.Container(
            content=ft.Column([icon_control, text_control], spacing=2, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.Padding.symmetric(vertical=8),
            border_radius=10,
            ink=True,
            expand=True,
            on_click=on_click,
        )
        bottom_refs[key] = (box, icon_control, text_control)
        return box

    def highlight_nav(key):
        for name, (box, icon_control, text_control) in bottom_refs.items():
            active = name == key
            icon_control.color = t.PRIMARY if active else t.MUTED
            text_control.color = t.TEXT if active else t.MUTED
            text_control.weight = ft.FontWeight.W_700 if active else ft.FontWeight.W_500
        for name, (box, icon_control, text_control) in nav_refs.items():
            active = name == key
            box.bgcolor = t.PRIMARY_SOFT if active else None
            icon_control.color = t.PRIMARY if active else t.MUTED
            text_control.color = t.TEXT if active else t.MUTED
            text_control.weight = ft.FontWeight.W_600 if active else ft.FontWeight.W_500

    def show_panels(toolbar=False, grid=False, items=False, form=False, reviewer=False, quiz=False, empty=False, library=False):
        course_actions.visible = toolbar
        back_link.visible = toolbar
        course_form.visible = form
        reviewer_maker_panel.visible = reviewer
        quiz_maker_panel.visible = quiz
        course_grid.visible = grid
        material_list.visible = items
        empty_holder.visible = empty
        filter_row.visible = library
        stats_row.visible = library
        grid_area.visible = library

    # ── Material tiles ─────────────────────────────────────────────────────
    def edit_material_title(material):
        def save(title):
            if update_material(material[0], title):
                status_text.value = f"Renamed material to {title}."
                refresh_current_view()
                render_library()
                return None
            return "This material no longer exists."

        open_rename_dialog("Rename material", material[2], save)

    def remove_material(material):
        def remove():
            if delete_material(material[0]):
                status_text.value = f"Deleted material: {material[2]}"
            else:
                status_text.value = "This material no longer exists."
            refresh_current_view()
            render_library()

        confirm_delete(
            "Delete material?",
            f"Remove {material[2]} from Quizzhare? The source file will be kept.",
            remove,
        )

    def material_tile(material, course_names=None):
        label, icon, color = MATERIAL_KINDS.get(material[3], ("File", ft.Icons.INSERT_DRIVE_FILE, t.MUTED))
        meta = [t.pill(label, color)]
        if course_names and material[1] in course_names:
            meta.append(ft.Text(course_names[material[1]], size=12, color=t.MUTED))
        tile = ft.Container(
            content=ft.Row([
                ft.Container(
                    content=ft.Icon(icon, color=color, size=22),
                    width=44,
                    height=44,
                    border_radius=12,
                    bgcolor=t.alpha(color, 0.14),
                    alignment=ft.Alignment(0, 0),
                ),
                ft.Column([
                    ft.Text(material[2], size=15, weight=ft.FontWeight.W_600, color=t.TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Row(meta, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ], spacing=4, expand=True),
                ft.PopupMenuButton(
                    icon=ft.Icons.MORE_VERT,
                    icon_color=t.MUTED,
                    items=[
                        ft.PopupMenuItem(content="Rename", icon=ft.Icons.EDIT, on_click=lambda _, item=material: edit_material_title(item)),
                        ft.PopupMenuItem(content="Delete", icon=ft.Icons.DELETE, on_click=lambda _, item=material: remove_material(item)),
                    ],
                ),
            ], spacing=14, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            bgcolor=t.PANEL,
            border_radius=14,
            border=ft.Border.all(1, t.LINE),
            ink=True,
            on_click=lambda _, item=material: launch_viewer(item[4], item[3], item[0]),
        )

        def hover(event):
            tile.border = ft.Border.all(1, color if str(event.data).lower() == "true" else t.LINE)
            tile.update()

        tile.on_hover = hover
        return tile

    def launch_viewer(file_path, material_type, material_id=None):
        if material_id is not None:
            touch_material_opened(material_id)

        def return_to_main(_=None):
            in_subview[0] = False
            page.controls.clear()
            page.title = "Quizzhare"
            t.apply_theme(page)
            page.padding = 0
            page.add(app_layout)
            refresh_current_view()

        if material_type == "quiz":
            from components.quiz_card import build_view
        else:
            from components.pdf_viewer import build_view
        viewer = build_view(page, file_path, return_to_main)

        in_subview[0] = True
        page.controls.clear()
        page.title = "Quizzhare"
        page.padding = 0
        page.add(ft.SafeArea(content=ft.Container(content=viewer, padding=12 if compact[0] else 20, expand=True), expand=True))
        status_text.value = "Opened material."
        page.update()

    # ── Course cards ───────────────────────────────────────────────────────
    def edit_course_title(course_id, course_title):
        def save(title):
            if any(course[0] != course_id and course[1].casefold() == title.casefold() for course in get_courses()):
                return "A course with that name already exists."
            if rename_course(course_id, title):
                status_text.value = f"Renamed course to {title}."
                if active_course_id[0] == course_id:
                    active_course_title[0] = title
                    page_heading.value = title
                refresh_courses()
                return None
            return "This course no longer exists."

        open_rename_dialog("Rename course", course_title, save)

    def remove_course(course_id, course_title):
        def remove():
            if delete_course(course_id):
                status_text.value = f"Deleted course: {course_title}. Source files were kept."
            else:
                status_text.value = "This course no longer exists."
            if active_course_id[0] == course_id:
                show_courses()
            else:
                refresh_courses()

        confirm_delete(
            "Delete course?",
            f"Delete {course_title} and its material records? Source files will be kept.",
            remove,
        )

    def create_course_card(course_id, course_title, material_count):
        accent = t.accent_for(course_id)[0]
        card = ft.Container(
            content=ft.Column([
                ft.Row([
                    ft.Container(
                        content=ft.Icon(ft.Icons.FOLDER_OPEN, color=accent, size=22),
                        width=44,
                        height=44,
                        border_radius=12,
                        bgcolor=t.alpha(accent, 0.16),
                        alignment=ft.Alignment(0, 0),
                    ),
                    ft.PopupMenuButton(
                        icon=ft.Icons.MORE_VERT,
                        icon_color=t.MUTED,
                        items=[
                            ft.PopupMenuItem(content="Rename", icon=ft.Icons.EDIT, on_click=lambda _, cid=course_id, title=course_title: edit_course_title(cid, title)),
                            ft.PopupMenuItem(content="Delete", icon=ft.Icons.DELETE, on_click=lambda _, cid=course_id, title=course_title: remove_course(cid, title)),
                        ],
                    ),
                ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
                ft.Column([
                    ft.Text(course_title, size=18, weight=ft.FontWeight.W_700, color=t.TEXT, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Row([t.pill(plural(material_count, "material"), accent)]),
                ], spacing=8),
            ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
            padding=16,
            bgcolor=t.PANEL,
            border_radius=18,
            border=ft.Border.all(1, t.LINE),
            ink=True,
            expand=True,
            on_click=lambda _, cid=course_id, title=course_title: select_course(cid, title),
        )

        def hover(event):
            card.border = ft.Border.all(1.5, accent if str(event.data).lower() == "true" else t.LINE)
            card.update()

        card.on_hover = hover
        return card

    def add_course_tile():
        icon = ft.Icon(ft.Icons.ADD, color=t.MUTED, size=26)
        label = ft.Text("New course", size=14, weight=ft.FontWeight.W_600, color=t.MUTED)
        tile = ft.Container(
            content=ft.Column([icon, label], alignment=ft.MainAxisAlignment.CENTER, horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=6),
            border_radius=18,
            border=ft.Border.all(1.5, t.LINE),
            ink=True,
            expand=True,
            on_click=open_course_form,
        )

        def hover(event):
            on = str(event.data).lower() == "true"
            tile.border = ft.Border.all(1.5, t.PRIMARY if on else t.LINE)
            icon.color = label.color = t.PRIMARY if on else t.MUTED
            tile.update()

        tile.on_hover = hover
        return tile

    def refresh_courses():
        counts = get_material_counts_by_course()
        courses = get_courses()
        cards = [create_course_card(c[0], c[1], counts.get(c[0], 0)) for c in courses]
        if cards:
            cards.append(add_course_tile())
        course_grid.controls = cards
        course_grid.visible = bool(cards)
        material_list.visible = False
        empty_holder.content = t.empty_state(
            ft.Icons.SCHOOL,
            "Create your first course",
            "Courses keep your PDFs, reviewers, and quizzes together.",
            action=t.primary_button("New course", ft.Icons.ADD, open_course_form),
        )
        empty_holder.visible = not cards and not course_form.visible
        if current_view[0] == "courses":
            set_heading("My courses", plural(len(courses), "course") if courses else "")
        page.update()

    def select_course(course_id, course_title):
        active_course_id[0] = course_id
        active_course_title[0] = course_title
        current_view[0] = "course"
        highlight_nav("courses")
        set_heading(course_title, "")
        show_panels(toolbar=True, library=True)
        render_library()

    # ── Reviewer maker ─────────────────────────────────────────────────────
    reviewer_title_field = t.text_field("Reviewer title", autofocus=True)
    reviewer_sections = ft.Column(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)
    reviewer_section_fields = []
    reviewer_maker_panel = ft.Column(visible=False, expand=True, spacing=14)

    def add_reviewer_section(_=None):
        heading_field = t.text_field("Section heading", value=f"Section {len(reviewer_section_fields) + 1}", expand=True)
        content_field = t.text_field(
            "Reviewer content",
            multiline=True,
            min_lines=6,
            max_lines=18,
        )
        fields = (heading_field, content_field)
        remove_button = t.icon_button(ft.Icons.DELETE_OUTLINE, "Remove section")
        card = t.surface(ft.Column([ft.Row([heading_field, remove_button], spacing=8), content_field], spacing=10))

        def remove_section(_):
            reviewer_sections.controls.remove(card)
            reviewer_section_fields.remove(fields)
            page.update()

        remove_button.on_click = remove_section
        reviewer_section_fields.append(fields)
        reviewer_sections.controls.append(card)
        page.update()

    def close_reviewer_maker(_=None):
        reviewer_maker_panel.visible = False
        refresh_current_view()
        render_library()

    def save_new_reviewer(_):
        title = (reviewer_title_field.value or "").strip()
        sections = [
            DocumentSection(
                heading_field.value.strip() or f"Section {index}",
                content_field.value.splitlines() or [""],
            )
            for index, (heading_field, content_field) in enumerate(reviewer_section_fields, start=1)
        ]
        if not title or not any(any(line.strip() for line in section.content) for section in sections):
            status_text.value = "Enter a reviewer title and add some content."
            page.update()
            return

        document = ParsedDocument(title, "REVX", sections)
        document.sync_annotations()
        reviewer_path = unique_file_path(assets_dir / "reviewers", title, ".revx", fallback="Untitled reviewer")
        try:
            save_reviewer(document, str(reviewer_path))
            add_material(active_course_id[0], title, "revx", str(reviewer_path))
            if active_course_id[0] is not None:
                status_text.value = f"Saved reviewer and added it to {active_course_title[0]}."
            else:
                status_text.value = f"Saved reviewer '{title}' to Recent materials."
            close_reviewer_maker()
        except OSError as error:
            status_text.value = str(error)
            page.update()

    def open_reviewer_maker(_):
        reviewer_title_field.value = ""
        reviewer_section_fields.clear()
        reviewer_sections.controls.clear()
        add_reviewer_section()
        show_panels(reviewer=True)
        set_heading("New reviewer", "Write your notes in sections. You can highlight and annotate them later.")
        page.update()

    reviewer_maker_panel.controls = [
        reviewer_title_field,
        ft.Row([
            ft.Text("Sections", size=18, weight=ft.FontWeight.W_600, color=t.TEXT),
            t.secondary_button("Add section", ft.Icons.ADD, add_reviewer_section),
        ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN),
        reviewer_sections,
        ft.Row([
            t.primary_button("Save reviewer", ft.Icons.SAVE, save_new_reviewer),
            t.ghost_button("Cancel", on_click=close_reviewer_maker),
        ]),
    ]

    # ── Quiz maker ─────────────────────────────────────────────────────────
    quiz_title_field = t.text_field("Quiz title", autofocus=True)
    quiz_question_rows = ft.Column(spacing=12, scroll=ft.ScrollMode.AUTO, expand=True)
    quiz_question_fields = []
    quiz_maker_panel = ft.Column(visible=False, expand=True, spacing=14)
    quiz_course = [None, ""]
    quiz_status = ft.Text(color=t.DANGER, size=13)

    def add_quiz_question(_=None):
        question_field = t.text_field("Question", expand=True)
        type_field = t.dropdown(
            "Type",
            value="multiple_choice",
            options=[
                ft.dropdown.Option("multiple_choice", "Multiple choice"),
                ft.dropdown.Option("identification", "Identification"),
            ],
            width=190,
        )
        option_fields = [t.text_field(f"Option {index}", expand=True) for index in range(1, 5)]
        options_row = ft.ResponsiveRow(
            [ft.Container(content=field, col={"xs": 12, "sm": 6, "lg": 3}) for field in option_fields],
            visible=type_field.value == "multiple_choice",
            spacing=8,
            run_spacing=8,
        )
        answer_field = t.text_field(
            "Correct answer",
            helper_text="For multiple choice, type one of the options exactly.",
            expand=True,
        )
        delete_button = t.icon_button(ft.Icons.DELETE_OUTLINE, "Remove question")
        row = t.surface(
            ft.Column([
                ft.ResponsiveRow([
                    ft.Container(content=type_field, col={"xs": 12, "sm": 4}),
                    ft.Container(content=question_field, col={"xs": 10, "sm": 7}),
                    ft.Container(content=delete_button, col={"xs": 2, "sm": 1}),
                ], spacing=8, run_spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                options_row,
                answer_field,
            ], spacing=10),
        )

        def change_type(event):
            options_row.visible = event.control.value == "multiple_choice"
            if not options_row.visible:
                for option_field in option_fields:
                    option_field.value = ""
            options_row.update()

        def remove_question(_):
            quiz_question_rows.controls.remove(row)
            quiz_question_fields.remove(question_data)
            page.update()

        type_field.on_select = change_type
        delete_button.on_click = remove_question
        question_data = {
            "question": question_field,
            "type": type_field,
            "options": option_fields,
            "answer": answer_field,
        }
        quiz_question_fields.append(question_data)
        quiz_question_rows.controls.append(row)
        page.update()

    def close_quiz_maker(_=None):
        quiz_maker_panel.visible = False
        refresh_current_view()
        render_library()

    def save_new_quiz(_):
        title = (quiz_title_field.value or "").strip()
        questions = []
        for index, fields in enumerate(quiz_question_fields, start=1):
            question = (fields["question"].value or "").strip()
            answer = (fields["answer"].value or "").strip()
            options = [(field.value or "").strip() for field in fields["options"] if (field.value or "").strip()]
            if not question or not answer:
                quiz_status.value = f"Question {index} needs text and an answer."
                page.update()
                return
            if fields["type"].value == "multiple_choice":
                matched_answer = next((opt for opt in options if opt.casefold() == answer.casefold()), None)
                if len(options) < 2 or matched_answer is None:
                    quiz_status.value = f"Question {index} needs two options and a matching correct answer."
                    page.update()
                    return
                answer = matched_answer
            question_data = {
                "type": fields["type"].value,
                "question": question,
                "answer": answer,
            }
            if fields["type"].value == "multiple_choice":
                question_data["options"] = options
            questions.append(question_data)

        if not title or not questions:
            quiz_status.value = "Add a quiz title and at least one question."
            page.update()
            return

        quiz_path = unique_file_path(assets_dir / "exports", title, ".json", fallback="Untitled quiz")
        try:
            quiz_path.parent.mkdir(parents=True, exist_ok=True)
            quiz_path.write_text(json.dumps({"title": title, "questions": questions}, indent=2), encoding="utf-8")
            add_material(quiz_course[0], title, "quiz", str(quiz_path))
        except OSError as error:
            quiz_status.value = str(error)
            page.update()
            return

        quiz_status.value = ""
        saved_course_id, saved_course_title = quiz_course
        close_quiz_maker()
        select_course(saved_course_id, saved_course_title)
        render_library()
        status_text.value = f"Saved quiz to {saved_course_title}."
        page.update()

    def open_quiz_form(_):
        if active_course_id[0] is None:
            status_text.value = "Create or select a course before adding a quiz."
            page.update()
            return
        quiz_course[:] = [active_course_id[0], active_course_title[0]]
        quiz_title_field.value = ""
        quiz_question_fields.clear()
        quiz_question_rows.controls.clear()
        quiz_status.value = ""
        add_quiz_question()
        show_panels(quiz=True)
        set_heading("New quiz", f"Saving to {active_course_title[0]}")
        page.update()

    quiz_maker_panel.controls = [
        quiz_title_field,
        ft.Row([
            ft.Text("Questions", size=18, weight=ft.FontWeight.W_600, color=t.TEXT),
            t.secondary_button("Add question", ft.Icons.ADD, add_quiz_question),
        ], alignment=ft.MainAxisAlignment.SPACE_BETWEEN, wrap=True),
        quiz_question_rows,
        quiz_status,
        ft.Row([
            t.primary_button("Save quiz", ft.Icons.SAVE, save_new_quiz),
            t.ghost_button("Cancel", on_click=close_quiz_maker),
        ], wrap=True),
    ]

    # ── Course form ────────────────────────────────────────────────────────
    course_name_field = t.text_field("Course name", dense=True, expand=True)

    def close_course_form():
        course_name_field.value = ""
        course_form.visible = False
        refresh_courses()

    def add_new_course(_):
        name = (course_name_field.value or "").strip()
        if not name:
            status_text.value = "Enter a course name."
        elif any(course[1].casefold() == name.casefold() for course in get_courses()):
            status_text.value = "A course with that name already exists."
        else:
            create_course(name)
            status_text.value = f"Created course: {name}"
            close_course_form()
            return
        page.update()

    course_name_field.on_submit = add_new_course
    course_form = t.surface(
        ft.ResponsiveRow([
            ft.Container(content=course_name_field, col={"xs": 12, "md": 8}),
            ft.Container(content=t.primary_button("Create course", ft.Icons.CHECK, add_new_course), col={"xs": 6, "md": 2}),
            ft.Container(content=t.ghost_button("Cancel", on_click=lambda _: close_course_form()), col={"xs": 6, "md": 2}),
        ], spacing=8, run_spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
        visible=False,
    )

    # ── Imports ────────────────────────────────────────────────────────────
    async def import_file(_):
        if active_course_id[0] is None:
            status_text.value = "Create or select a course before importing material."
            page.update()
            return
        files = await file_picker.pick_files(allow_multiple=False, file_type=ft.FilePickerFileType.CUSTOM, allowed_extensions=["revx", "json", "pdf"])
        if not files:
            status_text.value = "Import cancelled."
        else:
            try:
                document = parse_document(files[0].path)
                stored_path = copy_into_storage(files[0].path, imports_dir, document.title, managed_root=assets_dir)
                add_material(active_course_id[0], document.title, document.file_type.lower(), str(stored_path))
                status_text.value = f"Imported material: {document.title}"
                select_course(active_course_id[0], active_course_title[0])
                render_library()
            except (OSError, ValueError) as error:
                status_text.value = str(error)
        page.update()

    async def import_quiz(_):
        if active_course_id[0] is None:
            status_text.value = "Create or select a course before importing a quiz."
            page.update()
            return
        files = await file_picker.pick_files(allow_multiple=False, file_type=ft.FilePickerFileType.CUSTOM, allowed_extensions=["json"])
        if not files:
            status_text.value = "Quiz import cancelled."
        else:
            try:
                quiz = parse_quiz(files[0].path)
                stored_path = copy_into_storage(files[0].path, assets_dir / "exports", quiz["title"], managed_root=assets_dir)
                add_material(active_course_id[0], quiz["title"], "quiz", str(stored_path))
                status_text.value = f"Imported quiz: {quiz['title']}"
                select_course(active_course_id[0], active_course_title[0])
                render_library()
            except (OSError, ValueError) as error:
                status_text.value = str(error)
        page.update()

    # ── Top-level views ────────────────────────────────────────────────────
    def show_courses(_=None):
        active_course_id[0] = None
        current_view[0] = "courses"
        highlight_nav("courses")
        show_panels()
        refresh_courses()

    def show_recent(_=None):
        active_course_id[0] = None
        current_view[0] = "recent"
        highlight_nav("recent")
        materials = get_materials(order_by_recent=True)
        course_names = {course[0]: course[1] for course in get_courses()}
        set_heading("Recent materials", plural(len(materials), "material") if materials else "")
        show_panels(items=True)
        material_list.controls = [material_tile(material, course_names) for material in materials] or [
            t.empty_state(ft.Icons.HISTORY, "Nothing here yet", "Materials you add or open will show up here.")
        ]
        page.update()

    def show_shared(_=None):
        active_course_id[0] = None
        current_view[0] = "shared"
        highlight_nav("shared")
        set_heading("Shared with me")
        show_panels(items=True)
        material_list.controls = [
            t.empty_state(ft.Icons.PEOPLE_OUTLINE, "Nothing shared yet", "Materials other people share with you will appear here.")
        ]
        page.update()

    def open_course_form(_=None):
        active_course_id[0] = None
        current_view[0] = "courses"
        highlight_nav("courses")
        show_panels(form=True)
        course_name_field.focus()
        refresh_courses()

    def refresh_current_view():
        if current_view[0] == "course" and active_course_id[0] is not None:
            select_course(active_course_id[0], active_course_title[0])
        elif current_view[0] == "recent":
            show_recent()
        elif current_view[0] == "shared":
            show_shared()
        else:
            show_courses()

    # ── Library (stats, filters, material grid) ────────────────────────────
    courses_cache = []
    materials_cache = []

    def course_name_map():
        return {course[0]: course[1] for course in courses_cache}

    def _kind_group(material_type):
        if material_type == "quiz":
            return "quizzes"
        return "docs"

    def _material_search_text(item):
        material_id, course_id, title, material_type = item[0], item[1], item[2], item[3]
        course_title = course_name_map().get(course_id, "")
        return f"{title} {course_title} {material_type}".casefold()

    def _filtered_materials():
        query = search_query[0].strip().casefold()
        items = []
        for item in materials_cache:
            if active_filter[0] != "all" and _kind_group(item[3]) != active_filter[0]:
                continue
            if query and query not in _material_search_text(item):
                continue
            items.append(item)
        return items

    def on_search_change(value):
        search_query[0] = value or ""
        render_grid_only()

    def set_filter(key):
        active_filter[0] = key
        render_library()

    def _filter_chip(key, label):
        selected = active_filter[0] == key
        return ft.Container(
            content=ft.Text(label, size=13, weight=ft.FontWeight.W_600,
                            color=t.PRIMARY if selected else t.MUTED),
            padding=ft.Padding.symmetric(horizontal=14, vertical=8),
            border_radius=20,
            bgcolor=t.PRIMARY_SOFT if selected else t.PANEL,
            border=ft.Border.all(1, t.PRIMARY if selected else t.LINE),
            ink=True,
            on_click=lambda _, k=key: set_filter(k),
        )

    def _stat_card(label: str, value: int, icon_name, color: str, expand: bool = False) -> ft.Container:
        # tight=True keeps each card at its natural width; otherwise a Row with
        # wrap=True gives every child 100% width and stacks them vertically.
        return ft.Container(
            content=ft.Row([
                ft.Container(
                    content=ft.Icon(icon_name, size=18, color=color),
                    padding=8,
                    border_radius=10,
                    bgcolor=t.alpha(color, 0.14),
                ),
                ft.Column([
                    ft.Text(str(value), size=16, weight=ft.FontWeight.W_700, color=t.TEXT),
                    ft.Text(label, size=11, color=t.MUTED),
                ], spacing=0),
            ], spacing=10, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.Padding.symmetric(horizontal=14, vertical=10),
            bgcolor=t.PANEL,
            border_radius=12,
            border=ft.Border.all(1, t.LINE),
            expand=expand,
        )

    stats_row = ft.Row(spacing=12, run_spacing=10, wrap=True)

    def _build_material_card(item, cmap, *, expand=False):
        material_id, course_id, title, material_type, file_path = item[0], item[1], item[2], item[3], item[4]
        label, icon, color = MATERIAL_KINDS.get(material_type, ("File", ft.Icons.INSERT_DRIVE_FILE, t.MUTED))
        meta = [t.pill(label, color)]
        if course_id in cmap:
            meta.append(ft.Text(cmap[course_id], size=12, color=t.MUTED))
        return ft.Container(
            content=ft.Row([
                ft.Container(
                    content=ft.Icon(icon, color=color, size=22),
                    width=44,
                    height=44,
                    border_radius=12,
                    bgcolor=t.alpha(color, 0.14),
                    alignment=ft.Alignment(0, 0),
                ),
                ft.Column([
                    ft.Text(title, size=15, weight=ft.FontWeight.W_600, color=t.TEXT,
                            max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
                    ft.Row(meta, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
                ], spacing=4, expand=True),
                ft.PopupMenuButton(
                    icon=ft.Icons.MORE_VERT,
                    icon_color=t.MUTED,
                    items=[
                        ft.PopupMenuItem(content="Rename", icon=ft.Icons.EDIT,
                                         on_click=lambda _, mid=material_id: rename_material_by_id(mid)),
                        ft.PopupMenuItem(content="Delete", icon=ft.Icons.DELETE,
                                         on_click=lambda _, mid=material_id: delete_material_by_id(mid)),
                    ],
                ),
            ], spacing=14, vertical_alignment=ft.CrossAxisAlignment.CENTER),
            padding=ft.Padding.symmetric(horizontal=16, vertical=12),
            bgcolor=t.PANEL,
            border_radius=14,
            border=ft.Border.all(1, t.LINE),
            ink=True,
            # Section C: no col={...} — inside chunked ft.Rows the cards simply
            # share the line via expand=True.
            expand=True,
            on_click=lambda _, path=file_path, mt=material_type, mid=material_id: launch_viewer(path, mt, mid),
        )

    def rename_material_by_id(material_id):
        material = next((m for m in get_materials() if m[0] == material_id), None)
        if material is None:
            status_text.value = "This material no longer exists."
            page.update()
            return
        edit_material_title(material)

    def delete_material_by_id(material_id):
        material = next((m for m in get_materials() if m[0] == material_id), None)
        if material is None:
            status_text.value = "This material no longer exists."
            page.update()
            return
        remove_material(material)

    def handle_new_reviewer(_=None):
        open_reviewer_maker()

    def _grid_columns() -> int:
        w = page.width or 1000
        content_w = w - (260 if not narrow[0] else 24)
        if content_w < 540:
            return 1
        if content_w < 900:
            return 2
        return 3

    last_cols = [_grid_columns()]

    def render_grid_only():
        if in_subview[0]:
            return
        chips = [
            _filter_chip("all", "All"),
            _filter_chip("docs", "Reviewers & PDFs"),
            _filter_chip("quizzes", "Quizzes"),
        ]
        if narrow[0]:
            filter_row.content = ft.Column(
                [ft.Row(chips, spacing=6, wrap=True), search_field],
                spacing=8,
                horizontal_alignment=ft.CrossAxisAlignment.STRETCH,
            )
        else:
            filter_row.content = ft.Row(
                [*chips, ft.Container(expand=True), ft.Container(content=search_field, width=280)],
                spacing=6,
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
            )

        items = _filtered_materials()
        cmap = course_name_map()
        grid_area.controls.clear()

        if not items:
            heading = "No matching items" if search_query[0].strip() else "This space is empty"
            sub = (
                "Try clearing the search query or switching filters."
                if search_query[0].strip()
                else "Create a reviewer from a strategy template, import a PDF/DOCX/TXT, or build a quiz."
            )
            grid_area.controls.append(t.empty_state(
                ft.Icons.AUTO_STORIES,
                heading,
                sub,
                action=t.primary_button("New Reviewer", ft.Icons.ADD, handle_new_reviewer),
            ))
        else:
            cols = _grid_columns()
            last_cols[0] = cols
            cards = [_build_material_card(item, cmap) for item in items]
            # Section D: chunked plain ft.Rows instead of ft.ResponsiveRow.
            for i in range(0, len(cards), cols):
                chunk = cards[i : i + cols]
                while len(chunk) < cols:
                    chunk.append(ft.Container(expand=True))
                grid_area.controls.append(
                    ft.Row(chunk, spacing=12, vertical_alignment=ft.CrossAxisAlignment.START)
                )
        page.update()

    def render_library():
        nonlocal courses_cache, materials_cache
        courses_cache = get_courses()
        materials_cache = get_materials(active_course_id[0]) \
            if active_course_id[0] is not None else get_materials(order_by_recent=True)
        total_docs = sum(1 for m in materials_cache if _kind_group(m[3]) == "docs")
        total_quizzes = sum(1 for m in materials_cache if _kind_group(m[3]) == "quizzes")
        stats_row.wrap = narrow[0]
        stats_row.controls = [
            _stat_card("Courses", len(courses_cache), ft.Icons.FOLDER_OUTLINED, t.PRIMARY, expand=not narrow[0]),
            _stat_card("Reviewers & PDFs", total_docs, ft.Icons.DESCRIPTION_OUTLINED, t.WARN, expand=not narrow[0]),
            _stat_card("Quizzes", total_quizzes, ft.Icons.QUIZ_OUTLINED, t.SUCCESS, expand=not narrow[0]),
        ]
        render_grid_only()

    # ── Course toolbar ─────────────────────────────────────────────────────
    course_actions = ft.Row([
        t.primary_button("Import file", ft.Icons.FILE_UPLOAD, import_file),
        t.secondary_button("Import quiz", ft.Icons.UPLOAD_FILE, import_quiz),
        t.secondary_button("New quiz", ft.Icons.QUIZ, open_quiz_form),
        t.secondary_button("New reviewer", ft.Icons.EDIT_DOCUMENT, open_reviewer_maker),
    ], visible=False, wrap=True, spacing=8, run_spacing=8)

    # ── Sidebar ────────────────────────────────────────────────────────────
    brand_text = ft.Text("Quizzhare", size=20, weight=ft.FontWeight.W_700, color=t.TEXT)
    compact_hidden.append(brand_text)
    brand = ft.Row([
        ft.Container(
            content=ft.Icon(ft.Icons.SCHOOL, color="#0E1226", size=22),
            width=40,
            height=40,
            border_radius=12,
            bgcolor=t.PRIMARY,
            alignment=ft.Alignment(0, 0),
        ),
        brand_text,
    ], spacing=12)

    new_course_full = t.primary_button("New course", ft.Icons.ADD, open_course_form, expand=True)
    sidebar = ft.Container(
        content=ft.Column([
            brand,
            ft.Container(height=6),
            ft.Row([new_course_full]),
            ft.Container(height=6),
            nav_item("courses", ft.Icons.FOLDER_SPECIAL, "My courses", show_courses),
            nav_item("recent", ft.Icons.HISTORY, "Recent materials", show_recent),
            nav_item("shared", ft.Icons.PEOPLE_OUTLINE, "Shared with me", show_shared),
        ], spacing=4),
        width=248,
        padding=16,
        bgcolor=t.PANEL,
        border=ft.Border(right=ft.BorderSide(1, t.LINE)),
    )

    # ── Main layout ────────────────────────────────────────────────────────
    mobile_new_course = ft.IconButton(
        ft.Icons.ADD,
        tooltip="New course",
        on_click=open_course_form,
        visible=False,
        icon_color="#0E1226",
        style=ft.ButtonStyle(bgcolor=t.PRIMARY, shape=ft.RoundedRectangleBorder(radius=12)),
    )
    main_content = ft.Container(
        content=ft.Column([
            back_link,
            ft.Row([ft.Column([page_heading, page_subtitle], spacing=2, expand=True), mobile_new_course], vertical_alignment=ft.CrossAxisAlignment.CENTER),
            course_actions,
            course_form,
            reviewer_maker_panel,
            quiz_maker_panel,
            empty_holder,
            course_grid,
            material_list,
            stats_row,
            filter_row,
            grid_area,
            status_bar,
        ], expand=True, spacing=16),
        expand=True,
        padding=ft.Padding.symmetric(horizontal=32, vertical=24),
    )

    bottom_bar = ft.Container(
        content=ft.Row([
            bottom_item("courses", ft.Icons.FOLDER_SPECIAL, "Courses", show_courses),
            bottom_item("recent", ft.Icons.HISTORY, "Recent", show_recent),
            bottom_item("shared", ft.Icons.PEOPLE_OUTLINE, "Shared", show_shared),
        ], spacing=4),
        padding=ft.Padding.symmetric(horizontal=8, vertical=2),
        bgcolor=t.PANEL,
        border=ft.Border(top=ft.BorderSide(1, t.LINE)),
        visible=False,
    )

    app_layout = ft.SafeArea(
        content=ft.Column([
            ft.Row(
                [sidebar, main_content],
                expand=True,
                spacing=0,
                vertical_alignment=ft.CrossAxisAlignment.STRETCH,
            ),
            bottom_bar,
        ], expand=True, spacing=0),
        expand=True,
    )

    def apply_layout(_=None, update=True):
        is_narrow = (page.width or 1000) < 720
        compact[0] = is_narrow
        sidebar.visible = not is_narrow
        bottom_bar.visible = is_narrow
        mobile_new_course.visible = is_narrow
        main_content.padding = ft.Padding.symmetric(horizontal=16 if is_narrow else 32, vertical=12 if is_narrow else 24)
        page_heading.size = 22 if is_narrow else 28
        course_grid.max_extent = 520 if is_narrow else 300
        course_grid.child_aspect_ratio = 2.8 if is_narrow else 1.5
        course_grid.spacing = course_grid.run_spacing = 12 if is_narrow else 16
        course_actions.wrap = not is_narrow
        course_actions.scroll = ft.ScrollMode.AUTO if is_narrow else None
        if update:
            page.update()

    # Section D: resize handler for the library grid — re-renders when the
    # narrow breakpoint or the computed column count changes.
    def on_resize(_=None):
        if in_subview[0]:
            return
        was_narrow = narrow[0]
        narrow[0] = (page.width or 1000) < 760
        if narrow[0] != was_narrow or _grid_columns() != last_cols[0]:
            render_library()

    page.on_resize = on_resize
    apply_layout(update=False)
    highlight_nav("courses")
    page.add(app_layout)
    show_courses()


if __name__ == "__main__":
    ft.run(main)