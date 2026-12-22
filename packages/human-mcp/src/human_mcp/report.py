from human_mcp.models import DeclineKind, Status, Task

DECLINED: dict[DeclineKind, str] = {
    "cannot": "The human can't do this kind of task."
    " Don't ask again for this request, in chat or as a new or smaller task."
    " Find another way or report that you are blocked."
    " A new request from the user starts over.",
    "not_now": "The human skipped this task for now. Any reason is in result_text."
    " Don't file it again unless the user asks.",
    "agent_can": "The human says you can do this yourself. Do it, and don't ask for this again."
    " If it works, call confirm_human_agent_can with this task id. Any comment is in result_text.",
}
FILES_INLINE = "get_human_task returns the attached files inline."
NEXT_STEP: dict[Status, str] = {
    "needs_info": "Answer the human's question with reply_to_human,"
    " or change the task with revise_human_task.",
    "pending": "Call get_human_task to hear when the rest are answered.",
}


def notes(task: Task) -> list[str]:
    next_step = NEXT_STEP.get(task.status) if task.needs_agent else None
    return [DECLINED[kind] for kind in task.decline_kinds] + ([next_step] if next_step else [])


def wake(task: Task) -> str:
    """Tell an agent that is not waiting what the human did with its task."""
    lines = [
        f"Human task {task.id} is now {task.status}:",
        task.model_dump_json(),
        FILES_INLINE if task.files_in_tasks else "",
        *notes(task),
    ]
    return "\n".join(filter(None, lines))
