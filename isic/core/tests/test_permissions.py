from django.urls.base import reverse
import pytest
from pytest_lazy_fixtures import lf

from isic.core.tests.factories import DoiFactory, DraftDoiFactory


@pytest.mark.django_db
def test_core_staff_list(client, authenticated_client, staff_client):
    r = client.get(reverse("core/staff-list"))
    assert r.status_code == 302

    r = authenticated_client.get(reverse("core/staff-list"))
    assert r.status_code == 403

    r = staff_client.get(reverse("core/staff-list"))
    assert r.status_code == 200


@pytest.mark.django_db
def test_core_embargoed_dashboard(client, authenticated_client, staff_client):
    r = client.get(reverse("core/embargoed-dashboard"))
    assert r.status_code == 302

    r = authenticated_client.get(reverse("core/embargoed-dashboard"))
    assert r.status_code == 302

    r = staff_client.get(reverse("core/embargoed-dashboard"))
    assert r.status_code == 200


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("client_", "expected_status"),
    [
        (lf("client"), 302),
        (lf("authenticated_client"), 302),
        (lf("staff_client"), 200),
    ],
    ids=["anonymous", "authenticated", "staff"],
)
def test_core_user_detail(user, client_, expected_status):
    r = client_.get(reverse("core/user-detail", args=[user.pk]))
    assert r.status_code == expected_status


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("client_", "visible"),
    [
        (lf("client"), False),
        (lf("authenticated_client"), True),
    ],
)
def test_core_collection_create(client_, visible):
    r = client_.get(reverse("core/collection-create"))
    assert r.status_code == 200 if visible else 403


@pytest.mark.django_db
def test_core_collection_list(client, authenticated_client, staff_client, private_collection):
    url = reverse("core/collection-list", query={"exclude_empty": "0", "magic_filter": "all"})

    r = client.get(url)
    assert list(r.context["page"].object_list) == []

    r = authenticated_client.get(url)
    assert list(r.context["page"].object_list) == []

    r = staff_client.get(url)
    assert list(r.context["page"].object_list) == [private_collection]


@pytest.mark.django_db
def test_core_collection_detail(client, authenticated_client, staff_client, private_collection):
    r = client.get(reverse("core/collection-detail", args=[private_collection.pk]))
    assert r.status_code == 302

    r = authenticated_client.get(reverse("core/collection-detail", args=[private_collection.pk]))
    assert r.status_code == 403

    r = staff_client.get(reverse("core/collection-detail", args=[private_collection.pk]))
    assert r.status_code == 200


@pytest.mark.django_db
def test_core_collection_list_shares(
    user, client, authenticated_client, staff_client, private_collection
):
    url = reverse("core/collection-list", query={"exclude_empty": "0", "magic_filter": "all"})
    private_collection.shares.add(user, through_defaults={"grantor": private_collection.creator})

    r = client.get(url)
    assert list(r.context["page"].object_list) == []

    r = authenticated_client.get(url)
    assert list(r.context["page"].object_list) == [private_collection]

    r = staff_client.get(url)
    assert list(r.context["page"].object_list) == [private_collection]


@pytest.mark.django_db
def test_core_collection_detail_shares(
    user, client, authenticated_client, staff_client, private_collection
):
    private_collection.shares.add(user, through_defaults={"grantor": private_collection.creator})
    r = client.get(reverse("core/collection-detail", args=[private_collection.pk]))
    assert r.status_code == 302

    r = authenticated_client.get(reverse("core/collection-detail", args=[private_collection.pk]))
    assert r.status_code == 200

    r = staff_client.get(reverse("core/collection-detail", args=[private_collection.pk]))
    assert r.status_code == 200


@pytest.mark.django_db
def test_core_collection_detail_filters_contributors(
    client, authenticated_client, staff_client, public_collection, image_factory
):
    image = image_factory(public=True)
    public_collection.images.add(image)
    r = client.get(reverse("core/collection-detail", args=[public_collection.pk]))
    assert r.status_code == 200
    assert list(r.context["contributors"]) == []

    r = authenticated_client.get(reverse("core/collection-detail", args=[public_collection.pk]))
    assert r.status_code == 200
    assert list(r.context["contributors"]) == []

    r = staff_client.get(reverse("core/collection-detail", args=[public_collection.pk]))
    assert r.status_code == 200
    assert list(r.context["contributors"]) == [image.accession.cohort.contributor]


@pytest.mark.django_db
def test_image_list_export_permissions(client, authenticated_client, staff_client):
    r = client.get(reverse("core/image-list-export"))
    assert r.status_code == 302

    r = authenticated_client.get(reverse("core/image-list-export"))
    assert r.status_code == 302

    r = staff_client.get(reverse("core/image-list-export"))
    assert r.status_code == 200


@pytest.mark.django_db
def test_image_list_metadata_download_permissions(client, authenticated_client, staff_client):
    r = client.post(reverse("core/image-list-metadata-download"))
    assert r.status_code == 302
    assert r.url.startswith(reverse("admin:login"))

    r = authenticated_client.post(reverse("core/image-list-metadata-download"))
    assert r.status_code == 302
    assert r.url.startswith(reverse("admin:login"))

    r = staff_client.get(reverse("core/image-list-metadata-download"))
    assert r.status_code == 405

    r = staff_client.post(reverse("core/image-list-metadata-download"))
    assert r.status_code == 302
    assert r.url == reverse("core/image-list-export")


@pytest.mark.django_db
def test_core_doi_detail(client, authenticated_client, staff_client):
    draft_doi = DraftDoiFactory.create()
    published_doi = DoiFactory.create()

    for client_ in [client, authenticated_client, staff_client]:
        for doi in [draft_doi, published_doi]:
            r = client_.get(reverse("core/doi-detail", kwargs={"slug": doi.slug}))
            assert r.status_code == 200
