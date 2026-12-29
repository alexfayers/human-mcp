// Connects pi to human-mcp and wakes the agent when the human answers a task.
// Env: HUMAN_MCP_COMMAND (default "uvx human-mcp@<release>"), XDG_CACHE_HOME (where the describe output is cached)
import { spawn } from "node:child_process";
import { mkdirSync, readFileSync, realpathSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { delimiter, dirname, join } from "node:path";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const NAME = "human-mcp";
const SERVER = "human";
const TOOL_PREFIX = `mcp__${SERVER}__`;
const [COMMAND, ...ARGS] = (process.env.HUMAN_MCP_COMMAND ?? "uvx human-mcp@1.0.0").split(" "); // x-release-please-version

type AddOnDetails = { instructions: string; stamped_tools: string[]; wake_exit_code: number };
type McpResult = { structuredContent?: { structuredContent?: { id?: string } } };

function cachePath(): string {
	return join(process.env.XDG_CACHE_HOME || join(homedir(), ".cache"), NAME, "pi-describe.json");
}

// The command line plus the resolved binary's path, size and mtime, so a reinstall misses the cache.
function commandKey(): string | undefined {
	const dirs = COMMAND.includes("/") ? [""] : (process.env.PATH ?? "").split(delimiter);
	for (const dir of dirs) {
		try {
			const path = realpathSync(dir ? join(dir, COMMAND) : COMMAND);
			const stat = statSync(path);
			if (stat.isFile()) return JSON.stringify([COMMAND, ARGS, path, stat.size, stat.mtimeMs]);
		} catch {}
	}
	return undefined;
}

function readCache(key: string | undefined): AddOnDetails | undefined {
	if (!key) return undefined;
	try {
		const cached = JSON.parse(readFileSync(cachePath(), "utf8")) as { key?: string; details?: AddOnDetails };
		return cached.key === key ? cached.details : undefined;
	} catch {
		return undefined;
	}
}

function writeCache(key: string | undefined, details: AddOnDetails) {
	if (!key) return;
	try {
		mkdirSync(dirname(cachePath()), { recursive: true });
		writeFileSync(cachePath(), JSON.stringify({ key, details }));
	} catch {}
}

function watch(toolName: string, result: unknown, wakeExitCode: number, signal: AbortSignal): Promise<string | undefined> {
	return new Promise((resolve) => {
		const child = spawn(COMMAND, [...ARGS, "watch"], { detached: true, stdio: ["pipe", "ignore", "pipe"] });
		const stop = () => {
			try {
				if (child.pid) process.kill(-child.pid);
			} catch {}
		};
		signal.addEventListener("abort", stop, { once: true });
		let wake = "";
		child.stderr.on("data", (chunk) => (wake += chunk));
		child.stdin.on("error", () => undefined);
		child.on("error", () => resolve(undefined));
		child.on("close", (code) => {
			signal.removeEventListener("abort", stop);
			resolve(code === wakeExitCode ? wake.trim() : undefined);
		});
		child.stdin.end(JSON.stringify({ tool_name: toolName, tool_response: result }));
	});
}

export default function (pi: ExtensionAPI) {
	pi.registerMcpServer(SERVER, { command: COMMAND, args: [...ARGS, "stdio"], env: { HUMAN_MCP_WAKES: "1" } });

	let details: AddOnDetails | undefined;
	let describing: Promise<void> | undefined;
	const watches = new Map<string, AbortController>();

	function stopWatching(taskId: string | undefined) {
		if (!taskId) return;
		watches.get(taskId)?.abort();
		watches.delete(taskId);
	}

	async function wakeWhenAnswered(toolName: string, taskId: string, result: unknown) {
		if (!details) return;
		stopWatching(taskId);
		const controller = new AbortController();
		watches.set(taskId, controller);
		const wake = await watch(toolName, result, details.wake_exit_code, controller.signal);
		if (watches.get(taskId) !== controller) return;
		watches.delete(taskId);
		if (wake)
			pi.sendMessage(
				{ customType: NAME, content: wake, display: true },
				{ triggerTurn: true, deliverAs: "followUp" },
			);
	}

	// Uses the cached details at once and refreshes them in the background, so pi starts without waiting.
	pi.on("session_start", (_event, ctx) => {
		const key = commandKey();
		details = readCache(key);
		describing = describe(key, ctx).catch(() => undefined);
	});

	async function describe(key: string | undefined, ctx: { ui: { notify(message: string, type: "warning"): void } }) {
		const described = await pi.exec(COMMAND, [...ARGS, "describe"]);
		if (described.code === 0) {
			details = JSON.parse(described.stdout) as AddOnDetails;
			writeCache(key, details);
		} else if (!details) {
			const reason = described.stderr.includes("ENOENT")
				? `\`${COMMAND}\` not found on PATH. Install uv or set \`HUMAN_MCP_COMMAND\`.`
				: described.stderr;
			ctx.ui.notify(`${NAME}: describe failed, so the agent gets no human-mcp instructions, tool calls are not stamped with the session and answers will not wake it. ${reason}`, "warning");
		}
	}

	pi.on("before_agent_start", async (event) => {
		if (!details) await describing;
		if (details) event.systemPromptOptions.sections[NAME] = details.instructions;
	});

	pi.on("tool_call", (event, ctx) => {
		if (!details?.stamped_tools.some((tool) => event.toolName === TOOL_PREFIX + tool)) return;
		const session = ctx.sessionManager;
		Object.assign(event.input, { session: session.getSessionId(), session_label: session.getSessionName() });
	});

	pi.on("tool_execution_start", (event) => {
		if (event.toolName.startsWith(TOOL_PREFIX)) stopWatching((event.args as { task_id?: string }).task_id);
	});

	pi.on("tool_execution_end", (event) => {
		const taskId = (event.result as McpResult | undefined)?.structuredContent?.structuredContent?.id;
		if (event.toolName.startsWith(TOOL_PREFIX) && taskId) void wakeWhenAnswered(event.toolName, taskId, event.result);
	});

	pi.on("session_shutdown", () => {
		for (const controller of watches.values()) controller.abort();
		watches.clear();
	});
}
