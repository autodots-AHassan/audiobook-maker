import subprocess
from contextvars import ContextVar
from typing import Optional

from .common import Settings
from .system import completion_sound_command, notification_command, speak_command

PROMPT_SETTINGS: ContextVar[Optional[Settings]] = ContextVar("prompt_settings", default=None)
PROMPT_OVERRIDE: ContextVar[Optional[bool]] = ContextVar("prompt_override", default=None)


class Speech:
    def __init__(self) -> None:
        self.process: Optional[subprocess.Popen] = None

    def stop(self) -> None:
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
            self.process.wait()
            self.process = None

    def start(self, message: str) -> None:
        self.stop()
        command = speak_command(message)
        if command is None:
            return
        try:
            self.process = subprocess.Popen(
                command,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *_error) -> None:
        self.stop()


def _play(command: list[str]) -> None:
    try:
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    except OSError:
        pass


def run_summary(completed: int, failed: int, skipped: int = 0) -> str:
    parts = [f"{completed} {'book is' if completed == 1 else 'books are'} ready."] if completed else []
    if failed:
        parts.append(f"Could not convert {failed} {'book' if failed == 1 else 'books'}.")
    if skipped:
        parts.append(f"Skipped {skipped} {'book' if skipped == 1 else 'books'}.")
    return " ".join(parts) or "No books converted."


def notify_run_complete(completed: int, failed: int, settings: Settings) -> None:
    message = run_summary(completed, failed)
    commands = []
    if settings.notifications:
        commands.append(notification_command(message, failed=bool(failed)))
    if settings.completion_sound:
        commands.append(completion_sound_command(failed=bool(failed)))
    if settings.spoken_completion:
        commands.append(speak_command(message))
    for command in commands:
        if command is not None:
            _play(command)
