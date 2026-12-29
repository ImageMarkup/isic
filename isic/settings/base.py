from __future__ import annotations

import datetime as dt
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from celery.schedules import crontab
import django_stubs_ext
from environ import Env

from resonant_settings.allauth import *
from resonant_settings.celery import *
from resonant_settings.django import *
from resonant_settings.django_extensions import *
from resonant_settings.logging import *
from resonant_settings.oauth_toolkit import *
from resonant_settings.rest_framework import *

if TYPE_CHECKING:
    from typing import Any
    from urllib.parse import ParseResult


django_stubs_ext.monkeypatch()

env = Env()

BASE_DIR = Path(__file__).resolve(strict=True).parent.parent.parent

ROOT_URLCONF = "isic.urls"

WSGI_APPLICATION = "isic.wsgi.application"

INSTALLED_APPS = [
    # Install local apps first, to ensure any overridden resources are found first
    "isic.core.apps.CoreConfig",
    "isic.engagement.apps.EngagementConfig",
    "isic.find.apps.FindConfig",
    "isic.ingest.apps.IngestConfig",
    "isic.login.apps.LoginConfig",
    "isic.stats.apps.StatsConfig",
    "isic.studies.apps.StudiesConfig",
    "isic.zip_download.apps.ZipDownloadConfig",
    # Apps with overrides
    "auth_style",
    "resonant_settings.allauth_support",
    # Everything else
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    "cachalot",
    "cookie_consent",
    "corsheaders",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.humanize",
    "django.contrib.messages",
    "django.contrib.postgres",
    "django.contrib.sessions",
    "django.contrib.sitemaps",
    "django.contrib.sites",
    "django.contrib.staticfiles",
    "django_extensions",
    "django_recaptcha",
    "markdownify",
    "oauth2_provider",
    "resonant_utils",
    "rest_framework",
    "s3_file_field",
    "widget_tweaks",
]

MIDDLEWARE = [
    # CorsMiddleware must be added before other response-generating middleware,
    # so it can potentially add CORS headers to those responses too.
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    # WhiteNoiseMiddleware must be directly after SecurityMiddleware
    "whitenoise.middleware.WhiteNoiseMiddleware",
    # GZipMiddleware can be after WhiteNoiseMiddleware, as WhiteNoise performs its own compression
    "django.middleware.gzip.GZipMiddleware",
    "isic.middleware.RejectNulBytesMiddleware",
    # "SentryMiddleware" does nothing for incoming requests, but adds user-based tags
    # to outgoing response objects, so run this after (on responses) "SessionMiddleware"
    # has completed, in case that does anything to the current user.
    "isic.middleware.SentryMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.contrib.sites.middleware.CurrentSiteMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "allauth.account.middleware.AccountMiddleware",
    "isic.middleware.TermsOfUseMiddleware",
]

# Internal datetimes are timezone-aware, so this only affects rendering and form input
TIME_ZONE = "UTC"

DATABASES = {
    "default": {
        **env.db_url("DJANGO_DATABASE_URL", engine="django.db.backends.postgresql"),
        "CONN_MAX_AGE": dt.timedelta(minutes=10).total_seconds(),
    },
}

STORAGES: dict[str, dict[str, Any]] = {
    # Inject the "default" storage in particular run configurations
    "staticfiles": {
        "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage",
    },
}

STATIC_ROOT = BASE_DIR / "staticfiles"
# Django staticfiles auto-creates any intermediate directories, but do so here to prevent warnings.
STATIC_ROOT.mkdir(exist_ok=True)

# Django's docs suggest that STATIC_URL should be a relative path,
# for convenience serving a site on a subpath.
STATIC_URL = "static/"

AUTHENTICATION_BACKENDS += [
    "isic.core.permissions.IsicObjectPermissionsBackend",
]

PASSWORD_HASHERS += [
    # Some very old accounts use this hash
    "django.contrib.auth.hashers.PBKDF2PasswordHasher",
    # PASSWORD_HASHERS are ordered "best" to "worst", appending Girder last means
    # it will be upgraded on login.
    "isic.login.hashers.GirderPasswordHasher",
]

# Make Django and Allauth redirects consistent, but both may be changed.
LOGIN_REDIRECT_URL = "/"
ACCOUNT_LOGOUT_REDIRECT_URL = "/"
ACCOUNT_SIGNUP_FORM_CLASS = "isic.login.forms.CaptchaSignupForm"

SOCIALACCOUNT_PROVIDERS: dict[str, dict[str, Any]] = {}

# The presence of "google" inside SOCIALACCOUNT_PROVIDERS causes the GUI to display
# the sign in with google button. Guard it, so it only shows if it has credentials.
_google_oauth_client_id: str | None = env.str("DJANGO_ISIC_GOOGLE_OAUTH_CLIENT_ID", default=None)
_google_oauth_client_secret: str | None = env.str(
    "DJANGO_ISIC_GOOGLE_OAUTH_CLIENT_SECRET", default=None
)
if _google_oauth_client_id and _google_oauth_client_secret:
    SOCIALACCOUNT_PROVIDERS["google"] = {
        "APPS": [
            {
                "client_id": _google_oauth_client_id,
                "secret": _google_oauth_client_secret,
            }
        ],
        "SCOPE": ["email"],
        "OAUTH_PKCE_ENABLED": True,
        # treat this identical to logging in with this email to ISIC
        "EMAIL_AUTHENTICATION": True,
        # trust google that the user owns this email address
        "VERIFIED_EMAIL": True,
    }

# Automatically connect oauth email addresses to the local account.
SOCIALACCOUNT_EMAIL_AUTHENTICATION_AUTO_CONNECT = True

# Disallowing CORS credentials is all the security necessary.
# The API is safe to call by anyone, as it has no side effects.
# Note: CORS_ALLOW_ALL_ORIGINS (which sets Access-Control-Allow-Origin: *)
# cannot be used with credentials per the CORS spec. Browsers will block any
# request that attempts credentials: 'include' when the response has a wildcard
# origin, preventing CSRF attacks even on @csrf_exempt endpoints.
CORS_ALLOW_ALL_ORIGINS = True

CELERY_BEAT_SCHEDULE = {
    "collect-google-analytics-stats": {
        "task": "isic.stats.tasks.collect_google_analytics_metrics_task",
        "schedule": dt.timedelta(hours=6),
    },
    "sync-elasticsearch-index": {
        "task": "isic.core.tasks.sync_elasticsearch_indices_task",
        "schedule": crontab(minute="0", hour="0"),
    },
    "prune-expired-oauth-tokens": {
        "task": "isic.core.tasks.prune_expired_oauth_tokens_task",
        "schedule": crontab(minute="0", hour="0"),
    },
    "refresh-materialized-view-collection-counts": {
        "task": "isic.core.tasks.refresh_materialized_view_collection_counts_task",
        "schedule": crontab(minute="*/15", hour="*"),
        "options": {
            # to avoid overcomputing, the message should expire 60 seconds after created
            "expires": dt.timedelta(seconds=60).total_seconds(),
        },
    },
    "run-health-checks": {
        "task": "isic.core.tasks.run_health_checks_task",
        "schedule": crontab(minute="0", hour="0"),
    },
    "refresh-metadata-field-summaries": {
        "task": "isic.core.tasks.refresh_metadata_field_summaries_task",
        "schedule": dt.timedelta(hours=6),
    },
}
CELERY_WORKER_MAX_MEMORY_PER_CHILD = 256 * 1024

CACHES = {
    # use django-redis instead of the builtin backend. the builtin redis backend
    # doesn't support deleting keys by prefix, which is important for invalidating
    # specific cache keys. this isn't on the roadmap for django, see
    # https://code.djangoproject.com/ticket/35039#comment:1.
    "default": env.cache_url("DJANGO_CACHE_URL", backend="django_redis.cache.RedisCache"),
    # precomputed values that must outlive redis eviction. entries never expire; scheduled
    # tasks overwrite them. the table is created by a core migration.
    "persistent": {
        "BACKEND": "django.core.cache.backends.db.DatabaseCache",
        "LOCATION": "core_persistent_cache",
        "TIMEOUT": None,
        "OPTIONS": {"MAX_ENTRIES": 10_000},
    },
}
DJANGO_REDIS_SCAN_ITERSIZE = 1_000
CACHALOT_CACHE_ITERATORS = False
# This seems like an essential setting for correctness, see
# https://github.com/noripyt/django-cachalot/issues/266
CACHALOT_FINAL_SQL_CHECK = True

MARKDOWNIFY = {
    "default": {
        # see https://bleach.readthedocs.io/en/latest/clean.html#allowed-tags-tags
        "WHITELIST_TAGS": [
            "a",
            "b",
            "blockquote",
            "em",
            "i",
            "li",
            "ol",
            "p",
            "strong",
            "ul",
            "h1",
            "h2",
            "h3",
        ]
    }
}

OAUTH2_PROVIDER.update(
    {
        # PKCE_REQUIRED is on by default in oauth-toolkit >= 2.0
        "PKCE_REQUIRED": True,
        # Normally, "http" would only be allowed in development, but local developers
        # of the Gallery are allowed to authenticate against the production site
        "ALLOWED_REDIRECT_URI_SCHEMES": ["http", "https"],
        "SCOPES": {
            "identity": "Access to your basic profile information",
            "image:read": "Read access to images",
            "image:write": "Write access to images",
        },
        "DEFAULT_SCOPES": ["identity"],
        # fills the device flow's verification URI in from the request, so no settings module
        # has to carry a full URL for it
        "OAUTH2_BACKEND_CLASS": "isic.auth.OAuthLibCore",
    }
)

REST_FRAMEWORK.update(
    {
        "DEFAULT_AUTHENTICATION_CLASSES": [
            "isic.auth.OAuth2Authentication",
            "rest_framework.authentication.SessionAuthentication",
        ],
        "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
        "DEFAULT_RENDERER_CLASSES": ["isic.renderers.JSONRenderer"],
        # Leave datetimes as they are for the renderer to encode.
        "DATETIME_FORMAT": None,
        "EXCEPTION_HANDLER": "isic.exceptions.exception_handler",
    }
)

# The client_id of the engagement platform's OAuth application.
ISIC_ENGAGEMENT_OAUTH_CLIENT_ID: str | None = env.str(
    "DJANGO_ISIC_ENGAGEMENT_OAUTH_CLIENT_ID", default=None
)

# The client_id of the engagement platform's service OAuth application, which authenticates
# with the client credentials grant. Its tokens have no user, so endpoints meant for the
# platform itself, rather than for one of its users, authorize this application instead.
ISIC_ENGAGEMENT_SERVICE_OAUTH_CLIENT_ID: str | None = env.str(
    "DJANGO_ISIC_ENGAGEMENT_SERVICE_OAUTH_CLIENT_ID", default=None
)

ISIC_ELASTICSEARCH_URL: ParseResult = env.url("DJANGO_ISIC_ELASTICSEARCH_URL")
ISIC_ELASTICSEARCH_IMAGES_INDEX = "isic"
ISIC_ELASTICSEARCH_LESIONS_INDEX = "isic-lesions"
# This is an unfortunate feature flag that lets us disable this feature in testing,
# where having a permanently available ES index which is updated consistently in real
# time is too difficult. We hedge by having tests that verify our counts are correct
# with both methods.
ISIC_USE_ELASTICSEARCH_COUNTS = True
# opensearch logs every single request, which is too verbose
logging.getLogger("elastic_transport").setLevel(logging.WARNING)

ISIC_DATACITE_API_URL: ParseResult | None = env.url("DJANGO_ISIC_DATACITE_API_URL", default=None)
# These are the default styles with their proper names that are used by the
# DataCite GUI. The full list of supported styles is at https://citation.doi.org/.
ISIC_DATACITE_CITATION_STYLES: dict[str, str] = {
    "apa": "APA",
    "harvard-cite-them-right": "Harvard",
    "modern-language-association": "MLA",
    "vancouver": "Vancouver",
    "chicago-fullnote-bibliography": "Chicago",
    "ieee": "IEEE",
}
ISIC_DATACITE_DOI_PREFIX = "10.80222"

ISIC_GOOGLE_API_JSON_KEY: dict | None = env.json("DJANGO_ISIC_GOOGLE_API_JSON_KEY", default=None)
ISIC_GOOGLE_ANALYTICS_PROPERTY_IDS = [
    "377090260",  # ISIC Home
    "360152967",  # ISIC Gallery
    "368050084",  # ISIC Challenge 2020
    "440566058",  # ISIC Challenge 2024
    "360125792",  # ISIC Challenge
    "265191179",  # ISIC API
    "265233311",  # ISDIS
]

ISIC_ZIP_DOWNLOAD_SERVICE_URL: ParseResult | None = env.url(
    "DJANGO_ISIC_ZIP_DOWNLOAD_SERVICE_URL", default=None
)

TEMPLATES[0]["OPTIONS"]["context_processors"] += [
    "isic.core.context_processors.js_sentry",
    "isic.core.context_processors.citation_styles",
]
ISIC_JS_SENTRY = False

COOKIE_CONSENT_LOG_ENABLED = True

ISIC_DATA_EXPLORER_PARQUET_KEY = env.str(
    "DJANGO_ISIC_DATA_EXPLORER_PARQUET_KEY", default="snapshots/ISIC_metadata.parquet"
)
