// Connects pi to human-mcp and wakes the agent when the human answers a task.
// Env: HUMAN_MCP_COMMAND (default "uvx human-mcp")
import { spawn } from "node:child_process";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const NAME = "human-mcp";
const SERVER = "human";
const TOOL_PREFIX = `mcp__${SERVER}__`;
const [COMMAND, ...ARGS] = (process.env.HUMAN_MCP_COMMAND ?? "uvx human-mcp").split(" ");
const WAKE_EXIT_CODE = 2;

type AddOnDetails = { instructions: string; stamped_tools: string[] };
type McpResult = { structuredContent?: { structuredContent?: { id?: string } } };

function watch(result: unknown, signal: AbortSignal): Promise<string | undefined> {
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
			resolve(code === WAKE_EXIT_CODE ? wake.trim() : undefined);
		});
		child.stdin.end(JSON.stringify({ tool_response: result }));
	});
}

export default function (pi: ExtensionAPI) {
	pi.registerMcpServer(SERVER, { command: COMMAND, args: [...ARGS, "stdio"], env: { HUMAN_MCP_WAKES: "1" } });

	let details: AddOnDetails | undefined;
	const watches = new Map<string, AbortController>();

	function stopWatching(taskId: string | undefined) {
		if (!taskId) return;
		watches.get(taskId)?.abort();
		watches.delete(taskId);
	}

	async function wakeWhenAnswered(taskId: string, result: unknown) {
		stopWatching(taskId);
		const controller = new AbortController();
		watches.set(taskId, controller);
		const wake = await watch(result, controller.signal);
		if (watches.get(taskId) !== controller) return;
		watches.delete(taskId);
		if (wake)
			pi.sendMessage(
				{ customType: NAME, content: wake, display: true },
				{ triggerTurn: true, deliverAs: "followUp" },
			);
	}

	pi.on("session_start", async (_event, ctx) => {
		const described = await pi.exec(COMMAND, [...ARGS, "describe"]);
		if (described.code === 0) details = JSON.parse(described.stdout) as AddOnDetails;
		else ctx.ui.notify(`${NAME}: describe failed, so tasks will not wake the agent. ${described.stderr}`, "warning");
	});

	pi.on("before_agent_start", (event) => {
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
		if (event.toolName.startsWith(TOOL_PREFIX) && taskId) void wakeWhenAnswered(taskId, event.result);
	});

	pi.on("session_shutdown", () => {
		for (const controller of watches.values()) controller.abort();
		watches.clear();
	});
}
