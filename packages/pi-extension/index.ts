// Connects pi to human-mcp and wakes the agent when the human answers a task.
// Env: HUMAN_MCP_COMMAND (default "uvx human-mcp")
import { setTimeout as sleep } from "node:timers/promises";
import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

const NAME = "human-mcp";
const SERVER = "human";
const TOOL_PREFIX = `mcp__${SERVER}__`;
const [COMMAND, ...ARGS] = (process.env.HUMAN_MCP_COMMAND ?? "uvx human-mcp").split(" ");
const STAMPED = ["list_human_capabilities", "request_human"].map((tool) => TOOL_PREFIX + tool);
const RETRY_MS = 5000;
const NOT_FOUND = 404;

type Task = { id: string; status: string; needs_agent: boolean };
type Waited = Task & { wake: string | null };
type AddOnDetails = { instructions: string; task_url: string };
type McpResult = { structuredContent?: { structuredContent?: Partial<Task> } };

function taskIn(result: unknown): Task | undefined {
	const task = (result as McpResult | undefined)?.structuredContent?.structuredContent;
	return task?.id && task.status && task.needs_agent !== undefined ? (task as Task) : undefined;
}

export default function (pi: ExtensionAPI) {
	pi.registerMcpServer(SERVER, { command: COMMAND, args: [...ARGS, "stdio"], env: { HUMAN_MCP_WAKES: "1" } });

	let details: AddOnDetails | undefined;
	const polls = new Map<string, AbortController>();

	function stopPolling(taskId: string | undefined) {
		if (!taskId) return;
		polls.get(taskId)?.abort();
		polls.delete(taskId);
	}

	async function poll(url: string, signal: AbortSignal): Promise<Waited | undefined> {
		while (!signal.aborted) {
			try {
				const response = await fetch(url, { signal });
				if (response.status === NOT_FOUND) return undefined;
				if (response.ok) {
					const task = (await response.json()) as Waited;
					if (task.needs_agent) return task;
					continue;
				}
			} catch {}
			await sleep(RETRY_MS, undefined, { signal }).catch(() => undefined);
		}
		return undefined;
	}

	async function wakeWhenAnswered(taskId: string) {
		if (!details) return;
		stopPolling(taskId);
		const controller = new AbortController();
		polls.set(taskId, controller);
		const task = await poll(details.task_url.replace("{id}", taskId), controller.signal);
		if (polls.get(taskId) !== controller) return;
		polls.delete(taskId);
		if (task?.wake)
			pi.sendMessage(
				{ customType: NAME, content: task.wake, display: true },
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
		if (!STAMPED.includes(event.toolName)) return;
		const session = ctx.sessionManager;
		Object.assign(event.input, { session: session.getSessionId(), session_label: session.getSessionName() });
	});

	pi.on("tool_execution_start", (event) => {
		if (event.toolName.startsWith(TOOL_PREFIX)) stopPolling((event.args as { task_id?: string }).task_id);
	});

	pi.on("tool_execution_end", (event) => {
		const task = event.toolName.startsWith(TOOL_PREFIX) ? taskIn(event.result) : undefined;
		if (task && !task.needs_agent) void wakeWhenAnswered(task.id);
	});

	pi.on("session_shutdown", () => {
		for (const controller of polls.values()) controller.abort();
		polls.clear();
	});
}
