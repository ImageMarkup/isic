import re

from isic.core.models.image import Image


class MetadataFieldConverter:
    regex = "|".join(re.escape(name) for name in Image.metadata_field_names())

    def to_python(self, value: str) -> str:
        return value

    def to_url(self, value: str) -> str:
        return value
