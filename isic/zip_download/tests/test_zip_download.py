import csv
import io
import json
from typing import Literal
from urllib.parse import ParseResult, parse_qs, urlparse

from django.core.files.storage import storages
from django.urls import reverse
import pytest


@pytest.fixture
def _random_images_with_licenses(image_factory):
    image = image_factory(
        accession__short_diagnosis="melanoma",
        public=True,
    )
    image.accession.copyright_license = "CC-0"
    image.accession.save()

    image = image_factory(
        accession__short_diagnosis="nevus",
        public=True,
    )
    # TODO: factory boy overriding doesn't work for subfields of accession__cohort
    image.accession.copyright_license = "CC-BY"
    image.accession.save()


# We can't rely on the ZIP service to be present during all tests (particularly CI),
# so mock the URL. Make this autouse, but it will only apply to this file.
@pytest.fixture(autouse=True)
def mock_zip_download_service_url(settings) -> None:
    settings.ISIC_ZIP_DOWNLOAD_SERVICE_URL = ParseResult(
        scheme="https",
        netloc="example.com:1234",
        path="",
        params="",
        query="",
        fragment="",
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_random_images_with_licenses")
def test_zip_download_licenses(authenticated_client):
    r = authenticated_client.post(
        reverse("api:zip_download_url"), {"query": ""}, content_type="application/json"
    )
    assert r.status_code == 200, r.json()
    parsed_url = urlparse(r.json())
    token = parse_qs(parsed_url.query)["zsid"]

    r = authenticated_client.get(
        reverse("api:zip_download_listing"),
        data={"token": token[0]},
    )
    assert r.status_code == 200

    output = json.loads(b"".join(r.streaming_content))

    assert any("CC-0" in result["url"] for result in output["files"])
    assert any("CC-BY" in result["url"] for result in output["files"])
    assert not any("CC-BY-NC" in result["url"] for result in output["files"])

    for result in output["files"]:
        if "CC-" in result["zipPath"]:
            r = authenticated_client.get(
                result["url"],
                data={"token": token[0]},
            )
            assert r.status_code == 200


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_random_images_with_licenses")
def test_zip_download_listing(authenticated_client):
    r = authenticated_client.post(
        reverse("api:zip_download_url"),
        {"query": ""},
        content_type="application/json",
    )
    assert r.status_code == 200, r.json()
    parsed_url = urlparse(r.json())
    token = parse_qs(parsed_url.query)["zsid"]

    r = authenticated_client.get(
        reverse("api:zip_download_listing"),
        data={"token": token[0], "limit": 1},
        secure=True,
    )
    output = json.loads(b"".join(r.streaming_content))
    assert r.status_code == 200, output
    # 6 = 2 images + 1 metadata + 1 attribution + 2 licenses
    assert len(output["files"]) == 6
    # the callbacks for the generated files carry the token, so they use the request's scheme
    assert all(
        file["url"].startswith("https://")
        for file in output["files"]
        if file["zipPath"] in ("metadata.csv", "attribution.txt")
    )


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("_random_images_with_licenses")
def test_zip_download_listing_urls(authenticated_client, image_factory, user):
    # create both public and private images to test URL generation
    private_image = image_factory(public=False)
    public_image = image_factory(public=True)
    # give the current user access to the private image so it's included in the zip listing
    private_image.accession.cohort.contributor.owners.add(user)

    r = authenticated_client.post(
        reverse("api:zip_download_url"),
        {"query": ""},
        content_type="application/json",
    )
    assert r.status_code == 200, r.json()
    parsed_url = urlparse(r.json())
    token = parse_qs(parsed_url.query)["zsid"]

    r = authenticated_client.get(
        reverse("api:zip_download_listing"),
        data={"token": token[0]},
    )
    output = json.loads(b"".join(r.streaming_content))
    assert r.status_code == 200, output

    files = output["files"]

    public_file = next(f for f in files if public_image.isic_id in f["zipPath"])
    private_file = next(f for f in files if private_image.isic_id in f["zipPath"])

    expected_public_url = storages["sponsored"].unsigned_url(
        public_image.accession.sponsored_blob.name
    )
    expected_private_url = storages["default"].unsigned_url(private_image.accession.blob.name)

    assert public_file["url"] == expected_public_url
    assert private_file["url"] == expected_private_url


@pytest.mark.django_db(transaction=True)
def test_zip_download_rejects_deactivated_user_token(authenticated_client, user, image_factory):
    private_image = image_factory(public=False)
    private_image.accession.cohort.contributor.owners.add(user)

    r = authenticated_client.post(
        reverse("api:zip_download_url"), {"query": ""}, content_type="application/json"
    )
    assert r.status_code == 200, r.json()
    token = parse_qs(urlparse(r.json()).query)["zsid"][0]

    user.is_active = False
    user.save()

    r = authenticated_client.get(reverse("api:zip_download_listing"), data={"token": token})
    assert r.status_code == 404

    r = authenticated_client.get(reverse("api:zip_download_metadata_file"), data={"token": token})
    assert r.status_code == 404


@pytest.mark.django_db
@pytest.mark.usefixtures("_random_images_with_licenses")
@pytest.mark.parametrize(
    ("endpoint_name", "zip_auth_token"),
    [
        ("api:zip_download_metadata_file", "malformed"),
        ("api:zip_download_metadata_file", "good"),
        ("api:zip_download_metadata_file", "missing"),
        ("api:zip_download_attribution_file", "good"),
        ("api:zip_download_attribution_file", "missing"),
    ],
)
def test_zip_download_authentication(
    endpoint_name, zip_auth_token: Literal["malformed", "good", "missing"], authenticated_client
):
    r = authenticated_client.post(
        reverse("api:zip_download_url"),
        {"query": ""},
        content_type="application/json",
    )
    assert r.status_code == 200, r.json()
    parsed_url = urlparse(r.json())
    token = parse_qs(parsed_url.query)["zsid"]

    if zip_auth_token == "good":
        data = {"token": token[0]}
    elif zip_auth_token == "malformed":
        data = {"token": "malformed"}
    else:
        data = {}

    r = authenticated_client.get(reverse(endpoint_name), data=data)
    if zip_auth_token == "good":
        assert r.status_code == 200, r.content
    else:
        assert r.status_code == 401, r.content


@pytest.mark.django_db
def test_zip_download_metadata_file(authenticated_client, image_factory, user):
    private_image = image_factory(public=False, accession__age=51)
    public_image = image_factory(public=True)
    private_image.accession.cohort.contributor.owners.add(user)

    r = authenticated_client.post(
        reverse("api:zip_download_url"), {"query": ""}, content_type="application/json"
    )
    assert r.status_code == 200, r.json()
    token = parse_qs(urlparse(r.json()).query)["zsid"][0]

    r = authenticated_client.get(reverse("api:zip_download_metadata_file"), data={"token": token})
    assert r.status_code == 200
    rows = list(csv.DictReader(io.StringIO(b"".join(r.streaming_content).decode())))

    assert [row["isic_id"] for row in rows] == sorted([private_image.isic_id, public_image.isic_id])
    assert all(row["age_approx"] == "" for row in rows if row["isic_id"] != private_image.isic_id)
    assert next(row for row in rows if row["isic_id"] == private_image.isic_id) == {
        "isic_id": private_image.isic_id,
        "attribution": private_image.accession.attribution,
        "copyright_license": private_image.accession.copyright_license,
        "age_approx": str(private_image.accession.age_approx),
    }


@pytest.mark.django_db
def test_zip_download_url_rejects_malformed_query(authenticated_client, image_factory):
    image = image_factory(public=True)

    r = authenticated_client.post(
        reverse("api:zip_download_url"),
        {"query": "age_approx:[30 TO 40]"},
        content_type="application/json",
    )
    assert r.status_code == 200, r.json()

    r = authenticated_client.post(
        reverse("api:zip_download_url"),
        {"query": f"isic_id:[{image.isic_id}]"},
        content_type="application/json",
    )
    assert r.status_code == 400, r.json()
    assert "parse" in r.json()["message"].lower()
