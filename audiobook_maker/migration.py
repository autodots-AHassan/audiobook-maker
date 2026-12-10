from pathlib import Path

from .common import APPLICATION_SUPPORT_DIR, say


def migrate_legacy_installation() -> None:
    command = Path.home() / ".local" / "bin" / "audiobook"
    legacy_entry = APPLICATION_SUPPORT_DIR / "venv" / "bin" / "audiobook"
    if not command.is_symlink():
        if command.exists():
            raise RuntimeError(f"The command at {command} is a regular file. Move it before migrating.")
        say("There is no legacy Audiobook Maker command to migrate.")
        return

    target = command.readlink()
    target = (command.parent / target).resolve()
    if target != legacy_entry.resolve():
        raise RuntimeError(f"The link at {command} points outside the legacy installation.")
    command.unlink()
    say("The legacy Audiobook Maker command was removed. The Homebrew command is ready to use.")
