import os
import secrets
import sys

from django.conf import settings
from django.contrib.auth.models import Group, User
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.test.client import Client
from playwright.sync_api import expect
import pytest
from pytest_factoryboy import register

from isic.core.search import (
    IMAGE_INDEX_MAPPINGS,
    LESION_INDEX_MAPPINGS,
    get_elasticsearch_client,
    maybe_create_index,
)
from isic.core.tests.factories import (
    CollectionFactory,
    CollectionShareFactory,
    DoiFactory,
    DraftDoiFactory,
    ImageEmbeddingFactory,
    ImageFactory,
    ImageShareFactory,
    IsicIdFactory,
    SegmentationFactory,
    SegmentationReviewFactory,
)
from isic.engagement.tests.factories import (
    EmailDomainContributorFactory,
    EngagementAccessionFactory,
    EngagementProfileFactory,
)
from isic.ingest.models.accession import AccessionState, AccessionStatus
from isic.ingest.tests.factories import (
    AccessionFactory,
    AccessionReviewFactory,
    BulkMetadataApplicationFactory,
    CohortFactory,
    ContributorFactory,
    LesionFactory,
    MetadataFileFactory,
    MetadataVersionFactory,
    PublishRequestFactory,
    UnstructuredMetadataFactory,
    ZipUploadFactory,
)
from isic.studies.tests.factories import StudyFactory

from .factories import EmailAddressFactory, ProfileFactory, SocialAccountFactory, UserFactory


@pytest.fixture(autouse=True, scope="session")
def _disable_direct_pytest_usage():
    # this is useful for LLMs that can forget how to run tests.
    # also, allow vscode to invoke pytest directly.
    # TEST_RUN_PIPE is set by the test runner so it works when using debugpy or not.
    if "TOX_ENV_NAME" not in os.environ and not os.environ.get("TEST_RUN_PIPE"):
        print(  # noqa: T201
            "Never invoke pytest directly. Use `uv run tox -e test` instead.",
            file=sys.stderr,
        )
        sys.exit(1)


@pytest.fixture(autouse=True)
def _setup_groups(request):
    # TODO: figure out how to avoid this and how to get serialized_rollback working.
    if "django_db_setup" in request.fixturenames:
        for group_name in ["Public", "ISIC Staff"]:
            Group.objects.get_or_create(name=group_name)

        public = Group.objects.get(name="Public")
        public.user_set.set(User.objects.all())


@pytest.fixture
def _search_index():
    es = get_elasticsearch_client()
    maybe_create_index(settings.ISIC_ELASTICSEARCH_IMAGES_INDEX, IMAGE_INDEX_MAPPINGS)
    maybe_create_index(settings.ISIC_ELASTICSEARCH_LESIONS_INDEX, LESION_INDEX_MAPPINGS)
    yield
    es.indices.delete(index=settings.ISIC_ELASTICSEARCH_IMAGES_INDEX)
    es.indices.delete(index=settings.ISIC_ELASTICSEARCH_LESIONS_INDEX)


@pytest.fixture(autouse=True)
def _clear_cache():
    cache.clear()


@pytest.fixture
def authenticated_client(user):
    # Do not use the client fixture, to prevent mutating its state
    client = Client()
    # Do use the user fixture, to allow tests to easily access this user
    client.force_login(user)
    return client


@pytest.fixture
def nonstaff_user(user_factory):
    return user_factory(is_staff=False)


@pytest.fixture
def staff_user(user_factory):
    return user_factory(is_staff=True)


@pytest.fixture
def accessions_by_state(cohort, accession_factory, accession_review_factory, image_factory):
    """One accession in every state, all within a single cohort."""
    return {
        AccessionState.PROCESSING: accession_factory(cohort=cohort),
        AccessionState.SKIPPED: accession_factory(cohort=cohort, status=AccessionStatus.SKIPPED),
        AccessionState.FAILED: accession_factory(cohort=cohort, status=AccessionStatus.FAILED),
        AccessionState.AWAITING_REVIEW: accession_factory(cohort=cohort, ingested=True),
        AccessionState.ACCEPTED: accession_review_factory(
            accession__cohort=cohort, accession__ingested=True, value=True
        ).accession,
        AccessionState.REJECTED: accession_review_factory(
            accession__cohort=cohort, accession__ingested=True, value=False
        ).accession,
        AccessionState.PUBLISHED: image_factory(public=True, accession__cohort=cohort).accession,
    }


@pytest.fixture
def staff_client(staff_user):
    client = Client()
    client.force_login(staff_user)
    return client


_PLAYWRIGHT_TIMEOUT = 30_000

expect.set_options(timeout=_PLAYWRIGHT_TIMEOUT)


def _create_context(new_context, live_server):
    ctx = new_context(base_url=live_server.url)
    ctx.set_default_timeout(_PLAYWRIGHT_TIMEOUT)
    # navigation waits for the load event, which a slow third party request can hold up.
    # analytics has no bearing on any test, so don't depend on it.
    ctx.route("https://www.googletagmanager.com/**", lambda route: route.abort())
    return ctx


@pytest.fixture
def context(new_context, live_server):
    return _create_context(new_context, live_server)


def _authenticated_context(new_context, live_server, user):
    ctx = _create_context(new_context, live_server)
    client = Client()
    client.force_login(user)
    session_cookie = client.cookies["sessionid"]
    ctx.add_cookies(
        [
            {
                "name": "sessionid",
                "value": session_cookie.value,
                "url": live_server.url,
            }
        ]
    )
    return ctx


@pytest.fixture
def authenticated_user(user_factory):
    return user_factory()


@pytest.fixture
def staff_authenticated_user(user_factory):
    return user_factory(is_staff=True)


@pytest.fixture
def authenticated_context(new_context, live_server, authenticated_user):
    return _authenticated_context(new_context, live_server, authenticated_user)


@pytest.fixture
def staff_authenticated_context(new_context, live_server, staff_authenticated_user):
    return _authenticated_context(new_context, live_server, staff_authenticated_user)


@pytest.fixture
def authenticated_page(authenticated_context):
    return authenticated_context.new_page()


@pytest.fixture
def staff_authenticated_page(staff_authenticated_context):
    return staff_authenticated_context.new_page()


@pytest.fixture
def s3ff_random_field_value_factory(s3ff_field_value_factory):
    # this is largely taken from upstream: https://github.com/kitware-resonant/django-s3-file-field/blob/73be92f74f2047d3a8f132c935008ac6234e3d15/s3_file_field/fixtures.py#L16
    # the difference is we need to run it ourselves because we forbid get_alternative_name.
    keys = []

    def f():
        key = default_storage.save(
            f"test_key_{secrets.token_hex(16)}", ContentFile(b"test content")
        )
        keys.append(key)
        with default_storage.open(key) as file_object:
            return s3ff_field_value_factory(file_object)

    yield f

    for key in keys:
        default_storage.delete(key)


@pytest.fixture
def s3ff_random_field_value(s3ff_random_field_value_factory):
    return s3ff_random_field_value_factory()


# To make pytest-factoryboy fixture creation work properly, all factories must be registered at
# this top-level conftest, since the factories have inter-app references.

# Top-level factories
register(EmailAddressFactory)
register(ProfileFactory)
register(SocialAccountFactory)
register(UserFactory)

# ingest factories
register(AccessionFactory)
register(AccessionReviewFactory)
register(BulkMetadataApplicationFactory)
register(CohortFactory)
register(ContributorFactory)
register(LesionFactory)
register(MetadataFileFactory)
register(MetadataVersionFactory)
register(PublishRequestFactory)
register(UnstructuredMetadataFactory)
register(ZipUploadFactory)

# core factories
register(IsicIdFactory)
register(ImageFactory)
register(ImageEmbeddingFactory)
register(CollectionFactory)
register(CollectionShareFactory)
register(DoiFactory)
register(DraftDoiFactory)
register(ImageShareFactory)
register(SegmentationFactory)
register(SegmentationReviewFactory)

# studies factories
register(StudyFactory)

# engagement factories
register(EngagementProfileFactory)
register(EngagementAccessionFactory)
register(EmailDomainContributorFactory)


def pytest_addoption(parser):
    parser.addoption(
        "--metadata-leak-dump",
        metavar="DIR",
        help="Write the original, blob, thumbnail and published files of every adversarial "
        "image in test_accession_strips_metadata into DIR for inspection with exiftool.",
    )
