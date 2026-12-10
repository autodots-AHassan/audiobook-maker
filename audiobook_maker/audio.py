from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Optional

try:
    from AppKit import NSSpeechSynthesizer
    from Foundation import NSURL, NSDate, NSRunLoop
    from objc import autorelease_pool
except ImportError:
    NSSpeechSynthesizer = NSDate = NSRunLoop = NSURL = None
    autorelease_pool = None

from .common import SAMPLE_RATE, TRACK_CANCEL, Settings, run_command
from .id3 import write_tags
from .system import (
    narrator_label,
    piper_command,
    piper_length_scale,
    piper_model_path,
    speech_engine,
)


@lru_cache(maxsize=None)
def _speech_voice_identifier(voice_name: str) -> Optional[str]:
    if NSSpeechSynthesizer is None:
        return None

    for identifier in NSSpeechSynthesizer.availableVoices():
        attributes = NSSpeechSynthesizer.attributesForVoice_(identifier)
        if str(attributes.get("VoiceName", "")) == voice_name:
            return str(identifier)

    return None


def prepare_speech_voice(voice_name: str) -> bool:
    return _speech_voice_identifier(voice_name) is not None


def _create_speech_audio(
    text_file: Path,
    aiff_file: Path,
    settings: Settings,
    text: Optional[str] = None,
) -> None:
    cancelled = TRACK_CANCEL.get()
    if cancelled is not None and cancelled.is_set():
        raise InterruptedError("Cancelled.")

    engine = speech_engine()
    if engine == "piper":
        model = piper_model_path(settings.voice)
        if not model.is_file():
            raise RuntimeError(f'The Piper voice "{settings.voice}" is not installed.')
        run_command(
            [
                *piper_command(),
                "-m",
                str(model),
                "-i",
                str(text_file),
                "-f",
                str(aiff_file),
                "--length-scale",
                f"{piper_length_scale(settings.rate):.3f}",
            ],
            f"Creating speech audio: {aiff_file.name}",
        )
        if not aiff_file.exists() or aiff_file.stat().st_size == 0:
            raise RuntimeError(
                "The voice did not produce any audio. Choose a different narration voice and try again."
            )
        return

    if engine == "espeak":
        run_command(
            [
                "espeak-ng",
                "-v",
                settings.voice,
                "-s",
                str(settings.rate),
                "-f",
                str(text_file),
                "-w",
                str(aiff_file),
            ],
            f"Creating speech audio: {aiff_file.name}",
        )
        if not aiff_file.exists() or aiff_file.stat().st_size == 0:
            raise RuntimeError(
                "The voice did not produce any audio. Choose a different narration voice and try again."
            )
        return

    identifier = _speech_voice_identifier(settings.voice)

    if (
        identifier is None
        or NSSpeechSynthesizer is None
        or NSDate is None
        or NSRunLoop is None
        or NSURL is None
        or autorelease_pool is None
    ):
        run_command(
            [
                "say",
                "-v",
                settings.voice,
                "-r",
                str(settings.rate),
                "-o",
                str(aiff_file),
                "-f",
                str(text_file),
            ],
            f"Creating speech audio: {aiff_file.name}",
        )
        return

    with autorelease_pool():
        synthesizer = NSSpeechSynthesizer.alloc().initWithVoice_(identifier)
        if synthesizer is None:
            raise RuntimeError(f'Could not initialise the speech voice "{settings.voice}".')

        synthesizer.setRate_(float(settings.rate))
        accepted = synthesizer.startSpeakingString_toURL_(
            text if text is not None else text_file.read_text(encoding="utf-8"),
            NSURL.fileURLWithPath_(str(aiff_file)),
        )
        if not accepted:
            raise RuntimeError("The voice could not start reading. Choose a different narration voice and try again.")

        run_loop = NSRunLoop.currentRunLoop()
        try:
            while synthesizer.isSpeaking():
                if cancelled is not None and cancelled.is_set():
                    raise InterruptedError("Cancelled.")
                run_loop.runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.01))
        except BaseException:
            synthesizer.stopSpeaking()
            raise

    if not aiff_file.exists() or aiff_file.stat().st_size == 0:
        raise RuntimeError("The voice did not produce any audio. Choose a different narration voice and try again.")


def format_duration(seconds: float) -> str:
    seconds = int(round(seconds))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return (
            f"{hours} hour{'s' if hours != 1 else ''} {minutes} minute{'s' if minutes != 1 else ''}"
        )
    if minutes:
        return (
            f"{minutes} minute{'s' if minutes != 1 else ''} {secs} second{'s' if secs != 1 else ''}"
        )
    return f"{secs} second{'s' if secs != 1 else ''}"


def estimate_duration_seconds(words: int, rate: int) -> float:
    if rate <= 0:
        return 0.0
    return (words / rate) * 60


def get_audio_duration(mp3_path: Path) -> float:
    result = run_command(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(mp3_path),
        ],
        f"reading audio duration for {mp3_path.name}",
    )
    try:
        duration = float(result.stdout.strip())
    except ValueError as error:
        raise RuntimeError(
            f"Could not read audio duration for {mp3_path.name}: Check the chapter or convert the book again."
        ) from error
    if not 0 < duration < float("inf"):
        raise RuntimeError(
            f"Could not read audio duration for {mp3_path.name}: duration was not positive."
        )
    return duration


def create_audio_from_text(
    text_file: Path,
    mp3_file: Path,
    temp_dir: Path,
    settings: Settings,
    text: Optional[str] = None,
) -> None:
    # Piper and eSpeak NG write WAV; macOS speech writes AIFF.
    suffix = ".aiff" if speech_engine() == "macos" else ".wav"
    aiff_file = temp_dir / (mp3_file.stem + suffix)
    _create_speech_audio(text_file, aiff_file, settings, text)
    _encode_mp3_with_ffmpeg(aiff_file, mp3_file, settings)
    aiff_file.unlink(missing_ok=True)


def _encode_mp3_with_ffmpeg(
    aiff_file: Path,
    mp3_file: Path,
    settings: Settings,
) -> None:
    run_command(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(aiff_file),
            "-ar",
            str(SAMPLE_RATE),
            "-codec:a",
            "libmp3lame",
            "-id3v2_version",
            "3",
            "-b:a",
            f"{settings.bitrate}k",
            str(mp3_file),
        ],
        f"Converting to MP3: {mp3_file.name}",
    )


def tag_mp3(
    mp3_file: Path,
    book_title: str,
    author: str,
    track_title: str,
    track_number: int,
    total_tracks: int,
    settings: Settings,
    cover_art: Optional[tuple[str, bytes]] = None,
) -> None:
    write_tags(
        mp3_file,
        {
            b"TIT2": track_title,
            b"TALB": book_title,
            b"TPE1": author,
            b"TPE2": author,
            b"TRCK": f"{track_number}/{total_tracks}",
            b"TCON": "Audiobook",
            b"TDRC": str(datetime.now().year),
        },
        {
            "Narrator": narrator_label(settings.voice),
            "Audio Encoding": f"MP3, {SAMPLE_RATE / 1000:.1f} kHz, {settings.bitrate} kbps",
        },
        cover_art,
    )
