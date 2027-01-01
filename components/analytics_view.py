"""Offline mastery analytics dashboard built from SQLite history."""

import flet as ft

import theme as t
from components.accessibility import sr, sr_heading
from database import get_analytics_snapshot


def _fmt_minutes(total: int) -> str:
	minutes = max(0, int(total))
	if minutes < 60:
		return f"{minutes}m"
	hours, rem = divmod(minutes, 60)
	return f"{hours}h {rem}m" if rem else f"{hours}h"


def _fmt_percent(value) -> str:
	return "—" if value is None else f"{int(value)}%"


def _summary_card(label: str, value: str, hint: str, color: str, icon=None, expand=None,
				 compact: bool = False, col=None) -> ft.Container:
	leading: list[ft.Control] = []
	if icon is not None:
		leading.append(ft.Container(
			content=ft.Icon(icon, size=15 if compact else 18, color=color),
			width=28 if compact else 36,
			height=28 if compact else 36,
			border_radius=8 if compact else 10,
			bgcolor=t.alpha(color, 0.14),
			alignment=ft.Alignment(0, 0),
		))
	leading.append(ft.Column([
		ft.Text(label, size=10 if compact else 11, weight=ft.FontWeight.W_600, color=t.MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
		ft.Text(value, size=16 if compact else 20, weight=ft.FontWeight.W_700, color=color),
		*([] if compact else [ft.Text(hint, size=11, color=t.MUTED, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS)]),
	], spacing=0, expand=True))
	return ft.Container(
		content=ft.Row(leading, spacing=6 if compact else 10, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		padding=ft.Padding.symmetric(horizontal=8 if compact else 14, vertical=8 if compact else 10),
		bgcolor=t.PANEL,
		border_radius=10 if compact else 12,
		border=ft.Border.all(1, t.LINE),
		expand=expand,
		col=col,
	)


def build_view(page: ft.Page, on_close=None) -> ft.Control:
	narrow = [(page.width or 1000) < 760]
	body = ft.Column(spacing=10 if narrow[0] else 14, expand=True, scroll=ft.ScrollMode.AUTO,
	                 horizontal_alignment=ft.CrossAxisAlignment.STRETCH)

	def refresh(_=None):
		try:
			snapshot = get_analytics_snapshot(days=14)
		except Exception as error:
			body.controls = [t.empty_state(ft.Icons.ERROR_OUTLINE, "Could not load progress", str(error))]
			page.update()
			return
		_render(snapshot)

	def _render(snapshot: dict):
		overall = snapshot.get("overall") or {}
		materials = snapshot.get("materials") or []
		controls: list[ft.Control] = []

		_card_col = {"xs": 6, "md": 3}
		summary_row = ft.ResponsiveRow([
			_summary_card(
				"Study time",
				_fmt_minutes(overall.get("minutes", 0)),
				f"{overall.get('sessions', 0)} focus session(s)",
				t.PRIMARY,
				icon=ft.Icons.TIMER_OUTLINED,
				compact=narrow[0],
				col=_card_col,
			),
			_summary_card(
				"Cards mastered",
				f"{overall.get('cards_mastered', 0)} / {overall.get('cards_total', 0)}",
				f"{overall.get('cards_due', 0)} due now",
				t.SUCCESS,
				icon=ft.Icons.STYLE_OUTLINED,
				compact=narrow[0],
				col=_card_col,
			),
			_summary_card(
				"Blurt recall",
				_fmt_percent(overall.get("blurt_score")),
				f"{overall.get('blurt_attempts', 0)} blurt attempt(s)",
				t.WARN,
				icon=ft.Icons.PSYCHOLOGY_OUTLINED,
				compact=narrow[0],
				col=_card_col,
			),
			_summary_card(
				"SQ3R completed",
				f"{overall.get('sq3r_completed', 0)} / {overall.get('sq3r_sections', 0)}",
				"Sections with all 5 steps",
				t.PRIMARY,
				icon=ft.Icons.CHECK_CIRCLE_OUTLINE,
				compact=narrow[0],
				col=_card_col,
			),
		], spacing=8, run_spacing=8)
		controls.append(summary_row)

		# ── Activity bars (last 14 days) ────────────────────────────────────
		activity = snapshot.get("activity") or []
		max_minutes = max((int(day.get("minutes", 0)) for day in activity), default=0)
		bars: list[ft.Control] = []
		for day in activity:
			minutes = int(day.get("minutes", 0))
			bar_h = 6 if minutes <= 0 else max(10, int(84 * minutes / max(1, max_minutes)))
			bars.append(ft.Column([
				ft.Container(height=bar_h, width=14, border_radius=4, bgcolor=t.PRIMARY if minutes else t.RAISED),
				ft.Text(str(day.get("date", "")).split()[-1], size=9, color=t.MUTED),
			], spacing=4, horizontal_alignment=ft.CrossAxisAlignment.CENTER))
		activity_summary = "; ".join(
			f"{day.get('date')}: {day.get('minutes', 0)} minutes, {day.get('reviews', 0)} card reviews, "
			f"{day.get('blurt', 0)} blurt attempts, {day.get('sq3r', 0)} SQ3R updates"
			for day in activity
		)
		controls.append(ft.Container(
			content=ft.Column([
				ft.Row([
					ft.Icon(ft.Icons.INSIGHTS_OUTLINED, size=16, color=t.PRIMARY),
					ft.Text("Study activity — last 14 days", size=14, weight=ft.FontWeight.W_700, color=t.TEXT),
				], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				sr(
					ft.Row(bars, spacing=6, wrap=False, scroll=ft.ScrollMode.AUTO, alignment=ft.MainAxisAlignment.START),
					label=f"Study minutes per day. {activity_summary}",
				),
				ft.Text("Bar height shows focus minutes. Card reviews and recall checks are included in the spoken summary.", size=11, color=t.MUTED),
			], spacing=8),
			padding=14,
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
		))

		# ── Per material ────────────────────────────────────────────────────
		material_rows: list[ft.Control] = []
		for mat in materials:
			cards = mat.get("cards") or {}
			mastery_pct = mat.get("mastery_percent")
			progress_val = (mastery_pct or 0) / 100.0
			meta_bits = []
			if mat.get("course_name"):
				meta_bits.append(mat["course_name"])
			meta_bits.append(f"{cards.get('total', 0)} card(s)")
			meta_bits.append(f"{cards.get('due', 0)} due")
			if mat.get("minutes"):
				meta_bits.append(_fmt_minutes(mat["minutes"]))
			if mat.get("blurt_score") is not None:
				meta_bits.append(f"Blurt {mat['blurt_score']}%")
			if mat.get("sq3r_sections"):
				meta_bits.append(f"SQ3R {mat['sq3r_completed']}/{mat['sq3r_sections']}")
			material_rows.append(ft.Container(
				content=ft.Column([
					ft.Row([
						ft.Text(mat.get("title", "Untitled"), size=13, weight=ft.FontWeight.W_600, color=t.TEXT, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
						t.pill(f"Mastered {_fmt_percent(mastery_pct)}" if mastery_pct is not None else "No card reviews", t.SUCCESS if (mastery_pct or 0) >= 70 else t.MUTED),
					], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
					ft.ProgressBar(value=progress_val, color=t.SUCCESS, bgcolor=t.RAISED, bar_height=5),
					ft.Text(" • ".join(meta_bits), size=11, color=t.MUTED),
				], spacing=5),
				padding=10,
				border_radius=10,
				bgcolor=t.RAISED,
			))
		controls.append(ft.Container(
			content=ft.Column([
				ft.Row([
					ft.Icon(ft.Icons.DESCRIPTION_OUTLINED, size=16, color=t.PRIMARY),
					ft.Text("Progress by material", size=14, weight=ft.FontWeight.W_700, color=t.TEXT),
				], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				*(material_rows or [ft.Text(
					"No reviewers or PDFs yet. Import study material to start tracking progress.",
					size=12, color=t.MUTED, italic=True,
				)]),
			], spacing=8),
			padding=14,
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
		))

		# ── Weak areas ──────────────────────────────────────────────────────
		weak_section_rows: list[ft.Control] = []
		for item in snapshot.get("weak_sections") or []:
			score = int(item.get("score", 0))
			tone = t.DANGER if score < 50 else (t.WARN if score < 75 else t.SUCCESS)
			weak_section_rows.append(ft.Container(
				content=ft.Row([
					ft.Column([
						ft.Text(item.get("material_title", "Untitled"), size=13, weight=ft.FontWeight.W_600, color=t.TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
						ft.Text(
							f"Section {str(item.get('section_id', ''))[:18]} • {item.get('attempts', 0)} blurt attempt(s) • {item.get('missing', 0)} missed term(s)",
							size=11, color=t.MUTED, max_lines=2, overflow=ft.TextOverflow.ELLIPSIS,
						),
					], spacing=2, expand=True),
					t.pill(f"{score}%", tone),
				], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				padding=10,
				border_radius=10,
				bgcolor=t.RAISED,
			))
		controls.append(ft.Container(
			content=ft.Column([
				ft.Row([
					ft.Icon(ft.Icons.TRACK_CHANGES, size=16, color=t.WARN),
					ft.Text("Weak areas — blurting recall", size=14, weight=ft.FontWeight.W_700, color=t.TEXT),
				], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				*(weak_section_rows or [ft.Text(
					"Run Blurting on a section to find weak areas. Lower recall scores appear first.",
					size=12, color=t.MUTED, italic=True,
				)]),
			], spacing=8),
			padding=14,
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
		))

		weak_card_rows: list[ft.Control] = []
		for item in snapshot.get("weak_cards") or []:
			weak_card_rows.append(ft.Row([
				ft.Text(
					f"{item.get('material_title', 'Untitled')} — card {str(item.get('card_id', ''))[:18]}",
					size=12, color=t.TEXT, expand=True, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS,
				),
				t.pill(f"{item.get('lapses', 0)} lapse(s)", t.DANGER),
				t.pill(f"{item.get('mastery', 'New')}", t.MUTED),
			], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER))
		if weak_card_rows:
			controls.append(ft.Container(
				content=ft.Column([
					ft.Row([
						ft.Icon(ft.Icons.STYLE_OUTLINED, size=16, color=t.DANGER),
						ft.Text("Cards that need attention (most lapses)", size=14, weight=ft.FontWeight.W_700, color=t.TEXT),
					], spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER),
					*weak_card_rows,
				], spacing=6),
				padding=14,
				bgcolor=t.PANEL,
				border_radius=12,
				border=ft.Border.all(1, t.LINE),
			))

		if not materials:
			controls = [t.empty_state(
				ft.Icons.INSIGHTS_OUTLINED,
				"No progress to show yet",
				"Study a reviewer, rate flashcards, run Blurting, or finish SQ3R steps. Your progress appears here, offline.",
			)]

		body.controls = controls
		page.update()

	header: list[ft.Control] = []
	if on_close:
		header.append(t.icon_button(ft.Icons.ARROW_BACK, "Back to library", on_close, color=t.TEXT))
	header.extend([
		ft.Container(
			content=ft.Column([
				sr_heading(ft.Text("Mastery & Progress", size=18 if narrow[0] else 20, weight=ft.FontWeight.W_700, color=t.TEXT), level=1),
				*([] if narrow[0] else [ft.Text("Study time, card mastery, and weak spots — saved on this device.", size=11, color=t.MUTED)]),
			], spacing=0),
			expand=True,
		),
		t.icon_button(ft.Icons.REFRESH, "Refresh progress", refresh, color=t.TEXT),
	])
	layout = ft.Column([
		ft.Container(
			content=ft.Row(header, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=12, vertical=8),
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
		),
		body,
	], expand=True, spacing=12, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)
	refresh()
	return layout
