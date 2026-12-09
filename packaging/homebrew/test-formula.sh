#!/bin/bash
set -euo pipefail

version=$1
url=$2
archive=$3
tap=$(mktemp -d)
scratch=$(mktemp -d)
trap 'rm -rf "$tap" "$scratch"' EXIT

git -C "$tap" init -q
python3 "$(dirname "$0")/render-formula.py" "$version" "$url" "$archive" "$tap/Formula/audiobook-maker.rb"
git -C "$tap" add Formula
git -C "$tap" -c user.name=CI -c user.email=ci@example.invalid commit -qm 'Validate release formula'
brew tap sitinox/release-test "$tap"
formula=sitinox/release-test/audiobook-maker
brew install "$formula"
brew test "$formula"
voice=$(/usr/bin/say -v '?' | awk '/^Samantha/ && !found {
    sub(/ *#.*/, ""); sub(/ *[^ ]+ *$/, ""); print; found=1
}')
test -n "$voice"
printf 'Chapter One\n\nThis is a short test of audiobook conversion.\n' > "$scratch/sample.txt"
HOME="$scratch" AUDIOBOOK_MAKER_SETTINGS_FILE="$scratch/settings.json" audiobook --source "$scratch/sample.txt" --author "Homebrew test" \
    --project-dir "$scratch/project" --voice "$voice" --output both \
    --original keep --notifications off --jobs 2
test -f "$scratch/sample.txt"
test -n "$(find "$scratch/project" -name '*.m4b' -type f -print -quit)"
test -n "$(find "$scratch/project" -name '*.mp3' -type f -print -quit)"
brew uninstall "$formula"
brew install "$formula"
test "$(HOME="$scratch" AUDIOBOOK_MAKER_SETTINGS_FILE="$scratch/settings.json" audiobook --version)" = "v$version"
