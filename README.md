# Audiobook Maker

Turn PDF, EPUB, DOCX and TXT books into audiobooks using the voices on your Mac
or Linux computer. Choose a single M4B with chapters, one MP3 per chapter, or
both. Audiobook Maker runs in Terminal with keyboard navigation and optional
spoken feedback, or in a web browser.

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

1. Install the tools Audiobook Maker uses. On Debian or Ubuntu, run this
   command. On Fedora and Arch, install the same tools with `dnf` or `pacman`.

       sudo apt install pipx ffmpeg poppler-utils espeak-ng

2. Install Audiobook Maker with Piper voices.

       pipx ensurepath
       pipx install "audiobook-maker[piper] @ git+https://github.com/sitinox/audiobook-maker"

3. Download a voice. Listen to each voice on the [Piper samples page] first.

       audiobook --download-voice en_US-lessac-medium

For an eSpeak NG installation, omit `[piper]` from the pipx command and skip
the voice download. Run `audiobook --voices`
to list the installed voices. To choose the speech engine, set
`AUDIOBOOK_MAKER_SPEECH_ENGINE` to `macos`, `piper` or `espeak`. Notifications,
the completion sound and the Bin use your desktop's tools when available.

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

Run `audiobook-web`, then open the address it prints in a browser. The
[web interface guide] explains each step. The web interface also shows these
guides under **Guide**.

To keep it running, start it as a service. On a Mac run
`brew services start audiobook-maker`. On Linux use
`deploy/audiobook-web.service`. To save a different port, run
`audiobook-web --port 8100 --save` and restart the server.

To share the web interface, put it behind [Caddy] for a password and HTTPS.
Copy `deploy/example.env` to `deploy/.env` and replace the placeholder
password hash. For HTTPS, set `AUDIOBOOK_SITE` to your domain and make ports
80 and 443 reachable. Then run both with Docker.

    cd deploy
    docker compose up -d --build

## Update or uninstall

To update Audiobook Maker, run these two commands.

    brew update
    brew upgrade sitinox/tap/audiobook-maker

To remove Audiobook Maker, run this command. Your settings and project files
stay on your Mac for a future reinstall. If the web interface runs as a
service, stop it first with `brew services stop audiobook-maker`.

    brew uninstall sitinox/tap/audiobook-maker

On Linux, update with `pipx upgrade audiobook-maker` and remove with
`pipx uninstall audiobook-maker`. Settings and project files stay. If the web
interface runs as a service, stop it first with
`systemctl --user disable --now audiobook-web`.

To delete your saved settings as well, run this before uninstalling. Your books
and audiobooks are never deleted.

    audiobook --forget-settings

Books uploaded to the web interface stay in its data folder. The
[web interface guide] says where it is. Delete that folder to remove them.

See the [command-line guide] for unattended conversion, or run `audiobook --help`.
For release notes, see the [changelog]. Audiobook Maker uses the [MIT licence].

[Homebrew installation instructions]: https://brew.sh/
[migration steps]: docs/migration.md
[command-line guide]: docs/command-line.md
[web interface guide]: docs/web-interface.md
[Piper samples page]: https://rhasspy.github.io/piper-samples/
[Caddy]: https://caddyserver.com/
[changelog]: CHANGELOG.md
[MIT licence]: LICENSE
