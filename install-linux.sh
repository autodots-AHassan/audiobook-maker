#!/usr/bin/env bash
# Audiobook Maker installer for Linux.
# Installs system tools with the distribution package manager, creates a private
# Python environment, and adds the audiobook and audiobook-web commands to ~/.local/bin.
set -u

APP_NAME="Audiobook Maker"
VERSION="v1.0.0"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
SUPPORT_DIR="${AUDIOBOOK_MAKER_SUPPORT_DIR:-$DATA_HOME/audiobook-maker}"
VENV_DIR="${AUDIOBOOK_MAKER_VENV_DIR:-$SUPPORT_DIR/venv}"
BIN_DIR="${AUDIOBOOK_MAKER_BIN_DIR:-$HOME/.local/bin}"
PROFILE_PATH="${AUDIOBOOK_MAKER_PROFILE_PATH:-$HOME/.profile}"
PATH_MARKER_START="# >>> Audiobook Maker managed PATH >>>"
PATH_MARKER_END="# <<< Audiobook Maker managed PATH <<<"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_SPEC="${AUDIOBOOK_MAKER_SOURCE_SPEC:-}"
COMMANDS=(audiobook audiobook-web)

say_line() {
    printf '%s\n' "$1"
}

fail() {
    say_line ""
    say_line "INSTALLATION FAILED"
    say_line "$1"
    exit 1
}

command_exists() {
    command -v "$1" >/dev/null 2>&1
}

ensure_linux() {
    [[ "$(uname -s)" == "Linux" ]] \
        || fail "This installer is for Linux. On macOS use Install Audiobook Maker.command."
}

run_as_root() {
    if [[ "$(id -u)" == "0" ]]; then
        "$@"
    elif command_exists sudo; then
        sudo "$@"
    else
        fail "Installing system packages needs root access. Install sudo or run: $*"
    fi
}

ensure_system_dependencies() {
    local need=0
    command_exists python3 || need=1
    python3 -c "import venv, ensurepip" >/dev/null 2>&1 || need=1
    command_exists ffmpeg || need=1
    command_exists ffprobe || need=1
    command_exists pdftotext || need=1
    command_exists espeak-ng || need=1

    if [[ "$need" == "0" ]]; then
        return
    fi

    say_line "Installing required system tools: Python, FFmpeg, Poppler, and eSpeak NG."

    if command_exists apt-get; then
        run_as_root apt-get update \
            && run_as_root apt-get install -y python3 python3-venv python3-pip ffmpeg \
                poppler-utils espeak-ng
    elif command_exists dnf; then
        run_as_root dnf install -y python3 python3-pip ffmpeg-free poppler-utils espeak-ng
    elif command_exists pacman; then
        run_as_root pacman -S --needed --noconfirm python python-pip ffmpeg poppler espeak-ng
    elif command_exists zypper; then
        run_as_root zypper --non-interactive install python3 python3-pip ffmpeg poppler-tools \
            espeak-ng
    else
        fail "No supported package manager was found. Install Python 3 with venv, FFmpeg, Poppler (pdftotext), and espeak-ng, then run this installer again."
    fi || fail "The package manager could not install the required system tools."
}

choose_source_spec() {
    if [[ -n "$SOURCE_SPEC" ]]; then
        printf '%s\n' "$SOURCE_SPEC"
    elif [[ -f "$SCRIPT_DIR/pyproject.toml" && -d "$SCRIPT_DIR/audiobook_maker" ]]; then
        printf '%s\n' "$SCRIPT_DIR"
    else
        printf '%s\n' "https://github.com/sitinox/audiobook-maker/archive/refs/tags/$VERSION.zip"
    fi
}

install_package() {
    local source_spec
    source_spec="$(choose_source_spec)"

    mkdir -p "$SUPPORT_DIR" || fail "Could not create the program folder: $SUPPORT_DIR"

    if [[ -d "$VENV_DIR" ]]; then
        say_line "Refreshing the existing Audiobook Maker environment."
    else
        say_line "Creating the Audiobook Maker environment."
        python3 -m venv "$VENV_DIR" || fail "Could not create the Python environment."
    fi

    "$VENV_DIR/bin/python" -m pip install --upgrade pip setuptools wheel >/dev/null \
        || fail "Could not prepare the Python environment."

    "$VENV_DIR/bin/python" -m pip install --upgrade "$source_spec" \
        || fail "Could not install Audiobook Maker."
}

install_commands() {
    mkdir -p "$BIN_DIR" || fail "Could not create command directory: $BIN_DIR"
    local name
    for name in "${COMMANDS[@]}"; do
        ln -sfn "$VENV_DIR/bin/$name" "$BIN_DIR/$name" \
            || fail "Could not install the $name command."
    done
}

ensure_profile_path() {
    if [[ ":$PATH:" == *":$BIN_DIR:"* ]]; then
        return
    fi

    touch "$PROFILE_PATH" || fail "Could not update shell profile: $PROFILE_PATH"

    if grep -Fq "$PATH_MARKER_START" "$PROFILE_PATH"; then
        return
    fi

    {
        # Keep the profile line-terminated so the uninstaller can remove the block exactly.
        if [[ -s "$PROFILE_PATH" && -n "$(tail -c 1 "$PROFILE_PATH")" ]]; then
            printf '\n'
        fi
        printf '%s\n' "$PATH_MARKER_START"
        printf '%s\n' "export PATH=\"$BIN_DIR:\$PATH\""
        printf '%s\n' "$PATH_MARKER_END"
    } >> "$PROFILE_PATH" || fail "Could not add Audiobook Maker to PATH."
}

verify_installation() {
    local name
    for name in "${COMMANDS[@]}"; do
        [[ -x "$VENV_DIR/bin/$name" ]] \
            || fail "The $name command was not created inside the environment."
    done

    local installed_version
    installed_version="$("$VENV_DIR/bin/audiobook" --version 2>/dev/null | tail -n 1)"
    [[ "$installed_version" == "$VERSION" ]] \
        || fail "Version verification failed. Expected $VERSION but found ${installed_version:-nothing}."
}

main() {
    say_line "$APP_NAME Installer for Linux"
    say_line "================================"
    say_line "Installing $VERSION."

    ensure_linux

    if [[ "${AUDIOBOOK_MAKER_SKIP_PACKAGES:-0}" != "1" ]]; then
        ensure_system_dependencies
    fi

    command_exists python3 || fail "Python 3 was not found."

    install_package
    install_commands
    ensure_profile_path
    verify_installation

    say_line ""
    say_line "INSTALLATION COMPLETE"
    say_line "Commands: audiobook, audiobook-web"
    say_line "Version: $VERSION"
    say_line "Program files: $VENV_DIR"
    say_line ""
    say_line "Open a new terminal, then run audiobook, or audiobook-web for the browser version."
}

main "$@"
