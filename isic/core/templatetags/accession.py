import json

from django import template
from django.core.serializers.json import DjangoJSONEncoder

from isic.ingest.models.accession import AccessionState

register = template.Library()

_STATE_STYLES: dict[AccessionState, tuple[str, str]] = {
    AccessionState.PROCESSING: ("processing", "bg-neutral/40 animate-pulse"),
    AccessionState.SKIPPED: ("skipped", "bg-base-300"),
    AccessionState.FAILED: ("failed", "bg-error/50"),
    AccessionState.AWAITING_REVIEW: ("awaiting review", "bg-warning"),
    AccessionState.ACCEPTED: ("accepted", "bg-info"),
    AccessionState.REJECTED: ("rejected", "bg-error"),
    AccessionState.PUBLISHED: ("published", "bg-success"),
}


@register.filter
def formatted(value):
    return json.dumps(value, indent=4, sort_keys=True, cls=DjangoJSONEncoder)


@register.filter
def state_label(state: AccessionState) -> str:
    return _STATE_STYLES[state][0]


@register.filter
def state_css(state: AccessionState) -> str:
    return _STATE_STYLES[state][1]
