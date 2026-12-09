"""Benchmarks for the publishing pipeline."""

from collections.abc import Iterable

from django.contrib.auth.models import User
from django.db import transaction
import pytest

from isic.ingest.models import Accession
from isic.ingest.services.publish import initialize_publish, publish_accession
from isic.ingest.tests.factories import AccessionFactory


@pytest.fixture
def publishable_accession() -> Iterable[Accession]:
    """Create an ingested accession, rolled back along with everything made to hold it."""
    with transaction.atomic():
        # attribution usually comes from the cohort at publish time
        yield AccessionFactory(ingested=True, attribution="")
        transaction.set_rollback(True)


@pytest.mark.parametrize("batch", [100, 1_000])
def test_initialize_publish(benchmark, manifest, rolled_back, batch):
    """Create the publish request(s) for a batch of unpublished accessions."""
    staff = User.objects.get(pk=manifest["users"]["staff"])
    accession_pks = list(
        Accession.objects.filter(cohort_id=manifest["ingest_cohort"])
        .publishable()
        .order_by("pk")
        .values_list("pk", flat=True)[:batch]
    )
    assert accession_pks
    benchmark(
        rolled_back(
            lambda: initialize_publish(
                accessions=Accession.objects.filter(pk__in=accession_pks),
                publisher=staff,
                public=True,
            )
        )
    )


@pytest.mark.parametrize("public", [True, False], ids=["public", "private"])
def test_publish_accession(benchmark, rolled_back, publishable_accession, public):
    """Publish one accession: isic id, image, IPTC embed, and for a public one the unembargo."""
    accession_pk = publishable_accession.pk
    publisher = publishable_accession.creator
    default_attribution = publishable_accession.cohort.default_attribution

    def run():
        accession = Accession.objects.get(pk=accession_pk)
        publish_accession(
            accession=accession,
            public=public,
            publisher=publisher,
            default_attribution=default_attribution,
        )

    benchmark(rolled_back(run))
