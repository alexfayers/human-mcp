import math
import os
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import asynccontextmanager, nullcontext
from typing import Literal
from urllib.parse import urlsplit

import anyio
from pydantic import BaseModel, TypeAdapter, ValidationError
from sse_starlette import EventSourceResponse, ServerSentEvent
from starlette.applications import Starlette
from starlette.datastructures import FormData, UploadFile
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

from human_mcp.config import AGENT_TASK_PATH, LOCAL_HOSTS, MAX_AGENT_WAIT_SECONDS
from human_mcp.inbox.auth import TokenAuth
from human_mcp.inbox.github import PrWatcher
from human_mcp.inbox.headers import SecurityHeaders
from human_mcp.inbox.limits import MAX_FILES, BodyLimit
from human_mcp.inbox.view import FIELD_PREFIX, SECRETS, masked, render
from human_mcp.models import (
    Alert,
    Answer,
    CapabilityName,
    DeclineKind,
    File,
    FormField,
    RequiredItems,
    answers_model,
    comment_field,
)
from human_mcp.report import wake
from human_mcp.store.files import Upload
from human_mcp.store.store import Store
from human_mcp.version import API_VERSION, VERSION, VERSION_PATH

UPDATE_SECONDS = 1
PING_SECONDS = 15
CAPABILITY_NAME = TypeAdapter(CapabilityName)
REQUIRED_ITEMS = TypeAdapter(RequiredItems)

Endpoint = Callable[[Request], Awaitable[Response]]
Write = Callable[[Request], Awaitable[Response | None]]
Pause = Callable[[], Awaitable[None]]
Notify = Callable[[Alert], None]


class DevStaticFiles(StaticFiles):
    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        response.headers["Cache-Control"] = "no-cache"
        return response


class Reply(BaseModel):
    action: Literal["done", "ask"] | DeclineKind
    text: str = ""
    question: str = ""
    secrets: Literal["mask", "send"] | None = None


def from_this_site(
    request: Request, hosts: list[str], origins: Sequence[str], token_required: bool = False
) -> bool:
    if fetch_site := request.headers.get("sec-fetch-site"):
        return fetch_site in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is None:
        return True
    if not token_required:
        address = urlsplit(origin)
        return address.hostname in hosts and address.port == request.url.port
    return origin in [*origins, f"{request.url.scheme}://{request.headers.get('host')}"]


def same_site_only(
    endpoint: Endpoint, hosts: list[str], origins: Sequence[str], token_required: bool = False
) -> Endpoint:
    async def checked(request: Request) -> Response:
        if not from_this_site(request, hosts, origins, token_required):
            return PlainTextResponse("Answer tasks from the inbox page.", status_code=403)
        return await endpoint(request)

    return checked


async def health(request: Request) -> Response:
    return PlainTextResponse("ok")


def uploads(form: FormData, key: str = "files", field_name: str | None = None) -> list[Upload]:
    return [
        Upload(upload.filename, upload.file.read(), field_name)
        for upload in form.getlist(key)
        if isinstance(upload, UploadFile) and upload.filename
    ]


def answers(
    fields: list[FormField], form: FormData, comments: FormField | None, text: str
) -> tuple[dict[str, Answer], list[Upload]]:
    given: dict[str, str | list[str]] = {}
    files: list[Upload] = []
    for question in fields:
        key = FIELD_PREFIX + question.name
        value: str | list[str]
        if question is comments:
            value = text.strip()
        elif isinstance(question, File):
            chosen = uploads(form, key, question.name)
            files += chosen
            value = [upload.name for upload in chosen]
        else:
            value = str(form.get(key, "")).strip()
        if value:
            given[question.name] = value
    try:
        values = answers_model(fields).model_validate(given).model_dump(exclude_none=True)
    except ValidationError as error:
        raise HTTPException(400, unanswered(error, fields)) from error
    return values, files


def unanswered(error: ValidationError, fields: list[FormField]) -> str:
    problem = error.errors()[0]
    label = next(question.label for question in fields if question.name == problem["loc"][0])
    return f"{label} needs {'an' if problem['type'] == 'missing' else 'a valid'} answer."


def written(text: str) -> str:
    if not text.strip():
        raise HTTPException(400, "Write an answer first.")
    return text


def wait_seconds(request: Request) -> float:
    try:
        seconds = float(request.query_params.get("wait", 0))
        if not math.isfinite(seconds):
            raise ValueError(seconds)
    except ValueError as error:
        raise HTTPException(400, "wait must be a number of seconds") from error
    return min(max(seconds, 0), MAX_AGENT_WAIT_SECONDS)


async def updates(render_inbox: Callable[[], str], pause: Pause) -> AsyncIterator[str]:
    shown = None
    while True:
        if (inbox := render_inbox()) != shown:
            shown = inbox
            yield inbox
        await pause()


def create_app(
    store: Store,
    hosts: list[str] = LOCAL_HOSTS,
    notify: Notify | None = None,
    batch_seconds: Callable[[], float] = lambda: 0,
    watcher: PrWatcher | None = None,
    retry_seconds: float = 5,
    mcp: Starlette | None = None,
    token: str | None = None,
    origins: Sequence[str] = (),
    max_upload_bytes: int = 25 * 1024 * 1024,
    dev: bool = False,
) -> Starlette:
    chat_opened = False

    def render_inbox(template: str = "inbox.html") -> str:
        return render(
            template,
            tasks=store.inbox(),
            capabilities=store.capabilities(),
            github_problem=watcher and watcher.problem,
            chat_opened=chat_opened,
        )

    def write(endpoint: Write) -> Endpoint:
        async def rerendered(request: Request) -> Response:
            return await endpoint(request) or HTMLResponse(render_inbox())

        return same_site_only(rerendered, hosts, origins, token is not None)

    async def page(request: Request) -> Response:
        return HTMLResponse(render_inbox("page.html"))

    async def events(request: Request) -> Response:
        changes = updates(render_inbox, lambda: anyio.sleep(UPDATE_SECONDS))
        stream = (ServerSentEvent(inbox, event="inbox") async for inbox in changes)
        return EventSourceResponse(stream, ping=PING_SECONDS, headers={"X-Accel-Buffering": "no"})

    async def act(request: Request) -> Response | None:
        task_id = request.path_params["task_id"]
        form = await request.form(max_files=MAX_FILES)
        try:
            reply = Reply.model_validate(dict(form))
        except ValidationError as error:
            raise HTTPException(400, "Unknown action.") from error
        if reply.action == "ask":
            reply.text = reply.question
        if reply.secrets is None and SECRETS.search(reply.text):
            warning = render("secrets.html", task_id=task_id, reply=reply)
            box = "chat-secrets" if reply.action == "ask" else "secrets"
            retarget = {"HX-Retarget": f"#{box}-{task_id}", "HX-Reswap": "innerHTML"}
            return HTMLResponse(warning, headers=retarget)
        text = masked(reply.text) if reply.secrets == "mask" else reply.text
        match reply.action:
            case "done":
                closed = complete(task_id, form, text)
            case "ask":
                closed = store.ask(task_id, written(text))
            case decline_kind:
                closed = store.decline(task_id, decline_kind, text)
        if not closed:
            raise HTTPException(409, "This task is no longer open.")
        if reply.action in ("done", "cannot"):
            store.remember(task_id)
        return None

    def complete(task_id: str, form: FormData, text: str) -> bool:
        files = uploads(form)
        fields, needed = store.form(task_id)
        if not fields:
            return store.complete(task_id, written(text) if needed and not files else text, files)
        comments = comment_field(fields)
        values, field_files = answers(fields, form, comments, text)
        return store.complete(task_id, "" if comments else text, files + field_files, values)

    async def open_chat(request: Request) -> None:
        nonlocal chat_opened
        chat_opened = True

    async def add_capability(request: Request) -> None:
        form = await request.form(max_files=MAX_FILES)
        try:
            summary = CAPABILITY_NAME.validate_python(form.get("summary", ""))
        except ValidationError as error:
            raise HTTPException(400, "Describe what you can or can't do.") from error
        can = form.get("can")
        store.save_capability(summary, can=can == "yes", agent_can=can == "agent")

    async def edit_capability(request: Request) -> None:
        form = await request.form(max_files=MAX_FILES)
        changes: dict[str, str | list[str]] = {}
        if "notes" in form:
            changes["notes"] = str(form["notes"]).strip()
        if "required" in form:
            lines = [line for line in str(form["required"]).splitlines() if line.strip()]
            try:
                changes["required"] = REQUIRED_ITEMS.validate_python(lines)
            except ValidationError as error:
                raise HTTPException(400, "List at most 10 short items, one per line.") from error
        store.update_capability(request.path_params["capability_id"], **changes)

    async def forget(request: Request) -> None:
        store.remove_capability(request.path_params["capability_id"])

    async def server_version(request: Request) -> Response:
        return JSONResponse({"version": VERSION, "api_version": API_VERSION})

    async def agent_task(request: Request) -> Response:
        task = await store.wait_until_needs_agent(
            request.path_params["task_id"], wait_seconds(request)
        )
        if task is None:
            raise HTTPException(404)
        known = task.needs_agent and not store.unread(task.id)
        if task.needs_agent:
            store.mark_read(task.id)
        return JSONResponse(task.model_dump(mode="json") | {"wake": None if known else wake(task)})

    async def send_alerts(notify: Notify) -> None:
        while True:
            try:
                async for alert in store.alerts(batch_seconds):
                    notify(alert)
            except Exception:
                traceback.print_exc()
                await anyio.sleep(retry_seconds)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        async with anyio.create_task_group() as background:
            if notify:
                background.start_soon(send_alerts, notify)
            if watcher:
                background.start_soon(watcher.run)
            async with mcp.router.lifespan_context(mcp) if mcp else nullcontext():
                yield
            background.cancel_scope.cancel()

    static_files = DevStaticFiles if dev else StaticFiles
    return Starlette(
        lifespan=lifespan,
        routes=[
            Route("/health", health),
            Route("/", page),
            Route("/events", events),
            Route("/tasks/{task_id}", write(act), methods=["POST"]),
            Route("/chat-opened", write(open_chat), methods=["POST"]),
            Route("/capabilities", write(add_capability), methods=["POST"]),
            Route("/capabilities/{capability_id}", write(forget), methods=["DELETE"]),
            Route("/capabilities/{capability_id}", write(edit_capability), methods=["POST"]),
            Route(VERSION_PATH, server_version),
            Route(AGENT_TASK_PATH, agent_task),
            Mount("/static", static_files(packages=[("human_mcp.inbox", "static")])),
            *(mcp.routes if mcp else []),
        ],
        middleware=[
            Middleware(SecurityHeaders),
            Middleware(BodyLimit, max_bytes=max_upload_bytes),
            *([Middleware(TokenAuth, token=token)] if token else []),
            Middleware(TrustedHostMiddleware, allowed_hosts=["*"] if token else hosts),
        ],
    )
