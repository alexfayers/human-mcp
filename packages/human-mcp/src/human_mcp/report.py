from human_mcp.models import DeclineKind, Task

DECLINED: dict[DeclineKind, str] = {
    "cannot": "The human can't do this kind of task."
    " Don't ask again for this request, in chat or as a new or smaller task."
    " Find another way or report that you are blocked."
    " A new request from the user starts over.",
    "too_much_effort": "This one task was too much effort."
    " Find another way, or ask for something simpler.",
}


def guidance(task: Task) -> list[str]:
    return [DECLINED[task.decline_kind]] if task.decline_kind else []
