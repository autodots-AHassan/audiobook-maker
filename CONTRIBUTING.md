# Contributing to Audiobook Maker

Develop and test on macOS. Install Python, FFmpeg and Poppler with Homebrew.

    brew install python@3.14 ffmpeg poppler
    git clone https://github.com/sitinox/audiobook-maker.git
    cd audiobook-maker
    python3.14 -m venv .venv
    source .venv/bin/activate
    python -m pip install -e ".[dev]" build

Run lint, the regression suite and the distribution build.

    ruff check .
    python -m pytest -q
    python -m build

GitHub Actions tests the supported Python versions and checks the Homebrew
formula on Apple Silicon and Intel. Keep both `CHANGELOG.md` copies in sync.

Automated tests use disposable settings. App runs from a source checkout
keep their settings under `.audiobook-maker-dev` in the checkout. When
launching a Homebrew release candidate, use a separate home and settings file.

    scratch="$(mktemp -d)"
    export HOME="$scratch"
    export AUDIOBOOK_MAKER_SETTINGS_FILE="$scratch/settings.json"
    audiobook --settings

Run those commands in a separate Terminal window and close it when done.
Use test books stored under the temporary home.

Test interactive changes with Terminal, a keyboard and VoiceOver. Check that
important information is spoken by VoiceOver, prompts and answers occur in
logical order, and separate speech can be disabled. Preserve original books,
existing finished audio and settings if conversion fails or is cancelled.

In a pull request, describe the change, tests and any impact on accessibility,
file safety or compatibility. Contributions are distributed under the
[MIT licence](LICENSE). See the [release guide](docs/releasing.md) for release
and tap maintenance.
