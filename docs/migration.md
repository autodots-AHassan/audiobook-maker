# Switch from the Audiobook Maker 1.x installer to Homebrew

If you used the old `.command` installer, install the new version before removing
the old command link.

1. Install Audiobook Maker through Homebrew.

       brew install sitinox/tap/audiobook-maker

2. Run migration from the Homebrew copy. This uses its full path, so it works
   even if Terminal normally finds the old command first.

       "$(brew --prefix sitinox/tap/audiobook-maker)/bin/audiobook" --migrate-from-v1

   Migration removes the link created by the default 1.x installer. It keeps
   the old program files for recovery and leaves your shell profile, settings,
   books, audiobooks and reports in place. If the link points somewhere else,
   migration reports its location and stops.

3. Open a new Terminal window and check the version and project folder.

       audiobook --version
       audiobook --settings

   For Audiobook Maker 2.0.0, the first command prints `v2.0.0`. The second
   shows the project folder and preferences carried over from your old
   installation. Continue to use the same project folder.

Homebrew manages updates, removal and reinstallations from this point on.
See the [installation and update guide](../README.md).
