"""Write the ID3v2 text, comment and cover frames used by audiobook tracks."""

import os
import shutil
import tempfile
from pathlib import Path
from typing import BinaryIO, Optional


def _synchsafe_size(value: int) -> bytes:
    if not 0 <= value < 1 << 28:
        raise ValueError("MP3 metadata is too large.")
    return bytes((value >> shift) & 127 for shift in (21, 14, 7, 0))


def _read_synchsafe_size(data: bytes) -> int:
    if len(data) != 4 or any(byte & 128 for byte in data):
        raise ValueError("Invalid ID3 metadata size.")
    return sum(byte << shift for byte, shift in zip(data, (21, 14, 7, 0)))


def _read_existing(source: BinaryIO) -> tuple[int, bytes]:
    header = source.read(10)
    if not header.startswith(b"ID3"):
        source.seek(0)
        return 3, b""
    if len(header) != 10 or header[3] not in {3, 4} or header[5] & 0xDF:
        raise ValueError("Cannot safely update this MP3's existing ID3 metadata. Run with --force to remake it.")
    size = _read_synchsafe_size(header[6:10])
    payload = source.read(size)
    if len(payload) != size:
        raise ValueError("This MP3's ID3 metadata is incomplete. Run with --force to remake it.")
    return header[3], payload


def _retained_frames(payload: bytes, version: int, replaced: set[bytes]) -> list[bytes]:
    offset = 0
    frames = []
    while offset < len(payload) and payload[offset] != 0:
        header = payload[offset:offset + 10]
        if len(header) != 10:
            raise ValueError("This MP3 contains an incomplete ID3 frame.")
        size_bytes = header[4:8]
        size = _read_synchsafe_size(size_bytes) if version == 4 else int.from_bytes(size_bytes, "big")
        end = offset + 10 + size
        if end > len(payload):
            raise ValueError("This MP3 contains an invalid ID3 frame length.")
        if header[:4] not in replaced:
            frames.append(payload[offset:end])
        offset = end
    return frames


def write_tags(
    path: Path,
    text: dict[bytes, str],
    comments: dict[str, str],
    cover: Optional[tuple[str, bytes]] = None,
) -> None:
    # UTF-16 with a byte order mark is supported by both ID3v2.3 and ID3v2.4.
    values = {key: b"\x01" + value.encode("utf-16") for key, value in text.items()}
    comment_values = [
        b"\x01eng" + description.encode("utf-16") + b"\x00\x00" + value.encode("utf-16")
        for description, value in comments.items()
    ]
    if cover:
        mime, data = cover
        values[b"APIC"] = b"\x00" + mime.encode("ascii") + b"\x00\x03Cover\x00" + data

    temporary = None
    try:
        with path.open("rb") as source:
            version, payload = _read_existing(source)
            if version == 3:
                values[b"TYER"] = values.pop(b"TDRC")
            retained = _retained_frames(payload, version, {*values, b"TYER", b"TDRC", b"COMM", b"APIC"})
            for key, value in [*values.items(), *((b"COMM", value) for value in comment_values)]:
                length = _synchsafe_size(len(value)) if version == 4 else len(value).to_bytes(4, "big")
                retained.append(key + length + b"\x00\x00" + value)
            tag = b"".join(retained)
            header = b"ID3" + bytes((version, 0, 0)) + _synchsafe_size(len(tag))
            with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".id3-", delete=False) as target:
                temporary = Path(target.name)
                target.write(header)
                target.write(tag)
                shutil.copyfileobj(source, target)
        shutil.copymode(path, temporary)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
