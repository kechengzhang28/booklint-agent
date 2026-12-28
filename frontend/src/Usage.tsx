import { useQuery } from "@tanstack/react-query";
import { Segmented, Select, Tooltip } from "antd";
import { useState } from "react";

type Row = {
	id: string;
	session_id: string;
	title: string;
	created_at: string;
	model_id: string;
	tools: number;
	usage?: {
		calls: number;
		input_tokens: string | null;
		output_tokens: string | null;
		estimated_usd: string | null;
	};
};
const units = new Intl.NumberFormat("en", {
	notation: "compact",
	maximumFractionDigits: 2,
});
function sum(
	rows: Row[],
	key: "input_tokens" | "output_tokens" | "estimated_usd" | "calls",
) {
	if (rows.some((r) => r.usage?.[key] == null)) return null;
	return rows.reduce((n, r) => n + Number(r.usage?.[key]), 0);
}
export function stats(rows: Row[]) {
	const input = sum(rows, "input_tokens"),
		output = sum(rows, "output_tokens");
	return {
		input,
		output,
		total: input === null || output === null ? null : input + output,
		cost: sum(rows, "estimated_usd"),
		calls: sum(rows, "calls"),
		tools: rows.reduce((n, r) => n + r.tools, 0),
	};
}
export function format(value: number | null, usd = false) {
	if (value === null) return "未知";
	return usd ? `$${value.toFixed(4)}` : units.format(value);
}
export function Usage({ go }: { go: (id: string) => void }) {
	const [days, setDays] = useState(7);
	const [metric, setMetric] = useState("Token");
	const [view, setView] = useState("对话");
	const query = useQuery<Row[]>({
		queryKey: ["usage"],
		queryFn: async () => {
			const r = await fetch("/api/sessions/usage");
			if (!r.ok) throw Error("无法读取用量");
			return r.json();
		},
		retry: false,
	});
	const dates = Array.from({ length: days }, (_, i) => {
		const d = new Date();
		d.setDate(d.getDate() - days + 1 + i);
		return d.toLocaleDateString("sv-SE");
	});
	const day = (r: Row) => new Date(r.created_at).toLocaleDateString("sv-SE");
	const rows = query.data?.filter((r) => day(r) >= dates[0]) ?? [];
	const total = stats(rows);
	const cost = metric === "费用";
	const points = dates.map((date) => {
		const data = stats(rows.filter((r) => day(r) === date));
		return cost ? data.cost : data.total;
	});
	const peak = Math.max(...points.map((x) => x ?? 0), 0.000001);
	const groups = new Map<string, Row[]>();
	for (const row of rows) {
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
					["总 Token", format(total.total)],
					["输入 / 输出", `${format(total.input)} / ${format(total.output)}`],
					["模型调用", format(total.calls)],
					["预估费用", format(total.cost, true)],
				].map(([name, value]) => (
					<div key={name}>
						<small>{name}</small>
						<strong>{value}</strong>
					</div>
				))}
			</div>
			<div className="plot">
				<div className="toolbar">
					<strong>消耗趋势</strong>
					<Segmented
						options={["Token", "费用"]}
						value={metric}
						onChange={setMetric}
					/>
				</div>
				<div className="bars">
					{(!rows.length ||
						(!points.some((n) => n !== null && n > 0) &&
							points.some((n) => n === null))) && (
						<span className="chartNotice">
							{!rows.length
								? "暂无已完成的任务"
								: cost
									? "未配置价格，暂时无法展示费用趋势"
									: "模型未返回完整用量"}
						</span>
					)}
					{points.map((value, i) => (
						<Tooltip
							title={`${dates[i]} · ${cost ? format(value, true) : (value?.toLocaleString() ?? "未知")}`}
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
				{cost && total.cost === null && (
					<small>部分模型缺少价格或用量记录，无法计算完整费用。</small>
				)}
			</div>
			<div className="toolbar">
				<strong>用量明细</strong>
				<Segmented
					options={["对话", "主模型", "日期"]}
					value={view}
					onChange={setView}
				/>
			</div>
			<div className="usageTable">
				<table>
					<thead>
						<tr>
							{[view, "任务", "调用", "主工具", "Token", "费用"].map(
								(label) => (
									<th key={label}>{label}</th>
								),
							)}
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
									<td>{s.tools}</td>
									<td title={s.total?.toLocaleString()}>{format(s.total)}</td>
									<td>{format(s.cost, true)}</td>
								</tr>
							);
						})}
					</tbody>
				</table>
			</div>
			{!rows.length && <p>这个时间段没有已完成的任务。</p>}
			<small>
				按任务创建日期统计现有对话的已完成任务。模型用量含子任务和压缩，主工具为主
				Agent 的工具调用记录。删除对话后对应数据不再计入。
			</small>
		</section>
	);
}
