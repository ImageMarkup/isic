from django.core.cache import caches
from django.db.models import F
from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse

from isic.core.dsl import metadata_field_lookup
from isic.core.metadata_summaries import (
    compute_field_list,
    compute_field_summary,
    field_list_cache_key,
    field_summary_cache_key,
)
from isic.core.models.image import Image
from isic.core.permissions import get_visible_objects

summary_cache = caches["persistent"]


def _is_staff_view(request: HttpRequest) -> bool:
    return request.user.is_staff and request.GET.get("staff_view") == "1"


def metadata_field_list(request: HttpRequest) -> HttpResponse:
    staff_view = _is_staff_view(request)
    cache_key = field_list_cache_key(staff_view)
    ctx = summary_cache.get(cache_key)
    if ctx is None:
        ctx = compute_field_list(staff_view)
        summary_cache.set(cache_key, ctx, None)

    for field in ctx["fields"]:
        field["url"] = reverse(
            "core/metadata-field-detail",
            args=[field["name"]],
            query={"staff_view": 1} if staff_view else None,
        )
    ctx["staff_view"] = staff_view
    return render(request, "core/metadata_field_list.html", ctx)


def metadata_field_detail(request: HttpRequest, field_name: str) -> HttpResponse:
    staff_view = _is_staff_view(request)
    cache_key = field_summary_cache_key(field_name, staff_view)
    ctx = summary_cache.get(cache_key)
    if ctx is None:
        ctx = compute_field_summary(field_name, staff_view)
        summary_cache.set(cache_key, ctx, None)

    ctx["staff_view"] = staff_view

    example_images = {
        image.isic_id: image
        for image in get_visible_objects(
            request.user,
            "core.view_image",
            Image.objects.filter(isic_id__in=ctx["example_isic_ids"]),
        )
        .select_related("accession")
        .annotate(value=F(metadata_field_lookup(field_name)))
    }
    ctx["example_images"] = [
        example_images[isic_id] for isic_id in ctx["example_isic_ids"] if isic_id in example_images
    ]

    return render(request, "core/metadata_field_detail.html", ctx)
