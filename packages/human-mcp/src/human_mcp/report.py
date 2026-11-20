from human_mcp.models import DeclineKind, Status, Task

DECLINED: dict[DeclineKind, str] = {
    "cannot": "The human can't do this kind of task."
    " Don't ask again for this request, in chat or as a new or smaller task."
    " Find another way or report that you are blocked."
    " A new request from the user starts over.",
    "not_now": "The human skipped this task for now. Any reason is in result_text."
    " Don't file it again unless the user asks.",
    "too_much_effort": "This one task was too much effort."
    " Find another way, or ask for something simpler.",
}
FILES_INLINE = "get_human_task returns the attached files inline."
NEXT_STEP: dict[Status, str] = {
    "needs_info": "Answer the human's question with reply_to_human,"
    " or change the task with revise_human_task.",
    "pending": "Call get_human_task to hear as the rest are answered.",
}


def guidance(task: Task) -> list[str]:
    return [DECLINED[kind] for kind in task.decline_kinds]


def wake(task: Task) -> str:
    """Tell an agent that is not waiting what the human did with its task."""
    lines = [
        f"Human task {task.id} is now {task.status}:",
        task.model_dump_json(),
        *guidance(task),
        FILES_INLINE if task.files_in_tasks else "",
        NEXT_STEP.get(task.status, ""),
    ]
    return "\n".join(filter(None, lines))
