import { describe, expect, it } from "vitest";
import { defaults, modelOptions } from "./preferences";
import { breakdown, format, stats } from "./Usage";

describe("product controls", () => {
	it("defers unset roles to the configured model pool", () => {
		expect(modelOptions(defaults)).toEqual({
			model_id: undefined,
			subagent_model_id: undefined,
			compression_model_id: undefined,
			preferences: "",
		});
		expect(
			modelOptions({
				...defaults,
				main: "m",
				child: "c",
				compact: "z",
				instructions: "  保留  ",
			}),
		).toEqual({
			model_id: "m",
			subagent_model_id: "c",
			compression_model_id: "z",
			preferences: "保留",
		});
	});
	it("compacts large totals and preserves unknown values", () => {
		const row = {
			id: "1",
			session_id: "s",
			title: "example",
			created_at: "",
			model_id: "m",
			tools: 2,
			usage: {
				calls: 2,
				input_tokens: "950000000",
				output_tokens: "50000000",
			},
		};
		const main = { ...row.usage, cache_read: 120, reasoning: 32 };
		const grouped = breakdown([
			{ ...row, usage: { ...main, roles: { main } } },
			row,
		]);
		expect([...grouped.keys()]).toEqual(["主 Agent", "未分类"]);
		expect(stats(grouped.get("主 Agent") ?? [])).toMatchObject({
			cacheRead: 120,
			reasoning: 32,
			total: 1000000000,
		});
		expect(format(stats([row]).total)).toBe("1B");
		expect(format(stats([row]).input)).toBe("950M");
		const partial = {
			...row,
			usage: {
				calls: 2,
				input_tokens: null,
				output_tokens: null,
				known_input_tokens: 12,
				known_output_tokens: 5,
				missing_calls: 1,
			},
		};
		expect(stats([row, partial])).toMatchObject({
			total: 1000000017,
			missing: 1,
		});
		expect(stats([{ ...row, usage: undefined }]).total).toBeNull();
	});
});
