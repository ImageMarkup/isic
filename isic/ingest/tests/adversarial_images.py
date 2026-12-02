"""
Adversarial images for checking that ingest strips every kind of non-visual data.

Every piece of embedded data carries a canary string (``CANARY_<LOCATION>``) naming where it was
embedded, so scanning a processed image reports exactly which locations survived. Data that has
no text form (GPS rationals, timestamps, thumbnails) is caught by the structural scan in
``metadata_leaks``. Every builder is deterministic and builds the image in memory.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import struct
import zipfile
import zlib

import numpy as np
import PIL.Image


def canary(location: str) -> str:
    return "CANARY_" + location.upper().replace(".", "_").replace("-", "_")


def canary_bytes(location: str) -> bytes:
    return canary(location).encode()


# ---------------------------------------------------------------------------------------------
# pixel data
# ---------------------------------------------------------------------------------------------

SMALL = (64, 48)
# big enough for the COG driver to build the two overviews that _cog_thumbnail relies on
BIG = (1024, 1024)


def pattern(width: int, height: int) -> np.ndarray:
    y, x = np.mgrid[0:height, 0:width]
    gradient = ((x * 255) // max(width - 1, 1)).astype(np.uint8)
    circle = (x - width / 2) ** 2 + (y - height / 2) ** 2 < (min(width, height) / 4) ** 2
    gradient[circle] = 255 - gradient[circle]
    return gradient


def base_image(mode: str, size: tuple[int, int] = SMALL) -> PIL.Image.Image:
    width, height = size
    gray = pattern(width, height)
    if mode == "L":
        return PIL.Image.fromarray(gray, "L")
    if mode == "I;16":
        return PIL.Image.fromarray(gray.astype(np.uint16) * 257)
    rgb = np.stack([gray, np.roll(gray, width // 3, axis=1), gray[::-1]], axis=-1)
    img = PIL.Image.fromarray(rgb, "RGB")
    if mode == "RGB":
        return img
    if mode == "CMYK":
        return img.convert("CMYK")
    raise ValueError(mode)


def hidden_jpeg(location: str, size: tuple[int, int] = (24, 18), mode: str = "RGB") -> bytes:
    """Build a visually distinct JPEG, with its own canary, to embed inside another image."""
    img = PIL.Image.new(mode, size, "magenta" if mode == "RGB" else 200)
    buffer = io.BytesIO()
    img.save(buffer, "JPEG", comment=canary(f"{location}.com"))
    return buffer.getvalue()


def zip_trailer(location: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            f"{canary(f'{location}.zip.filename')}.txt", canary(f"{location}.zip.content")
        )
    return buffer.getvalue()


# ---------------------------------------------------------------------------------------------
# TIFF IFD builder (used for EXIF, TIFF files and MPF)
# ---------------------------------------------------------------------------------------------

BYTE, ASCII, SHORT, LONG, RATIONAL, UNDEFINED, SLONG, SRATIONAL, DOUBLE = (
    1,
    2,
    3,
    4,
    5,
    7,
    9,
    10,
    12,
)
_TYPE_SIZES = {
    BYTE: 1,
    ASCII: 1,
    SHORT: 2,
    LONG: 4,
    RATIONAL: 8,
    UNDEFINED: 1,
    SLONG: 4,
    SRATIONAL: 8,
    DOUBLE: 8,
}


def _pad(n: int) -> int:
    return n + (n & 1)


class Ifd:
    def __init__(self) -> None:
        self.values: dict[int, tuple[int, object]] = {}
        self.blobs: dict[int, bytes] = {}
        self.sub_ifds: dict[int, list[Ifd]] = {}

    def ascii(self, tag: int, text: str) -> Ifd:
        self.values[tag] = (ASCII, text.encode() + b"\0")
        return self

    def byte(self, tag: int, data: bytes) -> Ifd:
        self.values[tag] = (BYTE, data)
        return self

    def undefined(self, tag: int, data: bytes) -> Ifd:
        self.values[tag] = (UNDEFINED, data)
        return self

    def short(self, tag: int, *numbers: int) -> Ifd:
        self.values[tag] = (SHORT, numbers)
        return self

    def long(self, tag: int, *numbers: int) -> Ifd:
        self.values[tag] = (LONG, numbers)
        return self

    def rational(self, tag: int, *pairs: tuple[int, int]) -> Ifd:
        self.values[tag] = (RATIONAL, pairs)
        return self

    def srational(self, tag: int, *pairs: tuple[int, int]) -> Ifd:
        self.values[tag] = (SRATIONAL, pairs)
        return self

    def double(self, tag: int, *numbers: float) -> Ifd:
        self.values[tag] = (DOUBLE, numbers)
        return self

    def utf16(self, tag: int, text: str) -> Ifd:
        """Windows XP* tags: BYTE arrays holding UTF-16LE."""
        return self.byte(tag, text.encode("utf-16-le") + b"\0\0")

    def blob(self, tag: int, data: bytes) -> Ifd:
        """Add a LONG entry whose value is the offset of ``data`` (strips, thumbnails)."""
        self.blobs[tag] = data
        return self

    def sub_ifd(self, tag: int, *ifds: Ifd) -> Ifd:
        self.sub_ifds[tag] = list(ifds)
        return self

    def _tags(self) -> list[int]:
        return sorted(self.values.keys() | self.blobs.keys() | self.sub_ifds.keys())

    @staticmethod
    def _encode(type_: int, value: object, bo: str) -> bytes:
        if type_ in (ASCII, BYTE, UNDEFINED):
            assert isinstance(value, bytes)
            return value
        assert isinstance(value, tuple)
        if type_ in (SHORT, LONG, SLONG, DOUBLE):
            fmt = {SHORT: "H", LONG: "I", SLONG: "i", DOUBLE: "d"}[type_]
            return b"".join(struct.pack(bo + fmt, v) for v in value)
        fmt = "II" if type_ == RATIONAL else "ii"
        return b"".join(struct.pack(bo + fmt, *pair) for pair in value)

    def _entry_sizes(self, bo: str) -> dict[int, int]:
        sizes = {}
        for tag in self._tags():
            if tag in self.values:
                sizes[tag] = len(self._encode(*self.values[tag], bo))
            elif tag in self.blobs:
                sizes[tag] = 4
            else:
                sizes[tag] = 4 * len(self.sub_ifds[tag])
        return sizes

    def size(self, bo: str) -> int:
        sizes = self._entry_sizes(bo)
        total = 2 + 12 * len(sizes) + 4 + sum(_pad(s) for s in sizes.values() if s > 4)
        total += sum(_pad(len(blob)) for blob in self.blobs.values())
        total += sum(sub.size(bo) for subs in self.sub_ifds.values() for sub in subs)
        return total

    def serialize(self, base: int, bo: str, next_offset: int = 0) -> bytes:  # noqa: C901, PLR0912
        tags = self._tags()
        sizes = self._entry_sizes(bo)
        data_offset = base + 2 + 12 * len(tags) + 4
        cursor = data_offset + sum(_pad(s) for s in sizes.values() if s > 4)

        blob_offsets = {}
        for tag in tags:
            if tag in self.blobs:
                blob_offsets[tag] = cursor
                cursor += _pad(len(self.blobs[tag]))
        sub_offsets: dict[int, list[int]] = {}
        for tag in tags:
            if tag in self.sub_ifds:
                sub_offsets[tag] = []
                for sub in self.sub_ifds[tag]:
                    sub_offsets[tag].append(cursor)
                    cursor += sub.size(bo)

        entries = bytearray()
        overflow = bytearray()
        for tag in tags:
            if tag in self.values:
                type_, value = self.values[tag]
                encoded = self._encode(type_, value, bo)
            elif tag in self.blobs:
                type_ = LONG
                encoded = struct.pack(bo + "I", blob_offsets[tag])
            else:
                type_ = LONG
                encoded = b"".join(struct.pack(bo + "I", o) for o in sub_offsets[tag])
            count = len(encoded) // _TYPE_SIZES[type_]
            if len(encoded) <= 4:
                inline = encoded.ljust(4, b"\0")
            else:
                inline = struct.pack(bo + "I", data_offset + len(overflow))
                overflow += encoded.ljust(_pad(len(encoded)), b"\0")
            entries += struct.pack(bo + "HHI", tag, type_, count) + inline

        out = bytearray(
            struct.pack(bo + "H", len(tags)) + entries + struct.pack(bo + "I", next_offset)
        )
        out += overflow
        for tag in tags:
            if tag in self.blobs:
                blob = self.blobs[tag]
                out += blob.ljust(_pad(len(blob)), b"\0")
        for tag in tags:
            if tag in self.sub_ifds:
                for sub, offset in zip(self.sub_ifds[tag], sub_offsets[tag], strict=True):
                    assert base + len(out) == offset
                    out += sub.serialize(offset, bo)
        return bytes(out)


def tiff_bytes(ifds: list[Ifd], bo: str = "<") -> bytes:
    out = bytearray((b"II" if bo == "<" else b"MM") + struct.pack(bo + "HI", 42, 8))
    base = 8
    for i, ifd in enumerate(ifds):
        size = ifd.size(bo)
        next_offset = base + size if i + 1 < len(ifds) else 0
        out += ifd.serialize(base, bo, next_offset)
        base += size
    return bytes(out)


def exif_bytes(ifd0: Ifd, ifd1: Ifd | None = None, bo: str = "<") -> bytes:
    return b"Exif\0\0" + tiff_bytes([ifd0] + ([ifd1] if ifd1 else []), bo)


# ---------------------------------------------------------------------------------------------
# EXIF, XMP, IPTC, ICC payloads
# ---------------------------------------------------------------------------------------------


def exif_ifd0(location: str = "exif", *, orientation: int = 1) -> Ifd:
    c = lambda name: canary(f"{location}.{name}")  # noqa: E731
    ifd0 = (
        Ifd()
        .ascii(0x010E, c("imagedescription"))
        .ascii(0x010F, c("make"))
        .ascii(0x0110, c("model"))
        .short(0x0112, orientation)
        .rational(0x011A, (72, 1))
        .rational(0x011B, (72, 1))
        .short(0x0128, 2)
        .ascii(0x0131, c("software"))
        .ascii(0x0132, "2021:03:04 05:06:07")
        .ascii(0x013B, c("artist"))
        .ascii(0x013C, c("hostcomputer"))
        .ascii(0x8298, c("copyright"))
        .short(0x4746, 5)
        .utf16(0x9C9B, c("xptitle"))
        .utf16(0x9C9C, c("xpcomment"))
        .utf16(0x9C9D, c("xpauthor"))
        .utf16(0x9C9E, c("xpkeywords"))
        .utf16(0x9C9F, c("xpsubject"))
        .undefined(0xC4A5, b"PrintIM\x000300\x00" + canary_bytes(f"{location}.printim"))
        .ascii(0x9999, c("unknowntag"))
        .undefined(0xEA1C, b"\0\0\0\0" + canary_bytes(f"{location}.padding") + b"\0" * 64)
        .sub_ifd(0x014A, Ifd().ascii(0x010E, c("subifd.imagedescription")))
    )
    maker_note = (
        canary_bytes(f"{location}.makernote")
        + b"\0"
        + hidden_jpeg(f"{location}.makernote.preview")
        + bytes(range(256))
    )
    exif = (
        Ifd()
        .rational(0x829A, (1, 125))
        .rational(0x829D, (28, 10))
        .short(0x8827, 100)
        .undefined(0x9000, b"0232")
        .ascii(0x9003, "2021:03:04 05:06:07")
        .ascii(0x9004, "2021:03:04 05:06:07")
        .ascii(0x9010, "+01:00")
        .undefined(0x9286, b"ASCII\0\0\0" + canary_bytes(f"{location}.usercomment"))
        .undefined(0x927C, maker_note)
        .srational(0x9400, (365, 10))
        .ascii(0xA420, c("imageuniqueid"))
        .ascii(0xA430, c("cameraownername"))
        .ascii(0xA431, c("bodyserialnumber"))
        .rational(0xA432, (24, 1), (70, 1), (28, 10), (28, 10))
        .ascii(0xA433, c("lensmake"))
        .ascii(0xA434, c("lensmodel"))
        .ascii(0xA435, c("lensserialnumber"))
        .sub_ifd(0xA005, Ifd().ascii(0x0001, "R98").undefined(0x0002, b"0100"))
    )
    gps = (
        Ifd()
        .byte(0x0000, b"\x02\x03\x00\x00")
        .ascii(0x0001, "N")
        .rational(0x0002, (42, 1), (16, 1), (5233, 100))
        .ascii(0x0003, "W")
        .rational(0x0004, (71, 1), (3, 1), (4000, 100))
        .byte(0x0005, b"\x00")
        .rational(0x0006, (12, 1))
        .rational(0x0007, (5, 1), (6, 1), (7, 1))
        .undefined(0x001B, b"ASCII\0\0\0" + canary_bytes(f"{location}.gpsprocessingmethod"))
        .undefined(0x001C, b"ASCII\0\0\0" + canary_bytes(f"{location}.gpsareainformation"))
        .ascii(0x001D, "2021:03:04")
    )
    ifd0.sub_ifd(0x8769, exif).sub_ifd(0x8825, gps)
    return ifd0


def exif_ifd1(location: str = "exif") -> Ifd:
    thumbnail = hidden_jpeg(f"{location}.thumbnail")
    return (
        Ifd()
        .short(0x0103, 6)
        .rational(0x011A, (72, 1))
        .rational(0x011B, (72, 1))
        .short(0x0128, 2)
        .ascii(0x010E, canary(f"{location}.ifd1.imagedescription"))
        .blob(0x0201, thumbnail)
        .long(0x0202, len(thumbnail))
    )


def full_exif(location: str = "exif", *, orientation: int = 1, bo: str = "<") -> bytes:
    return exif_bytes(exif_ifd0(location, orientation=orientation), exif_ifd1(location), bo)


def orientation_only_exif(orientation: int) -> bytes:
    return exif_bytes(Ifd().short(0x0112, orientation))


XMP_NAMESPACES = {
    "dc": "http://purl.org/dc/elements/1.1/",
    "xmp": "http://ns.adobe.com/xap/1.0/",
    "xmpMM": "http://ns.adobe.com/xap/1.0/mm/",
    "stEvt": "http://ns.adobe.com/xap/1.0/sType/ResourceEvent#",
    "xmpRights": "http://ns.adobe.com/xap/1.0/rights/",
    "xmpNote": "http://ns.adobe.com/xmp/note/",
    "xmpGImg": "http://ns.adobe.com/xap/1.0/g/img/",
    "photoshop": "http://ns.adobe.com/photoshop/1.0/",
    "Iptc4xmpCore": "http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/",
    "Iptc4xmpExt": "http://iptc.org/std/Iptc4xmpExt/2008-02-29/",
    "plus": "http://ns.useplus.org/ldf/xmp/1.0/",
    "exif": "http://ns.adobe.com/exif/1.0/",
    "tiff": "http://ns.adobe.com/tiff/1.0/",
    "aux": "http://ns.adobe.com/exif/1.0/aux/",
    "crs": "http://ns.adobe.com/camera-raw-settings/1.0/",
    "lr": "http://ns.adobe.com/lightroom/1.0/",
    "MicrosoftPhoto": "http://ns.microsoft.com/photo/1.0/",
    "DICOM": "http://ns.adobe.com/DICOM/",
    "cnry": "http://example.com/ns/canary/1.0/",
}


def xmp_packet(
    location: str = "xmp",
    *,
    orientation: int | None = None,
    extended_guid: str | None = None,
    thumbnail: bool = True,
) -> bytes:
    c = lambda name: canary(f"{location}.{name}")  # noqa: E731
    namespaces = " ".join(f'xmlns:{prefix}="{uri}"' for prefix, uri in XMP_NAMESPACES.items())
    attributes = [
        f'xmp:CreatorTool="{c("creatortool")}"',
        'xmp:CreateDate="2021-03-04T05:06:07"',
        'xmp:ModifyDate="2021-03-04T05:06:07"',
        'xmp:MetadataDate="2021-03-04T05:06:07"',
        'xmp:Rating="5"',
        f'xmp:Label="{c("label")}"',
        f'xmpMM:DocumentID="xmp.did:{c("documentid")}"',
        f'xmpMM:InstanceID="xmp.iid:{c("instanceid")}"',
        f'xmpMM:OriginalDocumentID="xmp.did:{c("originaldocumentid")}"',
        f'photoshop:Headline="{c("headline")}"',
        f'photoshop:Credit="{c("credit")}"',
        f'photoshop:Source="{c("source")}"',
        f'photoshop:City="{c("city")}"',
        f'photoshop:Country="{c("country")}"',
        'photoshop:DateCreated="2021-03-04T05:06:07"',
        f'photoshop:Instructions="{c("instructions")}"',
        f'photoshop:AuthorsPosition="{c("authorsposition")}"',
        f'photoshop:CaptionWriter="{c("captionwriter")}"',
        f'photoshop:TransmissionReference="{c("transmissionreference")}"',
        f'Iptc4xmpCore:Location="{c("location")}"',
        'exif:GPSLatitude="42,16.5233N"',
        'exif:GPSLongitude="71,3.4W"',
        'exif:GPSAltitude="12/1"',
        'exif:DateTimeOriginal="2021-03-04T05:06:07"',
        f'exif:ImageUniqueID="{c("imageuniqueid")}"',
        f'tiff:Make="{c("make")}"',
        f'tiff:Model="{c("model")}"',
        f'aux:SerialNumber="{c("serialnumber")}"',
        f'aux:Lens="{c("lens")}"',
        f'aux:LensSerialNumber="{c("lensserialnumber")}"',
        f'crs:RawFileName="{c("rawfilename")}"',
        'MicrosoftPhoto:DateAcquired="2021-03-04T05:06:07"',
        'MicrosoftPhoto:Rating="99"',
        f'DICOM:PatientName="{c("patientname")}"',
        f'DICOM:PatientID="{c("patientid")}"',
        'DICOM:PatientBirthDate="1963-01-02"',
        'DICOM:PatientSex="M"',
        f'DICOM:StudyID="{c("studyid")}"',
        f'DICOM:SeriesDescription="{c("seriesdescription")}"',
        f'DICOM:EquipmentInstitution="{c("equipmentinstitution")}"',
        f'cnry:Secret="{c("customnamespace")}"',
    ]
    if orientation is not None:
        attributes.append(f'tiff:Orientation="{orientation}"')
    if extended_guid is not None:
        attributes.append(f'xmpNote:HasExtendedXMP="{extended_guid}"')

    thumbnail_element = ""
    if thumbnail:
        encoded = base64.b64encode(hidden_jpeg(f"{location}.thumbnail", (16, 12))).decode()
        thumbnail_element = (
            "<xmp:Thumbnails><rdf:Alt><rdf:li rdf:parseType='Resource'>"
            "<xmpGImg:format>JPEG</xmpGImg:format><xmpGImg:width>16</xmpGImg:width>"
            f"<xmpGImg:height>12</xmpGImg:height><xmpGImg:image>{encoded}</xmpGImg:image>"
            "</rdf:li></rdf:Alt></xmp:Thumbnails>"
        )

    def alt(name: str, value: str) -> str:
        return f'<{name}><rdf:Alt><rdf:li xml:lang="x-default">{value}</rdf:li></rdf:Alt></{name}>'

    def seq(name: str, value: str) -> str:
        return f"<{name}><rdf:Seq><rdf:li>{value}</rdf:li></rdf:Seq></{name}>"

    def bag(name: str, value: str) -> str:
        return f"<{name}><rdf:Bag><rdf:li>{value}</rdf:li></rdf:Bag></{name}>"

    def resource(name: str, container: str, inner: str, value: str) -> str:
        return (
            f'<{name}><rdf:{container}><rdf:li rdf:parseType="Resource">'
            f"<{inner}>{value}</{inner}></rdf:li></rdf:{container}></{name}>"
        )

    elements = [
        seq("dc:creator", c("creator")),
        alt("dc:title", c("title")),
        alt("dc:description", c("description")),
        alt("dc:rights", c("rights")),
        bag("dc:subject", c("subject")),
        (
            '<xmpMM:History><rdf:Seq><rdf:li stEvt:action="saved" '
            f'stEvt:softwareAgent="{c("history")}" stEvt:when="2021-03-04T05:06:07"/>'
            "</rdf:Seq></xmpMM:History>"
        ),
        (
            '<Iptc4xmpCore:CreatorContactInfo rdf:parseType="Resource">'
            f"<Iptc4xmpCore:CiEmailWork>{c('ciemailwork')}@example.com</Iptc4xmpCore:CiEmailWork>"
            f"<Iptc4xmpCore:CiAdrCity>{c('ciadrcity')}</Iptc4xmpCore:CiAdrCity>"
            "</Iptc4xmpCore:CreatorContactInfo>"
        ),
        bag("Iptc4xmpExt:PersonInImage", c("personinimage")),
        resource("Iptc4xmpExt:LocationCreated", "Bag", "Iptc4xmpExt:City", c("locationcreated")),
        resource("plus:Licensor", "Seq", "plus:LicensorName", c("licensorname")),
        alt("xmpRights:UsageTerms", c("usageterms")),
        bag("lr:hierarchicalSubject", c("hierarchicalsubject")),
        alt("exif:UserComment", c("usercomment")),
        thumbnail_element,
    ]
    body = "\n   ".join(elements)
    packet = f"""<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="{c("xmptk")}">
 <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
  <rdf:Description rdf:about="" {namespaces}
   {" ".join(attributes)}>
   {body}
  </rdf:Description>
 </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>"""
    return packet.encode()


def iptc_iim(location: str = "iptc") -> bytes:
    c = lambda name: canary_bytes(f"{location}.{name}")  # noqa: E731
    datasets = [
        (1, 90, b"\x1b%G"),
        (2, 0, b"\x00\x04"),
        (2, 5, c("objectname")),
        (2, 25, c("keywords.1")),
        (2, 25, c("keywords.2")),
        (2, 40, c("specialinstructions")),
        (2, 55, b"20210304"),
        (2, 60, b"050607+0000"),
        (2, 80, c("byline")),
        (2, 85, c("bylinetitle")),
        (2, 90, c("city")),
        (2, 92, c("sublocation")),
        (2, 95, c("provincestate")),
        (2, 101, c("country")),
        (2, 103, c("transmissionreference")),
        (2, 105, c("headline")),
        (2, 110, c("credit")),
        (2, 115, c("source")),
        (2, 116, c("copyright")),
        (2, 118, c("contact")),
        (2, 120, c("caption") + " éè中".encode()),
        (2, 122, c("captionwriter")),
        (2, 200, c("custom.2.200")),
        (8, 10, c("record8")),
    ]
    return b"".join(
        b"\x1c" + bytes([record, dataset]) + struct.pack(">H", len(value)) + value
        for record, dataset, value in datasets
    )


def photoshop_resource(resource_id: int, data: bytes, name: bytes = b"") -> bytes:
    pascal = bytes([len(name)]) + name
    pascal = pascal.ljust(_pad(len(pascal)), b"\0")
    return (
        b"8BIM"
        + struct.pack(">H", resource_id)
        + pascal
        + struct.pack(">I", len(data))
        + data.ljust(_pad(len(data)), b"\0")
    )


def photoshop_irb(location: str = "photoshop", *, iptc: bool = True) -> bytes:
    thumbnail = hidden_jpeg(f"{location}.thumbnail")
    thumbnail_resource = (
        struct.pack(">IIIIIIHH", 1, 24, 18, 24 * 3, 24 * 3 * 18, len(thumbnail), 24, 1) + thumbnail
    )
    writer = canary(f"{location}.versioninfo").encode("utf-16-be")
    version_info = (
        struct.pack(">IB", 1, 1)
        + struct.pack(">I", len(writer) // 2)
        + writer
        + struct.pack(">I", 0)
        + struct.pack(">I", 1)
    )
    resources = []
    if iptc:
        resources.append(photoshop_resource(0x0404, iptc_iim(f"{location}.iptc")))
    resources += [
        photoshop_resource(0x03ED, struct.pack(">IHHIHH", 72 << 16, 1, 1, 72 << 16, 1, 1)),
        photoshop_resource(0x040C, thumbnail_resource),
        photoshop_resource(0x040B, canary_bytes(f"{location}.url")),
        photoshop_resource(0x040F, icc_profile(f"{location}.icc")),
        photoshop_resource(0x0421, version_info),
        photoshop_resource(0x0422, tiff_bytes([Ifd().ascii(0x010E, canary(f"{location}.exif1"))])),
        photoshop_resource(0x0424, xmp_packet(f"{location}.xmp", thumbnail=False)),
        photoshop_resource(0x0425, hashlib.md5(b"digest", usedforsecurity=False).digest()),
        photoshop_resource(
            0xFFFF,
            canary_bytes(f"{location}.unknownresource"),
            canary_bytes(f"{location}.resourcename"),
        ),
    ]
    return b"Photoshop 3.0\0" + b"".join(resources)


def _s15f16(value: float) -> bytes:
    return struct.pack(">i", round(value * 65536))


def _icc_text(text: str) -> bytes:
    return b"text" + b"\0" * 4 + text.encode() + b"\0"


def _icc_desc(text: str) -> bytes:
    ascii_ = text.encode() + b"\0"
    return (
        b"desc"
        + b"\0" * 4
        + struct.pack(">I", len(ascii_))
        + ascii_
        + b"\0" * 8
        + b"\0" * 3
        + b"\0" * 67
    )


def _icc_xyz(x: float, y: float, z: float) -> bytes:
    return b"XYZ " + b"\0" * 4 + _s15f16(x) + _s15f16(y) + _s15f16(z)


def icc_profile(location: str = "icc", *, gray: bool = False, pad_to: int = 0) -> bytes:
    """Build a valid ICC v2 display profile whose text tags are canaries."""
    c = lambda name: canary(f"{location}.{name}")  # noqa: E731
    curve = b"curv" + b"\0" * 4 + struct.pack(">IH", 1, round(2.2 * 256))
    tags = [
        (b"desc", _icc_desc(c("desc"))),
        (b"cprt", _icc_text(c("cprt"))),
        (b"dmnd", _icc_desc(c("dmnd"))),
        (b"dmdd", _icc_desc(c("dmdd"))),
        (b"wtpt", _icc_xyz(0.9642, 1.0, 0.8249)),
        (b"cnry", _icc_text(c("privatetag"))),
    ]
    if gray:
        tags.append((b"kTRC", curve))
    else:
        tags += [
            (b"rXYZ", _icc_xyz(0.4361, 0.2225, 0.0139)),
            (b"gXYZ", _icc_xyz(0.3851, 0.7169, 0.0971)),
            (b"bXYZ", _icc_xyz(0.1431, 0.0606, 0.7141)),
            (b"rTRC", curve),
            (b"gTRC", curve),
            (b"bTRC", curve),
        ]
    if pad_to:
        filler = (canary_bytes(f"{location}.padding") + b" ") * (pad_to // 40)
        tags.append((b"cnrp", b"text" + b"\0" * 4 + filler + b"\0"))

    table = bytearray(struct.pack(">I", len(tags)))
    body = bytearray()
    offset = 128 + 4 + 12 * len(tags)
    for signature, data in tags:
        padded = data.ljust((len(data) + 3) & ~3, b"\0")
        table += signature + struct.pack(">II", offset + len(body), len(data))
        body += padded
    size = 128 + len(table) + len(body)
    header = struct.pack(">I", size) + b"\0" * 4 + struct.pack(">I", 0x02400000) + b"mntr"
    header += (b"GRAY" if gray else b"RGB ") + b"XYZ " + b"\0" * 12 + b"acsp" + b"\0" * 4
    header += b"\0" * 4 + b"CNRY" + b"\0" * 4 + b"\0" * 8 + b"\0" * 4
    header += _s15f16(0.9642) + _s15f16(1.0) + _s15f16(0.8249) + b"CNRY" + b"\0" * 16 + b"\0" * 28
    assert len(header) == 128
    return bytes(header + table + body)


def jumbf_box(box_type: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + box_type + payload


def jumbf_app11(location: str = "jumbf") -> bytes:
    description = jumbf_box(b"jumd", b"\x6d\x3e\x35\x3d" * 4 + b"\x03" + b"c2pa\0")
    manifest = json.dumps(
        {
            "claim_generator": canary(f"{location}.claimgenerator"),
            "author": canary(f"{location}.author"),
        }
    ).encode()
    content = jumbf_box(b"jumb", description + jumbf_box(b"json", manifest))
    return b"JP" + struct.pack(">HI", 1, 1) + content


# ---------------------------------------------------------------------------------------------
# JPEG assembly
# ---------------------------------------------------------------------------------------------

SOI, EOI, SOS, APP0, COM = 0xD8, 0xD9, 0xDA, 0xE0, 0xFE


def segment(marker: int, payload: bytes) -> bytes:
    assert len(payload) + 2 <= 0xFFFF
    return bytes([0xFF, marker]) + struct.pack(">H", len(payload) + 2) + payload


def app(n: int, payload: bytes) -> bytes:
    return segment(APP0 + n, payload)


def com(text: bytes | str) -> bytes:
    return segment(COM, text.encode() if isinstance(text, str) else text)


def exif_app1(exif: bytes) -> bytes:
    return app(1, exif)


def xmp_app1(packet: bytes) -> bytes:
    return app(1, b"http://ns.adobe.com/xap/1.0/\0" + packet)


def extended_xmp_app1s(location: str = "xmp") -> list[bytes]:
    extension = xmp_packet(f"{location}.extended", thumbnail=False)
    guid = hashlib.md5(extension, usedforsecurity=False).hexdigest().upper()
    main = xmp_app1(xmp_packet(location, extended_guid=guid, thumbnail=False))
    chunk_size = (len(extension) + 1) // 2
    segments = [main]
    for offset in range(0, len(extension), chunk_size):
        chunk = extension[offset : offset + chunk_size]
        header = (
            b"http://ns.adobe.com/xmp/extension/\0"
            + guid.encode()
            + struct.pack(">II", len(extension), offset)
        )
        segments.append(app(1, header + chunk))
    return segments


def icc_app2s(profile: bytes) -> list[bytes]:
    chunk_size = 0xFFFF - 2 - 14
    chunks = [profile[i : i + chunk_size] for i in range(0, len(profile), chunk_size)]
    return [
        app(2, b"ICC_PROFILE\0" + bytes([i + 1, len(chunks)]) + chunk)
        for i, chunk in enumerate(chunks)
    ]


def photoshop_app13(irb: bytes) -> bytes:
    return app(13, irb)


def jfif_app0(location: str = "jfif") -> bytes:
    """Build a JFIF APP0 whose embedded RGB thumbnail pixels spell the canary."""
    pixels = canary_bytes(f"{location}.thumbnail").ljust(8 * 4 * 3, b"\xff")
    return app(
        0, b"JFIF\0" + bytes([1, 2, 1]) + struct.pack(">HH", 72, 72) + bytes([8, 4]) + pixels
    )


def jfxx_app0(location: str = "jfxx") -> bytes:
    return app(0, b"JFXX\0\x10" + hidden_jpeg(f"{location}.thumbnail"))


def jpeg_segments(data: bytes) -> list[tuple[int | str | None, bytes]]:
    """Split a JPEG into (marker, bytes) items; entropy-coded data has marker None."""
    assert data[:2] == b"\xff\xd8"
    items: list[tuple[int | str | None, bytes]] = [(SOI, data[:2])]
    pos = 2
    while pos < len(data):
        assert data[pos] == 0xFF, f"expected a marker at {pos}"
        marker = data[pos + 1]
        if marker == EOI:
            items.append((EOI, data[pos : pos + 2]))
            pos += 2
            break
        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            items.append((marker, data[pos : pos + 2]))
            pos += 2
            continue
        length = struct.unpack(">H", data[pos + 2 : pos + 4])[0]
        end = pos + 2 + length
        items.append((marker, data[pos:end]))
        pos = end
        if marker == SOS:
            start = pos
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
            items.append((None, data[start:pos]))
    if pos < len(data):
        items.append(("trailer", data[pos:]))
    return items


def jpeg_insert(
    data: bytes,
    segments: list[bytes],
    *,
    where: str = "after_app0",
    trailer: bytes = b"",
) -> bytes:
    items = jpeg_segments(data)
    markers = [marker for marker, _ in items]
    if where == "after_app0":
        index = 2 if markers[1] == APP0 else 1
    elif where == "replace_app0":
        assert markers[1] == APP0
        del items[1]
        index = 1
    elif where == "before_sos":
        index = markers.index(SOS)
    elif where == "before_second_sos":
        index = markers.index(SOS, markers.index(SOS) + 1)
    else:
        raise ValueError(where)
    items[index:index] = [(-1, s) for s in segments]
    return b"".join(payload for _, payload in items) + trailer


def base_jpeg(mode: str = "RGB", size: tuple[int, int] = SMALL, **save_kwargs) -> bytes:
    buffer = io.BytesIO()
    base_image(mode, size).save(buffer, "JPEG", quality=90, **save_kwargs)
    return buffer.getvalue()


def mpf_jpeg(primary: bytes, secondary: bytes) -> bytes:
    """Attach ``secondary`` after the primary image's EOI and point an MPF APP2 at it."""

    def build(secondary_offset: int) -> tuple[bytes, int]:
        entries = struct.pack("<IIIHH", 0x20030000, len(primary_with_mpf), 0, 0, 0)
        entries += struct.pack("<IIIHH", 0x00020002, len(secondary), secondary_offset, 0, 0)
        index = Ifd().undefined(0xB000, b"0100").long(0xB001, 2).undefined(0xB002, entries)
        mpf = app(2, b"MPF\0" + tiff_bytes([index]))
        out = jpeg_insert(primary, [mpf])
        header_position = out.index(b"MPF\0") + 4
        return out, header_position

    primary_with_mpf = primary
    primary_with_mpf, header_position = build(0)
    primary_with_mpf, header_position = build(len(primary_with_mpf) - header_position)
    return primary_with_mpf + secondary


# ---------------------------------------------------------------------------------------------
# PNG assembly
# ---------------------------------------------------------------------------------------------


def png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    return (
        struct.pack(">I", len(data))
        + chunk_type
        + data
        + struct.pack(">I", zlib.crc32(chunk_type + data))
    )


def png_text(keyword: bytes, text: bytes) -> bytes:
    return png_chunk(b"tEXt", keyword + b"\0" + text)


def png_ztxt(keyword: bytes, text: bytes) -> bytes:
    return png_chunk(b"zTXt", keyword + b"\0\0" + zlib.compress(text))


def png_itxt(
    keyword: bytes,
    text: bytes,
    *,
    compressed: bool = False,
    lang: bytes = b"",
    translated: bytes = b"",
) -> bytes:
    body = zlib.compress(text) if compressed else text
    return png_chunk(
        b"iTXt",
        keyword
        + b"\0"
        + (b"\1\0" if compressed else b"\0\0")
        + lang
        + b"\0"
        + translated
        + b"\0"
        + body,
    )


def imagemagick_raw_profile(kind: bytes, payload: bytes) -> bytes:
    """ImageMagick's hex "Raw profile type" text format."""
    lines = [payload[i : i + 36].hex().encode() for i in range(0, len(payload), 36)]
    return b"\n" + kind + b"\n" + f"{len(payload):8d}".encode() + b"\n" + b"\n".join(lines) + b"\n"


def png_metadata_chunks(location: str = "png", *, before_idat: bool = True) -> list[bytes]:
    c = lambda name: canary_bytes(f"{location}.{name}")  # noqa: E731
    exif = tiff_bytes([exif_ifd0(f"{location}.exif"), exif_ifd1(f"{location}.exif")])
    if before_idat:
        return [
            png_chunk(
                b"iCCP",
                c("iccp.name")[:79]
                + b"\0\0"
                + zlib.compress(icc_profile(f"{location}.iccp", gray=True)),
            ),
            png_chunk(b"sBIT", b"\x08"),
            png_chunk(b"gAMA", struct.pack(">I", 45455)),
            png_chunk(
                b"cHRM", struct.pack(">8I", 31270, 32900, 64000, 33000, 30000, 60000, 15000, 6000)
            ),
            png_chunk(b"pHYs", struct.pack(">IIB", 2835, 2835, 1)),
            png_chunk(b"tIME", struct.pack(">HBBBBB", 2021, 3, 4, 5, 6, 7)),
            png_chunk(b"eXIf", exif),
            png_chunk(b"sPLT", c("splt.name")[:79] + b"\0\x08" + b"\x80\x80\x80\xff\x00\x01"),
            png_text(b"Title", c("text.title")),
            png_text(b"Author", c("text.author")),
            png_text(b"Description", c("text.description")),
            png_text(b"Copyright", c("text.copyright")),
            png_text(b"Creation Time", b"2021-03-04T05:06:07"),
            png_text(b"Software", c("text.software")),
            png_text(b"Disclaimer", c("text.disclaimer")),
            png_text(b"Warning", c("text.warning")),
            png_text(b"Source", c("text.source")),
            png_text(b"Comment", c("text.comment")),
            png_text(b"comment", c("text.lowercasecomment")),
            png_text(b"PatientName", c("text.customkey")),
            png_text(
                b"Raw profile type exif", imagemagick_raw_profile(b"exif", b"Exif\0\0" + exif)
            ),
            png_text(
                b"Raw profile type iptc",
                imagemagick_raw_profile(b"iptc", iptc_iim(f"{location}.rawiptc")),
            ),
            png_text(
                b"Raw profile type 8bim",
                imagemagick_raw_profile(b"8bim", photoshop_irb(f"{location}.raw8bim", iptc=False)),
            ),
            png_ztxt(
                b"Raw profile type xmp",
                imagemagick_raw_profile(b"xmp", xmp_packet(f"{location}.rawxmp", thumbnail=False)),
            ),
            png_ztxt(b"Comment", c("ztxt.comment")),
            png_ztxt(b"Description", c("ztxt.description")),
            png_itxt(b"XML:com.adobe.xmp", xmp_packet(f"{location}.itxtxmp")),
            png_itxt(
                b"Description",
                c("itxt.description"),
                lang=b"en",
                translated=c("itxt.translatedkeyword"),
            ),
            png_itxt(b"Comment", c("itxt.compressedcomment"), compressed=True),
            png_chunk(b"caNv", c("private.canv")),
            png_chunk(b"vpAg", struct.pack(">IIB", 64, 48, 0) + c("private.vpag")),
            png_chunk(b"oFFs", struct.pack(">iiB", 10, 20, 0)),
            png_chunk(
                b"exIf",
                b"Exif\0\0" + tiff_bytes([Ifd().ascii(0x010E, canary(f"{location}.private.exif"))]),
            ),
            png_chunk(b"zzZz", c("private.zzzz")),
            png_chunk(b"meTa", c("private.meta")),
        ]
    return [
        png_text(b"Comment", c("afteridat.text.comment")),
        png_itxt(b"XML:com.adobe.xmp", xmp_packet(f"{location}.afteridat.xmp", thumbnail=False)),
        png_chunk(b"tIME", struct.pack(">HBBBBB", 2021, 3, 4, 5, 6, 7)),
        png_chunk(b"prVt", c("afteridat.private")),
    ]


def png_rows(img: PIL.Image.Image) -> tuple[int, int, bytes]:
    """Return (bit depth, colour type, filtered scanlines) for an image."""
    array = np.asarray(img)
    if img.mode == "L":
        depth, color_type = 8, 0
    elif img.mode == "I;16":
        depth, color_type = 16, 0
        array = array.astype(">u2")
    elif img.mode == "RGB":
        depth, color_type = 8, 2
    else:
        raise ValueError(img.mode)
    rows = b"".join(b"\0" + array[y].tobytes() for y in range(array.shape[0]))
    return depth, color_type, rows


def png_file(
    img: PIL.Image.Image,
    *,
    before_idat: list[bytes],
    after_idat: list[bytes],
    trailer: bytes = b"",
    extra_after_ihdr: list[bytes] | None = None,
) -> bytes:
    depth, color_type, rows = png_rows(img)
    ihdr = struct.pack(">IIBBBBB", img.width, img.height, depth, color_type, 0, 0, 0)
    out = bytearray(b"\x89PNG\r\n\x1a\n" + png_chunk(b"IHDR", ihdr))
    for chunk in extra_after_ihdr or []:
        out += chunk
    for chunk in before_idat:
        out += chunk
    out += png_chunk(b"IDAT", zlib.compress(rows, 9))
    for chunk in after_idat:
        out += chunk
    out += png_chunk(b"IEND", b"")
    return bytes(out) + trailer


# ---------------------------------------------------------------------------------------------
# TIFF assembly
# ---------------------------------------------------------------------------------------------


def tiff_image_ifd(img: PIL.Image.Image, bo: str) -> Ifd:
    array = np.asarray(img)
    if img.mode == "L":
        bits, photometric, samples = (8,), 1, 1
    elif img.mode == "I;16":
        bits, photometric, samples = (16,), 1, 1
        array = array.astype(bo + "u2")
    elif img.mode == "RGB":
        bits, photometric, samples = (8, 8, 8), 2, 3
    else:
        raise ValueError(img.mode)
    strip = array.tobytes()
    return (
        Ifd()
        .long(0x00FE, 0)
        .long(0x0100, img.width)
        .long(0x0101, img.height)
        .short(0x0102, *bits)
        .short(0x0103, 1)
        .short(0x0106, photometric)
        .blob(0x0111, strip)
        .short(0x0115, samples)
        .long(0x0116, img.height)
        .long(0x0117, len(strip))
        .rational(0x011A, (72, 1))
        .rational(0x011B, (72, 1))
        .short(0x011C, 1)
        .short(0x0128, 2)
    )


def ome_xml(location: str) -> str:
    c = lambda name: canary(f"{location}.{name}")  # noqa: E731
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<OME xmlns="http://www.openmicroscopy.org/Schemas/OME/2016-06" '
        f'Creator="{c("creator")}">'
        f'<Experimenter ID="Experimenter:0" FirstName="{c("experimenter.firstname")}" '
        f'LastName="{c("experimenter.lastname")}" Email="{c("experimenter.email")}@example.com"/>'
        f'<Instrument ID="Instrument:0"><Microscope Manufacturer="{c("microscope")}" '
        f'SerialNumber="{c("microscope.serial")}"/></Instrument>'
        f'<Image ID="Image:0" Name="{c("image.name")}"><AcquisitionDate>2021-03-04T05:06:07'
        f"</AcquisitionDate><Description>{c('image.description')}</Description>"
        '<Pixels ID="Pixels:0" DimensionOrder="XYZCT" Type="uint16" SizeX="1024" SizeY="1024" '
        'SizeZ="1" SizeC="1" SizeT="1"><TiffData/></Pixels></Image></OME>'
    )


def aperio_description(location: str) -> str:
    c = lambda name: canary(f"{location}.{name}")  # noqa: E731
    return (
        "Aperio Image Library v12.0.15\r\n64x48 [0,0 64x48] (256x256) JPEG/RGB Q=70"
        f"|AppMag = 20|StripeWidth = 2040|ScanScope ID = {c('scanscopeid')}"
        f"|Filename = {c('filename')}|Date = 03/04/21|Time = 05:06:07|User = {c('user')}"
        f"|MPP = 0.4990|Rack = 1|Slide = 7|Barcode = {c('barcode')}"
    )


def tiff_metadata(ifd: Ifd, location: str, *, description: str | None = None) -> Ifd:
    c = lambda name: canary(f"{location}.{name}")  # noqa: E731
    gdal_metadata = (
        "<GDALMetadata>\n"
        f'  <Item name="{c("gdalmetadata.item")}">{c("gdalmetadata.value")}</Item>\n'
        '  <Item name="DESCRIPTION" sample="0" role="description">'
        f"{c('gdalmetadata.band')}</Item>\n"
        "</GDALMetadata>\n"
    )
    geo_ascii = canary(f"{location}.geotiff.citation") + "|"
    geo_keys = (
        1,
        1,
        0,
        4,
        1024,
        0,
        1,
        2,
        1025,
        0,
        1,
        1,
        1026,
        34737,
        len(geo_ascii),
        0,
        2048,
        0,
        1,
        4326,
    )
    (
        ifd.ascii(0x010D, c("documentname"))
        .ascii(0x010E, description or c("imagedescription"))
        .ascii(0x010F, c("make"))
        .ascii(0x0110, c("model"))
        .ascii(0x011D, c("pagename"))
        .ascii(0x0131, c("software"))
        .ascii(0x0132, "2021:03:04 05:06:07")
        .ascii(0x013B, c("artist"))
        .ascii(0x013C, c("hostcomputer"))
        .ascii(0x014D, c("inknames"))
        .ascii(0x0151, c("targetprinter"))
        .ascii(0x800D, c("imageid"))
        .ascii(0x8298, c("copyright"))
        .byte(0x02BC, xmp_packet(f"{location}.xmp", thumbnail=False))
        .undefined(0x83BB, iptc_iim(f"{location}.iptc"))
        .undefined(0x8649, photoshop_irb(f"{location}.photoshop", iptc=False))
        .undefined(0x8773, icc_profile(f"{location}.icc", gray=True))
        .double(0x830E, 0.5, 0.5, 0.0)
        .double(0x8482, 0.0, 0.0, 0.0, -71.05, 42.27, 0.0)
        .short(0x87AF, *geo_keys)
        .ascii(0x87B1, geo_ascii)
        .ascii(0xA480, gdal_metadata)
        .utf16(0x9C9B, c("xptitle"))
        .utf16(0x9C9C, c("xpcomment"))
        .ascii(0xFDE8, c("privatetag.65000"))
        .undefined(0xC4A5, b"PrintIM\x000300\x00" + canary_bytes(f"{location}.printim"))
        .sub_ifd(0x8769, exif_ifd0(f"{location}.exif").sub_ifds[0x8769][0])
        .sub_ifd(0x8825, exif_ifd0(f"{location}.exif").sub_ifds[0x8825][0])
        .sub_ifd(
            0x014A,
            tiff_image_ifd(base_image("L", (16, 12)), "<").ascii(
                0x010E, c("subifd.imagedescription")
            ),
        )
    )
    return ifd


def tiff_file(
    img: PIL.Image.Image,
    location: str,
    *,
    bo: str = "<",
    description: str | None = None,
    extra_ifds: bool = True,
) -> bytes:
    ifd0 = tiff_metadata(tiff_image_ifd(img, bo), location, description=description)
    # the SubIFD was built little-endian; rebuild it in the file's byte order
    ifd0.sub_ifd(
        0x014A,
        tiff_image_ifd(base_image("L", (16, 12)), bo).ascii(
            0x010E, canary(f"{location}.subifd.imagedescription")
        ),
    )
    if not extra_ifds:
        # GDAL takes a SubIFD as the only overview, which crashes the COG thumbnail step
        del ifd0.sub_ifds[0x014A]
    ifds = [ifd0]
    if extra_ifds:
        page = (
            tiff_image_ifd(base_image("L", (32, 24)), bo)
            .long(0x00FE, 1)
            .ascii(0x010E, canary(f"{location}.page2.imagedescription"))
        )
        ifds.append(page)
    return tiff_bytes(ifds, bo) + canary_bytes(f"{location}.trailer")


# ---------------------------------------------------------------------------------------------
# other containers
# ---------------------------------------------------------------------------------------------


def bmp_file(location: str = "bmp") -> bytes:
    img = base_image("RGB")
    bgr = np.asarray(img)[::-1, :, ::-1]
    row_size = (img.width * 3 + 3) & ~3
    pixels = b"".join(bgr[y].tobytes().ljust(row_size, b"\0") for y in range(img.height))
    gap = canary_bytes(f"{location}.gap") + b"\0" * 16
    profile = icc_profile(f"{location}.icc")
    dib_size = 124
    pixel_offset = 14 + dib_size + len(gap)
    profile_offset = dib_size + len(gap) + len(pixels)
    dib = struct.pack(
        "<IiiHHIIiiII",
        dib_size,
        img.width,
        img.height,
        1,
        24,
        0,
        len(pixels),
        2835,
        2835,
        0,
        0,
    )
    dib += struct.pack("<IIII", 0x00FF0000, 0x0000FF00, 0x000000FF, 0)
    dib += b"MBED" + b"\0" * 36 + b"\0" * 12 + struct.pack("<I", 0)
    dib += struct.pack("<III", profile_offset, len(profile), 0)
    assert len(dib) == dib_size
    total = pixel_offset + len(pixels) + len(profile)
    header = b"BM" + struct.pack("<IHHI", total, 0, 0, pixel_offset)
    return header + dib + gap + pixels + profile + canary_bytes(f"{location}.trailer")


def webp_file(location: str = "webp", *, trailer: bool = False) -> bytes:
    buffer = io.BytesIO()
    base_image("RGB").save(
        buffer,
        "WEBP",
        exif=full_exif(f"{location}.exif"),
        xmp=xmp_packet(f"{location}.xmp", thumbnail=False),
        icc_profile=icc_profile(f"{location}.icc"),
    )
    data = buffer.getvalue()
    assert data[:4] == b"RIFF"
    assert data[12:16] == b"VP8X"
    vp8x_end = 20 + struct.unpack("<I", data[16:20])[0]
    unknown = canary_bytes(f"{location}.unknownchunk")
    chunk = b"CNRY" + struct.pack("<I", len(unknown)) + unknown.ljust(_pad(len(unknown)), b"\0")
    data = data[:vp8x_end] + chunk + data[vp8x_end:]
    data = data[:4] + struct.pack("<I", len(data) - 8) + data[8:]
    if trailer:
        data += canary_bytes(f"{location}.trailer") + zip_trailer(f"{location}.trailer")
    return data


def avif_file(location: str = "avif") -> bytes:
    buffer = io.BytesIO()
    base_image("RGB").save(
        buffer,
        "AVIF",
        exif=full_exif(f"{location}.exif"),
        xmp=xmp_packet(f"{location}.xmp", thumbnail=False),
        icc_profile=icc_profile(f"{location}.icc"),
    )
    return buffer.getvalue()


def jp2_file(location: str = "jp2", *, trailer: bool = False) -> bytes:
    c = lambda name: canary_bytes(f"{location}.{name}")  # noqa: E731
    img = base_image("RGB")
    buffer = io.BytesIO()
    img.save(buffer, "JPEG2000", no_jp2=True)
    codestream = buffer.getvalue()
    assert codestream[:4] == b"\xff\x4f\xff\x51"
    siz_end = 4 + struct.unpack(">H", codestream[4:6])[0]
    comment = c("codestream.com")
    com_marker = b"\xff\x64" + struct.pack(">HH", 4 + len(comment), 1) + comment
    codestream = codestream[:siz_end] + com_marker + codestream[siz_end:]

    box = jumbf_box
    ihdr = box(b"ihdr", struct.pack(">IIHBBBB", img.height, img.width, 3, 7, 7, 0, 0))
    colr_enum = box(b"colr", b"\x01\x00\x00" + struct.pack(">I", 16))
    colr_icc = box(b"colr", b"\x02\x00\x00" + icc_profile(f"{location}.icc"))
    res = box(b"res ", box(b"resc", struct.pack(">HHHHbb", 2835, 1, 2835, 1, 0, 0)))
    jp2h = box(b"jp2h", ihdr + colr_enum + colr_icc + res)
    xml = box(b"xml ", b"<canary>" + c("xmlbox") + b"</canary>")
    uuid_xmp = box(
        b"uuid",
        bytes.fromhex("BE7ACFCB97A942E89C71999491E3AFAC")
        + xmp_packet(f"{location}.xmp", thumbnail=False),
    )
    uuid_exif = box(
        b"uuid", bytes.fromhex("4A706754696666457869662D3E4A5032") + full_exif(f"{location}.exif")
    )
    uinf = box(
        b"uinf",
        box(b"ulst", struct.pack(">H", 1) + b"\0" * 8) + box(b"url ", b"\0" * 4 + c("url") + b"\0"),
    )
    gml = box(
        b"asoc",
        box(b"lbl ", b"gml.data")
        + box(
            b"asoc",
            box(b"lbl ", b"gml.root-instance") + box(b"xml ", b"<gml>" + c("gml") + b"</gml>"),
        ),
    )
    jp2c = box(b"jp2c", codestream)
    signature = b"\x00\x00\x00\x0cjP  \r\n\x87\n"
    ftyp = box(b"ftyp", b"jp2 " + b"\0" * 4 + b"jp2 ")
    data = signature + ftyp + jp2h + xml + uuid_xmp + uuid_exif + uinf + gml + jp2c
    if trailer:
        data += c("trailer") + zip_trailer(f"{location}.trailer")
    return data


# ---------------------------------------------------------------------------------------------
# cases
# ---------------------------------------------------------------------------------------------


def build_jpeg_exif() -> bytes:
    """Embed every textual, numeric, GPS, maker note and thumbnail EXIF location, unrotated."""
    return jpeg_insert(base_jpeg(), [exif_app1(full_exif())])


def build_jpeg_exif_rotated() -> bytes:
    """Embed big-endian EXIF with Orientation=6, so exif_transpose rewrites the EXIF block."""
    return jpeg_insert(base_jpeg(), [exif_app1(full_exif(orientation=6, bo=">"))])


def build_jpeg_exif_nested() -> bytes:
    """Carry IPTC, Photoshop, XMP and ICC inside EXIF; duplicate and oddly place EXIF."""
    ifd0 = (
        exif_ifd0("exifnested", orientation=1)
        .byte(0x02BC, xmp_packet("exifnested.xmp", thumbnail=False))
        .undefined(0x83BB, iptc_iim("exifnested.iptc"))
        .undefined(0x8649, photoshop_irb("exifnested.photoshop", iptc=False))
        .undefined(0x8773, icc_profile("exifnested.icc"))
    )
    second = exif_bytes(Ifd().ascii(0x010E, canary("exifnested.second.imagedescription")))
    late = exif_bytes(Ifd().ascii(0x013B, canary("exifnested.late.artist")))
    data = jpeg_insert(
        base_jpeg(), [exif_app1(exif_bytes(ifd0, exif_ifd1("exifnested"))), exif_app1(second)]
    )
    return jpeg_insert(
        data, [exif_app1(late), com(canary("exifnested.late.com"))], where="before_sos"
    )


def build_jpeg_xmp() -> bytes:
    """Embed standard XMP with every common namespace, a base64 thumbnail and tiff:Orientation."""
    return jpeg_insert(
        base_jpeg(),
        [exif_app1(orientation_only_exif(6)), xmp_app1(xmp_packet(orientation=6))],
    )


def build_jpeg_xmp_extended() -> bytes:
    """Embed extended XMP split over extension segments, plus a duplicate standard packet."""
    segments = extended_xmp_app1s()
    segments.append(xmp_app1(xmp_packet("xmp.duplicate", thumbnail=False)))
    return jpeg_insert(base_jpeg(), segments)


def build_jpeg_iptc() -> bytes:
    """Embed Photoshop IRBs: IPTC-IIM, thumbnail, XMP, ICC, URL, unknown resources, duplicates."""
    old_style = b"Adobe_Photoshop2.5:" + iptc_iim("iptc.oldstyle")
    return jpeg_insert(
        base_jpeg(),
        [
            photoshop_app13(photoshop_irb()),
            photoshop_app13(photoshop_irb("photoshop.second", iptc=False)),
            app(13, old_style),
            app(13, b"Adobe_CM\0" + canary_bytes("app13.adobecm")),
        ],
    )


def build_jpeg_com() -> bytes:
    """Embed several COM segments: UTF-8, binary, oversized, and one after the tables."""
    binary = b"\0\x01\x02" + canary_bytes("com.binary") + b"\xff\0\x80"
    data = jpeg_insert(
        base_jpeg(),
        [
            com(canary("com.first")),
            com(canary("com.utf8") + " é中\U0001f600"),
            com(binary),
            com((canary_bytes("com.large") + b" ") * 1500),
        ],
    )
    return jpeg_insert(data, [com(canary("com.aftertables"))], where="before_sos")


def build_jpeg_icc() -> bytes:
    """Embed a 130 KB ICC profile spanning three APP2 chunks, with text in desc/cprt/dmnd/dmdd."""
    return jpeg_insert(base_jpeg(), icc_app2s(icc_profile(pad_to=130_000)))


def build_jpeg_jfif_thumbnails() -> bytes:
    """Embed a JFIF APP0 with an RGB thumbnail and a JFXX APP0 with a JPEG thumbnail."""
    data = jpeg_insert(base_jpeg(), [jfif_app0()], where="replace_app0")
    return jpeg_insert(data, [jfxx_app0()])


def build_jpeg_app_segments() -> bytes:
    """Embed every APPn marker with vendor identifiers, including JUMBF/C2PA, Ducky, FlashPix."""
    identifiers = {
        1: b"CANARY_APP1_UNKNOWN\0",
        2: b"FPXR\0",
        3: b"Meta\0",
        4: b"FPXR\0",
        5: b"RMETA\0",
        6: b"EPPIM\0",
        7: b"\0",
        8: b"SPIFF\0",
        9: b"\0",
        10: b"AROT\0",
        12: b"Ducky\0",
        13: b"\0",
        14: b"\0",
        15: b"\0",
    }
    segments = [app(n, ident + canary_bytes(f"app{n}")) for n, ident in identifiers.items()]
    segments.append(app(11, jumbf_app11()))
    return jpeg_insert(base_jpeg(), segments)


def build_jpeg_mpf() -> bytes:
    """Append a second full image after EOI, indexed by an MPF APP2 (gain maps, depth maps)."""
    secondary = jpeg_insert(
        hidden_jpeg("mpf.secondary", (32, 24)),
        [exif_app1(exif_bytes(Ifd().ascii(0x010E, canary("mpf.secondary.imagedescription"))))],
    )
    return mpf_jpeg(jpeg_insert(base_jpeg(), [exif_app1(orientation_only_exif(1))]), secondary)


def build_jpeg_trailer() -> bytes:
    """Append text, a second JPEG, a ZIP archive and a Samsung-style trailer after EOI."""
    trailer = (
        canary_bytes("trailer.text")
        + hidden_jpeg("trailer.jpeg")
        + zip_trailer("trailer")
        + b"SEFT"
        + canary_bytes("trailer.seft")
        + struct.pack("<I", 0)
        + b"SEFT"
    )
    return jpeg_insert(base_jpeg(), [], trailer=trailer)


def build_jpeg_progressive_between_scans() -> bytes:
    """Insert COM and EXIF segments between the scans of a progressive JPEG."""
    return jpeg_insert(
        base_jpeg(progressive=True),
        [
            com(canary("progressive.com")),
            exif_app1(exif_bytes(Ifd().ascii(0x013B, canary("progressive.artist")))),
        ],
        where="before_second_sos",
    )


def build_jpeg_cmyk() -> bytes:
    """Embed ICC, EXIF, XMP and COM in a CMYK JPEG, which is kept as CMYK with an Adobe APP14."""
    return jpeg_insert(
        base_jpeg("CMYK"),
        [
            exif_app1(full_exif("cmyk.exif")),
            xmp_app1(xmp_packet("cmyk.xmp")),
            com(canary("cmyk.com")),
            *icc_app2s(icc_profile("cmyk.icc")),
        ],
    )


def build_jpeg_gray() -> bytes:
    """Embed EXIF, XMP, IPTC, ICC and COM in a grayscale JPEG (non-colour path)."""
    return jpeg_insert(
        base_jpeg("L"),
        [
            exif_app1(full_exif("gray.exif")),
            xmp_app1(xmp_packet("gray.xmp")),
            photoshop_app13(photoshop_irb("gray.photoshop")),
            com(canary("gray.com")),
            *icc_app2s(icc_profile("gray.icc", gray=True)),
        ],
    )


def build_jpeg_gray_cog() -> bytes:
    """Route a large grayscale JPEG through GDAL's JPEG driver into a COG."""
    return jpeg_insert(
        base_jpeg("L", BIG),
        [
            exif_app1(full_exif("graycog.exif")),
            xmp_app1(xmp_packet("graycog.xmp")),
            photoshop_app13(photoshop_irb("graycog.photoshop")),
            com(canary("graycog.com")),
            *icc_app2s(icc_profile("graycog.icc", gray=True)),
        ],
    )


def build_jpeg_everything() -> bytes:
    """Use every standard JPEG location at once, rotated, with a trailer."""
    segments = [
        exif_app1(full_exif("all.exif", orientation=6)),
        xmp_app1(xmp_packet("all.xmp", orientation=6)),
        *extended_xmp_app1s("all.xmpext"),
        photoshop_app13(photoshop_irb("all.photoshop")),
        com(canary("all.com")),
        app(11, jumbf_app11("all.jumbf")),
        app(12, b"Ducky\0" + canary_bytes("all.ducky")),
        *icc_app2s(icc_profile("all.icc")),
        jfxx_app0("all.jfxx"),
    ]
    data = jpeg_insert(base_jpeg(), segments)
    return mpf_jpeg(data, hidden_jpeg("all.mpf", (32, 24))) + canary_bytes("all.trailer")


def build_png_gray8() -> bytes:
    """Embed every text, profile, time and private chunk in an 8-bit grayscale PNG (stays PNG)."""
    return png_file(
        base_image("L"),
        before_idat=png_metadata_chunks("png8"),
        after_idat=png_metadata_chunks("png8", before_idat=False),
        trailer=canary_bytes("png8.trailer") + zip_trailer("png8.trailer"),
    )


def build_png_rgb() -> bytes:
    """Embed every chunk, including a lowercase "comment" key, in an RGB PNG (becomes JPEG)."""
    chunks = png_metadata_chunks("pngrgb")
    chunks[0] = png_chunk(b"iCCP", b"profile\0\0" + zlib.compress(icc_profile("pngrgb.iccp")))
    return png_file(
        base_image("RGB"),
        before_idat=chunks,
        after_idat=png_metadata_chunks("pngrgb", before_idat=False),
        trailer=canary_bytes("pngrgb.trailer"),
    )


def build_png_gray16() -> bytes:
    """Embed every chunk in a small 16-bit grayscale PNG (stays PNG via Pillow's I;16 path)."""
    return png_file(
        base_image("I;16"),
        before_idat=png_metadata_chunks("png16"),
        after_idat=png_metadata_chunks("png16", before_idat=False),
        trailer=canary_bytes("png16.trailer"),
    )


def build_png_gray16_cog() -> bytes:
    """Route a large 16-bit grayscale PNG through GDAL's PNG driver into a COG."""
    return png_file(
        base_image("I;16", BIG),
        before_idat=png_metadata_chunks("png16cog"),
        after_idat=png_metadata_chunks("png16cog", before_idat=False),
        trailer=canary_bytes("png16cog.trailer"),
    )


def build_png_apng() -> bytes:
    """Hide a second frame and inter-frame text chunks in an animated PNG."""
    img = base_image("L")
    hidden = PIL.Image.new("L", SMALL, 200)
    _, _, hidden_rows = png_rows(hidden)
    fctl = struct.pack(">IIIIIHHBB", 0, img.width, img.height, 0, 0, 1, 10, 0, 0)
    fctl2 = struct.pack(">IIIIIHHBB", 1, img.width, img.height, 0, 0, 1, 10, 0, 0)
    return png_file(
        img,
        extra_after_ihdr=[png_chunk(b"acTL", struct.pack(">II", 2, 0))],
        before_idat=[
            png_chunk(b"fcTL", fctl),
            png_text(b"Comment", canary_bytes("apng.text.comment")),
        ],
        after_idat=[
            png_text(b"Description", canary_bytes("apng.betweenframes")),
            png_chunk(b"fcTL", fctl2),
            png_chunk(b"fdAT", struct.pack(">I", 2) + zlib.compress(hidden_rows, 9)),
            png_text(b"Comment", canary_bytes("apng.afterframes")),
        ],
        trailer=canary_bytes("apng.trailer"),
    )


def build_tiff_rgb() -> bytes:
    """Embed every baseline, EXIF, GPS, XMP, IPTC, ICC and GeoTIFF tag in an RGB TIFF."""
    return tiff_file(base_image("RGB"), "tiffrgb")


def build_tiff_gray_bigendian() -> bytes:
    """Embed an Aperio-style description, a second page and a SubIFD in a big-endian TIFF."""
    return tiff_file(
        base_image("L"), "tiffgray", bo=">", description=aperio_description("tiffgray.aperio")
    )


def build_tiff_gray16_cog() -> bytes:
    """Route a large 16-bit TIFF with OME-XML, GeoTIFF and GDAL metadata through GDAL."""
    return tiff_file(
        base_image("I;16", BIG), "tiffcog", description=ome_xml("tiffcog.ome"), extra_ifds=False
    )


def build_webp() -> bytes:
    """Embed EXIF, XMP and ICCP chunks plus an unknown RIFF chunk in a WebP."""
    return webp_file()


def build_webp_trailer() -> bytes:
    """Append data after the RIFF container of a WebP."""
    return webp_file("webptrailer", trailer=True)


def build_avif() -> bytes:
    """Embed EXIF, XMP and ICC items in an AVIF."""
    return avif_file()


def build_bmp() -> bytes:
    """Embed a V5 header ICC profile, a gap before the pixels and a trailer in a BMP."""
    return bmp_file()


def build_jp2() -> bytes:
    """Embed XML, XMP/EXIF UUID, URL, GML and ICC boxes and a codestream comment in a JP2."""
    return jp2_file()


def build_jp2_trailer() -> bytes:
    """Append data after the last box of a JPEG 2000."""
    return jp2_file("jp2trailer", trailer=True)
