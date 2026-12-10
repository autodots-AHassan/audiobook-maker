# Command-line guide

Run `audiobook --help` for the option list. Run `audiobook --settings` to edit
preferences or `audiobook --show-settings` to view them. Use Up and Down to
move, Return to select, Escape to go back and `r` to repeat. In text fields,
type `r` then press Return to repeat the prompt. At the reading speed prompt,
`r` repeats immediately. While typing a search, press an arrow key before
using `r` to repeat the selection. Command-line
overrides apply to one run.

## Convert without prompts

To convert all supported files in the configured **Books to Convert** folder:

    audiobook --all --non-interactive --original keep

For one book outside that folder, replace the example paths with your own.
A voice can be selected interactively and saved first. Alternatively, use the
exact name that `audiobook --voices` lists for the voice you want. On Linux,
eSpeak NG voices have names such as `en-us` or `en-gb`.

    audiobook --voices

    audiobook --source "$HOME/Downloads/My Book.epub" \
      --project-dir "$HOME/Audiobook Maker" --output both --original keep \
      --front-matter skip --voice "Samantha (English (US))"

An explicit source, batch selection or conversion option such as `--output`
can select non-interactive mode automatically. Specify a project folder, output
format and original-file action on the command line if you have yet to save
them. The installed voice must be valid for this computer. If you want to supply a
title and author, use `--title` and `--author`. A title override requires
`--source`. The app uses **Unknown Author** if it cannot find an author during
an unattended run.

On Linux, download Piper voices by name. Run `audiobook --download-voice`
without a name to list them.

    audiobook --download-voice en_GB-alan-medium

Use `--original keep` to leave the source in place, `archive` to move it to
**Converted Originals**, or `trash` to move it to the Bin (the Trash on Linux) after a successful
conversion. Use `keep` to convert a file in place. Choose `--output mp3`, `m4b` or `both`. Use `--force` to
remake existing MP3 tracks. Use `--jobs 1` to process tracks one at a time.
The default uses the available CPU cores, up to the number of tracks.

Exit status 0 means success, 1 means an error and 130 means cancellation.
An invalid command line returns 2. Reports are saved in the project's **Reports**
folder.

## Feedback and resets

The feedback switches accept `on` or `off`. For example:

    audiobook --all --original keep --verbosity quiet \
      --spoken-progress off --spoken-completion off --completion-sound on \
      --notifications off

Use `--spoken-prompts on` for prompts to be spoken while working interactively.
Use `--debug` to include tool diagnostics when investigating errors. Diagnostic
output can include filenames and technical details.

To restore just the verbosity default:

    audiobook --reset-setting verbosity

To restore all saved preferences to their defaults:

    audiobook --reset-setting all

To delete the saved settings file, for example before uninstalling:

    audiobook --forget-settings

You are asked to type `delete` first. Add `--yes` to skip the question. Books,
audiobooks and reports are kept.
