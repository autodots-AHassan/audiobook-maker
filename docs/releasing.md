# Release Audiobook Maker

The app and [Homebrew tap] are separate repositories. The tap's write-enabled
deploy key is stored in the app repository as `HOMEBREW_TAP_DEPLOY_KEY`.
Only the final Homebrew workflow job needs that secret.

1. Update `audiobook_maker/__init__.py`, both changelogs and the version smoke
   test. Review Python dependency notices and any changes to the checksummed
   resources in `packaging/homebrew/audiobook-maker.rb.in`.
2. Run the [contributor checks](../CONTRIBUTING.md) with isolated preferences.
   Upgrade the previous Homebrew version in a test installation. Test the
   installed candidate in macOS Terminal with VoiceOver enabled. Check menus,
   voice search, selection on return, book review, progress, cancellation and
   recovery from a failed book. Confirm that the Homebrew checks pass on both
   Mac architectures. Wait for the hands-on VoiceOver check before publishing.
3. Merge the reviewed changes. From the merged commit, build the source
   distribution. Tag the commit using an annotated stable version tag,
   for example `v2.0.0`. Publish the source distribution as a release asset
   named `audiobook_maker-2.0.0.tar.gz`, with concise release notes.
4. Check **Publish Homebrew formula** in GitHub Actions. It downloads the
   latest stable release asset, fixes its checksum in the formula, installs
   and tests the formula on both architectures, then publishes it to the tap.
   The workflow can also be run manually from Actions if a tap update needs
   to be retried.
5. From a Mac, run `brew update`, install or upgrade via the public tap, check
   `audiobook --version` and convert a sample book. Confirm settings carry over
   and record which macOS and VoiceOver checks were performed.

Previously published tags keep their original licences and assets. Homebrew draws
from stable GitHub releases. Use a new version and tag to correct a published
source archive.

[Homebrew tap]: https://github.com/sitinox/homebrew-tap
