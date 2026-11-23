# human-mcp

An MCP server that lets agents ask you to do things they can't, like run a query, approve a change or check a UI. You answer in a local web inbox.

## Install

The server runs with `uvx human-mcp stdio` and starts the inbox if it isn't running.

### Claude Code

```sh
claude plugin marketplace add alexfayers/human-mcp
claude plugin install human-mcp@human-mcp
```

The plugin also wakes Claude when you finish a task.

### pi

From a checkout of this repo:

```sh
pi install ./packages/pi-extension
```

The extension also wakes the agent when you finish a task. It waits with `human-mcp watch`, run through the same command as the server.

### Codex

In `~/.codex/config.toml`:

```toml
[mcp_servers.human]
command = "uvx"
args = ["human-mcp", "stdio"]
```

### Cursor

In `~/.cursor/mcp.json`:

```json
{
  "mcpServers": {
    "human": { "command": "uvx", "args": ["human-mcp", "stdio"] }
  }
}
```

Cursor may not pass server instructions to the model, so add this rule as `.cursor/rules/human-mcp.mdc`:

```md
---
alwaysApply: true
---
When you need something only the human can do, like a command or query you lack access to, a UI check, a login refresh or their judgement on a result, ask the human with request_human, never in chat.
```

## Tools

| Tool | Does |
| --- | --- |
| `list_human_capabilities` | Lists what you can and can't do, your notes on each, and open tasks. |
| `request_human` | Files a task. |
| `get_human_task` | Reads a task. |
| `wait_for_human` | Waits for you to answer. |
| `reply_to_human` | Answers your question on a task. |
| `revise_human_task` | Changes a task you sent back. |
| `cancel_human_task` | Withdraws a task. |

A task can ask for typed answers with `fields`, hold several similar tasks with `items`, and wait for an earlier task with `after`.

## Inbox

Open `http://127.0.0.1:8765/`. The tools start the inbox if it isn't running, and it logs to `inbox.log` in `data_dir`. It listens on `127.0.0.1` only and has no auth, so add your own before you expose it. To use it from another machine, forward the port, for example with `ssh -L 8765:127.0.0.1:8765 <host>`.

Under "What you can do", add a note to a capability, like "I can't paste". Agents get it with the capability.

## Config

`~/.config/human-mcp/config.toml`. Every key is optional.

| Key | Default | Meaning |
| --- | --- | --- |
| `human` | your login name | Your name. |
| `port` | `8765` | Inbox port. |
| `data_dir` | `~/.local/share/human-mcp` | Database, attached files and the inbox log. |
| `notify_command` | none | Command to run for each new task, as a list. `{title}` and `{url}` are filled in, for example `["notify-send", "{title}", "{url}"]`. |
| `default_ttl_hours` | `24` | Hours before an unfinished task expires. |
| `wait_seconds` | `45` | How long one `wait_for_human` call waits. Keep it under the client's tool timeout. |
| `attachment_inline_max_bytes` | `1048576` | Largest file sent back inline. Larger files come back as a path. |

## Writing an add-on

- If the add-on wakes the agent, start the server with `HUMAN_MCP_WAKES=1`. Agents then end their turn after filing a task, instead of calling `wait_for_human`.
- Pass the agent's `session` to `list_human_capabilities` and `request_human`, and its name as `session_label` to `request_human`. The inbox shows it, and `pending` lists only that session's tasks. Without a session, `pending` matches on `cwd`. The Claude plugin does this with a `PreToolUse` hook that runs `human-mcp stamp`, which stamps only the tools that take a session.
- `human-mcp describe` prints JSON with `instructions`, the steering text for an add-on that wakes the agent, `stamped_tools`, the tools that take the session, and `wake_exit_code`, the exit code of `watch` that means wake the agent.
- `GET /api/agent/tasks/{id}?wait=N` waits up to `N` seconds, at most 60, until the task or group needs the agent: any status but `pending` or `waiting`. It returns what `get_human_task` does, plus `wake`, the message to wake the agent with. `wake` is null when the agent already knows, such as after it cancels the task. A task returned this way counts as read.
- `human-mcp watch` reads JSON with a tool result as `tool_response` on stdin, such as a Claude Code hook payload. If the result holds a task still with the human, it waits for the task and exits with code 2 and the `wake` message on stderr.

## Development

```sh
cd packages/human-mcp
uv run ruff check
uv run ruff format --check
uv run mypy src test
uv run pytest
```
