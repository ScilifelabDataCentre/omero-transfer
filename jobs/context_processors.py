from django.conf import settings

from jobs.models import TransferJob


def transfer_nav(request) -> dict:
    """Footer links, and the Transfers tab counts for a logged-in user."""
    context = {
        "omero_site_url": settings.OMERO_SITE_URL,
        "omero_docs_url": settings.OMERO_DOCS_URL,
    }
    user = getattr(request, "user", None)
    if user is not None and user.is_authenticated:
        context["nav_counts"] = TransferJob.objects.filter(owner=user).counts()
    return context
