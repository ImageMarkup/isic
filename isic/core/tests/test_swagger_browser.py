from django.urls import reverse
from playwright.sync_api import expect
import pytest

SNAPSHOT_URL = "https://isic-archive.s3.us-east-1.amazonaws.com/snapshots/ISIC_images.zip"


@pytest.mark.playwright
def test_snapshot_download_shows_size(page):
    page.route("https://cdn.jsdelivr.net/**", lambda route: route.abort())
    head_requests = []

    def _fulfill_head(route):
        head_requests.append(route.request.method)
        route.fulfill(status=200, headers={"Content-Length": "65498123456"})

    page.route(SNAPSHOT_URL, _fulfill_head)
    page.goto(reverse("docs-swagger"))

    link = page.get_by_role("link", name="Download Data Snapshot")
    expect(link).to_have_text("Download Data Snapshot (61.0 GB)")
    expect(link).to_have_attribute("href", SNAPSHOT_URL)
    assert head_requests == ["HEAD"]

    # the size is only decoration, so the link still works when the HEAD request fails
    page.route(SNAPSHOT_URL, lambda route: route.abort())
    with page.expect_event("requestfailed", lambda request: request.url == SNAPSHOT_URL):
        page.reload()
    expect(link).to_have_text("Download Data Snapshot")
    expect(link).to_have_attribute("href", SNAPSHOT_URL)
