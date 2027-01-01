from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
from typing import Any

DB_PATH = Path(__file__).parent / "local_reviewer.db"
SCHEMA_VERSION = 1
_UNSET: Any = object()


def _utc_now_iso() -> str:
	return datetime.now(timezone.utc).isoformat()


@contextmanager
def _get_connection():
	conn = sqlite3.connect(DB_PATH)
	conn.row_factory = sqlite3.Row
	conn.execute("PRAGMA foreign_keys = ON")
	try:
		yield conn
		conn.commit()
	except Exception:
		conn.rollback()
		raise
	finally:
		conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
	existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
	if column not in existing:
		conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def initialize_database() -> None:
	"""Create tables and migrate missing columns on existing local_reviewer.db files."""
	with _get_connection() as conn:
		conn.execute("""
			CREATE TABLE IF NOT EXISTS courses (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				course_name TEXT NOT NULL,
				created_at TEXT DEFAULT CURRENT_TIMESTAMP
			)
		""")

		conn.execute("""
			CREATE TABLE IF NOT EXISTS materials (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				course_id INTEGER,
				title TEXT NOT NULL,
				material_type TEXT NOT NULL,
				file_path TEXT NOT NULL,
				last_opened_at TEXT,
				last_page INTEGER DEFAULT 1,
				last_mode TEXT DEFAULT '',
				last_section_id TEXT,
				FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE
			)
		""")

		conn.execute("""
			CREATE TABLE IF NOT EXISTS card_srs_state (
				material_id INTEGER NOT NULL,
				card_id TEXT NOT NULL,
				state_json TEXT NOT NULL,
				due_at TEXT,
				mastery TEXT DEFAULT 'New',
				reps INTEGER DEFAULT 0,
				lapses INTEGER DEFAULT 0,
				last_reviewed_at TEXT,
				PRIMARY KEY (material_id, card_id),
				FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE
			)
		""")

		conn.execute("""
			CREATE TABLE IF NOT EXISTS study_sessions (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				material_id INTEGER,
				mode TEXT DEFAULT '',
				preset_name TEXT DEFAULT '',
				focus_minutes INTEGER DEFAULT 0,
				break_minutes INTEGER DEFAULT 0,
				completed_at TEXT NOT NULL,
				FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE SET NULL
			)
		""")

		# Safe migrations for pre-existing tables (avoid non-constant defaults in ALTER TABLE)
		_ensure_column(conn, "courses", "created_at", "TEXT")
		_ensure_column(conn, "materials", "last_opened_at", "TEXT")
		_ensure_column(conn, "materials", "last_page", "INTEGER DEFAULT 1")
		_ensure_column(conn, "materials", "last_mode", "TEXT DEFAULT ''")
		_ensure_column(conn, "materials", "last_section_id", "TEXT")
		_ensure_column(conn, "card_srs_state", "state_json", "TEXT DEFAULT '{}'")
		_ensure_column(conn, "card_srs_state", "due_at", "TEXT")
		_ensure_column(conn, "card_srs_state", "mastery", "TEXT DEFAULT 'New'")
		_ensure_column(conn, "card_srs_state", "reps", "INTEGER DEFAULT 0")
		_ensure_column(conn, "card_srs_state", "lapses", "INTEGER DEFAULT 0")
		_ensure_column(conn, "card_srs_state", "last_reviewed_at", "TEXT")
		_ensure_column(conn, "study_sessions", "preset_name", "TEXT DEFAULT ''")
		_ensure_column(conn, "study_sessions", "focus_minutes", "INTEGER DEFAULT 0")
		_ensure_column(conn, "study_sessions", "break_minutes", "INTEGER DEFAULT 0")
		_sess_cols = {row["name"] for row in conn.execute("PRAGMA table_info(study_sessions)").fetchall()}
		if "duration_minutes" in _sess_cols:
			conn.execute(
				"UPDATE study_sessions SET focus_minutes = duration_minutes "
				"WHERE (focus_minutes IS NULL OR focus_minutes = 0) "
				"AND duration_minutes IS NOT NULL AND duration_minutes > 0"
			)
		_card_cols = {row["name"] for row in conn.execute("PRAGMA table_info(card_srs_state)").fetchall()}
		if "state_label" in _card_cols:
			conn.execute(
				"UPDATE card_srs_state SET mastery = state_label "
				"WHERE (mastery IS NULL OR mastery = '' OR mastery = 'New') "
				"AND state_label IS NOT NULL AND state_label != ''"
			)

		conn.execute("CREATE INDEX IF NOT EXISTS idx_materials_course_id ON materials(course_id)")
		conn.execute("CREATE INDEX IF NOT EXISTS idx_materials_type ON materials(material_type)")
		conn.execute("CREATE INDEX IF NOT EXISTS idx_card_srs_due ON card_srs_state(material_id, due_at)")
		conn.execute("CREATE INDEX IF NOT EXISTS idx_study_sessions_completed ON study_sessions(completed_at)")
		conn.execute("""
			CREATE TABLE IF NOT EXISTS blurt_attempts (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				material_id INTEGER NOT NULL,
				section_id TEXT NOT NULL,
				blurt_text TEXT NOT NULL,
				input_mode TEXT DEFAULT 'typed',
				missing_terms_json TEXT DEFAULT '[]',
				matched_count INTEGER DEFAULT 0,
				missing_count INTEGER DEFAULT 0,
				created_at TEXT NOT NULL,
				FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE
			)
		""")
		conn.execute(
			"CREATE INDEX IF NOT EXISTS idx_blurt_material_section "
			"ON blurt_attempts(material_id, section_id, created_at)"
		)
		conn.execute("""
			CREATE TABLE IF NOT EXISTS sq3r_state (
				material_id INTEGER NOT NULL,
				section_id TEXT NOT NULL,
				step_status TEXT NOT NULL DEFAULT '{}',
				survey_notes TEXT NOT NULL DEFAULT '',
				questions_json TEXT NOT NULL DEFAULT '[]',
				recite_text TEXT NOT NULL DEFAULT '',
				last_score TEXT NOT NULL DEFAULT '{}',
				updated_at TEXT NOT NULL,
				PRIMARY KEY (material_id, section_id),
				FOREIGN KEY (material_id) REFERENCES materials(id) ON DELETE CASCADE
			)
		""")
		conn.execute("""
			CREATE TABLE IF NOT EXISTS interleaved_sessions (
				id INTEGER PRIMARY KEY AUTOINCREMENT,
				scope_type TEXT NOT NULL,
				scope_ids_json TEXT NOT NULL DEFAULT '[]',
				seed INTEGER NOT NULL DEFAULT 0,
				queue_json TEXT NOT NULL DEFAULT '[]',
				cursor INTEGER NOT NULL DEFAULT 0,
				stats_json TEXT NOT NULL DEFAULT '{}',
				updated_at TEXT NOT NULL
			)
		""")
		conn.execute("""
			CREATE TABLE IF NOT EXISTS app_settings (
				key TEXT PRIMARY KEY,
				value TEXT NOT NULL,
				updated_at TEXT
			)
		""")
		conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


# Alias kept for any script or test still calling init_db()
init_db = initialize_database


# ── App settings ───────────────────────────────────────────────────────────
def get_setting(key: str, default: str = "") -> str:
	try:
		with _get_connection() as conn:
			row = conn.execute(
				"SELECT value FROM app_settings WHERE key = ?", (str(key),)
			).fetchone()
	except sqlite3.Error:
		return default
	if row is None:
		return default
	return str(row["value"])


def set_setting(key: str, value: str) -> None:
	with _get_connection() as conn:
		conn.execute(
			"""
			INSERT INTO app_settings (key, value, updated_at)
			VALUES (?, ?, ?)
			ON CONFLICT(key) DO UPDATE SET
				value = excluded.value,
				updated_at = excluded.updated_at
			""",
			((str(key), str(value), _utc_now_iso())),
		)


# ── Courses ────────────────────────────────────────────────────────────────
def add_course(course_name: str) -> int:
	clean_name = (course_name or "").strip()
	if not clean_name:
		raise ValueError("Course name cannot be empty.")
	with _get_connection() as conn:
		cursor = conn.execute(
			"INSERT INTO courses (course_name) VALUES (?)",
			(clean_name,),
		)
		return int(cursor.lastrowid)


def get_courses() -> list[tuple]:
	with _get_connection() as conn:
		rows = conn.execute(
			"SELECT id, course_name, created_at FROM courses ORDER BY course_name COLLATE NOCASE ASC"
		).fetchall()
	return [tuple(row) for row in rows]


def rename_course(course_id: int, new_name: str) -> bool:
	clean_name = (new_name or "").strip()
	if not clean_name:
		raise ValueError("Course name cannot be empty.")
	with _get_connection() as conn:
		cursor = conn.execute(
			"UPDATE courses SET course_name = ? WHERE id = ?",
			(clean_name, int(course_id)),
		)
		return cursor.rowcount > 0


def delete_course(course_id: int) -> bool:
	with _get_connection() as conn:
		cursor = conn.execute("DELETE FROM courses WHERE id = ?", (int(course_id),))
		return cursor.rowcount > 0


# ── Materials ──────────────────────────────────────────────────────────────
_MATERIAL_COLS = (
	"id, course_id, title, material_type, file_path, "
	"last_opened_at, last_page, last_mode, last_section_id"
)


def add_material(
	course_id: int | None,
	title: str,
	material_type: str,
	file_path: str,
) -> int:
	clean_title = (title or "").strip() or "Untitled"
	clean_type = (material_type or "").strip().lower() or "reviewer"
	clean_path = str(file_path or "").strip()
	with _get_connection() as conn:
		cursor = conn.execute(
			"""
			INSERT INTO materials (course_id, title, material_type, file_path)
			VALUES (?, ?, ?, ?)
			""",
			(course_id, clean_title, clean_type, clean_path),
		)
		return int(cursor.lastrowid)


def get_materials(course_id: int | None = None, order_by_recent: bool = False) -> list[tuple]:
	order_sql = "COALESCE(last_opened_at, '') DESC, id DESC" if order_by_recent else "id DESC"
	with _get_connection() as conn:
		if course_id is None:
			rows = conn.execute(f"SELECT {_MATERIAL_COLS} FROM materials ORDER BY {order_sql}").fetchall()
		else:
			rows = conn.execute(
				f"SELECT {_MATERIAL_COLS} FROM materials WHERE course_id = ? ORDER BY {order_sql}",
				(int(course_id),),
			).fetchall()
	return [tuple(row) for row in rows]


def get_material(material_id: int) -> tuple | None:
	with _get_connection() as conn:
		row = conn.execute(
			f"SELECT {_MATERIAL_COLS} FROM materials WHERE id = ?",
			(int(material_id),),
		).fetchone()
	return tuple(row) if row else None


def get_material_counts_by_course() -> dict[int, int]:
	"""Return a mapping of course_id -> number of materials in that course."""
	with _get_connection() as conn:
		rows = conn.execute(
			"""
			SELECT course_id, COUNT(*) AS material_count
			FROM materials
			WHERE course_id IS NOT NULL
			GROUP BY course_id
			"""
		).fetchall()
	return {int(row["course_id"]): int(row["material_count"]) for row in rows}


def get_quizzes(course_id: int | None = None) -> list[tuple]:
	with _get_connection() as conn:
		if course_id is None:
			rows = conn.execute(
				f"SELECT {_MATERIAL_COLS} FROM materials WHERE LOWER(material_type) = 'quiz' ORDER BY id DESC"
			).fetchall()
		else:
			rows = conn.execute(
				f"""
				SELECT {_MATERIAL_COLS} FROM materials
				WHERE LOWER(material_type) = 'quiz' AND course_id = ?
				ORDER BY id DESC
				""",
				(int(course_id),),
			).fetchall()
	return [tuple(row) for row in rows]


def update_material(
	material_id: int,
	title: str | None = None,
	course_id: Any = _UNSET,
	material_type: str | None = None,
	file_path: str | None = None,
) -> bool:
	updates: list[str] = []
	params: list[Any] = []
	if title is not None:
		clean_title = title.strip()
		if not clean_title:
			raise ValueError("Material title cannot be empty.")
		updates.append("title = ?")
		params.append(clean_title)
	if course_id is not _UNSET:
		updates.append("course_id = ?")
		params.append(int(course_id) if course_id is not None else None)
	if material_type is not None:
		updates.append("material_type = ?")
		params.append(material_type.strip().lower())
	if file_path is not None:
		updates.append("file_path = ?")
		params.append(str(file_path).strip())
	if not updates:
		return False
	params.append(int(material_id))
	with _get_connection() as conn:
		cursor = conn.execute(f"UPDATE materials SET {', '.join(updates)} WHERE id = ?", params)
		return cursor.rowcount > 0


def touch_material_opened(material_id: int) -> bool:
	with _get_connection() as conn:
		cursor = conn.execute(
			"UPDATE materials SET last_opened_at = ? WHERE id = ?",
			(_utc_now_iso(), int(material_id)),
		)
		return cursor.rowcount > 0


def delete_material(material_id: int) -> bool:
	with _get_connection() as conn:
		cursor = conn.execute("DELETE FROM materials WHERE id = ?", (int(material_id),))
		return cursor.rowcount > 0


# ── Material reading progress ──────────────────────────────────────────────
def get_material_progress(material_id: int) -> dict[str, Any]:
	with _get_connection() as conn:
		row = conn.execute(
			"SELECT last_page, last_mode, last_section_id FROM materials WHERE id = ?",
			(int(material_id),),
		).fetchone()
	if not row:
		return {"last_page": 1, "last_mode": "", "last_section_id": None}
	return {
		"last_page": int(row["last_page"] or 1),
		"last_mode": str(row["last_mode"] or ""),
		"last_section_id": row["last_section_id"],
	}


def update_material_progress(
	material_id: int,
	last_page: int | None = None,
	last_mode: str | None = None,
	last_section_id: str | None = None,
) -> bool:
	updates: list[str] = []
	params: list[Any] = []
	if last_page is not None:
		updates.append("last_page = ?")
		params.append(max(1, int(last_page)))
	if last_mode is not None:
		updates.append("last_mode = ?")
		params.append(str(last_mode))
	if last_section_id is not None:
		updates.append("last_section_id = ?")
		params.append(str(last_section_id))
	if not updates:
		return False
	params.append(int(material_id))
	with _get_connection() as conn:
		cursor = conn.execute(f"UPDATE materials SET {', '.join(updates)} WHERE id = ?", params)
		return cursor.rowcount > 0


# ── Flashcard SRS state ────────────────────────────────────────────────────
def get_card_srs_map(material_id: int) -> dict[str, dict[str, Any]]:
	with _get_connection() as conn:
		rows = conn.execute(
			"""
			SELECT material_id, card_id, state_json, due_at,
			       mastery, reps, lapses, last_reviewed_at
			FROM card_srs_state
			WHERE material_id = ?
			""",
			(int(material_id),),
		).fetchall()
	result: dict[str, dict[str, Any]] = {}
	for row in rows:
		item = dict(row)
		raw_state = item.get("state_json") or "{}"
		try:
			parsed = json.loads(raw_state) if isinstance(raw_state, str) else {}
		except (ValueError, TypeError):
			parsed = {}
		item["state"] = parsed if isinstance(parsed, dict) else {}
		result[row["card_id"]] = item
	return result


def upsert_card_srs(
	material_id: int,
	card_id: str,
	state_json: dict[str, Any] | str,
	due_at: str | None = None,
	mastery: str = "New",
	reps: int = 0,
	lapses: int = 0,
	last_reviewed_at: str | None = None,
) -> None:
	serialized_state = state_json if isinstance(state_json, str) else json.dumps(state_json)
	with _get_connection() as conn:
		conn.execute(
			"""
			INSERT INTO card_srs_state (
				material_id, card_id, state_json, due_at,
				mastery, reps, lapses, last_reviewed_at
			)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?)
			ON CONFLICT(material_id, card_id) DO UPDATE SET
				state_json = excluded.state_json,
				due_at = excluded.due_at,
				mastery = excluded.mastery,
				reps = excluded.reps,
				lapses = excluded.lapses,
				last_reviewed_at = excluded.last_reviewed_at
			""",
			(
				int(material_id),
				str(card_id),
				serialized_state,
				due_at,
				str(mastery or "New"),
				int(reps),
				int(lapses),
				last_reviewed_at,
			),
		)


def reset_card_srs(material_id: int, card_id: str | None = None) -> int:
	with _get_connection() as conn:
		if card_id is None:
			cursor = conn.execute(
				"DELETE FROM card_srs_state WHERE material_id = ?",
				(int(material_id),),
			)
		else:
			cursor = conn.execute(
				"DELETE FROM card_srs_state WHERE material_id = ? AND card_id = ?",
				(int(material_id), str(card_id)),
			)
		return cursor.rowcount


# ── Study / Pomodoro sessions ──────────────────────────────────────────────
def log_study_session(
	material_id: int | None,
	mode: str,
	preset_name: str,
	focus_minutes: int,
	break_minutes: int,
	completed_at: str | None = None,
) -> int:
	ts = completed_at or _utc_now_iso()
	with _get_connection() as conn:
		cursor = conn.execute(
			"""
			INSERT INTO study_sessions (
				material_id, mode, preset_name,
				focus_minutes, break_minutes, completed_at
			)
			VALUES (?, ?, ?, ?, ?, ?)
			""",
			(
				int(material_id) if material_id is not None else None,
				str(mode or ""),
				str(preset_name or ""),
				int(focus_minutes),
				int(break_minutes),
				ts,
			),
		)
		return int(cursor.lastrowid)


def get_study_session_stats(material_id: int | None = None) -> dict[str, int]:
	local_today = datetime.now().astimezone().date()
	with _get_connection() as conn:
		if material_id is None:
			rows = conn.execute("SELECT focus_minutes, completed_at FROM study_sessions").fetchall()
		else:
			rows = conn.execute(
				"SELECT focus_minutes, completed_at FROM study_sessions WHERE material_id = ?",
				(int(material_id),),
			).fetchall()

	total_sessions = len(rows)
	total_minutes = 0
	today_sessions = 0
	today_minutes = 0

	for row in rows:
		mins = int(row["focus_minutes"] or 0)
		total_minutes += mins
		raw_ts = str(row["completed_at"] or "").strip()
		if not raw_ts:
			continue
		try:
			parsed = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
			row_date = parsed.astimezone().date() if parsed.tzinfo is not None else parsed.date()
		except ValueError:
			continue
		if row_date == local_today:
			today_sessions += 1
			today_minutes += mins

	return {
		"total_sessions": total_sessions,
		"total_minutes": total_minutes,
		"today_sessions": today_sessions,
		"today_minutes": today_minutes,
	}
# ── Blurting attempts ──────────────────────────────────────────────────────
def log_blurt_attempt(
	material_id: int,
	section_id: str,
	blurt_text: str,
	input_mode: str = "typed",
	missing_terms: list[str] | None = None,
	matched_count: int = 0,
	missing_count: int = 0,
	created_at: str | None = None,
) -> int:
	ts = created_at or _utc_now_iso()
	with _get_connection() as conn:
		cursor = conn.execute(
			"""
			INSERT INTO blurt_attempts (
				material_id, section_id, blurt_text, input_mode,
				missing_terms_json, matched_count, missing_count, created_at
			)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?)
			""",
			(
				int(material_id),
				str(section_id),
				str(blurt_text or ""),
				str(input_mode or "typed"),
				json.dumps(list(missing_terms or [])),
				max(0, int(matched_count)),
				max(0, int(missing_count)),
				ts,
			),
		)
		return int(cursor.lastrowid)


def get_blurt_attempts(
	material_id: int,
	section_id: str | None = None,
	limit: int = 15,
) -> list[dict[str, Any]]:
	with _get_connection() as conn:
		if section_id is None:
			rows = conn.execute(
				"""
				SELECT * FROM blurt_attempts
				WHERE material_id = ?
				ORDER BY created_at DESC, id DESC
				LIMIT ?
				""",
				(int(material_id), max(1, int(limit))),
			).fetchall()
		else:
			rows = conn.execute(
				"""
				SELECT * FROM blurt_attempts
				WHERE material_id = ? AND section_id = ?
				ORDER BY created_at DESC, id DESC
				LIMIT ?
				""",
				(int(material_id), str(section_id), max(1, int(limit))),
			).fetchall()

	results: list[dict[str, Any]] = []
	for row in rows:
		item = dict(row)
		raw = item.get("missing_terms_json") or "[]"
		try:
			parsed = json.loads(raw) if isinstance(raw, str) else []
		except (ValueError, TypeError):
			parsed = []
		item["missing_terms"] = parsed if isinstance(parsed, list) else []
		results.append(item)
	return results


def delete_blurt_attempt(attempt_id: int) -> bool:
	with _get_connection() as conn:
		cursor = conn.execute("DELETE FROM blurt_attempts WHERE id = ?", (int(attempt_id),))
		return cursor.rowcount > 0


# ── SQ3R progress ──────────────────────────────────────────────────────────
def _json_load(raw: Any, fallback: Any) -> Any:
	try:
		parsed = json.loads(raw) if isinstance(raw, str) else raw
	except (ValueError, TypeError):
		return fallback
	return parsed if isinstance(parsed, type(fallback)) else fallback


def get_sq3r_state(material_id: int, section_id: str) -> dict[str, Any] | None:
	with _get_connection() as conn:
		row = conn.execute(
			"""
			SELECT step_status, survey_notes, questions_json, recite_text, last_score, updated_at
			FROM sq3r_state
			WHERE material_id = ? AND section_id = ?
			""",
			(int(material_id), str(section_id)),
		).fetchone()
	if not row:
		return None
	questions = [
		item for item in _json_load(row["questions_json"], [])
		if isinstance(item, dict)
	]
	return {
		"step_status": _json_load(row["step_status"], {}),
		"survey_notes": str(row["survey_notes"] or ""),
		"questions": questions,
		"recite_text": str(row["recite_text"] or ""),
		"last_score": _json_load(row["last_score"], {}),
		"updated_at": str(row["updated_at"] or ""),
	}


def save_sq3r_state(
	material_id: int,
	section_id: str,
	*,
	step_status: dict[str, Any] | None = None,
	survey_notes: str = "",
	questions: list[dict[str, Any]] | None = None,
	recite_text: str = "",
	last_score: dict[str, Any] | None = None,
) -> None:
	with _get_connection() as conn:
		conn.execute(
			"""
			INSERT INTO sq3r_state (
				material_id, section_id, step_status, survey_notes,
				questions_json, recite_text, last_score, updated_at
			)
			VALUES (?, ?, ?, ?, ?, ?, ?, ?)
			ON CONFLICT(material_id, section_id) DO UPDATE SET
				step_status = excluded.step_status,
				survey_notes = excluded.survey_notes,
				questions_json = excluded.questions_json,
				recite_text = excluded.recite_text,
				last_score = excluded.last_score,
				updated_at = excluded.updated_at
			""",
			(
				int(material_id),
				str(section_id),
				json.dumps(dict(step_status or {})),
				str(survey_notes or ""),
				json.dumps(list(questions or [])),
				str(recite_text or ""),
				json.dumps(dict(last_score or {})),
				_utc_now_iso(),
			),
		)


def delete_sq3r_state(material_id: int, section_id: str) -> bool:
	with _get_connection() as conn:
		cursor = conn.execute(
			"DELETE FROM sq3r_state WHERE material_id = ? AND section_id = ?",
			(int(material_id), str(section_id)),
		)
		return cursor.rowcount > 0


# ── Mastery analytics ──────────────────────────────────────────────────────
_SQ3R_STEP_KEYS = ("survey", "question", "read", "recite", "review")


def _parse_timestamp(raw: Any) -> datetime | None:
	text = str(raw or "").strip()
	if not text:
		return None
	try:
		parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
	except ValueError:
		return None
	if parsed.tzinfo is None:
		parsed = parsed.replace(tzinfo=timezone.utc)
	return parsed.astimezone()


def get_analytics_snapshot(days: int = 14) -> dict[str, Any]:
	"""Aggregate local study history into progress and weak-area stats."""
	days = max(1, int(days))
	courses = {int(row[0]): str(row[1]) for row in get_courses()}
	materials: dict[int, dict[str, Any]] = {}
	with _get_connection() as conn:
		for row in conn.execute(
			"SELECT id, course_id, title, material_type FROM materials ORDER BY title COLLATE NOCASE ASC"
		).fetchall():
			materials[int(row["id"])] = {
				"material_id": int(row["id"]),
				"title": str(row["title"] or "Untitled"),
				"material_type": str(row["material_type"] or "").lower(),
				"course_name": courses.get(int(row["course_id"])) if row["course_id"] else None,
				"cards": {"total": 0, "new": 0, "learning": 0, "reviewing": 0, "mastered": 0, "due": 0},
				"sessions": 0,
				"minutes": 0,
				"blurt_attempts": 0,
				"blurt_matched": 0,
				"blurt_missing": 0,
				"sq3r_sections": 0,
				"sq3r_completed": 0,
				"last_activity": "",
			}
		card_rows = conn.execute(
			"SELECT material_id, card_id, mastery, due_at, lapses, reps, last_reviewed_at FROM card_srs_state"
		).fetchall()
		session_rows = conn.execute(
			"SELECT material_id, focus_minutes, completed_at FROM study_sessions"
		).fetchall()
		blurt_rows = conn.execute(
			"SELECT material_id, section_id, matched_count, missing_count, created_at FROM blurt_attempts"
		).fetchall()
		sq3r_rows = conn.execute(
			"SELECT material_id, section_id, step_status, updated_at FROM sq3r_state"
		).fetchall()

	def touch(mat: dict[str, Any] | None, raw_ts: Any) -> None:
		if mat is None:
			return
		stamp = str(raw_ts or "")
		if stamp and stamp > mat["last_activity"]:
			mat["last_activity"] = stamp

	now_local = datetime.now().astimezone()
	day_keys = [(now_local.date().toordinal() - offset) for offset in range(days - 1, -1, -1)]
	day_labels = {ordinal: datetime.fromordinal(ordinal).strftime("%b %d") for ordinal in day_keys}
	activity = {
		ordinal: {"date": day_labels[ordinal], "minutes": 0, "reviews": 0, "blurt": 0, "sq3r": 0}
		for ordinal in day_keys
	}

	def bump_activity(raw_ts: Any, field: str, amount: int = 1) -> None:
		parsed = _parse_timestamp(raw_ts)
		if parsed is None:
			return
		bucket = activity.get(parsed.date().toordinal())
		if bucket is not None:
			bucket[field] += amount

	weak_cards: list[dict[str, Any]] = []
	for row in card_rows:
		mid = int(row["material_id"])
		mat = materials.get(mid)
		if mat is None:
			continue
		counts = mat["cards"]
		counts["total"] += 1
		label = str(row["mastery"] or "New").lower()
		if label in counts:
			counts[label] += 1
		else:
			counts["new"] += 1
		parsed_due = _parse_timestamp(row["due_at"])
		if parsed_due is None or parsed_due <= now_local:
			counts["due"] += 1
		touch(mat, row["last_reviewed_at"])
		bump_activity(row["last_reviewed_at"], "reviews")
		if int(row["lapses"] or 0) > 0:
			weak_cards.append({
				"material_id": mid,
				"material_title": mat["title"],
				"card_id": str(row["card_id"] or ""),
				"mastery": str(row["mastery"] or "New"),
				"lapses": int(row["lapses"] or 0),
				"reps": int(row["reps"] or 0),
				"last_reviewed_at": str(row["last_reviewed_at"] or ""),
			})

	for row in session_rows:
		mid = int(row["material_id"]) if row["material_id"] is not None else None
		mat = materials.get(mid) if mid is not None else None
		minutes = int(row["focus_minutes"] or 0)
		if mat is not None:
			mat["sessions"] += 1
			mat["minutes"] += minutes
			touch(mat, row["completed_at"])
		bump_activity(row["completed_at"], "minutes", minutes)

	weak_sections_map: dict[tuple[int, str], dict[str, Any]] = {}
	for row in blurt_rows:
		mid = int(row["material_id"])
		mat = materials.get(mid)
		if mat is None:
			continue
		matched = int(row["matched_count"] or 0)
		missing = int(row["missing_count"] or 0)
		mat["blurt_attempts"] += 1
		mat["blurt_matched"] += matched
		mat["blurt_missing"] += missing
		touch(mat, row["created_at"])
		bump_activity(row["created_at"], "blurt")
		section_id = str(row["section_id"] or "")
		if matched + missing <= 0:
			continue
		key = (mid, section_id)
		entry = weak_sections_map.setdefault(key, {
			"material_id": mid,
			"material_title": mat["title"],
			"section_id": section_id,
			"attempts": 0,
			"matched": 0,
			"missing": 0,
		})
		entry["attempts"] += 1
		entry["matched"] += matched
		entry["missing"] += missing

	for row in sq3r_rows:
		mid = int(row["material_id"])
		mat = materials.get(mid)
		if mat is None:
			continue
		status = _json_load(row["step_status"], {})
		mat["sq3r_sections"] += 1
		if all(bool(status.get(key)) for key in _SQ3R_STEP_KEYS):
			mat["sq3r_completed"] += 1
		touch(mat, row["updated_at"])
		bump_activity(row["updated_at"], "sq3r")

	per_material: list[dict[str, Any]] = []
	for mat in materials.values():
		denom = mat["blurt_matched"] + mat["blurt_missing"]
		mat["blurt_score"] = round(mat["blurt_matched"] / denom * 100) if denom else None
		cards = mat["cards"]
		mat["mastery_percent"] = round(cards["mastered"] / cards["total"] * 100) if cards["total"] else None
		if mat["material_type"] == "quiz":
			continue
		per_material.append(mat)

	weak_sections: list[dict[str, Any]] = []
	for entry in weak_sections_map.values():
		denom = entry["matched"] + entry["missing"]
		entry["score"] = round(entry["matched"] / denom * 100) if denom else 0
		weak_sections.append(entry)
	weak_sections.sort(key=lambda item: (item["score"], -item["attempts"]))
	weak_cards.sort(key=lambda item: (-item["lapses"], item["reps"]))

	card_total = sum(mat["cards"]["total"] for mat in per_material)
	card_mastered = sum(mat["cards"]["mastered"] for mat in per_material)
	blurt_matched = sum(mat["blurt_matched"] for mat in per_material)
	blurt_missing = sum(mat["blurt_missing"] for mat in per_material)
	blurt_denom = blurt_matched + blurt_missing
	return {
		"overall": {
			"courses": len(courses),
			"materials": len(materials),
			"cards_total": card_total,
			"cards_mastered": card_mastered,
			"cards_due": sum(mat["cards"]["due"] for mat in per_material),
			"sessions": sum(mat["sessions"] for mat in per_material),
			"minutes": sum(mat["minutes"] for mat in per_material),
			"blurt_attempts": sum(mat["blurt_attempts"] for mat in per_material),
			"blurt_score": round(blurt_matched / blurt_denom * 100) if blurt_denom else None,
			"sq3r_sections": sum(mat["sq3r_sections"] for mat in per_material),
			"sq3r_completed": sum(mat["sq3r_completed"] for mat in per_material),
		},
		"materials": per_material,
		"weak_sections": weak_sections[:8],
		"weak_cards": weak_cards[:8],
		"activity": [activity[ordinal] for ordinal in day_keys],
	}


# ── Interleaved mixed-review sessions ──────────────────────────────────────
def _normalize_scope_ids(scope_ids: Any) -> list[int]:
	values: list[int] = []
	for item in scope_ids or []:
		try:
			value = int(item)
		except (TypeError, ValueError):
			continue
		if value not in values:
			values.append(value)
	return sorted(values)


def create_interleaved_session(
	scope_type: str,
	scope_ids: list[int] | tuple[int, ...] | None,
	seed: int,
	queue: list[dict[str, Any]],
) -> int:
	with _get_connection() as conn:
		cursor = conn.execute(
			"""
			INSERT INTO interleaved_sessions (
				scope_type, scope_ids_json, seed, queue_json, cursor, stats_json, updated_at
			)
			VALUES (?, ?, ?, ?, 0, ?, ?)
			""",
			(
				str(scope_type or "material"),
				json.dumps(_normalize_scope_ids(scope_ids)),
				int(seed),
				json.dumps(list(queue or [])),
				json.dumps({"sections": {}, "missed": []}),
				_utc_now_iso(),
			),
		)
		return int(cursor.lastrowid)


def _interleaved_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
	stats = _json_load(row["stats_json"], {})
	sections = stats.get("sections") if isinstance(stats.get("sections"), dict) else {}
	missed = stats.get("missed") if isinstance(stats.get("missed"), list) else []
	return {
		"id": int(row["id"]),
		"scope_type": str(row["scope_type"] or ""),
		"scope_ids": _normalize_scope_ids(_json_load(row["scope_ids_json"], [])),
		"seed": int(row["seed"] or 0),
		"queue": [item for item in _json_load(row["queue_json"], []) if isinstance(item, dict)],
		"cursor": max(0, int(row["cursor"] or 0)),
		"stats": {"sections": sections, "missed": [item for item in missed if isinstance(item, dict)]},
		"updated_at": str(row["updated_at"] or ""),
	}


def get_interleaved_session(session_id: int) -> dict[str, Any] | None:
	with _get_connection() as conn:
		row = conn.execute(
			"SELECT * FROM interleaved_sessions WHERE id = ?",
			(int(session_id),),
		).fetchone()
	return _interleaved_row_to_dict(row) if row else None


def get_latest_interleaved_session(
	scope_type: str,
	scope_ids: list[int] | tuple[int, ...] | None,
) -> dict[str, Any] | None:
	wanted = _normalize_scope_ids(scope_ids)
	with _get_connection() as conn:
		rows = conn.execute(
			"SELECT * FROM interleaved_sessions WHERE scope_type = ? ORDER BY updated_at DESC, id DESC",
			(str(scope_type or "material"),),
		).fetchall()
	for row in rows:
		entry = _interleaved_row_to_dict(row)
		if entry["scope_ids"] == wanted:
			return entry
	return None


def update_interleaved_session(
	session_id: int,
	*,
	cursor: int | None = None,
	stats: dict[str, Any] | None = None,
) -> bool:
	updates: list[str] = ["updated_at = ?"]
	params: list[Any] = [_utc_now_iso()]
	if cursor is not None:
		updates.append("cursor = ?")
		params.append(max(0, int(cursor)))
	if stats is not None:
		updates.append("stats_json = ?")
		params.append(json.dumps(dict(stats)))
	params.append(int(session_id))
	with _get_connection() as conn:
		cursor_obj = conn.execute(
			f"UPDATE interleaved_sessions SET {', '.join(updates)} WHERE id = ?",
			params,
		)
		return cursor_obj.rowcount > 0


def delete_interleaved_session(session_id: int) -> bool:
	with _get_connection() as conn:
		cursor_obj = conn.execute(
			"DELETE FROM interleaved_sessions WHERE id = ?",
			(int(session_id),),
		)
		return cursor_obj.rowcount > 0


def get_latest_incomplete_interleaved_session() -> dict[str, Any] | None:
	"""Return the newest mixed session that still has items left."""
	with _get_connection() as conn:
		rows = conn.execute(
			"SELECT * FROM interleaved_sessions ORDER BY updated_at DESC, id DESC"
		).fetchall()
	for row in rows:
		entry = _interleaved_row_to_dict(row)
		if entry["cursor"] < len(entry["queue"]):
			return entry
	return None


def get_due_cards_overview() -> dict[str, Any]:
	"""Count FSRS cards due now, overall and per material."""
	now_local = datetime.now().astimezone()
	due = 0
	by_material: dict[int, int] = {}
	with _get_connection() as conn:
		rows = conn.execute("SELECT material_id, due_at FROM card_srs_state").fetchall()
	for row in rows:
		parsed = _parse_timestamp(row["due_at"])
		if parsed is not None and parsed > now_local:
			continue
		due += 1
		try:
			mid = int(row["material_id"])
		except (TypeError, ValueError):
			continue
		by_material[mid] = by_material.get(mid, 0) + 1
	first_mid = max(by_material, key=lambda m: by_material[m]) if by_material else None
	return {"due": due, "by_material": by_material, "first_material_id": first_mid}


def get_section_weakness(material_id: int) -> dict[str, float]:
	"""Return a 0..1 recall score per section (lower is weaker) from local history."""
	scores: dict[str, list[float]] = {}
	with _get_connection() as conn:
		blurt_rows = conn.execute(
			"""
			SELECT section_id, matched_count, missing_count
			FROM blurt_attempts
			WHERE material_id = ?
			""",
			(int(material_id),),
		).fetchall()
		sq3r_rows = conn.execute(
			"SELECT section_id, last_score FROM sq3r_state WHERE material_id = ?",
			(int(material_id),),
		).fetchall()
	for row in blurt_rows:
		matched = max(0, int(row["matched_count"] or 0))
		missing = max(0, int(row["missing_count"] or 0))
		if matched + missing <= 0:
			continue
		section_id = str(row["section_id"] or "")
		scores.setdefault(section_id, []).append(matched / (matched + missing))
	for row in sq3r_rows:
		last_score = _json_load(row["last_score"], {})
		covered = last_score.get("covered") if isinstance(last_score.get("covered"), list) else []
		missing = last_score.get("missing") if isinstance(last_score.get("missing"), list) else []
		total = len(covered) + len(missing)
		if total <= 0:
			continue
		section_id = str(row["section_id"] or "")
		scores.setdefault(section_id, []).append(len(covered) / total)
	return {section_id: round(sum(values) / len(values), 4) for section_id, values in scores.items() if values}
