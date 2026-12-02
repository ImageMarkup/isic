from collections.abc import Callable
import io
import pathlib
from typing import NamedTuple

from django.core.files.uploadedfile import InMemoryUploadedFile
import pytest

from isic.ingest.models.accession import AccessionStatus
from isic.ingest.services.accession import create_accession
from isic.ingest.services.publish import embed_iptc_metadata
from isic.ingest.tests import adversarial_images
from isic.ingest.tests.metadata_leaks import (
    GDAL_ALLOWED,
    PILLOW_ALLOWED,
    PUBLISHED_JPEG_ALLOWED,
    Leak,
    find_leaks,
)


class Case(NamedTuple):
    filename: str
    build: Callable[[], bytes]
    # routed through the GDAL COG path by mocking Accession.meets_cog_threshold
    cog: bool = False


CASES = {
    "jpeg-exif": Case("exif.jpg", adversarial_images.build_jpeg_exif),
    "jpeg-exif-rotated": Case("exif-rotated.jpg", adversarial_images.build_jpeg_exif_rotated),
    "jpeg-exif-nested": Case("exif-nested.jpg", adversarial_images.build_jpeg_exif_nested),
    "jpeg-xmp": Case("xmp.jpg", adversarial_images.build_jpeg_xmp),
    "jpeg-xmp-extended": Case("xmp-extended.jpg", adversarial_images.build_jpeg_xmp_extended),
    "jpeg-iptc": Case("iptc.jpg", adversarial_images.build_jpeg_iptc),
    "jpeg-com": Case("com.jpg", adversarial_images.build_jpeg_com),
    "jpeg-icc": Case("icc.jpg", adversarial_images.build_jpeg_icc),
    "jpeg-jfif-thumbnails": Case(
        "jfif-thumbnails.jpg", adversarial_images.build_jpeg_jfif_thumbnails
    ),
    "jpeg-app-segments": Case("app-segments.jpg", adversarial_images.build_jpeg_app_segments),
    "jpeg-mpf": Case("mpf.jpg", adversarial_images.build_jpeg_mpf),
    "jpeg-trailer": Case("trailer.jpg", adversarial_images.build_jpeg_trailer),
    "jpeg-progressive-between-scans": Case(
        "progressive-between-scans.jpg", adversarial_images.build_jpeg_progressive_between_scans
    ),
    "jpeg-cmyk": Case("cmyk.jpg", adversarial_images.build_jpeg_cmyk),
    "jpeg-gray": Case("gray.jpg", adversarial_images.build_jpeg_gray),
    "jpeg-gray-cog": Case("gray-cog.jpg", adversarial_images.build_jpeg_gray_cog, cog=True),
    "jpeg-everything": Case("everything.jpg", adversarial_images.build_jpeg_everything),
    "png-gray8": Case("gray8.png", adversarial_images.build_png_gray8),
    "png-rgb": Case("rgb.png", adversarial_images.build_png_rgb),
    "png-gray16": Case("gray16.png", adversarial_images.build_png_gray16),
    "png-gray16-cog": Case("gray16-cog.png", adversarial_images.build_png_gray16_cog, cog=True),
    "png-apng": Case("apng.png", adversarial_images.build_png_apng),
    "tiff-rgb": Case("rgb.tif", adversarial_images.build_tiff_rgb),
    "tiff-gray-bigendian": Case("gray-bigendian.tif", adversarial_images.build_tiff_gray_bigendian),
    "tiff-gray16-cog": Case("gray16-cog.tif", adversarial_images.build_tiff_gray16_cog, cog=True),
    "webp": Case("metadata.webp", adversarial_images.build_webp),
    "webp-trailer": Case("trailer.webp", adversarial_images.build_webp_trailer),
    "avif": Case("metadata.avif", adversarial_images.build_avif),
    "bmp": Case("metadata.bmp", adversarial_images.build_bmp),
    "jp2": Case("metadata.jp2", adversarial_images.build_jp2),
    "jp2-trailer": Case("trailer.jp2", adversarial_images.build_jp2_trailer),
}


@pytest.fixture(params=CASES.values(), ids=list(CASES))
def adversarial_image(request, mocker) -> Case:
    case = request.param
    if case.cog:
        mocker.patch(
            "isic.ingest.services.accession.Accession.meets_cog_threshold", return_value=True
        )
    return case


def _read(field_file) -> bytes:
    with field_file.open("rb") as stream:
        return stream.read()


def _canary_groups(leaks: list[Leak]) -> dict[str, list[Leak]]:
    """Group canaries by location prefix, so 43 XMP fields read as one ``XMP_*`` entry."""
    groups: dict[str, list[Leak]] = {}
    for leak in leaks:
        if leak.kind == "canary":
            prefix = leak.location.removeprefix("CANARY_").rpartition("_")[0]
            groups.setdefault(prefix, []).append(leak)
    return groups


def _canary_summary(leaks: list[Leak]) -> list[str]:
    summary = []
    for prefix, group in _canary_groups(leaks).items():
        if len(group) == 1:
            summary.append(group[0].location.removeprefix("CANARY_"))
        else:
            summary.append(f"{prefix}_* ({len(group)})")
    return summary


def _digest(leaks: dict[str, list[Leak]]) -> str:
    """Name what leaked and into which outputs on one line."""
    outputs_by_summary: dict[str, list[str]] = {}
    for output, output_leaks in leaks.items():
        if not output_leaks:
            continue
        structural = list(
            dict.fromkeys(leak.location for leak in output_leaks if leak.kind != "canary")
        )
        summary = ", ".join(structural[:4])
        if len(structural) > 4:
            summary += f" +{len(structural) - 4} more"
        if canaries := _canary_summary(output_leaks):
            summary += f" [{', '.join(canaries)}]"
        outputs_by_summary.setdefault(summary, []).append(output)
    return "; ".join(
        f"{summary} in {', '.join(outputs)}" for summary, outputs in outputs_by_summary.items()
    )


def _report(leaks: dict[str, list[Leak]]) -> str:
    lines = []
    for output, output_leaks in leaks.items():
        if not output_leaks:
            continue
        lines.append(f"[{output}]")
        for prefix, group in _canary_groups(output_leaks).items():
            if len(group) <= 3:
                lines.extend(f"  {leak}" for leak in group)
                continue
            suffixes = [leak.location.rpartition("_")[2] for leak in group]
            views = sorted({leak.detail for leak in group})
            lines.append(
                f"  canary    CANARY_{prefix}_* x{len(group)} ({', '.join(suffixes[:5])}, ...): "
                f"{'; '.join(views)}"
            )
        lines.extend(f"  {leak}" for leak in output_leaks if leak.kind != "canary")
    return "\n".join(lines)


@pytest.mark.django_db(transaction=True)
def test_accession_strips_all_non_visual_data(adversarial_image, request, user, cohort):
    original = adversarial_image.build()
    accession = create_accession(
        creator=user,
        cohort=cohort,
        original_blob=InMemoryUploadedFile(
            io.BytesIO(original), None, adversarial_image.filename, None, len(original), None
        ),
        original_blob_name=adversarial_image.filename,
        original_blob_size=len(original),
    )
    accession.refresh_from_db()
    assert accession.status == AccessionStatus.SUCCEEDED
    assert accession.is_cog is adversarial_image.cog

    outputs = {"blob": _read(accession.blob), "thumbnail": _read(accession.thumbnail_256)}
    if accession.blob.name.endswith(".jpg"):
        with embed_iptc_metadata(accession.blob, "Test attribution", "CC-0", "ISIC_0000000") as f:
            outputs["published"] = f.read()

    if dump_dir := request.config.getoption("--metadata-leak-dump"):
        dump = pathlib.Path(dump_dir) / request.node.callspec.id
        dump.mkdir(parents=True, exist_ok=True)
        suffixes = {
            "original": pathlib.Path(adversarial_image.filename).suffix,
            "blob": pathlib.Path(accession.blob.name).suffix,
        }
        for name, data in {"original": original, **outputs}.items():
            (dump / f"{name}{suffixes.get(name, '.jpg')}").write_bytes(data)

    allowed = {
        "blob": GDAL_ALLOWED if adversarial_image.cog else PILLOW_ALLOWED,
        "thumbnail": PILLOW_ALLOWED,
        "published": PUBLISHED_JPEG_ALLOWED,
    }
    leaks = {output: find_leaks(data, allowed=allowed[output]) for output, data in outputs.items()}
    if any(leaks.values()):
        pytest.fail(f"{_digest(leaks)}\n{_report(leaks)}", pytrace=False)
