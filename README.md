# Audiobook Maker

Turn PDF, EPUB, DOCX and TXT books into audiobooks using the voices on your Mac.
Choose a single M4B with chapters, one MP3 per chapter, or both. Audiobook Maker
runs in Terminal and works with the keyboard and VoiceOver.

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

1. Run `audiobook`. Press Return to start and follow the prompts. On your first
   run, choose a project folder, an audio format and what to do with original books.
2. Put a copy of your book in **Books to Convert**, inside your project folder.
   If you chose the suggested project folder, this command opens the source folder
   in Finder.

       open "$HOME/Audiobook Maker/Books to Convert"

3. Run `audiobook` again. Follow the prompts to confirm the book details and
   start conversion. Terminal tells you where to find the finished audio. The
   project folder also contains a **Reports** folder.

EPUBs must be free of DRM. PDFs need selectable text. To supply cover art,
put a JPEG or PNG next to the book with the same base name, such as
`My Book.jpg` next to `My Book.txt`.

## Change settings

Run `audiobook` and choose **2. Change settings**. Choices save as you make
them. Choose **Reset settings** to reset one preference or all preferences.

- **Quiet** shows questions, warnings, errors and results.
- **Standard** also shows major stages, track progress, elapsed time and an
  estimate of track time remaining once there is enough data.
- **Detailed** adds chapter activity, conversion settings and verification.

Spoken prompts, spoken progress, spoken completion, the completion sound and
macOS notifications each have their own switch. Speech and sound start off,
so VoiceOver can read Terminal without competing with Audiobook Maker's speech.

At numbered menus, enter the choice number. At yes-or-no prompts, enter
`y`, `yes`, `n` or `no`. The prompt tells you when Return accepts a default
and when `b` goes back, `r` repeats or `q` cancels. A title, author or folder
field takes the text you type. To interrupt a conversion, press Control–C.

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
