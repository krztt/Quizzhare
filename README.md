# Quizzhare

Quizzhare is an offline study app for students. It keeps your reviewers, PDFs, and quizzes in one library. You can read, highlight, make flashcards, take quizzes, and export printable study sheets. All data stays on your computer.

## Features

- **Library** — Organize materials by course. Search and filter between reviewers/PDFs and quizzes. Resume where you stopped.
- **Import** — Import `.pdf`, `.revx`, `.docx`, `.txt`, `.md`, and quiz `.json` files. Copy them into the app library or link to the original path.
- **Reviewers (`.revx`)** — Create a reviewer from 4 templates:
  - Study Notes: multi-section reader with highlights, inline notes, and edit mode.
  - Cornell 3-Zone: cue column, notes zone, and summary box.
  - Cloze Active Recall: highlights turn into fill-in-the-blank prompts.
  - Flashcards (FSRS): opens a card deck with spaced repetition.
- **Study modes**
  - **Study** — Read, highlight with colors, add notes, and cover lines for recall.
  - **Cornell** — Cover notes and quiz yourself from the cue questions.
  - **Cloze** — Reveal and grade blanks one by one.
  - **Flashcards** — Spaced repetition with Again / Hard / Good / Easy grading (FSRS when installed). Add and edit cards by hand.
  - **Blurt** — Write or speak everything you remember, then see which key terms you missed. Supports offline voice input (optional Whisper model) and Pomodoro focus timers.
- **Quizzes** — Build quizzes with multiple-choice and identification questions. Run them, see your score, and add questions anytime.
- **Printable PDF export** — Export your reviewer as a Classic Study Guide, Cornell Notes Sheet, Cloze worksheet, or printable flashcard grid.

## Requirements

- Python 3.10 or newer
- [Flet](https://flet.dev) `>= 0.25.0`
- `pypdf`, `pypdfium2`, `pillow`

Install the base packages:

```bash
pip install -r requirements.txt
```

## Run

```bash
python main.py
```

Or with the Flet CLI:

```bash
flet run main.py
```

You can also build a desktop package with `flet build`.

## Getting started

1. **Create a course.** Click the `+` button beside **COURSES** in the sidebar. Enter a course name and click **Create course**. The app selects the new course.
2. **Add a reviewer or a quiz.**
   - To make a reviewer, click **New Reviewer**. Enter a title, select a template, and click **Create reviewer**. The app opens the new reviewer.
   - To make a quiz, click **New Quiz**. Enter a title, add a first question and answer if you want, and click **Create quiz**. The app opens the new quiz.
   - To add a file you already have, click **Import**. Select a `.pdf`, `.revx`, `.docx`, `.txt`, `.md`, or quiz `.json` file. Click **Import & open**.
   - Type your notes, or paste them into the reviewer. Highlight key terms so that you can use them in Cloze and Flashcards mode.
3. **Study.** Select a mode from the top bar of the reviewer: **Study**, **Cornell**, **Cloze**, **Flashcards**, or **Blurt**. For a quiz, click **Open** and answer the questions. The app saves your progress.
4. **Export a PDF.** Click the PDF icon on a reviewer card in the library, or open the export dialog in a reviewer. Select a template and click **Export PDF**. Install `fpdf2` first (see [Optional extras](#optional-extras)). The app saves the PDF in `assets/exports/`.

## Optional extras

These packages are optional. The app still runs without them and turns off the related features.

| Feature | Package | Notes |
| --- | --- | --- |
| PDF export | `fpdf2` | Needed to export study PDFs. |
| FSRS scheduling | `fsrs` | Uses a simpler scheduler if not installed. |
| Offline voice input | `faster_whisper`, `sounddevice` | Put the Whisper model in `assets/models/whisper` (set `QUIZZHARE_WHISPER_MODEL`, default `small`). |

```bash
pip install fpdf2 fsrs faster-whisper sounddevice
```

## Data storage

Quizzhare stores everything locally:

- `local_reviewer.db` — SQLite database for courses, materials, progress, study sessions, SRS state, and blurt attempts.
- `assets/reviewers/` — Created `.revx` reviewers.
- `assets/quizzes/` — Created quiz `.json` files.
- `assets/imports/` — Imported files copied into the app.
- `assets/exports/` — Exported study PDFs.

Back up `local_reviewer.db` and the `assets/` folder to save your work.

## Project structure

```
main.py                 Library UI, navigation, dialogs, courses and materials
database.py             SQLite schema and queries
file_handler.py         .revx and quiz parsing/saving, document models
theme.py                Shared Flet theme and UI helpers
components/
  pdf_viewer.py         Reviewer reader and study mode switching
  study_modes.py        Study, Cornell, Cloze, Flashcards, Blurt, Pomodoro, PDF export dialog
  srs_engine.py         Flashcard scheduling (FSRS with fallback)
  comprehension_helpers.py  Blurt key term extraction and matching
  voice_input.py        Offline speech-to-text
  pdf_maker.py          Printable PDF generation
  quiz_card.py          Quiz view
tests/                  Parser tests
```

## Tests

```bash
pip install pytest
pytest
```
