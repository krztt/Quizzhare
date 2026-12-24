import io
import json
import re
import shutil
import tempfile
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

REVX_VERSION = 3
HIGHLIGHT_COLORS = ("yellow", "green", "pink", "blue")
SUPPORTED_REVIEW_MODES = ("page", "study", "cloze", "cornell", "cards", "blurt", "feynman", "sq3r")
POMODORO_PRESETS = {
	"25/5": (25, 5),
	"15/3": (15, 3),
	"50/10": (50, 10),
}
_PDF_RENDER_LOCK = threading.Lock()


def new_id(prefix: str) -> str:
	return f"{prefix}-{uuid.uuid4().hex[:10]}"


_WIN_RESERVED = frozenset(
	{"CON", "PRN", "AUX", "NUL"}
	| {f"COM{i}" for i in range(1, 10)}
	| {f"LPT{i}" for i in range(1, 10)}
)


def sanitize_filename(name: str, fallback: str = "Untitled") -> str:
	"""Strip filesystem-unsafe characters from a display title."""
	text = re.sub(r"[\x00-\x1f]+", "", (name or "").strip())
	cleaned = re.sub(r'[<>:"/\\|?*]+', "-", text).strip(" .")
	if not cleaned:
		return fallback
	stem, suffix = Path(cleaned).stem.rstrip(". "), Path(cleaned).suffix
	if stem.upper() in _WIN_RESERVED:
		stem = f"_{stem}"
	stem = stem[:100].rstrip(". ") or "file"
	return f"{stem}{suffix}"


def unique_file_path(directory: Path, title: str, suffix: str, fallback: str = "Untitled") -> Path:
	"""Return a non-colliding path inside directory using numeric suffixes."""
	directory.mkdir(parents=True, exist_ok=True)
	normalized_suffix = suffix if not suffix or suffix.startswith(".") else f".{suffix}"
	stem = sanitize_filename(title, fallback=fallback)
	candidate = directory / f"{stem}{normalized_suffix}"
	counter = 2
	while candidate.exists():
		candidate = directory / f"{stem}-{counter}{normalized_suffix}"
		counter += 1
	return candidate


def _unique_destination(dest_dir: Path, filename: str, has_companion: bool) -> Path:
	"""Return a free destination path whose .revx sidecar slot is also free."""
	dest_dir.mkdir(parents=True, exist_ok=True)
	base = Path(filename)
	stem, suffix = base.stem, base.suffix
	counter = 1
	while True:
		name = f"{stem}{suffix}" if counter == 1 else f"{stem}-{counter}{suffix}"
		candidate = dest_dir / name
		companion_free = not candidate.with_suffix(".revx").exists()
		if not candidate.exists() and companion_free:
			return candidate
		counter += 1


def copy_into_storage(
	source_path: str,
	target_dir: Path,
	title: str | None = None,
	managed_root: Path | None = None,
) -> Path:
	"""Copy an imported file into app storage unless it is already inside managed_root."""
	source = Path(source_path).resolve()
	root = (managed_root or target_dir).resolve()
	if source.is_relative_to(root):
		return source
	suffix = source.suffix.lower()
	stem = sanitize_filename(title or source.stem, fallback=source.stem or "Imported")
	destination = _unique_destination(target_dir, f"{stem}{suffix}", suffix == ".pdf")
	shutil.copy2(source, destination)
	if suffix == ".pdf":
		companion = source.with_suffix(".revx")
		if companion.exists():
			companion_dest = destination.with_suffix(".revx")
			shutil.copy2(companion, companion_dest)
	return destination


def _atomic_write_text(path: Path, text: str) -> None:
	path.parent.mkdir(parents=True, exist_ok=True)
	tmp_path: Path | None = None
	try:
		with tempfile.NamedTemporaryFile(
			"w",
			encoding="utf-8",
			dir=path.parent,
			prefix=f".{path.name}.",
			suffix=".tmp",
			delete=False,
		) as handle:
			tmp_path = Path(handle.name)
			handle.write(text)
		tmp_path.replace(path)
	except Exception:
		if tmp_path is not None:
			try:
				tmp_path.unlink(missing_ok=True)
			except OSError:
				pass
		raise


def extract_page_paragraphs(page_text: str) -> list[str]:
	"""Normalize PDF line breaks into non-empty lines while keeping page text readable."""
	cleaned = (page_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
	if not cleaned:
		return ["No selectable text found on this page. Switch to Page View to read it."]
	paragraphs = [part.strip() for part in cleaned.splitlines() if part.strip()]
	return paragraphs or ["No selectable text found on this page. Switch to Page View to read it."]


def paginate_pdf_pages(page_texts: list[str]) -> list["DocumentSection"]:
	"""Convert extracted PDF pages into 1-to-1 numbered sections."""
	if not page_texts:
		return [DocumentSection("Page 1", ["No readable pages found."], page_number=1)]
	return [
		DocumentSection(f"Page {page_num}", extract_page_paragraphs(text), page_number=page_num)
		for page_num, text in enumerate(page_texts, start=1)
	]


def flatten_pdf_pages_to_document(page_texts: list[str]) -> list["DocumentSection"]:
	"""Legacy helper kept for compatibility; preserves a single section view."""
	paragraphs: list[str] = []
	for page_text in page_texts:
		cleaned = (page_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
		if not cleaned:
			continue
		paragraphs.extend(part.strip() for part in cleaned.splitlines() if part.strip())
	if not paragraphs:
		return [DocumentSection("Document", ["No readable text was found."])]
	return [DocumentSection("Document", paragraphs)]


def annotation_key_for_text(text: str) -> str:
	"""Normalize selected text for legacy v1 annotation keys."""
	return " ".join((text or "").split()).strip()


def python_index_from_utf16_offset(text: str, offset: int) -> int:
	"""Convert a Flutter UTF-16 selection offset to a Python string index."""
	if offset <= 0:
		return 0
	consumed = 0
	for index, character in enumerate(text):
		if consumed >= offset:
			return index
		consumed += 2 if ord(character) > 0xFFFF else 1
	return len(text)


def normalize_annotation_map(values: dict[str, str] | Any, content: list[str] | None = None) -> dict[str, str]:
	"""Convert legacy numeric review keys to the visible text they annotate."""
	if not isinstance(values, dict):
		return {}
	content_keys = {annotation_key_for_text(line) for line in content} if content else set()
	normalized: dict[str, str] = {}
	for raw_key, raw_value in values.items():
		key_text = annotation_key_for_text(str(raw_key))
		if key_text.isdigit() and content and key_text not in content_keys:
			index = int(key_text) - 1
			if 0 <= index < len(content):
				key_text = annotation_key_for_text(content[index])
		if key_text:
			normalized[key_text] = str(raw_value)
	return normalized


@dataclass
class HighlightEntry:
	id: str = field(default_factory=lambda: new_id("hl"))
	line_id: str = ""
	start: int | None = None
	end: int | None = None
	color: str = "yellow"
	note: str = ""
	quote: str = ""

	@property
	def is_full_line(self) -> bool:
		return self.start is None or self.end is None


@dataclass
class Flashcard:
	id: str = field(default_factory=lambda: new_id("card"))
	front: str = ""
	back: str = ""
	section_id: str = ""
	line_id: str = ""
	source_entry_id: str = ""
	tags: list[str] = field(default_factory=list)


@dataclass
class DocumentSection:
	heading: str
	content: list[str]
	notes: dict[str, str] = field(default_factory=dict)
	highlights: set[str] = field(default_factory=set)
	highlight_ranges: dict[str, list[tuple[int, int]]] = field(default_factory=dict)
	id: str = ""
	page_number: int | None = None
	line_ids: list[str] = field(default_factory=list)
	entries: list[HighlightEntry] = field(default_factory=list)
	cue_questions: list[str] = field(default_factory=list)
	summary: str = ""
	feynman_explanation: str = ""
	gap_flags: list[str] = field(default_factory=list)

	def __post_init__(self):
		if not self.id:
			self.id = new_id("sec")
		self.content = [str(item) for item in self.content] if self.content else [""]
		self.ensure_line_ids()

	def ensure_line_ids(self):
		if len(self.line_ids) < len(self.content):
			self.line_ids.extend(new_id("ln") for _ in range(len(self.content) - len(self.line_ids)))
		elif len(self.line_ids) > len(self.content):
			self.line_ids = self.line_ids[:len(self.content)]
		seen: set[str] = set()
		for idx, lid in enumerate(self.line_ids):
			if not lid or lid in seen:
				lid = new_id("ln")
				self.line_ids[idx] = lid
			seen.add(lid)

	def line_index_by_id(self, line_id: str) -> int | None:
		try:
			return self.line_ids.index(line_id)
		except ValueError:
			return None

	def entries_for_line(self, line_id: str) -> list[HighlightEntry]:
		return [entry for entry in self.entries if entry.line_id == line_id]

	def sync_legacy_fields(self):
		self.ensure_line_ids()
		self.notes = {}
		self.highlights = set()
		self.highlight_ranges = {}
		id_to_idx = {lid: i for i, lid in enumerate(self.line_ids)}
		for entry in self.entries:
			idx = id_to_idx.get(entry.line_id)
			if idx is None:
				continue
			line_text = self.content[idx]
			if entry.is_full_line:
				key = annotation_key_for_text(line_text) or f"line-{idx + 1}"
				self.highlights.add(key)
				if entry.note.strip():
					self.notes[key] = entry.note
			elif entry.start is not None and entry.end is not None:
				self.highlight_ranges.setdefault(str(idx + 1), []).append((entry.start, entry.end))


@dataclass
class ParsedDocument:
	title: str
	file_type: str
	sections: list[DocumentSection]
	annotations: dict[str, dict[str, str]] = field(default_factory=dict)
	highlights: dict[str, set[str]] = field(default_factory=dict)
	source_path: str = ""
	source_pdf: str = ""
	bookmarks: list[int] = field(default_factory=list)
	page_notes: dict[str, str] = field(default_factory=dict)
	version: int = REVX_VERSION
	preferred_mode: str = "study"
	cards: list[Flashcard] = field(default_factory=list)
	pomodoro_preset: str = "25/5"

	def sync_annotations(self):
		self.annotations = {}
		self.highlights = {}
		for section in self.sections:
			section.sync_legacy_fields()
			self.annotations[section.id] = dict(section.notes)
			self.highlights[section.id] = set(section.highlights)

	def all_entries(self) -> list[tuple[DocumentSection, HighlightEntry]]:
		items: list[tuple[DocumentSection, HighlightEntry]] = []
		for section in self.sections:
			for entry in section.entries:
				items.append((section, entry))
		return items

	def annotation_count(self) -> int:
		return sum(len(section.entries) for section in self.sections) + sum(
			1 for value in self.page_notes.values() if str(value).strip()
		)

	@property
	def is_paginated(self) -> bool:
		return bool(self.sections) and all(section.page_number is not None for section in self.sections)

	def get_study_cards(self, include_highlights: bool = True) -> list[Flashcard]:
		"""Return manual cards plus deterministic virtual cards derived from highlights."""
		result = list(self.cards)
		if not include_highlights:
			return result
		linked_entry_ids = {card.source_entry_id for card in self.cards if card.source_entry_id}
		for section in self.sections:
			id_to_text = dict(zip(section.line_ids, section.content))
			for entry in section.entries:
				if entry.id in linked_entry_ids:
					continue
				line_text = id_to_text.get(entry.line_id, "")
				quote = (entry.quote or line_text).strip()
				if not quote:
					continue
				if entry.note.strip():
					front = entry.note.strip()
					back = quote
				elif not entry.is_full_line and line_text and entry.start is not None and entry.end is not None:
					front = (
						f"Fill in the blank ({section.heading}):\n"
						f"{line_text[:entry.start]}_____{line_text[entry.end:]}"
					)
					back = quote
				else:
					front = f"Recall the key point from {section.heading}:"
					back = quote
				result.append(Flashcard(
					id=f"hlcard-{entry.id}",
					front=front,
					back=back,
					section_id=section.id,
					line_id=entry.line_id,
					source_entry_id=entry.id,
					tags=[entry.color, section.heading],
				))
		return result


# ── PDF rendering & outline via pypdfium2 ───────────────────────────────────
def pdf_render_available() -> tuple[bool, str]:
	try:
		import pypdfium2  # noqa: F401
		from PIL import Image  # noqa: F401
		return True, ""
	except ImportError:
		return False, "Install pypdfium2 and pillow for Page View: pip install pypdfium2 pillow"


def get_pdf_page_count(pdf_path: str) -> int:
	with _PDF_RENDER_LOCK:
		import pypdfium2 as pdfium

		pdf = pdfium.PdfDocument(str(pdf_path))
		try:
			return len(pdf)
		finally:
			pdf.close()


def get_pdf_page_size(pdf_path: str, page_number: int) -> tuple[float, float]:
	with _PDF_RENDER_LOCK:
		import pypdfium2 as pdfium

		pdf = pdfium.PdfDocument(str(pdf_path))
		try:
			idx = max(0, min(page_number - 1, len(pdf) - 1))
			page = pdf[idx]
			try:
				return float(page.get_width()), float(page.get_height())
			finally:
				page.close()
		finally:
			pdf.close()


def get_pdf_outline(pdf_path: str, limit: int = 500) -> list[tuple[str, int]]:
	"""Return PDF bookmark outline entries as (title, 1-based page number)."""
	ok, _ = pdf_render_available()
	if not ok:
		return []
	results: list[tuple[str, int]] = []
	try:
		with _PDF_RENDER_LOCK:
			import pypdfium2 as pdfium

			pdf = pdfium.PdfDocument(str(pdf_path))
			try:
				for item in pdf.get_toc():
					if len(results) >= limit:
						break
					title = getattr(item, "title", None) or ""
					page_index = getattr(item, "page_index", None)
					level = int(getattr(item, "level", 0) or 0)
					if title.strip() and isinstance(page_index, int) and page_index >= 0:
						indent = "  " * min(level, 4)
						results.append((f"{indent}{title.strip()}", page_index + 1))
			finally:
				pdf.close()
	except Exception:
		return []
	return results


def render_pdf_page_png(pdf_path: str, page_number: int, scale: float = 1.5) -> bytes:
	"""Render a single 1-based PDF page to PNG bytes."""
	with _PDF_RENDER_LOCK:
		import pypdfium2 as pdfium

		pdf = pdfium.PdfDocument(str(pdf_path))
		try:
			if len(pdf) == 0:
				raise ValueError("PDF contains no pages.")
			idx = max(0, min(page_number - 1, len(pdf) - 1))
			page = pdf[idx]
			try:
				bitmap = page.render(scale=max(0.5, min(scale, 4.0)))
				try:
					pil_image = bitmap.to_pil()
					buffer = io.BytesIO()
					pil_image.save(buffer, format="PNG")
					return buffer.getvalue()
				finally:
					bitmap.close()
			finally:
				page.close()
		finally:
			pdf.close()


def resolve_source_pdf(file_path: str, reviewer_path: Path, document: ParsedDocument | None = None) -> Path | None:
	"""Find the backing PDF file for a reviewer, if one exists on disk."""
	candidates: list[Path] = []
	if file_path:
		source = Path(file_path)
		if source.suffix.lower() == ".pdf":
			candidates.append(source)
	if reviewer_path:
		candidates.append(reviewer_path.with_suffix(".pdf"))
	if document and document.source_pdf:
		hint = Path(document.source_pdf)
		if reviewer_path:
			candidates.append(reviewer_path.parent / hint.name)
			if not hint.is_absolute():
				candidates.append(reviewer_path.parent / hint)
			candidates.append(reviewer_path.parent.parent / "imports" / hint.name)
			candidates.append(reviewer_path.parent.parent / "exports" / hint.name)
		candidates.append(hint)
	for candidate in candidates:
		if candidate.suffix.lower() == ".pdf" and candidate.is_file():
			return candidate
	return None


# ── Quiz validation & persistence ───────────────────────────────────────────
def validate_question_dict(question: Any, index: int = 1) -> dict:
	if not isinstance(question, dict):
		raise ValueError(f"Question {index} must be an object.")
	question_type = question.get("type", "multiple_choice")
	question_text = question.get("question")
	if (
		not isinstance(question_text, str)
		or not question_text.strip()
		or question_type not in {"multiple_choice", "identification"}
	):
		raise ValueError(f"Question {index} needs text and a valid type.")
	raw_answer = question.get("answer")
	if not isinstance(raw_answer, str) or not raw_answer.strip():
		raise ValueError(f"Question {index} needs an answer.")
	answer = raw_answer.strip()
	normalized: dict[str, Any] = {
		key: value
		for key, value in question.items()
		if key not in {"type", "question", "answer", "options"}
	}
	normalized.update({
		"type": question_type,
		"question": question_text.strip(),
		"answer": answer,
	})
	if question_type == "multiple_choice":
		raw_options = question.get("options")
		if not isinstance(raw_options, list):
			raise ValueError(f"Question {index} needs at least two options.")
		options = [opt.strip() for opt in raw_options if isinstance(opt, str) and opt.strip()]
		if len(options) < 2:
			raise ValueError(f"Question {index} needs at least two non-empty options.")
		matched = next((opt for opt in options if opt.casefold() == answer.casefold()), None)
		if matched is None:
			raise ValueError(f"Question {index} needs an answer matching one of its options.")
		normalized["options"] = options
		normalized["answer"] = matched
	return normalized


def parse_quiz(file_path: str) -> dict:
	"""Load and validate the quiz format used by the quiz window."""
	path = Path(file_path)
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
	except json.JSONDecodeError as error:
		raise ValueError(f"Invalid quiz JSON in {path.name}: {error.msg}") from error

	if isinstance(data, list):
		data = {"title": path.stem, "questions": data}
	if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
		raise ValueError("A quiz must contain a questions list.")

	data["questions"] = [
		validate_question_dict(question, index)
		for index, question in enumerate(data["questions"], start=1)
	]
	raw_title = data.get("title")
	data["title"] = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else path.stem
	return data


def save_quiz(title: str, questions: list[dict], file_path: str) -> str:
	clean_title = (title or "").strip()
	if not clean_title:
		raise ValueError("Add a quiz title.")
	validated = [validate_question_dict(q, i) for i, q in enumerate(questions, start=1)]
	path = Path(file_path)
	_atomic_write_text(
		path,
		json.dumps({"title": clean_title, "questions": validated}, indent=2),
	)
	return str(path)


def append_question_to_quiz(file_path: str, question_data: dict) -> dict:
	quiz = parse_quiz(file_path)
	new_q = validate_question_dict(question_data, len(quiz["questions"]) + 1)
	quiz["questions"].append(new_q)
	_atomic_write_text(Path(file_path), json.dumps(quiz, indent=2))
	return quiz


# ── Document parsing & .revx v3 serialization ───────────────────────────────
def parse_document(file_path: str) -> ParsedDocument:
	"""Parse a supported reviewer file into display-ready sections."""
	path = Path(file_path)
	suffix = path.suffix.lower()

	if suffix in {".json", ".revx"}:
		return _parse_json_document(path)
	if suffix == ".pdf":
		return _parse_pdf_document(path)
	raise ValueError(f"Unsupported file type: {suffix or 'unknown'}")


def _parse_revx_v2_or_v3(path: Path, data: dict) -> ParsedDocument:
	sections: list[DocumentSection] = []
	for index, section_data in enumerate(data.get("sections", []), start=1):
		if not isinstance(section_data, dict):
			continue
		section_id = str(section_data.get("id") or new_id("sec"))
		heading = str(section_data.get("heading") or f"Section {index}")
		raw_page_num = section_data.get("page_number")
		page_number = raw_page_num if isinstance(raw_page_num, int) and raw_page_num > 0 else None

		content: list[str] = []
		line_ids: list[str] = []
		raw_lines = section_data.get("lines")
		if isinstance(raw_lines, list):
			for item in raw_lines:
				if isinstance(item, dict):
					line_ids.append(str(item.get("id") or new_id("ln")))
					content.append(str(item.get("text", "")))
				else:
					line_ids.append(new_id("ln"))
					content.append(str(item))
		else:
			raw_content = section_data.get("content") or [""]
			if isinstance(raw_content, str):
				raw_content = [raw_content]
			content = [str(item) for item in raw_content]
			line_ids = [new_id("ln") for _ in content]

		if not content:
			content = [""]
			line_ids = [new_id("ln")]

		section = DocumentSection(
			heading=heading,
			content=content,
			id=section_id,
			page_number=page_number,
			line_ids=line_ids,
		)
		id_to_text = dict(zip(section.line_ids, section.content))
		entries: list[HighlightEntry] = []
		raw_annotations = section_data.get("annotations")
		if isinstance(raw_annotations, list):
			for raw_entry in raw_annotations:
				if not isinstance(raw_entry, dict):
					continue
				lid = str(raw_entry.get("line_id") or "")
				if lid not in id_to_text:
					continue
				line_text = id_to_text[lid]
				start = raw_entry.get("start")
				end = raw_entry.get("end")
				if start is None or end is None:
					start = None
					end = None
				elif type(start) is int and type(end) is int and 0 <= start < end <= len(line_text):
					pass
				else:
					continue
				color = str(raw_entry.get("color") or "yellow").lower()
				if color not in HIGHLIGHT_COLORS:
					color = "yellow"
				note = str(raw_entry.get("note") or "")
				quote = str(raw_entry.get("quote") or "")
				if not quote:
					quote = line_text if start is None else line_text[start:end]
				entries.append(HighlightEntry(
					id=str(raw_entry.get("id") or new_id("hl")),
					line_id=lid,
					start=start,
					end=end,
					color=color,
					note=note,
					quote=quote,
				))
		section.entries = entries

		raw_cues = section_data.get("cue_questions")
		if isinstance(raw_cues, list):
			section.cue_questions = [str(item) for item in raw_cues if str(item).strip()]
		section.summary = str(section_data.get("summary") or "")
		section.feynman_explanation = str(section_data.get("feynman_explanation") or "")
		raw_gaps = section_data.get("gap_flags")
		if isinstance(raw_gaps, list):
			section.gap_flags = [str(item) for item in raw_gaps if str(item).strip()]

		sections.append(section)

	if not sections:
		sections = [DocumentSection("Content", ["Empty reviewer"])]

	raw_bookmarks = data.get("bookmarks")
	bookmarks = sorted({
		int(b) for b in (raw_bookmarks if isinstance(raw_bookmarks, list) else [])
		if type(b) is int and b > 0
	})
	raw_page_notes = data.get("page_notes")
	page_notes = {
		str(k): str(v)
		for k, v in (raw_page_notes.items() if isinstance(raw_page_notes, dict) else [])
		if str(k).isdigit() and str(v).strip()
	}

	preferred_mode = str(data.get("preferred_mode") or "study").lower()
	if preferred_mode not in SUPPORTED_REVIEW_MODES:
		preferred_mode = "study"
	pomodoro_preset = str(data.get("pomodoro_preset") or "25/5")

	cards: list[Flashcard] = []
	raw_cards = data.get("cards")
	if isinstance(raw_cards, list):
		for raw_card in raw_cards:
			if not isinstance(raw_card, dict):
				continue
			front = str(raw_card.get("front") or "").strip()
			back = str(raw_card.get("back") or "").strip()
			if not front or not back:
				continue
			raw_tags = raw_card.get("tags")
			tags = [str(tag) for tag in raw_tags if str(tag).strip()] if isinstance(raw_tags, list) else []
			cards.append(Flashcard(
				id=str(raw_card.get("id") or new_id("card")),
				front=front,
				back=back,
				section_id=str(raw_card.get("section_id") or ""),
				line_id=str(raw_card.get("line_id") or ""),
				source_entry_id=str(raw_card.get("source_entry_id") or ""),
				tags=tags,
			))

	title = str(data.get("title") or path.stem)
	source_pdf = str(data.get("source_pdf") or "")
	parsed = ParsedDocument(
		title=title,
		file_type=path.suffix.upper().lstrip("."),
		sections=sections,
		source_path=str(path),
		source_pdf=source_pdf,
		bookmarks=bookmarks,
		page_notes=page_notes,
		version=REVX_VERSION,
		preferred_mode=preferred_mode,
		cards=cards,
		pomodoro_preset=pomodoro_preset,
	)
	parsed.sync_annotations()
	return parsed


def _parse_json_document(path: Path) -> ParsedDocument:
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
	except json.JSONDecodeError as error:
		raise ValueError(f"Invalid JSON in {path.name}: {error.msg}") from error

	if isinstance(data, dict) and data.get("version") in (2, 3) and isinstance(data.get("sections"), list):
		return _parse_revx_v2_or_v3(path, data)

	# Legacy v1 .revx / generic JSON -> migrate cleanly into v3
	if isinstance(data, dict) and isinstance(data.get("sections"), list):
		sections = []
		for index, section_data in enumerate(data["sections"], start=1):
			if not isinstance(section_data, dict):
				continue
			heading = str(section_data.get("heading") or f"Section {index}")
			page_match = re.fullmatch(r"Page\s+(\d+)", heading.strip(), re.IGNORECASE)
			page_number = int(page_match.group(1)) if page_match else None

			content = section_data.get("content") or []
			if isinstance(content, str):
				content = [content]
			content = [str(item) for item in content] or ["Empty section"]
			notes = normalize_annotation_map(section_data.get("notes") or {}, content)
			highlights_raw = section_data.get("highlights") or []
			highlights: set[str] = set()
			if isinstance(highlights_raw, str):
				highlights = {annotation_key_for_text(highlights_raw)}
			elif isinstance(highlights_raw, (list, tuple, set)):
				highlights = {annotation_key_for_text(str(item)) for item in highlights_raw if str(item).strip()}
			if highlights:
				content_keys = {annotation_key_for_text(line) for line in content}
				highlights = {
					annotation_key_for_text(content[int(item) - 1])
					if item.isdigit() and item not in content_keys and 0 < int(item) <= len(content)
					else item
					for item in highlights
				}
			highlight_ranges: dict[str, list[tuple[int, int]]] = {}
			raw_highlight_ranges = section_data.get("highlight_ranges")
			if not isinstance(raw_highlight_ranges, dict):
				raw_highlight_ranges = {}
			for raw_line_number, raw_ranges in raw_highlight_ranges.items():
				if not str(raw_line_number).isdigit():
					continue
				line_number = int(raw_line_number)
				if not 0 < line_number <= len(content) or not isinstance(raw_ranges, list):
					continue
				line = content[line_number - 1]
				valid_ranges = []
				for raw_range in raw_ranges:
					if not isinstance(raw_range, list) or len(raw_range) != 2:
						continue
					start, end = raw_range
					if type(start) is int and type(end) is int and 0 <= start < end <= len(line):
						valid_ranges.append((start, end))
				if valid_ranges:
					highlight_ranges[str(line_number)] = valid_ranges

			section = DocumentSection(
				heading=heading,
				content=content,
				notes=notes,
				highlights=highlights,
				highlight_ranges=highlight_ranges,
				page_number=page_number,
			)
			entries: list[HighlightEntry] = []
			for idx, line in enumerate(section.content):
				lid = section.line_ids[idx]
				line_key = annotation_key_for_text(line) or f"line-{idx + 1}"
				if line_key in highlights or line_key in notes:
					entries.append(HighlightEntry(
						line_id=lid,
						color="yellow",
						note=notes.get(line_key, ""),
						quote=line,
					))
				for start, end in highlight_ranges.get(str(idx + 1), []):
					entries.append(HighlightEntry(
						line_id=lid,
						start=start,
						end=end,
						color="yellow",
						quote=line[start:end],
					))
			section.entries = entries
			sections.append(section)
		if not sections:
			sections = [DocumentSection("Content", ["Empty reviewer"])]
	else:
		sections = _organize_value(data)

	title = str(data.get("title", path.stem)) if isinstance(data, dict) else path.stem
	parsed = ParsedDocument(title, path.suffix.upper().lstrip("."), sections, source_path=str(path))
	parsed.sync_annotations()
	return parsed


def _parse_pdf_document(path: Path) -> ParsedDocument:
	page_texts: list[str] = []
	try:
		import pypdfium2 as pdfium
	except ImportError:
		try:
			from pypdf import PdfReader
		except ImportError as error:
			raise ValueError("PDF support requires 'pypdfium2' (recommended) or 'pypdf'.") from error
		try:
			reader = PdfReader(str(path))
			page_texts = [(page.extract_text() or "") for page in reader.pages]
		except Exception as error:
			raise ValueError(f"Could not read PDF {path.name}: {error}") from error
	else:
		try:
			with _PDF_RENDER_LOCK:
				pdf = pdfium.PdfDocument(str(path))
				try:
					for index in range(len(pdf)):
						page = pdf[index]
						textpage = page.get_textpage()
						try:
							page_texts.append(textpage.get_text_range() or "")
						finally:
							textpage.close()
							page.close()
				finally:
					pdf.close()
		except Exception as error:
			raise ValueError(f"Could not read PDF {path.name}: {error}") from error

	sections = paginate_pdf_pages(page_texts)
	parsed = ParsedDocument(
		title=path.stem,
		file_type="PDF",
		sections=sections,
		source_path=str(path),
		source_pdf=path.name,
	)
	parsed.sync_annotations()
	return parsed


def _organize_value(value: Any, heading: str = "Content") -> list[DocumentSection]:
	if isinstance(value, dict):
		sections = []
		scalar_lines = []
		for key, child in value.items():
			if isinstance(child, (dict, list)):
				sections.extend(_organize_value(child, str(key)))
			else:
				scalar_lines.append(f"{key}: {child}")
		if scalar_lines:
			sections.insert(0, DocumentSection(heading, scalar_lines))
		return sections or [DocumentSection(heading, ["Empty section"])]

	if isinstance(value, list):
		sections = []
		for index, child in enumerate(value, start=1):
			if isinstance(child, (dict, list)):
				sections.extend(_organize_value(child, f"Item {index}"))
			else:
				sections.append(DocumentSection(heading, [f"{index}. {child}"]))
		return sections or [DocumentSection(heading, ["Empty list"])]

	return [DocumentSection(heading, [str(value)])]


def build_reviewer_payload(document: ParsedDocument) -> dict:
	"""Serialize a document into the versioned .revx v3 JSON payload."""
	sections = []
	for section in document.sections:
		section.ensure_line_ids()
		valid_ids = set(section.line_ids)
		sections.append({
			"id": section.id,
			"heading": section.heading,
			"page_number": section.page_number,
			"lines": [
				{"id": lid, "text": text}
				for lid, text in zip(section.line_ids, section.content)
			],
			"annotations": [
				{
					"id": entry.id,
					"line_id": entry.line_id,
					"start": entry.start,
					"end": entry.end,
					"color": entry.color if entry.color in HIGHLIGHT_COLORS else "yellow",
					"note": entry.note,
					"quote": entry.quote,
				}
				for entry in section.entries
				if entry.line_id in valid_ids
			],
			"cue_questions": [str(item).strip() for item in section.cue_questions if str(item).strip()],
			"summary": section.summary,
			"feynman_explanation": section.feynman_explanation,
			"gap_flags": [str(item).strip() for item in section.gap_flags if str(item).strip()],
		})
	return {
		"version": REVX_VERSION,
		"title": document.title,
		"source_pdf": document.source_pdf,
		"preferred_mode": document.preferred_mode if document.preferred_mode in SUPPORTED_REVIEW_MODES else "study",
		"pomodoro_preset": document.pomodoro_preset or "25/5",
		"bookmarks": sorted({int(p) for p in document.bookmarks if type(p) is int and p > 0}),
		"page_notes": {
			str(k): str(v).strip()
			for k, v in document.page_notes.items()
			if str(k).isdigit() and str(v).strip()
		},
		"cards": [
			{
				"id": card.id,
				"front": card.front,
				"back": card.back,
				"section_id": card.section_id,
				"line_id": card.line_id,
				"source_entry_id": card.source_entry_id,
				"tags": [str(tag) for tag in card.tags if str(tag).strip()],
			}
			for card in document.cards
			if card.front.strip() and card.back.strip()
		],
		"sections": sections,
	}


def save_reviewer(document: ParsedDocument, file_path: str) -> str:
	path = Path(file_path)
	_atomic_write_text(path, json.dumps(build_reviewer_payload(document), indent=2))
	document.source_path = str(path)
	document.version = REVX_VERSION
	return str(path)