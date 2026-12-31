from django import template
from django.conf import settings
from django.urls import reverse

from webcaf.auth import is_administration_session
from webcaf.webcaf.utils.navigation import navigation_items_for
from webcaf.webcaf.utils.session import SessionUtil

register = template.Library()

# The name of the service, shown in the header of every page.
SERVICE_NAME = "Assess and manage your council's cyber resilience"


@register.simple_tag(takes_context=True)
def service_name(context) -> str:
    """
    The service name for the header.

    A tag rather than a context processor, so it also works on pages rendered
    without a request, such as the 500 error page.
    """
    if context.get("council_registration"):
        return SERVICE_NAME.replace("'", "’")
    return SERVICE_NAME


def _frontend_user(request):
    """
    The person signed in to the frontend, or None.

    A Django Admin session is not a frontend sign-in. Pages that need no sign-in, such as
    the start page and the error pages, show it the same header as someone signed out.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or is_administration_session(request):
        return None
    return user


@register.simple_tag(takes_context=True)
def signed_in_to_frontend(context) -> bool:
    """Whether the page is being shown to someone signed in to the frontend."""
    return _frontend_user(context.get("request")) is not None


@register.simple_tag(takes_context=True)
def signed_in_identity(context) -> dict[str, str]:
    """
    The signed-in person's name and the organisation they are working in.

    The organisation comes from the active user profile, the same one the rest
    of the application uses, so a person with profiles in several
    organisations sees the one they have selected. Returns an empty dict when
    nobody is signed in to the frontend or the page has no request (the 500
    error page).
    """
    request = context.get("request")
    user = _frontend_user(request)
    if user is None:
        return {}

    profile = SessionUtil.resolve_current_user_profile(request)
    return {
        "name": user.get_full_name().strip() or user.email or user.get_username(),
        "organisation": profile.organisation.name if profile else "",
    }


@register.simple_tag(takes_context=True)
def navigation_items(context) -> list[dict[str, object]]:
    """
    The navigation sections the signed-in person may see, each with its link
    and whether it is the section being shown.
    """
    request = context.get("request")
    if _frontend_user(request) is None:
        return []

    current_view_name = getattr(getattr(request, "resolver_match", None), "view_name", None)
    return [
        {
            "label": item.label,
            "url": reverse(item.url_name),
            "active": item.is_current(current_view_name),
            # GOV.UK Frontend: "page" on the section's own page, "true" on its inner pages.
            "aria_current": "page" if item.is_page(current_view_name) else "true",
        }
        for item in navigation_items_for(SessionUtil.resolve_current_user_profile(request))
    ]


# The footer links, in order: label, named URL, and the setting that must be
# on for the link to show (None: always shown).
FOOTER_LINKS: tuple[tuple[str, str, str | None], ...] = (
    ("Get help", "help", None),
    ("Cookies", "cookies", None),
    ("Accessibility statement", "accessibility", "FOOTER_ACCESSIBILITY_STATEMENT_ENABLED"),
    ("Privacy notice", "privacy", None),
)


@register.simple_tag()
def footer_links() -> list[dict[str, str]]:
    """The footer links to show, leaving out any whose feature flag is off."""
    return [
        {"label": label, "url": reverse(url_name)}
        for label, url_name, flag in FOOTER_LINKS
        if flag is None or getattr(settings, flag, False)
    ]
