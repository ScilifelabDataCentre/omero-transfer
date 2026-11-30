from django.http import HttpRequest, HttpResponse


def healthz(request: HttpRequest) -> HttpResponse:
    """Liveness check for Compose and Kubernetes probes."""
    return HttpResponse("ok", content_type="text/plain")
