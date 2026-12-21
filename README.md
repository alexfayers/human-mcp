# human-mcp

An MCP server that lets agents ask you to do things they can't, like run a query, check a UI or review a PR. You answer in a local web inbox.

## Quick start

1. Install `human-mcp` with [uv](https://docs.astral.sh/uv/):

   ```sh
   uv tool install "git+https://github.com/alexfayers/human-mcp#subdirectory=packages/human-mcp"
   ```

2. Start the server with Docker:

   ```sh
   docker run -d --name human-mcp -p 127.0.0.1:8765:8765 -v human-mcp-data:/data ghcr.io/alexfayers/human-mcp:latest
   ```

   Without Docker, run `human-mcp remote`.

3. Get the token: `docker exec human-mcp human-mcp token`, or `human-mcp token` without Docker.
4. Open `http://127.0.0.1:8765`, leave the username blank, and paste the token as the password.
5. Install the plugin for [Claude Code](#claude-code) or the extension for [pi](#pi).
6. Connect your agent to the server:

   ```sh
   human-mcp connect http://127.0.0.1:8765
   ```

   `connect` asks for the token, checks the server and the token, then saves them in `config.toml`.

To use the inbox on this host only, do steps 1 and 5 and skip the rest. See [Install](#install).

## Install

Install the server from GitHub:

```sh
uv tool install "git+https://github.com/alexfayers/human-mcp#subdirectory=packages/human-mcp"
```

uv's tool bin directory (`~/.local/bin` by default) must be on PATH. `uv tool update-shell` adds it.

The server runs with `human-mcp stdio` and starts the inbox if it isn't running. With `server_url` set, `human-mcp stdio` forwards to that server instead.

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

```sh
pi install git:github.com/alexfayers/human-mcp
```

The extension also wakes the agent when you finish a task. It runs `human-mcp`, or the command in `HUMAN_MCP_COMMAND`, for the server and for `human-mcp watch`. It caches the output of `human-mcp describe` in `~/.cache/human-mcp`, or under `XDG_CACHE_HOME`, and refreshes it on each start. To use it without installing, set `HUMAN_MCP_COMMAND` before you start pi:

```sh
export HUMAN_MCP_COMMAND="uvx --from git+https://github.com/alexfayers/human-mcp#subdirectory=packages/human-mcp human-mcp"
```

### Other agents

Add an MCP server named `human` that runs `human-mcp stdio`. If the client doesn't pass server instructions to the model, add the rule in [AGENTS.md](AGENTS.md).

## Inbox

Open `http://127.0.0.1:8765/`. The tools start the inbox if it isn't running, and it logs to `inbox.log` in `data_dir`. By default it listens on `127.0.0.1` only and has no auth. To use it from other hosts, see [Remote use](#remote-use).

Answer a task with Done, I don't care (the agent decides), Need more info, Not now or Can't do this. A task shows "No agent is waiting" once its session is gone.

A task with a `pr` closes by itself when you review the PR or mark it ready on GitHub, and is cancelled if the PR closes unmerged. The inbox checks every 5 minutes with `gh`, logged in.

Under "Capabilities", add a note to a capability, like "I can't paste", and list what its tasks must include, one per line. Agents get both with the capability. If a task misses something, press Need more info.

## Config

`~/.config/human-mcp/config.toml`, or under `XDG_CONFIG_HOME`. Every key is optional. An environment variable named `HUMAN_MCP_` plus the key in capitals, such as `HUMAN_MCP_PORT`, overrides the file. In an environment variable, write `notify_command` as one string. It is split like a shell command line. Write `notify_webhook_body` as JSON.

| Key | Default | Meaning |
| --- | --- | --- |
| `human` | your login name | Your name. |
| `host` | `127.0.0.1` | Address the inbox listens on. A non-loopback value needs a token. |
| `port` | `8765` | Inbox port. |
| `token` | none | Secret that agents and the inbox page must present. See [Remote use](#remote-use). Required when `host` isn't local and you run `serve`. |
| `data_dir` | `~/.local/share/human-mcp`, or under `XDG_DATA_HOME` | Database, attached files and the inbox log. |
| `server_url` | none | Address of a remote server, for example `https://inbox.example.com`. `stdio`, `watch` and `health` use it instead of the local inbox. Send the `token` with it. |
| `notify_command` | none | Command to run for each batch of new tasks, as a list. `{title}` and `{url}` are filled in, for example `["notify-send", "{title}", "{url}"]`. |
| `notify_webhook` | none | URL to POST to for each batch of new tasks. |
| `notify_webhook_body` | `{"title": "{title}", "url": "{url}"}` | JSON object to send. `{title}` and `{url}` are filled in every string, at any depth. Slack: `{"text": "{title} {url}"}`. Discord: `{"content": "{title} {url}"}`. ntfy: `{"topic": "mytopic", "title": "{title}", "click": "{url}", "actions": [{"action": "view", "label": "Open", "url": "{url}"}]}`. |
| `notify_batch_seconds` | `60` | New tasks within this many seconds share one notification. |
| `public_url` | none | Inbox address to use in links, for example `https://inbox.example.com`. The inbox still listens on `host`. Without a `token`, that is `127.0.0.1` with no auth, so put your own auth in front of it, covering the agent API too. |
| `default_ttl_hours` | `24` | Hours before an unfinished task expires. |
| `wait_seconds` | `45` | How long one `wait_for_human` call waits. Keep it under the client's tool timeout. |
| `attachment_inline_max_bytes` | `1048576` | Largest file sent back inline. Larger files come back as a path. |
| `max_upload_bytes` | `26214400` | Largest request the server accepts. Larger requests get a 413. |
| `wakes` | `false` | Set by an add-on that wakes the agent when you answer. Agents then end their turn after filing a task, instead of calling `wait_for_human`. |

## Remote use

`human-mcp remote` serves the inbox and the MCP tools in one process, so agents on other hosts can reach them. The tools are at `/mcp` over streamable HTTP. Set `host` to a non-local address, such as `0.0.0.0`. `remote` saves a generated `token` in `data_dir/token` and logs it once. Show it with `human-mcp token`. A `token` in the environment or `config.toml` takes precedence.

The `token` protects every path except `/health`:

- Agents send it as `Authorization: Bearer <token>` on `/mcp` and `/api/`.
- The inbox page asks the browser for a sign-in. Leave the username empty and enter the `token` as the password.

Run `human-mcp connect <url>` on the agent's host. It asks for the token and saves the address and token for the plugin, the pi extension and any agent that runs `human-mcp stdio`. Or connect Claude Code to the server directly:

```sh
claude mcp add --transport http human https://inbox.example.com/mcp --header "Authorization: Bearer <token>"
```

Other agents need an HTTP MCP server with the same URL and header.

Both use plain HTTP, so put a TLS proxy in front on any network you don't trust. Set `public_url` to the address you open in the browser, so links and notifications point to it. The server shows one human's inbox, so each person runs their own. On the agent's host, `human-mcp connect <url>` sets this up. Add-ons that wake the agent, like `human-mcp watch`, then reach the remote server.

### Docker

The image runs `human-mcp remote` on port `8765` for `linux/amd64` and `linux/arm64`. It keeps its data, and the saved token, in the `/data` volume. A release tag `vX.Y.Z` publishes `X.Y.Z`, `X.Y` and `latest`, and `main` publishes `nightly`.

- To pick your own token, pass `-e HUMAN_MCP_TOKEN=<token>` to `docker run`.
- Set `HUMAN_MCP_PUBLIC_URL` to the address you open in the browser.
- Put a TLS proxy in front before you expose it beyond this host.
- With Compose, run `docker compose up -d`. Compose binds `127.0.0.1` only. `HUMAN_MCP_TOKEN` is optional.
- To build the image yourself, run `docker build -t human-mcp .`.
- See [Remote use](#remote-use) for TLS, `public_url` and `watch`.
