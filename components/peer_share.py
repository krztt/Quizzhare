"""Offline peer sharing packages (.qshare).

A share file is one compressed zip with a small manifest and the material
files. It can be copied to another learner by USB, chat, or any file
transfer. Import checks file checksums, skips duplicates, reuses or creates
the course, and registers the material in the local library.
"""

from datetime import datetime, timezone
import hashlib
import io
import json
from pathlib import Path
import tempfile
import zipfile

import database
from file_handler import sanitize_filename, unique_file_path

SHARE_EXT = ".qshare"
SHARE_FORMAT = "quizzhare-share"
SHARE_VERSION = 1


class ShareError(ValueError):
	pass


def _default_asset_dir(name: str) -> Path:
	return Path(__file__).parent.parent / "assets" / name


def _sha256(data: bytes) -> str:
	return hashlib.sha256(data).hexdigest()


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


def create_share_file(output_path: str | Path, items: list[dict]) -> Path:
	"""Pack one or more materials into a compressed, checksummed share file.

	Each item needs: title, material_type, file_path, and optional course_name.
	"""
	if not items:
		raise ShareError("Choose at least one material to share.")
	buffer = io.BytesIO()
	entries: list[dict] = []
	with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
		for index, item in enumerate(items, start=1):
			title = str(item.get("title") or "Untitled").strip() or "Untitled"
			mtype = str(item.get("material_type") or "reviewer").strip().lower()
			source = Path(str(item.get("file_path") or "").strip())
			if not source.is_file():
				raise ShareError(f"File for '{title}' was not found.")
			members = [source]
			if source.suffix.lower() == ".pdf":
				companion = source.with_suffix(".revx")
				if companion.is_file():
					members.append(companion)
			arcnames: list[str] = []
			hashes: dict[str, str] = {}
			for member in members:
				arc = f"files/{index:03d}_{sanitize_filename(member.name, 'file')}"
				data = member.read_bytes()
				zf.writestr(arc, data)
				arcnames.append(arc)
				hashes[arc] = _sha256(data)
			entries.append({
				"title": title,
				"material_type": mtype,
				"course_name": str(item.get("course_name") or "").strip(),
				"primary": arcnames[0],
				"files": arcnames,
				"hashes": hashes,
				"bytes": sum(member.stat().st_size for member in members),
			})
		manifest = {
			"format": SHARE_FORMAT,
			"version": SHARE_VERSION,
			"created_at": datetime.now(timezone.utc).isoformat(),
			"items": entries,
		}
		zf.writestr("manifest.json", json.dumps(manifest, indent=2))
	out_path = Path(output_path)
	_atomic_write(out_path, buffer.getvalue())
	return out_path


def read_share_manifest(path: str | Path) -> dict:
	share_path = Path(path)
	if not share_path.is_file():
		raise ShareError("Share file was not found.")
	try:
		with zipfile.ZipFile(share_path) as zf:
			manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
	except (OSError, zipfile.BadZipFile, KeyError, ValueError, UnicodeDecodeError) as error:
		raise ShareError("This is not a valid Quizzhare share file.") from error
	if not isinstance(manifest, dict) or manifest.get("format") != SHARE_FORMAT:
		raise ShareError("This is not a valid Quizzhare share file.")
	if manifest.get("version") != SHARE_VERSION:
		raise ShareError("This share file needs a newer app version.")
	items = manifest.get("items")
	if not isinstance(items, list) or not items:
		raise ShareError("This share file has no materials.")
	return manifest


def inspect_share_file(path: str | Path) -> list[dict]:
	"""Return a short display list of the materials inside a share file."""
	manifest = read_share_manifest(path)
	return [
		{
			"title": str(item.get("title") or "Untitled"),
			"material_type": str(item.get("material_type") or "reviewer"),
			"course_name": str(item.get("course_name") or "").strip(),
			"bytes": int(item.get("bytes") or 0),
		}
		for item in manifest["items"]
		if isinstance(item, dict)
	]


def _existing_hashes() -> set[str]:
	"""Hashes of library files already registered, used to skip duplicates."""
	hashes: set[str] = set()
	for row in database.get_materials():
		file_path = str(row[4] or "").strip()
		if not file_path:
			continue
		primary = Path(file_path)
		for candidate in (primary, primary.with_suffix(".revx")):
			try:
				if candidate.is_file():
					hashes.add(_sha256(candidate.read_bytes()))
			except OSError:
				continue
	return hashes


def _resolve_course(course_name: str) -> int | None:
	clean = (course_name or "").strip()
	if not clean:
		return None
	for row in database.get_courses():
		if str(row[1] or "").strip().casefold() == clean.casefold():
			return int(row[0])
	try:
		return database.add_course(clean)
	except Exception:
		return None


def import_share_file(
	path: str | Path,
	*,
	reviewers_dir: str | Path | None = None,
	quizzes_dir: str | Path | None = None,
	imports_dir: str | Path | None = None,
) -> dict:
	"""Import materials from a share file into the local library."""
	share_path = Path(path)
	manifest = read_share_manifest(share_path)
	reviewers_root = Path(reviewers_dir or _default_asset_dir("reviewers"))
	quizzes_root = Path(quizzes_dir or _default_asset_dir("quizzes"))
	imports_root = Path(imports_dir or _default_asset_dir("imports"))
	known_hashes = _existing_hashes()
	imported: list[dict] = []
	skipped: list[str] = []

	with zipfile.ZipFile(share_path) as zf:
		names = set(zf.namelist())
		for item in manifest["items"]:
			if not isinstance(item, dict):
				continue
			title = str(item.get("title") or "Untitled").strip() or "Untitled"
			mtype = str(item.get("material_type") or "reviewer").strip().lower()
			course_name = str(item.get("course_name") or "").strip()
			primary = str(item.get("primary") or "")
			if primary not in names:
				skipped.append(f"{title} (missing file)")
				continue
			data = zf.read(primary)
			digest = _sha256(data)
			expected = str((item.get("hashes") or {}).get(primary) or "")
			if expected and digest != expected:
				skipped.append(f"{title} (checksum mismatch)")
				continue
			if digest in known_hashes:
				skipped.append(f"{title} (already in library)")
				continue

			suffix = Path(primary).suffix.lower()
			if not suffix:
				suffix = ".json" if mtype == "quiz" else ".revx"
			if mtype == "quiz" or suffix == ".json":
				mtype = "quiz"
				dest_dir = quizzes_root
			elif suffix == ".pdf":
				dest_dir = imports_root
			else:
				dest_dir = reviewers_root
			dest = unique_file_path(dest_dir, title, suffix, fallback="shared")
			dest.parent.mkdir(parents=True, exist_ok=True)
			dest.write_bytes(data)
			known_hashes.add(digest)

			if suffix == ".pdf":
				for arc in item.get("files") or []:
					if arc in names and str(arc).lower().endswith(".revx"):
						companion = zf.read(arc)
						dest.with_suffix(".revx").write_bytes(companion)
						known_hashes.add(_sha256(companion))
						break

			course_id = _resolve_course(course_name)
			material_id = database.add_material(
				course_id,
				title,
				"quiz" if mtype == "quiz" else "reviewer",
				str(dest),
			)
			imported.append({
				"material_id": material_id,
				"title": title,
				"material_type": "quiz" if mtype == "quiz" else "reviewer",
				"path": str(dest),
			})

	return {"imported": imported, "skipped": skipped}
