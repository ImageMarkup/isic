import logging
import zipfile

from django.core.files.storage import storages
import pytest

from isic.core.services.snapshot import PREFETCH_THREADS
from isic.core.tasks import generate_archive_snapshot_task


@pytest.mark.django_db(transaction=True)
def test_snapshot_task(public_reviewed_image_factory, private_image, caplog):
    # more images than threads, with a partial last batch
    public_images = [public_reviewed_image_factory()() for _ in range(PREFETCH_THREADS + 1)]

    with caplog.at_level(logging.INFO, logger="isic.core.services.snapshot"):
        generate_archive_snapshot_task()

    assert f"snapshot: {len(public_images)}/{len(public_images)} images" in caplog.text
    assert storages["sponsored"].exists("snapshots/ISIC_images.zip")

    with (
        storages["sponsored"].open("snapshots/ISIC_images.zip", "rb") as f,
        zipfile.ZipFile(f) as z,
    ):
        for public_image in public_images:
            assert f"images/{public_image.isic_id}.jpg" in z.namelist()
        assert f"images/{private_image.isic_id}.jpg" not in z.namelist()

    # clean this up since it's in a predetermined spot and it's useful to sometimes run
    # tests via pytest-repeat.
    storages["sponsored"].delete("snapshots/ISIC_images.zip")
