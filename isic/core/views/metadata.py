from collections import Counter
from decimal import Decimal
from enum import Enum
import math
from types import UnionType
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from django.db.models import (
    Aggregate,
    Avg,
    Count,
    F,
    FloatField,
    Max,
    Min,
    Q,
    QuerySet,
    StdDev,
)
from django.db.models.functions import Cast, Floor
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from isic_metadata import FIELD_REGISTRY
from isic_metadata.metadata import MetadataRow

from isic.core.dsl import metadata_field_lookup
from isic.core.models.collection import Collection
from isic.core.models.image import Image
from isic.ingest.models.accession import Accession

FieldKind = Literal["numeric", "categorical", "identifier"]


class Median(Aggregate):
    function = "percentile_cont"
    template = "%(function)s(0.5) WITHIN GROUP (ORDER BY %(expressions)s)"
    output_field = FloatField()


def _schema_type(field_name: str) -> Any:
    """Return the type of a field in the isic-metadata schema, without Optional or Annotated."""
    model_field = MetadataRow.model_fields.get(field_name)
    if model_field is None:
        return None

    annotation = model_field.annotation
    while get_origin(annotation) in (Union, UnionType, Annotated):
        annotation = next(arg for arg in get_args(annotation) if arg is not type(None))
    return annotation


def _es_type(field_name: str) -> str | None:
    registry_field = FIELD_REGISTRY.get(field_name)
    if registry_field and registry_field.search:
        return registry_field.search.es_property["type"]

    for computed_field in Accession.computed_fields:
        if field_name in computed_field.es_mappings:
            return computed_field.es_mappings[field_name]["type"]

    return None


def _field_kind(field_name: str) -> FieldKind:
    schema_type = _schema_type(field_name)
    if schema_type is str:
        return "identifier"
    if schema_type in (int, float, Decimal):
        return "numeric"
    if schema_type is not None:
        return "categorical"

    return "numeric" if _es_type(field_name) in ("integer", "float") else "categorical"


def _schema_allowed_values(field_name: str) -> list[str]:
    schema_type = _schema_type(field_name)
    if get_origin(schema_type) is Literal:
        return list(get_args(schema_type))
    if isinstance(schema_type, type) and issubclass(schema_type, Enum):
        return [member.value for member in schema_type]
    return []


def _field_type(field_name: str) -> str | None:
    if field_name in FIELD_REGISTRY:
        return FIELD_REGISTRY[field_name].type

    return next(
        computed_field.type
        for computed_field in Accession.computed_fields
        if field_name in computed_field.output_field_names
    )


def _format_percentage(numerator: int, denominator: int) -> str:
    """Format a share so that only an exact 0 or 100 reads as one."""
    if denominator == 0:
        return "0%"

    formatted = f"{100 * numerator / denominator:.1f}"
    if formatted == "100.0" and numerator != denominator:
        return ">99.9%"
    if formatted == "0.0" and numerator != 0:
        return "<0.1%"
    return f"{formatted}%"


def _histogram_interval(span: float) -> float:
    """Return a round bucket width that splits the span into roughly twenty buckets."""
    raw = max(span / 20, 1e-9)
    magnitude = 10 ** math.floor(math.log10(raw))
    for multiplier in (1, 2, 5, 10):
        if multiplier * magnitude >= raw:
            return multiplier * magnitude
    return 10 * magnitude


def _is_staff_view(request: HttpRequest) -> bool:
    return request.user.is_staff and request.GET.get("staff_view") == "1"


def metadata_field_list(request: HttpRequest) -> HttpResponse:
    staff_view = _is_staff_view(request)
    images = Image.objects.all() if staff_view else Image.objects.public()
    field_names = Image.metadata_field_names()

    image_count = images.count()
    counts = images.aggregate(
        **{name: Count(F(metadata_field_lookup(name))) for name in field_names}
    )

    fields = [
        {
            "name": name,
            "type": _field_type(name),
            "kind": _field_kind(name),
            "present": counts[name],
            "coverage": 100 * counts[name] / image_count if image_count else 0,
            "coverage_display": _format_percentage(counts[name], image_count),
            "url": reverse(
                "core/metadata-field-detail",
                args=[name],
                query={"staff_view": 1} if staff_view else None,
            ),
        }
        for name in field_names
    ]

    return render(
        request,
        "core/metadata_field_list.html",
        {"fields": fields, "total": image_count, "staff_view": staff_view},
    )


def _coverage_by_group(
    images: QuerySet[Image],
    images_with_value: QuerySet[Image],
    group_id: str,
    group_name: str,
) -> tuple[list[dict], int, int]:
    """
    Count images with a value per group, for the ten groups with the most.

    Returns those rows, the number of groups with any image carrying a value, and the number
    of groups with any image at all.
    """
    group_sizes = {
        row[group_id]: row["n"]
        for row in images.values(group_id).annotate(n=Count("id")).order_by()
    }
    rows = list(
        images_with_value.values(group_id, group_name).annotate(n=Count("id")).order_by("-n")
    )
    top_rows = rows[:10]
    for row in top_rows:
        row["id"] = row[group_id]
        row["name"] = row[group_name]
        row["total"] = group_sizes[row[group_id]]
        row["coverage"] = _format_percentage(row["n"], row["total"])
    return top_rows, len(rows), len(group_sizes)


def _numeric_context(
    images_with_value: QuerySet[Image], images_with_value_count: int
) -> tuple[dict, list[dict]]:
    summary = images_with_value.aggregate(
        min=Min("value"),
        max=Max("value"),
        mean=Avg("value"),
        median=Median("value"),
        stddev=StdDev("value"),
    )
    interval = _histogram_interval(float(summary["max"] - summary["min"]))
    buckets = list(
        images_with_value.annotate(
            bucket=Floor(Cast(F("value"), FloatField()) / interval) * interval
        )
        .values("bucket")
        .annotate(n=Count("id"))
        .order_by("bucket")
    )
    peak = max((bucket["n"] for bucket in buckets), default=1)
    for bucket in buckets:
        bucket["end"] = bucket["bucket"] + interval
        bucket["share"] = _format_percentage(bucket["n"], images_with_value_count)
        bucket["width"] = 100 * bucket["n"] / peak
    step = max(len(buckets) // 8, 1)
    example_filters = [
        {"value__gte": bucket["bucket"], "value__lt": bucket["end"]}
        for bucket in buckets[::step][:8]
    ]
    return {"summary": summary, "interval": interval, "buckets": buckets}, example_filters


def _identifier_context(
    images_with_value: QuerySet[Image], images_with_value_count: int
) -> tuple[dict, list[dict]]:
    images_per_id = Counter(
        row["n"] for row in images_with_value.values("value").annotate(n=Count("id")).order_by()
    )
    distinct_count = sum(images_per_id.values())
    sizes = []
    for size in sorted(images_per_id):
        if size >= 10:
            sizes.append({"label": "10+", "n": sum(n for k, n in images_per_id.items() if k >= 10)})
            break
        sizes.append({"label": str(size), "n": images_per_id[size]})
    peak = max((size["n"] for size in sizes), default=1)
    for size in sizes:
        size["share"] = _format_percentage(size["n"], distinct_count)
        size["width"] = 100 * size["n"] / peak
    most_imaged_ids = images_with_value.values("value").annotate(n=Count("id")).order_by("-n")[:8]
    example_filters = [{"value": row["value"]} for row in most_imaged_ids]
    return {
        "distinct_count": distinct_count,
        "images_per_id": images_with_value_count / distinct_count if distinct_count else 0,
        "sizes": sizes,
    }, example_filters


def _categorical_context(
    images_with_value: QuerySet[Image], images_with_value_count: int, field_name: str
) -> tuple[dict, list[dict]]:
    values = list(images_with_value.values("value").annotate(n=Count("id")).order_by("-n")[:50])
    peak = max((value["n"] for value in values), default=1)
    for value in values:
        value["share"] = _format_percentage(value["n"], images_with_value_count)
        value["width"] = 100 * value["n"] / peak
    used_values = {str(value["value"]) for value in values}
    example_filters = [{"value": value["value"]} for value in values[:8]]
    return {
        "values": values,
        "distinct_count": images_with_value.values("value").distinct().count(),
        "allowed_values": [
            {"value": allowed, "used": str(allowed) in used_values}
            for allowed in _schema_allowed_values(field_name)
        ],
    }, example_filters


def metadata_field_detail(request: HttpRequest, field_name: str) -> HttpResponse:
    kind = _field_kind(field_name)
    staff_view = _is_staff_view(request)
    images = Image.objects.all() if staff_view else Image.objects.public()
    collections = Collection.objects.all() if staff_view else Collection.objects.public()
    collections = collections.filter(Q(pinned=True) | Q(doi__isnull=False))

    images_with_value = images.annotate(value=F(metadata_field_lookup(field_name))).filter(
        value__isnull=False
    )
    image_count = images.count()
    images_with_value_count = images_with_value.count()

    collection_rows, collections_with_value_count, collection_count = _coverage_by_group(
        images.filter(collections__in=collections),
        images_with_value.filter(collections__in=collections),
        "collections__id",
        "collections__name",
    )

    cohort_rows: list[dict] = []
    if staff_view:
        cohort_rows, _, _ = _coverage_by_group(
            images, images_with_value, "accession__cohort_id", "accession__cohort__name"
        )

    ctx = {
        "field_name": field_name,
        "kind": kind,
        "staff_view": staff_view,
        "cohorts": cohort_rows,
        "field_type": _field_type(field_name),
        "total": image_count,
        "present_count": images_with_value_count,
        "missing_count": image_count - images_with_value_count,
        "coverage": _format_percentage(images_with_value_count, image_count),
        "collections": collection_rows,
        "collections_present": collections_with_value_count,
        "collections_total": collection_count,
    }

    if kind == "numeric":
        extra, example_filters = _numeric_context(images_with_value, images_with_value_count)
    elif kind == "identifier":
        extra, example_filters = _identifier_context(images_with_value, images_with_value_count)
    else:
        extra, example_filters = _categorical_context(
            images_with_value, images_with_value_count, field_name
        )
    ctx.update(extra)

    ctx["example_images"] = [
        images_with_value.select_related("accession")
        .filter(**example_filter)
        .order_by("pk")
        .first()
        for example_filter in example_filters
    ]

    return render(request, "core/metadata_field_detail.html", ctx)
