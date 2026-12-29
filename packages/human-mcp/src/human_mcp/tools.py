import inspect
import mimetypes
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Annotated, Any, NoReturn

from mcp.server.mcpserver import Context, Image, MCPServer, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, ImageContent, TextContent

from human_mcp.config import Config
from human_mcp.models import (
    MAX_STEPS,
    Capabilities,
    Capability,
    CapabilityName,
    Form,
    Items,
    Note,
    PrDoneWhen,
    PrUrl,
    Receipt,
    ScriptFile,
    SetByAddOn,
    Steps,
    Task,
    TaskChanges,
    TaskRequest,
    Title,
    TtlHours,
    Urgency,
    is_slug,
)
from human_mcp.release import UpdateNotice
from human_mcp.report import notes
from human_mcp.script import read_script
from human_mcp.store.owners import NoTask
from human_mcp.store.store import Store
from human_mcp.version import VERSION

TOKEN_AND_CWD = "Call list_human_capabilities with your cwd and pass its token to request_human."
WHEN_TO_USE = (
    "Use request_human only for something you can't do yourself: a command or query you"
    " lack access to, a UI check, a login refresh, or an action the human keeps for"
    " themselves, like reviewing a PR or marking it ready. Never use it for approvals,"
    " permission or choices you can make yourself."
)
WAIT_THEN_POLL = (
    "Then call wait_for_human until the task is no longer pending, unless you have other work."
)
WAIT_THEN_END_TURN = (
    "Then end your turn. You are woken when the human answers. Don't call wait_for_human."
)
DESCRIPTION_PREFIXES = {"request_human": f"{WHEN_TO_USE}\n\n"}
Progress = Callable[[float, float], Awaitable[None]]
TaskResult = Annotated[CallToolResult, Task]


def client_name(ctx: Context) -> str | None:
    params = ctx.session.client_params
    return None if params is None else params.client_info.name


def progress_reporter(ctx: Context) -> Progress:
    return ctx.report_progress


class HumanTools:
    def __init__(
        self,
        store: Store,
        config: Config,
        inbox: Callable[[], None] = lambda: None,
        reads_files: bool = False,
        update_notice: UpdateNotice = lambda: None,
    ) -> None:
        self._update_notice = update_notice
        self._store = store
        self._config = config
        self._inbox = inbox
        # Only a server on the agent's machine can read the agent's files.
        self._reads_files = reads_files

    def list_human_capabilities(
        self, cwd: str | None = None, session: SetByAddOn = None, session_label: SetByAddOn = None
    ) -> Capabilities:
        """List what the human can and can't do, and your open tasks.

        Do the kinds of task in agent_can yourself. Don't ask the human for them.
        Pass an update notice on to the human.
        Pass your working directory as cwd. Reuse a capability that fits. Check pending
        before you ask again. A pending task marked orphaned was left by a session that
        ended: read it with get_human_task, or cancel it with cancel_human_task.
        """
        claimed = self._store.claim_orphans(cwd, session, session_label) if session else set()
        capabilities = self._store.capabilities(cwd, session)
        for task in capabilities.pending:
            task.orphaned = task.orphaned or task.id in claimed
        capabilities.update = self._update_notice()
        return capabilities

    def request_human(
        self,
        capability: CapabilityName,
        title: Title,
        token: str | None = None,
        steps: Steps = "",
        needed: Note | None = None,
        fields: Form | None = None,
        items: Items | None = None,
        as_answered: bool = False,
        why: Note | None = None,
        urgency: Urgency = "blocking",
        cwd: str | None = None,
        after: str | None = None,
        ttl_hours: TtlHours | None = None,
        pr: PrUrl | None = None,
        pr_done_when: PrDoneWhen = "reviewed",
        session: SetByAddOn = None,
        session_label: SetByAddOn = None,
        agent: Annotated[str | None, Resolve(client_name)] = None,
        script_file: ScriptFile = None,
        script_content: SetByAddOn = None,
    ) -> Receipt:
        """Give the human a task you can't do yourself.

        Pick a capability from list_human_capabilities, or name a new one. Follow its notes,
        and cover every item in its required list in the title, steps, why or fields.
        {token_and_cwd} Give the user the receipt's inbox_url,
        not its id.
        Keep it short. The title says what to do. Add steps only if they are not obvious:
        at most {max_steps}, with commands in ``` fences. Add why only if it is not obvious.
        Ask for answers with fields: yes_no, choice (with options), text, long_text, number
        or file. Mark a field optional if you can do without it. Use needed only for what
        fields can't ask. Every task has a comment box, so don't add a comments field.
        If there is nothing to send back, leave out fields and needed: Done is the answer.
        Never add a field that only confirms it is done.
        For several similar tasks, such as reviews, pass items, each with its own title and
        steps. The title names the group and shows on each task. why, needed and fields
        apply to all of them. You hear back once all are answered, or after each answer with
        as_answered.
        To wait for an earlier task or group, pass its id as after. The human sees this task
        once that one is done, with its answer. If it ends any other way, this one is
        cancelled.
        To review a GitHub PR or mark it ready, pass its URL as pr, or on each item, and set
        pr_done_when. Leave out fields: the task closes by itself once the human does it.
        """
        self._store.seen(session)
        capabilities = self._store.capabilities(cwd, session)
        saved = checked_capability(capability, token, capabilities)
        script = self._script(script_file, script_content) or ""
        request = TaskRequest(
            capability=saved.summary if saved else capability,
            title=title,
            steps=steps,
            script=script,
            needed=needed or "",
            why=why,
            urgency=urgency,
            agent=agent,
            cwd=cwd,
            fields=fields or [],
            after=after,
            session=session,
            session_label=session_label,
            **watching(pr, pr_done_when),
        )
        ttl = self._config.default_ttl_hours if ttl_hours is None else ttl_hours
        requests = [
            request.model_copy(
                update={
                    "title": item.title,
                    "steps": item.steps or steps,
                    "script": script
                    if (own := self._script(item.script_file, item.script_content)) is None
                    else own,
                }
                | watching(item.pr or pr, pr_done_when)
            )
            for item in items or []
        ]
        try:
            if requests:
                task_id, [first_task_id, *_] = self._store.request_group(
                    title, requests, ttl, as_answered=as_answered
                )
            else:
                task_id = first_task_id = self._store.request(request, ttl)
        except NoTask:
            found(str(after), None)
        task = found(task_id, self._store.task(task_id))
        task_url = self._config.task_url(first_task_id)
        self._inbox()
        return Receipt(
            id=task_id, status=task.status, needs_agent=task.needs_agent, inbox_url=task_url
        )

    def _script(self, path: str | None, content: str | None) -> str | None:
        if content is not None or path is None:
            return content
        if not self._reads_files:
            raise ToolError(
                "script_file works only with a local human-mcp server or through its add-on."
                " Put the script in steps."
            )
        return read_script(path)

    def get_human_task(self, task_id: str, session: SetByAddOn = None) -> TaskResult:
        """Read a task's status and result without waiting."""
        self._store.seen(session)
        return self._result(self._task(task_id, session), session)

    async def wait_for_human(
        self,
        task_id: str,
        session: SetByAddOn = None,
        report_progress: Annotated[Progress | None, Resolve(progress_reporter)] = None,
    ) -> TaskResult:
        """Wait a while for the human to finish a task. Call again while it is pending."""
        self._store.seen(session)
        total = self._config.wait_seconds

        async def progress(waited: float) -> None:
            if report_progress:
                await report_progress(waited, total)

        return self._result(
            found(
                task_id,
                await self._store.wait_until_needs_agent(task_id, total, progress, session),
            ),
            session,
        )

    def reply_to_human(self, task_id: str, text: str, session: SetByAddOn = None) -> TaskResult:
        """Answer the human's question on a task, in a sentence or two.

        Don't repeat the steps. Returns the group if the task is in one.
        """
        return self._reply("reply_to_human", task_id, text, session)

    def revise_human_task(
        self,
        task_id: str,
        text: str,
        title: Title | None = None,
        steps: Steps | None = None,
        needed: Note | None = None,
        fields: Form | None = None,
        session: SetByAddOn = None,
    ) -> TaskResult:
        """Change a task the human sent back, and say what changed in a sentence.

        Pass only what changes. The task keeps its id and its messages. Returns the group if
        the task is in one.
        """
        changes = TaskChanges(title=title, steps=steps, needed=needed, fields=fields)
        return self._reply("revise_human_task", task_id, text, session, changes)

    def _reply(
        self,
        tool: str,
        task_id: str,
        text: str,
        session: SetByAddOn,
        changes: TaskChanges | None = None,
    ) -> CallToolResult:
        self._store.seen(session)
        task = self._task(task_id, session)
        if not self._store.reply(task_id, text, changes, owner=session):
            raise ToolError(
                f"Task {task_id!r} has no question to answer, so {tool} can't change it."
            )
        return self.get_human_task(task.group_id or task_id, session)

    def cancel_human_task(self, task_id: str, session: SetByAddOn = None) -> TaskResult:
        """Withdraw a task, or the unfinished tasks in a group."""
        self._store.seen(session)
        self._task(task_id, session)
        self._store.cancel(task_id, owner=session)
        return self.get_human_task(task_id, session)

    def confirm_human_agent_can(self, task_id: str, session: SetByAddOn = None) -> Capabilities:
        """Save that you do this kind of task yourself, after the human sent a task back
        with "Do it yourself" and you did it. Pass the task id. Don't call it if it failed.
        """
        self._store.seen(session)
        self._task(task_id, session)
        if not self._store.confirm_agent_can(task_id, owner=session):
            raise ToolError("That task was not sent back with Do it yourself.")
        return self._store.capabilities()

    def _task(self, task_id: str, session: SetByAddOn) -> Task:
        return found(task_id, self._store.task(task_id, session))

    def _result(self, task: Task, session: SetByAddOn) -> CallToolResult:
        self._inbox()
        self._store.mark_read(task.id, session)
        attachments = [
            content
            for path in task.files_in_tasks
            if (content := inline(Path(path), self._config.attachment_inline_max_bytes))
        ]
        return CallToolResult(
            content=[
                TextContent(type="text", text=task.model_dump_json()),
                *attachments,
                *(TextContent(type="text", text=text) for text in notes(task)),
            ],
            structured_content=task.model_dump(mode="json"),
        )


def checked_capability(
    name: str, token: str | None, capabilities: Capabilities
) -> Capability | None:
    if token != capabilities.token:
        rejected("Missing or stale token. Use the new one below.", capabilities)
    capability = capabilities.saved(name)
    if capability in capabilities.cannot:
        rejected(f"The human cannot do {name!r}.", capabilities)
    if capability in capabilities.agent_can:
        rejected(f"The human says you do {name!r} yourself.", capabilities)
    if capability is None and is_slug(name):
        rejected(f"Name {name!r} in plain words, like 'Refresh the login'.", capabilities)
    return capability


def rejected(problem: str, capabilities: Capabilities) -> NoReturn:
    raise ToolError(f"{problem} Capabilities: {capabilities.model_dump_json()}")


def found(task_id: str, task: Task | None) -> Task:
    if task is None:
        raise ToolError(f"No task {task_id!r}.")
    return task


def inline(path: Path, max_bytes: int) -> TextContent | ImageContent | None:
    try:
        if path.stat().st_size > max_bytes:
            return None
    except FileNotFoundError:
        return None
    mime_type, _ = mimetypes.guess_type(path)
    if mime_type and mime_type.startswith("image/"):
        return Image(path=path).to_image_content()
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None
    return None if "\0" in text else TextContent(type="text", text=f"{path.name}:\n{text}")


def instructions(wakes: bool) -> str:
    return (
        f"{WHEN_TO_USE}\n\n"
        f"{TOKEN_AND_CWD} Don't ask again for anything in its pending list."
        " Check the thing is still open before you file. Keep tasks short and in plain"
        " words. Name the ticket or PR it is for, and give exact URLs, accounts, filters"
        " and time ranges. Prefer console steps unless a script saves several."
        " Use fields for answers, items for parallel tasks and after for ordered steps."
        f" {WAIT_THEN_END_TURN if wakes else WAIT_THEN_POLL}"
        " When the human asks for more info, answer only with reply_to_human, not in chat"
        " as well. A declined task says what to do next."
    )


def describe(tool: Callable[..., object]) -> str:
    doc = str(inspect.getdoc(tool)).format(token_and_cwd=TOKEN_AND_CWD, max_steps=MAX_STEPS)
    return DESCRIPTION_PREFIXES.get(tool.__name__, "") + doc


def watching(pr: str | None, done_when: PrDoneWhen) -> dict[str, Any]:
    return {"pr": pr, "pr_done_when": done_when if pr else None}


TOOL_NAMES = (
    "list_human_capabilities",
    "request_human",
    "get_human_task",
    "wait_for_human",
    "reply_to_human",
    "revise_human_task",
    "cancel_human_task",
    "confirm_human_agent_can",
)


def create_server(tools: HumanTools, wakes: bool = False) -> MCPServer:
    server = MCPServer("human", version=VERSION, instructions=instructions(wakes))
    for name in TOOL_NAMES:
        tool = getattr(tools, name)
        server.add_tool(tool, description=describe(tool))
    return server
