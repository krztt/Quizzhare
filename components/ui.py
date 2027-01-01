"""Reusable UI shells shared by study screens.

These helpers remove duplicated header, progress, footer, and modal layout
boilerplate.  Every color comes from the semantic tokens in theme.py, so
dark, paper, and sepia modes all stay readable without local hex values.
"""
import flet as ft

import theme as t


def StatusBadge(text: str, tone: str = "primary", paper_cfg: dict | None = None,
				icon=None) -> ft.Container:
	"""Soft-tinted status chip (saved state, scope, mastery, and so on)."""
	return t.status_pill(text, tone, paper_cfg=paper_cfg, icon=icon)


def EmptyState(icon, title: str, hint: str, action=None, helper: str | None = None):
	"""Shared empty state: icon, title, helper line, and one clear action."""
	return t.empty_state(icon, title, hint, action=action, helper=helper)


def ModalShell(title: str, body, actions: list[ft.Control], *, page=None,
			   width: int = 420, max_height: int = 480, warning: bool = False,
			   spacing: int = 8) -> ft.AlertDialog:
	"""One modal helper: responsive height, scroll body, sticky footer actions.

	Put Cancel first and the primary (or destructive) action last.
	"""
	if isinstance(body, (list, tuple)):
		if page is not None:
			content = t.modal_body(page, list(body), width=width,
								   max_height=max_height, spacing=spacing)
		else:
			content = ft.Column(list(body), spacing=spacing, tight=True,
								scroll=ft.ScrollMode.AUTO)
	elif page is not None and isinstance(body, ft.Control):
		content = t.modal_body(page, [body], width=width, max_height=max_height,
							   spacing=spacing)
	else:
		content = body
	return t.dialog_shell(title, content, actions, warning=warning)


def Keycap(label: str, paper_cfg: dict | None = None) -> ft.Container:
	"""Small keyboard hint chip (Space, 1-4, H, Ctrl+S)."""
	pal = t.for_paper(paper_cfg)
	return ft.Container(
		content=ft.Text(
			label,
			size=10,
			weight=ft.FontWeight.W_600,
			color=pal["text_muted"],
			font_family="monospace",
		),
		padding=ft.Padding.symmetric(horizontal=5, vertical=1),
		border_radius=5,
		bgcolor=pal["bg_elevated"],
		border=ft.Border.all(1, pal["border_subtle"]),
	)


def HintRow(hints: list[tuple[str, str]], paper_cfg: dict | None = None) -> ft.Row:
	"""Row of keycap + label hints, e.g. [('Space', 'reveal'), ('1-4', 'rate')]."""
	pal = t.for_paper(paper_cfg)
	items: list[ft.Control] = []
	for key, label in hints:
		items.extend([
			Keycap(key, paper_cfg),
			ft.Text(label, size=11, color=pal["text_muted"]),
		])
	return ft.Row(items, spacing=6, wrap=True,
				  alignment=ft.MainAxisAlignment.CENTER,
				  vertical_alignment=ft.CrossAxisAlignment.CENTER)


def StudySessionShell(
	*,
	paper_cfg: dict | None = None,
	title: str | None = None,
	icon=None,
	progress_value: float | None = None,
	counter: str | None = None,
	scope: str | None = None,
	timer=None,
	on_exit=None,
	exit_tooltip: str = "Exit session",
	stage=None,
	footer: list[ft.Control] | None = None,
	primary_action: ft.Control | None = None,
	rating_buttons: list[ft.Control] | None = None,
	hints: list[tuple[str, str]] | None = None,
	narrow: bool = False,
	content_width: int = 860,
	top_extra: list[ft.Control] | None = None,
) -> ft.Container:
	"""Shared card-session frame: top bar, centered stage, pinned footer.

	Top bar holds progress + counter, an optional scope pill, an optional
	timer, and the exit button.  The stage is one subtle bordered surface.
	The footer holds the primary action and/or the rating buttons plus an
	optional keycap hint row.
	"""
	pal = t.for_paper(paper_cfg)
	width = min(t.CONTENT_MAX_WIDTH, max(280, int(content_width or t.CONTENT_MAX_WIDTH)))

	top: list[ft.Control] = []
	if title:
		title_children: list[ft.Control] = []
		if icon is not None:
			title_children.append(ft.Icon(icon, size=17, color=pal["primary_fg"]))
		title_children.append(ft.Text(
			title,
			size=t.TYPE_ROLES["section"][0],
			weight=t.TYPE_ROLES["section"][1],
			color=pal["text_primary"],
		))
		top.append(ft.Row(title_children, spacing=6, tight=True,
						  vertical_alignment=ft.CrossAxisAlignment.CENTER))
	if counter:
		top.append(ft.Text(
			counter,
			size=t.TYPE_ROLES["meta"][0],
			weight=ft.FontWeight.W_600,
			color=pal["text_secondary"],
		))
	if scope:
		top.append(StatusBadge(scope, "primary", paper_cfg=paper_cfg))
	if timer is not None:
		top.append(timer)
	if top_extra:
		top.extend(top_extra)
	if on_exit is not None:
		top.append(t.icon_button(
			ft.Icons.CLOSE,
			exit_tooltip,
			on_exit,
			color=pal["text_secondary"],
			paper_cfg=paper_cfg,
		))

	top_children: list[ft.Control] = []
	if top:
		top_children.append(ft.Row(
			top,
			spacing=8,
			wrap=True,
			vertical_alignment=ft.CrossAxisAlignment.CENTER,
		))
	if progress_value is not None:
		top_children.append(ft.Row([
			ft.Container(
				content=ft.ProgressBar(
					value=max(0.0, min(1.0, float(progress_value))),
					color=pal["primary_fg"],
					bgcolor=pal["bg_elevated"],
					bar_height=6,
					border_radius=3,
				),
				expand=True,
				height=6,
			),
		]))
	top_bar = ft.Container(
		content=ft.Column(top_children, spacing=6, tight=True),
		padding=ft.Padding.only(left=2, right=2, top=2, bottom=8),
	)

	stage_list: list[ft.Control] = []
	if isinstance(stage, (list, tuple)):
		stage_list = list(stage)
	elif stage is not None:
		stage_list = [stage]
	stage_body = ft.Column(
		stage_list,
		spacing=14,
		horizontal_alignment=ft.CrossAxisAlignment.CENTER,
		alignment=ft.MainAxisAlignment.CENTER,
	)
	stage_surface = ft.Container(
		content=stage_body,
		width=width,
		padding=16 if narrow else 24,
		bgcolor=pal["bg_surface"],
		border_radius=t.RADIUS["lg"],
		border=ft.Border.all(1, pal["border_subtle"]),
		alignment=ft.Alignment(0, 0),
	)

	footer_controls: list[ft.Control] = []
	if primary_action is not None:
		footer_controls.append(primary_action)
	if footer:
		footer_controls.extend(footer)
	footer_children: list[ft.Control] = []
	if footer_controls:
		footer_children.append(ft.Row(
			footer_controls,
			spacing=10,
			wrap=True,
			alignment=ft.MainAxisAlignment.CENTER,
			vertical_alignment=ft.CrossAxisAlignment.CENTER,
		))
	if rating_buttons:
		footer_children.append(ft.Row(
			rating_buttons,
			spacing=10,
			wrap=True,
			alignment=ft.MainAxisAlignment.CENTER,
			vertical_alignment=ft.CrossAxisAlignment.CENTER,
		))
	if hints and not narrow:
		footer_children.append(HintRow(hints, paper_cfg=paper_cfg))
	footer_bar = ft.Container(
		content=ft.Column(footer_children, spacing=10, tight=True,
						  horizontal_alignment=ft.CrossAxisAlignment.CENTER),
		padding=ft.Padding.only(left=2, right=2, top=10, bottom=2),
	) if footer_children else None

	children: list[ft.Control] = [top_bar, stage_surface]
	if footer_bar is not None:
		children.append(footer_bar)

	return ft.Container(
		content=ft.Column(children, spacing=6, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
		width=width,
		padding=12 if narrow else 14,
		bgcolor=pal["bg_canvas"] if not pal["dark"] else pal["bg_surface"],
		border_radius=t.RADIUS["xl"],
		border=ft.Border.all(1, pal["border_subtle"]),
	)
