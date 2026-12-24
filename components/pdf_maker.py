from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import random
import re
import tempfile

from file_handler import DocumentSection, HighlightEntry, ParsedDocument, sanitize_filename
from components.comprehension_helpers import collect_heading_lines, heading_to_question

PDF_TEMPLATES = (
	{
		"id": "classic",
		"label": "Classic Study Guide",
		"description": "Clean notes with colored highlight callouts, inline notes, and optional summary appendix.",
	},
	{
		"id": "cornell",
		"label": "Cornell Notes Sheet",
		"description": "3-zone layout with Cue/Questions, Notes (filled or blank for practice), and Summary.",
	},
	{
		"id": "cloze",
		"label": "Cloze Active Recall Worksheet",
		"description": "Turns highlights into numbered fill-in-the-blank prompts with optional Word Bank and Answer Key.",
	},
	{
		"id": "cards",
		"label": "Printable Flashcard Grid",
		"description": "Cut-out flashcards aligned for duplex (long-edge) printing or single-sided fold-in-half sheets.",
	},
	{
		"id": "sq3r",
		"label": "SQ3R Workbook",
		"description": "Survey lines, question prompts with answer space, recite summary boxes, and a review checklist.",
	},
)

_HIGHLIGHT_RGB = {
	"yellow": ((255, 243, 196), (217, 155, 24)),
	"green": ((214, 245, 227), (46, 158, 108)),
	"pink": ((255, 220, 230), (210, 86, 122)),
	"blue": ((217, 234, 255), (66, 128, 214)),
}

_BRAND_RGB = (72, 92, 200)
_INK_RGB = (28, 32, 42)
_MUTED_RGB = (104, 112, 130)
_BORDER_RGB = (205, 210, 222)
_SOFT_BG_RGB = (244, 246, 252)

_LATIN1_REPLACEMENTS = {
	"\u2018": "'",
	"\u2019": "'",
	"\u201c": '"',
	"\u201d": '"',
	"\u2013": "-",
	"\u2014": "--",
	"\u2026": "...",
	"\u2022": "-",
	"\u2192": "->",
	"\u2190": "<-",
	"\u21d2": "=>",
	"\u2264": "<=",
	"\u2265": ">=",
	"\u2260": "!=",
	"\u00a0": " ",
	"\u200b": "",
}


@dataclass
class PdfExportOptions:
	template: str = "classic"
	paper_size: str = "A4"
	include_notes: bool = True
	include_highlight_appendix: bool = True
	cornell_blank_notes: bool = False
	cornell_auto_cues: bool = True
	cloze_include_word_bank: bool = True
	cloze_include_answer_key: bool = True
	cards_include_highlights: bool = True
	card_layout: str = "duplex"  # "duplex" or "fold"
	include_page_numbers: bool = True
	font_scale: float = 1.0


def pdf_maker_available() -> tuple[bool, str]:
	try:
		import fpdf  # noqa: F401
		return True, ""
	except ImportError:
		return False, "Install fpdf2 to export study PDFs: pip install fpdf2"


def _discover_unicode_fonts() -> dict[str, Path]:
	"""Return available TTF font paths keyed by style ('', 'B', 'I', 'BI')."""
	assets_fonts = Path(__file__).parent.parent / "assets" / "fonts"
	candidates: list[dict[str, Path]] = []

	if assets_fonts.exists():
		for stem_r, stem_b, stem_i, stem_bi in (
			("NotoSans-Regular.ttf", "NotoSans-Bold.ttf", "NotoSans-Italic.ttf", "NotoSans-BoldItalic.ttf"),
			("DejaVuSans.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans-Oblique.ttf", "DejaVuSans-BoldOblique.ttf"),
			("Inter-Regular.ttf", "Inter-Bold.ttf", "Inter-Italic.ttf", "Inter-BoldItalic.ttf"),
		):
			if (assets_fonts / stem_r).exists():
				bundle = {"": assets_fonts / stem_r}
				for style, name in (("B", stem_b), ("I", stem_i), ("BI", stem_bi)):
					if (assets_fonts / name).exists():
						bundle[style] = assets_fonts / name
				candidates.append(bundle)
		if not candidates:
			any_ttf = sorted(assets_fonts.glob("*.ttf"))
			if any_ttf:
				candidates.append({"": any_ttf[0]})

	system_sets = (
		(
			Path("C:/Windows/Fonts/arial.ttf"),
			Path("C:/Windows/Fonts/arialbd.ttf"),
			Path("C:/Windows/Fonts/ariali.ttf"),
			Path("C:/Windows/Fonts/arialbi.ttf"),
		),
		(
			Path("C:/Windows/Fonts/segoeui.ttf"),
			Path("C:/Windows/Fonts/segoeuib.ttf"),
			Path("C:/Windows/Fonts/segoeuii.ttf"),
			Path("C:/Windows/Fonts/segoeuiz.ttf"),
		),
		(
			Path("C:/Windows/Fonts/calibri.ttf"),
			Path("C:/Windows/Fonts/calibrib.ttf"),
			Path("C:/Windows/Fonts/calibrii.ttf"),
			Path("C:/Windows/Fonts/calibriz.ttf"),
		),
		(
			Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
			Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
			Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"),
			Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf"),
		),
		(
			Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"),
			Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
			Path("/usr/share/fonts/truetype/liberation/LiberationSans-Italic.ttf"),
			Path("/usr/share/fonts/truetype/liberation/LiberationSans-BoldItalic.ttf"),
		),
		(
			Path("/System/Library/Fonts/Supplemental/Arial.ttf"),
			Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf"),
			Path("/System/Library/Fonts/Supplemental/Arial Italic.ttf"),
			Path("/System/Library/Fonts/Supplemental/Arial Bold Italic.ttf"),
		),
	)
	for regular, bold, italic, bold_italic in system_sets:
		if regular.exists():
			bundle = {"": regular}
			if bold.exists():
				bundle["B"] = bold
			if italic.exists():
				bundle["I"] = italic
			if bold_italic.exists():
				bundle["BI"] = bold_italic
			candidates.append(bundle)

	return candidates[0] if candidates else {}


def _clean_text(text: str, unicode_enabled: bool) -> str:
	raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
	raw = raw.replace("\t", "    ")
	if unicode_enabled:
		return raw
	for src, dst in _LATIN1_REPLACEMENTS.items():
		raw = raw.replace(src, dst)
	return raw.encode("latin-1", "replace").decode("latin-1")


def _build_pdf_class():
	from fpdf import FPDF
	from fpdf.enums import XPos, YPos

	class _StudyPDF(FPDF):
		def __init__(self, doc_title: str, strategy_label: str, options: PdfExportOptions):
			paper = "Letter" if str(options.paper_size).lower() == "letter" else "A4"
			super().__init__(orientation="P", unit="mm", format=paper)
			self.doc_title = doc_title
			self.strategy_label = strategy_label
			self.options = options
			self.font_family_name = "helvetica"
			self.available_styles = {"", "B", "I", "BI"}
			self.unicode_enabled = False
			self.suppress_running_header = False
			self.alias_nb_pages()
			self.set_margins(14, 14, 14)
			self.set_auto_page_break(auto=True, margin=15)
			self._configure_fonts()

		def _configure_fonts(self):
			font_files = _discover_unicode_fonts()
			if not font_files:
				return
			try:
				registered: set[str] = set()
				for style, fpath in font_files.items():
					self.add_font("StudySans", style, str(fpath))
					registered.add(style)
				self.font_family_name = "StudySans"
				self.available_styles = registered
				self.unicode_enabled = True
			except Exception:
				self.font_family_name = "helvetica"
				self.available_styles = {"", "B", "I", "BI"}
				self.unicode_enabled = False

		def use_font(self, style: str = "", size: float = 10.0):
			scaled = max(6.5, size * max(0.8, min(1.35, float(self.options.font_scale))))
			chosen = style if style in self.available_styles else ""
			if style == "BI" and chosen == "":
				chosen = "B" if "B" in self.available_styles else ("I" if "I" in self.available_styles else "")
			self.set_font(self.font_family_name, chosen, scaled)

		def txt(self, value: str) -> str:
			return _clean_text(value, self.unicode_enabled)

		def wrap_lines(self, text: str, width: float) -> list[str]:
			cleaned = self.txt(text)
			if not cleaned:
				return [""]
			safe_w = max(8.0, width)
			result: list[str] = []
			for paragraph in cleaned.split("\n"):
				if not paragraph:
					result.append("")
					continue
				try:
					lines = self.multi_cell(w=safe_w, h=5, text=paragraph, dry_run=True, output="LINES")
					result.extend(str(line) for line in (lines or [""]))
				except TypeError:
					lines = self.multi_cell(w=safe_w, h=5, text=paragraph, split_only=True)
					result.extend(str(line) for line in (lines or [""]))
			return result or [""]

		def usable_width(self) -> float:
			return self.w - self.l_margin - self.r_margin

		def bottom_limit(self) -> float:
			return self.h - self.b_margin

		def header(self):
			if self.page_no() == 1 or self.suppress_running_header:
				return
			with self.local_context():
				self.use_font("", 8)
				self.set_text_color(*_MUTED_RGB)
				label = f"{self.doc_title}  |  {self.strategy_label}"
				self.set_xy(self.l_margin, 7)
				self.cell(self.usable_width(), 4, self.txt(label[:105]), align="L")
				self.set_draw_color(*_BORDER_RGB)
				self.set_line_width(0.2)
				self.line(self.l_margin, 12, self.w - self.r_margin, 12)
				self.set_y(15)

		def footer(self):
			if not self.options.include_page_numbers:
				return
			with self.local_context():
				self.set_y(-11)
				self.use_font("", 8)
				self.set_text_color(*_MUTED_RGB)
				self.set_draw_color(*_BORDER_RGB)
				self.set_line_width(0.2)
				self.line(self.l_margin, self.h - 12.5, self.w - self.r_margin, self.h - 12.5)
				self.cell(self.usable_width() / 2, 5, self.txt("Generated with Quizzhare"), align="L")
				self.cell(self.usable_width() / 2, 5, self.txt(f"Page {self.page_no()} of {{nb}}"), align="R")

		def draw_banner(self, subtitle: str, meta_items: list[str]):
			x = self.l_margin
			y = self.t_margin
			w = self.usable_width()
			self.use_font("B", 15)
			title_lines = self.wrap_lines(self.doc_title, w - 12) or [""]
			title_line_h = 7.0
			title_h = len(title_lines) * title_line_h
			banner_h = max(24.0, title_h + 13.5)
			self.set_fill_color(*_BRAND_RGB)
			self.rect(x, y, w, banner_h, style="F")
			self.set_text_color(255, 255, 255)
			for idx, line in enumerate(title_lines):
				self.set_xy(x + 6, y + 4 + idx * title_line_h)
				self.cell(w - 12, title_line_h, line)
			self.set_xy(x + 6, y + 4 + title_h + 1.5)
			self.use_font("", 9.5)
			self.set_text_color(228, 233, 255)
			self.cell(w - 12, 5.5, self.txt(subtitle))

			meta_y = y + banner_h + 2
			if meta_items:
				self.set_xy(x, meta_y)
				self.use_font("", 8.5)
				self.set_text_color(*_MUTED_RGB)
				self.cell(w, 5, self.txt("   |   ".join(meta_items)), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
				meta_y += 6
			self.set_draw_color(*_BORDER_RGB)
			self.set_line_width(0.3)
			self.line(x, meta_y, x + w, meta_y)
			self.set_y(meta_y + 5)

		def draw_section_heading(self, heading: str):
			w = self.usable_width()
			self.use_font("B", 11.5)
			lines = self.wrap_lines(heading, w - 8) or [""]
			line_h = 5.5
			rect_h = max(8.5, len(lines) * line_h + 3.0)
			if self.get_y() + 2 + rect_h + 2 > self.bottom_limit():
				self.add_page()
			x = self.l_margin
			y = self.get_y() + 2
			self.set_fill_color(*_SOFT_BG_RGB)
			self.rect(x, y, w, rect_h, style="F")
			self.set_fill_color(*_BRAND_RGB)
			self.rect(x, y, 2.5, rect_h, style="F")
			self.set_text_color(*_INK_RGB)
			for idx, line in enumerate(lines):
				self.set_xy(x + 5, y + 1.5 + idx * line_h)
				self.cell(w - 8, line_h, line)
			self.set_y(y + rect_h + 3)

	return _StudyPDF


def _collect_section_cues(section: DocumentSection, auto_cues: bool) -> list[str]:
	cues = [q.strip() for q in section.cue_questions if q.strip()]
	if auto_cues:
		existing_lower = {c.casefold() for c in cues}
		for entry in section.entries:
			candidate = ""
			if entry.note.strip():
				candidate = entry.note.strip()
			elif not entry.is_full_line and entry.quote.strip():
				short = entry.quote.strip()
				candidate = f"Define / explain: {short[:65]}{'...' if len(short) > 65 else ''}"
			if candidate and candidate.casefold() not in existing_lower:
				cues.append(candidate)
				existing_lower.add(candidate.casefold())
			if len(cues) >= 12:
				break
	return cues


def _render_classic(pdf, document: ParsedDocument, options: PdfExportOptions):
	from fpdf.enums import XPos, YPos

	today = datetime.now().strftime("%b %d, %Y")
	pdf.add_page()
	pdf.draw_banner(
		"Classic Study Guide",
		[
			f"{len(document.sections)} section(s)",
			f"{document.annotation_count()} highlight(s)/note(s)",
			today,
		],
	)

	w = pdf.usable_width()
	line_h = 5.2 * max(0.85, min(1.3, options.font_scale))

	for section in document.sections:
		section.ensure_line_ids()
		pdf.draw_section_heading(section.heading)

		for line_id, line in zip(section.line_ids, section.content):
			entries = section.entries_for_line(line_id)
			full_entry = next((e for e in entries if e.is_full_line), None)
			partial_entries = [e for e in entries if not e.is_full_line]

			text_to_show = line.strip()
			if not text_to_show:
				pdf.ln(2.5)
				continue

			pdf.use_font("", 9.8)
			wrapped = pdf.wrap_lines(text_to_show, w - 6)
			block_h = len(wrapped) * line_h + 2.5
			if pdf.get_y() + min(block_h, 30) > pdf.bottom_limit():
				pdf.add_page()

			if full_entry is not None:
				fill_rgb, accent_rgb = _HIGHLIGHT_RGB.get(full_entry.color, _HIGHLIGHT_RGB["yellow"])
				for sub_line in wrapped:
					if pdf.get_y() + line_h + 1 > pdf.bottom_limit():
						pdf.add_page()
					y0 = pdf.get_y()
					pdf.set_fill_color(*fill_rgb)
					pdf.rect(pdf.l_margin, y0, w, line_h + 0.6, style="F")
					pdf.set_fill_color(*accent_rgb)
					pdf.rect(pdf.l_margin, y0, 1.8, line_h + 0.6, style="F")
					pdf.set_xy(pdf.l_margin + 3.5, y0 + 0.3)
					pdf.use_font("B", 9.6)
					pdf.set_text_color(*_INK_RGB)
					pdf.cell(w - 5, line_h, sub_line)
					pdf.set_y(y0 + line_h + 0.6)
				pdf.ln(0.8)
			else:
				pdf.set_text_color(*_INK_RGB)
				pdf.use_font("", 9.8)
				for sub_line in wrapped:
					if pdf.get_y() + line_h > pdf.bottom_limit():
						pdf.add_page()
					pdf.set_x(pdf.l_margin + 1)
					pdf.cell(w - 2, line_h, sub_line, new_x=XPos.LMARGIN, new_y=YPos.NEXT)

			if options.include_notes:
				callout_entries: list[HighlightEntry] = []
				if full_entry is not None and full_entry.note.strip():
					callout_entries.append(full_entry)
				callout_entries.extend(partial_entries)
				for entry in callout_entries:
					fill_rgb, accent_rgb = _HIGHLIGHT_RGB.get(entry.color, _HIGHLIGHT_RGB["yellow"])
					if entry.is_full_line:
						callout_text = f"Note: {entry.note.strip()}"
					elif entry.note.strip():
						callout_text = f'Highlight: "{entry.quote.strip()}"  --  Note: {entry.note.strip()}'
					else:
						callout_text = f'Highlight: "{entry.quote.strip()}"'
					pdf.use_font("I", 8.8)
					c_line_h = line_h * 0.88
					remaining = pdf.wrap_lines(callout_text, w - 14)
					while remaining:
						if pdf.get_y() + c_line_h + 3.0 > pdf.bottom_limit():
							pdf.add_page()
						y0 = pdf.get_y() + 0.8
						avail = pdf.bottom_limit() - y0 - 1.5
						fit = max(1, int(avail // c_line_h))
						chunk = remaining[:fit]
						remaining = remaining[fit:]
						c_h = len(chunk) * c_line_h + 3.0
						pdf.set_fill_color(*_SOFT_BG_RGB)
						pdf.rect(pdf.l_margin + 4, y0, w - 5, c_h, style="F")
						pdf.set_fill_color(*accent_rgb)
						pdf.rect(pdf.l_margin + 4, y0, 1.6, c_h, style="F")
						pdf.set_text_color(*_MUTED_RGB)
						cur_y = y0 + 1.4
						for c_line in chunk:
							pdf.set_xy(pdf.l_margin + 7.5, cur_y)
							pdf.cell(w - 11, c_line_h, c_line)
							cur_y += c_line_h
						pdf.set_y(y0 + c_h + 1.5)
						if remaining:
							pdf.add_page()
			pdf.ln(1.2)

		if section.summary.strip():
			pdf.use_font("", 9.0)
			remaining = pdf.wrap_lines(section.summary.strip(), w - 10)
			first_slice = True
			while remaining:
				if pdf.get_y() + (14 if first_slice else 10) > pdf.bottom_limit():
					pdf.add_page()
				y0 = pdf.get_y() + 2
				avail = pdf.bottom_limit() - y0
				head_h = 6.5 if first_slice else 1.5
				fit = max(1, int((avail - head_h - 2.0) // 4.6))
				chunk = remaining[:fit]
				remaining = remaining[fit:]
				s_h = len(chunk) * 4.6 + (8.5 if first_slice else 3.0)
				pdf.set_fill_color(*_SOFT_BG_RGB)
				pdf.set_draw_color(*_BORDER_RGB)
				pdf.rect(pdf.l_margin, y0, w, s_h, style="DF")
				cur_y = y0 + 1.5
				if first_slice:
					pdf.set_xy(pdf.l_margin + 3.5, cur_y)
					pdf.use_font("B", 8.0)
					pdf.set_text_color(*_BRAND_RGB)
					pdf.cell(w - 7, 4.5, pdf.txt("SECTION SUMMARY"))
					cur_y = y0 + 6.5
				pdf.use_font("", 9.0)
				pdf.set_text_color(*_INK_RGB)
				for s_line in chunk:
					pdf.set_xy(pdf.l_margin + 3.5, cur_y)
					pdf.cell(w - 7, 4.6, s_line)
					cur_y += 4.6
				pdf.set_y(y0 + s_h + 3)
				if remaining:
					pdf.add_page()
				first_slice = False

	if options.include_highlight_appendix and (document.all_entries() or document.page_notes or document.bookmarks):
		pdf.add_page()
		pdf.draw_section_heading("Appendix: Highlights, Bookmarks & Page Notes")
		if document.bookmarks:
			pdf.use_font("B", 9.5)
			pdf.set_text_color(*_INK_RGB)
			bm_text = "Bookmarked pages: " + ", ".join(f"p.{p}" for p in sorted(document.bookmarks))
			pdf.multi_cell(w, 5.5, pdf.txt(bm_text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
			pdf.ln(2)
		if document.page_notes:
			pdf.use_font("B", 9.5)
			pdf.set_text_color(*_BRAND_RGB)
			pdf.cell(w, 5.5, pdf.txt("Page Notes"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
			for p_key in sorted(document.page_notes.keys(), key=lambda x: int(x) if x.isdigit() else 0):
				pdf.use_font("B", 9.0)
				pdf.set_text_color(*_INK_RGB)
				note_line = f"Page {p_key}: {document.page_notes[p_key].strip()}"
				pdf.use_font("", 9.0)
				pdf.multi_cell(w, 5.0, pdf.txt(note_line), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
			pdf.ln(3)
		for sec, entry in document.all_entries():
			fill_rgb, accent_rgb = _HIGHLIGHT_RGB.get(entry.color, _HIGHLIGHT_RGB["yellow"])
			quote = (entry.quote or "").strip()
			label = f"[{sec.heading} - {entry.color.title()}] {quote}"
			pdf.use_font("", 9.0)
			q_lines = pdf.wrap_lines(label, w - 8)
			n_lines = pdf.wrap_lines(f"Note: {entry.note.strip()}", w - 8) if entry.note.strip() else []
			combined = [(ql, False) for ql in q_lines] + [(nl, True) for nl in n_lines]
			remaining = combined
			while remaining:
				if pdf.get_y() + 7 > pdf.bottom_limit():
					pdf.add_page()
				y0 = pdf.get_y() + 1
				avail = pdf.bottom_limit() - y0 - 2
				fit = max(1, int(avail // 4.6))
				chunk = remaining[:fit]
				remaining = remaining[fit:]
				box_h = len(chunk) * 4.6 + 4.0
				pdf.set_fill_color(*fill_rgb)
				pdf.rect(pdf.l_margin, y0, w, box_h, style="F")
				pdf.set_fill_color(*accent_rgb)
				pdf.rect(pdf.l_margin, y0, 1.8, box_h, style="F")
				cur_y = y0 + 2
				for line_text, is_note in chunk:
					if is_note:
						pdf.set_text_color(*_MUTED_RGB)
						pdf.use_font("I", 8.5)
					else:
						pdf.set_text_color(*_INK_RGB)
						pdf.use_font("", 9.0)
					pdf.set_xy(pdf.l_margin + 4, cur_y)
					pdf.cell(w - 6, 4.6, line_text)
					cur_y += 4.6
				pdf.set_y(y0 + box_h + 1.5)
				if remaining:
					pdf.add_page()


def _draw_cornell_column_header(pdf, x: float, y: float, cue_w: float, notes_w: float, heading: str):
	pdf.set_fill_color(*_BRAND_RGB)
	pdf.rect(x, y, cue_w + notes_w, 8, style="F")
	pdf.set_xy(x + 3, y + 1.5)
	pdf.use_font("B", 10.5)
	pdf.set_text_color(255, 255, 255)
	pdf.cell(cue_w + notes_w - 6, 5, pdf.wrap_lines(heading, cue_w + notes_w - 6)[0])

	sub_y = y + 8
	pdf.set_fill_color(*_SOFT_BG_RGB)
	pdf.set_draw_color(*_BORDER_RGB)
	pdf.set_line_width(0.3)
	pdf.rect(x, sub_y, cue_w, 6.5, style="DF")
	pdf.rect(x + cue_w, sub_y, notes_w, 6.5, style="DF")
	pdf.use_font("B", 8.0)
	pdf.set_text_color(*_BRAND_RGB)
	pdf.set_xy(x + 2.5, sub_y + 1.4)
	pdf.cell(cue_w - 5, 3.8, pdf.txt("CUES / QUESTIONS"))
	pdf.set_xy(x + cue_w + 2.5, sub_y + 1.4)
	pdf.cell(notes_w - 5, 3.8, pdf.txt("NOTES"))
	return sub_y + 6.5


def _render_cornell(pdf, document: ParsedDocument, options: PdfExportOptions):
	today = datetime.now().strftime("%b %d, %Y")
	pdf.add_page()
	subtitle = "Cornell Notes Sheet (Blank Practice Notes)" if options.cornell_blank_notes else "Cornell Notes Sheet"
	pdf.draw_banner(
		subtitle,
		[f"{len(document.sections)} section(s)", f"Date: {today}", "Name: ____________________"],
	)

	x = pdf.l_margin
	w = pdf.usable_width()
	cue_w = round(w * 0.31, 2)
	notes_w = w - cue_w
	line_h = 4.9 * max(0.85, min(1.25, options.font_scale))
	ruled_step = 7.2

	for sec_idx, section in enumerate(document.sections):
		section.ensure_line_ids()
		if sec_idx > 0 and pdf.get_y() + 55 > pdf.bottom_limit():
			pdf.add_page()

		# Build cue lines
		cues = _collect_section_cues(section, options.cornell_auto_cues)
		cue_lines: list[tuple[str, bool]] = []
		pdf.use_font("", 8.8)
		for cue in cues:
			wrapped = pdf.wrap_lines(f"- {cue}", cue_w - 6)
			for wl in wrapped:
				cue_lines.append((wl, False))
			cue_lines.append(("", True))

		# Build right-column note lines
		note_lines: list[tuple[str, tuple[int, int, int] | None, tuple[int, int, int] | None]] = []
		if not options.cornell_blank_notes:
			pdf.use_font("", 9.3)
			for lid, line in zip(section.line_ids, section.content):
				text = line.strip()
				if not text:
					note_lines.append(("", None, None))
					continue
				entries = section.entries_for_line(lid)
				full_entry = next((e for e in entries if e.is_full_line), None)
				fill_rgb, accent_rgb = (
					_HIGHLIGHT_RGB.get(full_entry.color, _HIGHLIGHT_RGB["yellow"])
					if full_entry is not None
					else (None, None)
				)
				for wl in pdf.wrap_lines(text, notes_w - 7):
					note_lines.append((wl, fill_rgb, accent_rgb))
				if options.include_notes:
					for entry in entries:
						note = entry.note.strip()
						if not note:
							continue
						snippet = (entry.quote or "").strip()
						if not entry.is_full_line and snippet:
							note_text = f"  Note ({snippet[:40]}): {note}"
						else:
							note_text = f"  Note: {note}"
						for nl in pdf.wrap_lines(note_text, notes_w - 7):
							note_lines.append((nl, None, None))

		cue_idx = 0
		note_idx = 0
		page_part = 0
		blank_lines_drawn = 0
		min_blank_lines = max(10, int(len(cue_lines) * (line_h / ruled_step)) + 3)

		while True:
			page_part += 1
			heading_text = section.heading if page_part == 1 else f"{section.heading} (cont.)"
			if pdf.get_y() + 45 > pdf.bottom_limit():
				pdf.add_page()
			body_top = _draw_cornell_column_header(pdf, x, pdf.get_y(), cue_w, notes_w, heading_text)
			avail_bottom = pdf.bottom_limit() - 2  # leave room for border

			y_cue = body_top + 2.5
			y_note = body_top + 2.5

			# Fill cues that fit on this page slice
			pdf.use_font("", 8.8)
			pdf.set_text_color(*_INK_RGB)
			while cue_idx < len(cue_lines):
				c_text, is_spacer = cue_lines[cue_idx]
				step = 2.0 if is_spacer else line_h * 0.94
				if y_cue + step > avail_bottom - 2:
					break
				if not is_spacer:
					pdf.set_xy(x + 2.8, y_cue)
					pdf.cell(cue_w - 5, step, c_text)
				y_cue += step
				cue_idx += 1

			# Fill notes (or blank ruled lines) that fit on this page slice
			if options.cornell_blank_notes:
				pdf.set_draw_color(222, 226, 236)
				pdf.set_line_width(0.2)
				y_line = body_top + ruled_step
				while y_line < avail_bottom - 2 and (blank_lines_drawn < min_blank_lines or y_line < y_cue + 4):
					pdf.line(x + cue_w + 3, y_line, x + w - 3, y_line)
					y_line += ruled_step
					blank_lines_drawn += 1
				y_note = y_line
			else:
				pdf.use_font("", 9.3)
				while note_idx < len(note_lines):
					n_text, fill_rgb, accent_rgb = note_lines[note_idx]
					step = 2.2 if not n_text else line_h
					if y_note + step > avail_bottom - 2:
						break
					if n_text:
						if fill_rgb is not None:
							pdf.set_fill_color(*fill_rgb)
							pdf.rect(x + cue_w + 1, y_note, notes_w - 2, step, style="F")
							if accent_rgb is not None:
								pdf.set_fill_color(*accent_rgb)
								pdf.rect(x + cue_w + 1, y_note, 1.4, step, style="F")
							pdf.use_font("B", 9.1)
						else:
							pdf.use_font("", 9.3)
						pdf.set_text_color(*_INK_RGB)
						pdf.set_xy(x + cue_w + 3.5, y_note)
						pdf.cell(notes_w - 6, step, n_text)
					y_note += step
					note_idx += 1

			min_body_h = 38.0 if page_part == 1 else 24.0
			row_bottom = max(y_cue + 2, y_note + 2, body_top + min_body_h)
			row_bottom = min(row_bottom, avail_bottom)

			pdf.set_draw_color(*_BORDER_RGB)
			pdf.set_line_width(0.35)
			pdf.rect(x, body_top, cue_w, row_bottom - body_top, style="D")
			pdf.rect(x + cue_w, body_top, notes_w, row_bottom - body_top, style="D")
			pdf.set_y(row_bottom)

			more_cues = cue_idx < len(cue_lines)
			more_notes = (not options.cornell_blank_notes and note_idx < len(note_lines)) or (
				options.cornell_blank_notes and blank_lines_drawn < min_blank_lines
			)
			if not more_cues and not more_notes:
				break
			pdf.add_page()

		# Draw Summary box at bottom of section
		summary_text = section.summary.strip()
		pdf.use_font("", 9.0)
		remaining = pdf.wrap_lines(summary_text, w - 8) if summary_text else []
		if remaining:
			first_slice = True
			while remaining:
				if pdf.get_y() + (24 if first_slice else 12) > pdf.bottom_limit():
					pdf.add_page()
				s_top = pdf.get_y()
				avail = pdf.bottom_limit() - s_top - 2
				head_h = 6.5 if first_slice else 2.0
				fit = max(1, int((avail - head_h - 2.0) // 4.8))
				chunk = remaining[:fit]
				remaining = remaining[fit:]
				summary_h = max(24.0, len(chunk) * 4.8 + 10.0) if first_slice else len(chunk) * 4.8 + 4.0
				pdf.set_fill_color(*_SOFT_BG_RGB)
				pdf.set_draw_color(*_BORDER_RGB)
				pdf.set_line_width(0.35)
				pdf.rect(x, s_top, w, summary_h, style="DF")
				if first_slice:
					pdf.set_xy(x + 3, s_top + 1.8)
					pdf.use_font("B", 8.0)
					pdf.set_text_color(*_BRAND_RGB)
					pdf.cell(w - 6, 4, pdf.txt("SUMMARY"))
					cur_y = s_top + 6.5
				else:
					cur_y = s_top + 2.0
				pdf.use_font("", 9.0)
				pdf.set_text_color(*_INK_RGB)
				for sl in chunk:
					pdf.set_xy(x + 3, cur_y)
					pdf.cell(w - 6, 4.8, sl)
					cur_y += 4.8
				pdf.set_y(s_top + summary_h + 6)
				if remaining:
					pdf.add_page()
				first_slice = False
		else:
			summary_h = 24.0
			if pdf.get_y() + summary_h > pdf.bottom_limit():
				pdf.add_page()
			s_top = pdf.get_y()
			pdf.set_fill_color(*_SOFT_BG_RGB)
			pdf.set_draw_color(*_BORDER_RGB)
			pdf.set_line_width(0.35)
			pdf.rect(x, s_top, w, summary_h, style="DF")
			pdf.set_xy(x + 3, s_top + 1.8)
			pdf.use_font("B", 8.0)
			pdf.set_text_color(*_BRAND_RGB)
			pdf.cell(w - 6, 4, pdf.txt("SUMMARY"))
			pdf.set_draw_color(210, 215, 226)
			pdf.set_line_width(0.2)
			for offset in (11.5, 18.0):
				pdf.line(x + 3.5, s_top + offset, x + w - 3.5, s_top + offset)
			pdf.set_y(s_top + summary_h + 6)


def _cloze_blank_label(number: int, target_text: str) -> str:
	underline_len = max(6, min(20, int(len(target_text.strip()) * 0.9) + 2))
	return f"[{number}: {'_' * underline_len}]"


def _build_cloze_line(
	line: str,
	entries: list[HighlightEntry],
	next_number: int,
	section_heading: str,
) -> tuple[str, list[tuple[int, str, str, str]], bool]:
	"""Return (redacted_text, answers_added, is_full_line_prompt)."""
	partials = sorted(
		[
			e for e in entries
			if not e.is_full_line and e.start is not None and e.end is not None and 0 <= e.start < e.end <= len(line)
		],
		key=lambda e: (e.start, -e.end),
	)
	answers: list[tuple[int, str, str, str]] = []
	if partials:
		out: list[str] = []
		cursor = 0
		num = next_number
		for entry in partials:
			if entry.start < cursor:
				continue
			out.append(line[cursor:entry.start])
			quote = line[entry.start:entry.end]
			out.append(_cloze_blank_label(num, quote))
			answers.append((num, quote.strip(), section_heading, entry.note.strip()))
			cursor = entry.end
			num += 1
		out.append(line[cursor:])
		return "".join(out), answers, False

	full_entry = next((e for e in entries if e.is_full_line), None)
	if full_entry is not None and line.strip():
		hint = f" (Hint: {full_entry.note.strip()})" if full_entry.note.strip() else ""
		prompt = f"[{next_number}: ______________________________]{hint}"
		answers.append((next_number, line.strip(), section_heading, full_entry.note.strip()))
		return prompt, answers, True

	return line, answers, False


def _render_cloze(pdf, document: ParsedDocument, options: PdfExportOptions):
	from fpdf.enums import XPos, YPos

	today = datetime.now().strftime("%b %d, %Y")
	pdf.add_page()
	pdf.draw_banner(
		"Cloze Active Recall Worksheet",
		["Fill in each numbered blank from memory.", f"Date: {today}", "Score: ____ / ____"],
	)

	w = pdf.usable_width()
	line_h = 5.6 * max(0.85, min(1.3, options.font_scale))
	all_answers: list[tuple[int, str, str, str]] = []
	section_blocks: list[tuple[str, list[tuple[str, bool]]]] = []

	next_num = 1
	for section in document.sections:
		section.ensure_line_ids()
		rendered_lines: list[tuple[str, bool]] = []
		has_blanks = False
		for lid, line in zip(section.line_ids, section.content):
			if not line.strip():
				continue
			entries = section.entries_for_line(lid)
			if not entries:
				rendered_lines.append((line.strip(), False))
				continue
			redacted, added, is_full = _build_cloze_line(line, entries, next_num, section.heading)
			if added:
				has_blanks = True
				next_num += len(added)
				all_answers.extend(added)
			rendered_lines.append((redacted if added else line.strip(), is_full))
		if has_blanks:
			section_blocks.append((section.heading, rendered_lines))

	if not all_answers:
		pdf.ln(8)
		pdf.use_font("B", 11)
		pdf.set_text_color(*_INK_RGB)
		pdf.multi_cell(
			w,
			6,
			pdf.txt("No highlights found in this reviewer yet."),
			new_x=XPos.LMARGIN,
			new_y=YPos.NEXT,
		)
		pdf.use_font("", 9.8)
		pdf.set_text_color(*_MUTED_RGB)
		pdf.multi_cell(
			w,
			5.5,
			pdf.txt(
				"Switch to Study Mode, highlight key terms or sentences, and re-export "
				"to generate a numbered fill-in-the-blank worksheet and Answer Key."
			),
			new_x=XPos.LMARGIN,
			new_y=YPos.NEXT,
		)
		return

	# Optional Word Bank (short phrase blanks only)
	if options.cloze_include_word_bank:
		short_words = [ans for _, ans, _, _ in all_answers if len(ans) <= 48]
		skipped_long = len(all_answers) - len(short_words)
		if short_words:
			rng = random.Random(f"{document.title}-{len(short_words)}")
			shuffled = list(short_words)
			rng.shuffle(shuffled)
			bank_text = "   *   ".join(shuffled)
			pdf.use_font("", 9.0)
			b_lines = pdf.wrap_lines(bank_text, w - 10)
			b_h = len(b_lines) * 5.0 + (14.5 if skipped_long else 10.0)
			if pdf.get_y() + b_h > pdf.bottom_limit():
				pdf.add_page()
			y0 = pdf.get_y()
			pdf.set_fill_color(*_SOFT_BG_RGB)
			pdf.set_draw_color(*_BRAND_RGB)
			pdf.set_line_width(0.35)
			pdf.rect(pdf.l_margin, y0, w, b_h, style="DF")
			pdf.set_xy(pdf.l_margin + 4, y0 + 2)
			pdf.use_font("B", 8.5)
			pdf.set_text_color(*_BRAND_RGB)
			pdf.cell(w - 8, 4.5, pdf.txt("WORD BANK"))
			cur_y = y0 + 7.2
			pdf.use_font("", 9.0)
			pdf.set_text_color(*_INK_RGB)
			for bl in b_lines:
				pdf.set_xy(pdf.l_margin + 4, cur_y)
				pdf.cell(w - 8, 5.0, bl)
				cur_y += 5.0
			if skipped_long:
				pdf.set_xy(pdf.l_margin + 4, cur_y + 0.5)
				pdf.use_font("I", 8.0)
				pdf.set_text_color(*_MUTED_RGB)
				pdf.cell(w - 8, 4.2, pdf.txt(f"({skipped_long} full-sentence blank(s) omitted from the word bank.)"))
			pdf.set_y(y0 + b_h + 6)

	for heading, lines in section_blocks:
		pdf.draw_section_heading(heading)
		for text, is_full in lines:
			pdf.use_font("" if not is_full else "B", 9.7)
			wrapped = pdf.wrap_lines(text, w - 4)
			for wl in wrapped:
				if pdf.get_y() + line_h > pdf.bottom_limit():
					pdf.add_page()
				pdf.set_text_color(*_INK_RGB)
				pdf.set_x(pdf.l_margin + 1)
				pdf.cell(w - 2, line_h, wl, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
			if is_full:
				pdf.set_draw_color(205, 210, 222)
				pdf.set_line_width(0.25)
				y_rule = pdf.get_y() + 4.5
				if y_rule < pdf.bottom_limit():
					pdf.line(pdf.l_margin + 6, y_rule, pdf.l_margin + w - 4, y_rule)
					pdf.set_y(y_rule + 2.5)
			else:
				pdf.ln(1.3)

	if options.cloze_include_answer_key:
		pdf.add_page()
		pdf.draw_section_heading(f"Answer Key ({len(all_answers)} items)")
		for num, answer, heading, note in all_answers:
			text = f"{num}. {answer}  [{heading}]"
			pdf.use_font("B", 9.4)
			a_lines = pdf.wrap_lines(text, w - 4)
			n_lines = pdf.wrap_lines(f"    Note: {note}", w - 6) if note else []
			needed = (len(a_lines) + len(n_lines)) * 4.8 + 2.5
			if pdf.get_y() + needed > pdf.bottom_limit():
				pdf.add_page()
			pdf.set_text_color(*_INK_RGB)
			for al in a_lines:
				pdf.set_x(pdf.l_margin + 1)
				pdf.cell(w - 2, 4.8, al, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
			if n_lines:
				pdf.use_font("I", 8.6)
				pdf.set_text_color(*_MUTED_RGB)
				for nl in n_lines:
					pdf.set_x(pdf.l_margin + 2)
					pdf.cell(w - 4, 4.6, nl, new_x=XPos.LMARGIN, new_y=YPos.NEXT)
			pdf.ln(1.4)


def _draw_card_box(pdf, x: float, y: float, w: float, h: float, side_label: str, tag_label: str, text: str, is_back: bool):
	# Soft outer fill + dashed cut outline
	pdf.set_fill_color(248, 250, 255) if is_back else pdf.set_fill_color(255, 255, 255)
	pdf.set_draw_color(170, 178, 196)
	pdf.set_line_width(0.28)
	pdf.set_dash_pattern(dash=2.0, gap=1.8)
	pdf.rect(x, y, w, h, style="DF")
	pdf.set_dash_pattern()

	# Accent bar along top of card
	pdf.set_fill_color(46, 158, 108) if is_back else pdf.set_fill_color(*_BRAND_RGB)
	pdf.rect(x, y, w, 1.8, style="F")

	# Header label row
	pdf.use_font("B", 7.2)
	pdf.set_text_color(46, 158, 108) if is_back else pdf.set_text_color(*_BRAND_RGB)
	pdf.set_xy(x + 3.5, y + 3.2)
	pdf.cell(w * 0.45, 4, pdf.txt(side_label))
	if tag_label:
		pdf.use_font("", 7.0)
		pdf.set_text_color(*_MUTED_RGB)
		pdf.set_xy(x + w * 0.42, y + 3.2)
		clean_tag = tag_label[:26] + ("..." if len(tag_label) > 26 else "")
		pdf.cell(w * 0.54, 4, pdf.txt(clean_tag), align="R")

	if not text.strip():
		# Blank lined write-in card
		pdf.set_draw_color(222, 226, 236)
		pdf.set_line_width(0.2)
		cur_y = y + 15
		while cur_y < y + h - 6:
			pdf.line(x + 4, cur_y, x + w - 4, cur_y)
			cur_y += 7.0
		return

	# Auto-fit body text vertically inside the card
	body_top = y + 9.0
	body_h = h - 12.5
	inner_w = w - 8.0
	chosen_size = 10.0
	chosen_lines: list[str] = []
	line_h = 4.6
	for try_size in (10.5, 9.5, 8.5, 7.6, 6.9):
		pdf.use_font("B" if not is_back else "", try_size)
		line_h = max(3.3, try_size * 0.48)
		wrapped = pdf.wrap_lines(text.strip(), inner_w)
		if len(wrapped) * line_h <= body_h:
			chosen_size = try_size
			chosen_lines = wrapped
			break
		chosen_size = try_size
		chosen_lines = wrapped

	max_lines = max(1, int(body_h / line_h))
	if len(chosen_lines) > max_lines:
		chosen_lines = chosen_lines[:max_lines]
		last = chosen_lines[-1]
		chosen_lines[-1] = (last[:-3] + "...") if len(last) > 4 else "..."

	total_text_h = len(chosen_lines) * line_h
	start_y = body_top + max(0.0, (body_h - total_text_h) / 2.0)
	pdf.use_font("B" if not is_back else "", chosen_size)
	pdf.set_text_color(*_INK_RGB)
	cur_y = start_y
	for line in chosen_lines:
		pdf.set_xy(x + 4.0, cur_y)
		pdf.cell(inner_w, line_h, line, align="C")
		cur_y += line_h


def _render_cards(pdf, document: ParsedDocument, options: PdfExportOptions):
	from file_handler import Flashcard

	cards = document.get_study_cards(include_highlights=options.cards_include_highlights)
	if not cards:
		cards = [Flashcard(id=f"blank-{i}", front="", back="", tags=["Blank template"]) for i in range(1, 9)]

	pdf.suppress_running_header = True
	left_m = 12.0
	top_m = 16.0
	bottom_m = 14.0
	usable_w = pdf.w - (left_m * 2)
	usable_h = pdf.h - top_m - bottom_m

	def _sheet_caption(label: str):
		pdf.set_xy(left_m, 7.5)
		pdf.use_font("B", 8.5)
		pdf.set_text_color(*_MUTED_RGB)
		pdf.cell(usable_w, 5, pdf.txt(label), align="C")

	if options.card_layout == "fold":
		per_page = 4
		gap_y = 4.0
		card_h = (usable_h - gap_y * (per_page - 1)) / per_page
		half_w = usable_w / 2.0
		total_sheets = (len(cards) + per_page - 1) // per_page
		for sheet_idx in range(total_sheets):
			pdf.add_page()
			_sheet_caption(f"{document.title}  |  Fold-in-Half Cards (Sheet {sheet_idx + 1}/{total_sheets}) — Cut rows, fold center line")
			batch = cards[sheet_idx * per_page:(sheet_idx + 1) * per_page]
			for r_idx, card in enumerate(batch):
				card_num = sheet_idx * per_page + r_idx + 1
				tag = card.tags[0] if card.tags else ""
				y = top_m + r_idx * (card_h + gap_y)
				_draw_card_box(pdf, left_m, y, half_w, card_h, f"FRONT #{card_num}", tag, card.front, is_back=False)
				_draw_card_box(pdf, left_m + half_w, y, half_w, card_h, f"BACK #{card_num}", tag, card.back, is_back=True)
				# Bold dashed fold line down center
				pdf.set_draw_color(*_BRAND_RGB)
				pdf.set_line_width(0.35)
				pdf.set_dash_pattern(dash=1.2, gap=1.2)
				pdf.line(left_m + half_w, y, left_m + half_w, y + card_h)
				pdf.set_dash_pattern()
		return

	# Default: Duplex 2x4 grid (back page horizontally mirrored for flip-on-long-edge printing)
	cols, rows = 2, 4
	per_page = cols * rows
	gap_x, gap_y = 4.0, 4.0
	card_w = (usable_w - gap_x * (cols - 1)) / cols
	card_h = (usable_h - gap_y * (rows - 1)) / rows
	total_sheets = (len(cards) + per_page - 1) // per_page

	for sheet_idx in range(total_sheets):
		batch = cards[sheet_idx * per_page:(sheet_idx + 1) * per_page]

		# Front sheet
		pdf.add_page()
		_sheet_caption(f"{document.title}  |  FRONTS (Sheet {sheet_idx + 1}/{total_sheets}) — Print double-sided, flip on long edge")
		for idx, card in enumerate(batch):
			r, c = divmod(idx, cols)
			x = left_m + c * (card_w + gap_x)
			y = top_m + r * (card_h + gap_y)
			card_num = sheet_idx * per_page + idx + 1
			tag = card.tags[0] if card.tags else ""
			_draw_card_box(pdf, x, y, card_w, card_h, f"FRONT #{card_num}", tag, card.front, is_back=False)

		# Mirrored back sheet
		pdf.add_page()
		_sheet_caption(f"{document.title}  |  BACKS (Sheet {sheet_idx + 1}/{total_sheets}) — Mirrored for long-edge duplex alignment")
		for idx, card in enumerate(batch):
			r, c = divmod(idx, cols)
			mirrored_c = (cols - 1) - c
			x = left_m + mirrored_c * (card_w + gap_x)
			y = top_m + r * (card_h + gap_y)
			card_num = sheet_idx * per_page + idx + 1
			tag = card.tags[0] if card.tags else ""
			_draw_card_box(pdf, x, y, card_w, card_h, f"BACK #{card_num}", tag, card.back, is_back=True)


def _draw_ruled_box(pdf, x: float, y: float, w: float, h: float, line_count: int = 0):
	pdf.set_fill_color(255, 255, 255)
	pdf.set_draw_color(*_BORDER_RGB)
	pdf.set_line_width(0.3)
	pdf.rect(x, y, w, h, style="DF")
	if line_count > 0:
		pdf.set_draw_color(218, 222, 232)
		pdf.set_line_width(0.2)
		step = (h - 6.0) / (line_count + 1)
		for idx in range(1, line_count + 1):
			ly = y + 4.0 + idx * step
			pdf.line(x + 3, ly, x + w - 3, ly)


def _sq3r_survey_points(section: DocumentSection) -> list[str]:
	points: list[str] = []
	seen: set[str] = set()

	def _add(text: str):
		clean = re.sub(r"\s+", " ", str(text or "")).strip()
		key = clean.casefold()
		if clean and key not in seen:
			seen.add(key)
			points.append(clean)

	for line in collect_heading_lines(section, limit=8):
		_add(line)
	for entry in section.entries:
		_add(entry.quote or entry.note)
		if len(points) >= 8:
			break
	return points[:8]


def _render_sq3r(pdf, document: ParsedDocument, options: PdfExportOptions):
	today = datetime.now().strftime("%b %d, %Y")
	pdf.add_page()
	pdf.draw_banner(
		"SQ3R Workbook",
		[
			f"{len(document.sections)} section(s)",
			f"Date: {today}",
			"Name: ____________________",
			"Survey - Question - Read - Recite - Review",
		],
	)
	x = pdf.l_margin
	w = pdf.usable_width()

	def ensure_space(height: float):
		if pdf.get_y() + height > pdf.bottom_limit():
			pdf.add_page()

	def draw_label(text: str):
		y = pdf.get_y()
		pdf.use_font("B", 8.0)
		pdf.set_text_color(*_BRAND_RGB)
		pdf.set_xy(x, y)
		pdf.cell(w, 4.6, pdf.txt(text))
		pdf.set_y(y + 5.0)

	for sec_idx, section in enumerate(document.sections):
		if sec_idx > 0:
			ensure_space(60)
			pdf.set_y(pdf.get_y() + 2)
		pdf.draw_section_heading(section.heading)

		# 1. Survey
		survey_lines: list[str] = []
		pdf.use_font("", 9.0)
		for point in _sq3r_survey_points(section):
			survey_lines.extend(pdf.wrap_lines(f"- {point}", w - 6))
		if not survey_lines:
			survey_lines.append("- (No headings or highlights in this section yet.)")
		survey_lines = survey_lines[:7]
		survey_lines.extend(pdf.wrap_lines("- Big picture: ________________________________________________", w - 6))
		draw_label("1. SURVEY - Skim headings, highlights, and structure.")
		box_h = max(16.0, len(survey_lines) * 4.9 + 7.0)
		ensure_space(box_h + 5.0)
		top = pdf.get_y()
		_draw_ruled_box(pdf, x, top, w, box_h)
		pdf.use_font("", 9.0)
		pdf.set_text_color(*_INK_RGB)
		cur = top + 3.0
		for line in survey_lines:
			pdf.set_xy(x + 3, cur)
			pdf.cell(w - 6, 4.9, line)
			cur += 4.9
		pdf.set_y(top + box_h + 5.0)

		# 2. Question
		draw_label("2. QUESTION - Write questions to answer while reading.")
		prompts: list[str] = []
		seen_prompts: set[str] = set()
		for heading_line in collect_heading_lines(section, limit=5):
			prompt = heading_to_question(heading_line)
			key = prompt.casefold()
			if prompt and key not in seen_prompts:
				seen_prompts.add(key)
				prompts.append(prompt)
		if not prompts:
			prompts.append("What is the main idea of this section?")
		for idx, prompt in enumerate(prompts[:5], start=1):
			pdf.use_font("", 9.0)
			wrapped = pdf.wrap_lines(f"{idx}. {prompt}", w - 6)
			q_h = len(wrapped) * 4.9 + 16.0
			ensure_space(q_h)
			top = pdf.get_y()
			pdf.set_text_color(*_INK_RGB)
			for li, line in enumerate(wrapped):
				pdf.set_xy(x + 2, top + li * 4.9)
				pdf.cell(w - 6, 4.9, line)
			ans_top = top + len(wrapped) * 4.9 + 2.0
			pdf.set_draw_color(218, 222, 232)
			pdf.set_line_width(0.2)
			for off in (5.0, 10.5):
				pdf.line(x + 4, ans_top + off, x + w - 4, ans_top + off)
			pdf.set_y(ans_top + 14.0)
		pdf.set_y(pdf.get_y() + 4.0)

		# 3. Read & 4. Recite
		draw_label("3. READ & 4. RECITE - Read closely, then summarize from memory.")
		recite_h = 42.0
		ensure_space(recite_h + 5.0)
		top = pdf.get_y()
		_draw_ruled_box(pdf, x, top, w, recite_h, line_count=5)
		pdf.set_y(top + recite_h + 5.0)

		# 5. Review checklist
		draw_label("5. REVIEW - Check your recall.")
		checklist = [
			"Answered every question",
			"Recited the section from memory",
			"Marked missed terms for flashcards or quiz",
			"Reviewed this section again later",
		]
		check_h = 8.5 * len(checklist) + 4.0
		ensure_space(check_h)
		top = pdf.get_y()
		pdf.set_draw_color(*_BORDER_RGB)
		pdf.set_line_width(0.3)
		pdf.rect(x, top, w, check_h, style="D")
		cur = top + 3.0
		for item in checklist:
			pdf.set_draw_color(*_INK_RGB)
			pdf.set_line_width(0.35)
			pdf.rect(x + 4, cur + 0.8, 3.4, 3.4, style="D")
			pdf.use_font("", 8.8)
			pdf.set_text_color(*_INK_RGB)
			pdf.set_xy(x + 10, cur)
			pdf.cell(w - 14, 5.0, pdf.txt(item))
			cur += 8.5
		pdf.set_y(top + check_h + 2.0)


def export_study_pdf(
	document: ParsedDocument,
	output_path: str | Path,
	options: PdfExportOptions | None = None,
) -> Path:
	"""Generate a printable strategy-specific PDF from a ParsedDocument."""
	ok, msg = pdf_maker_available()
	if not ok:
		raise RuntimeError(msg)

	opts = options or PdfExportOptions()
	template_id = str(opts.template or "classic").lower()
	meta = next((item for item in PDF_TEMPLATES if item["id"] == template_id), PDF_TEMPLATES[0])

	StudyPDF = _build_pdf_class()
	pdf = StudyPDF(document.title or "Untitled Reviewer", meta["label"], opts)

	if template_id == "cornell":
		_render_cornell(pdf, document, opts)
	elif template_id == "cloze":
		_render_cloze(pdf, document, opts)
	elif template_id == "cards":
		_render_cards(pdf, document, opts)
	elif template_id == "sq3r":
		_render_sq3r(pdf, document, opts)
	else:
		_render_classic(pdf, document, opts)

	target = Path(output_path)
	if target.suffix.lower() != ".pdf":
		target = target.with_name(f"{sanitize_filename(target.stem, 'study_guide')}.pdf")
	target.parent.mkdir(parents=True, exist_ok=True)
	tmp_path: Path | None = None
	try:
		with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as tmp_file:
			tmp_path = Path(tmp_file.name)
		pdf.output(str(tmp_path))
		os.replace(tmp_path, target)
		tmp_path = None
	except Exception:
		if tmp_path is not None:
			try:
				tmp_path.unlink()
			except OSError:
				pass
		raise
	return target