import ipaddress
import uuid

from .context import reset_context, set_context


def _client_ip(request):
    # Behind Nginx this will be the proxy's address; we handle trusted proxies at deploy time.
    try:
        return str(ipaddress.ip_address(request.META.get("REMOTE_ADDR", "")))
    except ValueError:
        return None


class AuditContextMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request_id = uuid.uuid4()
        token = set_context(
            request_id=request_id,
            ip=_client_ip(request),
            user_agent=request.META.get("HTTP_USER_AGENT", "")[:255],
        )
        try:
            response = self.get_response(request)
        finally:
            # never let one request's details leak into the next
            reset_context(token)
        # also handy for matching logs to complaints
        response["X-Request-ID"] = str(request_id)
        return response
