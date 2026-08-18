"""ServerCallContext builder that tolerates clients omitting the version header."""

from __future__ import annotations

from starlette.requests import Request

from a2a.server.context import ServerCallContext
from a2a.server.routes.common import DefaultServerCallContextBuilder
from a2a.utils.constants import PROTOCOL_VERSION_1_0, VERSION_HEADER

STRICT_TASK_LIFECYCLE_KEY = "strict_task_lifecycle"


class DefaultVersionServerCallContextBuilder(DefaultServerCallContextBuilder):
    """Defaults the ``A2A-Version`` header to ``1.0`` when a client omits it.

    The official SDK client always sends the header, but the minimal request
    defined in ``docs/a2a-minimal-api-contract.zh - 初稿1.2.md`` does not list it. Without
    this default the SDK's version validator interprets a missing header as
    protocol 0.3 and rejects the request.
    """

    def build(self, request: Request) -> ServerCallContext:
        context = super().build(request)
        context.state[STRICT_TASK_LIFECYCLE_KEY] = not request.url.path.startswith(
            "/a2a/rest"
        )
        headers = context.state.setdefault("headers", {})
        if not headers.get(VERSION_HEADER) and not headers.get(
            VERSION_HEADER.lower()
        ):
            headers[VERSION_HEADER] = PROTOCOL_VERSION_1_0
        return context
