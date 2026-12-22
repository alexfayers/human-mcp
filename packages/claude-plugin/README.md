# Claude plugin

Adds human-mcp hooks to Claude Code. They stamp each task with the session and wake the agent when the human answers.

## Auto mode

The stamp hook changes a tool call's input and does not set `permissionDecision`. In [auto mode](https://code.claude.com/docs/en/permission-modes.md#eliminate-prompts-with-auto-mode), Claude Code can deny such a call with "a hook changed this call's input after auto mode reviewed it". Claude can then repeat the call, and the second call runs. See [PreToolUse `updatedInput` in auto mode](https://code.claude.com/docs/en/hooks.md).
