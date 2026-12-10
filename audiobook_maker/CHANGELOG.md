# Changelog

All notable changes to Audiobook Maker are documented in this file.

The project uses semantic versioning for public releases.

## [Unreleased]

- Run on Linux. Install with pipx, then download Piper voices with
  `audiobook --download-voice`. Without Piper, eSpeak NG reads the book.
  Settings, notifications, sounds and the Bin follow your desktop.
- Convert books in a browser with `audiobook-web`. Review the opening sections,
  preview voices, follow progress, cancel and download the results. The
  guides are under **Guide** in the web interface.
- Share the web interface behind Caddy for a password and HTTPS. The server
  limits uploads, document processing, storage and its queue, and deletes
  old books. It refuses requests from other websites. Download responses
  disable caching, and the app and supplied proxy redact private book URLs
  from request logs.
- Keep the web interface running with `brew services start audiobook-maker`,
  or the systemd unit in `deploy`. Save its port and data folder with
  `audiobook-web --save`.
- Keep finished books when the web interface restarts.
- List installed voices with `audiobook --voices`. Delete saved settings with
  `audiobook --forget-settings`.
- Finish M4B audiobooks when the project folder is on another drive.

## [2.0.1] - 2026-12-09

- Move through menus with the arrow keys, select with Return and go back with
  Escape. Press r to repeat the selection or prompt. Search for a voice by
  typing part of its name.
- Get one short message when a reading speed is invalid and a confirmation
  when you leave settings after making changes.
- Edit and save preferences with `audiobook --settings`. Use
  `audiobook --show-settings` to view them.
- Choose a book before reviewing its details and starting conversion.
- Read shorter progress messages, errors and reports. Use `--debug` for
  technical details.
- Repair a missing project folder without resetting other preferences.
  Development and release tests use separate settings files.

## [2.0.0] - 2026-12-09

- Install, upgrade and uninstall with Homebrew on Apple Silicon and Intel Macs.
  Migration from the 1.x installer keeps project files and preferences.
- Choose Quiet, Standard or Detailed output. Set prompt speech, progress speech,
  completion speech, sound and macOS notifications independently.
- Interactive choices save as you make them. Command-line overrides apply to one
  run. Reset individual preferences or all preferences.
- Use numbered menus with repeat, back and cancel options. Metadata fields accept
  literal text, including characters used as menu shortcuts.
- Read EPUB packages and write MP3 metadata without EbookLib or Mutagen.
  Audiobook Maker 2.0.0 is available under the MIT licence.

## [1.1.0] - 2026-07-27

### Faster track conversion

- Processes independent audiobook tracks concurrently, substantially reducing conversion time for books with multiple chapters.
- Uses the available CPU cores by default without creating more workers than there are tracks.
- Adds `--jobs N` to control the maximum number of concurrent tracks.
- Supports `--jobs 1` for the previous serial conversion behaviour.
- Starts longer tracks first while preserving the correct final chapter order.

### Speech synthesis

- Uses the native macOS speech API for concurrent speech-file generation.
- Falls back to the built-in macOS `say` command when the native speech API or selected voice is unavailable.
- Records the speech engine, MP3 encoding engine, and worker count in conversion reports.

### Documentation and testing

- Documents parallel conversion, native macOS speech synthesis, and the `--jobs` option.
- Adds regression tests for concurrent processing, serial fallback, worker limits, chapter ordering, native voice lookup, and `say` fallback.
- Expands the non-interactive end-to-end tests to cover worker selection.

## [1.0.0] - 2026-07-26

### Initial public release

Audiobook Maker 1.0.0 is the first stable public release. It consolidates the earlier private development milestones into one public version and establishes the supported installation, automation, safety, and testing baseline.

### Features

- Converts PDF, TXT, DOCX, and DRM-free EPUB books.
- Creates chapterised MP3 audiobooks, single-file M4B audiobooks, or both.
- Embeds chapters, title, author, narrator, cover art, and other metadata when available.
- Extracts EPUB artwork, PDF first-page artwork, suitable DOCX images, and companion cover files.
- Reviews front matter and suggests book metadata before conversion.
- Supports configurable macOS voices, speech rate, bitrate, output format, and original-file handling.
- Saves extracted text, chapter text, conversion reports, and completed audiobooks.
- Lets users choose the project storage folder rather than assuming iCloud Drive.
- Stores application settings in macOS Application Support.

### Non-interactive mode

- Adds `--non-interactive` with `--yes` as an alias.
- Supports one explicit source through `--source` or all project sources through `--all`.
- Supports command-line overrides for title, author, front matter, output format, original handling, project folder, voice, rate, bitrate, and forced replacement.
- Uses saved settings and detected metadata where appropriate.
- Fails clearly rather than falling back to prompts when required automation settings are missing.
- Includes end-to-end regression coverage proving that non-interactive runs do not call interactive functions.

### Reliability and safety

- Stages MP3 and M4B output before replacing an existing successful audiobook.
- Prevents failed encoding, tagging, or verification from publishing partial final output.
- Preserves existing output when a replacement conversion fails or is cancelled.
- Handles original source books only after conversion completes successfully.
- Uses atomic settings writes and preserves damaged settings files for inspection.
- Validates speech rate, output duration, required tools, source paths, supported extensions, and conversion results.
- Cleans temporary files after successful, failed, and cancelled operations.

### Accessibility and interaction

- Provides a keyboard-led command-line workflow designed around VoiceOver use.
- Uses spoken prompts, repeatable menus, clear completion messages, and macOS notifications.
- Keeps project locations and conversion choices explicit rather than hidden.
- Provides a fully prompt-free mode for scripts and repeatable workflows.

### Engineering and distribution

- Reorganised the original script into a modular Python package.
- Added the installed `audiobook` command.
- Added standard Python packaging through `pyproject.toml`.
- Added an executable macOS installer and matching uninstaller.
- Made installation safe to repeat for updates or repair.
- Preserves books, outputs, reports, and settings during uninstall.
- Added automated regression coverage for conversion behaviour, file safety, settings, metadata, cover art, output modes, architecture, non-interactive operation, and installation.
- Added GitHub Actions testing on macOS with Python 3.9 through 3.14.
- Added wheel and source-distribution build checks.
- Licensed the project under GPL-3.0-or-later.

Earlier 2.x through 5.x numbers were private development milestones and were never published as formal GitHub releases.
