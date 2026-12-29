from django.urls import path, register_converter
from django.views.generic.base import TemplateView

from isic.core.converters import MetadataFieldConverter
from isic.core.views.collections import (
    collection_create,
    collection_create_doi,
    collection_detail,
    collection_download_metadata,
    collection_edit,
    collection_list,
)
from isic.core.views.data_explorer import data_explorer
from isic.core.views.doi import doi_detail, draft_doi_edit
from isic.core.views.embargoed import embargoed_dashboard
from isic.core.views.images import (
    image_browser,
    image_detail,
    staff_image_list_export,
    staff_image_list_metadata_download,
    staff_image_pins,
)
from isic.core.views.lesion import lesion_detail
from isic.core.views.metadata import metadata_field_detail, metadata_field_list
from isic.core.views.staff_tools import staff_tools
from isic.core.views.terms_of_use import terms_of_use
from isic.core.views.users import staff_list, user_detail

register_converter(MetadataFieldConverter, "metadata_field")

urlpatterns = [
    path(
        "robots.txt",
        TemplateView.as_view(template_name="core/robots.txt", content_type="text/plain"),
    ),
    path("terms-of-use/", terms_of_use, name="core/terms-of-use"),
    path("staff/", staff_tools, name="core/staff-tools"),
    path("staff/users/", staff_list, name="core/staff-list"),
    path("data-explorer/", data_explorer, name="core/data-explorer"),
    path("metadata/", metadata_field_list, name="core/metadata-field-list"),
    path(
        "metadata/<metadata_field:field_name>/",
        metadata_field_detail,
        name="core/metadata-field-detail",
    ),
    path("staff/embargoed-dashboard/", embargoed_dashboard, name="core/embargoed-dashboard"),
    path(
        "images/",
        image_browser,
        name="core/image-browser",
    ),
    path(
        "collections/",
        collection_list,
        name="core/collection-list",
    ),
    path(
        "collections/<int:pk>/",
        collection_detail,
        name="core/collection-detail",
    ),
    path(
        "collections/create/",
        collection_create,
        name="core/collection-create",
    ),
    path(
        "collections/edit/<int:pk>/",
        collection_edit,
        name="core/collection-edit",
    ),
    path(
        "collections/<int:pk>/create-doi/",
        collection_create_doi,
        name="core/collection-create-doi",
    ),
    path(
        "collections/<int:pk>/metadata/",
        collection_download_metadata,
        name="core/collection-download-metadata",
    ),
    path(
        "images/<str:image_identifier>/",
        image_detail,
        name="core/image-detail",
    ),
    path(
        "lesions/<str:identifier>/",
        lesion_detail,
        name="core/lesion-detail",
    ),
    path(
        "users/<int:pk>/",
        user_detail,
        name="core/user-detail",
    ),
    path("staff/image-list/", staff_image_list_export, name="core/image-list-export"),
    path("staff/image-pins/", staff_image_pins, name="core/image-pins"),
    path(
        "staff/image-list/metadata-download/",
        staff_image_list_metadata_download,
        name="core/image-list-metadata-download",
    ),
    path("doi/<slug:slug>/", doi_detail, name="core/doi-detail"),
    path("doi/<slug:slug>/edit/", draft_doi_edit, name="core/draft-doi-edit"),
]
