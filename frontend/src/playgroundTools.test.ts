import { expect, it } from "vitest";
import { canCommit, editFromHit, toolDefaults } from "./playgroundTools";

it("only allows the active successful preview for the same file, tool and arguments", () => {
	const preview = { ok: true, name: "edit", selection: 1, args: "batch" };
	expect(canCommit(preview, preview, 1, "edit", "batch")).toBe(true);
	expect(canCommit(preview, { ...preview }, 1, "edit", "batch")).toBe(false);
	expect(canCommit(preview, preview, 2, "edit", "batch")).toBe(false);
	expect(canCommit(preview, preview, 1, "diff", "batch")).toBe(false);
	expect(canCommit(preview, preview, 1, "edit", "new")).toBe(false);
	const failed = { ...preview, ok: false };
	expect(canCommit(failed, failed, 1, "edit", "batch")).toBe(false);
});
it("keeps source and paragraph locations distinct and pins the search version", () => {
	expect(
		editFromHit("base", {
			path: "a.css",
			line: 3,
			column: 0,
			match: "red",
			context: "css",
		}),
	).toEqual({
		expected_version: "base",
		changes: [
			{
				path: "a.css",
				line: 3,
				column: 0,
				original: "red",
				replacement: "red",
			},
		],
	});
	expect(
		editFromHit("book", {
			spine_index: 2,
			paragraph: 4,
			start: 0,
			original: "风",
			context: "风声",
		}),
	).toEqual({
		expected_version: "book",
		changes: [
			{
				spine_index: 2,
				paragraph: 4,
				start: 0,
				original: "风",
				replacement: "风",
			},
		],
	});
});
it("initializes an edit on the current book version", () => {
	expect(toolDefaults("edit", "v2")).toMatchObject({ expected_version: "v2" });
	expect(toolDefaults("diff")).toEqual({});
});
