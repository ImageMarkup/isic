from django.urls import reverse
import pytest


@pytest.mark.django_db
def test_nul_byte_in_url_is_rejected(client, image_factory, lesion_factory):
    image = image_factory(public=True)
    lesion = lesion_factory()

    urls = [
        reverse("api:image_detail", args=[f"{image.isic_id}\x00"]),
        reverse("api:lesion_detail", args=[f"{lesion.id}\x00"]),
        reverse("core/image-detail", args=[f"\x00{image.isic_id}"]),
        reverse("core/image-detail", args=["\x00"]),
        reverse("core/lesion-detail", args=[f"{lesion.id}\x00"]),
        f"{reverse('api:quickfind')}?query=%00",
    ]
    for url in urls:
        assert client.get(url).status_code == 400, url

    assert client.get(reverse("api:image_detail", args=[image.isic_id])).status_code == 200
