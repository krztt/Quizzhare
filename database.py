import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).parent / "local_reviewer.db"


@contextmanager
def _connection():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def initialize_database():
    """Creates the necessary tables and applies safe column migrations."""
    with _connection() as conn:
        cursor = conn.cursor()

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS courses (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_name TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS materials (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_id INTEGER,
                title TEXT NOT NULL,
                material_type TEXT NOT NULL,
                file_path TEXT,
                last_opened_at TIMESTAMP,
                last_page INTEGER DEFAULT 1,
                last_mode TEXT DEFAULT 'study',
                last_section_id TEXT,
                FOREIGN KEY(course_id) REFERENCES courses(id) ON DELETE CASCADE
            )
        ''')

        columns = {
            row[1] for row in cursor.execute("PRAGMA table_info(materials)").fetchall()
        }
        migrations = [
            ("last_opened_at", "ALTER TABLE materials ADD COLUMN last_opened_at TIMESTAMP"),
            ("last_page", "ALTER TABLE materials ADD COLUMN last_page INTEGER DEFAULT 1"),
            ("last_mode", "ALTER TABLE materials ADD COLUMN last_mode TEXT DEFAULT 'study'"),
            ("last_section_id", "ALTER TABLE materials ADD COLUMN last_section_id TEXT"),
        ]
        for col_name, statement in migrations:
            if col_name not in columns:
                cursor.execute(statement)


def create_course(course_name):
    with _connection() as conn:
        cursor = conn.execute(
            "INSERT INTO courses (course_name) VALUES (?)",
            (course_name.strip(),),
        )
        return cursor.lastrowid


def get_courses():
    with _connection() as conn:
        return conn.execute(
            "SELECT id, course_name, created_at FROM courses ORDER BY course_name"
        ).fetchall()


def rename_course(course_id, course_name):
    with _connection() as conn:
        cursor = conn.execute(
            "UPDATE courses SET course_name = ? WHERE id = ?",
            (course_name.strip(), course_id),
        )
        return cursor.rowcount > 0


def delete_course(course_id):
    with _connection() as conn:
        conn.execute("DELETE FROM materials WHERE course_id = ?", (course_id,))
        cursor = conn.execute("DELETE FROM courses WHERE id = ?", (course_id,))
        return cursor.rowcount > 0


def add_material(course_id, title, material_type, file_path):
    with _connection() as conn:
        cursor = conn.execute(
            "INSERT INTO materials (course_id, title, material_type, file_path) "
            "VALUES (?, ?, ?, ?)",
            (course_id, title, material_type, file_path),
        )
        return cursor.lastrowid


def get_material(material_id):
    with _connection() as conn:
        return conn.execute(
            "SELECT id, course_id, title, material_type, file_path, "
            "last_opened_at, last_page, last_mode, last_section_id "
            "FROM materials WHERE id = ?",
            (material_id,),
        ).fetchone()


def get_material_progress(material_id):
    row = get_material(material_id)
    if not row:
        return {"last_page": 1, "last_mode": "", "last_section_id": None}
    return {
        "last_page": int(row[6] or 1),
        "last_mode": row[7] or "",
        "last_section_id": row[8],
    }


def update_material_progress(material_id, last_page=None, last_mode=None, last_section_id=None):
    updates = []
    params = []
    if last_page is not None:
        updates.append("last_page = ?")
        params.append(max(1, int(last_page)))
    if last_mode is not None:
        updates.append("last_mode = ?")
        params.append(str(last_mode))
    if last_section_id is not None:
        updates.append("last_section_id = ?")
        params.append(last_section_id or None)
    if not updates:
        return False
    params.append(material_id)
    with _connection() as conn:
        cursor = conn.execute(
            f"UPDATE materials SET {', '.join(updates)} WHERE id = ?",
            tuple(params),
        )
        return cursor.rowcount > 0


def update_material(material_id, title):
    with _connection() as conn:
        cursor = conn.execute(
            "UPDATE materials SET title = ? WHERE id = ?",
            (title.strip(), material_id),
        )
        return cursor.rowcount > 0


def delete_material(material_id):
    with _connection() as conn:
        cursor = conn.execute("DELETE FROM materials WHERE id = ?", (material_id,))
        return cursor.rowcount > 0


def touch_material_opened(material_id):
    with _connection() as conn:
        cursor = conn.execute(
            "UPDATE materials SET last_opened_at = CURRENT_TIMESTAMP WHERE id = ?",
            (material_id,),
        )
        return cursor.rowcount > 0


def get_material_counts_by_course():
    with _connection() as conn:
        rows = conn.execute(
            "SELECT course_id, COUNT(*) FROM materials "
            "WHERE course_id IS NOT NULL GROUP BY course_id"
        ).fetchall()
        return {course_id: count for course_id, count in rows}


def get_materials(course_id=None, order_by_recent=False):
    query = "SELECT id, course_id, title, material_type, file_path FROM materials"
    params = ()
    if course_id is not None:
        query += " WHERE course_id = ?"
        params = (course_id,)
    if order_by_recent:
        query += " ORDER BY (last_opened_at IS NULL) ASC, last_opened_at DESC, id DESC"
    else:
        query += " ORDER BY id DESC"
    with _connection() as conn:
        return conn.execute(query, params).fetchall()


def get_quizzes(course_id=None):
    query = (
        "SELECT id, course_id, title, material_type, file_path FROM materials "
        "WHERE material_type = 'quiz'"
    )
    params = ()
    if course_id is not None:
        query += " AND course_id = ?"
        params = (course_id,)
    query += " ORDER BY id DESC"
    with _connection() as conn:
        return conn.execute(query, params).fetchall()


if __name__ == "__main__":
    initialize_database()
    print("Database initialized successfully.")