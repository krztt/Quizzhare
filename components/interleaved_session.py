"""Mixed Review controller and course-wide view for interleaved sessions."""
from pathlib import Path
import random

import flet as ft

import theme as t
from components import srs_engine
from components.accessibility import sr, sr_heading
from components.ui import StudySessionShell, StatusBadge
from components.interleaved import (
	DEFAULT_NEW_LIMIT,
	build_interleaved_queue,
	collect_candidates,
	entry_has_blank,
	entry_line,
	group_key,
)
from database import (
	create_interleaved_session,
	get_card_srs_map,
	get_latest_interleaved_session,
	get_materials,
	get_section_weakness,
	update_interleaved_session,
	upsert_card_srs,
)
from file_handler import ParsedDocument, parse_document

MIXED_CONTENT_WIDTH = 860
_RATING_ORDER = srs_engine.RATING_KEYS
_RATING_PILL_COLORS = {
	"again": t.DANGER,
	"hard": t.WARN,
	"good": t.SUCCESS,
	"easy": t.PRIMARY,
}


def _empty_stats() -> dict:
	return {"sections": {}, "missed": []}


class InterleavedController:
	"""Run a mixed review over several sections or several reviewers."""

	def __init__(
		self,
		documents_provider,
		scope_type: str = "material",
		scope_ids: list[int] | None = None,
		on_status=None,
		on_open_section=None,
		on_switch_to_cards=None,
		on_switch_to_cloze=None,
		on_pull_course=None,
		on_change_sections=None,
	):
		self.documents_provider = documents_provider
		self.scope_type = scope_type
		self.scope_ids = [int(item) for item in (scope_ids or [])]
		self.on_status = on_status
		self.on_open_section = on_open_section
		self.on_switch_to_cards = on_switch_to_cards
		self.on_switch_to_cloze = on_switch_to_cloze
		self.on_pull_course = on_pull_course
		self.on_change_sections = on_change_sections
		self.show_hint = False
		self.revealed = False
		self.queue: list[dict] = []
		self.cursor = 0
		self.session_id: int | None = None
		self.seed = 0
		self.stats: dict = _empty_stats()
		self.session_ratings = {key: 0 for key in _RATING_ORDER}
		self._srs_maps: dict[int, dict[str, dict]] = {}
		self._last_section_filter: dict[int, set[str]] | None = None
		self._current: dict | None = None
		self._started = False

	# ── Session lifecycle ────────────────────────────────────────────────
	def reset(self):
		"""Forget in-memory state so the next build resumes from the DB."""
		self._started = False
		self._current = None
		self.queue = []
		self.cursor = 0
		self.session_id = None
		self.seed = 0
		self.stats = _empty_stats()
		self.revealed = False
		self.session_ratings = {key: 0 for key in _RATING_ORDER}

	def _documents(self) -> dict[int, object]:
		try:
			docs = self.documents_provider() or {}
		except Exception:
			return {}
		clean: dict[int, object] = {}
		for raw_mid, doc in docs.items():
			try:
				clean[int(raw_mid)] = doc
			except (TypeError, ValueError):
				continue
		return clean

	def _scope_key(self, docs: dict[int, object]) -> list[int]:
		if self.scope_type == "material":
			return sorted(docs.keys())
		return sorted(self.scope_ids)

	def _load_srs_maps(self, docs: dict[int, object]) -> dict[int, dict[str, dict]]:
		maps: dict[int, dict[str, dict]] = {mid: {} for mid in docs}
		for mid in docs:
			if mid <= 0:
				continue
			try:
				maps[mid] = get_card_srs_map(mid)
			except Exception:
				maps[mid] = {}
		return maps

	def _persist_new(self, scope_ids: list[int]) -> int | None:
		try:
			return create_interleaved_session(self.scope_type, scope_ids, self.seed, self.queue)
		except Exception:
			return None

	def _load_weakness(self, docs: dict[int, object]) -> dict[int, dict[str, float]]:
		weakness: dict[int, dict[str, float]] = {}
		for mid in docs:
			if mid <= 0:
				continue
			try:
				weakness[mid] = get_section_weakness(mid)
			except Exception:
				weakness[mid] = {}
		return weakness

	def _persist(self):
		if self.session_id is None:
			return
		try:
			update_interleaved_session(
				self.session_id,
				cursor=self.cursor,
				stats=self.stats,
			)
		except Exception:
			pass

	def start_session(
		self,
		*,
		section_filter: dict[int, set[str]] | None = None,
		force_new: bool = False,
		queue: list[dict] | None = None,
	) -> None:
		docs = self._documents()
		scope_ids = self._scope_key(docs)
		self._srs_maps = self._load_srs_maps(docs)
		self.revealed = False
		self._current = None
		if queue is None and not force_new and self._resume_latest(scope_ids):
			self._started = True
			return
		self.seed = random.randrange(1, 1_000_000)
		if queue is not None:
			self.queue = [dict(ref) for ref in queue]
		else:
			self._last_section_filter = section_filter
			candidates = collect_candidates(
				docs,
				self._srs_maps,
				self._load_weakness(docs),
				section_filter=section_filter,
			)
			self.queue = build_interleaved_queue(candidates, seed=self.seed, new_limit=DEFAULT_NEW_LIMIT)
		self.cursor = 0
		self.stats = _empty_stats()
		self.session_id = self._persist_new(scope_ids)
		self._started = True

	def _resume_latest(self, scope_ids: list[int]) -> bool:
		try:
			latest = get_latest_interleaved_session(self.scope_type, scope_ids)
		except Exception:
			latest = None
		if not latest:
			return False
		if latest["cursor"] >= len(latest["queue"]):
			return False
		self.session_id = latest["id"]
		self.seed = latest["seed"]
		self.queue = [dict(ref) for ref in latest["queue"]]
		self.cursor = latest["cursor"]
		self.stats = latest["stats"]
		return True

	def ensure_started(self) -> None:
		if not self._started:
			self.start_session()

	def _restart_new_session(self, on_refresh=None, on_status=None):
		self.start_session(section_filter=self._last_section_filter, force_new=True)
		self._current = None
		if on_status:
			on_status(f"Started a new mixed session with {len(self.queue)} item(s).")
		if on_refresh:
			on_refresh()

	def requeue_missed(self, on_refresh=None, on_status=None):
		missed = [dict(ref) for ref in (self.stats.get("missed") or []) if isinstance(ref, dict)]
		if not missed:
			if on_status:
				on_status("No missed items to re-queue.")
			return
		self.start_session(queue=missed)
		self._current = None
		if on_status:
			on_status(f"Re-queued {len(missed)} missed item(s).")
		if on_refresh:
			on_refresh()

	def drill_section(self, material_id: int, section_id: str, on_refresh=None, on_status=None):
		self.start_session(
			section_filter={int(material_id): {str(section_id)}},
			force_new=True,
		)
		self._current = None
		if on_status:
			on_status(f"Drilling one section with {len(self.queue)} item(s).")
		if on_refresh:
			on_refresh()

	# ── Live text resolution ─────────────────────────────────────────────
	def _resolve(self, ref: dict) -> dict | None:
		docs = self._documents()
		try:
			mid = int(ref.get("material_id"))
		except (TypeError, ValueError):
			return None
		doc = docs.get(mid)
		if doc is None:
			return None
		item_type = str(ref.get("item_type") or "")
		item_id = str(ref.get("item_id") or "")
		if item_type == "flashcard" and not item_id.startswith("hlcard-"):
			card = next((c for c in doc.cards if c.id == item_id), None)
			if card is None or not (card.front or "").strip() or not (card.back or "").strip():
				return None
			sec = next((s for s in doc.sections if s.id == card.section_id), None)
			heading = sec.heading if sec is not None else (card.section_id or "General")
			return {
				"material_id": mid,
				"document_title": doc.title,
				"section_id": sec.id if sec is not None else (card.section_id or ""),
				"section_heading": heading,
				"item_type": "flashcard",
				"item_id": item_id,
				"front": card.front,
				"back": card.back,
				"detail": "",
				"hint_note": "",
				"section": sec,
				"entry": None,
			}
		entry_id = item_id[len("hlcard-"):] if item_id.startswith("hlcard-") else item_id
		for sec in doc.sections:
			for entry in sec.entries:
				if entry.id != entry_id:
					continue
				line = entry_line(sec, entry)
				quote = (entry.quote or line).strip()
				if not quote:
					return None
				note = (entry.note or "").strip()
				if item_type == "cloze" and entry.is_full_line:
					front = "Recall this key line from memory."
					back = line.strip() or quote
					detail = ""
				elif item_type == "cloze" and entry_has_blank(entry, line):
					front = f"{line[:entry.start]}_____ {line[entry.end:]}".strip()
					back = line[entry.start:entry.end].strip() or quote
					detail = line.strip() if line.strip() != back else ""
				else:
					front = note or "Recall the key point from this line:"
					back = quote
					detail = ""
				return {
					"material_id": mid,
					"document_title": doc.title,
					"section_id": sec.id,
					"section_heading": sec.heading,
					"item_type": item_type if item_type == "cloze" else "flashcard",
					"item_id": item_id,
					"front": front,
					"back": back,
					"detail": detail,
					"hint_note": note,
					"section": sec,
					"entry": entry,
				}
		return None

	def _advance_to_live_item(self) -> dict | None:
		skipped = 0
		while self.cursor < len(self.queue):
			item = self._resolve(self.queue[self.cursor])
			if item is not None:
				return item
			self.cursor += 1
			skipped += 1
		if skipped:
			self._persist()
		return None

	# ── Rating ───────────────────────────────────────────────────────────
	def rate(self, rating_key: str, on_refresh=None, on_status=None):
		if self.cursor >= len(self.queue):
			return
		item = self._resolve(self.queue[self.cursor])
		if item is None:
			self.cursor += 1
			self.revealed = False
			self._current = None
			self._persist()
			if on_refresh:
				on_refresh()
			return
		mid = int(item["material_id"])
		item_id = item["item_id"]
		srs_map = self._srs_maps.setdefault(mid, {})
		prev = srs_map.get(item_id)
		updated = srs_engine.review_card_state(prev, rating_key)
		srs_map[item_id] = {
			"state": updated["state_dict"],
			"due_at": updated["due_at"],
			"mastery": updated["mastery"],
			"reps": updated["reps"],
			"lapses": updated["lapses"],
			"last_reviewed_at": updated["last_reviewed_at"],
		}
		if mid > 0:
			try:
				upsert_card_srs(
					mid,
					item_id,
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
		section_id = item["section_id"]
		key = f"{mid}:{section_id}"
		entry = self.stats.setdefault("sections", {}).setdefault(key, {
			"material_id": mid,
			"section_id": section_id,
			"hits": 0,
			"misses": 0,
		})
		missed = rating_key == "again"
		entry["misses" if missed else "hits"] = int(entry.get("misses" if missed else "hits", 0)) + 1
		if missed:
			self.stats.setdefault("missed", []).append(dict(self.queue[self.cursor]))
		self.cursor += 1
		self.revealed = False
		self._current = None
		self._persist()
		if on_status:
			label = srs_engine.RATING_LABELS.get(rating_key, rating_key)
			on_status(f"Rated {label} — next review in {updated['interval_label']}.")
		if on_refresh:
			on_refresh()

	def handle_key(self, event, on_refresh=None, on_status=None) -> bool:
		if not self._started or self._session_active_current() is None:
			return False
		key = str(getattr(event, "key", "") or "").lower()
		if key in {" ", "space", "enter"} and not self.revealed:
			self.revealed = True
			if on_refresh:
				on_refresh()
			return True
		if key == "h" and not self.revealed:
			self.show_hint = not self.show_hint
			if on_refresh:
				on_refresh()
			return True
		if self.revealed and key in {"1", "2", "3", "4"}:
			self.rate(_RATING_ORDER[int(key) - 1], on_refresh=on_refresh, on_status=on_status)
			return True
		return False

	def _session_active_current(self) -> dict | None:
		if self._current is not None:
			return self._current
		if self.cursor < len(self.queue):
			self._current = self._advance_to_live_item()
		return self._current

	# ── Labels ───────────────────────────────────────────────────────────
	def _section_label(self, material_id: int, section_id: str) -> tuple[str, str]:
		docs = self._documents()
		doc = docs.get(int(material_id))
		if doc is None:
			return f"Material {material_id}", section_id or "General"
		heading = next((s.heading for s in doc.sections if s.id == section_id), None)
		return doc.title, heading or "General"

	# ── Rendering ────────────────────────────────────────────────────────
	def build(
		self,
		paper_cfg: dict,
		font_size: int,
		narrow: bool,
		on_refresh=None,
		on_status=None,
		content_width: int = 1020,
		on_exit=None,
	) -> list[ft.Control]:
		on_refresh = on_refresh or (lambda: None)
		on_status = on_status or self.on_status or (lambda _message: None)
		paper_cfg = t.for_paper(paper_cfg)
		self.ensure_started()
		card_width = min(MIXED_CONTENT_WIDTH, max(280, content_width))
		controls: list[ft.Control] = [self._toolbar(card_width, on_refresh, on_status)]

		if not self.queue and self.stats_total() == 0:
			controls.append(self._empty_state(card_width, on_refresh))
			return controls

		groups = {group_key(ref) for ref in self.queue}
		if self.scope_type == "material" and len(groups) == 1 and self.stats_total() == 0:
			controls.append(self._single_section_notice(card_width, on_refresh, on_status))

		if self.cursor >= len(self.queue):
			controls.append(self._breakdown_card(card_width, on_refresh, on_status))
			return controls

		item = self._advance_to_live_item()
		if item is None:
			controls.append(self._breakdown_card(card_width, on_refresh, on_status))
			return controls
		self._current = item
		controls.extend(self._item_controls(
			item, paper_cfg, font_size, narrow, card_width, on_refresh, on_status,
			on_exit=on_exit,
		))
		return controls

	def stats_total(self) -> int:
		sections = (self.stats or {}).get("sections") or {}
		return sum(int(entry.get("hits", 0)) + int(entry.get("misses", 0)) for entry in sections.values())

	def _toolbar(self, card_width: int, on_refresh, on_status) -> ft.Container:
		def toggle_hint(event):
			self.show_hint = bool(event.control.value)
			on_refresh()

		total = len(self.queue)
		position = min(self.cursor + 1, total) if total else 0
		buttons: list[ft.Control] = [
			ft.Icon(ft.Icons.SHUFFLE, size=18, color=t.PRIMARY),
			ft.Text("Mixed Review", size=13, weight=ft.FontWeight.W_600, color=t.TEXT),
			t.pill(f"{position} / {total}", t.PRIMARY),
			ft.Switch(label="Show hint (H)", value=self.show_hint, on_change=toggle_hint),
		]
		if self.on_change_sections is not None:
			buttons.append(t.ghost_button("Sections\u2026", ft.Icons.CHECKLIST, lambda _: self.on_change_sections()))
		buttons.append(t.ghost_button("New session", ft.Icons.REPLAY, lambda _: self._restart_new_session(on_refresh, on_status)))
		return ft.Container(
			content=ft.Row(buttons, spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			padding=ft.Padding.symmetric(horizontal=14, vertical=10),
			bgcolor=t.PANEL,
			border_radius=12,
			border=ft.Border.all(1, t.LINE),
			width=card_width,
		)

	def _empty_state(self, card_width: int, on_refresh) -> ft.Control:
		actions: list[ft.Control] = []
		if self.on_switch_to_cards is not None:
			actions.append(t.primary_button("Use Flashcards", ft.Icons.STYLE_OUTLINED, lambda _: self.on_switch_to_cards()))
		if self.on_switch_to_cloze is not None:
			actions.append(t.secondary_button("Use Cloze", ft.Icons.PSYCHOLOGY_OUTLINED, lambda _: self.on_switch_to_cloze()))
		if self.on_pull_course is not None:
			actions.append(t.ghost_button("Pull in another reviewer", ft.Icons.LIBRARY_ADD_OUTLINED, lambda _: self.on_pull_course()))
		return t.empty_state(
			ft.Icons.SHUFFLE,
			"Nothing to mix yet",
			"Add highlights or flashcards to several sections, then start a mixed session.",
			action=ft.Row(actions, spacing=8, wrap=True, alignment=ft.MainAxisAlignment.CENTER) if actions else None,
		)

	def _single_section_notice(self, card_width: int, on_refresh, on_status) -> ft.Container:
		actions: list[ft.Control] = []
		if self.on_switch_to_cards is not None:
			actions.append(t.secondary_button("Use Flashcards", ft.Icons.STYLE_OUTLINED, lambda _: self.on_switch_to_cards()))
		if self.on_switch_to_cloze is not None:
			actions.append(t.secondary_button("Use Cloze", ft.Icons.PSYCHOLOGY_OUTLINED, lambda _: self.on_switch_to_cloze()))
		if self.on_pull_course is not None:
			actions.append(t.secondary_button("Pull in another reviewer", ft.Icons.LIBRARY_ADD_OUTLINED, lambda _: self.on_pull_course()))
		return ft.Container(
			content=ft.Column([
				ft.Row([
					ft.Icon(ft.Icons.INFO_OUTLINE, size=16, color=t.WARN),
					ft.Text(
						"This reviewer has study items in only one section. Mixing works best with two or more sections.",
						size=12,
						color=t.TEXT,
						expand=True,
					),
				], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				*( [ft.Row(actions, spacing=8, wrap=True)] if actions else [] ),
			], spacing=8),
			padding=12,
			border_radius=10,
			bgcolor=t.alpha(t.WARN, 0.12),
			border=ft.Border.all(1, t.alpha(t.WARN, 0.5)),
			width=card_width,
		)

	def _item_controls(
		self,
		item: dict,
		paper_cfg: dict,
		font_size: int,
		narrow: bool,
		card_width: int,
		on_refresh,
		on_status,
		on_exit=None,
	) -> list[ft.Control]:
		paper_cfg = t.for_paper(paper_cfg)
		warn_fg = paper_cfg["warn_fg"]
		success_fg = paper_cfg["success_fg"]
		mid = int(item["material_id"])
		rec = (self._srs_maps.get(mid) or {}).get(item["item_id"])
		m_label = srs_engine.mastery_label(rec)
		mastery_tone = {"New": "muted", "Learning": "warn", "Reviewing": "primary", "Mastered": "success"}
		total = len(self.queue)
		meta: list[ft.Control] = [
			StatusBadge("CLOZE" if item["item_type"] == "cloze" else "FLASHCARD", "primary", paper_cfg=paper_cfg),
			StatusBadge("BACK" if self.revealed else "FRONT", "success" if self.revealed else "muted", paper_cfg=paper_cfg),
			StatusBadge(m_label, mastery_tone.get(m_label, "muted"), paper_cfg=paper_cfg),
		]
		for tag in (item.get("item_tags") or [])[:2]:
			meta.append(StatusBadge(str(tag), "muted", paper_cfg=paper_cfg))
		face_children: list[ft.Control] = [
			ft.Row(meta, spacing=6, wrap=True, vertical_alignment=ft.CrossAxisAlignment.CENTER),
			ft.Divider(color=paper_cfg["border_subtle"], height=12),
		]
		if self.revealed:
			face_children.append(ft.Container(
				content=ft.Column([
					ft.Text(
						item["back"],
						size=19 if not narrow else 17,
						weight=ft.FontWeight.W_600,
						color=paper_cfg["text_primary"],
						text_align=ft.TextAlign.CENTER,
						selectable=True,
					),
					*(
						[ft.Text(item["detail"], size=13, color=paper_cfg["text_muted"], text_align=ft.TextAlign.CENTER, selectable=True)]
						if item.get("detail")
						else []
					),
				], horizontal_alignment=ft.CrossAxisAlignment.CENTER, alignment=ft.MainAxisAlignment.CENTER, spacing=10, scroll=ft.ScrollMode.AUTO),
				height=210,
				alignment=ft.Alignment(0, 0),
				padding=12,
			))
		else:
			front_children: list[ft.Control] = [
				ft.Text(
					item["front"],
					size=19 if not narrow else 17,
					weight=ft.FontWeight.W_600,
					color=paper_cfg["text_primary"],
					text_align=ft.TextAlign.CENTER,
					selectable=True,
				),
			]
			if self.show_hint:
				hint = f"Hint: {item['section_heading']}"
				if item.get("hint_note"):
					hint += f" · {item['hint_note']}"
				front_children.append(ft.Text(hint, size=12, color=warn_fg, italic=True, text_align=ft.TextAlign.CENTER))
			front_children.append(ft.Text("Tap card or press Space to reveal answer", size=12, color=paper_cfg["text_muted"]))
			face_children.append(ft.Container(
				content=ft.Column(front_children, horizontal_alignment=ft.CrossAxisAlignment.CENTER, alignment=ft.MainAxisAlignment.CENTER, spacing=14, scroll=ft.ScrollMode.AUTO),
				height=210,
				alignment=ft.Alignment(0, 0),
				padding=12,
			))
		face = ft.Container(
			content=ft.Column(face_children, spacing=8),
			padding=4,
			border_radius=12,
			ink=True,
			on_click=lambda _: (setattr(self, "revealed", True), on_refresh()) if not self.revealed else None,
		)
		face = sr(
			face,
			f"Mixed review item {self.cursor + 1} of {total}. "
			f"{'Answer' if self.revealed else 'Prompt'}: {item['back'] if self.revealed else item['front']}. "
			f"Activate to {'rate this item' if self.revealed else 'reveal the answer'}.",
			button=True,
		)

		stage: list[ft.Control] = [face]
		primary_action = None
		rating_btns: list[ft.Control] = []
		hints = [("Space", "reveal"), ("H", "hint"), ("1-4", "rate")]

		if not self.revealed:
			primary_action = t.primary_button(
				"Show Answer (Space)",
				ft.Icons.FLIP,
				lambda _: (setattr(self, "revealed", True), on_refresh()),
				paper_cfg=paper_cfg,
			)
		else:
			source_label = f"From {item['section_heading']}"
			if self.scope_type == "course":
				source_label = f"From {item['document_title']} · {item['section_heading']}"
			source_row: list[ft.Control] = [
				ft.Icon(ft.Icons.LABEL_OUTLINE, size=15, color=paper_cfg["text_muted"]),
				ft.Text(source_label, size=12, color=paper_cfg["text_muted"], expand=True),
			]
			if self.on_open_section is not None:
				source_row.append(t.ghost_button(
					"Jump to section",
					ft.Icons.OPEN_IN_NEW,
					lambda _, m=mid, s=item["section_id"]: self.on_open_section(m, s),
					paper_cfg=paper_cfg,
				))
			stage.append(ft.Container(
				content=ft.Row(source_row, spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				padding=ft.Padding.symmetric(horizontal=12, vertical=6),
				border_radius=10,
				bgcolor=paper_cfg["bg_elevated"],
				border=ft.Border.all(1, paper_cfg["border_subtle"]),
			))

			intervals = srs_engine.preview_intervals(rec)
			tones = {"again": "danger", "hard": "warn", "good": "success", "easy": "primary"}
			for idx, key in enumerate(_RATING_ORDER, start=1):
				tone = tones.get(key, "primary")
				col = paper_cfg[f"{tone}_fg"]
				rating_btns.append(sr(ft.Container(
					content=ft.Column([
						ft.Text(f"{srs_engine.RATING_LABELS[key]} ({idx})", size=13, weight=ft.FontWeight.W_700, color=col),
						ft.Text(intervals[key], size=11, color=paper_cfg["text_muted"]),
					], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=2),
					padding=ft.Padding.symmetric(horizontal=18, vertical=10),
					border_radius=12,
					bgcolor=paper_cfg[f"{tone}_bg"],
					border=ft.Border.all(1.5, col),
					ink=True,
					on_click=lambda _, rk=key: self.rate(rk, on_refresh=on_refresh, on_status=on_status),
				), label=f"Rate {srs_engine.RATING_LABELS[key]}. Next review in {intervals[key]}.", button=True))

		return [StudySessionShell(
			paper_cfg=paper_cfg,
			progress_value=self.cursor / max(1, total),
			counter=f"{self.cursor + 1} / {total}",
			scope=item["section_heading"] if self.revealed else None,
			on_exit=on_exit,
			exit_tooltip="Exit mixed review",
			stage=stage,
			primary_action=primary_action,
			rating_buttons=rating_btns,
			hints=hints,
			narrow=narrow,
			content_width=min(t.CONTENT_MAX_WIDTH, card_width),
		)]

	def _breakdown_card(self, card_width: int, on_refresh, on_status) -> ft.Container:
		stats_sections = (self.stats or {}).get("sections") or {}
		rows: list[dict] = []
		for entry in stats_sections.values():
			try:
				mid = int(entry.get("material_id"))
			except (TypeError, ValueError):
				continue
			section_id = str(entry.get("section_id") or "")
			hits = int(entry.get("hits", 0))
			misses = int(entry.get("misses", 0))
			answered = hits + misses
			if answered <= 0:
				continue
			doc_title, heading = self._section_label(mid, section_id)
			rows.append({
				"material_id": mid,
				"section_id": section_id,
				"document_title": doc_title,
				"heading": heading,
				"hits": hits,
				"misses": misses,
				"accuracy": hits / answered,
			})
		rows.sort(key=lambda row: (row["accuracy"], -row["misses"]))
		weakest = rows[0] if rows and rows[0]["misses"] > 0 else None
		total_rated = sum(self.session_ratings.values())
		missed_refs = self.stats.get("missed") or []

		breakdown_rows: list[ft.Control] = []
		for row in rows:
			flags: list[ft.Control] = []
			if weakest is not None and row is weakest:
				flags.append(t.pill("Weakest", t.DANGER))
			breakdown_rows.append(ft.Container(
				content=ft.Row([
					ft.Column([
						ft.Text(row["heading"], size=13, weight=ft.FontWeight.W_600, color=t.TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
						ft.Text(row["document_title"], size=11, color=t.MUTED, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS),
					], spacing=1, expand=True),
					*flags,
					t.pill(f"{round(row['accuracy'] * 100)}%", t.SUCCESS if row["accuracy"] >= 0.7 else t.WARN),
					ft.Text(f"{row['hits']} hit · {row['misses']} miss", size=11, color=t.MUTED),
				], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
				padding=10,
				border_radius=10,
				bgcolor=t.RAISED,
				border=ft.Border.all(1, t.LINE),
			))

		actions: list[ft.Control] = [
			t.primary_button(
				"Re-queue missed items",
				ft.Icons.REPLAY,
				lambda _: self.requeue_missed(on_refresh, on_status),
				disabled=not missed_refs,
			),
			t.secondary_button(
				"Drill weakest section",
				ft.Icons.TRACK_CHANGES,
				lambda _: self.drill_section(weakest["material_id"], weakest["section_id"], on_refresh, on_status),
				disabled=weakest is None,
			),
			t.ghost_button("New session", ft.Icons.ADD, lambda _: self._restart_new_session(on_refresh, on_status)),
		]
		return ft.Container(
			content=ft.Column([
				ft.Icon(ft.Icons.CHECK_CIRCLE_OUTLINE, size=48, color=t.SUCCESS),
				ft.Text("Mixed session complete!", size=22, weight=ft.FontWeight.W_700, color=t.TEXT),
				ft.Text(
					f"Reviewed {total_rated} item(s) — Again: {self.session_ratings['again']}, "
					f"Hard: {self.session_ratings['hard']}, Good: {self.session_ratings['good']}, "
					f"Easy: {self.session_ratings['easy']}."
					if total_rated > 0
					else "No items were answered in this session.",
					size=13,
					color=t.MUTED,
					text_align=ft.TextAlign.CENTER,
				),
				*( [ft.Column([sr_heading(ft.Text("Recall by section", size=13, weight=ft.FontWeight.W_700, color=t.TEXT), level=3), *breakdown_rows], spacing=6)] if breakdown_rows else [] ),
				ft.Row(actions, spacing=10, alignment=ft.MainAxisAlignment.CENTER, wrap=True),
			], horizontal_alignment=ft.CrossAxisAlignment.CENTER, spacing=12),
			padding=24,
			bgcolor=t.PANEL,
			border_radius=16,
			border=ft.Border.all(1, t.LINE),
			width=min(640, card_width),
		)


# ── Course-wide Mixed Review view ───────────────────────────────────────────
def load_course_documents(course_id: int, exclude_id: int | None = None) -> dict[int, ParsedDocument]:
	docs: dict[int, ParsedDocument] = {}
	try:
		rows = get_materials(int(course_id)) or []
	except Exception:
		return docs
	for row in rows:
		try:
			material_id = int(row[0])
			material_type = str(row[3] or "").strip().lower()
			file_path = str(row[4] or "").strip()
		except (IndexError, TypeError, ValueError):
			continue
		if material_type == "quiz" or not file_path or material_id == exclude_id:
			continue
		path = Path(file_path)
		reviewer = path.with_suffix(".revx") if path.suffix.lower() == ".pdf" else path
		target = reviewer if reviewer.exists() else (path if path.exists() else None)
		if target is None:
			continue
		try:
			doc = parse_document(str(target))
			doc.sync_annotations()
		except Exception:
			continue
		docs[material_id] = doc
	return docs


def build_course_mixed_view(
	page: ft.Page,
	course_id: int,
	course_name: str,
	on_close=None,
	on_open_section=None,
) -> ft.Control:
	docs = load_course_documents(int(course_id))
	narrow = [(page.width or 1000) < 760]
	paper_theme_key = [t.reader_theme()]
	font_size = [15]
	notice = ft.Text("", color=t.MUTED, size=13, expand=True)
	content_host = ft.Column(
		spacing=12,
		expand=True,
		scroll=ft.ScrollMode.AUTO,
		horizontal_alignment=ft.CrossAxisAlignment.CENTER,
	)
	controller = InterleavedController(
		lambda: docs,
		scope_type="course",
		scope_ids=[int(course_id)],
		on_status=lambda message: (setattr(notice, "value", message), _safe_update(page)),
		on_open_section=on_open_section,
	)
	controller.start_session()

	def refresh():
		paper_cfg = t.PAPER_THEMES[paper_theme_key[0]]
		content_width = max(280, int((page.width or 1000) - (48 if narrow[0] else 96)))
		content_host.controls = controller.build(
			paper_cfg,
			font_size[0],
			narrow[0],
			on_refresh=refresh,
			on_status=lambda message: (setattr(notice, "value", message), _safe_update(page)),
			content_width=content_width,
			on_exit=on_close,
		)
		_safe_update(page)

	def cycle_paper(_=None):
		order = list(t.READER_THEMES)
		if paper_theme_key[0] not in order:
			order.append(paper_theme_key[0])
		paper_theme_key[0] = order[(order.index(paper_theme_key[0]) + 1) % len(order)]
		t.set_reader_theme(paper_theme_key[0])
		refresh()

	header = ft.Container(
		content=ft.Row([
			*( [t.icon_button(ft.Icons.ARROW_BACK, "Back to library", lambda _: on_close(), color=t.TEXT)] if on_close else [] ),
			ft.Icon(ft.Icons.SHUFFLE, size=18, color=t.PRIMARY),
			sr_heading(ft.Text(f"Mixed Review — {course_name}", size=16, weight=ft.FontWeight.W_700, color=t.TEXT, max_lines=1, overflow=ft.TextOverflow.ELLIPSIS, expand=True), level=1),
			t.ghost_button(t.PAPER_THEMES[paper_theme_key[0]]["label"], ft.Icons.PALETTE_OUTLINED, cycle_paper),
		], spacing=8, vertical_alignment=ft.CrossAxisAlignment.CENTER),
		padding=ft.Padding.symmetric(horizontal=12, vertical=8),
		bgcolor=t.PANEL,
		border_radius=12,
		border=ft.Border.all(1, t.LINE),
	)
	status_bar = ft.Container(
		content=sr(ft.Row([ft.Icon(ft.Icons.INFO_OUTLINE, size=15, color=t.MUTED), notice], spacing=8), "Status message", live_region=True),
		padding=ft.Padding.symmetric(horizontal=12, vertical=8),
		bgcolor=t.PANEL,
		border_radius=10,
		border=ft.Border.all(1, t.LINE),
	)
	refresh()
	return ft.Column([header, content_host, status_bar], expand=True, spacing=10, horizontal_alignment=ft.CrossAxisAlignment.STRETCH)


def _safe_update(page: ft.Page):
	try:
		page.update()
	except Exception:
		pass
