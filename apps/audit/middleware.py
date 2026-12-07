from .services import reset_current_request, set_current_request


class AuditContextMiddleware:
    """Expose the current request to ``record_event`` for actor, IP and agent.

    DRF copies the authenticated user back onto the Django request, so the
    actor is available by the time a view or service records an event.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = set_current_request(request)
        try:
            return self.get_response(request)
        finally:
            reset_current_request(token)
