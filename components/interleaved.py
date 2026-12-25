"""Pure helpers for mixed-review (interleaved) sessions.

Candidates and queue entries are references only:
{"material_id", "section_id", "item_type", "item_id"}.
Text is looked up live from the documents at render time.
"""
from datetime import datetime
import random
from typing import Any

from components import srs_engine

DEFAULT_NEW_LIMIT = 20
TIER_ORDER = ("due", "weak", "new")
WEAK_SECTION_THRESHOLD = 0.7
_REF_KEYS = ("material_id", "section_id", "item_type", "item_id")


def card_srs_id_for_entry(entry_id: str) -> str:
	"""SRS key shared by highlight flashcards, cloze blanks, and mixed items."""
	return f"hlcard-{entry_id}"


def group_key(ref: dict[str, Any]) -> str:
	return f"{ref.get('material_id')}|{ref.get('section_id') or ''}"


def ref_only(candidate: dict[str, Any]) -> dict[str, Any]:
	return {key: candidate.get(key, "") for key in _REF_KEYS}


def _due_timestamp(record: dict[str, Any] | None) -> float:
	raw = str((record or {}).get("due_at") or "").strip()
	if not raw:
		return 0.0
	text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
	try:
		parsed = datetime.fromisoformat(text)
	except ValueError:
		return 0.0
	if parsed.tzinfo is None:
		parsed = parsed.replace(tzinfo=srs_engine.timezone.utc)
	return parsed.timestamp()


def _entry_inline_text(section, entry) -> str:
	id_to_text = dict(zip(section.line_ids, section.content))
	line = id_to_text.get(entry.line_id, "")
	return line


def _entry_is_cloze(section, entry) -> bool:
	if entry.is_full_line:
		return True
	line = _entry_inline_text(section, entry)
	if entry.start is None or entry.end is None:
		return False
	return 0 <= entry.start < entry.end <= len(line)


def collect_candidates(
	documents: dict[int, Any],
	srs_by_material: dict[int, dict[str, dict[str, Any]]] | None = None,
	weakness_by_material: dict[int, dict[str, float]] | None = None,
	section_filter: dict[int, set[str]] | None = None,
	now: datetime | None = None,
) -> list[dict[str, Any]]:
	"""Build candidate references with priority tiers from loaded documents."""
	srs_by_material = srs_by_material or {}
	weakness_by_material = weakness_by_material or {}
	ref_now = now or srs_engine.utc_now()
	candidates: list[dict[str, Any]] = []

	def add(material_id: int, section_id: str, item_type: str, item_id: str):
		srs_map = srs_by_material.get(material_id) or {}
		record = srs_map.get(item_id)
		weakness = float((weakness_by_material.get(material_id) or {}).get(section_id, 1.0))
		mastery = srs_engine.mastery_label(record)
		tier = "new"
		sort_key = 0.0
		if record and mastery != "New":
			if srs_engine.is_due(record, ref_now):
				tier = "due"
				sort_key = _due_timestamp(record)
			elif int(record.get("lapses") or 0) > 0 or weakness < WEAK_SECTION_THRESHOLD:
				tier = "weak"
				sort_key = -float(int(record.get("lapses") or 0))
			else:
				return
		candidates.append({
			"material_id": material_id,
			"section_id": section_id,
			"item_type": item_type,
			"item_id": item_id,
			"tier": tier,
			"sort_key": sort_key,
			"weakness": weakness,
		})

	for raw_mid, doc in (documents or {}).items():
		try:
			material_id = int(raw_mid)
		except (TypeError, ValueError):
			continue
		if doc is None:
			continue
		allowed = (section_filter or {}).get(material_id) if section_filter is not None else None
		for card in getattr(doc, "cards", []) or []:
			if not (card.front or "").strip() or not (card.back or "").strip():
				continue
			section_id = card.section_id or ""
			if allowed is not None and section_id not in allowed:
				continue
			add(material_id, section_id, "flashcard", card.id)
		for section in getattr(doc, "sections", []) or []:
			if allowed is not None and section.id not in allowed:
				continue
			try:
				section.ensure_line_ids()
			except Exception:
				pass
			for entry in section.entries:
				line = _entry_inline_text(section, entry)
				quote = (entry.quote or line).strip()
				if not quote:
					continue
				item_type = "cloze" if _entry_is_cloze(section, entry) else "flashcard"
				add(material_id, section.id, item_type, card_srs_id_for_entry(entry.id))
	return candidates


def build_interleaved_queue(
	candidates: list[dict[str, Any]],
	seed: int = 0,
	new_limit: int | None = DEFAULT_NEW_LIMIT,
) -> list[dict[str, Any]]:
	"""De-clump candidates by material+section and keep tier priority."""
	rng = random.Random(int(seed))
	by_tier: dict[str, list[dict[str, Any]]] = {tier: [] for tier in TIER_ORDER}
	for candidate in candidates or []:
		tier = str(candidate.get("tier") or "new")
		if tier not in by_tier:
			tier = "new"
		by_tier[tier].append(candidate)

	new_items = list(by_tier["new"])
	rng.shuffle(new_items)
	new_items.sort(key=lambda item: float(item.get("weakness", 1.0)))
	if new_limit is not None:
		new_items = new_items[:max(0, int(new_limit))]
	by_tier["new"] = new_items

	result: list[dict[str, Any]] = []
	last_key: str | None = None
	for tier in TIER_ORDER:
		groups: dict[str, list[dict[str, Any]]] = {}
		order: list[str] = []
		for candidate in by_tier[tier]:
			key = group_key(candidate)
			if key not in groups:
				groups[key] = []
				order.append(key)
			groups[key].append(candidate)
		for key in order:
			rng.shuffle(groups[key])
			groups[key].sort(key=lambda item: float(item.get("sort_key") or 0.0))
		rng.shuffle(order)
		while True:
			available = [key for key in order if groups[key]]
			if not available:
				break
			choices = [key for key in available if key != last_key] or available
			key = max(
				choices,
				key=lambda group: (len(groups[group]), -float(groups[group][0].get("sort_key") or 0.0)),
			)
			result.append(ref_only(groups[key].pop(0)))
			last_key = key
	return result
