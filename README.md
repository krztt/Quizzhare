# Quizzhare

Quizzhare is an offline study app for students. It keeps your reviewers, PDFs, and quizzes in one library. You can read, highlight, make flashcards, take quizzes, and export printable study sheets. All data stays on your computer.

Quizzhare runs as a Python desktop app with Flet. It can also build for web, Android, Windows, Linux, and macOS.

## Screenshots

| Library | Study Notes |
| --- | --- |
| ![Library with courses, stat cards, and material cards](docs/screenshots/library.png) | ![Study Notes reviewer with highlights and notes](docs/screenshots/reviewer-study.png) |

| Flashcards | Quiz |
| --- | --- |
| ![Flashcards mode with deck counts and a card](docs/screenshots/flashcards.png) | ![Quiz with the correct answer marked](docs/screenshots/quiz.png) |

![Mastery and Progress dashboard](docs/screenshots/progress.png)

### Phone layout

<p>
  <img src="docs/screenshots/mobile-library.png" width="240" alt="Library at phone width">
  <img src="docs/screenshots/mobile-flashcards.png" width="240" alt="Flashcards at phone width">
</p>

## Features

- **Library** — Organize materials by course. Search across courses, reviewers, and quizzes. Filter between **All**, **Reviewers & PDFs**, and **Quizzes**. Resume where you stopped.
- **Import** — Import `.pdf`, `.revx`, quiz `.json`, and shared `.qshare` files. Copy them into the app library or link to the original path.
- **Reviewers (`.revx`)** — Create a reviewer from 4 templates:
  - **Study Notes** — Multi-section reader with highlights, inline notes, and edit mode.
  - **Cornell 3-Zone** — Cue column, notes zone, and summary box.
  - **Cloze Active Recall** — Highlights turn into fill-in-the-blank prompts.
  - **Flashcards (FSRS)** — Opens a card deck with spaced repetition and starter cards.
- **Study modes** — Open a reviewer and select a mode from the top bar:
  - **Document / PDF** — View the PDF pages or the saved reviewer text.
  - **Study Notes** — Read, highlight with 4 colors (yellow, green, pink, blue), add notes, and cover lines for recall.
  - **Cornell Notes** — Cover the notes and quiz yourself from the cue questions. The app can make cues from your highlights.
  - **Cloze Recall** — Reveal and grade blanks one by one. You can show hints and mix sections.
  - **Flashcards** — Spaced repetition with Again / Hard / Good / Easy grading (FSRS when installed). Add and edit cards by hand.
  - **Mixed Review** — Mix due, weak, and new items from all materials in a course.
  - **Blurting** — Write or speak everything you remember, then see which key terms you missed. Supports whole-document scope and offline voice input.
  - **Feynman Mode** — Explain the topic in plain words, with the source hidden. The app flags key concepts that are missing from your explanation. Supports offline voice input.
  - **SQ3R** — Work through 5 steps: Survey, Question, Read, Recite, and Review. The app saves your step progress.
  - **Pomodoro timer** — Focus and break timer with presets `25/5`, `15/3`, and `50/10`.
- **Quizzes** — Build quizzes with multiple-choice and identification questions. Run them, see your score, and add questions anytime. Answers are not case-sensitive.
- **Mastery & Progress** — See study activity for the last 14 days, progress by material, weak areas from blurt attempts, and cards that need attention.
- **Share with a peer** — Create a `.qshare` package for a reviewer or quiz. Send it by Bluetooth, copy the file, or share it on the local network with a link. The other learner uses **Import** → **Receive from a peer**. No internet is needed.
- **Encrypted backup and restore** — Save the database and library files in one `.qzb` backup. Restore checks the backup first and shows a preview before it replaces your data.
- **Printable PDF export** — Export your reviewer as a Classic Study Guide, Cornell Notes Sheet, Cloze Active Recall Worksheet, Printable Flashcard Grid, or SQ3R Workbook.
- **Appearance** — Open **Appearance** in the sidebar to change the app theme, the accent color, and the default reader theme:
  - **App themes** — Dark, Midnight, Ocean, Forest, Paper, Sepia, and Rose.
  - **Accent colors** — Blue, Violet, Green, Orange, Pink, and Teal.
  - **Reader themes** — Paper, Sepia, Mint, Night, and Dark. You can also switch the reader theme from the top bar of a reviewer.
  - The app saves your choices and loads them on the next start.
- **Phone layout** — At phone width, the app uses a compact layout. The sidebar moves into a menu button. Stat cards scroll sideways. Material cards show 2 per row. The flashcard header keeps its main actions and puts the 4 study switches in a **Flashcard options** dialog. See [Phone layout](#phone-layout) above.
- **Accessibility** — Buttons, headings, and live status messages have screen reader labels.

## Requirements

- Python 3.10 or newer
- [Flet](https://flet.dev) `>= 0.25.0`
- `pypdf`, `pypdfium2`, `pillow`, `cryptography`

| Package | Use |
| --- | --- |
| `flet` | UI framework |
| `pypdf` | Read text from PDF files |
| `pypdfium2` | Render PDF pages as images. On Android, wheels exist for 64-bit ARM only. |
| `pillow` | Image handling for PDF page rendering |
| `cryptography` | AES-256-GCM encryption for backups |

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

## Builds

The workflows in `.github/workflows/` run on each push to `main` and on manual dispatch (**Actions** → **Run workflow**). Each workflow uses Python 3.12 and `flet[cli]==0.86.5`.

| Workflow | Output | Notes |
| --- | --- | --- |
| Deploy Web to GitHub Pages | Web app at `https://krztt.github.io/Quizzhare/` | Enable Pages once in **Settings → Pages → Source: GitHub Actions**. |
| Build Mobile App | `quizzhare-android-apk` artifact | For 64-bit ARM (`arm64-v8a`) phones only. |
| Build Desktop Apps | `quizzhare-windows-x64.zip`, `quizzhare-linux-x64.tar.gz`, `quizzhare-macos.zip` | The macOS build is for Apple Silicon (`arm64`) only. |

The desktop workflow installs the Linux build packages on Ubuntu. It runs all 3 platforms in parallel. A failure on one platform does not stop the others.

`pyproject.toml` sets a Flutter dependency override for `jni` (`^1.3.0`). This fixes a Java bridge compile error in the Flet 0.86.5 desktop template.

Download the artifacts from the **Actions** tab of the repository. You can also build a desktop package by hand with `flet build windows`, `flet build linux`, or `flet build macos`.

## Getting started

1. **Create a course.** Click the `+` button beside **COURSES** in the sidebar. Enter a course name and click **Create course**. The app selects the new course.
2. **Add a reviewer or a quiz.**
   - To make a reviewer, click **New Reviewer**. Enter a title, select a template, and click **Create reviewer**. The app opens the new reviewer.
   - To make a quiz, click **New Quiz**. Enter a title, add a first question and answer if you want, and click **Create quiz**. The app opens the new quiz.
   - To add a file you already have, click **Import**. Select a `.pdf`, `.revx`, quiz `.json`, or shared `.qshare` file. Click **Import & open**.
   - Type your notes, or paste them into the reviewer. Highlight key terms so that you can use them in Cloze and Flashcards mode.
3. **Study.** Select a mode from the top bar of the reviewer: **Study Notes**, **Cloze Recall**, **Cornell Notes**, **Flashcards**, **Mixed Review**, **Blurting**, **Feynman Mode**, **SQ3R**, or **Document / PDF**. For a quiz, click **Open** and answer the questions. The app saves your progress.
4. **Export a PDF.** Click the PDF icon on a reviewer card in the library, or open the export dialog in a reviewer. Select a template and click **Export PDF**. Install `fpdf2` first (see [Optional extras](#optional-extras)). The app saves the PDF in `assets/exports/`.
5. **Share or back up.** Use **Share** on a material to make a `.qshare` file. Use **Backup** in the sidebar to open **Backup & Restore**. The app saves backups in `assets/exports/`.
6. **Change the look.** Use **Appearance** in the sidebar. Pick an app theme and an accent color. Pick a default reader theme. Click **Apply theme**.

## File formats

| File | What it holds |
| --- | --- |
| `.revx` | Reviewer data as JSON, version 3. Sections, lines, highlights, notes, cue questions, cards, and study state. Old v1 files load and convert to v3. |
| quiz `.json` | A title and a list of questions. |
| `.qshare` | Share package as a zip with a manifest, checksums, and material files. |
| `.qzb` | Encrypted backup as a zip with the database, library files, and a manifest. |

A quiz file looks like this:

```json
{
  "title": "Cell Biology Quiz",
  "questions": [
    {
      "type": "multiple_choice",
      "question": "Which part of the cell makes ATP?",
      "options": ["Nucleus", "Mitochondrion", "Ribosome"],
      "answer": "Mitochondrion"
    },
    {
      "type": "identification",
      "question": "Name the organelle that contains DNA in a plant cell.",
      "answer": "Nucleus"
    }
  ]
}
```

Quiz rules:

- Each question needs a type, a question, and an answer.
- `multiple_choice` needs at least 2 non-empty options. The answer must match one option.
- `identification` checks your typed answer against the answer without case sensitivity.
- A bare list of questions also loads. The file name becomes the title.

## Sharing with a peer

1. Click **Share** on a reviewer or quiz card.
2. The app creates a `.qshare` file in `assets/exports/`. Then select one way to send it:
   - **Send via Bluetooth** — Opens the system Bluetooth file tool (Windows: `fsquirt.exe`, Linux: `bluetooth-sendto`). Pick the other device.
   - **Copy path** or **Share on local network** — Start sharing, then give the link to the other learner. Sharing works only while the share dialog stays open.
3. On the other device, click **Import**:
   - Paste the link in **Share link from a peer**, then click **Download & import**.
   - Or use **Receive via Bluetooth**. On some systems, receive the file with your Bluetooth app first, then select the downloaded `.qshare` file in **Import**.

Notes:

- Both devices must be on the same Wi-Fi or hotspot for a network share.
- On Windows, allow Quizzhare on private networks if the firewall asks.
- The app checks file checksums, skips duplicates, reuses or creates the course, and adds the material to the library.
- The share link has a random token. The app stops the server when you close the dialog.
- Peer downloads have a size limit of 250 MB.

## Backup and restore

Open **Backup & Restore** in the sidebar.

To make a backup:

1. Enter a passphrase with at least 8 characters. Enter it again to confirm.
2. Select **Include source PDFs** if you want the PDF files in the backup. This makes the backup larger.
3. Click to create the backup. The app saves a `.qzb` file in `assets/exports/`.

A `.qzb` backup holds:

- A clean copy of `local_reviewer.db`.
- The `reviewers`, `quizzes`, `imports`, and `exports` folders.
- Source PDFs, only if you select **Include source PDFs**.
- A manifest with counts, file hashes, and app version.

Backup security and limits:

- The app encrypts the zip with AES-256-GCM. It derives the key from your passphrase with scrypt.
- A wrong passphrase or a changed byte fails the check.
- **Keep your passphrase safe. The app cannot recover it.**
- Limits: 5000 files and 512 MB uncompressed per backup.
- Backups made with a newer app version do not restore. Update the app first.
- Old backups from the earlier test format do not restore.

To restore:

1. Select a `.qzb` file and enter its passphrase.
2. Click **Preview backup**. The app shows current and backup counts for courses, materials, quizzes, and mixed sessions.
3. Confirm to restore. Restore replaces the current database and library folders with the backup data.
4. If restore fails, the app rolls back to your previous data.

## Optional extras

These packages are optional. The app still runs without them and turns off the related features.

| Feature | Package | Notes |
| --- | --- | --- |
| PDF export | `fpdf2` | Needed to export study PDFs. |
| FSRS scheduling | `fsrs` | Uses a simpler scheduler if not installed. |
| Offline voice input | `faster_whisper`, `sounddevice` | Used in Blurting, Feynman Mode, and SQ3R. |

```bash
pip install fpdf2 fsrs faster-whisper sounddevice
```

Voice input notes:

- Put a Whisper model in `assets/models/whisper/<model>`. The model folder needs `model.bin`, `config.json`, `tokenizer.json`, and one of `vocabulary.txt` or `vocabulary.json`.
- Set `QUIZZHARE_WHISPER_MODEL` to pick the model name. The default is `small`.
- Set `QUIZZHARE_WHISPER_MODEL_PATH` to use a model folder at another path.
- Recording stops on its own after 5 minutes.
- On Windows, you can also dictate with `Win+H` into a text field.

## Data storage

Quizzhare stores everything locally:

- `local_reviewer.db` — SQLite database for courses, materials, progress, study sessions, SRS state, blurt attempts, SQ3R state, mixed sessions, and app settings.

Databases from older versions upgrade on the next start. The app adds missing columns and keeps your data.
- `assets/reviewers/` — Created `.revx` reviewers.
- `assets/quizzes/` — Created quiz `.json` files.
- `assets/imports/` — Imported files copied into the app.
- `assets/exports/` — Exported study PDFs, backups (`.qzb`), and share files (`.qshare`).
- `assets/models/whisper/` — Optional Whisper model files for offline voice input.

Back up `local_reviewer.db` and the `assets/` folder to save your work. You can also use **Backup & Restore** to make an encrypted backup.

## Project structure

```
main.py                 Library UI, navigation, dialogs, courses and materials
database.py             SQLite schema and queries
file_handler.py         .revx and quiz parsing/saving, PDF helpers, document models
theme.py                App themes, accent colors, reader themes, and UI helpers
requirements.txt        Base Python packages
pyproject.toml          Flet app name, version, and Flutter dependency override
components/
  ui.py                 Shared study screen shells, modals, and empty states
  pdf_viewer.py         Reviewer reader and study mode switching
  study_modes.py        Study, Cornell, Cloze, Flashcards, Blurt, Feynman, SQ3R, Pomodoro, PDF export dialog
  srs_engine.py         Flashcard scheduling (FSRS with fallback)
  interleaved.py        Mixed Review queue helpers
  interleaved_session.py  Mixed Review session view
  comprehension_helpers.py  Blurt key term extraction and matching
  voice_input.py        Offline speech-to-text
  pdf_maker.py          Printable PDF generation
  quiz_card.py          Quiz view
  analytics_view.py     Mastery & Progress dashboard
  accessibility.py      Screen reader labels for controls
  backup.py             Encrypted backup and restore (.qzb)
  backup_crypto.py      AES-256-GCM encryption for backups
  backup_tools.py       Legacy backup format helper (tests only)
  peer_share.py         Share packages (.qshare)
  lan_share.py          Local network sharing
  bluetooth_share.py    Bluetooth file transfer helper
.github/workflows/      CI builds (web, Android, desktop)
tests/                  Unit tests
docs/screenshots/       Screenshots used in this README
assets/                 Local database and user files (created at run time)
```

## Tests

```bash
pip install pytest
pytest
```

The tests cover backup and restore, share files, LAN sharing, Bluetooth helpers, mixed review, reviewer parsing, and quiz loading. Run `pytest tests` to run only the test folder.
