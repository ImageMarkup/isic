import logging
from typing import cast

from botocore.config import Config
import sentry_sdk
import sentry_sdk.integrations.celery
import sentry_sdk.integrations.django
import sentry_sdk.integrations.logging
import sentry_sdk.integrations.pure_eval
from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber

from ._sentry_utils import filter_sentry_event, get_sentry_performance_sample_rate
from .base import *

# Import these afterwards, to override
from resonant_settings.production.email import *
from resonant_settings.production.https import *
from resonant_settings.production.s3_storage import *

SECRET_KEY: str = env.str("DJANGO_SECRET_KEY")

# This only needs to be defined in production. Testing will add "testserver". In development
# (specifically when DEBUG is True), "localhost" and "127.0.0.1" will be added.
ALLOWED_HOSTS: list[str] = env.list("DJANGO_ALLOWED_HOSTS", cast=str)

RECAPTCHA_PUBLIC_KEY: str = env.str("DJANGO_RECAPTCHA_PUBLIC_KEY")
RECAPTCHA_PRIVATE_KEY: str = env.str("DJANGO_RECAPTCHA_PRIVATE_KEY")

STORAGES.update(
    {
        "default": {
            "BACKEND": "isic.core.storages.s3.CacheableCloudFrontStorage",
            "OPTIONS": {
                "bucket_name": AWS_STORAGE_BUCKET_NAME,
                "custom_domain": cast("str", env.str("DJANGO_ISIC_STORAGE_CUSTOM_DOMAIN")),
                "cloudfront_key_id": cast("str", env.str("DJANGO_ISIC_STORAGE_CLOUDFRONT_KEY_ID")),
                "cloudfront_key": cast("str", env.str("DJANGO_ISIC_STORAGE_CLOUDFRONT_KEY")),
            },
        },
        "sponsored": {
            "BACKEND": "isic.core.storages.s3.PublicS3Storage",
            "OPTIONS": {
                "bucket_name": cast("str", env.str("DJANGO_ISIC_SPONSORED_BUCKET_NAME")),
            },
        },
    }
)
# Settings for generating Storage URLs:
AWS_S3_OBJECT_PARAMETERS = {"ContentDisposition": "attachment"}
# Settings for internal Storage access:
AWS_S3_FILE_BUFFER_SIZE = 50 * 1024 * 1024  # 50MB
AWS_S3_CLIENT_CONFIG = Config(
    connect_timeout=5,
    read_timeout=10,
    retries={"max_attempts": 5},
    signature_version=AWS_S3_SIGNATURE_VERSION,
)

ISIC_DATACITE_DOI_PREFIX = "10.34970"

ISIC_JS_SENTRY = True

COOKIE_CONSENT_SECURE = True

# sentry_sdk is able to directly use environment variables like "SENTRY_DSN", but prefix them
# with "DJANGO_" to avoid conflicts with other Sentry-using services.
sentry_sdk.init(
    dsn=env.str("DJANGO_SENTRY_DSN", default=None),
    environment=env.str("DJANGO_SENTRY_ENVIRONMENT", default=None),
    release=env.str("DJANGO_SENTRY_RELEASE", default=None),
    integrations=[
        sentry_sdk.integrations.logging.LoggingIntegration(
            level=logging.INFO,
            event_level=logging.WARNING,
        ),
        sentry_sdk.integrations.django.DjangoIntegration(),
        sentry_sdk.integrations.celery.CeleryIntegration(monitor_beat_tasks=True),
        sentry_sdk.integrations.pure_eval.PureEvalIntegration(),
    ],
    # "project_root" defaults to the CWD, but for safety, don't assume that will be set correctly
    project_root=str(BASE_DIR),
    # Send traces for non-exception events too
    attach_stacktrace=True,
    # Submit request User info from Django
    send_default_pii=True,
    # The denylist matches keys exactly, so "secret" in the default list doesn't cover the
    # client_secret that OAuth clients post to the token endpoint.
    event_scrubber=EventScrubber(denylist=[*DEFAULT_DENYLIST, "client_secret"]),
    traces_sampler=get_sentry_performance_sample_rate,
    profiles_sampler=get_sentry_performance_sample_rate,
    before_send=filter_sentry_event,
)

# The elasticsearch transport logs failed connections and node failovers at warning level
# while it transparently retries them. An exhausted retry raises, which is reported on its own.
sentry_sdk.integrations.logging.ignore_logger("elastic_transport.transport")
sentry_sdk.integrations.logging.ignore_logger("elastic_transport.node_pool")
# Django already answers a request for an unknown host (such as the herokuapp.com domain) with 400.
sentry_sdk.integrations.logging.ignore_logger("django.security.DisallowedHost")
