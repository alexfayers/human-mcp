import base64
import binascii
import hmac

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

OPEN_PATHS = ("/health",)
BEARER_PATHS = ("/mcp/", "/api/")
BEARER_REFUSAL = "Send the token as a Bearer token."
BASIC_REFUSAL = "Sign in with a blank username and the token as the password."


def wants_bearer(path: str) -> bool:
    return path == "/mcp" or path.startswith(BEARER_PATHS)


def presented(authorization: str, scheme_allowed: str) -> str:
    scheme, _, value = authorization.partition(" ")
    if scheme.lower() != scheme_allowed:
        return ""
    if scheme_allowed == "bearer":
        return value
    try:
        return base64.b64decode(value, validate=True).decode().partition(":")[2]
    except (binascii.Error, UnicodeDecodeError):
        return ""


class TokenAuth:
    """Bearer token for agents on /mcp and /api, Basic password for browsers elsewhere."""

    def __init__(self, app: ASGIApp, token: str) -> None:
        self.app = app
        self.token = token.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["path"] not in OPEN_PATHS:
            headers = dict(scope["headers"])
            bearer = wants_bearer(scope["path"])
            given = presented(
                headers.get(b"authorization", b"").decode("latin-1"),
                "bearer" if bearer else "basic",
            )
            if not hmac.compare_digest(given.encode(), self.token):
                response = PlainTextResponse(
                    BEARER_REFUSAL if bearer else BASIC_REFUSAL,
                    status_code=401,
                    headers={"WWW-Authenticate": "Bearer" if bearer else 'Basic realm="human-mcp"'},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
