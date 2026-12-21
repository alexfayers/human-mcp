# human-mcp

An MCP server that lets agents ask you to do things, like run a query or review a PR. You answer in a web inbox.

## Install

Install [uv](https://docs.astral.sh/uv/) and put it on PATH. The plugin and the extension run `uvx human-mcp@0.2.0`. <!-- x-release-please-version -->

Then add the plugin for your agent.

- Claude Code:

  ```sh
  claude plugin marketplace add alexfayers/human-mcp
  claude plugin install human-mcp@human-mcp
  ```

- pi: `pi install git:github.com/alexfayers/human-mcp`
- Other agents: add an MCP server named `human` that runs `uvx human-mcp@0.2.0 stdio`. <!-- x-release-please-version -->

## Quick start

1. Install and add the plugin as above.
2. Start your agent, then open `http://127.0.0.1:8765/`.
3. Answer each task with Done, I don't care, Need more info, Not now or Can't do this.

Under "Capabilities", add notes and required items for each capability.

## Config

`~/.config/human-mcp/config.toml`, or under `XDG_CONFIG_HOME`. Every key is optional. An environment variable named `HUMAN_MCP_` plus the key in capitals, such as `HUMAN_MCP_PORT`, overrides it. In an environment variable, write `notify_command` as one string and `notify_webhook_body` as JSON.

| Key | Default | Meaning |
| --- | --- | --- |
| `human` | your login name | Your name. |
| `host` | `127.0.0.1` | Address to listen on. A non-local value needs a token. |
| `port` | `8765` | Inbox port. |
| `token` | none | Secret for agents and the inbox page. See [Remote use](#remote-use). |
| `data_dir` | `~/.local/share/human-mcp`, or under `XDG_DATA_HOME` | Data, files and the inbox log. |
| `server_url` | none | Address of a remote server, for example `https://inbox.example.com`. Set `token` too. |
| `notify_command` | none | Command to run for new tasks, as a list. Use `{title}` and `{url}`, for example `["notify-send", "{title}", "{url}"]`. |
| `notify_webhook` | none | URL to POST to for new tasks. |
| `notify_webhook_body` | `{"title": "{title}", "url": "{url}"}` | JSON object to send. Use `{title}` and `{url}`. Slack: `{"text": "{title} {url}"}`. Discord: `{"content": "{title} {url}"}`. ntfy: `{"topic": "mytopic", "title": "{title}", "click": "{url}", "actions": [{"action": "view", "label": "Open", "url": "{url}"}]}`. |
| `notify_batch_seconds` | `60` | Seconds to group new tasks into one notification. |
| `public_url` | none | Address to use in links, for example `https://inbox.example.com`. |
| `default_ttl_hours` | `24` | Hours until an open task expires. |
| `wait_seconds` | `45` | Seconds one wait call lasts. Keep it under the client's tool timeout. |
| `attachment_inline_max_bytes` | `1048576` | Largest file sent inline, in bytes. |
| `max_upload_bytes` | `26214400` | Largest request, in bytes. |
| `wakes` | `false` | Set by an add-on that wakes the agent. |

## Remote use

Run each `remote`, `token` and `connect` command below as `uvx human-mcp@0.2.0 <command>`. <!-- x-release-please-version -->

Use `remote` for agents on other hosts.

1. Set `host` to a non-local address, such as `0.0.0.0`, and start `remote`.
2. Show the token with `token`. In the browser, leave the username blank and use the token as the password.
3. On the agent's host, run `connect <url>`.

Or connect Claude Code directly:

```sh
claude mcp add --transport http human https://inbox.example.com/mcp --header "Authorization: Bearer <token>"
```

Put a TLS proxy in front on any network you don't trust. Set `public_url` to the address you open in the browser.

## Docker

Run these in a clone of this repo. To set a token, a public URL or a webhook, put them in a `.env` file next to `compose.yaml` first:

```sh
HUMAN_MCP_TOKEN=<token>
HUMAN_MCP_PUBLIC_URL=https://inbox.example.com
```

`HUMAN_MCP_NOTIFY_WEBHOOK` and `HUMAN_MCP_NOTIFY_WEBHOOK_BODY` work the same way.

```sh
docker compose up -d
docker compose exec human-mcp human-mcp token
uvx human-mcp@0.2.0 connect http://127.0.0.1:8765 # x-release-please-version
```

In the browser, leave the username blank and use the token as the password.

## For agent and add-on authors

See [AGENTS.md](AGENTS.md).
