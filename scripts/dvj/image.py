"""LPC1115 .bin validation (DESIGN.md section 10). Refusals have no override."""

from __future__ import annotations

import struct

FLASH_SIZE = 64 * 1024
MIN_SIZE = 32
RAM_BASE = 0x1000_0000
RAM_TOP = 0x1000_2000
CRP_OFFSET = 0x2FC
CRP_WORDS = {
    0x1234_5678: "CRP1",
    0x8765_4321: "CRP2",
    0x4321_8765: "CRP3",
    0x4E69_7370: "NO_ISP",
}


class ImageError(Exception):
    """The image must not be flashed."""


def _vectors(data: bytes) -> list[int]:
    return list(struct.unpack_from("<8I", data, 0))


def vector_sum(data: bytes) -> int:
    """Sum of the first eight vector words, mod 2**32 (must be 0)."""
    return sum(_vectors(data)) & 0xFFFF_FFFF


def fix_checksum(data: bytes) -> bytes:
    """Patch vector word 7 so the eight words sum to 0 mod 2**32."""
    if len(data) < MIN_SIZE:
        raise ImageError(f"image is {len(data)} bytes, need at least {MIN_SIZE}")
    words = _vectors(data)
    words[7] = (-sum(words[:7])) & 0xFFFF_FFFF
    return struct.pack("<8I", *words) + data[MIN_SIZE:]


def validate(data: bytes, *, fix: bool = False) -> bytes:
    """Return the image to flash (checksum patched if `fix`), or raise ImageError."""
    if not MIN_SIZE <= len(data) <= FLASH_SIZE:
        raise ImageError(
            f"image is {len(data)} bytes, must be {MIN_SIZE}..{FLASH_SIZE}"
        )
    if fix:
        data = fix_checksum(data)

    words = _vectors(data)
    sp, reset = words[0], words[1]
    if sp % 4 or not RAM_BASE <= sp <= RAM_TOP:
        raise ImageError(
            f"initial SP {sp:#010x} is not word-aligned in {RAM_BASE:#x}..{RAM_TOP:#x}"
        )
    if not reset & 1:
        raise ImageError(
            f"reset vector {reset:#010x} is not a Thumb address (bit 0 clear)"
        )
    if (reset & ~1) >= len(data):
        raise ImageError(
            f"reset vector {reset:#010x} is outside the {len(data)}-byte image"
        )
    total = vector_sum(data)
    if total:
        raise ImageError(
            f"vector checksum is wrong (words sum to {total:#010x}, need 0); "
            "use --fix-checksum to patch word 7"
        )

    if len(data) > CRP_OFFSET:
        # Bytes the image does not cover are flashed as 0xFF.
        word = struct.unpack_from(
            "<I", data.ljust(CRP_OFFSET + 4, b"\xff"), CRP_OFFSET
        )[0]
        if word in CRP_WORDS:
            raise ImageError(
                f"code read protection word {word:#010x} ({CRP_WORDS[word]}) at "
                f"{CRP_OFFSET:#x}; refusing, it could permanently lock ISP"
            )
    return data
