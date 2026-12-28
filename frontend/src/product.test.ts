import { describe, expect, it } from "vitest";
import { defaults, modelOptions } from "./preferences";
import { format, stats } from "./Usage";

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
				estimated_usd: null,
			},
		};
		expect(format(stats([row]).total)).toBe("1B");
		expect(format(stats([row]).input)).toBe("950M");
		expect(format(stats([row]).cost, true)).toBe("未知");
		expect(stats([row, { ...row, usage: undefined }]).total).toBeNull();
		expect(
			stats([{ ...row, usage: { ...row.usage, estimated_usd: "0" } }]).cost,
		).toBe(0);
	});
});
