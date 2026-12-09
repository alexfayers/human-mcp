import assert from "node:assert/strict";
import { chmodSync, mkdtempSync, utimesSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { beforeEach, test } from "node:test";

const dir = mkdtempSync(join(tmpdir(), "human-mcp-pi-"));
const bin = join(dir, "human-mcp");
writeFileSync(bin, "#!/bin/sh\n");
chmodSync(bin, 0o755);
process.env.HUMAN_MCP_COMMAND = bin;
const { default: extension } = await import("./index.ts");

const details = { instructions: "steer", stamped_tools: [], wake_exit_code: 3 };
type Handler = (event: unknown, ctx: unknown) => unknown;
type Exec = { code: number; stdout: string; stderr: string };

function load(exec: () => Promise<Exec>) {
	const handlers = new Map<string, Handler>();
	let calls = 0;
	const pi = {
		registerMcpServer() {},
		on(name: string, handler: Handler) {
			handlers.set(name, handler);
		},
		exec() {
			calls++;
			return exec();
		},
	};
	extension(pi as never);
	const ctx = { ui: { notify() {} } };
	return {
		calls: () => calls,
		start: () => handlers.get("session_start")?.({}, ctx),
		async prompt() {
			const event = { systemPromptOptions: { sections: {} as Record<string, string> } };
			await handlers.get("before_agent_start")?.(event, ctx);
			return event.systemPromptOptions.sections["human-mcp"];
		},
	};
}

const described = async () => ({ code: 0, stdout: JSON.stringify(details), stderr: "" });
const never = () => new Promise<Exec>(() => undefined);

async function settle(promise: unknown) {
	return Promise.race([Promise.resolve(promise).then(() => "done"), new Promise((r) => setTimeout(r, 50, "pending"))]);
}

beforeEach(() => {
	process.env.XDG_CACHE_HOME = mkdtempSync(join(dir, "cache-"));
});

test("the first prompt waits for describe when nothing is cached", { timeout: 2000 }, async () => {
	const session = load(described);
	await session.start();
	assert.equal(await session.prompt(), "steer");
});

test("a later session uses the cached details without waiting for describe", { timeout: 2000 }, async () => {
	const first = load(described);
	await first.start();
	await first.prompt();
	const second = load(never);
	await second.start();
	assert.equal(await settle(second.prompt()), "done");
	assert.equal(await second.prompt(), "steer");
	assert.equal(second.calls(), 1);
});

test("a changed command ignores the cache and waits for describe", { timeout: 2000 }, async () => {
	const first = load(described);
	await first.start();
	await first.prompt();
	utimesSync(bin, new Date(), new Date(Date.now() + 60_000));
	const second = load(never);
	await second.start();
	assert.equal(await settle(second.prompt()), "pending");
});
