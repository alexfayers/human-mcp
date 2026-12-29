# AGENTS.md

Notes for agents that use or change human-mcp.

## Rule for other agents

If the client doesn't pass server instructions to the model, add this rule:

```md
Use request_human only for something you can't do yourself: a command or query you lack access to, a UI check, a login refresh, or an action the human keeps for themselves, like reviewing a PR or marking it ready. Never use it for approvals, permission or choices you can make yourself.
```

## Tools

| Tool | Does |
| --- | --- |
| `list_human_capabilities` | Lists what the human can and can't do, what the agent does itself (`agent_can`), the human's notes and required items for each, and open tasks. It also takes over orphaned tasks in the same `cwd` that have no session, or whose session hasn't been seen for an hour. |
| `request_human` | Files a task. With a `pr` URL, the task closes by itself once the human reviews the PR or marks it ready. |
| `get_human_task` | Reads a task. |
| `wait_for_human` | Waits for the human to answer. |
| `reply_to_human` | Answers the human's question on a task. |
| `revise_human_task` | Changes a task the human sent back. |
| `cancel_human_task` | Withdraws a task. |
| `confirm_human_agent_can` | Saves a kind of task as one the agent does itself, after the human sent it back with "Do it yourself" and the agent did it. |

A task can ask for typed answers with `fields`, hold several similar tasks with `items`, and wait for an earlier task with `after`. To give the human a long or saved script, pass its absolute path as `script_file`, on the task or an item. It works with a local server or through an add-on, not with direct HTTP calls, and has no length limit.

## Writing an add-on

- If the add-on wakes the agent, start the server with `HUMAN_MCP_WAKES=1`. Agents then end their turn after filing a task, instead of calling `wait_for_human`.
- Pass the agent's `session` to every tool that takes it, and its name as `session_label` to `request_human`. The inbox shows it, and `pending` lists only that session's tasks. A tool given a session refuses a task filed by another session. Without a session, `pending` matches on `cwd`. The Claude plugin does this with a `PreToolUse` hook that runs `human-mcp stamp`, which stamps only the tools that take a session, and only under the Claude plugin's server name `mcp__plugin_human-mcp_human__`.
- `human-mcp describe` prints JSON with `version`, the relay version, `instructions`, the steering text for an add-on that wakes the agent, `stamped_tools`, the tools that take the session, and `wake_exit_code`, the exit code of `watch` that means wake the agent.
- `GET /api/agent/tasks/{id}?wait=N` waits up to `N` seconds, at most 60, until the task or group needs the agent: any status but `pending` or `waiting`. It returns what `get_human_task` does, plus `wake`, the message to wake the agent with. `wake` is null when the agent already knows, such as after it cancels the task. A task returned this way counts as read.
- `human-mcp watch` reads JSON with the tool name as `tool_name` and the tool result as `tool_response` on stdin, such as a Claude Code hook payload. It acts only on tool names that start with `mcp__plugin_human-mcp_human__` (Claude plugin) or `mcp__human__` (pi extension), and ignores a payload with no tool name. If the result holds a task still with the human, it waits for the task and exits with code 2 and the `wake` message on stderr.

## Development

```sh
cd packages/human-mcp
uv run ruff check
uv run ruff format --check
uv run mypy src test
uv run pytest
cd ../..
npm test
```
