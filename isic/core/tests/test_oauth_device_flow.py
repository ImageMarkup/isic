from urllib.parse import urlencode

from django.urls import reverse
from oauth2_provider.models import get_application_model
import pytest

DEVICE_CODE_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
# the oauth endpoints only accept form encoded bodies, which the test client doesn't send by default
FORM_ENCODED = "application/x-www-form-urlencoded"


@pytest.fixture
def device_code_app(user_factory):
    application_model = get_application_model()
    return application_model.objects.create(
        name="Device Code Application",
        user=user_factory(),
        client_type=application_model.CLIENT_PUBLIC,
        authorization_grant_type=application_model.GRANT_DEVICE_CODE,
    )


@pytest.mark.django_db
def test_oauth_device_flow(client, user, authenticated_client, device_code_app):
    # the device (e.g. isic-cli) starts the flow without any user involvement
    r = client.post(
        reverse("oauth2_provider:device-authorization"),
        urlencode({"client_id": device_code_app.client_id}),
        content_type=FORM_ENCODED,
    )
    assert r.status_code == 200, r.content
    authorization = r.json()
    assert authorization["verification_uri"] == "http://testserver/oauth/device/"
    assert authorization["verification_uri_complete"] == (
        f"http://testserver/oauth/device/?user_code={authorization['user_code']}"
    )

    token_request = {
        "client_id": device_code_app.client_id,
        "device_code": authorization["device_code"],
        "grant_type": DEVICE_CODE_GRANT_TYPE,
    }
    r = client.post(
        reverse("oauth2_provider:token"), urlencode(token_request), content_type=FORM_ENCODED
    )
    assert r.status_code == 400, r.content
    assert r.json()["error"] == "authorization_pending"

    # the user enters the code in a browser and approves the device
    r = authenticated_client.get(authorization["verification_uri_complete"])
    assert r.status_code == 200, r.content
    assert not r.context["form"].is_bound
    assert r.context["form"].initial["user_code"] == authorization["user_code"]
    r = authenticated_client.post(reverse("oauth2_provider:device"), {"user_code": "NOPE"})
    assert r.status_code == 200, r.content
    assert r.context["form"].errors["user_code"] == ["Incorrect user code"]
    r = authenticated_client.post(
        reverse("oauth2_provider:device"), {"user_code": authorization["user_code"]}
    )
    assert r.status_code == 302, r.content
    confirm_url = reverse(
        "oauth2_provider:device-confirm",
        kwargs={
            "client_id": device_code_app.client_id,
            "user_code": authorization["user_code"],
        },
    )
    r = authenticated_client.get(confirm_url)
    assert r.status_code == 200, r.content
    assert r.context["application"] == device_code_app
    assert r.context["scopes_descriptions"] == ["Access to your basic profile information"]
    r = authenticated_client.post(confirm_url, {"action": "accept"})
    assert r.status_code == 302, r.content
    r = authenticated_client.get(r["Location"])
    assert r.status_code == 200, r.content
    assert r.context["object"].status == r.context["object"].AUTHORIZED

    # the device's next poll is issued a token for the approving user with the default scopes
    r = client.post(
        reverse("oauth2_provider:token"), urlencode(token_request), content_type=FORM_ENCODED
    )
    assert r.status_code == 200, r.content
    token = r.json()
    assert token["scope"] == "identity"
    assert token["refresh_token"]

    r = client.get(reverse("api:user_me"), HTTP_AUTHORIZATION=f"Bearer {token['access_token']}")
    assert r.status_code == 200, r.content
    assert r.json()["email"] == user.email
