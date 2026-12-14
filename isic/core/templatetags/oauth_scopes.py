from django import template
from oauth2_provider.scopes import get_scopes_backend

register = template.Library()

# reading looks tamer than changing data
ACTION_TONES = {"read": "badge-info", "write": "badge-warning", "delete": "badge-error"}


@register.filter
def group_scopes(scopes: list[str]) -> list[dict]:
    """Group "resource:action" scopes by resource, in the order they were requested."""
    descriptions = get_scopes_backend().get_all_scopes()
    groups: dict[str, list[dict]] = {}
    for scope in scopes:
        resource, _, action = scope.partition(":")
        groups.setdefault(resource, []).append(
            {
                "action": action,
                "tone": ACTION_TONES.get(action, "badge-ghost"),
                "description": descriptions.get(scope, scope),
            }
        )
    return [{"resource": resource, "scopes": group} for resource, group in groups.items()]
