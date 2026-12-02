"""
Find non-visual data left in a processed image.

Two independent scans run over the bytes of an output image:

* ``canary``: every ``CANARY_<LOCATION>`` string from ``adversarial_images``, searched for in the
  raw bytes and in UTF-16, hex, base64 and zlib-decoded views of them, so text hidden in Windows
  XP tags, ImageMagick raw profiles, XMP thumbnails or compressed PNG chunks is still found.
* ``structure``: every JPEG segment, PNG chunk or TIFF tag that is not needed to decode pixels,
  plus any bytes after the end-of-image marker. This catches data with no text form (GPS
  rationals, timestamps, thumbnails, unknown binary blobs).

``allowed`` names structural items the caller expects, such as the IPTC and XMP that publishing
writes on purpose.
"""

from __future__ import annotations

import binascii
from dataclasses import dataclass
import re
import struct
from typing import TYPE_CHECKING
import zlib

import PIL.ExifTags
import PIL.TiffTags

if TYPE_CHECKING:
    from collections.abc import Iterator

CANARY = re.compile(rb"CANARY_[A-Z0-9]+(?:_[A-Z0-9]+)*")
HEX_RUN = re.compile(rb"(?:[0-9A-Fa-f]{2}){12,}")
BASE64_RUN = re.compile(rb"[A-Za-z0-9+/]{24,}")
ZLIB_HEADER = re.compile(rb"\x78[\x01\x5e\x9c\xda]")


@dataclass(frozen=True)
class Leak:
    kind: str
    location: str
    detail: str

    def __str__(self) -> str:
        return f"{self.kind:<9} {self.location}: {self.detail}"


def _printable(data: bytes, limit: int = 80) -> str:
    text = "".join(chr(b) if 32 <= b < 127 else "." for b in data[:limit])
    return text + ("..." if len(data) > limit else "")


# ---------------------------------------------------------------------------------------------
# canary scan
# ---------------------------------------------------------------------------------------------


def _derived_views(data: bytes) -> Iterator[tuple[str, bytes]]:  # noqa: C901
    for offset, label in ((0, "utf-16le"), (1, "utf-16le+1")):
        yield label, data[offset:].decode("utf-16-le", "ignore").encode("ascii", "ignore")
    for offset, label in ((0, "utf-16be"), (1, "utf-16be+1")):
        yield label, data[offset:].decode("utf-16-be", "ignore").encode("ascii", "ignore")

    # hex text is often wrapped onto lines (ImageMagick raw profiles), so drop whitespace first
    hex_runs = []
    for run in HEX_RUN.findall(re.sub(rb"\s+", b"", data)):
        hex_runs.append(binascii.unhexlify(run))
        hex_runs.append(binascii.unhexlify(run[1:-1]))
    if hex_runs:
        yield "hex", b"\n".join(hex_runs)

    decoded = []
    for run in BASE64_RUN.findall(data):
        for shift in range(3):
            chunk = run[shift:]
            chunk = chunk[: len(chunk) - len(chunk) % 4]
            try:
                decoded.append(binascii.a2b_base64(chunk))
            except binascii.Error:
                continue
    if decoded:
        yield "base64", b"\n".join(decoded)

    streams = []
    for match in list(ZLIB_HEADER.finditer(data))[:1000]:
        try:
            streams.append(zlib.decompressobj().decompress(data[match.start() :], 1 << 24))
        except zlib.error:
            continue
    if streams:
        yield "zlib", b"\n".join(streams)


def views(data: bytes, depth: int = 2) -> Iterator[tuple[str, bytes]]:
    yield "raw", data
    if depth == 0:
        return
    for label, derived in _derived_views(data):
        if not derived:
            continue
        for sub_label, sub_data in views(derived, depth - 1):
            yield label if sub_label == "raw" else f"{label}>{sub_label}", sub_data


def canary_leaks(data: bytes) -> list[Leak]:
    found: dict[bytes, str] = {}
    for label, view in views(data):
        for match in CANARY.findall(view):
            found.setdefault(match, label)
    return [
        Leak("canary", name.decode(), f"found in {label} view")
        for name, label in sorted(found.items())
    ]


# ---------------------------------------------------------------------------------------------
# structural scans
# ---------------------------------------------------------------------------------------------

TIFF_STRUCTURAL_TAGS = {
    254, 255, 256, 257, 258, 259, 262, 266, 273, 274, 277, 278, 279, 282, 283, 284, 296,
    317, 320, 322, 323, 324, 325, 330, 338, 339, 347, 530, 531, 532,
}  # fmt: skip
TIFF_POINTER_TAGS = {330: "SubIFD", 34665: "ExifIFD", 34853: "GPS", 40965: "Interop"}


def _tag_name(tag: int, group: str) -> str:
    if group == "GPS":
        name = PIL.ExifTags.GPSTAGS.get(tag)
    else:
        name = PIL.ExifTags.TAGS.get(tag) or PIL.TiffTags.lookup(tag).name
    return f"{name}(0x{tag:04X})" if name and name != "unknown" else f"0x{tag:04X}"


def tiff_leaks(  # noqa: C901
    data: bytes, *, prefix: str = "", allowed: frozenset[str] = frozenset()
) -> list[Leak]:
    leaks: list[Leak] = []
    if data[:2] == b"II":
        bo = "<"
    elif data[:2] == b"MM":
        bo = ">"
    else:
        return [Leak("structure", prefix or "TIFF", f"bad byte order {data[:2]!r}")]
    magic, first = struct.unpack(bo + "HI", data[2:8])
    if magic != 42:
        return [Leak("structure", prefix or "TIFF", f"unsupported TIFF magic {magic}")]

    sizes = {
        1: 1,
        2: 1,
        3: 2,
        4: 4,
        5: 8,
        6: 1,
        7: 1,
        8: 2,
        9: 4,
        10: 8,
        11: 4,
        12: 8,
        13: 4,
        16: 8,
    }
    seen: set[int] = set()

    def walk(offset: int, group: str) -> None:
        index = 0
        while offset and offset not in seen and offset + 2 <= len(data):
            seen.add(offset)
            (count,) = struct.unpack(bo + "H", data[offset : offset + 2])
            label = group if group != "IFD" else f"IFD{index}"
            for i in range(count):
                entry = offset + 2 + 12 * i
                if entry + 12 > len(data):
                    break
                tag, type_, n = struct.unpack(bo + "HHI", data[entry : entry + 8])
                size = sizes.get(type_, 1) * n
                if size <= 4:
                    value = data[entry + 8 : entry + 8 + size]
                else:
                    (value_offset,) = struct.unpack(bo + "I", data[entry + 8 : entry + 12])
                    value = data[value_offset : value_offset + size]
                if tag in TIFF_POINTER_TAGS and type_ in (4, 13):
                    for j in range(n):
                        (pointer,) = struct.unpack(bo + "I", value[4 * j : 4 * j + 4])
                        walk(pointer, f"{label}/{TIFF_POINTER_TAGS[tag]}")
                    continue
                if group.startswith("IFD") and tag in TIFF_STRUCTURAL_TAGS:
                    continue
                if _tag_name(tag, group.rsplit("/", 1)[-1]).split("(")[0] in allowed:
                    continue
                leaks.append(
                    Leak(
                        "tag",
                        f"{prefix}{label}/{_tag_name(tag, group.rsplit('/', 1)[-1])}",
                        f"{size} bytes {_printable(value)!r}",
                    )
                )
            if group != "IFD":
                break
            (offset,) = struct.unpack(
                bo + "I", data[offset + 2 + 12 * count : offset + 6 + 12 * count]
            )
            index += 1

    walk(first, "IFD")
    return leaks


def jpeg_leaks(data: bytes, allowed: frozenset[str]) -> list[Leak]:  # noqa: C901, PLR0912
    leaks: list[Leak] = []
    pos = 2
    while pos + 2 <= len(data):
        if data[pos] != 0xFF:
            leaks.append(Leak("structure", f"offset {pos}", "expected a marker"))
            break
        marker = data[pos + 1]
        if marker == 0xD9:
            pos += 2
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            pos += 2
            continue
        if pos + 4 > len(data):
            break
        (length,) = struct.unpack(">H", data[pos + 2 : pos + 4])
        payload = data[pos + 4 : pos + 2 + length]
        if 0xE0 <= marker <= 0xEF or marker == 0xFE:
            identifier = payload.split(b"\0", 1)[0][:40] if marker != 0xFE else b""
            name = "COM" if marker == 0xFE else f"APP{marker - 0xE0}"
            if identifier:
                name += ":" + _printable(identifier)
            if name not in allowed:
                leaks.append(Leak("segment", name, f"{len(payload)} bytes {_printable(payload)!r}"))
            if payload.startswith(b"Exif\0\0"):
                leaks.extend(tiff_leaks(payload[6:], prefix=f"{name}/"))
            if b"\xff\xd8\xff" in payload[1:]:
                leaks.append(Leak("embedded", name, "contains an embedded JPEG"))
        elif marker not in (0xC0, 0xC1, 0xC2, 0xC4, 0xDB, 0xDD, 0xDA):
            leaks.append(Leak("segment", f"marker 0x{marker:02X}", f"{len(payload)} bytes"))
        pos += 2 + length
        if marker == 0xDA:
            while True:
                i = data.find(b"\xff", pos)
                if i == -1 or i + 1 >= len(data):
                    pos = len(data)
                    break
                following = data[i + 1]
                if following in {0, 255} or 208 <= following <= 215:
                    pos = i + 1
                    continue
                pos = i
                break
    if pos < len(data):
        leaks.append(
            Leak("trailer", "after EOI", f"{len(data) - pos} bytes {_printable(data[pos:])!r}")
        )
    return leaks


PNG_STRUCTURAL_CHUNKS = {b"IHDR", b"PLTE", b"IDAT", b"IEND", b"tRNS"}


def png_leaks(data: bytes, allowed: frozenset[str]) -> list[Leak]:
    leaks: list[Leak] = []
    pos = 8
    while pos + 8 <= len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        chunk_type = data[pos + 4 : pos + 8]
        payload = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if chunk_type == b"IEND":
            break
        if chunk_type in PNG_STRUCTURAL_CHUNKS or chunk_type.decode("latin-1") in allowed:
            continue
        keyword = (
            payload.split(b"\0", 1)[0]
            if chunk_type in (b"tEXt", b"zTXt", b"iTXt", b"iCCP", b"sPLT")
            else b""
        )
        name = chunk_type.decode("latin-1") + (f":{_printable(keyword)}" if keyword else "")
        leaks.append(Leak("chunk", name, f"{length} bytes {_printable(payload)!r}"))
        if payload.startswith(b"Exif\0\0"):
            leaks.extend(tiff_leaks(payload[6:], prefix=f"{name}/"))
        elif chunk_type == b"eXIf":
            leaks.extend(tiff_leaks(payload, prefix=f"{name}/"))
    if pos < len(data):
        leaks.append(
            Leak("trailer", "after IEND", f"{len(data) - pos} bytes {_printable(data[pos:])!r}")
        )
    return leaks


def structure_leaks(data: bytes, allowed: frozenset[str]) -> list[Leak]:
    if data[:2] == b"\xff\xd8":
        return jpeg_leaks(data, allowed)
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return png_leaks(data, allowed)
    if data[:4] in (b"II*\0", b"MM\0*"):
        return tiff_leaks(data, allowed=allowed)
    return [Leak("structure", "format", f"unrecognised output {data[:8]!r}")]


def find_leaks(data: bytes, *, allowed: frozenset[str] = frozenset()) -> list[Leak]:
    return canary_leaks(data) + structure_leaks(data, allowed)


# Pillow writes a JFIF APP0 on every save and an Adobe APP14 (colour transform flag only) when
# the source carried one; GDAL records its own overview resampling in GDAL_METADATA.
PILLOW_ALLOWED = frozenset({"APP0:JFIF", "APP14:Adobe"})
GDAL_ALLOWED = frozenset({"GDAL_METADATA"})
PUBLISHED_JPEG_ALLOWED = PILLOW_ALLOWED | {
    "APP1:http://ns.adobe.com/xap/1.0/",
    "APP13:Photoshop 3.0",
}
