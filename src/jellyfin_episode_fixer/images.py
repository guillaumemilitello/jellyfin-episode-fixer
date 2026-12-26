"""Stdlib-only image validation (magic bytes + dimensions) for PNG, JPEG, and WebP."""

from __future__ import annotations

import struct
from pathlib import Path

from .models import ImageInfo

IMAGE_EXTS = {".webp", ".jpg", ".jpeg", ".png"}

_EXT_TO_FORMAT = {
    ".webp": "webp",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".png": "png",
}


def _parse_png_size(data: bytes) -> tuple[int | None, int | None]:
    # PNG IHDR chunk starts at offset 16 (width, height as big-endian uint32)
    if len(data) >= 24 and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        return int(width), int(height)
    return None, None


def _parse_webp_size(data: bytes) -> tuple[int | None, int | None]:
    if len(data) < 30:
        return None, None
    chunk_type = data[12:16]
    if chunk_type == b"VP8X" and len(data) >= 30:
        # 24-bit little-endian (width - 1) at 24..27, (height - 1) at 27..30
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    if chunk_type == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width, height = struct.unpack("<HH", data[26:30])
        return width & 0x3FFF, height & 0x3FFF
    if chunk_type == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return width, height
    return None, None


def _parse_jpeg_size(data: bytes) -> tuple[int | None, int | None]:
    idx = 2  # Skip SOI (FF D8)
    size = len(data)
    sof_markers = {
        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
    }
    while idx + 4 <= size:
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < size and data[idx] == 0xFF:
            idx += 1
        if idx >= size:
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if idx + 2 > size:
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > size:
            break
        if marker in sof_markers and seg_len >= 7:
            height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
            return int(width), int(height)
        idx += seg_len
    return None, None


def _detect_format(header: bytes) -> str | None:
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if header.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp"
    return None


def validate_image_file(
    image_path: Path,
    min_width: int = 0,
    min_height: int = 0,
) -> ImageInfo:
    """Validate that `image_path` is a real, non-empty PNG/JPEG/WebP image.

    Raises `ValueError` on unreadable, empty, non-image, or undersized files.
    """
    if not image_path.is_file():
        raise ValueError(f"Image file not found: {image_path}")

    ext = image_path.suffix.lower()
    if ext not in IMAGE_EXTS:
        raise ValueError(f"Unsupported image extension '{image_path.suffix}'.")

    size_bytes = image_path.stat().st_size
    if size_bytes == 0:
        raise ValueError(f"Image file is empty (0 bytes): {image_path.name}")

    # Read up to 256 KB to cover magic bytes and JPEG SOF headers reliably
    with image_path.open("rb") as f:
        header = f.read(262_144)

    fmt = _detect_format(header)
    if fmt is None:
        snippet = header[:64].lstrip()
        hint = " (looks like HTML/text)" if snippet[:1] == b"<" else ""
        raise ValueError(
            f"Invalid image file '{image_path.name}': unrecognized magic bytes{hint}."
        )

    width: int | None = None
    height: int | None = None
    if fmt == "png":
        width, height = _parse_png_size(header)
    elif fmt == "webp":
        width, height = _parse_webp_size(header)
    elif fmt == "jpeg":
        width, height = _parse_jpeg_size(header)

    expected_fmt = _EXT_TO_FORMAT[ext]
    ext_matches = fmt == expected_fmt
    warnings: list[str] = []
    if not ext_matches:
        warnings.append(
            f"Image extension '{ext}' does not match actual format '{fmt}'."
        )

    if width is not None and height is not None:
        if min_width > 0 and width < min_width:
            raise ValueError(
                f"Image '{image_path.name}' is too narrow ({width}x{height} < min width {min_width})."
            )
        if min_height > 0 and height < min_height:
            raise ValueError(
                f"Image '{image_path.name}' is too short ({width}x{height} < min height {min_height})."
            )

    return ImageInfo(
        fmt=fmt,
        width=width,
        height=height,
        size_bytes=size_bytes,
        ext_matches_format=ext_matches,
        warnings=warnings,
    )
