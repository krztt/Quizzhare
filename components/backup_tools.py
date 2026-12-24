"""Offline encrypted backups for study progress and library files.

Uses only the Python standard library: PBKDF2-HMAC-SHA256 derives two keys,
HMAC-SHA256 counter mode encrypts the payload, and HMAC-SHA256 authenticates
it (encrypt-then-MAC). A backup stores a consistent SQLite snapshot plus
selected asset folders inside one zip, then encrypts the zip.
"""

from datetime import datetime, timezone
import hashlib
import hmac
import io
import json
from pathlib import Path
import secrets
import shutil
import sqlite3
import tempfile
import zipfile

import database

BACKUP_EXT = ".qzb"
MAGIC = b"QZB1"
_SALT_BYTES = 16
_NONCE_BYTES = 16
_TAG_BYTES = 32
_PBKDF2_ITERATIONS = 200_000
_ASSET_FOLDERS = ("reviewers", "quizzes", "exports")


class BackupError(ValueError):
	pass


def _default_assets_dir() -> Path:
	return Path(__file__).parent.parent / "assets"


def _derive_keys(password: str, salt: bytes) -> tuple[bytes, bytes]:
	raw = hashlib.pbkdf2_hmac(
		"sha256",
		password.encode("utf-8"),
		salt,
		_PBKDF2_ITERATIONS,
		dklen=64,
	)
	return raw[:32], raw[32:]


def _keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
	out = bytearray()
	counter = 0
	while len(out) < length:
		out.extend(hmac.new(enc_key, nonce + counter.to_bytes(8, "big"), hashlib.sha256).digest())
		counter += 1
	return bytes(out[:length])


def _xor_bytes(data: bytes, stream: bytes) -> bytes:
	return bytes(a ^ b for a, b in zip(data, stream))


def encrypt_bytes(plaintext: bytes, password: str) -> bytes:
	if not password or len(password) < 4:
		raise BackupError("Use a password with at least 4 characters.")
	salt = secrets.token_bytes(_SALT_BYTES)
	nonce = secrets.token_bytes(_NONCE_BYTES)
	enc_key, mac_key = _derive_keys(password, salt)
	ciphertext = _xor_bytes(plaintext, _keystream(enc_key, nonce, len(plaintext)))
	tag = hmac.new(mac_key, MAGIC + salt + nonce + ciphertext, hashlib.sha256).digest()
	return MAGIC + salt + nonce + ciphertext + tag


def decrypt_bytes(blob: bytes, password: str) -> bytes:
	header_len = len(MAGIC) + _SALT_BYTES + _NONCE_BYTES + _TAG_BYTES
	if len(blob) < header_len or blob[:len(MAGIC)] != MAGIC:
		raise BackupError("This is not a Quizzhare encrypted backup file.")
	salt_start = len(MAGIC)
	nonce_start = salt_start + _SALT_BYTES
	data_start = nonce_start + _NONCE_BYTES
	salt = blob[salt_start:nonce_start]
	nonce = blob[nonce_start:data_start]
	ciphertext = blob[data_start:-_TAG_BYTES]
	tag = blob[-_TAG_BYTES:]
	enc_key, mac_key = _derive_keys(password, salt)
	expected = hmac.new(mac_key, MAGIC + salt + nonce + ciphertext, hashlib.sha256).digest()
	if not hmac.compare_digest(tag, expected):
		raise BackupError("Wrong password or damaged backup file.")
	return _xor_bytes(ciphertext, _keystream(enc_key, nonce, len(ciphertext)))


def _atomic_write(path: Path, data: bytes) -> None:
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
			handle.write(data)
		tmp_path.replace(path)
	except Exception:
		if tmp_path is not None:
			try:
				tmp_path.unlink(missing_ok=True)
			except OSError:
				pass
		raise


def _snapshot_database(db_path: Path, dest: Path) -> None:
	source = sqlite3.connect(str(db_path))
	try:
		target = sqlite3.connect(str(dest))
		try:
			source.backup(target)
		finally:
			target.close()
	finally:
		source.close()


def create_encrypted_backup(
	output_path: str | Path,
	password: str,
	*,
	db_path: str | Path | None = None,
	assets_dir: str | Path | None = None,
	include_reviewers: bool = True,
	include_exports: bool = False,
) -> Path:
	"""Create a password-protected backup file. Returns the output path."""
	if not password or len(password) < 4:
		raise BackupError("Use a password with at least 4 characters.")
	source_db = Path(db_path or database.DB_PATH)
	assets_root = Path(assets_dir or _default_assets_dir())
	if not source_db.is_file():
		raise BackupError("No study database found to back up.")

	manifest = {
		"format": "quizzhare-backup",
		"version": 1,
		"created_at": datetime.now(timezone.utc).isoformat(),
		"includes": {
			"database": True,
			"reviewers": bool(include_reviewers),
			"exports": bool(include_exports),
		},
	}
	folders: list[str] = []
	if include_reviewers:
		folders.extend(["reviewers", "quizzes"])
	if include_exports:
		folders.append("exports")

	buffer = io.BytesIO()
	with tempfile.TemporaryDirectory() as tmp:
		snapshot = Path(tmp) / "local_reviewer.db"
		_snapshot_database(source_db, snapshot)
		with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
			zf.write(snapshot, "local_reviewer.db")
			zf.writestr("manifest.json", json.dumps(manifest, indent=2))
			for folder in folders:
				folder_path = assets_root / folder
				if not folder_path.is_dir():
					continue
				for file in sorted(folder_path.rglob("*")):
					if not file.is_file() or file.name.startswith("."):
						continue
					arc = f"assets/{folder}/{file.relative_to(folder_path).as_posix()}"
					zf.write(file, arc)

	out_path = Path(output_path)
	_atomic_write(out_path, encrypt_bytes(buffer.getvalue(), password))
	return out_path


def restore_encrypted_backup(
	backup_path: str | Path,
	password: str,
	*,
	db_path: str | Path | None = None,
	assets_dir: str | Path | None = None,
	restore_files: bool = True,
) -> dict:
	"""Decrypt and restore a backup. Returns a summary of restored data."""
	path = Path(backup_path)
	if not path.is_file():
		raise BackupError("Backup file was not found.")
	if not password:
		raise BackupError("Enter the backup password.")
	payload = decrypt_bytes(path.read_bytes(), password)
	target_db = Path(db_path or database.DB_PATH)
	assets_root = Path(assets_dir or _default_assets_dir())

	try:
		zf = zipfile.ZipFile(io.BytesIO(payload))
	except zipfile.BadZipFile as error:
		raise BackupError("Backup data is damaged.") from error

	with zf:
		names = zf.namelist()
		for name in names:
			parts = Path(name).parts
			if name.startswith("/") or ".." in parts:
				raise BackupError("Backup contains unsafe file paths.")
		if "local_reviewer.db" not in names:
			raise BackupError("Backup does not contain study progress.")
		manifest: dict = {}
		if "manifest.json" in names:
			try:
				loaded = json.loads(zf.read("manifest.json").decode("utf-8"))
				manifest = loaded if isinstance(loaded, dict) else {}
			except (ValueError, UnicodeDecodeError):
				manifest = {}

		with tempfile.TemporaryDirectory() as tmp:
			db_tmp = Path(tmp) / "local_reviewer.db"
			db_tmp.write_bytes(zf.read("local_reviewer.db"))
			conn = sqlite3.connect(str(db_tmp))
			try:
				check = conn.execute("PRAGMA integrity_check").fetchone()
				if not check or str(check[0]).lower() != "ok":
					raise BackupError("Backup database is damaged.")
				conn.execute("SELECT COUNT(*) FROM materials").fetchone()
			except sqlite3.DatabaseError as error:
				raise BackupError("Backup database is not a valid Quizzhare database.") from error
			finally:
				conn.close()
			target_db.parent.mkdir(parents=True, exist_ok=True)
			if target_db.is_file():
				shutil.copy2(target_db, target_db.with_name(target_db.name + ".before-restore.bak"))
			shutil.copy2(db_tmp, target_db)

		restored_files = 0
		if restore_files:
			for name in names:
				parts = Path(name).parts
				if len(parts) < 3 or parts[0] != "assets" or parts[1] not in _ASSET_FOLDERS:
					continue
				dest = assets_root.joinpath(*parts[1:])
				dest.parent.mkdir(parents=True, exist_ok=True)
				dest.write_bytes(zf.read(name))
				restored_files += 1

	return {
		"database_path": str(target_db),
		"restored_files": restored_files,
		"manifest": manifest,
	}
