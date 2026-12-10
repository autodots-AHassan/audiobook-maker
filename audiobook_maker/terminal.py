"""Line-oriented menus for a Terminal session."""

import codecs
import os
import select
import sys
import termios
import tty
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum, auto
from typing import Callable, Generic, Optional, TypeVar

from .common import say
from .notifications import PROMPT_OVERRIDE, PROMPT_SETTINGS, Speech


class PastedText(str):
    pass


class GoBack(Exception):
    pass


class Key(Enum):
    UP = auto()
    DOWN = auto()
    LEFT = auto()
    RIGHT = auto()
    HOME = auto()
    END = auto()
    ENTER = auto()
    ESCAPE = auto()
    BACKSPACE = auto()
    DELETE = auto()
    CLEAR = auto()
    UNKNOWN = auto()


_ESCAPE_KEYS = {
    b"[A": Key.UP, b"OA": Key.UP, b"[B": Key.DOWN, b"OB": Key.DOWN,
    b"[C": Key.RIGHT, b"OC": Key.RIGHT, b"[D": Key.LEFT, b"OD": Key.LEFT,
    b"[H": Key.HOME, b"OH": Key.HOME, b"[F": Key.END, b"OF": Key.END,
    b"[1~": Key.HOME, b"[4~": Key.END, b"[3~": Key.DELETE,
}


def _read_key(fd: int):
    first = os.read(fd, 1)
    if first in (b"", b"\x04"):
        raise EOFError
    if first == b"\x1b":
        # Escape is also the first byte of Terminal's arrow key sequences.
        if not select.select([fd], [], [], 0.08)[0]:
            return Key.ESCAPE
        prefix = os.read(fd, 1)
        if prefix not in (b"[", b"O"):
            return Key.UNKNOWN
        sequence = bytearray(prefix)
        while len(sequence) < 32 and select.select([fd], [], [], 0.08)[0]:
            part = os.read(fd, 1)
            if not part:
                raise EOFError
            sequence.extend(part)
            if 0x40 <= part[0] <= 0x7E:
                break
        if sequence == b"[200~":
            paste = bytearray()
            while not paste.endswith(b"\x1b[201~"):
                part = os.read(fd, 1)
                if not part:
                    raise EOFError
                paste.extend(part)
            text = paste[:-6].decode("utf-8", "replace")
            return PastedText("".join(c if c.isprintable() else " " for c in text))
        return _ESCAPE_KEYS.get(bytes(sequence), Key.UNKNOWN)
    if first in (b"\r", b"\n"):
        return Key.ENTER
    if first in (b"\x08", b"\x7f"):
        return Key.BACKSPACE
    if first == b"\x15":
        return Key.CLEAR
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    character = decoder.decode(first)
    while not character:
        part = os.read(fd, 1)
        if not part:
            raise EOFError
        character = decoder.decode(part)
    return character if character.isprintable() else Key.UNKNOWN


@contextmanager
def terminal_keys():
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise RuntimeError("Open Audiobook Maker in Terminal to use menus. For scripts, use --non-interactive.")
    fd = sys.stdin.fileno()
    original = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        print("\x1b[?2004h", end="", flush=True)
        yield lambda: _read_key(fd)
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, original)
        print("\x1b[?2004l", end="", flush=True)


def announce(text: str, speech: Speech, title: str = "") -> None:
    say(text)
    settings = PROMPT_SETTINGS.get()
    override = PROMPT_OVERRIDE.get()
    spoken = override if override is not None else settings is not None and settings.spoken_prompts
    if spoken:
        speech.start(f"{title}. {text}" if title else text)


NO_MATCHES = "No matches. Press Delete to change your search."


T = TypeVar("T")


@dataclass
class Selection(Generic[T]):
    value: Optional[T] = None
    query: str = ""


def choose(
    title: str, items: list[tuple[T, str]], *,
    selected: Optional[T] = None, state: Optional[Selection[T]] = None,
    searchable: bool = False,
) -> T:
    state = state if state is not None else Selection(selected)
    if state.value not in [value for value, _ in items]:
        state.value = items[0][0]
    if not searchable:
        state.query = ""

    def matches():
        words = state.query.casefold().split()
        return [(value, label) for value, label in items
                if all(word in label.casefold() for word in words)]

    with terminal_keys() as read, Speech() as speech:
        say(title)
        if searchable and not state.query:
            say("Type to search.")
        visible = matches()
        for index, item in enumerate(visible):
            if item[0] == state.value:
                break
        else:
            index = 0
        if visible:
            state.value, label = visible[index]
            announce(label, speech, title)
        else:
            announce(NO_MATCHES, speech, title)
        typing_search = False
        while True:
            key = read()
            if key is Key.ESCAPE:
                raise GoBack
            if key is Key.ENTER and visible:
                return visible[index][0]
            if type(key) is str and key == "r" and not typing_search:
                announce(visible[index][1] if visible else NO_MATCHES, speech)
                continue
            if key in (Key.UP, Key.DOWN, Key.HOME, Key.END):
                typing_search = False
                if not visible:
                    continue
                next_index = {
                    Key.UP: max(0, index - 1), Key.DOWN: min(len(visible) - 1, index + 1),
                    Key.HOME: 0, Key.END: len(visible) - 1,
                }[key]
                if next_index != index:
                    index = next_index
                    state.value, label = visible[index]
                    announce(label, speech)
            if searchable and (isinstance(key, str) or key in (Key.BACKSPACE, Key.CLEAR)):
                previous = visible
                if key is Key.BACKSPACE:
                    state.query = state.query[:-1]
                elif key is Key.CLEAR:
                    state.query = ""
                else:
                    state.query += key
                typing_search = bool(state.query)
                visible = matches()
                index = next((i for i, item in enumerate(visible) if item[0] == state.value), 0)
                if visible:
                    value, label = visible[index]
                    if value != state.value or not previous:
                        announce(label, speech)
                    state.value = value
                elif previous:
                    announce(NO_MATCHES, speech)


def read_text(prompt: str, *, validate: Optional[Callable[[str], object]] = None) -> str:
    with terminal_keys() as read, Speech() as speech:
        announce(prompt, speech)
        text = ""
        cursor = 0
        # A typed standalone r followed by Return repeats a text prompt.
        # Pasted text and r within names and paths remain literal.
        repeat_on_return = False

        def repeat() -> None:
            print(flush=True)
            announce(prompt, speech)

        try:
            while True:
                key = read()
                if key is Key.ESCAPE:
                    raise GoBack
                if validate is not None and type(key) is str and key == "r":
                    repeat()
                    print(text, end="", flush=True)
                    cursor = len(text)
                    continue
                if key is Key.ENTER:
                    answer = text.strip()
                    if repeat_on_return and text == "r":
                        repeat()
                    elif answer and validate is not None:
                        try:
                            validate(answer)
                        except ValueError as error:
                            print(flush=True)
                            announce(str(error), speech)
                        else:
                            return answer
                    else:
                        return answer
                    text, cursor, repeat_on_return = "", 0, False
                    continue
                if key is Key.LEFT:
                    cursor = max(0, cursor - 1)
                elif key is Key.RIGHT:
                    cursor = min(len(text), cursor + 1)
                elif key is Key.HOME:
                    cursor = 0
                elif key is Key.END:
                    cursor = len(text)
                elif key is Key.CLEAR:
                    text, cursor, repeat_on_return = "", 0, False
                elif key is Key.BACKSPACE and cursor:
                    text = text[:cursor - 1] + text[cursor:]
                    cursor -= 1
                elif key is Key.DELETE and cursor < len(text):
                    text = text[:cursor] + text[cursor + 1:]
                elif isinstance(key, str):
                    repeat_on_return = not text and type(key) is str and key == "r"
                    speech.stop()
                    if cursor == len(text):
                        text += key
                        cursor = len(text)
                        print(key, end="", flush=True)
                        continue
                    text = text[:cursor] + key + text[cursor:]
                    cursor += len(key)
                else:
                    continue
                # Move over the visible prefix rather than guessing the width of Unicode characters.
                print(f"\r\x1b[2K{text}\r{text[:cursor]}", end="", flush=True)
        finally:
            print(flush=True)
