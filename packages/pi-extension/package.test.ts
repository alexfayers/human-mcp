import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import { test } from "node:test";

const root = new URL("../../", import.meta.url);
const manifest = JSON.parse(readFileSync(new URL("package.json", root), "utf8"));

test("every pi extension path exists", () => {
	assert.ok(manifest.pi.extensions.length > 0);
	for (const path of manifest.pi.extensions) {
		assert.ok(existsSync(new URL(path, root)), path);
	}
});

const pyproject = readFileSync(new URL("packages/human-mcp/pyproject.toml", root), "utf8");
const version = pyproject.match(/^version = "(.+)"$/m)?.[1];
const pin = `human-mcp@${version}`;
const config = JSON.parse(readFileSync(new URL("release-please-config.json", root), "utf8"));
const extraPaths: string[] = config.packages["."]["extra-files"].map((file: string | { path: string }) =>
	typeof file === "string" ? file : file.path,
);

function hookArgs(): string[][] {
	const hooks = JSON.parse(readFileSync(new URL("packages/claude-plugin/hooks/hooks.json", root), "utf8")).hooks;
	return Object.values<{ hooks: { command: string; args: string[] }[] }[]>(hooks).flatMap((groups) =>
		groups.flatMap((group) => group.hooks.map((hook) => [hook.command, ...hook.args])),
	);
}

test("the Claude plugin runs the pinned release through uvx", () => {
	const server = JSON.parse(readFileSync(new URL("packages/claude-plugin/.mcp.json", root), "utf8")).mcpServers.human;
	assert.deepEqual([server.command, ...server.args], ["uvx", pin, "stdio"]);
	for (const [command, spec] of hookArgs()) assert.deepEqual([command, spec], ["uvx", pin]);
});

test("the pi extension defaults to the pinned release through uvx", () => {
	const source = readFileSync(new URL("packages/pi-extension/index.ts", root), "utf8");
	assert.ok(source.includes(`"uvx ${pin}"`));
});

test("release-please bumps every pinned file", () => {
	for (const path of [
		"packages/claude-plugin/.mcp.json",
		"packages/claude-plugin/hooks/hooks.json",
		"packages/pi-extension/index.ts",
		"README.md",
	]) {
		assert.ok(extraPaths.includes(path), path);
	}
});
