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


def _normalize(text: str) -> str:
	cleaned = _FILLER_RE.sub(" ", text or "")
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
	haystack_norm = _normalize(blurt_text)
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
			low_line = line.casefold()
			low_term = clean.casefold()
			pos = low_line.find(low_term)
			while pos >= 0:
				raw_spans.append((pos, pos + len(clean)))
				pos = low_line.find(low_term, pos + max(1, len(low_term)))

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