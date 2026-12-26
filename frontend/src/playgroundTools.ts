export type SourceHit = {
	path: string;
	line: number;
	column: number;
	match: string;
	context: string;
};
export type Hit = {
	spine_index: number;
	paragraph: number;
	start: number;
	original: string;
	context: string;
};

export function toolDefaults(name: string, version = ""): object {
	switch (name) {
		case "edit":
			return {
				expected_version: version,
				changes: [
					{
						spine_index: 1,
						paragraph: 1,
						start: 0,
						original: "",
						replacement: "",
					},
				],
			};
		case "read":
			return { spine_index: 1, start: 1, limit: 10 };
		case "list":
			return { view: "spine", offset: 0, limit: 20 };
		case "search":
			return { query: "", scope: "content", offset: 0, limit: 20 };
		case "check":
			return { severity: "all", offset: 0, limit: 20 };
		default:
			return {};
	}
}

export function editFromHit(version: string, hit: Hit | SourceHit) {
	const location =
		"line" in hit
			? {
					path: hit.path,
					line: hit.line,
					column: hit.column,
					original: hit.match,
				}
			: {
					spine_index: hit.spine_index,
					paragraph: hit.paragraph,
					start: hit.start,
					original: hit.original,
				};
	return {
		expected_version: version,
		changes: [{ ...location, replacement: location.original }],
	};
}

type Preview = { ok: boolean; name: string; args: string; selection: number };
export function canCommit(
	preview: Preview | undefined,
	active: Preview | undefined,
	selection: number,
	tool: string | undefined,
	args: string,
) {
	return (
		!!preview &&
		preview.ok &&
		preview === active &&
		preview.name === "edit" &&
		tool === "edit" &&
		preview.args === args &&
		preview.selection === selection
	);
}
