from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

TOO_LARGE = "That upload is too large."
MAX_FILES = 20


class BodyTooLarge(Exception):
    pass


class BodyLimit:
    """Refuses request bodies over max_bytes with a 413."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length", b"")
        received = 0
        started = False

        async def limited() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > self.max_bytes:
                raise BodyTooLarge
            return message

        async def tracked(message: Message) -> None:
            nonlocal started
            started = True
            await send(message)

        try:
            if declared.isdigit() and int(declared) > self.max_bytes:
                raise BodyTooLarge
            await self.app(scope, limited, tracked)
        except BodyTooLarge:
            if started:
                raise
            await PlainTextResponse(TOO_LARGE, status_code=413)(scope, receive, send)
