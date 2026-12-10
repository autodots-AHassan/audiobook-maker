# Audiobook Maker

Turn PDF, EPUB, DOCX and TXT books into audiobooks using the voices on your Mac.
Choose a single M4B with chapters, one MP3 per chapter, or both. Audiobook Maker
runs in Terminal with keyboard navigation and optional spoken feedback.

## Install

1. Open Terminal. Press Command–Space, type **Terminal**, then press Return.
2. If you need Homebrew, follow the [Homebrew installation instructions].
   At the end, follow any **Next steps** that Homebrew prints.
3. In Terminal, paste this command and press Return.

       brew install sitinox/tap/audiobook-maker

4. Check the installed version.

       audiobook --version

If you used the old Audiobook Maker installer, follow the [migration steps].

## Convert a book

Use **Up** and **Down** to move, **Return** to select, **Escape** to go back
and **r** to repeat the selected item. In long lists such as the voice list,
type part of a name to search. Delete removes the last search character.
While you type, **r** is part of the search. Press an arrow key, then **r**
to repeat the selection. In a text field, type **r** then **Return** to repeat
the prompt. Paste a standalone lowercase **r** to enter it as text.
At the reading speed prompt, **r** repeats immediately.

1. Run `audiobook` and select **Choose books**. On the first run, choose a
   project folder, an audio format and what to do with original books.
2. Put a copy of your book in **Books to Convert** in that folder. If you
   accepted the suggested folder, open it in Finder with this command.

       open "$HOME/Audiobook Maker/Books to Convert"

3. Run `audiobook` and select a book or **All books**. Review the title, author
   and opening sections as needed, then choose **Create audiobook** and
   **Start conversion**. Press Control-C to stop an active conversion.
4. Terminal tells you where to find the finished audiobook. The project
   folder also contains **Reports**.

EPUBs must be free of DRM. PDFs need selectable text. To supply cover art,
put a JPEG or PNG next to the book with the same name, such as
`My Book.jpg` next to `My Book.txt`.

## Change settings

Run `audiobook --settings` or select **Settings** from the main menu. Changes
save as you make them. When you leave Settings, Audiobook Maker says
**Settings saved** if you changed anything. Use **Reset settings** to restore
one preference or all preferences. To view settings, run
`audiobook --show-settings`.

- **Quiet** gives you essential messages and results.
- **Standard** adds progress, elapsed time and an estimate of time remaining.
- **Detailed** adds chapter-by-chapter results and narration details.

Spoken prompts, spoken progress, spoken completion, the completion sound and
macOS notifications have separate switches. With VoiceOver reading Terminal,
leave app speech off unless you want both voices.

If your saved project folder is missing, choose **Books and audio**, then
**Project folder**, and enter the folder where you keep your books.

## Update or uninstall

To update Audiobook Maker, run these two commands.

    brew update
    brew upgrade sitinox/tap/audiobook-maker

To remove Audiobook Maker, run this command. Your settings and project files
stay on your Mac for a future reinstall.

    brew uninstall sitinox/tap/audiobook-maker

See the [command-line guide] for unattended conversion, or run `audiobook --help`.
For release notes, see the [changelog]. Audiobook Maker uses the [MIT licence].

[Homebrew installation instructions]: https://brew.sh/
[migration steps]: docs/migration.md
[command-line guide]: docs/command-line.md
[changelog]: CHANGELOG.md
[MIT licence]: LICENSE
