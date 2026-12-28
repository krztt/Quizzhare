import sys

import flet as ft

import theme as t
from components.accessibility import sr, sr_heading
from components.ui import StudySessionShell
from file_handler import parse_quiz


def build_view(page: ft.Page, file_path: str, on_close=None, on_add_question=None) -> ft.Control:
	narrow = [(page.width or 1000) < 720]
	prev_on_resize = page.on_resize

	def close_view(_=None):
		page.on_resize = prev_on_resize
		if on_close:
			on_close(_)

	header_controls = []
	if on_close:
		header_controls.append(t.icon_button(ft.Icons.ARROW_BACK, "Back", close_view, color=t.TEXT))

	# ── Load the quiz ──────────────────────────────────────────────────────
	try:
		if not file_path:
			raise ValueError("No quiz file was specified.")
		quiz = parse_quiz(file_path)
	except (OSError, ValueError) as error:
		return ft.Column([
			ft.Row(header_controls),
			t.empty_state(
				ft.Icons.ERROR_OUTLINE,
				"This quiz couldn't be opened",
				str(error),
				action=t.secondary_button("Back to course", ft.Icons.ARROW_BACK, close_view) if on_close else None,
			),
		], expand=True)

	questions = quiz["questions"]
	total = len(questions)

	if not questions:
		header_controls.append(ft.Column([
			ft.Text(quiz["title"], size=22, weight=ft.FontWeight.W_700, color=t.TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
		], spacing=0, expand=True))
		empty_actions: list[ft.Control] = []
		if on_add_question:
			empty_actions.append(t.primary_button("Add question", ft.Icons.ADD, on_add_question))
		if on_close:
			empty_actions.append(t.secondary_button("Back to course", ft.Icons.ARROW_BACK, close_view))
		empty_action = ft.Row(empty_actions, spacing=10, alignment=ft.MainAxisAlignment.CENTER, wrap=True) if empty_actions else None
		return ft.Column([
			ft.Row(header_controls, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			ft.Container(height=4),
			t.empty_state(
				ft.Icons.QUIZ_OUTLINED,
				"No questions yet",
				"Add questions to this quiz file, then open it again.",
				action=empty_action,
			),
		], expand=True, spacing=12, scroll=ft.ScrollMode.AUTO)

	score = [0]
	current = [0]
	submitted = [False]
	selected = [None]
	option_tiles = {}

	progress = ft.ProgressBar(value=0, color=t.PRIMARY, bgcolor=t.RAISED, bar_height=6, border_radius=3)
	step_label = ft.Text("", size=13, color=t.MUTED)
	body = ft.Column(spacing=16)
	screen = ["question"]
	question_text = [None]
	question_surface = [None]
	results_surface = [None]

	def apply_narrow():
		if question_text[0] is not None:
			question_text[0].size = 19 if narrow[0] else 22
		page.update()

	# ── Option tiles (multiple choice) ─────────────────────────────────────
	def paint_options(correct=None):
		for idx, (tile, marker, option_text) in option_tiles.items():
			is_selected = selected[0] == idx
			if correct is not None:
				if option_text.strip().casefold() == correct.strip().casefold():
					tile.bgcolor, tile.border = t.SUCCESS_SOFT, ft.Border.all(1.5, t.SUCCESS)
					marker.icon, marker.color = ft.Icons.CHECK_CIRCLE, t.SUCCESS
				elif is_selected:
					tile.bgcolor, tile.border = t.DANGER_SOFT, ft.Border.all(1.5, t.DANGER)
					marker.icon, marker.color = ft.Icons.CANCEL, t.DANGER
				else:
					tile.bgcolor, tile.border = t.PANEL, ft.Border.all(1.5, t.LINE)
					marker.icon, marker.color = ft.Icons.RADIO_BUTTON_UNCHECKED, t.MUTED
			elif is_selected:
				tile.bgcolor, tile.border = t.PRIMARY_SOFT, ft.Border.all(1.5, t.PRIMARY)
				marker.icon, marker.color = ft.Icons.RADIO_BUTTON_CHECKED, t.PRIMARY
			else:
				tile.bgcolor, tile.border = t.PANEL, ft.Border.all(1.5, t.LINE)
				marker.icon, marker.color = ft.Icons.RADIO_BUTTON_UNCHECKED, t.MUTED

	def choose(idx):
		if submitted[0]:
			return
		selected[0] = idx
		paint_options()
		page.update()

	def make_option(idx, option):
		marker = ft.Icon(ft.Icons.RADIO_BUTTON_UNCHECKED, color=t.MUTED, size=22)
		tile = ft.Container(
			content=ft.Row([marker, ft.Text(option, size=15, color=t.TEXT, expand=True, selectable=True)], spacing=12),
			padding=ft.Padding.symmetric(horizontal=16, vertical=14),
			border_radius=12,
			bgcolor=t.PANEL,
			border=ft.Border.all(1.5, t.LINE),
			ink=True,
			on_click=lambda _, i=idx: choose(i),
		)
		option_tiles[idx] = (tile, marker, option)
		return sr(tile, f"Option {idx + 1}: {option}", button=True)

	# ── Question flow ──────────────────────────────────────────────────────
	def render_question():
		submitted[0] = False
		selected[0] = None
		option_tiles.clear()
		question = questions[current[0]]
		progress.value = current[0] / total
		step_label.value = f"Question {current[0] + 1} of {total}"

		feedback = ft.Container(visible=False)
		action_slot = ft.Container()
		answer_field = None

		if question.get("type", "multiple_choice") == "identification":
			answer_field = t.text_field("Type your answer", autofocus=True, on_submit=lambda _: submit())
			answer_area = answer_field
		else:
			answer_area = ft.Column([make_option(idx, option) for idx, option in enumerate(question["options"])], spacing=10)

		def show_feedback(is_correct, correct_answer):
			feedback.visible = True
			feedback.padding = ft.Padding.symmetric(horizontal=16, vertical=12)
			feedback.border_radius = 12
			if is_correct:
				feedback.bgcolor = t.SUCCESS_SOFT
				feedback.content = ft.Row([
					ft.Icon(ft.Icons.CHECK_CIRCLE, color=t.SUCCESS),
					ft.Text("Correct", weight=ft.FontWeight.W_600, color=t.SUCCESS),
				], spacing=10)
			else:
				feedback.bgcolor = t.DANGER_SOFT
				feedback.content = ft.Row([
					ft.Icon(ft.Icons.CANCEL, color=t.DANGER),
					ft.Column([
						ft.Text("Not quite", weight=ft.FontWeight.W_600, color=t.DANGER),
						ft.Text(f"Correct answer: {correct_answer}", size=13, color=t.TEXT, selectable=True),
					], spacing=2, expand=True),
				], spacing=10, vertical_alignment=ft.CrossAxisAlignment.START)
			feedback.content = sr(
				feedback.content,
				"Correct" if is_correct else f"Not quite. Correct answer: {correct_answer}",
				live_region=True,
			)

		def submit(_=None):
			if submitted[0]:
				return
			if answer_field:
				answer = (answer_field.value or "").strip()
			elif selected[0] is not None and selected[0] in option_tiles:
				answer = (option_tiles[selected[0]][2] or "").strip()
			else:
				answer = ""
			if not answer:
				feedback.visible = True
				feedback.bgcolor = t.RAISED
				feedback.padding = ft.Padding.symmetric(horizontal=16, vertical=12)
				feedback.border_radius = 12
				feedback.content = ft.Row([
					ft.Icon(ft.Icons.INFO_OUTLINE, color=t.WARN),
					ft.Text("Pick or type an answer first.", color=t.TEXT),
				], spacing=10)
				page.update()
				return

			submitted[0] = True
			correct_answer = question["answer"].strip()
			is_correct = answer.strip().casefold() == correct_answer.strip().casefold()
			if is_correct:
				score[0] += 1
			show_feedback(is_correct, correct_answer)
			if answer_field:
				answer_field.disabled = True
				answer_field.border_color = t.SUCCESS if is_correct else t.DANGER
			else:
				paint_options(correct=correct_answer)

			is_last = current[0] + 1 >= total
			action_slot.content = t.primary_button(
				"See results" if is_last else "Next question",
				ft.Icons.EMOJI_EVENTS if is_last else ft.Icons.ARROW_FORWARD,
				lambda _: show_results() if is_last else next_question(),
			)
			page.update()

		action_slot.content = t.primary_button("Check answer", ft.Icons.CHECK, submit)

		screen[0] = "question"
		results_surface[0] = None
		question_text[0] = ft.Text(question["question"], size=19 if narrow[0] else 22, weight=ft.FontWeight.W_600, color=t.TEXT, selectable=True)
		question_surface[0] = sr_heading(question_text[0], level=2)
		body.controls = [StudySessionShell(
			progress_value=current[0] / max(1, total),
			counter=step_label.value,
			on_exit=close_view if on_close else None,
			exit_tooltip="Exit quiz",
			stage=[question_surface[0], answer_area, feedback],
			footer=[action_slot],
			hints=[("Enter", "submit")],
			narrow=narrow[0],
			content_width=min(t.CONTENT_MAX_WIDTH, max(280, int((page.width or 1000) - 48))),
		)]
		page.update()

	def next_question():
		current[0] += 1
		render_question()

	def restart(_=None):
		score[0] = 0
		current[0] = 0
		render_question()

	def show_results():
		progress.value = 1
		step_label.value = "Finished"
		percent = round(score[0] / total * 100)
		if percent >= 80:
			message, tone = "Great work. You know this material well.", t.SUCCESS
		elif percent >= 50:
			message, tone = "Solid start. One more pass will lock it in.", t.PRIMARY
		else:
			message, tone = "Worth another round. Review the material, then retry.", t.WARN

		ring = ft.Stack([
			ft.ProgressRing(value=score[0] / total, width=140, height=140, stroke_width=12, color=tone, bgcolor=t.RAISED),
			ft.Container(
				content=ft.Column([
					ft.Text(f"{percent}%", size=32, weight=ft.FontWeight.W_700, color=t.TEXT),
					ft.Text(f"{score[0]} of {total}", size=12, color=t.MUTED),
				], alignment=ft.MainAxisAlignment.CENTER, horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=0),
				width=140,
				height=140,
				alignment=ft.Alignment(0, 0),
			),
		], width=140, height=140)

		buttons = [t.primary_button("Try again", ft.Icons.REPLAY, restart)]
		if on_close:
			buttons.append(t.secondary_button("Back to course", ft.Icons.ARROW_BACK, close_view))

		screen[0] = "results"
		question_surface[0] = None
		results_surface[0] = StudySessionShell(
			progress_value=1.0,
			counter="Finished",
			on_exit=close_view if on_close else None,
			exit_tooltip="Exit quiz",
			stage=ft.Column([
				ring,
				ft.Text("Quiz complete", size=22, weight=ft.FontWeight.W_700, color=t.TEXT),
				ft.Text(message, size=14, color=t.MUTED, text_align=ft.TextAlign.CENTER),
			], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=16),
			footer=[ft.Row(buttons, alignment=ft.MainAxisAlignment.CENTER, spacing=10, wrap=True)],
			narrow=narrow[0],
			content_width=min(t.CONTENT_MAX_WIDTH, max(280, int((page.width or 1000) - 48))),
		)
		body.controls = [results_surface[0]]
		page.update()

	# ── Layout ─────────────────────────────────────────────────────────────
	header_controls.append(ft.Column([
		sr_heading(ft.Text(quiz["title"], size=22, weight=ft.FontWeight.W_700, color=t.TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS), level=1),
		sr(step_label, "Quiz progress", live_region=True),
	], spacing=0, expand=True))

	content = ft.ResponsiveRow([
		ft.Container(
			content=ft.Column([body], spacing=20, horizontal_alignment=ft.CrossAxisAlignment.CENTER),
			col={"xs": 12, "md": 10, "lg": 8},
		)
	], alignment=ft.MainAxisAlignment.CENTER)

	view = ft.Column([
		ft.Row(header_controls, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		ft.Container(height=4),
		content,
	], expand=True, spacing=12, scroll=ft.ScrollMode.AUTO)
	def on_resize(_=None):
		was_narrow = narrow[0]
		narrow[0] = (page.width or 1000) < 720
		if narrow[0] != was_narrow:
			apply_narrow()

	page.on_resize = on_resize
	render_question()
	return view


def main(page: ft.Page):
	page.title = "Quiz"
	t.apply_theme(page)
	page.padding = 20
	file_path = sys.argv[1] if len(sys.argv) > 1 else ""
	page.add(build_view(page, file_path, lambda _: page.window.close()))
	page.update()


if __name__ == "__main__":
	ft.run(main)