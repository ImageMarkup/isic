from concurrent.futures import ThreadPoolExecutor
from itertools import batched
import logging
import shutil
import tempfile
import time
import zipfile

from django.core.files import File
from django.db import connection, transaction
from django.db.models import Count, QuerySet, Sum
from django.template.loader import render_to_string

from isic.core.models import Image, SupplementalFile
from isic.core.services import image_metadata_csv
from isic.zip_download.api import get_attributions

logger = logging.getLogger(__name__)

CHUNK_SIZE = 5 * 1024 * 1024  # 5MB
PROGRESS_INTERVAL = 10_000
PREFETCH_THREADS = 8


def _open_blob(image: Image) -> File:
    blob = image.blob.open("rb")
    # S3File downloads lazily on first access; seek so the download happens in this thread
    blob.seek(0)
    return blob


def _log_progress(
    *, images_done: int, total: int, bytes_done: int, total_bytes: int, started: float
) -> None:
    elapsed = time.monotonic() - started
    rate = bytes_done / elapsed if elapsed else 0
    remaining = (total_bytes - bytes_done) / rate if rate else 0
    logger.info(
        "snapshot: %d/%d images, %.2f/%.2f GB, %.1f MB/s, %.0fm elapsed, ~%.0fm remaining",
        images_done,
        total,
        bytes_done / 1e9,
        total_bytes / 1e9,
        rate / 1e6,
        elapsed / 60,
        remaining / 60,
    )


def snapshot_images(
    *, qs: QuerySet[Image], supplemental_files: QuerySet[SupplementalFile] | None = None
) -> tuple[str, str]:
    with transaction.atomic():
        cursor = connection.cursor()
        cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")

        qs = qs.select_related("accession").all()

        with (
            tempfile.NamedTemporaryFile("wb", delete=False) as snapshot_file,
            zipfile.ZipFile(snapshot_file, "w") as bundle,
        ):
            totals = qs.aggregate(count=Count("id"), size=Sum("accession__blob_size"))
            total, total_bytes = totals["count"], totals["size"] or 0
            started = time.monotonic()
            images_done = 0
            bytes_done = 0

            with ThreadPoolExecutor(max_workers=PREFETCH_THREADS) as executor:
                for batch in batched(qs.iterator(), PREFETCH_THREADS, strict=False):
                    for image, blob in zip(batch, executor.map(_open_blob, batch), strict=True):
                        with (
                            blob,
                            bundle.open(
                                f"images/{image.isic_id}.{image.extension}", "w"
                            ) as zip_file,
                        ):
                            shutil.copyfileobj(blob, zip_file, CHUNK_SIZE)
                        images_done += 1
                        bytes_done += image.accession.blob_size
                        if images_done % PROGRESS_INTERVAL == 0:
                            _log_progress(
                                images_done=images_done,
                                total=total,
                                bytes_done=bytes_done,
                                total_bytes=total_bytes,
                                started=started,
                            )

            _log_progress(
                images_done=images_done,
                total=total,
                bytes_done=bytes_done,
                total_bytes=total_bytes,
                started=started,
            )

            # the metadata csv could be large enough that it needs to be written to disk first
            logger.info("snapshot: writing metadata csv")
            with tempfile.NamedTemporaryFile("wb", delete=False) as metadata_file:
                _, csv_rows = image_metadata_csv(qs=qs)
                metadata_file.writelines(csv_rows)
                metadata_file.flush()

                bundle.write(metadata_file.name, "metadata.csv")

            for license_ in (
                qs.values_list("accession__copyright_license", flat=True).order_by().distinct()
            ):
                bundle.writestr(
                    f"licenses/{license_}.txt",
                    render_to_string(f"zip_download/{license_}.txt"),
                )

            attributions = get_attributions(qs.values_list("accession__attribution", flat=True))
            bundle.writestr("attribution.txt", "\n\n".join(attributions))

            supplemental_files = (
                supplemental_files
                if supplemental_files is not None
                else SupplementalFile.objects.none()
            )
            for supplemental_file in supplemental_files.iterator():
                with (
                    supplemental_file.blob.open("rb") as blob,
                    bundle.open(f"supplements/{supplemental_file.filename}", "w") as zip_file,
                ):
                    chunk = blob.read(CHUNK_SIZE)
                    while chunk:
                        zip_file.write(chunk)
                        chunk = blob.read(CHUNK_SIZE)

        return snapshot_file.name, metadata_file.name
