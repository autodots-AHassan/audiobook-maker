# Web interface guide

The web interface converts books in a browser on a computer, tablet or phone.
Open the address that `audiobook-web` prints. Use Tab to move between
controls, and Space or Return to select. A screen reader announces progress,
finished conversions and errors.

## Convert a book

1. Under **Choose a book**, select a PDF, TXT, DOCX or EPUB file, or drop one
   onto the file box. Then select **Upload and analyse**.
2. Review the title, author and opening sections, then choose a voice and
   reading speed. Select **Play voice preview** to hear them.
3. Select **Start conversion**. The page shows each finished chapter.
4. Download the files for the format you selected. M4B is available as a
   separate download, and MP3 chapters are in the ZIP. The conversion report
   is also available separately.

EPUBs must be free of DRM. PDFs need selectable text. DOCX and TXT books work
best when each chapter starts with a heading such as **Chapter 1**.

You can close the page during a conversion. The address includes a private
link to your book, so open it again later to check progress. Anyone with that
link can download the files.

## Review the book

The title and author are suggestions taken from the book. Edit them if needed.

Front matter is everything before the first chapter, such as a copyright page
or dedication. Each section shows its length, its opening words and whether to
**Likely keep** or **Likely remove** it. Likely keepers are selected. Open
**Detected chapters** to check the chapter list before converting.

To use another file, select **Choose a different book**. The upload is
deleted.

## Change settings

The browser remembers your choices for your next book.

- **Speech rate** is in words per minute.
- **Output** selects an M4B with chapters, one MP3 per chapter, or both.
- **Audio bitrate** applies to MP3 and M4B. 192 kbps is recommended.
- **Advanced settings** sets how many tracks are processed at once and the
  colour theme. Leave the worker count blank to use the server's limit.

On a Mac, the server uses macOS voices. On Linux, it uses Piper voices when
installed, otherwise eSpeak NG. Listen to Piper voices on the
[Piper samples page].

## Cancel or start again

Select **Cancel conversion** to stop. Audio made so far is deleted. Finished
files are deleted after the time shown at the bottom of the page. Books that
are never converted are deleted after an hour.

If the server is busy or out of space, it says so. Try again later. For a long
book, a lower bitrate or a single output format needs less space. If the
server cannot read a book within its processing limits, try a smaller copy.

## Run the web interface

Run `audiobook-web` on the computer that will convert the books. It listens
only on that computer unless you choose another address. For every option,
run this command.

    audiobook-web --help

Books are kept in a data folder until they expire. On a Mac it is
`~/Library/Application Support/Audiobook Maker/Web`. On Linux it is
`~/.local/share/audiobook-maker/web`.

To keep a port or data folder, add `--save`. The options are saved beside the
app's settings in `web-settings.json`, and used each time the web interface
starts. Options you type still win.

    audiobook-web --port 8100 --data-dir ~/Audiobooks/Web --save

Restart the web interface after you save. `audiobook --forget-settings` also
deletes the saved web options.

If another server sends visitors here under its own name, add that name with
`--allowed-host`. Caddy from `deploy` does not need it.

To keep it running on a Mac, start it as a Homebrew service. It starts again
when you log in.

    brew services start audiobook-maker

Restart it with `brew services restart audiobook-maker`. Its messages are in
`$(brew --prefix)/var/log/audiobook-web.log`.

On Linux, copy `deploy/audiobook-web.service` into
`~/.config/systemd/user` and start it.

    systemctl --user enable --now audiobook-web

It stops when you log out. To keep it running, run this command once.

    loginctl enable-linger

Restart it with `systemctl --user restart audiobook-web`. Read its messages
with `journalctl --user -u audiobook-web`.

Books are kept when the web interface restarts. A book that was converting
when it stopped has to be uploaded again.

The web interface refuses requests from other websites. It also refuses
addresses other than this computer while it listens only here.

To share it with other people, put it behind [Caddy] for a password and HTTPS.
Use `deploy/Caddyfile`, or `deploy/compose.yaml` to run both with Docker. If
Caddy runs on another computer, let the web interface listen on the network
and set `AUDIOBOOK_UPSTREAM` to its address.

    audiobook-web --host 0.0.0.0 --save

See the [installation guide] for Linux voices and the terminal app.

[Piper samples page]: https://rhasspy.github.io/piper-samples/
[Caddy]: https://caddyserver.com/
[installation guide]: ../README.md
