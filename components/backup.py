"""Consistent, checksummed backups and safe Full Replace restores."""
from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import sqlite3
import stat
import tempfile
import zipfile

import database
from components import backup_crypto
from components.backup_crypto import CryptoError

BACKUP_EXT = ".qzb"
FORMAT_VERSION = 1
APP_VERSION = "1.0.0"
STANDARD_ASSET_FOLDERS = ("reviewers", "quizzes", "imports", "exports")
PDF_ARCHIVE_FOLDER = "pdfs"
MAX_UNCOMPRESSED_BYTES = 512 * 1024 * 1024
MAX_FILE_COUNT = 5000
MAX_MANIFEST_BYTES = 256 * 1024
MIN_PASSPHRASE_LENGTH = 8
_ALLOWED_ASSET_FOLDERS = frozenset((*STANDARD_ASSET_FOLDERS, PDF_ARCHIVE_FOLDER))
_DB_ENTRY = "local_reviewer.db"
_MANIFEST_ENTRY = "manifest.json"
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

_MISSING_PASSWORD_MESSAGE = "Enter the backup passphrase."
_TOO_LARGE_EXPORT_MESSAGE = "Backup is too large. Turn off Include source PDFs and try again."
_TOO_LARGE_EXTRACT_MESSAGE = "Backup is too large to extract safely."
_TOO_MANY_FILES_MESSAGE = "Backup contains too many files."
_UNSAFE_PATH_MESSAGE = "Backup contains unsafe file paths."
_DAMAGED_DATA_MESSAGE = "Backup data is damaged."
_INVALID_DB_MESSAGE = "Backup database is not a valid Quizzhare database."
_NEWER_APP_MESSAGE = "This backup was made with a newer app version. Update the app before restoring it."


class BackupError(ValueError):
	def __init__(self, message: str, code: str = "backup_error"):
		super().__init__(message)
		self.code = code


def _default_assets_dir() -> Path:
	return Path(__file__).parent.parent / "assets"


def _zero_counts() -> dict[str, int]:
	return {"courses": 0, "materials": 0, "quizzes": 0, "interleaved_sessions": 0}


def format_bytes(total: int) -> str:
	size = float(max(0, int(total)))
	for unit in ("B", "KB", "MB", "GB"):
		if size < 1024 or unit == "GB":
			return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
		size /= 1024
	return f"{size:.1f} GB"


def _norm_path(raw) -> str:
	try:
		return os.path.normcase(os.path.abspath(str(raw)))
	except (TypeError, ValueError):
		return str(raw or "")


def _asset_folders(include_pdfs: bool) -> list[str]:
	folders = list(STANDARD_ASSET_FOLDERS)
	if include_pdfs:
		folders.append(PDF_ARCHIVE_FOLDER)
	return folders


def _validate_passphrase(password: str) -> str:
	value = password if isinstance(password, str) else ""
	if not value:
		raise BackupError(_MISSING_PASSWORD_MESSAGE, "missing_password")
	if len(value) < MIN_PASSPHRASE_LENGTH:
		raise BackupError(
			f"Use a passphrase with at least {MIN_PASSPHRASE_LENGTH} characters.",
			"weak_passphrase",
		)
	return value


def _decrypt_payload(backup_path: str | Path, password: str) -> bytes:
	path = Path(backup_path)
	if not path.is_file():
		raise BackupError(f"Backup file was not found: {path}", "missing_file")
	try:
		blob = path.read_bytes()
	except OSError as error:
		raise BackupError(f"Could not read the backup file: {error}", "read_failed") from error
	try:
		return backup_crypto.decrypt_bytes(blob, password)
	except CryptoError as error:
		raise BackupError(str(error), error.code) from error


def _snapshot_database(source_db: Path, dest: Path) -> None:
	dest.parent.mkdir(parents=True, exist_ok=True)
	source = sqlite3.connect(str(source_db))
	try:
		target = sqlite3.connect(str(dest))
		try:
			source.backup(target)
		finally:
			target.close()
	finally:
		source.close()


def _db_counts(conn: sqlite3.Connection) -> dict[str, int]:
	counts = _zero_counts()
	queries = {
		"courses": "SELECT COUNT(*) FROM courses",
		"materials": "SELECT COUNT(*) FROM materials",
		"quizzes": "SELECT COUNT(*) FROM materials WHERE lower(material_type) = 'quiz'",
		"interleaved_sessions": "SELECT COUNT(*) FROM interleaved_sessions",
	}
	for key, query in queries.items():
		try:
			row = conn.execute(query).fetchone()
			counts[key] = int(row[0] or 0) if row else 0
		except sqlite3.DatabaseError:
			counts[key] = 0
	return counts


def _live_counts(db_path: Path) -> dict[str, int]:
	if not db_path.is_file():
		return _zero_counts()
	try:
		conn = sqlite3.connect(str(db_path))
	except sqlite3.DatabaseError:
		return _zero_counts()
	try:
		return _db_counts(conn)
	finally:
		conn.close()


def _material_rows(db_file: Path) -> list[tuple[int, str]]:
	if not db_file.is_file():
		return []
	try:
		conn = sqlite3.connect(str(db_file))
	except sqlite3.DatabaseError:
		return []
	try:
		rows = conn.execute("SELECT id, file_path FROM materials").fetchall()
	except sqlite3.DatabaseError:
		return []
	finally:
		conn.close()
	return [(int(row[0]), str(row[1] or "")) for row in rows]


def _resolve_hint(reviewer_path: Path, hint: str) -> Path | None:
	if not hint:
		return None
	parsed = Path(hint)
	candidates = [parsed] if parsed.is_absolute() else [
		reviewer_path.parent / parsed,
		reviewer_path.parent.parent / "imports" / parsed.name,
		reviewer_path.parent.parent / "exports" / parsed.name,
		reviewer_path.parent.parent / PDF_ARCHIVE_FOLDER / parsed.name,
	]
	for candidate in candidates:
		if candidate.suffix.lower() == ".pdf" and candidate.is_file():
			return candidate
	return None


def _read_revx(revx_path: Path) -> dict | None:
	try:
		payload = json.loads(revx_path.read_text(encoding="utf-8"))
	except (OSError, ValueError, UnicodeDecodeError):
		return None
	return payload if isinstance(payload, dict) else None


def _source_pdf_hint(payload: dict) -> str:
	return str(payload.get("source_pdf") or "").strip()


def _reviewer_hint(revx_path: Path) -> Path | None:
	payload = _read_revx(revx_path)
	if payload is None:
		return None
	hint = _source_pdf_hint(payload)
	return _resolve_hint(revx_path, hint) if hint else None


def _collect_entries(
	db_file: Path,
	assets_root: Path,
	include_pdfs: bool,
) -> tuple[list[tuple[Path, str]], list[dict[str, str]]]:
	entries: list[tuple[Path, str]] = []
	included_pdfs: dict[str, tuple[Path, str]] = {}
	for folder in STANDARD_ASSET_FOLDERS:
		base = assets_root / folder
		if not base.is_dir():
			continue
		for file in sorted(base.rglob("*")):
			if not file.is_file() or file.is_symlink():
				continue
			rel = file.relative_to(assets_root)
			if any(part.startswith(".") for part in rel.parts):
				continue
			arc = f"assets/{rel.as_posix()}"
			if file.suffix.lower() == ".pdf":
				if folder == "reviewers" and not include_pdfs:
					continue
				if include_pdfs:
					included_pdfs[_norm_path(file)] = (file, arc)
			entries.append((file, arc))

	if not include_pdfs:
		return entries, []

	used_arcs = {arc for _, arc in entries}
	extra: list[tuple[Path, str]] = []

	def add_pdf(source: Path) -> None:
		resolved = source.resolve()
		key = _norm_path(resolved)
		if key in included_pdfs:
			return
		stem = source.stem or "document"
		candidate = f"assets/{PDF_ARCHIVE_FOLDER}/{source.name}"
		counter = 2
		while candidate in used_arcs:
			candidate = f"assets/{PDF_ARCHIVE_FOLDER}/{stem}-{counter}{source.suffix or '.pdf'}"
			counter += 1
		used_arcs.add(candidate)
		included_pdfs[key] = (resolved, candidate)
		extra.append((resolved, candidate))

	for _, raw_path in _material_rows(db_file):
		if not raw_path:
			continue
		source = Path(raw_path)
		if source.suffix.lower() == ".pdf":
			if source.is_file():
				add_pdf(source)
		elif source.suffix.lower() == ".revx" and source.is_file():
			hint = _reviewer_hint(source)
			if hint is not None:
				add_pdf(hint)
	for revx_path, arc in entries:
		if arc.lower().endswith(".revx"):
			hint = _reviewer_hint(revx_path)
			if hint is not None:
				add_pdf(hint)
	entries.extend(extra)
	pdf_map = [{"archive": arc, "original": str(source)} for source, arc in included_pdfs.values()]
	return entries, pdf_map


def estimate_backup(
	*,
	db_path: str | Path | None = None,
	assets_dir: str | Path | None = None,
	include_pdfs: bool = False,
) -> dict:
	target_db = Path(db_path or database.DB_PATH)
	assets_root = Path(assets_dir or _default_assets_dir())
	entries, pdf_map = _collect_entries(target_db, assets_root, bool(include_pdfs))
	total = target_db.stat().st_size if target_db.is_file() else 0
	for source, _ in entries:
		try:
			total += source.stat().st_size
		except OSError:
			pass
	pdf_prefix = f"assets/{PDF_ARCHIVE_FOLDER}/"
	return {
		"uncompressed_bytes": total,
		"file_count": len(entries) + 1,
		"pdf_count": sum(1 for item in pdf_map if item["archive"].startswith(pdf_prefix)),
		"includes_pdfs": bool(include_pdfs),
	}


def _atomic_write(path: Path, writer, *, what: str) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp_path: Path | None = None
	try:
		with tempfile.NamedTemporaryFile(
			"wb",
			dir=path.parent,
			prefix=f".{path.name}.",
			suffix=".tmp",
			delete=False,
		) as handle:
			tmp_path = Path(handle.name)
			writer(handle)
		os.replace(tmp_path, path)
	except OSError as error:
		if tmp_path is not None:
			try:
				tmp_path.unlink(missing_ok=True)
			except OSError:
				pass
		if getattr(error, "errno", None) == 28:
			raise BackupError(f"Not enough disk space to write {what}.", "disk_full") from error
		raise BackupError(f"Could not write {what}: {error}", "write_failed") from error


def _atomic_copy_file(source: Path, target: Path) -> None:
	def copy(handle) -> None:
		with source.open("rb") as src:
			shutil.copyfileobj(src, handle)

	_atomic_write(target, copy, what="restored files")


def _write_entry(zf: zipfile.ZipFile, source: Path, arcname: str) -> tuple[str, int]:
	digest = hashlib.sha256()
	raw_size = 0
	with source.open("rb") as src, zf.open(arcname, "w", force_zip64=True) as dest:
		while True:
			chunk = src.read(1024 * 1024)
			if not chunk:
				break
			raw_size += len(chunk)
			digest.update(chunk)
			dest.write(chunk)
	return digest.hexdigest(), raw_size


def _safe_zip_name(name: str) -> bool:
	if not isinstance(name, str) or not name:
		return False
	if "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
		return False
	parts = PurePosixPath(name).parts
	return all(part not in ("", ".", "..") for part in parts)


def _data_arcname(name: str) -> bool:
	if not _safe_zip_name(name):
		return False
	if name in (_DB_ENTRY, _MANIFEST_ENTRY):
		return True
	parts = PurePosixPath(name).parts
	return len(parts) >= 3 and parts[0] == "assets" and parts[1] in _ALLOWED_ASSET_FOLDERS


def create_backup(
	output_path: str | Path,
	password: str,
	*,
	db_path: str | Path | None = None,
	assets_dir: str | Path | None = None,
	include_pdfs: bool = False,
) -> Path:
	passphrase = _validate_passphrase(password)
	source_db = Path(db_path or database.DB_PATH)
	assets_root = Path(assets_dir or _default_assets_dir())
	if not source_db.is_file():
		raise BackupError("No study database found to back up.", "missing_file")
	out_path = Path(output_path)
	with tempfile.TemporaryDirectory(prefix="quizzhare_backup_") as tmp:
		tmp_dir = Path(tmp)
		snapshot = tmp_dir / _DB_ENTRY
		try:
			_snapshot_database(source_db, snapshot)
		except (OSError, sqlite3.DatabaseError) as error:
			raise BackupError(f"Could not snapshot the study database: {error}", "snapshot_failed") from error
		conn = sqlite3.connect(str(snapshot))
		try:
			manifest_counts = _db_counts(conn)
			schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
		finally:
			conn.close()
		if schema_version <= 0:
			schema_version = database.SCHEMA_VERSION
		entries, pdf_map = _collect_entries(snapshot, assets_root, bool(include_pdfs))
		asset_map = [
			{"archive": arc, "original": str(source.resolve())}
			for source, arc in entries
			if arc.startswith("assets/")
		]
		zip_path = tmp_dir / "payload.zip"
		checksums: dict[str, str] = {}
		with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
			db_digest, db_size = _write_entry(zf, snapshot, _DB_ENTRY)
			checksums[_DB_ENTRY] = db_digest
			total_uncompressed = db_size
			for source, arcname in entries:
				try:
					digest, raw_size = _write_entry(zf, source, arcname)
				except OSError as error:
					raise BackupError(f"Could not read '{source.name}' for backup: {error}", "read_failed") from error
				total_uncompressed += raw_size
				if total_uncompressed > MAX_UNCOMPRESSED_BYTES:
					raise BackupError(_TOO_LARGE_EXPORT_MESSAGE, "too_large")
				checksums[arcname] = digest
			manifest = {
				"format_version": FORMAT_VERSION,
				"app_version": APP_VERSION,
				"db_schema_version": schema_version,
				"created_at": datetime.now(timezone.utc).isoformat(),
				"includes_pdfs": bool(include_pdfs),
				"files": checksums,
				"counts": manifest_counts,
				"asset_map": asset_map,
				"pdf_map": pdf_map,
			}
			zf.writestr(_MANIFEST_ENTRY, json.dumps(manifest, indent=2, sort_keys=True))
		payload = zip_path.read_bytes()
		if len(payload) > backup_crypto.MAX_PAYLOAD_BYTES:
			raise BackupError(_TOO_LARGE_EXPORT_MESSAGE, "too_large")
		try:
			envelope = backup_crypto.encrypt_bytes(payload, passphrase)
		except CryptoError as error:
			raise BackupError(str(error), error.code) from error
	_atomic_write(out_path, lambda handle: handle.write(envelope), what="the backup file")
	return out_path


def _validate_manifest(manifest) -> dict:
	if not isinstance(manifest, dict):
		raise BackupError("Backup manifest is missing or damaged.", "invalid_manifest")
	version = manifest.get("format_version")
	if not isinstance(version, int):
		raise BackupError("Backup manifest is missing its format version.", "invalid_manifest")
	if version > FORMAT_VERSION:
		raise BackupError(
			f"This backup uses a newer format (version {version}). Update the app before restoring it.",
			"unsupported_version",
		)
	if version != FORMAT_VERSION:
		raise BackupError(f"Backup format version {version} is not supported.", "unsupported_version")
	schema_version = manifest.get("db_schema_version")
	if not isinstance(schema_version, int):
		raise BackupError("Backup manifest is missing its database version.", "invalid_manifest")
	if schema_version > database.SCHEMA_VERSION:
		raise BackupError(_NEWER_APP_MESSAGE, "unsupported_version")
	if not isinstance(manifest.get("includes_pdfs"), bool):
		raise BackupError("Backup manifest has an invalid PDF flag.", "invalid_manifest")
	if not isinstance(manifest.get("created_at"), str):
		raise BackupError("Backup manifest is missing its creation time.", "invalid_manifest")
	counts = manifest.get("counts")
	if not isinstance(counts, dict):
		raise BackupError("Backup manifest is missing its item counts.", "invalid_manifest")
	files = manifest.get("files")
	if not isinstance(files, dict) or _DB_ENTRY not in files:
		raise BackupError("Backup manifest has no file list.", "invalid_manifest")
	if len(files) + 1 > MAX_FILE_COUNT:
		raise BackupError(_TOO_MANY_FILES_MESSAGE, "too_large")
	for name, digest in files.items():
		if not isinstance(name, str) or not isinstance(digest, str) or not _HEX64.match(digest):
			raise BackupError("Backup manifest has an invalid file entry.", "invalid_manifest")
		if not _data_arcname(name) or name == _MANIFEST_ENTRY:
			raise BackupError(_UNSAFE_PATH_MESSAGE, "unsafe_path")
	return manifest


def _extract_and_verify(payload: bytes, staging: Path) -> dict:
	staging_resolved = staging.resolve()
	assets_dir = staging / "assets"
	try:
		zf = zipfile.ZipFile(io.BytesIO(payload))
	except zipfile.BadZipFile as error:
		raise BackupError(_DAMAGED_DATA_MESSAGE, "tampered") from error
	with zf:
		infos = zf.infolist()
		if len(infos) > MAX_FILE_COUNT + 1:
			raise BackupError(_TOO_MANY_FILES_MESSAGE, "too_large")
		seen_names: set[str] = set()
		manifest_info = None
		total_size = 0
		for info in infos:
			name = info.filename
			if not _safe_zip_name(name.rstrip("/") if info.is_dir() else name):
				raise BackupError(_UNSAFE_PATH_MESSAGE, "unsafe_path")
			if name in seen_names:
				raise BackupError("Backup contains duplicate file paths.", "unsafe_path")
			seen_names.add(name)
			mode = (info.external_attr >> 16) & 0o170000
			if mode == stat.S_IFLNK:
				raise BackupError(_UNSAFE_PATH_MESSAGE, "unsafe_path")
			if info.is_dir():
				continue
			if name != _MANIFEST_ENTRY and not _data_arcname(name):
				raise BackupError(_UNSAFE_PATH_MESSAGE, "unsafe_path")
			total_size += max(0, int(info.file_size or 0))
			if total_size > MAX_UNCOMPRESSED_BYTES:
				raise BackupError(_TOO_LARGE_EXTRACT_MESSAGE, "too_large")
			if name == _MANIFEST_ENTRY:
				manifest_info = info
		if manifest_info is None:
			raise BackupError("Backup has no manifest.", "invalid_manifest")
		if int(manifest_info.file_size or 0) > MAX_MANIFEST_BYTES:
			raise BackupError("Backup manifest is too large.", "invalid_manifest")
		try:
			raw_manifest = json.loads(zf.read(_MANIFEST_ENTRY).decode("utf-8"))
		except (ValueError, UnicodeDecodeError) as error:
			raise BackupError("Backup manifest is damaged.", "invalid_manifest") from error
		manifest = _validate_manifest(raw_manifest)
		expected = set(manifest["files"].keys())
		data_names = {info.filename for info in infos if not info.is_dir() and info.filename != _MANIFEST_ENTRY}
		if data_names != expected:
			raise BackupError("Backup file list does not match its manifest.", "invalid_manifest")
		written = 0
		for info in infos:
			if info.is_dir() or info.filename == _MANIFEST_ENTRY:
				continue
			name = info.filename
			target = (staging / name).resolve()
			if not target.is_relative_to(staging_resolved):
				raise BackupError(_UNSAFE_PATH_MESSAGE, "unsafe_path")
			target.parent.mkdir(parents=True, exist_ok=True)
			digest = hashlib.sha256()
			try:
				with zf.open(info, "r") as src, target.open("wb") as dest:
					while True:
						chunk = src.read(1024 * 1024)
						if not chunk:
							break
						written += len(chunk)
						if written > MAX_UNCOMPRESSED_BYTES:
							raise BackupError(_TOO_LARGE_EXTRACT_MESSAGE, "too_large")
						digest.update(chunk)
						dest.write(chunk)
			except zipfile.BadZipFile as error:
				raise BackupError(_DAMAGED_DATA_MESSAGE, "tampered") from error
			if digest.hexdigest() != manifest["files"][name]:
				raise BackupError(f"Backup failed its integrity check for '{name}'.", "checksum")
	assets_dir.mkdir(parents=True, exist_ok=True)
	for folder in STANDARD_ASSET_FOLDERS:
		(assets_dir / folder).mkdir(parents=True, exist_ok=True)
	if manifest["includes_pdfs"]:
		(assets_dir / PDF_ARCHIVE_FOLDER).mkdir(parents=True, exist_ok=True)
	_check_database(staging / _DB_ENTRY)
	return manifest


def _check_database(db_file: Path) -> None:
	if not db_file.is_file():
		raise BackupError("Backup does not contain study progress.", "invalid_manifest")
	try:
		conn = sqlite3.connect(str(db_file))
	except sqlite3.DatabaseError as error:
		raise BackupError(_INVALID_DB_MESSAGE, "tampered") from error
	try:
		check = conn.execute("PRAGMA integrity_check").fetchone()
		if not check or str(check[0]).lower() != "ok":
			raise BackupError("Backup database is damaged.", "tampered")
		schema_version = int(conn.execute("PRAGMA user_version").fetchone()[0] or 0)
		if schema_version > database.SCHEMA_VERSION:
			raise BackupError(_NEWER_APP_MESSAGE, "unsupported_version")
		for table in ("courses", "materials"):
			conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
	except sqlite3.DatabaseError as error:
		raise BackupError(_INVALID_DB_MESSAGE, "tampered") from error
	finally:
		conn.close()


def preview_backup(
	backup_path: str | Path,
	password: str,
	*,
	db_path: str | Path | None = None,
) -> dict:
	if not isinstance(password, str) or not password:
		raise BackupError(_MISSING_PASSWORD_MESSAGE, "missing_password")
	payload = _decrypt_payload(backup_path, password)
	target_db = Path(db_path or database.DB_PATH)
	with tempfile.TemporaryDirectory(prefix="quizzhare_preview_") as tmp:
		manifest = _extract_and_verify(payload, Path(tmp))
	return {
		"manifest": manifest,
		"includes_pdfs": bool(manifest["includes_pdfs"]),
		"backup_counts": dict(manifest["counts"]),
		"current_counts": _live_counts(target_db),
		"file_count": len(manifest["files"]),
		"created_at": manifest["created_at"],
	}


def _path_rewrites(manifest: dict, staging: Path, assets_root: Path, key: str) -> tuple[dict[str, Path], dict[str, Path]]:
	by_original: dict[str, Path] = {}
	by_name: dict[str, Path] = {}
	entries = manifest.get(key)
	if not isinstance(entries, list):
		return by_original, by_name
	for entry in entries:
		if not isinstance(entry, dict):
			continue
		arc = entry.get("archive")
		original = entry.get("original")
		if not isinstance(arc, str) or not isinstance(original, str):
			continue
		if not arc.startswith("assets/") or not _data_arcname(arc) or not (staging / arc).is_file():
			continue
		live_file = assets_root / PurePosixPath(arc).relative_to("assets")
		by_original[_norm_path(original)] = live_file
		by_name.setdefault(Path(original).name.casefold(), live_file)
	return by_original, by_name


def _update_material_paths(staging: Path, mapping: dict[str, Path]) -> None:
	if not mapping:
		return
	conn = sqlite3.connect(str(staging / _DB_ENTRY))
	try:
		rows = conn.execute("SELECT id, file_path FROM materials").fetchall()
		for material_id, file_path in rows:
			if not str(file_path or "").strip():
				continue
			target = mapping.get(_norm_path(file_path))
			if target is not None:
				conn.execute("UPDATE materials SET file_path = ? WHERE id = ?", (str(target), int(material_id)))
		conn.commit()
	except sqlite3.DatabaseError:
		pass
	finally:
		conn.close()


def _apply_pdf_map(staging: Path, assets_root: Path, manifest: dict) -> None:
	by_original, by_name = _path_rewrites(manifest, staging, assets_root, "pdf_map")
	if not by_original:
		return

	def replacement(raw: str) -> Path | None:
		return by_original.get(_norm_path(raw)) or by_name.get(Path(raw).name.casefold())

	_update_material_paths(staging, by_original)

	reviewers_dir = staging / "assets" / "reviewers"
	for revx in sorted(reviewers_dir.glob("*.revx")):
		payload = _read_revx(revx)
		if payload is None:
			continue
		hint = _source_pdf_hint(payload)
		if not hint:
			continue
		target = replacement(hint)
		if target is None:
			continue
		try:
			relative = os.path.relpath(target, assets_root / "reviewers")
			payload["source_pdf"] = Path(relative).as_posix()
			revx.write_text(json.dumps(payload, indent=2), encoding="utf-8")
		except (OSError, ValueError):
			continue


def _migrate_database(target_db: Path) -> None:
	previous = database.DB_PATH
	database.DB_PATH = target_db
	try:
		database.initialize_database()
	finally:
		database.DB_PATH = previous
	conn = sqlite3.connect(str(target_db))
	try:
		check = conn.execute("PRAGMA integrity_check").fetchone()
		if not check or str(check[0]).lower() != "ok":
			raise BackupError("Restored database failed its integrity check.", "integrity_failed")
	finally:
		conn.close()


def _remove_db_sidecars(db_file: Path) -> None:
	for suffix in ("-wal", "-shm", "-journal"):
		sidecar = db_file.with_name(db_file.name + suffix)
		try:
			sidecar.unlink(missing_ok=True)
		except OSError:
			pass


def _remove_path(path: Path) -> None:
	if not path.exists() and not path.is_symlink():
		return
	if path.is_dir() and not path.is_symlink():
		shutil.rmtree(path)
	else:
		path.unlink()


def _swap_in(staging: Path, target_db: Path, assets_root: Path, include_pdfs: bool) -> None:
	_remove_db_sidecars(target_db)
	_atomic_copy_file(staging / _DB_ENTRY, target_db)
	assets_root.mkdir(parents=True, exist_ok=True)
	for folder in _asset_folders(include_pdfs):
		staged = staging / "assets" / folder
		staged.mkdir(parents=True, exist_ok=True)
		live = assets_root / folder
		tmp_dir = live.with_name(f".{live.name}.restore-tmp")
		if tmp_dir.exists():
			shutil.rmtree(tmp_dir, ignore_errors=True)
		shutil.copytree(staged, tmp_dir)
		_remove_path(live)
		os.replace(tmp_dir, live)


def _rollback(
	target_db: Path,
	assets_root: Path,
	rollback_dir: Path,
	include_pdfs: bool,
	original_db_existed: bool,
	original_folders: dict[str, bool],
) -> None:
	_remove_db_sidecars(target_db)
	try:
		if original_db_existed and (rollback_dir / _DB_ENTRY).is_file():
			_atomic_copy_file(rollback_dir / _DB_ENTRY, target_db)
		else:
			target_db.unlink(missing_ok=True)
	except (OSError, BackupError):
		pass
	for folder in _asset_folders(include_pdfs):
		live = assets_root / folder
		saved = rollback_dir / "assets" / folder
		try:
			_remove_path(live)
			if original_folders.get(folder) and saved.is_dir():
				shutil.copytree(saved, live)
		except OSError:
			pass


def _missing_pdf_titles(db_file: Path) -> list[str]:
	results: list[str] = []
	try:
		conn = sqlite3.connect(str(db_file))
	except sqlite3.DatabaseError:
		return results
	try:
		rows = conn.execute("SELECT title, file_path FROM materials").fetchall()
	except sqlite3.DatabaseError:
		rows = []
	finally:
		conn.close()
	for title, raw_path in rows:
		text = str(raw_path or "").strip()
		if not text:
			continue
		path = Path(text)
		suffix = path.suffix.lower()
		if suffix == ".pdf":
			if not path.is_file():
				results.append(str(title or path.name))
		elif suffix == ".revx" and path.is_file():
			payload = _read_revx(path)
			hint = _source_pdf_hint(payload) if payload is not None else ""
			if hint and _resolve_hint(path, hint) is None:
				results.append(str(title or path.stem))
	return results


def restore_backup(
	backup_path: str | Path,
	password: str,
	*,
	db_path: str | Path | None = None,
	assets_dir: str | Path | None = None,
) -> dict:
	if not isinstance(password, str) or not password:
		raise BackupError(_MISSING_PASSWORD_MESSAGE, "missing_password")
	target_db = Path(db_path or database.DB_PATH)
	assets_root = Path(assets_dir or _default_assets_dir())
	payload = _decrypt_payload(backup_path, password)

	target_db.parent.mkdir(parents=True, exist_ok=True)
	staging = Path(tempfile.mkdtemp(prefix=".quizzhare-restore-", dir=target_db.parent))
	rollback_dir = Path(tempfile.mkdtemp(prefix=".quizzhare-rollback-", dir=target_db.parent))
	swapped = False
	include_pdfs = False
	original_db_existed = target_db.is_file()
	original_folders: dict[str, bool] = {}
	try:
		manifest = _extract_and_verify(payload, staging)
		include_pdfs = bool(manifest["includes_pdfs"])
		folders = _asset_folders(include_pdfs)
		for folder in folders:
			original_folders[folder] = (assets_root / folder).exists()
		if original_db_existed:
			try:
				_snapshot_database(target_db, rollback_dir / _DB_ENTRY)
			except (OSError, sqlite3.DatabaseError) as error:
				raise BackupError(f"Could not create the safety copy: {error}", "snapshot_failed") from error
		for folder in folders:
			live = assets_root / folder
			if live.is_dir():
				shutil.copytree(live, rollback_dir / "assets" / folder)
		asset_original, _ = _path_rewrites(manifest, staging, assets_root, "asset_map")
		_update_material_paths(staging, asset_original)
		_apply_pdf_map(staging, assets_root, manifest)
		swapped = True
		_swap_in(staging, target_db, assets_root, include_pdfs)
		_migrate_database(target_db)
		return {
			"restored_files": sum(1 for name in manifest["files"] if name != _DB_ENTRY),
			"manifest": manifest,
			"includes_pdfs": include_pdfs,
			"missing_pdfs": _missing_pdf_titles(target_db),
		}
	except Exception as error:
		if swapped:
			_rollback(target_db, assets_root, rollback_dir, include_pdfs, original_db_existed, original_folders)
			code = error.code if isinstance(error, BackupError) else "restore_failed"
			raise BackupError(f"Restore failed and was rolled back: {error}", code) from error
		if isinstance(error, BackupError):
			raise
		raise BackupError(f"Restore failed: {error}", "restore_failed") from error
	finally:
		shutil.rmtree(staging, ignore_errors=True)
		shutil.rmtree(rollback_dir, ignore_errors=True)
