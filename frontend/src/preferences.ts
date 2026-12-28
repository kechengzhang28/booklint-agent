import { create } from "zustand";
export const defaults = {
	name: "本地用户",
	theme: "light",
	grid: false,
	shortcut: "enter",
	mode: "standard",
	expanded: false,
	main: "",
	child: "",
	compact: "",
	instructions: "",
};
export type Preferences = typeof defaults;
const key = "booklint.preferences.v1";
function read(): Preferences {
	try {
		const data = JSON.parse(localStorage.getItem(key) ?? "{}");
		return {
			...defaults,
			...Object.fromEntries(
				Object.entries(defaults)
					.filter(([field, value]) => typeof data?.[field] === typeof value)
					.map(([field]) => [field, data[field]]),
			),
		};
	} catch {
		return defaults;
	}
}
export const usePreferences = create<{
	values: Preferences;
	preview?: string;
	show: (value?: string) => void;
	save: (value: Preferences) => boolean;
}>((set) => ({
	values: read(),
	show: (preview) => set({ preview }),
	save: (values) => {
		set({ values, preview: undefined });
		try {
			localStorage.setItem(key, JSON.stringify(values));
			return true;
		} catch {
			return false;
		}
	},
}));
export function modelOptions(p: Preferences) {
	return {
		model_id: p.main || undefined,
		subagent_model_id: p.child || undefined,
		compression_model_id: p.compact || undefined,
		preferences: p.instructions.trim(),
	};
}
export const drafts = new Map<string, string>();
