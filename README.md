# Audiobook Maker

[![CI](https://github.com/sitinox/audiobook-maker/actions/workflows/ci.yml/badge.svg)](https://github.com/sitinox/audiobook-maker/actions/workflows/ci.yml)

Audiobook Maker is an accessible macOS command-line application that converts DRM-free PDF, TXT, DOCX, and EPUB books into chaptered MP3 audiobooks, single-file M4B audiobooks, or both.

It is designed for keyboard and VoiceOver use.

## Terminal preview

![Audiobook Maker running in macOS Terminal, showing version 1.0.0, the configured project folder, one EPUB source book, and output-format choices.](docs/terminal-demo.svg)

## Main features

- Converts PDF, TXT, DOCX, and DRM-free EPUB books.
- Creates separately tagged MP3 chapters, one chaptered M4B, or both.
- Embeds chapters, title, author, narrator, cover art, and other metadata.
- Reviews front matter and suggests titles and authors before conversion.
- Supports fully non-interactive conversion for scripts and repeatable workflows.
- Includes a browser-based web server for uploading books and downloading finished audiobooks.
- Processes independent tracks concurrently, using the machine's CPU cores by default.
- Uses the native macOS speech API directly, with the `say` command as a fallback.
- Uses EPUB artwork, companion images, PDF first-page artwork, or suitable DOCX images when available.
- Estimates audiobook duration and verifies completed audio.
- Produces a conversion report for each book.
- Provides spoken and macOS completion notifications.
- Lets users keep, archive, uniquely rename, or move successfully converted originals to the Bin.
- Protects existing output and source books when conversion fails or is cancelled.
- Lets users choose where the Audiobook Maker project folder is stored.
- Includes a repeatable macOS installer and matching uninstaller.

## Requirements

Audiobook Maker supports macOS and Python 3.9 through 3.14.

It requires:

- Python 3.9 or newer;
- ffmpeg and ffprobe;
- Poppler, including `pdftotext`;
- the Python packages declared in `pyproject.toml`.

Speech synthesis uses the native macOS speech API and falls back to the built-in
`say` command when needed. Desktop notifications use `say` and `osascript`.

## Installation

### Simple macOS installer

Download these files from the latest GitHub release:

- `Install Audiobook Maker.command`
- `Uninstall Audiobook Maker.command`

Open `Install Audiobook Maker.command`. The installer:

- checks that it is running on macOS;
- installs Python, ffmpeg, and Poppler with Homebrew when required;
- creates a private Python environment in `~/Library/Application Support/Audiobook Maker`;
- installs the `audiobook` command in `~/.local/bin`;
- adds that command folder to the Terminal PATH once;
- verifies the installed version.

The installer is safe to run again when updating or repairing the installation.

If macOS blocks the downloaded installer, open System Settings, choose Privacy & Security, and allow the installer to run.

After installation, open a new Terminal window and run:

    audiobook

To uninstall the program, open `Uninstall Audiobook Maker.command`. The uninstaller removes the managed command and Python environment but preserves settings, source books, finished audiobooks, chapter text, extracted text, and reports.

### Install from source

Developers can install from a local checkout:

    git clone https://github.com/sitinox/audiobook-maker.git
    cd audiobook-maker
    python3 -m venv .venv
    source .venv/bin/activate
    python -m pip install .

Run it with:

    audiobook

## Basic use

1. Run `audiobook`.
2. Choose or confirm the project folder when prompted.
3. Put a DRM-free PDF, TXT, DOCX, or EPUB book in its `Books to Convert` folder.
4. Run `audiobook` again.
5. Follow the spoken and written prompts.

Audiobook Maker guides you through output format, voice, speech rate, bitrate, title, author, front matter, and original-file handling.

Useful commands:

    audiobook --help
    audiobook --settings
    audiobook --changelog
    audiobook --version

## Non-interactive use

Use `--non-interactive` or its `--yes` alias to run without prompts.

Process one explicit source file:

    audiobook \
      --source "/path/to/Book.epub" \
      --non-interactive \
      --title "Book Title" \
      --author "Author Name" \
      --front-matter skip \
      --output both \
      --original archive \
      --project-dir "$HOME/Audiobook Maker"

Process every supported file in the configured `Books to Convert` folder:

    audiobook --all --non-interactive

Available overrides include:

- `--title` and `--author`;
- `--front-matter keep|skip`;
- `--output mp3|m4b|both`;
- `--original keep|archive|trash`;
- `--project-dir`;
- `--voice`, `--rate`, and `--bitrate`;
- `--jobs N` to limit concurrent track processing (`--jobs 1` disables parallelism);
- `--force`.

In non-interactive mode, Audiobook Maker uses command-line values first, then saved settings and detected metadata. It fails clearly instead of falling back to a prompt when required configuration is missing.

## Web server

Audiobook Maker also includes a web server so people can convert books from a browser: upload a book, choose a voice, speech rate, bitrate, front matter, and output format, follow the conversion log live, then download the M4B, a ZIP of every file, and the report.

Start it on the current computer:

    audiobook-web

Then open <http://localhost:8000/>. To let other computers on the network visit it:

    audiobook-web --host 0.0.0.0 --port 8000 --data-dir "$HOME/Audiobook Web Data"

Options:

- `--host` and `--port` choose the listening address (default `127.0.0.1:8000`);
- `--data-dir` stores uploads and finished audiobooks (default: a temporary folder);
- `--max-upload-mb` limits upload size (default 100);
- `--keep-hours` deletes finished jobs after this many hours (default 24).

Conversions run one book at a time in a queue. Each job gets a private, unguessable link, and visitors only see their own jobs. The server has no login, so put it behind a reverse proxy with HTTPS and authentication before exposing it to the public internet.

On macOS the server uses macOS voices. On Linux it uses [eSpeak NG](https://github.com/espeak-ng/espeak-ng) when the macOS `say` command is unavailable. A Dockerfile is included for Linux hosting:

    docker build -t audiobook-maker .
    docker run -p 8000:8000 -v audiobook-data:/data audiobook-maker

## Supported formats

### Input

- PDF
- TXT
- DOCX
- DRM-free EPUB

### Output

**MP3:** a folder containing separately tagged chapter files.

**M4B:** one audiobook containing embedded chapter markers and metadata.

**Both:** an M4B audiobook plus MP3 chapters in an `MP3` subfolder.

## Cover art

Audiobook Maker can use:

- artwork stored inside an EPUB;
- a companion image with the same filename as the source book;
- suitable artwork from the first page of a PDF;
- a suitable early embedded image from a DOCX file.

Companion artwork takes priority over automatically detected artwork. Books without usable artwork can still be converted.

## Accessibility

Audiobook Maker was developed for keyboard and VoiceOver use.

Interactive prompts are written to Terminal and spoken aloud. Choices can be repeated by typing `r`, and completion is announced with speech and a macOS notification.

The non-interactive mode avoids prompts entirely and is suitable for scripts, shortcuts, and repeatable automated workflows.

The interface avoids requiring mouse interaction and keeps important progress and error information available as Terminal text.

## File safety

Audiobook Maker stages new MP3 and M4B output before replacing existing files. Failed or cancelled conversions do not publish partial output or trigger handling of the original source book.

Settings are written atomically, damaged settings files are preserved for inspection, and temporary conversion files are cleaned after successful, failed, and cancelled operations.

## Current limitations

- The command-line app is macOS-only; the web server also runs on Linux with eSpeak NG voices.
- It does not remove or bypass DRM.
- PDF chapter detection depends on the structure and quality of extracted text.
- Scanned image-only PDFs require OCR before conversion.
- Unusually structured books may need manual chapter or front-matter decisions.
- Speech generation depends on voices supplied by macOS.

## Documentation

- [Development and contribution guidance](CONTRIBUTING.md)
- [Release history](CHANGELOG.md)
- [Licence](LICENSE)
- [Bugs and feature requests](https://github.com/sitinox/audiobook-maker/issues)

## Licence

Audiobook Maker is free software licensed under the GNU General Public License version 3 or any later version.
