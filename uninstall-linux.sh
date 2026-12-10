#!/usr/bin/env bash
# Audiobook Maker uninstaller for Linux. Removes the commands and the private Python
# environment; leaves settings, books, audiobooks, and reports untouched.
set -u

APP_NAME="Audiobook Maker"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
SUPPORT_DIR="${AUDIOBOOK_MAKER_SUPPORT_DIR:-$DATA_HOME/audiobook-maker}"
VENV_DIR="${AUDIOBOOK_MAKER_VENV_DIR:-$SUPPORT_DIR/venv}"
BIN_DIR="${AUDIOBOOK_MAKER_BIN_DIR:-$HOME/.local/bin}"
PROFILE_PATH="${AUDIOBOOK_MAKER_PROFILE_PATH:-$HOME/.profile}"
PATH_MARKER_START="# >>> Audiobook Maker managed PATH >>>"
PATH_MARKER_END="# <<< Audiobook Maker managed PATH <<<"
COMMANDS=(audiobook audiobook-web)

say_line() {
    printf '%s\n' "$1"
}

remove_managed_profile_block() {
    [[ -f "$PROFILE_PATH" ]] || return 0
    grep -Fq "$PATH_MARKER_START" "$PROFILE_PATH" || return 0

    local temporary
    temporary="$(mktemp)" || return 0
    awk -v start="$PATH_MARKER_START" -v end="$PATH_MARKER_END" '
        $0 == start { skipping = 1; next }
        $0 == end { skipping = 0; next }
        !skipping { print }
    ' "$PROFILE_PATH" > "$temporary" && cat "$temporary" > "$PROFILE_PATH"
    rm -f "$temporary"
}

main() {
    say_line "$APP_NAME Uninstaller for Linux"
    say_line "=================================="

    local name
    for name in "${COMMANDS[@]}"; do
        if [[ -L "$BIN_DIR/$name" ]]; then
            rm -f "$BIN_DIR/$name"
            say_line "Removed command: $BIN_DIR/$name"
        fi
    done

    if [[ -d "$VENV_DIR" ]]; then
        rm -rf "$VENV_DIR"
        say_line "Removed program environment: $VENV_DIR"
    else
        say_line "The managed program environment was not present."
    fi

    remove_managed_profile_block

    say_line ""
    say_line "UNINSTALL COMPLETE"
    say_line "Books, finished audiobooks, reports, and settings were left untouched."
}

main "$@"
