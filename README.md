# Audiobook Maker

Turn PDF, EPUB, DOCX and TXT books into audiobooks using the voices on your
computer: macOS voices on a Mac, or eSpeak NG on Linux. Choose a single M4B with
chapters, one MP3 per chapter, or both. Audiobook Maker runs in Terminal with
keyboard navigation and optional spoken feedback, or in a web browser with
`audiobook-web`.

## Install

### macOS

1. Open Terminal. Press Command–Space, type **Terminal**, then press Return.
2. If you need Homebrew, follow the [Homebrew installation instructions].
   At the end, follow any **Next steps** that Homebrew prints.
3. In Terminal, paste this command and press Return.

       brew install sitinox/tap/audiobook-maker

4. Check the installed version.

       audiobook --version

If you used the old Audiobook Maker installer, follow the [migration steps].

### Linux

Install the tools Audiobook Maker uses, then install the app with pipx. On
Debian or Ubuntu:

    sudo apt install pipx ffmpeg poppler-utils espeak-ng
    pipx ensurepath
    pipx install git+https://github.com/sitinox/audiobook-maker

On Fedora use `sudo dnf install pipx ffmpeg poppler-utils espeak-ng`, and on
Arch use `sudo pacman -S python-pipx ffmpeg poppler espeak-ng`. Run
`audiobook --voices` to list the eSpeak NG voices. Completion sounds use
`canberra-gtk-play`, `pw-play` or `paplay`, notifications use `notify-send`,
and **Move to Bin** uses your desktop's Trash. Missing extras are skipped.

Audiobook Maker detects the speech engine when it starts. To choose one
yourself, set `AUDIOBOOK_MAKER_SPEECH_ENGINE` to `macos` or `espeak`.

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
   accepted the suggested folder, open it with this command. On Linux, use
   `xdg-open` instead of `open`.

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
notifications have separate switches. With VoiceOver reading Terminal,
leave app speech off unless you want both voices.

If your saved project folder is missing, choose **Books and audio**, then
**Project folder**, and enter the folder where you keep your books.

## Use the web interface

Run `audiobook-web`, then open <http://127.0.0.1:8000> in a browser. Upload a
book, review the title, author and opening sections, choose a voice, reading
speed, audio format and bitrate, then download the M4B, the MP3 chapters as a
ZIP and the report. Converted files are deleted after 24 hours.

    audiobook-web --host 127.0.0.1 --port 8000 --data-dir "$HOME/audiobook-web" \
      --max-upload-mb 200 --keep-hours 24 --max-workers 4

The web interface has no sign-in. Keep the default `127.0.0.1` address, or put
it behind a reverse proxy with authentication and HTTPS before you share it.
The included `Dockerfile` runs it on Linux with eSpeak NG:

    docker build -t audiobook-maker .
    docker run -p 8000:8000 -v audiobook-data:/data audiobook-maker

## Update or uninstall

To update Audiobook Maker, run these two commands.

    brew update
    brew upgrade sitinox/tap/audiobook-maker

To remove Audiobook Maker, run this command. Your settings and project files
stay on your Mac for a future reinstall.

    brew uninstall sitinox/tap/audiobook-maker

On Linux, update with `pipx upgrade audiobook-maker` and remove with
`pipx uninstall audiobook-maker`. Settings and project files stay.

To delete your saved settings as well, run this before uninstalling. Your books
and audiobooks are never deleted.

    audiobook --forget-settings

See the [command-line guide] for unattended conversion, or run `audiobook --help`.
For release notes, see the [changelog]. Audiobook Maker uses the [MIT licence].

[Homebrew installation instructions]: https://brew.sh/
[migration steps]: docs/migration.md
[command-line guide]: docs/command-line.md
[changelog]: CHANGELOG.md
[MIT licence]: LICENSE
