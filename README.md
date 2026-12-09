# human-mcp

An MCP server that lets agents ask you to do things they can't, like run a query, check a UI or review a PR. You answer in a local web inbox.

## Install

Install the server from GitHub:

```sh
uv tool install "git+https://github.com/alexfayers/human-mcp#subdirectory=packages/human-mcp"
```

uv's tool bin directory (`~/.local/bin` by default) must be on PATH. `uv tool update-shell` adds it.

The server runs with `human-mcp stdio` and starts the inbox if it isn't running.

To run it without installing:

```sh
uvx --from "git+https://github.com/alexfayers/human-mcp#subdirectory=packages/human-mcp" human-mcp stdio
```

### Claude Code

```sh
claude plugin marketplace add alexfayers/human-mcp
claude plugin install human-mcp@human-mcp
```

The plugin runs the installed `human-mcp`. It also wakes Claude when you finish a task.

### pi

From a checkout of this repo:

```sh
pi install ./packages/pi-extension
```

The extension also wakes the agent when you finish a task. It runs `human-mcp`, or the command in `HUMAN_MCP_COMMAND`, for the server and for `human-mcp watch`. It caches the output of `human-mcp describe` in `~/.cache/human-mcp`, or under `XDG_CACHE_HOME`, and refreshes it on each start. To use it without installing, set `HUMAN_MCP_COMMAND` before you start pi:

```sh
export HUMAN_MCP_COMMAND="uvx --from git+https://github.com/alexfayers/human-mcp#subdirectory=packages/human-mcp human-mcp"
```

### Other agents

Add an MCP server named `human` that runs `human-mcp stdio`. If the client doesn't pass server instructions to the model, add this rule:

```md
Use request_human only for something you can't do yourself: a command or query you lack access to, a UI check, a login refresh, or an action the human keeps for themselves, like reviewing a PR or marking it ready. Never use it for approvals, permission or choices you can make yourself.
```

## Tools

| Tool | Does |
| --- | --- |
| `list_human_capabilities` | Lists what you can and can't do, your notes and required items for each, and open tasks. It also takes over orphaned tasks in the same `cwd`. |
| `request_human` | Files a task. With a `pr` URL, the task closes by itself once you review the PR or mark it ready. |
| `get_human_task` | Reads a task. |
| `wait_for_human` | Waits for you to answer. |
| `reply_to_human` | Answers your question on a task. |
| `revise_human_task` | Changes a task you sent back. |
| `cancel_human_task` | Withdraws a task. |

A task can ask for typed answers with `fields`, hold several similar tasks with `items`, and wait for an earlier task with `after`.

## Inbox

Open `http://127.0.0.1:8765/`. The tools start the inbox if it isn't running, and it logs to `inbox.log` in `data_dir`. It listens on `127.0.0.1` only and has no auth, so add your own before you expose it.

Answer a task with Done, I don't care (the agent decides), Need more info, Not now or Can't do this. A task shows "No agent is waiting" once its session is gone.

A task with a `pr` closes by itself when you review the PR or mark it ready on GitHub, and is cancelled if the PR closes unmerged. The inbox checks every 5 minutes with `gh`, logged in.

Under "Capabilities", add a note to a capability, like "I can't paste", and list what its tasks must include, one per line. Agents get both with the capability. If a task misses something, press Need more info.

## Config

`~/.config/human-mcp/config.toml`. Every key is optional.

| Key | Default | Meaning |
| --- | --- | --- |
| `human` | your login name | Your name. |
| `port` | `8765` | Inbox port. |
| `data_dir` | `~/.local/share/human-mcp` | Database, attached files and the inbox log. |
| `notify_command` | none | Command to run for each batch of new tasks, as a list. `{title}` and `{url}` are filled in, for example `["notify-send", "{title}", "{url}"]`. |
| `notify_batch_seconds` | `60` | New tasks within this many seconds share one notification. |
| `public_url` | none | Inbox address to use in links, for example `https://inbox.example.com`. The inbox still listens on `127.0.0.1` and has no auth, so put your own auth in front of it, covering the agent API too. |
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
cd ../pi-extension
node --test
```
