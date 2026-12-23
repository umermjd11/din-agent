"""Authenticated Streamable HTTP app construction for remote MCP clients."""

import hmac

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class BearerTokenMiddleware:
    """Protect every HTTP route with one deployment-provided bearer token."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode("utf-8")

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        headers = [
            value for name, value in scope.get("headers", []) if name.lower() == b"authorization"
        ]
        authorized = False
        if len(headers) == 1:
            scheme, separator, supplied = headers[0].partition(b" ")
            authorized = (
                bool(separator)
                and scheme.lower() == b"bearer"
                and hmac.compare_digest(supplied, self.token)
            )
        if not authorized:
            response = JSONResponse(
                {"error": "unauthorized"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def create_http_app(
    server: MCPServer,
    token: str,
    host: str,
    allowed_hosts: list[str] | None = None,
    allowed_origins: list[str] | None = None,
) -> ASGIApp:
    """Create stateless Streamable HTTP suitable for replicas behind a load balancer."""
    if not token or token != token.strip() or any(char.isspace() for char in token):
        raise ValueError("DIN_AGENT_BEARER_TOKEN must be set and contain no whitespace")
    if allowed_origins and not allowed_hosts:
        raise ValueError("DIN_AGENT_ALLOWED_HOSTS is required when origins are configured")
    if host not in {"127.0.0.1", "localhost", "::1"} and not allowed_hosts:
        raise ValueError("DIN_AGENT_ALLOWED_HOSTS is required for non-loopback HTTP hosts")

    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        host=host,
        transport_security=(
            TransportSecuritySettings(
                enable_dns_rebinding_protection=True,
                allowed_hosts=allowed_hosts,
                allowed_origins=allowed_origins or [],
            )
            if allowed_hosts
            else None
        ),
    )
    app.add_middleware(BearerTokenMiddleware, token=token)
    return app
