from datetime import datetime, timedelta, timezone
from enum import Enum
import logging
import random
from typing import Any

logger = logging.getLogger(__name__)

RATING_KEYS = ("again", "hard", "good", "easy")
RATING_LABELS = {
	"again": "Again",
	"hard": "Hard",
	"good": "Good",
	"easy": "Easy",
}

_FALLBACK_MULT = {
	"again": 0.5,
	"hard": 1.2,
	"good": 2.2,
	"easy": 3.2,
}


def utc_now() -> datetime:
	return datetime.now(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
	if not value:
		return None
	text = str(value).strip()
	if not text:
		return None
	if text.endswith("Z"):
		text = text[:-1] + "+00:00"
	try:
		dt = datetime.fromisoformat(text)
	except ValueError:
		return None
	if dt.tzinfo is None:
		dt = dt.replace(tzinfo=timezone.utc)
	return dt.astimezone(timezone.utc)


def _json_safe(value: Any) -> Any:
	if isinstance(value, datetime):
		dt = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
		return dt.astimezone(timezone.utc).isoformat()
	if isinstance(value, Enum):
		return value.value
	if isinstance(value, dict):
		return {str(k): _json_safe(v) for k, v in value.items()}
	if isinstance(value, (list, tuple)):
		return [_json_safe(item) for item in value]
	return value


def _load_fsrs_backend() -> tuple[str, Any]:
	"""Detect installed fsrs API shape ('modern', 'legacy', or 'fallback')."""
	try:
		import fsrs
	except ImportError:
		return "fallback", None

	if hasattr(fsrs, "Scheduler") and hasattr(fsrs, "Card") and hasattr(fsrs, "Rating"):
		return "modern", fsrs
	if hasattr(fsrs, "FSRS") and hasattr(fsrs, "Card") and hasattr(fsrs, "Rating"):
		return "legacy", fsrs
	return "fallback", None


def backend_name() -> str:
	kind, _ = _load_fsrs_backend()
	return "fsrs" if kind in {"modern", "legacy"} else "builtin"


def format_interval(delta_seconds: float) -> str:
	total_seconds = max(0.0, float(delta_seconds))
	if total_seconds < 60:
		return f"{max(1, round(total_seconds))}s"

	minutes = round(total_seconds / 60)
	if minutes < 60:
		return f"{minutes}m"

	hours = round(total_seconds / 3600)
	if hours < 24:
		return f"{hours}h"

	days = round(total_seconds / 86400)
	if days < 30:
		return f"{days}d"

	months = round(days / 30)
	if months < 12:
		return f"{months}mo"

	years = round(days / 365)
	return f"{max(1, years)}y"


def _safe_int(obj: Any, attr: str, default: int = 0) -> int:
	value = obj.get(attr) if isinstance(obj, dict) else getattr(obj, attr, None)
	if value is None:
		return default
	try:
		return int(value)
	except (TypeError, ValueError):
		return default


def _safe_float(obj: Any, attr: str, default: float = 0.0) -> float:
	value = obj.get(attr) if isinstance(obj, dict) else getattr(obj, attr, None)
	if value is None:
		return default
	try:
		return float(value)
	except (TypeError, ValueError):
		return default


def _compute_mastery(reps: int, stability: float, interval_days: float, is_learning: bool) -> str:
	if reps <= 0:
		return "New"
	if is_learning or (stability < 3.0 and interval_days < 3.0):
		return "Learning"
	if stability >= 21.0 or interval_days >= 21.0:
		return "Mastered"
	return "Reviewing"


def _review_fallback(record: dict | None, rating_key: str, now: datetime) -> dict:
	state = dict((record or {}).get("state") or {})
	reps = _safe_int(record or {}, "reps", 0)
	lapses = _safe_int(record or {}, "lapses", 0)
	prev_interval = _safe_float(state, "interval_days", 0.0)
	ease = _safe_float(state, "ease", 2.5)

	if rating_key == "again":
		lapses += 1
		reps += 1
		ease = max(1.3, ease - 0.2)
		delta = timedelta(minutes=1)
		interval_days = delta.total_seconds() / 86400.0
		is_learning = True
	elif reps == 0:
		reps = 1
		minutes_map = {"hard": 5, "good": 10, "easy": 4 * 1440}
		delta = timedelta(minutes=minutes_map.get(rating_key, 10))
		interval_days = delta.total_seconds() / 86400.0
		is_learning = rating_key != "easy"
	else:
		reps += 1
		if rating_key == "hard":
			ease = max(1.3, ease - 0.15)
		elif rating_key == "easy":
			ease = min(3.5, ease + 0.15)
		base = max(1.0, prev_interval)
		mult = _FALLBACK_MULT.get(rating_key, 2.0) * (ease / 2.5)
		interval_days = max(1.0, min(3650.0, base * mult))
		delta = timedelta(days=interval_days)
		is_learning = False

	due_dt = now + delta
	mastery = _compute_mastery(reps, interval_days, interval_days, is_learning)
	return {
		"state_dict": {
			"_backend": "fallback",
			"interval_days": round(interval_days, 5),
			"ease": round(ease, 3),
			"is_learning": is_learning,
		},
		"due_at": due_dt.isoformat(),
		"mastery": mastery,
		"reps": reps,
		"lapses": lapses,
		"last_reviewed_at": now.isoformat(),
		"interval_label": format_interval(delta.total_seconds()),
	}


def _reconstruct_fsrs_card(fsrs_mod, raw_state: dict) -> tuple[Any, bool]:
	cleaned = {k: v for k, v in raw_state.items() if not str(k).startswith("_")}
	if not cleaned:
		return fsrs_mod.Card(), False
	try:
		if hasattr(fsrs_mod.Card, "from_dict"):
			card = fsrs_mod.Card.from_dict(cleaned)
			if card is not None:
				return card, True
	except Exception:
		logger.debug("Could not restore FSRS card state; will fall back", exc_info=True)
	return fsrs_mod.Card(), False


def _extract_due_datetime(card_obj, fallback_now: datetime) -> datetime:
	raw_due = getattr(card_obj, "due", None)
	if isinstance(raw_due, datetime):
		dt = raw_due if raw_due.tzinfo else raw_due.replace(tzinfo=timezone.utc)
		return dt.astimezone(timezone.utc)
	parsed = _parse_iso(str(raw_due)) if raw_due else None
	return parsed or fallback_now


def _is_learning_state(fsrs_mod, card_obj) -> bool:
	state_enum = getattr(fsrs_mod, "State", None)
	card_state = getattr(card_obj, "state", None)
	if state_enum is None or card_state is None:
		return False
	learning_vals = set()
	for name in ("Learning", "Relearning", "New"):
		val = getattr(state_enum, name, None)
		if val is not None:
			learning_vals.add(val)
			if isinstance(val, Enum):
				learning_vals.add(val.value)
	check = card_state.value if isinstance(card_state, Enum) else card_state
	return check in learning_vals or card_state in learning_vals


def review_card_state(record: dict | None, rating_key: str, now: datetime | None = None) -> dict:
	"""Apply a rating ('again'|'hard'|'good'|'easy') and return a DB-ready SRS record."""
	normalized_key = (rating_key or "").strip().lower()
	key = normalized_key if normalized_key in RATING_KEYS else "good"
	ref_now = now or utc_now()
	if ref_now.tzinfo is None:
		ref_now = ref_now.replace(tzinfo=timezone.utc)

	backend, fsrs_mod = _load_fsrs_backend()
	raw_state = (record or {}).get("state") or {}
	if not isinstance(raw_state, dict):
		raw_state = {}
	if backend == "fallback":
		return _review_fallback(record, key, ref_now)

	rating_enum = getattr(fsrs_mod.Rating, RATING_LABELS[key])
	prev_reps = _safe_int(record or {}, "reps", 0)
	prev_lapses = _safe_int(record or {}, "lapses", 0)
	used_fallback_before = raw_state.get("_backend") == "fallback"

	try:
		card, restored = _reconstruct_fsrs_card(fsrs_mod, raw_state)
		if used_fallback_before and not restored:
			# Keep the fallback history instead of zeroing counters.
			return _review_fallback(record, key, ref_now)
		if backend == "modern":
			scheduler = fsrs_mod.Scheduler()
			try:
				new_card, _ = scheduler.review_card(card, rating_enum, review_datetime=ref_now)
			except TypeError:
				try:
					new_card, _ = scheduler.review_card(card, rating_enum, ref_now)
				except TypeError:
					new_card, _ = scheduler.review_card(card, rating_enum)
		else:
			scheduler = fsrs_mod.FSRS()
			scheduled = scheduler.repeat(card, ref_now)
			new_card = scheduled[rating_enum].card

		if hasattr(new_card, "to_dict"):
			state_dict = _json_safe(new_card.to_dict())
		else:
			state_dict = _json_safe(vars(new_card))
		state_dict["_backend"] = f"fsrs-{backend}"

		due_dt = _extract_due_datetime(new_card, ref_now)
		delta_secs = (due_dt - ref_now).total_seconds()
		interval_days = max(0.0, delta_secs / 86400.0)
		stability = _safe_float(new_card, "stability", 0.0)
		reps = _safe_int(new_card, "reps", prev_reps + 1)
		lapses = _safe_int(new_card, "lapses", prev_lapses + (1 if key == "again" else 0))
		is_learning = _is_learning_state(fsrs_mod, new_card)

		# Guard against fsrs v6 cards that omit reps/lapses attributes
		if not hasattr(new_card, "reps"):
			reps = prev_reps + 1
		if not hasattr(new_card, "lapses"):
			lapses = prev_lapses + (1 if key == "again" else 0)

		mastery = _compute_mastery(reps, stability, interval_days, is_learning)
		return {
			"state_dict": state_dict,
			"due_at": due_dt.isoformat(),
			"mastery": mastery,
			"reps": reps,
			"lapses": lapses,
			"last_reviewed_at": ref_now.isoformat(),
			"interval_label": format_interval(delta_secs),
		}
	except Exception:
		logger.exception("FSRS review failed; using fallback scheduler")
		return _review_fallback(record, key, ref_now)


def preview_intervals(record: dict | None, now: datetime | None = None) -> dict[str, str]:
	ref_now = now or utc_now()
	return {
		key: review_card_state(record, key, ref_now)["interval_label"]
		for key in RATING_KEYS
	}


def is_due(record: dict | None, now: datetime | None = None) -> bool:
	if not record or not record.get("due_at"):
		return True
	due_dt = _parse_iso(record.get("due_at"))
	if due_dt is None:
		return True
	ref_now = now or utc_now()
	return due_dt <= ref_now


def mastery_label(record: dict | None) -> str:
	if not record:
		return "New"
	return str(record.get("mastery") or "New")


def summarize_deck(cards: list[Any], srs_map: dict[str, dict], now: datetime | None = None) -> dict[str, int]:
	ref_now = now or utc_now()
	counts = {
		"total": len(cards),
		"due": 0,
		"new": 0,
		"learning": 0,
		"reviewing": 0,
		"mastered": 0,
	}
	for card in cards:
		rec = srs_map.get(card.id)
		if is_due(rec, ref_now):
			counts["due"] += 1
		label = mastery_label(rec).lower()
		if label in counts:
			counts[label] += 1
		else:
			counts["new"] += 1
	return counts


def interleave_sections(cards: list[Any]) -> list[Any]:
	"""Shuffle each section, then deal cards across sections without repeats."""
	groups: dict[str, list[Any]] = {}
	order: list[str] = []
	for card in cards:
		key = str(getattr(card, "section_id", "") or "")
		if key not in groups:
			groups[key] = []
			order.append(key)
		groups[key].append(card)
	for key in order:
		random.shuffle(groups[key])
	random.shuffle(order)
	result: list[Any] = []
	last_key: str | None = None
	while True:
		available = [key for key in order if groups[key]]
		if not available:
			return result
		choices = [key for key in available if key != last_key] or available
		key = max(choices, key=lambda group_key: len(groups[group_key]))
		result.append(groups[key].pop(0))
		last_key = key


def build_study_queue(
	cards: list[Any],
	srs_map: dict[str, dict],
	cram_all: bool = False,
	interleave: bool = False,
	now: datetime | None = None,
	cross_section: bool = False,
) -> list[Any]:
	ref_now = now or utc_now()
	if cram_all:
		queue = list(cards)
		if interleave:
			random.shuffle(queue)
	else:
		review_due: list[Any] = []
		new_cards: list[Any] = []
		for card in cards:
			rec = srs_map.get(card.id)
			if not rec or mastery_label(rec) == "New":
				new_cards.append(card)
			elif is_due(rec, ref_now):
				review_due.append(card)

		if interleave:
			random.shuffle(review_due)
			random.shuffle(new_cards)
		else:
			review_due.sort(key=lambda c: _parse_iso((srs_map.get(c.id) or {}).get("due_at")) or ref_now)

		queue = review_due + new_cards

	if cross_section:
		return interleave_sections(queue)
	return queue