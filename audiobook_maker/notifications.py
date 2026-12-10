from typing import Optional

from .system import send_notification, speak


def notify_run_complete(completed: int, failed: int, voice: Optional[str]) -> None:
    if failed:
        spoken = (
            f"Audiobook Maker finished. {completed} books completed and {failed} failed. "
            "Please check the terminal."
        )
    else:
        noun = "book" if completed == 1 else "books"
        spoken = f"Audiobook conversion complete. {completed} {noun} completed successfully."
    send_notification("Audiobook Maker", spoken, failed=bool(failed))
    speak(spoken, voice)
