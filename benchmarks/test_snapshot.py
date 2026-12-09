from django.core.files.storage import storages
import pytest

from benchmarks.conftest import ARCHIVE_SNAPSHOT
from isic.core.tasks import generate_archive_snapshot_task


# each round takes over half a minute, so a few are enough for a stable fastest round
@pytest.mark.benchmark(min_rounds=2)
def test_generate_archive_snapshot(benchmark_with_memory, sponsored_blobs):
    """Zip every public image with its metadata and store the zip, as the scheduled task does."""

    def generate():
        # the storage refuses to overwrite, so each call starts without the last one's zip
        storages["sponsored"].delete(ARCHIVE_SNAPSHOT)
        generate_archive_snapshot_task()

    benchmark_with_memory(generate)
