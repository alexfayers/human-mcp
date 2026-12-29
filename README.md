# human-mcp

Agents send you the stuff they can't do themselves, like running a query or reviewing a PR.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/inbox-dark.png">
  <img src="docs/images/inbox-light.png" alt="The human-mcp inbox showing a task to run a SQL query, with a chat button, a Done button and options to do it yourself, skip it or say you cannot do it" width="680">
</picture>

## Quick start

### With Docker

Needs [Docker](https://docs.docker.com/get-started/get-docker/) and [uv](https://docs.astral.sh/uv/getting-started/installation/).

1. Start the inbox and show its token:

   ```sh
   git clone https://github.com/alexfayers/human-mcp
   cd human-mcp
   docker compose up -d
   docker compose exec human-mcp human-mcp token
   ```

2. Connect to it, and paste the token when asked:

   <!-- x-release-please-start-version -->
   ```sh
   uvx human-mcp@0.3.0 connect http://127.0.0.1:8765
   ```
   <!-- x-release-please-end -->

### Without Docker

Install [uv](https://docs.astral.sh/uv/getting-started/installation/).

### Then, for both

1. Add the plugin.

   Claude Code:

   ```sh
   claude plugin marketplace add alexfayers/human-mcp
   claude plugin install human-mcp@human-mcp
   ```

   pi:

   ```sh
   pi install git:github.com/alexfayers/human-mcp
   ```

   <!-- x-release-please-start-version -->
   Other agents: add an MCP server named `human` that runs `uvx human-mcp@0.3.0 stdio`.
   <!-- x-release-please-end -->

2. Start your agent and open [http://127.0.0.1:8765/](http://127.0.0.1:8765/). With Docker, leave the username blank and use the token as the password.

## Use the inbox

Answer each task with Done, Do it yourself, Not now or Can't do this.

- Ask for more info with the chat button at the top right of the task. The agent answers or changes the task. Each of your messages shows Sent, then Seen once the agent reads it.
- Can't do this tells agents to stop asking for that kind of task.
- Do it yourself tells the agent to do the task itself. If it works, the agent saves that kind of task under "Do it yourself" and stops asking.
- Not now skips the task. The agent doesn't file it again unless you ask.
- Done saves that kind of task under "I can do this".
- Each task shows who acts next, such as "The agent is waiting for you".
- Recent lists answered tasks with the button you used.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/task-form-dark.png">
  <img src="docs/images/task-form-light.png" alt="A task with typed answer fields: a yes or no question, a verdict list and a comments box" width="680">
</picture>

The chat opens beside the task:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/ask-dark.png">
  <img src="docs/images/ask-light.png" alt="A task with its chat open beside it: a question marked Seen, the agent's answer, and a box to send another message" width="680">
</picture>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/recent-dark.png">
  <img src="docs/images/recent-light.png" alt="The Recent tab listing answered tasks, each with the button used, such as Done, Not now or Can't do this" width="680">
</picture>

Under "Capabilities", add notes for agents on each kind of task. Add required items, which agents must include, to the ones under "I can do this". Use "Add one" to save a kind of task yourself.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/capabilities-dark.png">
  <img src="docs/images/capabilities-light.png" alt="The Capabilities tab listing kinds of task under I can do this, each with a notes box and required items, under Can't do this, and the Add one form" width="680">
</picture>

## Notifications

With Docker:

```sh
HUMAN_MCP_NOTIFY_WEBHOOK=https://hooks.slack.com/services/... \
HUMAN_MCP_NOTIFY_WEBHOOK_BODY='{"text": "{title} {url}"}' \
docker compose up -d
```

Without Docker, in `~/.config/human-mcp/config.toml`:

```toml
notify_webhook = "https://hooks.slack.com/services/..."
notify_webhook_body = { text = "{title} {url}" }
```

<details>
<summary>Other webhook bodies and a local command</summary>

| Target | Setting |
| --- | --- |
| Discord | `notify_webhook_body = { content = "{title} {url}" }` |
| ntfy | `notify_webhook = "https://ntfy.sh"` and `notify_webhook_body = { topic = "mytopic", title = "{title}", click = "{url}" }` |
| Desktop | `notify_command = ["notify-send", "{title}", "{url}"]` |

</details>

## Updates

human-mcp checks PyPI once a day for a newer release, and asks the agent to tell you when there is one.

## Config

Keys go in `~/.config/human-mcp/config.toml`, or as `HUMAN_MCP_<KEY>` environment variables. All are optional.

| Key | Default |
| --- | --- |
| `human` | your login name |
| `port` | `8765` |
| `public_url` | none |
| `default_ttl_hours` | `24` |
| `notify_batch_seconds` | `60` |

See [config.py](packages/human-mcp/src/human_mcp/config.py) for every key.

## Remote use

On the server:

```sh
export HUMAN_MCP_HOST=0.0.0.0
```

<!-- x-release-please-start-version -->
```sh
uvx human-mcp@0.3.0 remote
```
<!-- x-release-please-end -->

In another shell:

<!-- x-release-please-start-version -->
```sh
uvx human-mcp@0.3.0 token
```
<!-- x-release-please-end -->

On each agent's host:

<!-- x-release-please-start-version -->
```sh
uvx human-mcp@0.3.0 connect https://inbox.example.com
```
<!-- x-release-please-end -->

`connect` asks for the token. To skip the prompt, set `HUMAN_MCP_TOKEN` instead.

Or connect Claude Code without the plugin:

```sh
claude mcp add --transport http human https://inbox.example.com/mcp --header "Authorization: Bearer <token>"
```

Use a TLS proxy on untrusted networks, and set `public_url` to its address.

## Development

Run the inbox from your checkout on [http://127.0.0.1:8767/](http://127.0.0.1:8767/), with its own data. Set `HUMAN_MCP_DEV_PORT` to use another port.

```sh
docker compose -p human-mcp-dev -f compose.yaml -f compose.dev.yaml up --watch
```

To show its token:

```sh
docker compose -p human-mcp-dev -f compose.yaml -f compose.dev.yaml exec human-mcp human-mcp token
```

## For agent and add-on authors

See [AGENTS.md](AGENTS.md).

## License

[LICENSE](LICENSE)