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
