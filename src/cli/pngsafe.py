"""Strict PNG validation and sensitive-region masking for Replay screenshots (ADR-020).

All image data is untrusted. This module:
  * validates chunk structure, CRCs, the IHDR combination, the exact decompressed size of the
    image data, filter bytes, and the chunk allowlist (text chunks are refused: they can hide
    content and are not needed for a screenshot);
  * masks rectangles by decoding scanlines, blanking pixels, re-encoding with filter 0, and
    re-validating and re-decoding the result to prove every masked pixel is blank;
  * fails closed: any format it cannot mask exactly (palette, interlaced, sub-byte depths) or any
    check that does not hold raises PngError. Nothing is stored in that case.

Pure Python with zlib. No image library is used, so there is no third-party parser to audit.
"""

from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass
from typing import Iterable

SIGNATURE = b"\x89PNG\r\n\x1a\n"
MAX_DIMENSION = 4096
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_IMAGE_BYTES = 64 * 1024 * 1024          # decompressed scanline bytes; bounds zlib expansion
# bKGD is a background colour hint (no text or metadata). WebKit snapshots carry it, so it is allowed;
# text and metadata chunks (tEXt, zTXt, iTXt, eXIf, tIME, ...) stay refused.
ALLOWED_CHUNKS = frozenset({b"IHDR", b"PLTE", b"IDAT", b"IEND", b"sRGB", b"gAMA", b"pHYs", b"tRNS", b"bKGD"})

# color type -> (channels, allowed bit depths)
_COLOR = {0: (1, (8, 16)), 2: (3, (8, 16)), 3: (1, (8,)), 4: (2, (8, 16)), 6: (4, (8, 16))}
_MASKABLE = {0, 2, 4, 6}   # palette (3) is refused: masking a palette index is not a pixel blank


class PngError(ValueError):
    pass


@dataclass(frozen=True)
class PngInfo:
    width: int
    height: int
    bit_depth: int
    color_type: int


def _chunks(data: bytes) -> list[tuple[bytes, bytes]]:
    if not data.startswith(SIGNATURE):
        raise PngError("not a PNG (bad signature)")
    out: list[tuple[bytes, bytes]] = []
    pos = len(SIGNATURE)
    while True:
        if pos + 8 > len(data):
            raise PngError("truncated chunk header")
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        ctype = data[pos + 4:pos + 8]
        if length > MAX_CHUNK_BYTES:
            raise PngError("chunk exceeds size limit")
        if not all(65 <= b <= 90 or 97 <= b <= 122 for b in ctype):
            raise PngError("malformed chunk type")
        end = pos + 8 + length + 4
        if end > len(data):
            raise PngError("truncated chunk")
        payload = data[pos + 8:pos + 8 + length]
        (crc,) = struct.unpack(">I", data[pos + 8 + length:end])
        if zlib.crc32(ctype + payload) & 0xFFFFFFFF != crc:
            raise PngError(f"CRC mismatch in {ctype.decode('ascii')} chunk")
        if ctype not in ALLOWED_CHUNKS:
            raise PngError(f"chunk {ctype.decode('ascii')} is not allowed in screenshots")
        out.append((ctype, payload))
        pos = end
        if ctype == b"IEND":
            if pos != len(data):
                raise PngError("trailing data after IEND")
            return out


def _ihdr(payload: bytes) -> PngInfo:
    if len(payload) != 13:
        raise PngError("IHDR has the wrong length")
    w, h, depth, ctype, comp, filt, interlace = struct.unpack(">IIBBBBB", payload)
    if not (1 <= w <= MAX_DIMENSION and 1 <= h <= MAX_DIMENSION):
        raise PngError(f"dimensions {w}x{h} outside the allowed range")
    if ctype not in _COLOR or depth not in _COLOR[ctype][1]:
        raise PngError(f"unsupported colour type {ctype} with bit depth {depth}")
    if comp != 0 or filt != 0:
        raise PngError("unsupported compression or filter method")
    if interlace != 0:
        raise PngError("interlaced PNG is not accepted")
    return PngInfo(w, h, depth, ctype)


def _bytes_per_pixel(info: PngInfo) -> int:
    return max(1, _COLOR[info.color_type][0] * info.bit_depth // 8)


def _row_bytes(info: PngInfo) -> int:
    return (info.width * _COLOR[info.color_type][0] * info.bit_depth + 7) // 8


def _decode_pixels(data: bytes, unfilter: bool = True) -> tuple[PngInfo, bytearray | None, list[bytes]]:
    """Validates the whole file. With unfilter=True returns the unfiltered scanline data; with unfilter=False it
    skips the per-pixel work (structure, size and filter-type checks still run) and returns None for pixels."""
    chunks = _chunks(data)
    if not chunks or chunks[0][0] != b"IHDR" or chunks[-1][0] != b"IEND":
        raise PngError("IHDR must be first and IEND last")
    if sum(1 for c, _ in chunks if c == b"IHDR") != 1 or sum(1 for c, _ in chunks if c == b"IEND") != 1:
        raise PngError("exactly one IHDR and one IEND are required")
    info = _ihdr(chunks[0][1])
    if info.color_type == 3 and not any(c == b"PLTE" for c, _ in chunks):
        raise PngError("palette image without PLTE")
    idat_positions = [i for i, (c, _) in enumerate(chunks) if c == b"IDAT"]
    if not idat_positions or idat_positions != list(range(idat_positions[0], idat_positions[-1] + 1)):
        raise PngError("image data must be one contiguous run of IDAT chunks")
    compressed = b"".join(p for c, p in chunks if c == b"IDAT")
    row = _row_bytes(info)
    expected = info.height * (1 + row)
    if expected > MAX_IMAGE_BYTES:
        raise PngError("decoded image exceeds the size limit")
    d = zlib.decompressobj()
    try:
        raw = d.decompress(compressed, expected + 1)   # never expand past expected + 1
    except zlib.error as exc:
        raise PngError(f"image data is corrupt: {exc}") from exc
    if not d.eof or d.unconsumed_tail or d.unused_data:
        raise PngError("image data has trailing or incomplete content")
    if len(raw) != expected:
        raise PngError(f"decoded size {len(raw)} does not match header ({expected})")
    if not unfilter:
        for y in range(info.height):
            if raw[y * (row + 1)] > 4:
                raise PngError(f"invalid filter type {raw[y * (row + 1)]}")
        return info, None, [p for _, p in chunks]
    bpp = _bytes_per_pixel(info)
    out = bytearray(info.height * row)
    prev = bytearray(row)
    for y in range(info.height):
        ftype = raw[y * (row + 1)]
        line = bytearray(raw[y * (row + 1) + 1:(y + 1) * (row + 1)])
        if ftype > 4:
            raise PngError(f"invalid filter type {ftype}")
        _unfilter(ftype, line, prev, bpp)
        out[y * row:(y + 1) * row] = line
        prev = line
    return info, out, [p for _, p in chunks]


def _unfilter(ftype: int, line: bytearray, prev: bytearray, bpp: int) -> None:
    n = len(line)
    if ftype == 0:
        return
    for i in range(n):
        a = line[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        if ftype == 1:
            x = a
        elif ftype == 2:
            x = b
        elif ftype == 3:
            x = (a + b) >> 1
        else:
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            x = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
        line[i] = (line[i] + x) & 0xFF


def validate(data: bytes) -> PngInfo:
    """Full validation. Raises PngError on any problem. Returns the image header."""
    info, _pixels, _chunks_seen = _decode_pixels(data, unfilter=False)
    return info


def mask(data: bytes, regions: Iterable[dict[str, int]]) -> bytes:
    """Blanks each rectangle (x, y, w, h in pixels) and returns a new, re-validated PNG.

    Colour channels become 0 and alpha becomes fully opaque. Raises PngError if the image cannot be
    masked exactly. The output is decoded again and every masked pixel is checked before returning."""
    info, pixels, _ = _decode_pixels(data)
    if info.color_type not in _MASKABLE:
        raise PngError("this image format cannot be masked exactly; screenshot refused")
    regions = list(regions)
    channels, _depths = _COLOR[info.color_type]
    bpp = _bytes_per_pixel(info)
    row = _row_bytes(info)
    rects = []
    for r in regions:
        x, y, w, h = r["x"], r["y"], r["w"], r["h"]
        x2, y2 = min(info.width, x + w), min(info.height, y + h)
        if x >= info.width or y >= info.height or w == 0 or h == 0:
            continue
        rects.append((x, y, x2, y2))
    for x0, y0, x1, y1 in rects:
        for py in range(y0, y1):
            base = py * row
            for px in range(x0, x1):
                off = base + px * bpp
                _blank_pixel(pixels, off, info, channels)
    encoded = _encode(info, pixels)
    # Prove the result: re-validate, and check every masked pixel really is blank.
    info2, pixels2, _ = _decode_pixels(encoded)
    if info2 != info:
        raise PngError("masked image header changed; screenshot refused")
    for x0, y0, x1, y1 in rects:
        for py in range(y0, y1):
            for px in range(x0, x1):
                off = py * row + px * bpp
                if not _is_blank(pixels2, off, info, channels):
                    raise PngError("masking verification failed; screenshot refused")
    return encoded


def _sample_width(info: PngInfo) -> int:
    return 2 if info.bit_depth == 16 else 1


def _blank_pixel(pixels: bytearray, off: int, info: PngInfo, channels: int) -> None:
    sw = _sample_width(info)
    alpha_index = channels - 1 if info.color_type in (4, 6) else None
    for ch in range(channels):
        start = off + ch * sw
        if ch == alpha_index:
            pixels[start:start + sw] = b"\xff" * sw if sw == 1 else b"\xff\xff"
        else:
            pixels[start:start + sw] = b"\x00" * sw


def _is_blank(pixels: bytearray, off: int, info: PngInfo, channels: int) -> bool:
    sw = _sample_width(info)
    alpha_index = channels - 1 if info.color_type in (4, 6) else None
    for ch in range(channels):
        start = off + ch * sw
        value = pixels[start:start + sw]
        want = (b"\xff" * sw) if ch == alpha_index else (b"\x00" * sw)
        if value != want:
            return False
    return True


def _chunk(ctype: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", len(payload)) + ctype + payload + struct.pack(">I", zlib.crc32(ctype + payload) & 0xFFFFFFFF)


def _encode(info: PngInfo, pixels: bytearray) -> bytes:
    row = _row_bytes(info)
    raw = bytearray()
    for y in range(info.height):
        raw.append(0)                          # filter type None for every row
        raw += pixels[y * row:(y + 1) * row]
    ihdr = struct.pack(">IIBBBBB", info.width, info.height, info.bit_depth, info.color_type, 0, 0, 0)
    return (SIGNATURE + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + _chunk(b"IEND", b""))


def encode_rgba8(width: int, height: int, rgba: bytes) -> bytes:
    """Helper for tests and tools: encodes RGBA8 pixels with filter 0."""
    if len(rgba) != width * height * 4:
        raise PngError("pixel buffer size does not match dimensions")
    info = PngInfo(width, height, 8, 6)
    return _encode(info, bytearray(rgba))
