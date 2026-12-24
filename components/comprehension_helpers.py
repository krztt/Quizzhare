from collections import Counter
import re
from typing import Any

# Common English + Tagalog/Taglish function words ignored when extracting fallback terms.
_STOPWORDS = frozenset({
	"the", "and", "for", "that", "this", "with", "from", "are", "was", "were",
	"been", "have", "has", "had", "not", "but", "can", "will", "would", "could",
	"should", "may", "might", "into", "onto", "about", "over", "under", "between",
	"such", "than", "then", "them", "they", "their", "there", "these", "those",
	"when", "where", "which", "while", "what", "who", "how", "why", "also", "more",
	"most", "some", "many", "much", "each", "other", "only", "very", "used", "using",
	"use", "one", "two", "three", "like", "just", "being", "both", "all", "any",
	"its", "your", "our", "you", "does", "did", "done", "per", "via",
	"is", "in", "of", "to", "on", "at", "by", "as", "or", "an", "it",
	"ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi", "xii",
	"xiii", "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx",
	"ok", "am", "pm", "no", "vs", "ph", "us", "uk",
	"sa", "ng", "na", "ni", "si", "ba", "pa", "po",
	"ang", "mga", "ito", "iyan", "iyon", "pero", "kung", "dahil", "para", "kaya",
	"din", "rin", "lang", "lamang", "naman", "yung", "ung", "pag", "kapag", "may",
	"meron", "wala", "hindi", "ako", "ikaw", "siya", "kami", "tayo", "kayo", "sila",
	"natin", "namin", "nila", "niya", "kay",
})

_FILLER_RE = re.compile(r"\b(?:um+|uh+|er+|erm|ah+|hmm+|eh)\b", re.IGNORECASE)
_WORD_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")


def _get(obj: Any, key: str, default: Any = None) -> Any:
	if isinstance(obj, dict):
		return obj.get(key, default)
	return getattr(obj, key, default)


def _as_sections(sections_or_one: Any) -> list[Any]:
	if sections_or_one is None:
		return []
	if isinstance(sections_or_one, (list, tuple)):
		return list(sections_or_one)
	return [sections_or_one]


def _section_lines(section: Any) -> list[str]:
	raw = _get(section, "content", [])
	if isinstance(raw, str):
		return [line.strip() for line in raw.splitlines() if line.strip()]
	return [str(line).strip() for line in (raw or []) if str(line).strip()]


def _normalize(text: str, *, strip_fillers: bool = False) -> str:
	cleaned = text or ""
	if strip_fillers:
		cleaned = _FILLER_RE.sub(" ", cleaned)
	return re.sub(r"\s+", " ", cleaned.strip().casefold())


def _single_term_pattern(term_norm: str) -> re.Pattern[str]:
	return re.compile(rf"(?<![a-z0-9]){re.escape(term_norm)}(?![a-z0-9])", re.IGNORECASE)


def _term_present(term: str, haystack_norm: str, haystack_tokens: set[str]) -> bool:
	needle = _normalize(term)
	if not needle:
		return False
	# Short terms and single words use word boundaries so "os" doesn't match "most".
	if len(needle) <= 4 or " " not in needle:
		return bool(_single_term_pattern(needle).search(haystack_norm))
	if needle in haystack_norm:
		return True
	# For longer multi-word highlighted quotes, allow high content-word overlap
	# so spoken paraphrases / minor transcription quirks don't falsely mark it missing.
	words = _WORD_RE.findall(needle)
	if len(words) >= 4:
		meaningful = {w for w in words if w not in _STOPWORDS and len(w) >= 2}
		if meaningful:
			hits = sum(1 for tok in meaningful if tok in haystack_tokens)
			return (hits / len(meaningful)) >= 0.75
	return False


def extract_blurt_targets(sections_or_one: Any, max_keywords: int = 14) -> tuple[list[str], str]:
	"""Return (targets, source_label). Prefers highlighted quotes, falls back to key terms."""
	sections = _as_sections(sections_or_one)
	targets: list[str] = []
	seen: set[str] = set()

	def _add(term: str) -> None:
		clean = re.sub(r"\s+", " ", str(term or "").strip())
		key = clean.casefold()
		if len(clean) >= 2 and key not in seen:
			seen.add(key)
			targets.append(clean)

	for sec in sections:
		for entry in _get(sec, "entries", []) or []:
			quote = _get(entry, "quote", "")
			if quote:
				_add(quote)

	if targets:
		return targets, "highlights"

	counts: Counter[str] = Counter()
	display_map: dict[str, str] = {}
	for sec in sections:
		heading = str(_get(sec, "heading", "") or "")
		body = " ".join(_section_lines(sec))
		for token in _WORD_RE.findall(f"{heading} {body}"):
			low = token.casefold()
			if low in _STOPWORDS or token.isdigit():
				continue
			if len(token) < 3 and not (len(token) == 2 and token.isupper()):
				continue
			weight = 2 if (token.isupper() and len(token) >= 2) or len(token) >= 7 else 1
			counts[low] += weight
			display_map.setdefault(low, token)

	for low, _ in counts.most_common(max_keywords):
		_add(display_map[low])

	return targets, "key terms"


def find_missing_terms(blurt_text: str, sections_or_one: Any, max_keywords: int = 14) -> dict[str, Any]:
	"""Compare blurt text against section highlights/key terms without assigning a grade."""
	targets, source_label = extract_blurt_targets(sections_or_one, max_keywords=max_keywords)
	haystack_norm = _normalize(blurt_text, strip_fillers=True)
	haystack_tokens = set(_WORD_RE.findall(haystack_norm))

	covered: list[str] = []
	missing: list[str] = []
	for term in targets:
		if _term_present(term, haystack_norm, haystack_tokens):
			covered.append(term)
		else:
			missing.append(term)

	return {
		"targets": targets,
		"covered": covered,
		"missing": missing,
		"source_label": source_label,
		"word_count": len(_WORD_RE.findall(blurt_text or "")),
	}


def build_vocab_hint(terms: list[str], max_chars: int = 220) -> str:
	"""Build a concise term list to guide offline Whisper spelling without triggering hallucinations."""
	picked: list[str] = []
	used = 0
	for raw in terms:
		clean = re.sub(r"\s+", " ", raw.strip())
		if not clean or len(clean.split()) > 4:
			continue
		added_len = len(clean) + (2 if picked else 0)
		if used + added_len > max_chars:
			break
		picked.append(clean)
		used += added_len
	return ", ".join(picked)


def find_term_spans(line: str, terms: list[str]) -> list[tuple[int, int]]:
	"""Return sorted, non-overlapping (start, end) ranges in line matching any term."""
	if not line or not terms:
		return []
	raw_spans: list[tuple[int, int]] = []
	for term in terms:
		clean = term.strip()
		if len(clean) < 2:
			continue
		if len(clean) <= 4 or " " not in clean:
			pat = _single_term_pattern(clean.casefold())
			for match in pat.finditer(line):
				raw_spans.append((match.start(), match.end()))
		else:
			pattern = rf"(?<!\w){re.escape(clean)}(?!\w)"
			for match in re.finditer(pattern, line, flags=re.IGNORECASE):
				raw_spans.append((match.start(), match.end()))

	if not raw_spans:
		return []
	raw_spans.sort(key=lambda pair: (pair[0], -(pair[1] - pair[0])))
	merged: list[tuple[int, int]] = []
	for start, end in raw_spans:
		if not merged or start > merged[-1][1]:
			merged.append((start, end))
		else:
			prev_s, prev_e = merged[-1]
			if end > prev_e:
				merged[-1] = (prev_s, end)
	return merged


_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_ACRONYM_RE = re.compile(r"\b[A-Z]{2,6}\b")
_NON_JARGON_CAPS = frozenset({
	"II", "III", "IV", "VI", "OK", "AM", "PM", "NO", "VS", "PH", "US", "UK",
})


def _initials_match(acronym: str, before_text: str) -> bool:
	"""Return True if the words right before the acronym spell it out."""
	words = re.findall(r"[A-Za-z][A-Za-z0-9-]*", before_text)[-len(acronym):]
	if len(words) < len(acronym):
		return False
	return "".join(word[0].upper() for word in words) == acronym.upper()


def _is_acronym_defined(acronym: str, text: str) -> bool:
	"""Return True if acronym is paired with a real expansion."""
	esc = re.escape(acronym)
	after_pat = re.compile(rf"\b{esc}\s*\([^)]{{3,}}\)")
	if after_pat.search(text):
		return True
	# Parenthetical must hold a definition delimiter: (SQL: ...), (SQL — ...), (SQL stands for ...).
	delim_pat = re.compile(
		rf"\([^)]*(?:\b{esc}\b\s*(?::|[-–—]|stands for\b|means\b)|(?:[:–—-]|stands for\b)\s*\b{esc}\b)[^)]*\)",
		re.IGNORECASE,
	)
	if delim_pat.search(text):
		return True
	# Or the words right before the acronym spell it out: Structured Query Language (SQL).
	bare_pat = re.compile(rf"\([^)]*\b{esc}\b[^)]*\)")
	for match in bare_pat.finditer(text):
		if _initials_match(acronym, text[:match.start()]):
			return True
	return False


def detect_feynman_gaps(
	explanation: str,
	sections_or_one: Any,
	min_words: int = 15,
	max_sentence_words: int = 24,
	max_keywords: int = 12,
) -> dict[str, Any]:
	"""Flag brevity, complex sentences, undefined acronyms, and missing source concepts."""
	raw = (explanation or "").strip()
	if not raw:
		return {
			"word_count": 0,
			"sentence_count": 0,
			"too_brief": False,
			"long_sentences": [],
			"undefined_acronyms": [],
			"missing_concepts": [],
			"covered_concepts": [],
			"source_label": "key terms",
			"flags": [],
		}

	words = _WORD_RE.findall(raw)
	word_count = len(words)
	too_brief = word_count < min_words

	sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(raw) if _WORD_RE.search(s)]
	long_sentences: list[dict[str, Any]] = []
	for sent in sentences:
		sent_words = _WORD_RE.findall(sent)
		if len(sent_words) > max_sentence_words:
			preview = f"{sent[:77]}..." if len(sent) > 80 else sent
			long_sentences.append({"count": len(sent_words), "preview": preview})

	# Skip acronym check if the whole note was typed in ALL CAPS.
	undefined_acronyms: list[str] = []
	if raw != raw.upper():
		seen_acr: set[str] = set()
		for acr in _ACRONYM_RE.findall(raw):
			if acr in _NON_JARGON_CAPS or acr.casefold() in _STOPWORDS or acr in seen_acr:
				continue
			seen_acr.add(acr)
			if not _is_acronym_defined(acr, raw):
				undefined_acronyms.append(acr)

	term_check = find_missing_terms(raw, sections_or_one, max_keywords=max_keywords)
	missing_concepts = term_check["missing"]
	covered_concepts = term_check["covered"]

	flags: list[str] = []
	if too_brief:
		flags.append(f"Too brief ({word_count} words) — aim for at least {min_words} words with a plain example.")
	for item in long_sentences[:4]:
		flags.append(f"Long sentence ({item['count']} words) — split into simpler steps: \"{item['preview']}\"")
	if len(long_sentences) > 4:
		flags.append(f"+{len(long_sentences) - 4} more sentence(s) over {max_sentence_words} words.")
	if undefined_acronyms:
		flags.append("Undefined acronym(s): " + ", ".join(undefined_acronyms))
	if missing_concepts:
		preview_terms = ", ".join(m[:32] for m in missing_concepts[:4])
		extra = f" (+{len(missing_concepts) - 4} more)" if len(missing_concepts) > 4 else ""
		flags.append(f"Missing source concept(s): {preview_terms}{extra}")

	return {
		"word_count": word_count,
		"sentence_count": len(sentences),
		"too_brief": too_brief,
		"long_sentences": long_sentences,
		"undefined_acronyms": undefined_acronyms,
		"missing_concepts": missing_concepts,
		"covered_concepts": covered_concepts,
		"source_label": term_check["source_label"],
		"flags": flags,
	}


# ── SQ3R offline heading helpers ───────────────────────────────────────────
_HEADING_NUM_RE = re.compile(
	r"^\s*(?:\(?\d+(?:\.\d+)*[\).:-]?|[ivxlcdm]+[\).]|[a-h][\).])\s+",
	re.IGNORECASE,
)
_QUESTION_STARTERS = frozenset({
	"what", "how", "why", "when", "where", "who", "which", "is", "are",
	"does", "do", "can", "explain", "describe", "define", "list", "compare",
})


def strip_heading_number(text: str) -> str:
	clean = _HEADING_NUM_RE.sub("", str(text or "").strip())
	return re.sub(r"\s+", " ", clean).strip(" :–—-•")


def is_heading_like(line: str) -> bool:
	"""Return True for short title-case/uppercase/numbered heading lines."""
	text = re.sub(r"\s+", " ", str(line or "").strip())
	if not text or len(text) > 80:
		return False
	if text.endswith((".", "?", "!", ",", ";")):
		return False
	words = re.findall(r"[A-Za-z][A-Za-z0-9'-]*", text)
	if not words:
		return False
	if _HEADING_NUM_RE.match(text) and len(words) >= 2:
		return True
	if text.isupper():
		return True
	if len(words) > 10:
		return False
	caps = sum(1 for word in words if word[0].isupper())
	return caps >= max(1, int(len(words) * 0.6))


def collect_heading_lines(section: Any, limit: int = 8) -> list[str]:
	"""Return the section heading plus heading-like lines, deduplicated."""
	candidates: list[str] = []
	heading = str(_get(section, "heading", "") or "").strip()
	if heading:
		candidates.append(heading)
	for line in _section_lines(section):
		if is_heading_like(line):
			candidates.append(line)
	result: list[str] = []
	seen: set[str] = set()
	for raw in candidates:
		clean = strip_heading_number(raw) or raw.strip()
		key = clean.casefold()
		if clean and key not in seen:
			seen.add(key)
			result.append(clean)
		if len(result) >= max(1, limit):
			break
	return result


def heading_to_question(text: str) -> str:
	"""Convert a heading into an offline study question starter."""
	clean = strip_heading_number(text)
	if not clean:
		return ""
	low = clean.casefold()
	first = re.split(r"\s+", low)[0]
	if first in _QUESTION_STARTERS:
		return clean if clean.endswith("?") else f"{clean}?"
	if any(key in low for key in ("process", "steps", "cycle", "method", "mechanism", "procedure", "stages")):
		return f"How does {clean} work?"
	if any(key in low for key in ("types", "kinds", "classification", "categories")):
		return f"What are {clean}?"
	return f"What is {clean}?"
