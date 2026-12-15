from django.http import HttpResponse


def healthz(get_response):
    """Liveness check for Compose and Kubernetes probes.

    Probes use plain HTTP and the pod IP as Host, so ALLOWED_HOSTS, the HTTPS
    redirect and the login would all turn them away; this answers first.
    """

    def middleware(request):
        if request.path_info == "/healthz":
            return HttpResponse("ok", content_type="text/plain")
        return get_response(request)

    return middleware
