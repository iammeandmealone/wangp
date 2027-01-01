"""Is the upload what its name says?

The upload routes check the *extension* against ``config.ALLOWED_EXTENSIONS``,
which says nothing about the bytes: a file named ``clip.mp4`` can be an HTML
page, an HLS playlist, a shell script or a zip bomb. Nothing downstream trusts
the name either — the renderer and ffmpeg are handed a path — so the check
belongs here, once, at the door, on the first bytes we already streamed.

A mismatch is a 422 ("this is not a video"), not a render that fails twenty
minutes later. The check is deliberately coarse: it recognises the container
family, not the codec, so it cannot reject a legitimate file for being unusual.
"""

from __future__ import annotations

# How many leading bytes are needed to answer for every container below.
HEAD_BYTES = 64

# The boxes an ISO base-media file (mp4/mov/m4a) may start with. Normally the
# first box is 'ftyp', but fragmented and quicktime files legitimately start
# elsewhere, and a strict ftyp-only rule rejects real recordings.
_ISO_BOXES = {b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot", b"pdin"}


def _iso_media(head: bytes) -> bool:
    return len(head) >= 8 and head[4:8] in _ISO_BOXES


def _riff(head: bytes, form: bytes) -> bool:
    # RF64 is the >4 GiB variant of RIFF (long files would otherwise be
    # rejected for being unusual rather than because they are wrong).
    return head[:4] in {b"RIFF", b"RF64"} and head[8:12] == form


def _mp3(head: bytes) -> bool:
    if head.startswith(b"ID3"):
        return True
    # MPEG audio frame sync: 11 bits set.
    return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0


def _aac(head: bytes) -> bool:
    # ADTS sync word (12 bits set, layer bits zero).
    return len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xF6) == 0xF0


# suffix -> (predicate, human label). Every extension in
# config.ALLOWED_EXTENSIONS has an entry; a new one without a check fails the
# unit test that keeps the two in step.
_CHECKS = {
    ".mp4": (_iso_media, "video"),
    ".mov": (_iso_media, "video"),
    ".m4a": (_iso_media, "audio"),
    ".mkv": (lambda h: h.startswith(b"\x1a\x45\xdf\xa3"), "video"),
    ".webm": (lambda h: h.startswith(b"\x1a\x45\xdf\xa3"), "video"),
    ".avi": (lambda h: _riff(h, b"AVI "), "video"),
    ".png": (lambda h: h.startswith(b"\x89PNG\r\n\x1a\n"), "image"),
    ".jpg": (lambda h: h.startswith(b"\xff\xd8\xff"), "image"),
    ".jpeg": (lambda h: h.startswith(b"\xff\xd8\xff"), "image"),
    ".webp": (lambda h: _riff(h, b"WEBP"), "image"),
    ".wav": (lambda h: _riff(h, b"WAVE"), "audio"),
    ".mp3": (_mp3, "audio"),
    ".flac": (lambda h: h.startswith(b"fLaC"), "audio"),
    ".ogg": (lambda h: h.startswith(b"OggS"), "audio"),
    ".aac": (_aac, "audio"),
}


def label(ext: str) -> str:
    """Human word for the extension: 'video', 'image', 'audio' or 'file'."""
    check = _CHECKS.get(ext.lower())
    return check[1] if check else "file"


def head_matches(head: bytes, ext: str) -> bool:
    """True if ``head`` (the first bytes of the file) fits ``ext``.

    An extension we do not know is *not* accepted here: the caller already
    enforced the allowlist, and guessing would defeat the point.
    """
    check = _CHECKS.get(ext.lower())
    if check is None:
        return False
    if not head:
        return False  # an empty file is not a video
    return check[0](head)
