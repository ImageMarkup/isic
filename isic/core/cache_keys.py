from enum import StrEnum


class CacheKeyPrefix(StrEnum):
    """Prefixes of cache keys that are invalidated by pattern."""

    IMAGE_FACETS = "image_facets"
    ELASTICSEARCH = "es"

    def key(self, suffix: str) -> str:
        return f"{self}:{suffix}"

    @property
    def pattern(self) -> str:
        return f"{self}:*"
