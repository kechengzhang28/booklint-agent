import { afterEach, expect, it, vi } from "vitest";
import { checkHealth } from "./health";

afterEach(() => {
	vi.unstubAllGlobals();
});
it("recognizes BookLint", async () => {
	vi.stubGlobal("fetch", async () =>
		Response.json({ service: "booklint-agent", status: "ok" }),
	);
	expect(await checkHealth()).toBe("booklint-agent");
});
it("rejects unrelated services", async () => {
	vi.stubGlobal("fetch", async () => Response.json({ status: "ok" }));
	await expect(checkHealth()).rejects.toThrow();
});
