"""Supported audio containers and inexpensive upload signature checks."""

import re

AUDIO_TYPES = {
    "mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "ogg": "audio/ogg", "flac": "audio/flac",
    "webm": "audio/webm", "mp4": "audio/mp4", "mpeg": "audio/mpeg", "mpga": "audio/mpeg",
}
AUDIO_UPLOAD_LIMIT = 25_000_000
HEADER_BYTES = 1024
_PDF_HEADER = re.compile(rb"%PDF-[12]\.[0-9](?=\s|$)")


def matches_pdf_header(header):
    return _PDF_HEADER.search(header) is not None


def _mpeg_audio(header):
    if len(header) >= 10 and header.startswith(b"ID3"):
        return header[3] in (2, 3, 4) and all(value < 128 for value in header[6:10])
    if len(header) < 4:
        return False
    first, flags, rate, _ = header[:4]
    synchronized = first == 0xFF and flags & 0xE0 == 0xE0
    version, layer = flags & 0x18, flags & 0x06
    bitrate, sample_rate = rate & 0xF0, rate & 0x0C
    return synchronized and version != 0x08 and layer != 0 and bitrate != 0xF0 and sample_rate != 0x0C


def _mp4(header):
    offset = 0
    while len(header) >= offset + 8:
        size = int.from_bytes(header[offset:offset + 4], "big")
        kind = header[offset + 4:offset + 8]
        box_header = 8
        if size == 1 and len(header) >= offset + 16:
            size = int.from_bytes(header[offset + 8:offset + 16], "big")
            box_header = 16
        if kind in {b"ftyp", b"styp"}:
            return size >= box_header + 8 and len(header) >= offset + box_header + 8
        if kind not in {b"free", b"skip", b"wide"} or size < box_header:
            return False
        offset += size
    return False


def matches_audio_header(extension, header):
    if extension == "wav":
        return header.startswith((b"RIFF", b"RIFX", b"RF64", b"BW64")) and header[8:12] == b"WAVE"
    if extension in {"m4a", "mp4"}:
        return _mp4(header)
    if extension == "ogg":
        return len(header) >= 27 and header.startswith(b"OggS\0")
    if extension == "flac":
        return len(header) >= 8 and header.startswith(b"fLaC")
    if extension == "webm":
        return len(header) >= 8 and header.startswith(b"\x1a\x45\xdf\xa3")
    if extension == "mpeg" and header.startswith((b"\0\0\1\xba", b"\0\0\1\xb3")):
        return len(header) >= 8
    return extension in {"mp3", "mpga", "mpeg"} and _mpeg_audio(header)
