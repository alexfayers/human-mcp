import re
from functools import partial
from importlib.metadata import version
from typing import Any

from jinja2 import Environment, PackageLoader, select_autoescape
from markupsafe import Markup, escape

from human_mcp.models import FENCED, Answer, DeclineKind, InboxTask, Task, comment_field

MASK = "[masked]"
FIELD_PREFIX = "field:"
DECLINE_LABELS: dict[DeclineKind, str] = {
    "agent_can": "Do it yourself",
    "not_now": "Not now",
    "cannot": "Can't do this",
}
DECLINE_BUTTONS: list[tuple[DeclineKind, str, str]] = [
    ("agent_can", DECLINE_LABELS["agent_can"], "The agent can do this, or should decide it."),
    (
        "not_now",
        DECLINE_LABELS["not_now"],
        "Skip it. The agent won't file it again unless you ask.",
    ),
    ("cannot", DECLINE_LABELS["cannot"], "You can't do this kind of task."),
]
SEGMENTED_MAX_OPTIONS = 4
SEGMENTED_MAX_LABEL = 16
SECRETS = re.compile(
    "|".join(
        [
            r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)",
            r"(?i:\bbearer\s+[\w.~+/-]+=*)",
            r"\beyJ[\w-]+\.[\w-]+\.[\w-]+",
            r"(?i:\b(?:password|passwd|secret|token|api[_-]?key)\s*[:=]\s*\S+)",
            r"(?=[A-Za-z0-9+/]*\d)(?=[A-Za-z0-9+/]*[a-z])(?=[A-Za-z0-9+/]*[A-Z])"
            r"[A-Za-z0-9+/]{40,}={0,2}",
        ]
    )
)

URL = re.compile(r"https?://[^\s<>\"'`]*[^\s<>\"'`.,;:!?)\]]")
LINK = Markup(
    '<a href="{href}" target="_blank" rel="noopener noreferrer" class="agent-link"'
    ' title="Link written by the agent"{host}>{label}</a>'
)
CODE = re.compile(r"(?<!`)`[^`\n]+`(?!`)")
# The host is strict (no user info or backslashes), so the one shown is the one opened.
MARKDOWN_LINK = re.compile(
    r"\[(?P<label>[^\[\]\n]+)\]"
    r"\((?P<href>https?://(?P<host>[A-Za-z0-9.-]+(?::\d+)?)"
    r"""(?:[/?#](?:[^\s<>"'`()]|\([^\s<>"'`()]*\))*)?)\)"""
)
INLINE = re.compile(
    rf"{CODE.pattern}"
    r"|(?<![\w*/.])\*\*(?=[^\s*/])(?:`[^`\n]*`|[^`\n])+?(?<=[^\s/])\*\*(?![\w*/])"
    rf"|{MARKDOWN_LINK.pattern}"
    rf"|{URL.pattern}"
)

Part = tuple[str, bool]


def steps(text: str) -> list[Part]:
    return [
        (part.removesuffix("\n"), True) if code else (part.strip(), False)
        for part, code in matched_parts(FENCED, text, "code")
        if part.strip()
    ]


def matched_parts(pattern: re.Pattern[str], text: str, group: int | str = 0) -> list[Part]:
    parts: list[Part] = []
    end = 0
    for match in pattern.finditer(text):
        parts += [(text[end : match.start()], False), (match[group], True)]
        end = match.end()
    return [part for part in [*parts, (text[end:], False)] if part[0]]


def code(part: str) -> Markup:
    return Markup("<code>{}</code>").format(part[1:-1])


def markdown_link(link: re.Match[str]) -> Markup:
    parts = matched_parts(CODE, link["label"])
    label = Markup().join(code(part) if match else escape(part) for part, match in parts)
    host = Markup(' data-host="{}"').format(link["host"])
    return LINK.format(href=link["href"], host=host, label=label)


def inline(part: str) -> Markup:
    if part.startswith("`"):
        return code(part)
    if part.startswith("**"):
        return Markup("<strong>{}</strong>").format(formatted(part[2:-2]))
    if link := MARKDOWN_LINK.fullmatch(part):
        return markdown_link(link)
    return LINK.format(href=part, host="", label=part)


def formatted(text: str) -> Markup:
    return Markup().join(
        inline(part) if match else escape(part) for part, match in matched_parts(INLINE, text)
    )


def masked(text: str) -> str:
    return SECRETS.sub(MASK, text)


def age(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "just now"
    return f"{minutes} min ago" if minutes < 60 else f"{round(minutes / 60)} h ago"


def state(task: InboxTask) -> Part:
    if task.status == "needs_info" and task.question_read:
        return "The agent has your question and will answer", True
    if not task.agent_waiting:
        return "The agent is gone. The task can wait for the next session", False
    if task.status == "needs_info":
        return "The agent must read your question", False
    if task.messages and task.messages[-1].author == "agent":
        return "The agent answered. You act next", True
    return (
        "The agent is waiting for you"
        if task.urgency == "blocking"
        else "The agent can wait. You act when ready"
    ), False


def shown(value: Answer) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    return "" if isinstance(value, list) else str(value)


def answer(task: Task) -> str:
    values = [shown(value) for value in (task.answers or {}).values()]
    files = ", ".join(path.rsplit("/", 1)[-1] for path in task.files)
    return " · ".join(filter(None, [*values, task.result_text, files]))


def outcome(task: InboxTask) -> str:
    status = (
        DECLINE_LABELS[task.decline_kind] if task.decline_kind else task.status.replace("_", " ")
    )
    return " · ".join(filter(None, [status, answer(task)]))


def segmented(choices: list[tuple[str, str]]) -> bool:
    return len(choices) <= SEGMENTED_MAX_OPTIONS and all(
        len(label) <= SEGMENTED_MAX_LABEL for _, label in choices
    )


templates = Environment(
    loader=PackageLoader("human_mcp.inbox"),
    autoescape=select_autoescape(),
    trim_blocks=True,
    lstrip_blocks=True,
)
templates.filters |= {
    "steps": steps,
    "secret_parts": partial(matched_parts, SECRETS),
    "formatted": formatted,
    "comment_field": comment_field,
    "age": age,
    "state": state,
    "answer": answer,
    "outcome": outcome,
    "segmented": segmented,
}
templates.globals["VERSION"] = version("human-mcp")
templates.globals["FIELD_PREFIX"] = FIELD_PREFIX
templates.globals["DECLINE_BUTTONS"] = DECLINE_BUTTONS
templates.globals["DECLINE_LABELS"] = DECLINE_LABELS


def render(template: str, **context: Any) -> str:
    return templates.get_template(template).render(context)
