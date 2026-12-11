from jobs.models import TransferJob


def transfer_nav(request) -> dict:
    """Counts for the Transfers tab: ongoing jobs, and those waiting for the user."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    return {"nav_counts": TransferJob.objects.filter(owner=user).counts()}
