import hashlib
import re
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    TypeAdapter,
    create_model,
)

WithHuman = Literal["waiting", "pending"]
OpenStatus = Literal[WithHuman, "needs_info"]
Status = Literal[OpenStatus, "done", "declined", "cancelled", "expired"]
Urgency = Literal["blocking", "whenever"]
DeclineKind = Literal["cannot", "not_now", "agent_can"]
Author = Literal["human", "agent"]
PrDoneWhen = Literal["ready", "reviewed"]
PrUrl = Annotated[str, StringConstraints(pattern=r"^https://github\.com/[\w.-]+/[\w.-]+/pull/\d+$")]

STAMPED_TOOLS = (
    "list_human_capabilities",
    "request_human",
    "get_human_task",
    "wait_for_human",
    "reply_to_human",
    "revise_human_task",
    "cancel_human_task",
    "confirm_human_agent_can",
)
MAX_STEPS = 3
MAX_ITEMS = 10
MAX_FIELDS = 6
MAX_TTL_HOURS = 24 * 30
MAX_STEP_CHARACTERS = 300
MAX_SCRIPT_CHARACTERS = 8000
SESSION_ID_SHOWN = 6
FENCED = re.compile(
    r"^ {0,3}(?P<fence>(?P<mark>[`~])(?P=mark){2,})[^`\n]*(?:\n|\Z)"
    r"(?P<code>.*?)"
    r"(?:^ {0,3}(?P=fence)(?P=mark)*[ \t]*(?:\n|\Z)|\Z)",
    re.MULTILINE | re.DOTALL,
)
STEP = re.compile(r"^\s*(?:\d+[.)]|[-*])\s", re.MULTILINE)


def words(max_length: int | None = None) -> StringConstraints:
    return StringConstraints(strip_whitespace=True, min_length=1, max_length=max_length)


def brief_steps(steps: str) -> str:
    prose = FENCED.sub("", steps)
    if len(prose) > MAX_STEP_CHARACTERS:
        raise ValueError(
            f"is {len(prose)} characters outside ``` fences."
            f" Cut it to {MAX_STEP_CHARACTERS} or fewer."
        )
    if (count := len(STEP.findall(prose))) > MAX_STEPS:
        raise ValueError(
            f"has {count} steps. Use {MAX_STEPS} or fewer, and leave out obvious ones."
        )
    return steps


def short_scripts(steps: str) -> str:
    if (
        count := sum(len(match["code"]) for match in FENCED.finditer(steps))
    ) > MAX_SCRIPT_CHARACTERS:
        raise ValueError(
            f"has {count} characters inside ``` fences."
            f" Cut it to {MAX_SCRIPT_CHARACTERS} or fewer, or split the task."
        )
    return steps


def usable_name(name: str) -> str:
    if not any(character.isalnum() for character in name):
        raise ValueError("needs a letter or digit")
    return name


def is_slug(name: str) -> bool:
    return not any(character.isspace() for character in name) and ("-" in name or "_" in name)


def distinct[T](values: list[T]) -> list[T]:
    if len(set(values)) < len(values):
        raise ValueError("must all be different")
    return values


def unique_names(fields: list["FormField"]) -> list["FormField"]:
    if len({field.name for field in fields}) < len(fields):
        raise ValueError("need different names")
    return fields


Words = Annotated[str, words()]
Title = Annotated[str, words(80)]
Note = Annotated[str, words(160)]
Label = Annotated[str, words(60)]
RequiredItems = Annotated[list[Label], Field(max_length=MAX_ITEMS)]
CapabilityName = Annotated[
    str,
    words(60),
    AfterValidator(usable_name),
    Field(
        description="The kind of work and its scope, never one instance:"
        ' "Review PRs in owner/repo", not "Review PR 3".'
        " Use plain words, not a slug."
    ),
]
Steps = Annotated[
    str,
    AfterValidator(brief_steps),
    AfterValidator(short_scripts),
    Field(
        description=f"At most {MAX_STEPS} steps and {MAX_STEP_CHARACTERS} characters"
        f" outside ``` fences, and {MAX_SCRIPT_CHARACTERS} inside them."
    ),
]
FiniteNumber = Annotated[float, Field(allow_inf_nan=False)]
SetByAddOn = Annotated[str | None, Field(description="Set by the human-mcp add-on. Leave it out.")]
ScriptFile = Annotated[
    str | None,
    Field(
        description="Absolute path of a local script file for the human to run. Use it instead"
        " of typing the script into steps, when it is long or already saved."
    ),
]
TtlHours = Annotated[float, Field(gt=0, le=MAX_TTL_HOURS)]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Result(Model):
    """A tool result, whose schema accepts fields it does not list."""

    model_config = ConfigDict(
        json_schema_extra=lambda schema: schema.pop("additionalProperties", None)
    )


class Question(Model):
    name: Words
    label: Label
    optional: bool = False


class YesNo(Question):
    kind: Literal["yes_no"]
    answer_type: ClassVar[Any] = bool
    choices: ClassVar[list[tuple[str, str]]] = [("yes", "Yes"), ("no", "No")]


class Choice(Question):
    kind: Literal["choice"]
    options: Annotated[list[Words], Field(min_length=2), AfterValidator(distinct)]

    @property
    def answer_type(self) -> Any:
        return Literal[tuple(self.options)]

    @property
    def choices(self) -> list[tuple[str, str]]:
        return [(option, option) for option in self.options]


class Text(Question):
    kind: Literal["text"]
    answer_type: ClassVar[Any] = Words


class LongText(Question):
    kind: Literal["long_text"]
    answer_type: ClassVar[Any] = Words


class Number(Question):
    kind: Literal["number"]
    answer_type: ClassVar[Any] = int | FiniteNumber


class File(Question):
    kind: Literal["file"]
    answer_type: ClassVar[Any] = Annotated[list[str], Field(min_length=1)]


FormField = Annotated[YesNo | Choice | Text | LongText | Number | File, Field(discriminator="kind")]
Answer = bool | int | float | str | list[str]


def comment_field(fields: list[FormField]) -> FormField | None:
    return next((field for field in fields if isinstance(field, LongText) and field.optional), None)


Form = Annotated[list[FormField], Field(max_length=MAX_FIELDS), AfterValidator(unique_names)]


def answers_model(fields: list[FormField]) -> type[Model]:
    answers: dict[str, Any] = {
        field.name: (field.answer_type | None, None) if field.optional else (field.answer_type, ...)
        for field in fields
    }
    return create_model("Answers", __base__=Model, **answers)


class Item(Model):
    title: Title
    steps: Steps = ""
    script_file: ScriptFile = None
    script_content: SetByAddOn = None
    pr: PrUrl | None = None


Items = Annotated[list[Item], Field(min_length=2, max_length=MAX_ITEMS)]


def capability_id(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


class Capability(Result):
    id: str
    summary: str
    notes: str = ""
    required: list[str] = []


CAPABILITY_LIST = TypeAdapter(list[Capability])


def list_token(capabilities: dict[str, Any]) -> str:
    listed = CAPABILITY_LIST.dump_json(
        [*capabilities["cannot"], *capabilities["agent_can"]],
        include={"__all__": {"id", "summary"}},
    )
    return hashlib.sha256(listed).hexdigest()[:16]


class Pending(Result):
    id: str
    title: str
    status: OpenStatus
    orphaned: bool = False


class Capabilities(Result):
    human: str
    can: list[Capability]
    cannot: list[Capability]
    agent_can: list[Capability]
    token: str = Field(default_factory=list_token)
    pending: list[Pending] = []
    update: str | None = None

    def saved(self, name: str) -> Capability | None:
        key = capability_id(name)
        return next(
            (each for each in self.can + self.cannot + self.agent_can if each.id == key), None
        )


class TaskRequest(Model):
    capability: str
    title: str
    steps: str
    script: str = ""
    needed: str
    why: str | None
    urgency: Urgency
    agent: str | None
    cwd: str | None
    fields: list[FormField]
    after: str | None = None
    session: str | None = None
    session_label: str | None = None
    pr: str | None = None
    pr_done_when: PrDoneWhen | None = None

    @property
    def session_name(self) -> str | None:
        return self.session_label or (self.session and self.session[:SESSION_ID_SHOWN])


class TaskChanges(Model):
    title: str | None = None
    steps: str | None = None
    needed: str | None = None
    fields: list[FormField] | None = None


class Message(Result):
    author: Author
    text: str


class Task(Result):
    id: str
    title: str
    status: Status
    needs_agent: bool
    group_id: str | None = None
    after: str | None = None
    decline_kind: DeclineKind | None = None
    result_text: str | None = None
    answers: dict[str, Answer] | None = None
    messages: list[Message] = []
    files: list[str] = []
    tasks: list["Task"] = []

    @property
    def files_in_tasks(self) -> list[str]:
        return [path for each in [self, *self.tasks] for path in each.files]

    @property
    def decline_kinds(self) -> list[DeclineKind]:
        return sorted({each.decline_kind for each in [self, *self.tasks] if each.decline_kind})


class InboxTask(TaskRequest, Task):
    follows: Task | None = None
    capability_saved: bool
    capability_required: list[str]
    group_title: str | None
    group_position: int
    group_size: int
    age_seconds: float
    agent_waiting: bool
    open: bool
    question_read: bool
    seen_messages: int


class Alert(Model):
    title: str
    task_id: str


class Receipt(Result):
    id: str
    status: Status
    needs_agent: bool
    inbox_url: str
