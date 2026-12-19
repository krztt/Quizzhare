import json
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

def sanitize_filename(name: str, fallback: str = "Untitled") -> str:
	"""Strip filesystem-unsafe characters from a display title."""
	cleaned = re.sub(r'[<>:"/\\|?*]+', "-", (name or "").strip()).strip(" .")
	return cleaned or fallback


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
	destination = unique_file_path(
		target_dir,
		title or source.stem,
		source.suffix.lower(),
		fallback=source.stem or "Imported",
	)
	shutil.copy2(source, destination)
	if source.suffix.lower() == ".pdf":
		companion = source.with_suffix(".revx")
		if companion.exists():
			shutil.copy2(companion, destination.with_suffix(".revx"))
	return destination

def flatten_pdf_pages_to_document(page_texts: list[str]) -> list["DocumentSection"]:
    """Convert PDF pages into a single flowing document section like a Word page."""
    paragraphs: list[str] = []
    for page_text in page_texts:
        cleaned = (page_text or "").strip()
        if not cleaned:
            continue
        page_paragraphs = [part.strip() for part in cleaned.splitlines() if part.strip()]
        if page_paragraphs:
            paragraphs.extend(page_paragraphs)
    if not paragraphs:
        return [DocumentSection("Document", ["No readable text was found."])]
    return [DocumentSection("Document", paragraphs)]


def annotation_key_for_text(text: str) -> str:
    """Normalize selected text so notes/highlights behave like Word annotations."""
    normalized = " ".join((text or "").split())
    return normalized.strip()


def python_index_from_utf16_offset(text: str, offset: int) -> int:
	"""Convert a Flutter UTF-16 selection offset to a Python string index."""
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
class DocumentSection:
	heading: str
	content: list[str]
	notes: dict[str, str] = field(default_factory=dict)
	highlights: set[str] = field(default_factory=set)
	highlight_ranges: dict[str, list[tuple[int, int]]] = field(default_factory=dict)


@dataclass
class ParsedDocument:
	title: str
	file_type: str
	sections: list[DocumentSection]
	annotations: dict[str, dict[str, str]] = field(default_factory=dict)
	highlights: dict[str, set[str]] = field(default_factory=dict)
	source_path: str = ""

	def sync_annotations(self):
		self.annotations = {}
		self.highlights = {}
		used_keys: set[str] = set()
		for section in self.sections:
			base = str(section.heading).strip() or "Untitled section"
			key = base
			suffix = 2
			while key in used_keys:
				key = f"{base} ({suffix})"
				suffix += 1
			used_keys.add(key)
			self.annotations[key] = dict(section.notes)
			self.highlights[key] = set(section.highlights)


def parse_quiz(file_path: str) -> dict:
	"""Load and validate the quiz format used by the quiz window."""
	path = Path(file_path)
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
	except json.JSONDecodeError as error:
		raise ValueError(f"Invalid quiz JSON in {path.name}: {error.msg}") from error

	if not isinstance(data, dict) or not isinstance(data.get("questions"), list):
		raise ValueError("A quiz must contain a questions list.")
	if not data["questions"]:
		raise ValueError("A quiz must contain at least one question.")

	for index, question in enumerate(data["questions"], start=1):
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
			question["options"] = options
			question["answer"] = matched
		else:
			question["answer"] = answer
		question["question"] = question_text.strip()
		question["type"] = question_type

	raw_title = data.get("title")
	data["title"] = raw_title.strip() if isinstance(raw_title, str) and raw_title.strip() else path.stem
	return data

def parse_document(file_path: str) -> ParsedDocument:
	"""Parse a supported reviewer file into display-ready sections."""
	path = Path(file_path)
	suffix = path.suffix.lower()

	if suffix in {".json", ".revx"}:
		return _parse_json_document(path)
	if suffix == ".pdf":
		return _parse_pdf_document(path)
	raise ValueError(f"Unsupported file type: {suffix or 'unknown'}")


def _parse_json_document(path: Path) -> ParsedDocument:
	try:
		data = json.loads(path.read_text(encoding="utf-8"))
	except json.JSONDecodeError as error:
		raise ValueError(f"Invalid JSON in {path.name}: {error.msg}") from error

	sections = _organize_value(data)
	if isinstance(data, dict) and isinstance(data.get("sections"), list):
		sections = []
		for index, section_data in enumerate(data["sections"], start=1):
			if not isinstance(section_data, dict):
				continue
			heading = str(section_data.get("heading") or f"Section {index}")
			content = section_data.get("content") or []
			if isinstance(content, str):
				content = [content]
			content = [str(item) for item in content]
			notes = normalize_annotation_map(section_data.get("notes") or {}, content)
			highlights_raw = section_data.get("highlights") or []
			highlights = set()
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
			highlight_ranges = {}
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
			sections.append(DocumentSection(
				heading,
				content or ["Empty section"],
				notes=notes,
				highlights=highlights,
				highlight_ranges=highlight_ranges,
			))
		if not sections:
			sections = [DocumentSection("Content", ["Empty reviewer"])]

	title = str(data.get("title", path.stem)) if isinstance(data, dict) else path.stem
	parsed = ParsedDocument(title, path.suffix.upper().lstrip("."), sections, source_path=str(path))
	parsed.sync_annotations()
	return parsed


def _parse_pdf_document(path: Path) -> ParsedDocument:
	try:
		from pypdf import PdfReader
	except ImportError as error:
		raise ValueError("PDF support requires the 'pypdf' package.") from error

	reader = PdfReader(str(path))
	page_texts = []
	for page in reader.pages:
		text = (page.extract_text() or "").strip()
		if text:
			page_texts.append(text)
		

	sections = flatten_pdf_pages_to_document(page_texts)
	parsed = ParsedDocument(path.stem, "PDF", sections, source_path=str(path))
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
	"""Serialize a document into a reviewer-ready JSON payload."""
	sections = []
	for section in document.sections:
		sections.append({
			"heading": section.heading,
			"content": section.content,
			"notes": section.notes,
			"highlights": sorted(section.highlights),
			"highlight_ranges": {
				line_number: [list(text_range) for text_range in ranges]
				for line_number, ranges in section.highlight_ranges.items()
			},
		})
	return {"title": document.title, "sections": sections}


def save_reviewer(document: ParsedDocument, file_path: str) -> str:
	path = Path(file_path)
	path.parent.mkdir(parents=True, exist_ok=True)
	path.write_text(json.dumps(build_reviewer_payload(document), indent=2), encoding="utf-8")
	document.source_path = str(path)
	return str(path)
