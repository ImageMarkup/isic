from django.db.models import Q
from django.urls import reverse
import pytest
from pytest_lazy_fixtures import lf

from isic.core.dsl import django_parser, parse_query
from isic.core.metadata_summaries import value_query


@pytest.fixture
def metadata_field_dataset(cohort_factory, image_factory, collection_factory, doi_factory):
    """
    Public and private images spread over two cohorts and two collections.

    Every public image is female and every private image is male, so a leak of private data
    into the public pages shows up as a male value.
    """
    public_cohort = cohort_factory()
    mixed_cohort = cohort_factory()

    public_images = [
        image_factory(public=True, accession__sex="female", accession__zip_upload__cohort=cohort)
        for cohort in [public_cohort, public_cohort, mixed_cohort]
    ]
    private_images = [
        image_factory(public=False, accession__sex="male", accession__zip_upload__cohort=cohort)
        for cohort in [mixed_cohort, mixed_cohort]
    ]
    uncovered_images = [
        image_factory(public=True, accession__sex=None, accession__zip_upload__cohort=public_cohort)
    ]

    public_collection = collection_factory(public=True, pinned=True)
    public_collection.images.add(*public_images)
    private_collection = collection_factory(public=False, pinned=False)
    doi_factory(collection=private_collection)
    private_collection.images.add(*public_images, *private_images)

    return {
        "public_cohort": public_cohort,
        "mixed_cohort": mixed_cohort,
        "public_images": public_images,
        "private_images": private_images,
        "uncovered_images": uncovered_images,
        "public_collection": public_collection,
        "private_collection": private_collection,
    }


@pytest.mark.django_db
@pytest.mark.parametrize("client_", [lf("client"), lf("authenticated_client")])
@pytest.mark.parametrize("query", ["", "?staff_view=1"])
def test_metadata_field_pages_hide_private_data(client_, query, metadata_field_dataset):
    public_images = metadata_field_dataset["public_images"]
    uncovered_images = metadata_field_dataset["uncovered_images"]
    public_image_count = len(public_images) + len(uncovered_images)
    public_isic_ids = {image.isic_id for image in public_images}

    r = client_.get(reverse("core/metadata-field-detail", args=["sex"]) + query)
    assert r.status_code == 200
    assert r.context["staff_view"] is False
    assert r.context["total"] == public_image_count
    assert r.context["present_count"] == len(public_images)
    assert [value["value"] for value in r.context["values"]] == ["female"]
    assert [collection["id"] for collection in r.context["collections"]] == [
        metadata_field_dataset["public_collection"].id
    ]
    assert r.context["collections_total"] == 1
    assert r.context["cohorts"] == []
    assert {image.isic_id for image in r.context["example_images"]} <= public_isic_ids

    r = client_.get(reverse("core/metadata-field-list") + query)
    assert r.status_code == 200
    assert r.context["staff_view"] is False
    assert r.context["total"] == public_image_count


@pytest.mark.django_db
def test_metadata_field_pages_staff_view(staff_client, metadata_field_dataset):
    public_images = metadata_field_dataset["public_images"]
    private_images = metadata_field_dataset["private_images"]
    uncovered_images = metadata_field_dataset["uncovered_images"]
    image_count = len(public_images) + len(private_images) + len(uncovered_images)

    r = staff_client.get(reverse("core/metadata-field-detail", args=["sex"]) + "?staff_view=1")
    assert r.status_code == 200
    assert r.context["staff_view"] is True
    assert r.context["kind"] == "categorical"
    assert r.context["total"] == image_count
    assert r.context["present_count"] == len(public_images) + len(private_images)
    assert r.context["missing_count"] == len(uncovered_images)
    assert {(value["value"], value["n"]) for value in r.context["values"]} == {
        ("female", len(public_images)),
        ("male", len(private_images)),
    }
    assert {allowed["value"] for allowed in r.context["allowed_values"]} == {"female", "male"}
    assert {(collection["id"], collection["n"]) for collection in r.context["collections"]} == {
        (metadata_field_dataset["public_collection"].id, len(public_images)),
        (metadata_field_dataset["private_collection"].id, len(public_images) + len(private_images)),
    }
    assert {(cohort["id"], cohort["n"], cohort["total"]) for cohort in r.context["cohorts"]} == {
        (metadata_field_dataset["public_cohort"].id, 2, 3),
        (metadata_field_dataset["mixed_cohort"].id, 3, 3),
    }
    assert {image.value for image in r.context["example_images"]} == {"female", "male"}

    r = staff_client.get(reverse("core/metadata-field-list") + "?staff_view=1")
    assert r.status_code == 200
    assert r.context["total"] == image_count
    sex_field = next(f for f in r.context["fields"] if f["name"] == "sex")
    assert sex_field["present"] == len(public_images) + len(private_images)
    assert "staff_view=1" in sex_field["url"]


@pytest.mark.parametrize(
    ("field_name", "value", "lookup"),
    [
        ("diagnosis_3", "Benign melanocytic proliferations", "accession__diagnosis_3"),
        ("mel_mitotic_index", "<1/mm^2", "accession__mel_mitotic_index"),
        ("melanocytic", True, "accession__melanocytic"),
        ("fitzpatrick_skin_type", "III", "accession__fitzpatrick_skin_type"),
    ],
)
def test_metadata_value_query_parses(field_name, value, lookup):
    assert parse_query(django_parser, value_query(field_name, value)) == Q(**{lookup: value})
