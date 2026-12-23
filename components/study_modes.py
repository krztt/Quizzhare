import asyncio
import math
import re
import time
from pathlib import Path
from typing import Any

import flet as ft

import theme as t
from components import srs_engine
from components.pdf_maker import (
	PDF_TEMPLATES,
	PdfExportOptions,
	export_study_pdf,
	pdf_maker_available,
)
from database import (
	add_material,
	delete_blurt_attempt,
	get_blurt_attempts,
	get_card_srs_map,
	get_study_session_stats,
	log_blurt_attempt,
	log_study_session,
	reset_card_srs,
	upsert_card_srs,
)
from file_handler import (
	DocumentSection,
	Flashcard,
	HighlightEntry,
	POMODORO_PRESETS,
	ParsedDocument,
	new_id,
	sanitize_filename,
	unique_file_path,
)
from components.comprehension_helpers import (
	build_vocab_hint,
	detect_feynman_gaps,
	find_missing_terms,
	find_term_spans,
)
from components.voice_input import OfflineVoiceRecorder, voice_availability

_MASTERY_COLORS = {
	"New": t.MUTED,
	"Learning": t.WARN,
	"Reviewing": t.PRIMARY,
	"Mastered": t.SUCCESS,
}

_RATING_COLORS = {
	"again": t.DANGER,
	"hard": t.WARN,
	"good": t.SUCCESS,
	"easy": t.PRIMARY,
}


# ── Printable PDF Export Dialog ─────────────────────────────────────────────
def open_pdf_export_dialog(
	page: ft.Page,
	document: ParsedDocument,
	exports_dir: Path,
	course_id: int | None = None,
	on_status=None,
):
	ok, hint = pdf_maker_available()
	if not ok:
		page.show_dialog(t.dialog_shell(
			"PDF Maker unavailable",
			ft.Text(hint, color=t.MUTED, width=t.dialog_content_width(page, 380)),
			[t.primary_button("OK", ft.Icons.CHECK, lambda _: page.pop_dialog())],
		))
		return

	default_template = document.preferred_mode if document.preferred_mode in {"cornell", "cloze", "cards"} else "classic"
	template_dd = t.dropdown(
		"Strategy template",
		value=default_template,
		options=[ft.dropdown.Option(item["id"], item["label"]) for item in PDF_TEMPLATES],
	)
	template_desc = ft.Text("", color=t.MUTED, size=12)
	paper_dd = t.dropdown(
		"Paper size",
		value="A4",
		options=[
			ft.dropdown.Option("A4", "A4 (210 × 297 mm)"),
			ft.dropdown.Option("Letter", "Letter (8.5 × 11 in)"),
		],
	)
	filename_field = t.text_field(
		"Output filename (without .pdf)",
		value=f"{sanitize_filename(document.title, 'study_guide')}_{default_template}",
	)

	include_notes_cb = ft.Checkbox(label="Include inline highlight notes", value=True)
	include_appendix_cb = ft.Checkbox(label="Include highlights & page-notes appendix", value=True)
	cornell_blank_cb = ft.Checkbox(label="Blank ruled notes column (handwriting practice)", value=False)
	cornell_auto_cues_cb = ft.Checkbox(label="Auto-fill cues from highlights", value=True)
	cloze_word_bank_cb = ft.Checkbox(label="Include Word Bank (short phrases)", value=True)
	cloze_answer_key_cb = ft.Checkbox(label="Include separate Answer Key page", value=True)
	cards_include_hl_cb = ft.Checkbox(label="Include flashcards generated from highlights", value=True)
	card_layout_rg = ft.RadioGroup(
		value="duplex",
		content=ft.Column([
			ft.Radio(value="duplex", label="Duplex 2×4 grid (mirrored backs for long-edge flip)"),
			ft.Radio(value="fold", label="Single-sided fold-in-half (4 cards per page)"),
		], spacing=2),
	)
	add_to_course_cb = ft.Checkbox(
		label="Also add exported PDF to this course library",
		value=False,
		visible=course_id is not None,
	)

	classic_group = ft.Column([include_appendix_cb], spacing=2)
	cornell_group = ft.Column([cornell_blank_cb, cornell_auto_cues_cb], spacing=2)
	cloze_group = ft.Column([cloze_word_bank_cb, cloze_answer_key_cb], spacing=2)
	cards_group = ft.Column([
		cards_include_hl_cb,
		ft.Text("Print layout", size=12, weight=ft.FontWeight.W_600, color=t.TEXT),
		card_layout_rg,
	], spacing=4)
	err_text = ft.Text("", color=t.DANGER, size=12, visible=False)
	busy_row = ft.Row([
		ft.ProgressRing(width=16, height=16, stroke_width=2, color=t.PRIMARY),
		ft.Text("Generating printable PDF...", size=12, color=t.MUTED),
	], spacing=8, visible=False)

	def sync_visibility(update_filename: bool = False):
		chosen = template_dd.value or "classic"
		meta = next((item for item in PDF_TEMPLATES if item["id"] == chosen), PDF_TEMPLATES[0])
		template_desc.value = meta["description"]
		classic_group.visible = chosen == "classic"
		cornell_group.visible = chosen == "cornell"
		cloze_group.visible = chosen == "cloze"
		cards_group.visible = chosen == "cards"
		include_notes_cb.visible = chosen in ("classic", "cornell")
		if update_filename:
			filename_field.value = f"{sanitize_filename(document.title, 'study_guide')}_{chosen}"
		err_text.visible = False

	def on_template_change(_):
		sync_visibility(update_filename=True)
		page.update()

	template_dd.on_select = on_template_change
	sync_visibility(update_filename=False)

	cancelled = [False]
	export_btn = t.primary_button("Export PDF", ft.Icons.DOWNLOAD, lambda _: start_export())

	def cancel_export(_=None):
		cancelled[0] = True
		page.pop_dialog()

	def start_export():
		raw_name = (filename_field.value or "").strip()
		if raw_name.lower().endswith(".pdf"):
			raw_name = raw_name[:-4]
		stem = sanitize_filename(raw_name, f"{sanitize_filename(document.title, 'study_guide')}_{template_dd.value}")
		out_path = unique_file_path(exports_dir, stem, ".pdf", fallback="study_guide")
		opts = PdfExportOptions(
			template=template_dd.value or "classic",
			paper_size=paper_dd.value or "A4",
			include_notes=bool(include_notes_cb.value),
			include_highlight_appendix=bool(include_appendix_cb.value),
			cornell_blank_notes=bool(cornell_blank_cb.value),
			cornell_auto_cues=bool(cornell_auto_cues_cb.value),
			cloze_include_word_bank=bool(cloze_word_bank_cb.value),
			cloze_include_answer_key=bool(cloze_answer_key_cb.value),
			cards_include_highlights=bool(cards_include_hl_cb.value),
			card_layout=card_layout_rg.value or "duplex",
		)
		err_text.visible = False
		busy_row.visible = True
		export_btn.disabled = True
		page.update()

		async def _worker():
			add_warning = ""
			try:
				saved = await asyncio.to_thread(export_study_pdf, document, out_path, opts)
				if course_id is not None and add_to_course_cb.value:
					try:
						add_material(course_id, saved.stem, "pdf", str(saved))
					except Exception as error:
						add_warning = f" Could not add to course library: {error}"
			except Exception as error:
				if cancelled[0]:
					return
				busy_row.visible = False
				export_btn.disabled = False
				err_text.value = f"Export failed: {error}"
				err_text.visible = True
				page.update()
				return

			msg = f"Exported printable PDF: {saved.name} (in assets/exports/).{add_warning}"
			if cancelled[0]:
				if on_status:
					on_status(msg)
				return
			try:
				page.pop_dialog()
			except Exception:
				pass
			if on_status:
				on_status(msg)
			page.show_dialog(t.dialog_shell(
				"PDF exported",
				ft.Column([
					ft.Text("Your printable study PDF is ready.", color=t.TEXT, size=14, weight=ft.FontWeight.W_600),
					ft.Text(str(saved), color=t.MUTED, size=12, selectable=True),
					*( [ft.Text(add_warning.strip(), color=t.WARN, size=12)] if add_warning else [] ),
				], spacing=6, tight=True, width=t.dialog_content_width(page, 420)),
				[t.primary_button("Done", ft.Icons.CHECK, lambda _: page.pop_dialog())],
			))

		page.run_task(_worker)

	page.show_dialog(t.dialog_shell(
		"Export Printable Study PDF",
		ft.Container(
			content=ft.Column([
				template_dd,
				template_desc,
				paper_dd,
				filename_field,
				ft.Divider(color=t.LINE, height=8),
				classic_group,
				cornell_group,
				include_notes_cb,
				cloze_group,
				cards_group,
				add_to_course_cb,
				busy_row,
				err_text,
			], spacing=8, scroll=ft.ScrollMode.AUTO, tight=True),
			width=t.dialog_content_width(page, 440),
			height=min(430, max(200, int((page.height or 720) * 0.7))),
		),
		[
			t.ghost_button("Cancel", on_click=cancel_export),
			export_btn,
		],
	))


# ── Pomodoro Non-Blocking Header Pill Overlay ───────────────────────────────
class PomodoroController:
	def __init__(
		self,
		page: ft.Page,
		material_id: int | None = None,
		get_mode=None,
		initial_preset: str = "25/5",
		on_preset_change=None,
		on_status=None,
	):
		self.page = page
		self.material_id = material_id
		self.get_mode = get_mode or (lambda: "study")
		self.on_preset_change = on_preset_change
		self.on_status = on_status

		self.preset_name = initial_preset if initial_preset in POMODORO_PRESETS else "25/5"
		focus_m, break_m = POMODORO_PRESETS[self.preset_name]
		self.focus_minutes = focus_m
		self.break_minutes = break_m
		self.phase = "focus"  # "focus" or "break"
		self.remaining_seconds = self.focus_minutes * 60
		self.running = False
		self.completed_rounds = 0
		self._disposed = False
		self._task = None
		self._end_time: float | None = None

		self._phase_icon = ft.Icon(ft.Icons.TIMER_OUTLINED, size=15, color=t.MUTED)
		self._time_text = ft.Text(self._format_time(), size=12, weight=ft.FontWeight.W_600, color=t.TEXT)
		self._play_icon = ft.IconButton(
			icon=ft.Icons.PLAY_ARROW,
			icon_size=16,
			tooltip="Start / Pause Pomodoro",
			icon_color=t.TEXT,
			padding=0,
			width=26,
			height=26,
			on_click=lambda _: self.toggle(),
		)
		self.pill = ft.Container(
			content=ft.Row([
				ft.Container(
					content=ft.Row([self._phase_icon, self._time_text], spacing=4, tight=True),
					ink=True,
					tooltip="Pomodoro timer settings & session stats",
					on_click=lambda _: self.open_dialog(),
				),
				self._play_icon,
			], spacing=2, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.only(left=9, right=4, top=3, bottom=3),
			border_radius=18,
			bgcolor=t.RAISED,
			border=ft.Border.all(1, t.LINE),
		)
		self._render_pill(update_now=False)

	def _format_time(self) -> str:
		mins, secs = divmod(max(0, self.remaining_seconds), 60)
		return f"{mins:02d}:{secs:02d}"

	def _render_pill(self, update_now: bool = True):
		is_break = self.phase == "break"
		accent = t.SUCCESS if is_break else t.PRIMARY
		self._time_text.value = self._format_time()
		self._phase_icon.icon = ft.Icons.COFFEE_OUTLINED if is_break else ft.Icons.TIMER_OUTLINED
		self._phase_icon.color = accent if self.running or is_break else t.MUTED
		self._play_icon.icon = ft.Icons.PAUSE if self.running else ft.Icons.PLAY_ARROW
		self._play_icon.icon_color = accent if self.running else t.TEXT
		self.pill.border = ft.Border.all(1, accent if self.running else t.LINE)
		self.pill.bgcolor = t.alpha(accent, 0.14) if self.running else t.RAISED
		if update_now and not self._disposed:
			try:
				self.pill.update()
			except Exception:
				pass

	def toggle(self):
		if self.running:
			self.pause()
		else:
			self.start()

	def start(self):
		if self._disposed or self.running:
			return
		self.running = True
		self._end_time = time.monotonic() + max(0, self.remaining_seconds)
		self._render_pill()
		if self._task is None or self._task.done():
			self._task = self.page.run_task(self._tick_loop)

	def pause(self):
		if self.running and self._end_time is not None:
			self.remaining_seconds = max(0, math.ceil(self._end_time - time.monotonic()))
		self._end_time = None
		self.running = False
		self._render_pill()

	def reset(self):
		self.running = False
		self._end_time = None
		self.remaining_seconds = (self.focus_minutes if self.phase == "focus" else self.break_minutes) * 60
		self._render_pill()

	def switch_phase(self, target_phase: str, auto_start: bool = False):
		self.phase = "break" if target_phase == "break" else "focus"
		self.remaining_seconds = (self.break_minutes if self.phase == "break" else self.focus_minutes) * 60
		self.running = False
		self._end_time = None
		self._render_pill()
		if auto_start:
			self.start()

	def set_preset(self, preset_name: str, focus_minutes: int | None = None, break_minutes: int | None = None):
		if preset_name in POMODORO_PRESETS:
			self.preset_name = preset_name
			self.focus_minutes, self.break_minutes = POMODORO_PRESETS[preset_name]
		else:
			self.preset_name = "Custom"
			focus = 25 if focus_minutes is None else max(1, min(180, int(focus_minutes)))
			brk = 5 if break_minutes is None else max(1, min(60, int(break_minutes)))
			self.focus_minutes = focus
			self.break_minutes = brk
		self.phase = "focus"
		self.running = False
		self._end_time = None
		self.remaining_seconds = self.focus_minutes * 60
		if self.on_preset_change and self.preset_name in POMODORO_PRESETS:
			self.on_preset_change(self.preset_name)
		self._render_pill()

	def _page_has_open_dialog(self) -> bool:
		dialogs = getattr(self.page, "_dialogs", None)
		stack = getattr(dialogs, "controls", None) if dialogs is not None else None
		if stack and any(getattr(dlg, "open", False) for dlg in stack):
			return True
		dlg = getattr(self.page, "dialog", None)
		if dlg is not None and getattr(dlg, "open", False):
			return True
		overlay = getattr(self.page, "overlay", None) or []
		return any(
			isinstance(ctrl, (ft.AlertDialog, ft.BottomSheet)) and getattr(ctrl, "open", False)
			for ctrl in overlay
		)

	def _show_phase_dialog(self, *args, **kwargs):
		if self._page_has_open_dialog():
			return
		self.page.show_dialog(*args, **kwargs)

	def _notify_phase_complete(self, finished_phase: str):
		if finished_phase == "focus":
			self.completed_rounds += 1
			try:
				log_study_session(
					self.material_id,
					self.get_mode(),
					self.preset_name,
					self.focus_minutes,
					self.break_minutes,
				)
			except Exception:
				pass
			self.phase = "break"
			self.remaining_seconds = self.break_minutes * 60
			self._render_pill()
			if self.on_status:
				self.on_status(f"Focus round complete! Take a {self.break_minutes}-minute break.")
			self._show_phase_dialog(t.dialog_shell(
				"Focus round complete!",
				ft.Text(
					f"Great work ({self.focus_minutes} min logged). Ready for a {self.break_minutes}-minute break?",
					color=t.MUTED,
					width=t.dialog_content_width(self.page, 340),
				),
				[
					t.ghost_button("Dismiss", on_click=lambda _: self.page.pop_dialog()),
					t.primary_button("Start break", ft.Icons.COFFEE, lambda _: (self.page.pop_dialog(), self.start())),
				],
			))
		else:
			self.phase = "focus"
			self.remaining_seconds = self.focus_minutes * 60
			self._render_pill()
			if self.on_status:
				self.on_status("Break finished — ready for your next focus round.")
			self._show_phase_dialog(t.dialog_shell(
				"Break finished",
				ft.Text(f"Ready to start another {self.focus_minutes}-minute focus sprint?", color=t.MUTED, width=t.dialog_content_width(self.page, 340)),
				[
					t.ghost_button("Later", on_click=lambda _: self.page.pop_dialog()),
					t.primary_button("Start focus", ft.Icons.PLAY_ARROW, lambda _: (self.page.pop_dialog(), self.start())),
				],
			))

	async def _tick_loop(self):
		try:
			while not self._disposed and self.running:
				await asyncio.sleep(0.25)
				if self._disposed or not self.running:
					break
				deadline = self._end_time if self._end_time is not None else time.monotonic()
				remaining = max(0, math.ceil(deadline - time.monotonic()))
				if remaining <= 0:
					finished = self.phase
					self.running = False
					self._end_time = None
					self.remaining_seconds = 0
					self._notify_phase_complete(finished)
					break
				if remaining != self.remaining_seconds:
					self.remaining_seconds = remaining
					self._render_pill()
		except asyncio.CancelledError:
			pass

	def open_dialog(self):
		try:
			stats = get_study_session_stats(self.material_id)
		except Exception:
			stats = {"today_sessions": 0, "today_minutes": 0, "total_sessions": 0, "total_minutes": 0}

		custom_focus = t.text_field("Focus (min)", value=str(self.focus_minutes), width=110, dense=True)
		custom_break = t.text_field("Break (min)", value=str(self.break_minutes), width=110, dense=True)
		phase_lbl = "Break time" if self.phase == "break" else "Focus session"

		def apply_preset(name: str):
			self.set_preset(name)
			self.page.pop_dialog()
			self.open_dialog()

		def apply_custom(_):
			f_val = int(custom_focus.value) if (custom_focus.value or "").strip().isdigit() else self.focus_minutes
			b_val = int(custom_break.value) if (custom_break.value or "").strip().isdigit() else self.break_minutes
			self.set_preset("Custom", f_val, b_val)
			self.page.pop_dialog()

		preset_chips = ft.Row([
			ft.Container(
				content=ft.Text(f"{name}", size=12, weight=ft.FontWeight.W_600, color=t.TEXT if self.preset_name == name else t.MUTED),
				padding=ft.Padding.symmetric(horizontal=12, vertical=6),
				border_radius=10,
				bgcolor=t.PRIMARY_SOFT if self.preset_name == name else t.RAISED,
				border=ft.Border.all(1, t.PRIMARY if self.preset_name == name else t.LINE),
				ink=True,
				on_click=lambda _, n=name: apply_preset(n),
			)
			for name in POMODORO_PRESETS.keys()
		], spacing=6, wrap=True)

		self.page.show_dialog(t.dialog_shell(
			f"Pomodoro Timer — {phase_lbl}",
			ft.Container(
				content=ft.Column([
					ft.Container(
						content=ft.Column([
							ft.Text(self._format_time(), size=36, weight=ft.FontWeight.W_700, color=t.SUCCESS if self.phase == "break" else t.TEXT),
							ft.Text(
								f"Today: {stats['today_sessions']} round(s) ({stats['today_minutes']} min)  •  All-time here: {stats['total_sessions']} round(s)",
								size=11,
								color=t.MUTED,
								text_align=ft.TextAlign.CENTER,
							),
						], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=4),
						padding=14,
						bgcolor=t.RAISED,
						border_radius=12,
						border=ft.Border.all(1, t.LINE),
						alignment=ft.Alignment(0, 0),
					),
					ft.Text("Presets", size=12, weight=ft.FontWeight.W_600, color=t.TEXT),
					preset_chips,
					ft.Row([
						custom_focus,
						custom_break,
						t.secondary_button("Apply", ft.Icons.CHECK, apply_custom),
					], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER, wrap=True),
					ft.Row([
						t.ghost_button("Reset", ft.Icons.REPLAY, lambda _: (self.reset(), self.page.pop_dialog())),
						t.ghost_button(
							"Skip to Focus" if self.phase == "break" else "Skip to Break",
							ft.Icons.SKIP_NEXT,
							lambda _: (self.switch_phase("focus" if self.phase == "break" else "break"), self.page.pop_dialog()),
						),
					], spacing=8),
				], spacing=12, tight=True),
				width=t.dialog_content_width(self.page, 380),
			),
			[
				t.ghost_button("Close", on_click=lambda _: self.page.pop_dialog()),
				t.primary_button(
					"Pause" if self.running else "Start",
					ft.Icons.PAUSE if self.running else ft.Icons.PLAY_ARROW,
					lambda _: (self.toggle(), self.page.pop_dialog()),
				),
			],
		))

	def dispose(self):
		self._disposed = True
		self.running = False
		if self._task is not None and not self._task.done():
			try:
				self._task.cancel()
			except Exception:
				pass


# ── Cloze Active Recall Mode ────────────────────────────────────────────────
CLOZE_CONTENT_WIDTH = 860


def _append_wrapped_words(target: list[ft.Control], text: str, font_size: int, color: str):
	for token in re.findall(r"\S+\s*|\s+", text):
		target.append(ft.Text(token, size=font_size, color=color))


class ClozeController:
	def __init__(self):
		self.revealed_ids: set[str] = set()
		self.grades: dict[str, bool] = {}
		self.show_hints = True

	def reset(self):
		self.revealed_ids.clear()
		self.grades.clear()

	def build(
		self,
		sections: list[DocumentSection],
		paper_cfg: dict,
		font_size: int,
		narrow: bool,
		on_refresh,
		on_switch_study,
		on_status,
		content_width: int = 1020,
	) -> list[ft.Control]:
		is_dark = paper_cfg["dark"]
		primary_fg = paper_cfg.get("primary_fg", t.PRIMARY)
		success_fg = paper_cfg.get("success_fg", t.SUCCESS)
		danger_fg = paper_cfg.get("danger_fg", t.DANGER)
		warn_fg = paper_cfg.get("warn_fg", t.WARN)
		card_width = min(CLOZE_CONTENT_WIDTH, max(280, content_width))
		all_entries: list[HighlightEntry] = []
		for sec in sections:
			sec.ensure_line_ids()
			for lid, line in zip(sec.line_ids, sec.content):
				if not line.strip():
					continue
				entries = sec.entries_for_line(lid)
				partials = sorted(
					[
						e for e in entries
						if not e.is_full_line and e.start is not None and e.end is not None and 0 <= e.start < e.end <= len(line)
					],
					key=lambda e: (e.start, -e.end),
				)
				full_entry = next((e for e in entries if e.is_full_line), None)
				if partials:
					cursor = 0
					for p_entry in partials:
						if p_entry.start < cursor:
							continue
						all_entries.append(p_entry)
						cursor = p_entry.end
				elif full_entry is not None:
					all_entries.append(full_entry)

		got_count = sum(1 for e in all_entries if self.grades.get(e.id) is True)
		miss_count = sum(1 for e in all_entries if self.grades.get(e.id) is False)
		total_blanks = len(all_entries)

		def reveal_all(_):
			self.revealed_ids.update(e.id for e in all_entries)
			on_status(f"Revealed all {total_blanks} blank(s).")
			on_refresh()

		def hide_reset(_):
			self.revealed_ids.clear()
			self.grades.clear()
			on_status("All blanks hidden and session score reset.")
			on_refresh()

		def toggle_hints(e):
			self.show_hints = bool(e.control.value)
			on_refresh()

		toolbar = ft.Container(
			content=ft.Row([
				ft.Icon(ft.Icons.PSYCHOLOGY_OUTLINED, size=18, color=t.PRIMARY),
				ft.Text("Cloze Active Recall", size=13, weight=ft.FontWeight.W_600, color=t.TEXT),
				t.pill(f"Got it {got_count}/{total_blanks}", t.SUCCESS if got_count else t.MUTED),
				t.pill(f"Missed {miss_count}", t.DANGER if miss_count else t.MUTED),
				ft.Switch(label="Note hints", value=self.show_hints, on_change=toggle_hints),
				t.ghost_button("Reveal all", ft.Icons.VISIBILITY, reveal_all, disabled=total_blanks == 0),
				t.ghost_button("Reset", ft.Icons.VISIBILITY_OFF, hide_reset, disabled=total_blanks == 0),
				t.ghost_button("Edit highlights", ft.Icons.HIGHLIGHT_ALT, lambda _: on_switch_study()),
			], spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=14, vertical=10),
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
			width=min(CLOZE_CONTENT_WIDTH, content_width),
		)

		controls: list[ft.Control] = [toolbar]
		if total_blanks == 0:
			controls.append(t.empty_state(
				ft.Icons.HIGHLIGHT_ALT,
				"No highlights to hide yet",
				"Switch to Study mode and highlight key terms or sentences — they automatically become interactive fill-in-the-blank prompts here.",
				action=t.primary_button("Go to Study mode", ft.Icons.AUTO_STORIES, lambda _: on_switch_study()),
			))
			return controls

		for section in sections:
			sec_lines: list[ft.Control] = [
				ft.Text(section.heading, size=font_size + 4, weight=ft.FontWeight.W_700, color=paper_cfg["text"]),
			]
			for lid, line in zip(section.line_ids, section.content):
				if not line.strip():
					continue
				entries = section.entries_for_line(lid)
				partials = sorted(
					[
						e for e in entries
						if not e.is_full_line and e.start is not None and e.end is not None and 0 <= e.start < e.end <= len(line)
					],
					key=lambda e: (e.start, -e.end),
				)
				full_entry = next((e for e in entries if e.is_full_line), None)

				if partials:
					row_items: list[ft.Control] = []
					grade_bars: list[ft.Control] = []
					cursor = 0
					for p_entry in partials:
						if p_entry.start < cursor:
							continue
						if p_entry.start > cursor:
							_append_wrapped_words(row_items, line[cursor:p_entry.start], font_size, paper_cfg["text"])
						accent = t.HIGHLIGHT_PALETTE.get(p_entry.color, t.HIGHLIGHT_PALETTE["yellow"])[2]
						bg_hi = t.HIGHLIGHT_PALETTE.get(p_entry.color, t.HIGHLIGHT_PALETTE["yellow"])[1 if is_dark else 0]
						is_rev = p_entry.id in self.revealed_ids
						if is_rev:
							row_items.append(ft.Container(
								content=ft.Text(line[p_entry.start:p_entry.end], size=font_size, weight=ft.FontWeight.W_700, color=paper_cfg["text"]),
								padding=ft.Padding.symmetric(horizontal=6, vertical=1),
								border_radius=6,
								bgcolor=bg_hi,
								border=ft.Border.all(1, accent),
							))
							grade_bars.append(self._grade_controls(p_entry, accent, paper_cfg, on_refresh))
						else:
							mask_len = max(5, min(14, len(line[p_entry.start:p_entry.end].strip())))
							hint_suffix = f" ({p_entry.note.strip()[:22]})" if self.show_hints and p_entry.note.strip() else ""
							row_items.append(ft.Container(
								content=ft.Text(f"{'•' * mask_len}{hint_suffix}", size=max(12, font_size - 1), weight=ft.FontWeight.W_600, color=warn_fg),
								padding=ft.Padding.symmetric(horizontal=8, vertical=2),
								border_radius=6,
								bgcolor=t.alpha(accent, 0.16 if is_dark else 0.22),
								border=ft.Border.all(1, accent),
								tooltip="Tap to reveal",
								ink=True,
								on_click=lambda _, eid=p_entry.id: (self.revealed_ids.add(eid), on_refresh()),
							))
						cursor = p_entry.end
					if cursor < len(line):
						_append_wrapped_words(row_items, line[cursor:], font_size, paper_cfg["text"])
					sec_lines.append(ft.Row(row_items, wrap=True, spacing=0, run_spacing=6, vertical_alignment=ft.CrossAxisAlignment.CENTER))
					if grade_bars:
						sec_lines.append(ft.Row(grade_bars, wrap=True, spacing=6))
				elif full_entry is not None:
					accent = t.HIGHLIGHT_PALETTE.get(full_entry.color, t.HIGHLIGHT_PALETTE["yellow"])[2]
					bg_hi = t.HIGHLIGHT_PALETTE.get(full_entry.color, t.HIGHLIGHT_PALETTE["yellow"])[1 if is_dark else 0]
					if full_entry.id in self.revealed_ids:
						sec_lines.append(ft.Container(
							content=ft.Column([
								ft.Text(line, size=font_size, weight=ft.FontWeight.W_600, color=paper_cfg["text"]),
								*(
									[ft.Text(f"Note: {full_entry.note.strip()}", size=12, color=paper_cfg["muted"], italic=True)]
									if full_entry.note.strip()
									else []
								),
								self._grade_controls(full_entry, accent, paper_cfg, on_refresh),
							], spacing=6),
							padding=10,
							border_radius=8,
							bgcolor=bg_hi,
							border=ft.Border.all(1, accent),
						))
					else:
						prompt = f"Hint: {full_entry.note.strip()}" if self.show_hints and full_entry.note.strip() else "Hidden key line — recall it from memory, then tap to reveal."
						sec_lines.append(ft.Container(
							content=ft.Row([
								ft.Icon(ft.Icons.LOCK_OUTLINE, size=16, color=accent),
								ft.Text(prompt, size=13, color=paper_cfg["text"], italic=True, expand=True),
								ft.Text("Reveal", size=12, weight=ft.FontWeight.W_700, color=warn_fg),
							], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
							padding=ft.Padding.symmetric(horizontal=12, vertical=10),
							border_radius=8,
							bgcolor=t.alpha(accent, 0.14 if is_dark else 0.2),
							border=ft.Border.all(1, accent),
							ink=True,
							on_click=lambda _, eid=full_entry.id: (self.revealed_ids.add(eid), on_refresh()),
						))
				else:
					sec_lines.append(ft.Text(line, size=font_size, color=paper_cfg["muted"], style=ft.TextStyle(height=1.5)))

			card = ft.Container(
				content=ft.Column(sec_lines, spacing=10),
				width=card_width,
				padding=16 if narrow else 26,
				bgcolor=paper_cfg["bg"],
				border_radius=14,
				border=ft.Border.all(1, paper_cfg["border"]),
			)
			controls.append(card)

		return controls

	def _grade_controls(self, entry: HighlightEntry, accent: str, paper_cfg: dict, on_refresh) -> ft.Container:
		grade = self.grades.get(entry.id)
		is_dark = paper_cfg["dark"]
		success_fg = paper_cfg.get("success_fg", t.SUCCESS)
		danger_fg = paper_cfg.get("danger_fg", t.DANGER)
		graded_text = "#0E1226" if is_dark else "#FFFFFF"

		def grade_entry(passed: bool):
			self.grades[entry.id] = passed
			on_refresh()

		return ft.Container(
			content=ft.Row([
				ft.Container(width=7, height=7, border_radius=4, bgcolor=accent),
				ft.Text(
					f"\"{entry.quote[:22]}{'...' if len(entry.quote) > 22 else ''}\"",
					size=11,
					color=paper_cfg["muted"],
				),
				ft.Container(
					content=ft.Text("Got it", size=11, weight=ft.FontWeight.W_600, color=graded_text if grade is True else success_fg),
					padding=ft.Padding.symmetric(horizontal=8, vertical=3),
					border_radius=6,
					bgcolor=success_fg if grade is True else t.alpha(success_fg, 0.14),
					ink=True,
					on_click=lambda _: grade_entry(True),
				),
				ft.Container(
					content=ft.Text("Missed", size=11, weight=ft.FontWeight.W_600, color=graded_text if grade is False else danger_fg),
					padding=ft.Padding.symmetric(horizontal=8, vertical=3),
					border_radius=6,
					bgcolor=danger_fg if grade is False else t.alpha(danger_fg, 0.14),
					ink=True,
					on_click=lambda _: grade_entry(False),
				),
									ft.IconButton(
						ft.Icons.VISIBILITY_OFF_OUTLINED,
						icon_size=14,
						tooltip="Hide blank again",
						icon_color=paper_cfg["muted"],
						on_click=lambda _, eid=entry.id: (self.revealed_ids.discard(eid), self.grades.pop(eid, None), on_refresh()),
					),
			], spacing=4, run_spacing=4, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.only(left=8, right=2, top=2, bottom=2),
			border_radius=8,
			bgcolor=t.alpha(accent, 0.14),
		)


# ── Cornell 3-Zone Notes Mode ───────────────────────────────────────────────
class CornellController:
	def __init__(self):
		self.cover_notes = False
		self.peeked_section_ids: set[str] = set()
		self._cue_inputs: dict[str, ft.TextField] = {}

	def reset(self):
		self.peeked_section_ids.clear()
		self._cue_inputs.clear()

	def build(
		self,
		document: ParsedDocument,
		sections: list[DocumentSection],
		paper_cfg: dict,
		font_size: int,
		narrow: bool,
		on_dirty,
		on_refresh,
		on_switch_study,
		on_status,
		content_width: int = 1020,
	) -> list[ft.Control]:
		is_dark = paper_cfg["dark"]
		primary_fg = paper_cfg.get("primary_fg", t.PRIMARY)
		success_fg = paper_cfg.get("success_fg", t.SUCCESS)
		danger_fg = paper_cfg.get("danger_fg", t.DANGER)
		card_width = min(1020, max(280, content_width))
		zone_width = card_width - (28 if narrow else 0)

		def toggle_cover(_):
			self.cover_notes = not self.cover_notes
			self.peeked_section_ids.clear()
			on_status("Notes hidden — test yourself from the left cue column!" if self.cover_notes else "Notes visible.")
			on_refresh()

		def auto_cues(sec: DocumentSection):
			existing = {q.casefold() for q in sec.cue_questions}
			added = 0
			for entry in sec.entries:
				cand = ""
				if entry.note.strip():
					cand = entry.note.strip()
				elif not entry.is_full_line and entry.quote.strip():
					short = entry.quote.strip()
					cand = f"Explain: {short[:70]}{'...' if len(short) > 70 else ''}"
				if cand and cand.casefold() not in existing:
					sec.cue_questions.append(cand)
					existing.add(cand.casefold())
					added += 1
			if added:
				on_dirty()
				on_status(f"Added {added} cue(s) from highlights.")
				on_refresh()
			else:
				on_status("No new highlight-based cues found for this section.")

		def add_cue(sec: DocumentSection, text: str):
			cleaned = (text or "").strip()
			if not cleaned:
				return
			sec.cue_questions.append(cleaned)
			if sec.id in self._cue_inputs:
				self._cue_inputs[sec.id].value = ""
			on_dirty()
			on_refresh()

		def remove_cue(sec: DocumentSection, idx: int):
			if 0 <= idx < len(sec.cue_questions):
				sec.cue_questions.pop(idx)
				on_dirty()
				on_refresh()

		def cue_to_card(sec: DocumentSection, cue_text: str):
			back_default = sec.summary.strip() or "\n".join(line for line in sec.content[:3] if line.strip())
			document.cards.append(Flashcard(
				front=cue_text.strip(),
				back=back_default[:300] or "Write the answer here.",
				section_id=sec.id,
				tags=["Cornell", sec.heading],
			))
			on_dirty()
			on_status("Created flashcard from cue! View it in Cards mode.")

		controls: list[ft.Control] = [
			ft.Container(
				content=ft.Row([
					ft.Icon(ft.Icons.VIEW_COLUMN_OUTLINED, size=18, color=t.PRIMARY),
					ft.Text("Cornell 3-Zone Notes", size=13, weight=ft.FontWeight.W_600, color=t.TEXT),
					ft.Switch(
						label="Cover notes (self-quiz)",
						value=self.cover_notes,
						on_change=toggle_cover,
					),
					t.ghost_button("Edit notes", ft.Icons.EDIT_NOTE, lambda _: on_switch_study()),
				], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				padding=ft.Padding.symmetric(horizontal=14, vertical=10),
				bgcolor=t.PANEL,
				border_radius=12,
				border=ft.Border.all(1, t.LINE),
				width=card_width,
			)
		]

		for section in sections:
			section.ensure_line_ids()
			cue_input = ft.TextField(
				label="Add cue / question...",
				dense=True,
				expand=True,
				filled=True,
				bgcolor=paper_cfg.get("input_bg", paper_cfg["note_bg"]),
				color=paper_cfg["text"],
				border_color=paper_cfg.get("input_border", paper_cfg["border"]),
				focused_border_color=primary_fg,
				label_style=ft.TextStyle(color=paper_cfg["muted"]),
				border_radius=10,
				on_submit=lambda e, s=section: add_cue(s, e.control.value),
			)
			self._cue_inputs[section.id] = cue_input

			cue_items: list[ft.Control] = [
				ft.Row([
					ft.Text("CUES / QUESTIONS", size=11, weight=ft.FontWeight.W_700, color=primary_fg, expand=True),
					ft.IconButton(
						ft.Icons.AUTO_AWESOME,
						tooltip="Auto-generate cues from highlights",
						icon_size=16,
						icon_color=primary_fg,
						on_click=lambda _, s=section: auto_cues(s),
					),
				], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			]
			if not section.cue_questions:
				cue_items.append(ft.Text(
					"Add prompt questions or click the sparkle icon to pull from highlights.",
					size=12,
					color=paper_cfg["muted"],
					italic=True,
				))
			for idx, cue_text in enumerate(section.cue_questions):
				cue_items.append(ft.Container(
					content=ft.Row([
						ft.Text(f"• {cue_text}", size=13, color=paper_cfg["text"], expand=True),
						ft.IconButton(
							ft.Icons.STYLE_OUTLINED,
							tooltip="Turn cue into flashcard",
							icon_size=15,
							icon_color=success_fg,
							on_click=lambda _, s=section, q=cue_text: cue_to_card(s, q),
						),
						ft.IconButton(
							ft.Icons.CLOSE,
							tooltip="Remove cue",
							icon_size=15,
							icon_color=danger_fg,
							on_click=lambda _, s=section, i=idx: remove_cue(s, i),
						),
					], spacing=2, vertical_alignment=ft.CrossAxisAlignment.START),
					padding=ft.Padding.only(left=8, right=2, top=4, bottom=4),
					border_radius=8,
					bgcolor=t.alpha(t.PRIMARY, 0.08 if not is_dark else 0.16),
				))
			cue_items.append(ft.Row([
				cue_input,
				t.icon_button(ft.Icons.ADD_CIRCLE, "Add cue", lambda _, s=section, f=cue_input: add_cue(s, f.value), color=t.PRIMARY),
			], spacing=4, vertical_alignment=ft.CrossAxisAlignment.CENTER))

			cue_zone = ft.Container(
				content=ft.Column(cue_items, spacing=8),
				padding=14,
				bgcolor=paper_cfg["bg"],
				border=ft.Border.all(1, paper_cfg["border"]),
				border_radius=10,
				width=zone_width if narrow else None,
				expand=None if narrow else 4,
			)

			is_hidden = self.cover_notes and section.id not in self.peeked_section_ids
			if is_hidden:
				notes_zone_content: ft.Control = ft.Container(
					content=ft.Column([
						ft.Icon(ft.Icons.VISIBILITY_OFF_OUTLINED, size=32, color=t.PRIMARY),
						ft.Text("Notes covered for active recall", size=14, weight=ft.FontWeight.W_600, color=paper_cfg["text"]),
						ft.Text("Answer the cue questions on the left out loud or on paper, then reveal.", size=12, color=paper_cfg["muted"], text_align=ft.TextAlign.CENTER),
						t.primary_button("Reveal notes", ft.Icons.VISIBILITY, lambda _, sid=section.id: (self.peeked_section_ids.add(sid), on_refresh())),
					], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=10),
					padding=28,
					alignment=ft.Alignment(0, 0),
				)
			else:
				note_lines: list[ft.Control] = [
					ft.Row([
						ft.Text("NOTES", size=11, weight=ft.FontWeight.W_700, color=primary_fg, expand=True),
						*(
							[t.ghost_button("Cover again", ft.Icons.VISIBILITY_OFF, lambda _, sid=section.id: (self.peeked_section_ids.discard(sid), on_refresh()))]
							if self.cover_notes
							else []
						),
					]),
				]
				for lid, line in zip(section.line_ids, section.content):
					entries = section.entries_for_line(lid)
					full_entry = next((e for e in entries if e.is_full_line), None)
					bg = None
					if full_entry:
						pal = t.HIGHLIGHT_PALETTE.get(full_entry.color, t.HIGHLIGHT_PALETTE["yellow"])
						bg = pal[1] if is_dark else pal[0]
					note_lines.append(ft.Text(
						line,
						size=font_size,
						color=paper_cfg["text"],
						style=ft.TextStyle(
							bgcolor=bg,
							height=1.55,
							color=paper_cfg["text"],
							weight=ft.FontWeight.W_600 if full_entry else ft.FontWeight.W_400,
						),
					))
					for ent in entries:
						if ent.note.strip():
							note_lines.append(ft.Text(f"↳ {ent.note.strip()}", size=12, color=paper_cfg["muted"], italic=True))
				notes_zone_content = ft.Column(note_lines, spacing=6)

			notes_zone = ft.Container(
				content=notes_zone_content,
				padding=14,
				bgcolor=paper_cfg["bg"],
				border=ft.Border.all(1, paper_cfg["border"]),
				border_radius=10,
				width=zone_width if narrow else None,
				expand=None if narrow else 8,
			)
			zone_layout: ft.Control
			if narrow:
				zone_layout = ft.Column([cue_zone, notes_zone], spacing=10)
			else:
				zone_layout = ft.Row(
					[cue_zone, notes_zone],
					spacing=10,
					vertical_alignment=ft.CrossAxisAlignment.START,
				)

			def on_summary_change(e, s=section):
				s.summary = e.control.value
				on_dirty()

			summary_field = ft.TextField(
				label="Summary (distill the key takeaway in 1–3 sentences)",
				value=section.summary,
				multiline=True,
				min_lines=2,
				max_lines=6,
				filled=True,
				bgcolor=paper_cfg["note_bg"],
				color=paper_cfg["text"],
				border_color=paper_cfg["border"],
				focused_border_color=t.PRIMARY,
				label_style=ft.TextStyle(color=paper_cfg["muted"]),
				on_change=on_summary_change,
			)

			card = ft.Container(
				content=ft.Column([
					ft.Text(section.heading, size=font_size + 4, weight=ft.FontWeight.W_700, color=paper_cfg["text"]),
					zone_layout,
					summary_field,
				], spacing=10),
				width=card_width,
				padding=14 if narrow else 20,
				bgcolor=paper_cfg["bg"],
				border_radius=14,
				border=ft.Border.all(1, paper_cfg["border"]),
			)
			controls.append(card)

		return controls


# ── Flashcards + FSRS Spaced Repetition Mode ────────────────────────────────
class FlashcardsController:
	def __init__(self, page: ft.Page, material_id: int | None):
		self.page = page
		self.material_id = material_id
		self.include_highlights = True
		self.interleave = False
		self.cram_all = False
		self.show_back = False
		self.queue: list[Flashcard] = []
		self.queue_index = 0
		self.session_ratings: dict[str, int] = {k: 0 for k in srs_engine.RATING_KEYS}
		self.srs_map: dict[str, dict] = {}
		self._loaded = False
		self._last_card_count = -1
		self._last_card_sig: tuple[tuple[str, str, str], ...] = ()

	def reset(self):
		self._last_card_count = -1
		self._last_card_sig = ()

	def _load_srs(self):
		if self.material_id is not None and not self._loaded:
			try:
				self.srs_map = get_card_srs_map(self.material_id)
			except Exception:
				self.srs_map = {}
			self._loaded = True

	def _rebuild_queue(self, document: ParsedDocument):
		cards = document.get_study_cards(include_highlights=self.include_highlights)
		self.queue = srs_engine.build_study_queue(
			cards,
			self.srs_map,
			cram_all=self.cram_all,
			interleave=self.interleave,
		)
		self.queue_index = 0
		self.show_back = False
		self._last_card_count = len(cards)
		self._last_card_sig = tuple((card.id, card.front, card.back) for card in cards)

	def _sync_queue_text(self, cards: list[Flashcard]) -> bool:
		"""Update queue card text in place; keep queue order and position."""
		by_id = {card.id: card for card in cards}
		if any(card.id not in by_id for card in self.queue):
			return False
		for queued in self.queue:
			fresh = by_id[queued.id]
			queued.front = fresh.front
			queued.back = fresh.back
			queued.tags = list(fresh.tags)
			queued.section_id = fresh.section_id
		return True

	def handle_key(self, event: ft.KeyboardEvent, document: ParsedDocument, on_refresh, on_status) -> bool:
		if not self.queue or self.queue_index >= len(self.queue):
			return False
		key = str(event.key or "").lower()
		if key in {" ", "space", "enter"} and not self.show_back:
			self.show_back = True
			on_refresh()
			return True
		if self.show_back and key in {"1", "2", "3", "4"}:
			rating_key = srs_engine.RATING_KEYS[int(key) - 1]
			self._rate_current(document, rating_key, on_refresh, on_status)
			return True
		return False

	def _rate_current(self, document: ParsedDocument, rating_key: str, on_refresh, on_status):
		if self.queue_index >= len(self.queue):
			return
		card = self.queue[self.queue_index]
		prev = self.srs_map.get(card.id)
		updated = srs_engine.review_card_state(prev, rating_key)
		self.srs_map[card.id] = {
			"state": updated["state_dict"],
			"due_at": updated["due_at"],
			"mastery": updated["mastery"],
			"reps": updated["reps"],
			"lapses": updated["lapses"],
			"last_reviewed_at": updated["last_reviewed_at"],
		}
		if self.material_id is not None:
			try:
				upsert_card_srs(
					self.material_id,
					card.id,
					updated["state_dict"],
					updated["due_at"],
					updated["mastery"],
					updated["reps"],
					updated["lapses"],
					updated["last_reviewed_at"],
				)
			except Exception:
				pass
		self.session_ratings[rating_key] = self.session_ratings.get(rating_key, 0) + 1
		if rating_key == "again":
			insert_at = min(len(self.queue), self.queue_index + 3)
			self.queue.insert(insert_at, card)
		self.queue_index += 1
		self.show_back = False
		on_status(f"Rated {srs_engine.RATING_LABELS[rating_key]} — next review in {updated['interval_label']}.")
		on_refresh()

	def open_card_editor(self, document: ParsedDocument, on_dirty, on_refresh, existing: Flashcard | None = None):
		front_field = t.text_field("Front (prompt / question)", value=existing.front if existing else "", multiline=True, min_lines=3, max_lines=6)
		back_field = t.text_field("Back (answer)", value=existing.back if existing else "", multiline=True, min_lines=3, max_lines=6)
		tags_field = t.text_field("Tags (comma-separated, optional)", value=", ".join(existing.tags) if existing else "")
		sec_options = [ft.dropdown.Option("", "General")] + [
			ft.dropdown.Option(s.id, s.heading[:40]) for s in document.sections
		]
		sec_dd = t.dropdown("Section", value=existing.section_id if existing else "", options=sec_options)
		err = ft.Text("", color=t.DANGER, size=12, visible=False)

		def save_card(_):
			f_txt = (front_field.value or "").strip()
			b_txt = (back_field.value or "").strip()
			if not f_txt or not b_txt:
				err.value = "Both Front and Back text are required."
				err.visible = True
				self.page.update()
				return
			tags = [tag.strip() for tag in (tags_field.value or "").split(",") if tag.strip()]
			if existing is not None:
				existing.front = f_txt
				existing.back = b_txt
				existing.section_id = sec_dd.value or ""
				existing.tags = tags
			else:
				document.cards.append(Flashcard(
					id=new_id("card"),
					front=f_txt,
					back=b_txt,
					section_id=sec_dd.value or "",
					tags=tags,
				))
			self.page.pop_dialog()
			on_dirty()
			self._rebuild_queue(document)
			on_refresh()

		self.page.show_dialog(t.dialog_shell(
			"Edit flashcard" if existing else "New flashcard",
			ft.Container(
				content=ft.Column([front_field, back_field, sec_dd, tags_field, err], spacing=10, tight=True),
				width=t.dialog_content_width(self.page, 420),
			),
			[
				t.ghost_button("Cancel", on_click=lambda _: self.page.pop_dialog()),
				t.primary_button("Save card", ft.Icons.CHECK, save_card),
			],
		))

	def open_manage_dialog(self, document: ParsedDocument, on_dirty, on_refresh):
		if not document.cards:
			self.page.show_dialog(t.dialog_shell(
				"Manage manual cards",
				ft.Text(
					"No manual cards yet. Highlighted text is automatically available as cards, "
					"or click 'Add card' to write custom Q&A cards.",
					color=t.MUTED,
					width=t.dialog_content_width(self.page, 380),
				),
				[
					t.ghost_button("Close", on_click=lambda _: self.page.pop_dialog()),
					t.primary_button("Add card", ft.Icons.ADD, lambda _: (self.page.pop_dialog(), self.open_card_editor(document, on_dirty, on_refresh))),
				],
			))
			return

		def delete_card(card: Flashcard):
			if card in document.cards:
				document.cards.remove(card)
			self.srs_map.pop(card.id, None)
			if self.material_id is not None:
				try:
					reset_card_srs(self.material_id, card.id)
				except Exception:
					pass
			on_dirty()
			self._rebuild_queue(document)
			self.page.pop_dialog()
			self.open_manage_dialog(document, on_dirty, on_refresh)
			on_refresh()

		rows = [
			ft.Container(
				content=ft.Row([
					ft.Column([
						ft.Text(card.front, size=13, weight=ft.FontWeight.W_600, color=t.TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
						ft.Text(card.back, size=12, color=t.MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
					], spacing=2, expand=True),
					t.icon_button(ft.Icons.EDIT_OUTLINED, "Edit", lambda _, c=card: (self.page.pop_dialog(), self.open_card_editor(document, on_dirty, on_refresh, existing=c))),
					t.icon_button(ft.Icons.DELETE_OUTLINE, "Delete", lambda _, c=card: delete_card(c), color=t.DANGER),
				], spacing=6),
				padding=10,
				border_radius=10,
				bgcolor=t.RAISED,
				border=ft.Border.all(1, t.LINE),
			)
			for card in document.cards
		]
		self.page.show_dialog(t.dialog_shell(
			f"Manage deck ({len(document.cards)} manual card(s))",
			ft.Container(
				content=ft.Column(rows, spacing=8, scroll=ft.ScrollMode.AUTO),
				width=t.dialog_content_width(self.page, 460),
				height=min(360, max(200, int((self.page.height or 720) * 0.6))),
			),
			[
				t.ghost_button("Close", on_click=lambda _: self.page.pop_dialog()),
				t.primary_button("Add card", ft.Icons.ADD, lambda _: (self.page.pop_dialog(), self.open_card_editor(document, on_dirty, on_refresh))),
			],
		))

	def _confirm_reset_srs(self, document: ParsedDocument, on_refresh, on_status):
		def do_reset(_):
			self.srs_map.clear()
			if self.material_id is not None:
				try:
					reset_card_srs(self.material_id)
				except Exception:
					pass
			self.cram_all = False
			self.session_ratings = {k: 0 for k in srs_engine.RATING_KEYS}
			self._rebuild_queue(document)
			self.page.pop_dialog()
			on_status("SRS progress reset for this deck.")
			on_refresh()

		self.page.show_dialog(t.dialog_shell(
			"Reset spaced repetition progress?",
			ft.Text("This clears all due dates and mastery ratings for this material only (cards stay intact).", color=t.MUTED, width=t.dialog_content_width(self.page, 360)),
			[
				t.ghost_button("Cancel", on_click=lambda _: self.page.pop_dialog()),
				t.danger_button("Reset progress", ft.Icons.RESTART_ALT, do_reset),
			],
		))

	def build(
		self,
		document: ParsedDocument,
		paper_cfg: dict,
		narrow: bool,
		on_dirty,
		on_refresh,
		on_status,
		content_width: int = 1020,
	) -> list[ft.Control]:
		content_width = max(280, content_width)
		self._load_srs()
		all_cards = document.get_study_cards(include_highlights=self.include_highlights)
		sig = tuple((card.id, card.front, card.back) for card in all_cards)
		if self._last_card_count != len(all_cards) or self._last_card_sig != sig:
			if self._last_card_count == len(all_cards) and self._sync_queue_text(all_cards):
				self._last_card_sig = sig
			else:
				self._rebuild_queue(document)
		stats = srs_engine.summarize_deck(all_cards, self.srs_map)
		engine_label = "FSRS" if srs_engine.backend_name() == "fsrs" else "Built-in SRS"

		def toggle_highlights(e):
			self.include_highlights = bool(e.control.value)
			self._rebuild_queue(document)
			on_refresh()

		def toggle_interleave(e):
			self.interleave = bool(e.control.value)
			self._rebuild_queue(document)
			on_refresh()

		def toggle_cram(e):
			self.cram_all = bool(e.control.value)
			self._rebuild_queue(document)
			on_refresh()

		header_bar = ft.Container(
			content=ft.Column([
				ft.Row([
					t.pill(f"Due {stats['due']}", t.PRIMARY),
					t.pill(f"New {stats['new']}", t.MUTED),
					t.pill(f"Learning {stats['learning']}", t.WARN),
					t.pill(f"Reviewing {stats['reviewing']}", t.PRIMARY),
					t.pill(f"Mastered {stats['mastered']}", t.SUCCESS),
					t.pill(engine_label, t.MUTED),
					t.primary_button("Add card", ft.Icons.ADD, lambda _: self.open_card_editor(document, on_dirty, on_refresh)),
					t.secondary_button("Manage", ft.Icons.EDIT_OUTLINED, lambda _: self.open_manage_dialog(document, on_dirty, on_refresh)),
					t.icon_button(ft.Icons.RESTART_ALT, "Reset SRS progress", lambda _: self._confirm_reset_srs(document, on_refresh, on_status), color=t.MUTED),
				], spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				ft.Row([
					ft.Switch(label="Include highlights", value=self.include_highlights, on_change=toggle_highlights),
					ft.Switch(label="Interleave (shuffle)", value=self.interleave, on_change=toggle_interleave),
					ft.Switch(label="Practice all (cram)", value=self.cram_all, on_change=toggle_cram),
					*(
						[ft.Text("Not in a course yet: progress stays in memory. Add it to a course in the library to save progress.", size=11, color=t.WARN)]
						if self.material_id is None
						else []
					),
				], spacing=12, wrap=True),
			], spacing=6),
			padding=ft.Padding.symmetric(horizontal=14, vertical=10),
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
			width=min(880, content_width),
		)

		controls: list[ft.Control] = [header_bar]

		if not all_cards:
			controls.append(t.empty_state(
				ft.Icons.STYLE_OUTLINED,
				"No flashcards yet",
				"Create manual cards or highlight terms in Study mode to build your deck automatically.",
				action=t.primary_button("Create first card", ft.Icons.ADD, lambda _: self.open_card_editor(document, on_dirty, on_refresh)),
			))
			return controls

		if self.queue_index >= len(self.queue):
			total_rated = sum(self.session_ratings.values())
			summary_card = ft.Container(
				content=ft.Column([
					ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE, size=48, color=t.SUCCESS),
					ft.Text("All caught up!" if total_rated == 0 else "Session complete!", size=22, weight=ft.FontWeight.W_700, color=t.TEXT),
					ft.Text(
						f"Reviewed {total_rated} card(s) — Again: {self.session_ratings['again']}, "
						f"Hard: {self.session_ratings['hard']}, Good: {self.session_ratings['good']}, "
						f"Easy: {self.session_ratings['easy']}"
						if total_rated > 0
						else "No cards are due right now. Practice the full deck anyway or add new cards.",
						size=13,
						color=t.MUTED,
						text_align=ft.TextAlign.CENTER,
					),
					ft.Row([
						t.primary_button(
							"Practice all cards",
							ft.Icons.REPLAY,
							lambda _: (setattr(self, "cram_all", True), setattr(self, "session_ratings", {k: 0 for k in srs_engine.RATING_KEYS}), self._rebuild_queue(document), on_refresh()),
						),
						t.secondary_button("Add card", ft.Icons.ADD, lambda _: self.open_card_editor(document, on_dirty, on_refresh)),
					], spacing=10, alignment=ft.MainAxisAlignment.CENTER, wrap=True),
				], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=12),
				padding=32,
				bgcolor=t.PANEL,
				border_radius=16,
				border=ft.Border.all(1, t.LINE),
				width=min(620, content_width),
			)
			controls.append(summary_card)
			return controls

		card = self.queue[self.queue_index]
		rec = self.srs_map.get(card.id)
		m_label = srs_engine.mastery_label(rec)
		paper_mastery_colors = {
			"New": paper_cfg["muted"],
			"Learning": paper_cfg.get("warn_fg", t.WARN),
			"Reviewing": paper_cfg.get("primary_fg", t.PRIMARY),
			"Mastered": paper_cfg.get("success_fg", t.SUCCESS),
		}
		m_color = paper_mastery_colors.get(m_label, paper_cfg["muted"])
		progress_val = self.queue_index / max(1, len(self.queue))

		meta_pills: list[ft.Control] = [
			t.pill(
				"BACK" if self.show_back else "FRONT",
				paper_cfg.get("success_fg", t.SUCCESS) if self.show_back else paper_cfg.get("primary_fg", t.PRIMARY),
			),
			t.pill(m_label, m_color),
		]
		for tag in card.tags[:2]:
			meta_pills.append(t.pill(tag, paper_cfg["muted"]))

		flashcard_face = ft.Container(
			content=ft.Column([
				ft.Row([
					ft.Row(meta_pills, spacing=6, wrap=True),
					ft.Container(expand=True),
					ft.Text(f"{self.queue_index + 1} / {len(self.queue)}", size=12, color=paper_cfg["muted"], weight=ft.FontWeight.W_600),
				]),
				ft.Divider(color=paper_cfg["border"], height=12),
				ft.Container(
					content=ft.Column([
						ft.Text(
							card.back if self.show_back else card.front,
							size=19 if not narrow else 17,
							weight=ft.FontWeight.W_600 if not self.show_back else ft.FontWeight.W_400,
							color=paper_cfg["text"],
							text_align=ft.TextAlign.CENTER,
							selectable=True,
						),
						*(
							[ft.Text("Tap card or press Space to reveal answer", size=12, color=paper_cfg["muted"])]
							if not self.show_back
							else []
						),
					], horizontal_alignment=ft.CrossAxisAlignment.CENTER, alignment=ft.MainAxisAlignment.CENTER, spacing=14, scroll=ft.ScrollMode.AUTO),
					height=210,
					alignment=ft.Alignment(0, 0),
					padding=12,
				),
			], spacing=8),
			width=min(680, content_width),
			padding=22 if not narrow else 16,
			bgcolor=paper_cfg["bg"],
			border_radius=18,
			border=ft.Border.all(2, t.SUCCESS if self.show_back else paper_cfg["border"]),
			ink=True,
			on_click=lambda _: (setattr(self, "show_back", not self.show_back), on_refresh()),
		)

		progress_bar = ft.Container(
			content=ft.ProgressBar(value=progress_val, color=t.PRIMARY, bgcolor=t.RAISED, bar_height=6),
			width=min(680, content_width),
			border_radius=6,
		)

		if not self.show_back:
			action_row: ft.Control = ft.Row([
				t.primary_button("Show Answer (Space)", ft.Icons.FLIP, lambda _: (setattr(self, "show_back", True), on_refresh())),
			], alignment=ft.MainAxisAlignment.CENTER)
		else:
			intervals = srs_engine.preview_intervals(rec)
			rating_btns = []
			for idx, key in enumerate(srs_engine.RATING_KEYS, start=1):
				col = _RATING_COLORS[key]
				rating_btns.append(ft.Container(
					content=ft.Column([
						ft.Text(f"{srs_engine.RATING_LABELS[key]} ({idx})", size=13, weight=ft.FontWeight.W_700, color=col),
						ft.Text(intervals[key], size=11, color=t.MUTED),
					], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=2),
					padding=ft.Padding.symmetric(horizontal=18, vertical=10),
					border_radius=12,
					bgcolor=t.alpha(col, 0.14),
					border=ft.Border.all(1.5, col),
					ink=True,
					on_click=lambda _, rk=key: self._rate_current(document, rk, on_refresh, on_status),
				))
			action_row = ft.Row(rating_btns, spacing=10, alignment=ft.MainAxisAlignment.CENTER, wrap=True)

		controls.extend([progress_bar, flashcard_face, action_row])
		return controls
# ── Blurting Mode (Free Recall + Missing-Term Highlight + Offline Voice) ────
class BlurtController:
	def __init__(self, page: ft.Page, material_id: int | None):
		self.page = page
		self.material_id = material_id
		self.scope_id: str | None = None  # None = active section(s), "__all__" = whole doc
		self.draft_text = ""
		self._used_voice = False
		self._used_typing = False
		self.language = "auto"  # "auto" (mixed EN/TL), "en", "tl"
		self.revealed = False
		self.show_cues = False
		self.is_transcribing = False
		self.voice_note = ""
		self._transcribe_token = 0
		self.source_label = "key terms"
		self.missing_terms: list[str] = []
		self.covered_terms: list[str] = []
		self.manual_covered: set[str] = set()
		self._disposed = False
		self._recorder = OfflineVoiceRecorder()
		self._draft_field: ft.TextField | None = None

	def _current_input_mode(self) -> str:
		if self._used_voice and self._used_typing:
			return "mixed"
		if self._used_voice:
			return "voice"
		return "typed"

	def _resolve_scope(
		self,
		all_sections: list[DocumentSection],
		active_sections: list[DocumentSection],
	) -> tuple[list[DocumentSection], str, str]:
		"""Return (target_sections, dropdown_value, db_section_id)."""
		if not all_sections:
			return [], "", ""
		if len(all_sections) == 1:
			sec = all_sections[0]
			return [sec], sec.id, sec.id
		if self.scope_id == "__all__":
			return all_sections, "__all__", "__all__"
		if self.scope_id:
			match = next((s for s in all_sections if s.id == self.scope_id), None)
			if match is not None:
				return [match], match.id, match.id
		fallback = active_sections[0] if active_sections else all_sections[0]
		return [fallback], fallback.id, fallback.id

	def stop_if_recording(self) -> None:
		self._transcribe_token += 1
		if self._recorder.is_recording:
			self._recorder.cancel()
		self.is_transcribing = False
		self.voice_note = ""

	def dispose(self) -> None:
		self._disposed = True
		self.stop_if_recording()

	def reset(self) -> None:
		self._reset_session(clear_text=False)

	def _reset_session(self, clear_text: bool = False):
		self.revealed = False
		self.missing_terms = []
		self.covered_terms = []
		self.manual_covered.clear()
		if clear_text:
			self.draft_text = ""
			self._used_voice = False
			self._used_typing = False
			self.voice_note = ""

	def _highlight_missing_spans(self, line: str, active_missing: list[str], paper_cfg: dict) -> list[ft.TextSpan] | None:
		spans = find_term_spans(line, active_missing)
		if not spans:
			return None
		is_dark = paper_cfg["dark"]
		hi_bg = t.HIGHLIGHT_PALETTE["pink"][1 if is_dark else 0]
		text_color = paper_cfg["text"]
		out: list[ft.TextSpan] = []
		cursor = 0
		for start, end in spans:
			if start > cursor:
				out.append(ft.TextSpan(
					text=line[cursor:start],
					style=ft.TextStyle(color=text_color),
				))
			out.append(ft.TextSpan(
				text=line[start:end],
				style=ft.TextStyle(
					bgcolor=hi_bg,
					color=text_color,
					weight=ft.FontWeight.W_700,
				),
			))
			cursor = end
		if cursor < len(line):
			out.append(ft.TextSpan(
				text=line[cursor:],
				style=ft.TextStyle(color=text_color),
			))
		return out

	def _open_history_dialog(self, all_sections: list[DocumentSection], on_refresh):
		if self.material_id is None:
			self.page.show_dialog(t.dialog_shell(
				"Past blurts",
				ft.Text("Save this reviewer inside a course to keep local blurt history.", color=t.MUTED, width=t.dialog_content_width(self.page, 360)),
				[t.primary_button("OK", ft.Icons.CHECK, lambda _: self.page.pop_dialog())],
			))
			return

		sec_names = {s.id: s.heading for s in all_sections}
		attempts = get_blurt_attempts(self.material_id, limit=20)
		if not attempts:
			self.page.show_dialog(t.dialog_shell(
				"Past blurts",
				ft.Text("No blurts saved for this reviewer yet.", color=t.MUTED, width=t.dialog_content_width(self.page, 340)),
				[t.primary_button("Close", ft.Icons.CLOSE, lambda _: self.page.pop_dialog())],
			))
			return

		def remove_attempt(attempt_id: int):
			delete_blurt_attempt(attempt_id)
			self.page.pop_dialog()
			self._open_history_dialog(all_sections, on_refresh)

		rows = []
		for att in attempts:
			label = "All sections" if att["section_id"] == "__all__" else sec_names.get(att["section_id"], "Section")
			missed = att.get("missing_terms") or []
			missed_preview = ", ".join(m[:28] for m in missed[:4])
			if len(missed) > 4:
				missed_preview += f" (+{len(missed) - 4} more)"
			ts_short = str(att.get("created_at", ""))[:16].replace("T", " ")
			rows.append(ft.Container(
				content=ft.Column([
					ft.Row([
						ft.Text(label, size=12, weight=ft.FontWeight.W_700, color=t.TEXT),
						t.pill(att.get("input_mode", "typed"), t.PRIMARY),
						ft.Text(ts_short, size=11, color=t.MUTED),
						t.icon_button(ft.Icons.DELETE_OUTLINE, "Delete", lambda _, aid=att["id"]: remove_attempt(aid), color=t.DANGER),
					], spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
					ft.Text(
						(att.get("blurt_text") or "")[:180],
						size=12,
						color=t.TEXT,
						max_lines=3,
						overflow=ft.TextOverflow.ELLIPSIS,
					),
					ft.Text(
						f"Missing: {missed_preview}" if missed else "No missing key terms",
						size=11,
						color=t.DANGER if missed else t.SUCCESS,
					),
				], spacing=4),
				padding=10,
				border_radius=10,
				bgcolor=t.RAISED,
				border=ft.Border.all(1, t.LINE),
			))

		self.page.show_dialog(t.dialog_shell(
			f"Past blurts ({len(attempts)})",
			ft.Container(
				content=ft.Column(rows, spacing=8, scroll=ft.ScrollMode.AUTO),
				width=t.dialog_content_width(self.page, 480),
				height=min(380, max(200, int((self.page.height or 720) * 0.6))),
			),
			[t.ghost_button("Close", on_click=lambda _: self.page.pop_dialog())],
		))

	def build(
		self,
		document: ParsedDocument,
		active_sections: list[DocumentSection],
		paper_cfg: dict,
		font_size: int,
		narrow: bool,
		on_refresh,
		on_status,
		content_width: int = 1020,
	) -> list[ft.Control]:
		all_sections = document.sections
		card_width = min(880, max(280, content_width))
		pad_x = 16 if narrow else 24
		inner_width = max(220, card_width - pad_x * 2)
		if not all_sections:
			return [t.empty_state(ft.Icons.RECORD_VOICE_OVER_OUTLINED, "No content to blurt", "Add notes in Study mode first.")]

		is_dark = paper_cfg["dark"]
		primary_fg = paper_cfg.get("primary_fg", t.PRIMARY)
		success_fg = paper_cfg.get("success_fg", t.SUCCESS)
		danger_fg = paper_cfg.get("danger_fg", t.DANGER)
		warn_fg = paper_cfg.get("warn_fg", t.WARN)

		def _paper_ghost_btn(label: str, icon, on_click, disabled: bool = False) -> ft.TextButton:
			return ft.TextButton(
				label,
				icon=icon,
				on_click=on_click,
				disabled=disabled,
				style=ft.ButtonStyle(
					color=paper_cfg["muted"],
					shape=ft.RoundedRectangleBorder(radius=10),
					padding=ft.Padding.symmetric(horizontal=14, vertical=12),
				),
			)

		target_sections, dd_val, db_section_id = self._resolve_scope(all_sections, active_sections)
		preview_result = find_missing_terms("", target_sections)
		target_terms = preview_result["targets"]
		self.source_label = preview_result["source_label"]

		voice_ready, voice_hint = voice_availability()
		recording = self._recorder.is_recording

		# ── Toolbar ────────────────────────────────────────────────────────
		scope_options = [ft.dropdown.Option(s.id, s.heading[:42]) for s in all_sections]
		if len(all_sections) > 1:
			scope_options.append(ft.dropdown.Option("__all__", "All sections"))

		def on_scope_select(e):
			self.stop_if_recording()
			self.scope_id = e.control.value
			self._reset_session(clear_text=False)
			on_refresh()

		scope_dd = ft.Dropdown(
			value=dd_val,
			options=scope_options,
			disabled=self.is_transcribing,
			width=260 if not narrow else max(180, card_width - 110),
			dense=True,
			filled=True,
			bgcolor=t.RAISED,
			border_color=t.LINE,
			focused_border_color=t.PRIMARY,
			border_radius=10,
			on_select=on_scope_select,
		)

		toolbar = ft.Container(
			content=ft.Row([
				ft.Icon(ft.Icons.RECORD_VOICE_OVER_OUTLINED, size=18, color=t.PRIMARY),
				ft.Text("Blurting", size=13, weight=ft.FontWeight.W_600, color=t.TEXT),
				ft.Row([
					ft.Text("Scope:", size=12, color=t.MUTED),
					scope_dd,
				], spacing=6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				t.pill(f"{len(target_terms)} {self.source_label}", t.MUTED),
				t.ghost_button(
					"Past blurts",
					ft.Icons.HISTORY,
					lambda _: self._open_history_dialog(all_sections, on_refresh),
				),
			], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=14, vertical=10),
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
			width=card_width,
		)

		# ── Voice handlers ─────────────────────────────────────────────────
		def start_or_stop_voice(_):
			if self.is_transcribing:
				return
			if not self._recorder.is_recording:
				ok, msg = self._recorder.start()
				self.voice_note = msg
				on_status(msg)
				on_refresh()
				return

			self._transcribe_token += 1
			token = self._transcribe_token
			self.is_transcribing = True
			self.voice_note = "Transcribing offline (audio is discarded immediately)..."
			prompt_hint = build_vocab_hint(target_terms)
			chosen_lang = self.language
			on_status(self.voice_note)
			on_refresh()

			async def _transcribe_worker():
				try:
					text, detected = await asyncio.to_thread(
						self._recorder.stop_and_transcribe,
						prompt_hint,
						chosen_lang,
					)
				except Exception as error:
					if self._disposed or token != self._transcribe_token:
						return
					self.is_transcribing = False
					self.voice_note = f"Transcription failed: {error}"
					on_status(self.voice_note)
					on_refresh()
					return

				if self._disposed or token != self._transcribe_token:
					return
				self.is_transcribing = False
				if not text:
					self.voice_note = "No speech detected (audio discarded)."
				else:
					sep = "\n" if self.draft_text.strip() else ""
					self.draft_text = f"{self.draft_text.rstrip()}{sep}{text}"
					self._used_voice = True
					lang_tag = f" ({detected})" if detected else ""
					self.voice_note = f"Added transcript{lang_tag}. Edit anything before checking — audio discarded."
				if self._recorder.limit_reached:
					self.voice_note = f"{self.voice_note} Recording stopped at the length cap."
				on_status(self.voice_note)
				on_refresh()

			self.page.run_task(_transcribe_worker)

		def cancel_voice(_):
			self._transcribe_token += 1
			self._recorder.cancel()
			self.voice_note = "Recording cancelled and discarded."
			on_status(self.voice_note)
			on_refresh()

		lang_dd = ft.Dropdown(
			value=self.language,
			options=[
				ft.dropdown.Option("auto", "Auto (Mixed)"),
				ft.dropdown.Option("en", "English"),
				ft.dropdown.Option("tl", "Tagalog"),
			],
			width=180 if not narrow else 140,
			dense=True,
			filled=True,
			bgcolor=t.RAISED,
			border_color=t.LINE,
			focused_border_color=t.PRIMARY,
			border_radius=10,
			on_select=lambda e: setattr(self, "language", e.control.value or "auto"),
		)

		voice_controls: list[ft.Control] = []
		if recording:
			voice_controls.extend([
				t.danger_button("Stop & transcribe", ft.Icons.STOP, start_or_stop_voice),
				t.ghost_button("Discard", ft.Icons.DELETE_OUTLINE, cancel_voice),
				ft.Row([
					ft.Icon(ft.Icons.FIBER_MANUAL_RECORD, size=14, color=t.DANGER),
					ft.Text("Listening offline...", size=12, color=t.DANGER, weight=ft.FontWeight.W_600),
				], spacing=4, tight=True),
			])
		elif self.is_transcribing:
			voice_controls.append(ft.Row([
				ft.ProgressRing(width=16, height=16, stroke_width=2, color=t.PRIMARY),
				ft.Text("Transcribing locally...", size=12, color=t.MUTED),
			], spacing=8, tight=True))
		else:
			voice_controls.append(
				t.secondary_button(
					"Record voice",
					ft.Icons.MIC_NONE,
					start_or_stop_voice,
					disabled=not voice_ready,
				)
			)
			if voice_ready:
				voice_controls.append(ft.Row([
					ft.Text("Speech:", size=12, color=t.MUTED),
					lang_dd,
				], spacing=6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER))

		voice_caption = self.voice_note or voice_hint
		caption_is_error = voice_caption.startswith(("Transcription failed", "Could not", "Offline mic", "Offline STT", "Offline Whisper"))
		voice_bar = ft.Container(
			content=ft.Column([
				ft.Row(voice_controls, spacing=10, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				ft.Text(
					voice_caption,
					size=11,
					color=t.DANGER if caption_is_error else t.MUTED,
				),
			], spacing=6),
			width=inner_width,
			padding=ft.Padding.symmetric(horizontal=12, vertical=10),
			border_radius=10,
			bgcolor=t.PANEL,
			border=ft.Border.all(1, t.LINE),
		)

		# ── Recall scratchpad card ─────────────────────────────────────────
		headings_str = " • ".join(s.heading for s in target_sections[:3])
		if len(target_sections) > 3:
			headings_str += f" (+{len(target_sections) - 3} more)"

		all_cues: list[str] = []
		for sec in target_sections:
			all_cues.extend(q.strip() for q in sec.cue_questions if q.strip())

		def on_draft_change(e):
			self.draft_text = e.control.value or ""
			self._used_typing = True

		draft_field = ft.TextField(
			label="Write or speak everything you remember",
			hint_text="Type freely from memory (mixed English/Tagalog is fine), record offline voice, or press Win+H...",
			value=self.draft_text,
			width=inner_width,
			multiline=True,
			min_lines=7,
			max_lines=16,
			filled=True,
			bgcolor=paper_cfg["note_bg"],
			color=paper_cfg["text"],
			border_color=paper_cfg["border"],
			focused_border_color=primary_fg,
			label_style=ft.TextStyle(color=paper_cfg["muted"]),
			on_change=on_draft_change,
		)
		self._draft_field = draft_field

		def check_missing(_):
			if recording:
				on_status("Stop recording first so your speech can be transcribed.")
				return
			result = find_missing_terms(self.draft_text, target_sections)
			self.missing_terms = result["missing"]
			self.covered_terms = result["covered"]
			self.source_label = result["source_label"]
			self.manual_covered.clear()
			self.revealed = True

			if self.material_id is not None and self.draft_text.strip():
				try:
					log_blurt_attempt(
						self.material_id,
						db_section_id,
						self.draft_text,
						input_mode=self._current_input_mode(),
						missing_terms=self.missing_terms,
						matched_count=len(self.covered_terms),
						missing_count=len(self.missing_terms),
					)
				except Exception:
					pass

			if not self.missing_terms:
				on_status("Everything tracked in this material appeared in your blurt.")
			else:
				on_status(f"Highlighted {len(self.missing_terms)} missing term(s) from the material.")
			on_refresh()

		card_items: list[ft.Control] = [
			ft.Row([
				ft.Text(headings_str, size=font_size + 3, weight=ft.FontWeight.W_700, color=paper_cfg["text"]),
				t.pill(
					"Material hidden" if not self.revealed else "Comparing",
					primary_fg if not self.revealed else warn_fg,
				),
			], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		]

		if all_cues:
			card_items.append(_paper_ghost_btn(
				"Hide cue hints" if self.show_cues else f"Peek cue questions ({len(all_cues)})",
				ft.Icons.LIGHTBULB_OUTLINE,
				lambda _: (setattr(self, "show_cues", not self.show_cues), on_refresh()),
			))
			if self.show_cues:
				card_items.append(ft.Container(
					content=ft.Column(
						[ft.Text(f"• {q}", size=12, color=paper_cfg["text"]) for q in all_cues[:8]],
						spacing=4,
					),
					width=inner_width,
					padding=10,
					border_radius=8,
					bgcolor=t.alpha(primary_fg, 0.08 if not is_dark else 0.16),
					border=ft.Border.all(1, paper_cfg["border"]),
				))

		card_items.extend([
			voice_bar,
			draft_field,
			ft.Row([
				t.primary_button("Check missing terms", ft.Icons.FIND_IN_PAGE_OUTLINED, check_missing, disabled=self.is_transcribing),
				_paper_ghost_btn("Clear", ft.Icons.CLEAR, lambda _: (self._reset_session(clear_text=True), on_refresh()), disabled=recording or self.is_transcribing),
			], spacing=8, wrap=True),
		])

		blurt_card = ft.Container(
			content=ft.Column(card_items, spacing=10),
			width=card_width,
			padding=ft.Padding.symmetric(horizontal=pad_x, vertical=16 if narrow else 22),
			bgcolor=paper_cfg["bg"],
			border_radius=14,
			border=ft.Border.all(1, paper_cfg["border"]),
		)

		controls: list[ft.Control] = [toolbar, blurt_card]

		# ── Missing-terms diff + highlighted material ──────────────────────
		if not self.revealed:
			return controls

		active_missing = [m for m in self.missing_terms if m.casefold() not in self.manual_covered]
		all_covered = list(self.covered_terms) + [m for m in self.missing_terms if m.casefold() in self.manual_covered]

		def toggle_manual_covered(term: str):
			key = term.casefold()
			if key in self.manual_covered:
				self.manual_covered.discard(key)
			else:
				self.manual_covered.add(key)
			on_refresh()

		diff_items: list[ft.Control] = [
			ft.Row([
				ft.Text(
					f"Missing from your blurt ({len(active_missing)})" if active_missing else "No missing terms left",
					size=15,
					weight=ft.FontWeight.W_700,
					color=danger_fg if active_missing else success_fg,
				),
				_paper_ghost_btn(
					"Hide material & retry",
					ft.Icons.VISIBILITY_OFF_OUTLINED,
					lambda _: (setattr(self, "revealed", False), on_refresh()),
				),
			], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		]

		if active_missing:
			diff_items.append(ft.Text(
				"Tap a chip to clear it if you paraphrased it or dictation misheard it.",
				size=11,
				color=paper_cfg["muted"],
			))
			diff_items.append(ft.Row([
				ft.Container(
					content=ft.Text(
						term if len(term) <= 68 else f"{term[:65]}...",
						size=12,
						weight=ft.FontWeight.W_600,
						color=danger_fg,
					),
					tooltip=f"{term} — tap to mark as recalled",
					padding=ft.Padding.symmetric(horizontal=10, vertical=5),
					border_radius=16,
					bgcolor=t.alpha(danger_fg, 0.12),
					border=ft.Border.all(1, danger_fg),
					ink=True,
					on_click=lambda _, tm=term: toggle_manual_covered(tm),
				)
				for term in active_missing
			], spacing=6, run_spacing=6, wrap=True))

		if all_covered:
			diff_items.append(ft.Text(f"Already mentioned ({len(all_covered)})", size=12, weight=ft.FontWeight.W_600, color=success_fg))
			diff_items.append(ft.Row([
				ft.Container(
					content=ft.Text(
						term if len(term) <= 60 else f"{term[:57]}...",
						size=11,
						color=success_fg,
					),
					tooltip=term + (" (tap to restore highlight)" if term.casefold() in self.manual_covered else ""),
					padding=ft.Padding.symmetric(horizontal=9, vertical=4),
					border_radius=14,
					bgcolor=t.alpha(success_fg, 0.12),
					border=ft.Border.all(1, success_fg if term.casefold() in self.manual_covered else t.alpha(success_fg, 0.4)),
					ink=term.casefold() in self.manual_covered,
					on_click=(lambda _, tm=term: toggle_manual_covered(tm)) if term.casefold() in self.manual_covered else None,
				)
				for term in all_covered
			], spacing=6, run_spacing=6, wrap=True))

		diff_items.append(ft.Divider(color=paper_cfg["border"], height=12))
		diff_items.append(ft.Text(
			"Source material (missing terms highlighted)",
			size=12,
			weight=ft.FontWeight.W_700,
			color=paper_cfg["muted"],
		))

		for sec in target_sections:
			if len(target_sections) > 1 or sec.heading not in {"Document", "Content"}:
				diff_items.append(ft.Text(sec.heading, size=font_size + 2, weight=ft.FontWeight.W_700, color=paper_cfg["text"]))
			for line in sec.content:
				if not line.strip():
					continue
				spans = self._highlight_missing_spans(line, active_missing, paper_cfg)
				diff_items.append(ft.Text(
					value=line if spans is None else "",
					spans=spans,
					selectable=True,
					size=font_size,
					color=paper_cfg["text"],
					style=ft.TextStyle(height=1.55, color=paper_cfg["text"]),
				))

		controls.append(ft.Container(
			content=ft.Column(diff_items, spacing=10),
			width=card_width,
			padding=ft.Padding.symmetric(horizontal=pad_x, vertical=16 if narrow else 22),
			bgcolor=paper_cfg["bg"],
			border_radius=14,
			border=ft.Border.all(1, paper_cfg["border"]),
		))
		return controls


# ── Feynman Mode (Plain-Language Teaching + Heuristic Gap Flagging + Offline Voice) ──
class FeynmanController:
	def __init__(self, page: ft.Page, material_id: int | None):
		self.page = page
		self.material_id = material_id
		self.section_id: str | None = None
		self.hide_source = False
		self.language = "auto"  # "auto" (mixed EN/TL), "en", "tl"
		self.is_transcribing = False
		self.voice_note = ""
		self._disposed = False
		self._transcribe_token = 0
		self._recorder = OfflineVoiceRecorder()
		self._last_results: dict[str, dict[str, Any]] = {}
		self._cleared_missing: dict[str, set[str]] = {}

	def _resolve_section(
		self,
		all_sections: list[DocumentSection],
		active_sections: list[DocumentSection],
	) -> DocumentSection | None:
		if not all_sections:
			return None
		if self.section_id:
			match = next((s for s in all_sections if s.id == self.section_id), None)
			if match is not None:
				return match
		return active_sections[0] if active_sections else all_sections[0]

	def stop_if_recording(self) -> bool:
		"""Cancel any active recording or pending transcription. Returns True if active."""
		was_active = self._recorder.is_recording or self.is_transcribing
		self._transcribe_token += 1
		if self._recorder.is_recording:
			self._recorder.cancel()
		self.is_transcribing = False
		self.voice_note = ""
		return was_active

	def dispose(self) -> None:
		self._disposed = True
		self.stop_if_recording()

	def reset(self) -> None:
		self._last_results.clear()
		self._cleared_missing.clear()

	def _sync_gap_flags(self, sec: DocumentSection, result: dict[str, Any], cleared: set[str]) -> None:
		active_missing = [m for m in result["missing_concepts"] if m.casefold() not in cleared]
		updated_flags = [
			f for f in result["flags"]
			if not f.startswith("Missing source concept(s):")
		]
		if active_missing:
			preview = ", ".join(m[:32] for m in active_missing[:4])
			extra = f" (+{len(active_missing) - 4} more)" if len(active_missing) > 4 else ""
			updated_flags.append(f"Missing source concept(s): {preview}{extra}")
		sec.gap_flags = updated_flags

	def build(
		self,
		document: ParsedDocument,
		active_sections: list[DocumentSection],
		paper_cfg: dict,
		font_size: int,
		narrow: bool,
		on_dirty,
		on_refresh,
		on_status,
		content_width: int = 1020,
	) -> list[ft.Control]:
		all_sections = document.sections
		card_width = min(980, max(280, content_width))
		pad_x = 16 if narrow else 22
		if not all_sections:
			return [t.empty_state(ft.Icons.SCHOOL_OUTLINED, "No content to simplify", "Add notes in Study mode first.")]

		sec = self._resolve_section(all_sections, active_sections)
		if sec is None:
			return []
		if self.section_id is None or self.section_id not in {s.id for s in all_sections}:
			self.section_id = sec.id

		is_dark = paper_cfg["dark"]
		primary_fg = paper_cfg.get("primary_fg", t.PRIMARY)
		success_fg = paper_cfg.get("success_fg", t.SUCCESS)
		danger_fg = paper_cfg.get("danger_fg", t.DANGER)
		warn_fg = paper_cfg.get("warn_fg", t.WARN)

		def _paper_ghost_btn(label: str, icon, on_click, disabled: bool = False) -> ft.TextButton:
			return ft.TextButton(
				label,
				icon=icon,
				on_click=on_click,
				disabled=disabled,
				style=ft.ButtonStyle(
					color=paper_cfg["muted"],
					shape=ft.RoundedRectangleBorder(radius=10),
					padding=ft.Padding.symmetric(horizontal=12, vertical=10),
				),
			)

		voice_ready, voice_hint = voice_availability()
		recording = self._recorder.is_recording
		vocab_targets = find_missing_terms("", sec)["targets"]

		# ── Toolbar (dark strip for crisp contrast across paper themes) ────
		def on_section_select(e):
			if self.stop_if_recording():
				self.voice_note = "Recording cancelled (switched section)."
			else:
				self.voice_note = ""
			self.section_id = e.control.value
			on_refresh()

		sec_dd = ft.Dropdown(
			value=sec.id,
			options=[ft.dropdown.Option(s.id, s.heading[:42]) for s in all_sections],
			width=260 if not narrow else max(180, card_width - 115),
			dense=True,
			filled=True,
			bgcolor=t.RAISED,
			border_color=t.LINE,
			focused_border_color=t.PRIMARY,
			border_radius=10,
			on_select=on_section_select,
		)

		saved_flag_count = len(sec.gap_flags)
		flag_pill_color = t.WARN if saved_flag_count else t.SUCCESS
		flag_pill_label = f"{saved_flag_count} flag(s)" if saved_flag_count else "No flags"

		toolbar = ft.Container(
			content=ft.Row([
				ft.Icon(ft.Icons.SCHOOL_OUTLINED, size=18, color=t.PRIMARY),
				ft.Text("Feynman", size=13, weight=ft.FontWeight.W_600, color=t.TEXT),
				ft.Row([
					ft.Text("Section:", size=12, color=t.MUTED),
					sec_dd,
				], spacing=6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				t.pill(flag_pill_label, flag_pill_color),
				t.ghost_button(
					"Show source" if self.hide_source else "Hide source",
					ft.Icons.VISIBILITY_OUTLINED if self.hide_source else ft.Icons.VISIBILITY_OFF_OUTLINED,
					lambda _: (setattr(self, "hide_source", not self.hide_source), on_refresh()),
				),
			], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=14, vertical=10),
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
			width=card_width,
		)

		# ── Layout sizing (paired side-by-side on wide, stacked on narrow) ─
		use_paired = (not narrow) and (not self.hide_source) and card_width >= 760
		panel_w = (card_width - 14) // 2 if use_paired else card_width
		inner_w = max(200, panel_w - pad_x * 2)

		# ── Source card ────────────────────────────────────────────────────
		source_items: list[ft.Control] = [
			ft.Row([
				ft.Text("Source material", size=12, weight=ft.FontWeight.W_700, color=paper_cfg["muted"]),
				t.pill(sec.heading[:28], primary_fg),
			], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			ft.Divider(color=paper_cfg["border"], height=8),
		]
		body_lines = [line for line in sec.content if line.strip()]
		if body_lines:
			for line in body_lines:
				source_items.append(ft.Text(
					line,
					selectable=True,
					size=font_size,
					color=paper_cfg["text"],
					style=ft.TextStyle(height=1.55, color=paper_cfg["text"]),
				))
		else:
			source_items.append(ft.Text("No body text in this section yet.", size=12, color=paper_cfg["muted"]))

		if sec.entries:
			source_items.append(ft.Divider(color=paper_cfg["border"], height=10))
			source_items.append(ft.Text("Highlights", size=11, weight=ft.FontWeight.W_700, color=paper_cfg["muted"]))
			for entry in sec.entries[:8]:
				quote = (entry.quote or "").strip()
				if quote:
					source_items.append(ft.Text(f"• {quote}", size=12, color=paper_cfg["text"]))

		source_card = ft.Container(
			content=ft.Column(source_items, spacing=8),
			width=panel_w,
			padding=ft.Padding.symmetric(horizontal=pad_x, vertical=16 if narrow else 20),
			bgcolor=paper_cfg["bg"],
			border_radius=14,
			border=ft.Border.all(1, paper_cfg["border"]),
		)

		# ── Voice recorder strip (dark container keeps buttons/dropdown legible) ──
		def start_or_stop_voice(_):
			if self.is_transcribing:
				return
			if not self._recorder.is_recording:
				ok, msg = self._recorder.start()
				self.voice_note = msg
				on_status(msg)
				on_refresh()
				return

			target_sec = sec
			self._transcribe_token += 1
			token = self._transcribe_token
			self.is_transcribing = True
			self.voice_note = "Transcribing offline (no audio is saved)..."
			prompt_hint = build_vocab_hint(vocab_targets)
			chosen_lang = self.language
			on_status(self.voice_note)
			on_refresh()

			async def _transcribe_worker():
				try:
					text, detected = await asyncio.to_thread(
						self._recorder.stop_and_transcribe,
						prompt_hint,
						chosen_lang,
					)
				except Exception as error:
					if self._disposed or token != self._transcribe_token:
						return
					self.is_transcribing = False
					self.voice_note = f"Transcription failed: {error}"
					on_status(self.voice_note)
					on_refresh()
					return

				if self._disposed or token != self._transcribe_token:
					return
				self.is_transcribing = False
				if not text:
					self.voice_note = "No speech detected (audio discarded)."
				else:
					existing = (target_sec.feynman_explanation or "").rstrip()
					sep = "\n" if existing.strip() else ""
					target_sec.feynman_explanation = f"{existing}{sep}{text}"
					self._last_results.pop(target_sec.id, None)
					self._cleared_missing.pop(target_sec.id, None)
					target_sec.gap_flags = []
					on_dirty()
					lang_tag = f" ({detected})" if detected else ""
					self.voice_note = f"Added transcript{lang_tag}. Edit anything or click Check gaps — no audio saved."
				if self._recorder.limit_reached:
					self.voice_note = f"{self.voice_note} Recording stopped at the length cap."
				on_status(self.voice_note)
				on_refresh()

			self.page.run_task(_transcribe_worker)

		def cancel_voice(_):
			self._transcribe_token += 1
			self._recorder.cancel()
			self.voice_note = "Recording cancelled and discarded."
			on_status(self.voice_note)
			on_refresh()

		lang_dd = ft.Dropdown(
			value=self.language,
			options=[
				ft.dropdown.Option("auto", "Auto (Mixed)"),
				ft.dropdown.Option("en", "English"),
				ft.dropdown.Option("tl", "Tagalog"),
			],
			width=180 if not narrow else 140,
			dense=True,
			filled=True,
			bgcolor=t.RAISED,
			border_color=t.LINE,
			focused_border_color=t.PRIMARY,
			border_radius=10,
			on_select=lambda e: setattr(self, "language", e.control.value or "auto"),
		)

		voice_controls: list[ft.Control] = []
		if recording:
			voice_controls.extend([
				t.danger_button("Stop & transcribe", ft.Icons.STOP, start_or_stop_voice),
				t.ghost_button("Discard", ft.Icons.DELETE_OUTLINE, cancel_voice),
				ft.Row([
					ft.Icon(ft.Icons.FIBER_MANUAL_RECORD, size=14, color=t.DANGER),
					ft.Text("Listening offline...", size=12, color=t.DANGER, weight=ft.FontWeight.W_600),
				], spacing=4, tight=True),
			])
		elif self.is_transcribing:
			voice_controls.append(ft.Row([
				ft.ProgressRing(width=16, height=16, stroke_width=2, color=t.PRIMARY),
				ft.Text("Transcribing locally...", size=12, color=t.MUTED),
			], spacing=8, tight=True))
		else:
			voice_controls.append(
				t.secondary_button(
					"Record voice",
					ft.Icons.MIC_NONE,
					start_or_stop_voice,
					disabled=not voice_ready,
				)
			)
			if voice_ready:
				voice_controls.append(ft.Row([
					ft.Text("Speech:", size=12, color=t.MUTED),
					lang_dd,
				], spacing=6, tight=True, vertical_alignment=ft.CrossAxisAlignment.CENTER))

		voice_caption = self.voice_note or voice_hint
		caption_is_error = voice_caption.startswith(("Transcription failed", "Could not", "Offline mic", "Offline STT", "Offline Whisper"))
		voice_bar = ft.Container(
			content=ft.Column([
				ft.Row(voice_controls, spacing=10, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				ft.Text(
					voice_caption,
					size=11,
					color=t.DANGER if caption_is_error else t.MUTED,
				),
			], spacing=6),
			width=inner_w,
			padding=ft.Padding.symmetric(horizontal=12, vertical=10),
			border_radius=10,
			bgcolor=t.PANEL,
			border=ft.Border.all(1, t.LINE),
		)

		# ── Plain-language explanation card ────────────────────────────────
		def on_explanation_change(e):
			sec.feynman_explanation = e.control.value or ""
			self._last_results.pop(sec.id, None)
			self._cleared_missing.pop(sec.id, None)
			sec.gap_flags = []
			on_dirty()

		def run_gap_check(_):
			if recording:
				on_status("Stop recording first so your speech can be transcribed.")
				return
			text = (sec.feynman_explanation or "").strip()
			if not text:
				sec.gap_flags = []
				self._last_results.pop(sec.id, None)
				self._cleared_missing.pop(sec.id, None)
				on_dirty()
				on_status("Write or speak a plain-language explanation first, then check gaps.")
				on_refresh()
				return
			result = detect_feynman_gaps(text, sec)
			self._last_results[sec.id] = result
			self._cleared_missing[sec.id] = set()
			self._sync_gap_flags(sec, result, set())
			on_dirty()
			if not sec.gap_flags:
				on_status("Clear explanation — no brevity, sentence, acronym, or concept gaps flagged.")
			else:
				on_status(f"Flagged {len(sec.gap_flags)} area(s) to simplify or expand.")
			on_refresh()

		def clear_explanation(_):
			sec.feynman_explanation = ""
			sec.gap_flags = []
			self.voice_note = ""
			self._last_results.pop(sec.id, None)
			self._cleared_missing.pop(sec.id, None)
			on_dirty()
			on_status("Cleared Feynman explanation for this section.")
			on_refresh()

		explain_field = ft.TextField(
			label="Explain it like you're teaching a beginner",
			hint_text="Avoid jargon unless you define it in parentheses. Type, record offline voice, or press Win+H...",
			value=sec.feynman_explanation or "",
			width=inner_w,
			multiline=True,
			min_lines=8,
			max_lines=18,
			filled=True,
			bgcolor=paper_cfg["note_bg"],
			color=paper_cfg["text"],
			border_color=paper_cfg["border"],
			focused_border_color=primary_fg,
			label_style=ft.TextStyle(color=paper_cfg["muted"]),
			on_change=on_explanation_change,
		)

		explain_card = ft.Container(
			content=ft.Column([
				ft.Row([
					ft.Text("Your plain-language explanation", size=12, weight=ft.FontWeight.W_700, color=paper_cfg["muted"]),
					t.pill("Saved in .revx", primary_fg),
				], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				ft.Text(
					"Checks: ≥15 words • ≤24 words/sentence • acronyms defined in () • key source concepts.",
					size=11,
					color=paper_cfg["muted"],
				),
				voice_bar,
				explain_field,
				ft.Row([
					t.primary_button("Check gaps", ft.Icons.FACT_CHECK_OUTLINED, run_gap_check, disabled=self.is_transcribing),
					_paper_ghost_btn("Clear", ft.Icons.CLEAR, clear_explanation, disabled=recording or self.is_transcribing),
				], spacing=8, wrap=True),
			], spacing=10),
			width=panel_w,
			padding=ft.Padding.symmetric(horizontal=pad_x, vertical=16 if narrow else 20),
			bgcolor=paper_cfg["bg"],
			border_radius=14,
			border=ft.Border.all(1, paper_cfg["border"]),
		)

		if self.hide_source:
			body_layout: ft.Control = explain_card
		elif use_paired:
			body_layout = ft.Row(
				[source_card, explain_card],
				spacing=14,
				vertical_alignment=ft.CrossAxisAlignment.START,
			)
		else:
			body_layout = ft.Column([source_card, explain_card], spacing=12)

		controls: list[ft.Control] = [toolbar, body_layout]

		# ── Gap flags & concept review card ────────────────────────────────
		result = self._last_results.get(sec.id)
		if result is None and not sec.gap_flags:
			return controls

		gap_items: list[ft.Control] = []
		if result is not None:
			cleared = self._cleared_missing.setdefault(sec.id, set())
			active_missing = [m for m in result["missing_concepts"] if m.casefold() not in cleared]
			covered = list(result["covered_concepts"]) + [
				m for m in result["missing_concepts"] if m.casefold() in cleared
			]

			def toggle_missing_chip(term: str):
				key = term.casefold()
				if key in cleared:
					cleared.discard(key)
				else:
					cleared.add(key)
				self._sync_gap_flags(sec, result, cleared)
				on_dirty()
				on_refresh()

			has_issues = bool(sec.gap_flags)
			gap_items.append(ft.Row([
				ft.Text(
					f"Explanation gaps ({len(sec.gap_flags)})" if has_issues else "Explanation looks clear",
					size=15,
					weight=ft.FontWeight.W_700,
					color=warn_fg if has_issues else success_fg,
				),
				t.pill(f"{result['word_count']} words • {result['sentence_count']} sentence(s)", paper_cfg["muted"]),
			], spacing=8, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER))

			if result["too_brief"]:
				gap_items.append(ft.Text(
					f"• Too brief ({result['word_count']} words) — expand with at least 15 words and a concrete example.",
					size=12,
					color=warn_fg,
				))

			shown_sentences = result["long_sentences"][:6]
			for item in shown_sentences:
				gap_items.append(ft.Text(
					f"• Long sentence ({item['count']} words) — try splitting: \"{item['preview']}\"",
					size=12,
					color=warn_fg,
				))
			hidden_sentences = len(result["long_sentences"]) - len(shown_sentences)
			if hidden_sentences > 0:
				gap_items.append(ft.Text(f"+{hidden_sentences} more long sentence(s).", size=12, color=warn_fg))

			if result["undefined_acronyms"]:
				gap_items.append(ft.Text("Undefined acronyms (define in parentheses):", size=12, weight=ft.FontWeight.W_600, color=danger_fg))
				gap_items.append(ft.Row([
					t.pill(acr, danger_fg)
					for acr in result["undefined_acronyms"]
				], spacing=6, run_spacing=6, wrap=True))

			if active_missing:
				gap_items.append(ft.Text(
					f"Missing {result['source_label']} (tap to dismiss if you paraphrased it):",
					size=12,
					weight=ft.FontWeight.W_600,
					color=danger_fg,
				))
				gap_items.append(ft.Row([
					ft.Container(
						content=ft.Text(
							term if len(term) <= 64 else f"{term[:61]}...",
							size=12,
							weight=ft.FontWeight.W_600,
							color=danger_fg,
						),
						tooltip=f"{term} — tap to mark as covered",
						padding=ft.Padding.symmetric(horizontal=10, vertical=5),
						border_radius=16,
						bgcolor=t.alpha(danger_fg, 0.12),
						border=ft.Border.all(1, danger_fg),
						ink=True,
						on_click=lambda _, tm=term: toggle_missing_chip(tm),
					)
					for term in active_missing
				], spacing=6, run_spacing=6, wrap=True))

			if covered:
				gap_items.append(ft.Text(f"Covered ({len(covered)})", size=12, weight=ft.FontWeight.W_600, color=success_fg))
				gap_items.append(ft.Row([
					ft.Container(
						content=ft.Text(
							term if len(term) <= 58 else f"{term[:55]}...",
							size=11,
							color=success_fg,
						),
						tooltip=term + (" (tap to restore flag)" if term.casefold() in cleared else ""),
						padding=ft.Padding.symmetric(horizontal=9, vertical=4),
						border_radius=14,
						bgcolor=t.alpha(success_fg, 0.12),
						border=ft.Border.all(1, success_fg if term.casefold() in cleared else t.alpha(success_fg, 0.4)),
						ink=term.casefold() in cleared,
						on_click=(lambda _, tm=term: toggle_missing_chip(tm)) if term.casefold() in cleared else None,
					)
					for term in covered
				], spacing=6, run_spacing=6, wrap=True))
		else:
			gap_items.append(ft.Text(
				f"Saved flags from last check ({len(sec.gap_flags)})",
				size=14,
				weight=ft.FontWeight.W_700,
				color=warn_fg,
			))
			for flag_text in sec.gap_flags:
				gap_items.append(ft.Text(f"• {flag_text}", size=12, color=paper_cfg["text"]))

		controls.append(ft.Container(
			content=ft.Column(gap_items, spacing=8),
			width=card_width,
			padding=ft.Padding.symmetric(horizontal=pad_x, vertical=16),
			bgcolor=paper_cfg["bg"],
			border_radius=14,
			border=ft.Border.all(1, paper_cfg["border"]),
		))
		return controls
