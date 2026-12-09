from minio_storage.policy import Policy

from .base import *

# Import these afterwards, to override
from resonant_settings.development.minio_storage import *

SECRET_KEY = "insecure-secret"
ALLOWED_HOSTS = ["testserver"]

# Kept apart from the database the test suite creates.
DATABASES["default"]["TEST"] = {"NAME": "test_isic_benchmark"}

# Every request should do its full work.
CACHES = {"default": {"BACKEND": "django.core.cache.backends.dummy.DummyCache"}}
CACHALOT_ENABLED = False

# A migration creates the indices, so keep them apart from the development indices.
ISIC_ELASTICSEARCH_IMAGES_INDEX = "benchmark-isic"
ISIC_ELASTICSEARCH_LESIONS_INDEX = "benchmark-isic-lesions"

# The storage the test suite uses, in buckets kept apart from the development and test ones.
MINIO_STORAGE_MEDIA_BUCKET_NAME = "benchmark-storage"
STORAGES["default"] = {"BACKEND": "isic.core.storages.minio.IsicMinioMediaStorage"}
STORAGES["sponsored"] = {
    "BACKEND": "isic.core.storages.minio.IsicMinioMediaStorage",
    "OPTIONS": {
        "bucket_name": "benchmark-sponsored",
        "auto_create_policy": True,
        "policy_type": Policy.read,
        "presign_urls": False,
    },
}
STORAGES["staticfiles"]["BACKEND"] = "django.contrib.staticfiles.storage.StaticFilesStorage"
