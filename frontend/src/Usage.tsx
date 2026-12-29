import { useQuery } from "@tanstack/react-query";
import { Segmented, Select, Tooltip } from "antd";
import { useState } from "react";

export type Counts = {
	calls: number;
	input_tokens: number | string | null;
	output_tokens: number | string | null;
	known_input_tokens?: number | null;
	known_output_tokens?: number | null;
	missing_calls?: number;
	cache_read?: number | null;
	cache_creation?: number | null;
	reasoning?: number | null;
};
type Role = "main" | "subagent" | "compression";
const labels: Record<Role, string> = {
	main: "主 Agent",
	subagent: "子 Agent",
	compression: "上下文压缩",
};
type Row = {
	id: string;
	session_id: string;
	status?: string;
	title: string;
	created_at: string;
	model_id: string;
	tools: number;
	usage?: Counts & { roles?: Partial<Record<Role, Counts>> };
};
const units = new Intl.NumberFormat("en", {
	notation: "compact",
	maximumFractionDigits: 2,
});
function known(rows: Row[], key: "input_tokens" | "output_tokens") {
	const values = rows.map(
		({ usage }) =>
			usage?.[key] ??
			usage?.[
				key === "input_tokens" ? "known_input_tokens" : "known_output_tokens"
			],
	);
	if (rows.length && values.every((v) => v == null)) return null;
	return values.reduce<number>((sum, v) => sum + Number(v ?? 0), 0);
}
function detail(
	rows: Row[],
	key: "cache_read" | "cache_creation" | "reasoning",
) {
	if (!rows.length || rows.some((r) => r.usage?.[key] == null)) return null;
	return rows.reduce((n, r) => n + Number(r.usage?.[key]), 0);
}
export function stats(rows: Row[]) {
	const input = known(rows, "input_tokens"),
		output = known(rows, "output_tokens");
	const missing = rows.reduce(
		(n, { usage }) =>
			n +
			(usage?.missing_calls ??
				(usage?.input_tokens == null || usage.output_tokens == null
					? (usage?.calls ?? 1)
					: 0)),
		0,
	);
	return {
		input,
		output,
		missing,
		total:
			input === null && output === null ? null : (input ?? 0) + (output ?? 0),
		calls: rows.reduce((n, r) => n + (r.usage?.calls ?? 0), 0),
		cacheRead: detail(rows, "cache_read"),
		cacheWrite: detail(rows, "cache_creation"),
		reasoning: detail(rows, "reasoning"),
		tools: rows.reduce((n, r) => n + r.tools, 0),
	};
}
export function breakdown(rows: Row[]) {
	const groups = new Map<string, Row[]>();
	for (const row of rows) {
		const roles = row.usage?.roles;
		if (!roles) {
			const legacy = groups.get("未分类") ?? [];
			legacy.push(row);
			groups.set("未分类", legacy);
			continue;
		}
		for (const role of Object.keys(labels) as Role[]) {
			const usage = roles[role];
			if (!usage) continue;
			const name = labels[role];
			const group = groups.get(name) ?? [];
			group.push({ ...row, usage });
			groups.set(name, group);
		}
	}
	return groups;
}
export function format(value: number | null) {
	if (value === null) return "未知";
	return units.format(value);
}
export function Usage({ go }: { go: (id: string) => void }) {
	const [days, setDays] = useState(7);
	const [view, setView] = useState("对话");
	const query = useQuery<Row[]>({
		queryKey: ["usage"],
		queryFn: async () => {
			const r = await fetch("/api/sessions/usage");
			if (!r.ok) throw Error("无法读取用量");
			return r.json();
		},
		retry: false,
		refetchInterval: (q) =>
			q.state.data?.some((row) => row.status === "running") ? 5000 : false,
	});
	const dates = Array.from({ length: days }, (_, i) => {
		const d = new Date();
		d.setDate(d.getDate() - days + 1 + i);
		return d.toLocaleDateString("sv-SE");
	});
	const day = (r: Row) => new Date(r.created_at).toLocaleDateString("sv-SE");
	const rows = query.data?.filter((r) => day(r) >= dates[0]) ?? [];
	const total = stats(rows);
	const points = dates.map((date) => {
		const data = stats(rows.filter((r) => day(r) === date));
		return data.total;
	});
	const peak = Math.max(...points.map((x) => x ?? 0), 0.000001);
	const groups = view === "角色" ? breakdown(rows) : new Map<string, Row[]>();
	for (const row of view === "角色" ? [] : rows) {
		const key =
			view === "对话"
				? row.session_id
				: view === "日期"
					? day(row)
					: row.model_id;
		const group = groups.get(key) ?? [];
		group.push(row);
		groups.set(key, group);
	}
	if (query.isError) return <p role="alert">{query.error.message}</p>;
	if (query.isPending) return <p>正在读取用量…</p>;
	return (
		<section className="usage">
			<div className="toolbar">
				<strong>用量概览</strong>
				<Select
					value={days}
					onChange={setDays}
					options={[1, 7, 30].map((value) => ({
						value,
						label: value === 1 ? "今天" : `近 ${value} 天`,
					}))}
				/>
			</div>
			<div className="metrics">
				{[
					[total.missing ? "已知 Token" : "总 Token", format(total.total)],
					["输入 Token", format(total.input)],
					["输出 Token", format(total.output)],
					["模型调用", format(total.calls)],
				].map(([name, value]) => (
					<div key={name}>
						<small>{name}</small>
						<strong>{value}</strong>
					</div>
				))}
			</div>
			{rows.length > 0 && (
				<small>
					缓存读取 {format(total.cacheRead)} · 缓存写入{" "}
					{format(total.cacheWrite)} · 推理 {format(total.reasoning)} Token ·
					主工具调用 {total.tools} 次
				</small>
			)}
			{total.missing > 0 && (
				<small>
					有 {total.missing} 次调用的用量不完整。统计和趋势仅包含已返回的
					Token，明细中的 * 表示数据不完整。
				</small>
			)}
			<div className="plot">
				<div className="toolbar">
					<strong>Token 消耗趋势</strong>
				</div>
				<div className="bars">
					{(!rows.length ||
						(!points.some((n) => n !== null && n > 0) &&
							points.some((n) => n === null))) && (
						<span className="chartNotice">
							{!rows.length ? "暂无模型调用" : "模型未返回完整用量"}
						</span>
					)}
					{points.map((value, i) => (
						<Tooltip
							title={`${dates[i]} · ${value?.toLocaleString() ?? "未知"}`}
							key={dates[i]}
						>
							<div>
								<span
									style={{
										height: `${Math.max(1, ((value ?? 0) / peak) * 100)}%`,
										opacity: value ? 1 : 0.15,
									}}
								/>
								<small>
									{days < 10 || i % 5 === 0 ? dates[i].slice(5) : ""}
								</small>
							</div>
						</Tooltip>
					))}
				</div>
			</div>
			<div className="toolbar">
				<strong>用量明细</strong>
				<Segmented
					options={["对话", "主模型", "角色", "日期"]}
					value={view}
					onChange={setView}
				/>
			</div>
			<div className="usageTable">
				<table>
					<thead>
						<tr>
							{[view, "任务", "调用", "输入", "输出", "Token"].map((label) => (
								<th key={label}>{label}</th>
							))}
						</tr>
					</thead>
					<tbody>
						{[...groups].map(([key, items]) => {
							const s = stats(items);
							return (
								<tr key={key}>
									<td>
										{view === "对话" ? (
											<button type="button" onClick={() => go(key)}>
												{items[0].title}
											</button>
										) : (
											key
										)}
									</td>
									<td>{items.length}</td>
									<td>{s.calls ?? "未知"}</td>
									<td>{format(s.input)}</td>
									<td>{format(s.output)}</td>
									<td title={s.total?.toLocaleString()}>
										{format(s.total)}
										{s.missing ? " *" : ""}
									</td>
								</tr>
							);
						})}
					</tbody>
				</table>
			</div>
			{!rows.length && <p>这个时间段没有模型调用。</p>}
			<small>
				按任务创建日期统计保留对话中的模型调用，包含中断任务。角色按调用用途划分，同一任务可涉及多个角色。删除对话后对应数据不再计入。
			</small>
		</section>
	);
}
