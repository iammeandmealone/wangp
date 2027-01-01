"""Uploads must be the media their name claims.

The route already refused unknown extensions; this is about content — a file
named clip.mp4 that is really an HTML page, a playlist or a shell script. It
used to be stored as a "video", handed to ffmpeg and to the renderer, and the
failure surfaced as a broken job (or, for a playlist, as a server-side fetch).
"""

import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
os.environ.setdefault("WANGP_MODE", "live")
os.environ.setdefault(
    "DATA_DIR", str(Path(__file__).resolve().parents[1] / "data" / "test")
)

from app import config, media_check  # noqa: E402

# One realistic head per accepted container (the first bytes, which is all the
# check looks at) plus the label the error message uses.
GOOD = {
    ".mp4": b"\x00\x00\x00\x18ftypmp42",
    ".mov": b"\x00\x00\x00\x14ftypqt  ",
    ".m4a": b"\x00\x00\x00\x20ftypM4A ",
    ".mkv": b"\x1a\x45\xdf\xa3\x9f\x42\x86\x81",
    ".webm": b"\x1a\x45\xdf\xa3\x01\x42\xf7\x81",
    ".avi": b"RIFF\x00\x00\x00\x00AVI ",
    ".png": b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR",
    ".jpg": b"\xff\xd8\xff\xe0\x00\x10JFIF",
    ".jpeg": b"\xff\xd8\xff\xdb\x00C",
    ".webp": b"RIFF\x00\x00\x00\x00WEBPVP8 ",
    ".wav": b"RIFF\x00\x00\x00\x00WAVEfmt ",
    ".mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00",
    ".flac": b"fLaC\x00\x00\x00\x22",
    ".ogg": b"OggS\x00\x02\x00\x00",
    ".aac": b"\xff\xf1\x50\x80\x00\x1f\xfc",
}

BAD = {
    ".mp4": b"<html><body>not a video</body></html>",
    ".png": b"GIF89a\x01\x00\x01\x00",  # a real image, but not a PNG
    ".wav": b"RIFF\x00\x00\x00\x00AVI ",  # a real container, but a video
    ".mp3": b"#!/bin/sh\nrm -rf /\n",
    ".aac": b"\x00\x00\x00\x18ftypmp42",  # an mp4 named as audio
    ".webm": b"#EXTM3U\n#EXTINF:1,\nhttp://127.0.0.1:9/x.ts\n",
}


def test_every_allowed_extension_has_a_content_check():
    """Keeping these two in step is the point: a new extension must not slip
    in as "whatever bytes"."""
    assert set(config.ALLOWED_EXTENSIONS) == set(media_check._CHECKS)


@pytest.mark.parametrize("ext,head", sorted(GOOD.items()))
def test_real_containers_are_accepted(ext, head):
    assert media_check.head_matches(head, ext)
    assert media_check.label(ext) in {"video", "image", "audio"}


@pytest.mark.parametrize("ext,head", sorted(BAD.items()))
def test_mislabelled_content_is_rejected(ext, head):
    assert not media_check.head_matches(head, ext)


def test_an_empty_or_unknown_file_is_rejected():
    assert not media_check.head_matches(b"", ".mp4")
    assert not media_check.head_matches(b"\x00" * 64, ".mp4")
    assert not media_check.head_matches(GOOD[".mp4"], ".exe")  # allowlist decides
    assert media_check.label(".exe") == "file"


def test_the_head_is_case_insensitive_about_the_suffix():
    assert media_check.head_matches(GOOD[".png"], ".PNG")
    assert media_check.head_matches(GOOD[".mp4"], ".Mp4")
