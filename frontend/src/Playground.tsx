import { useQuery } from "@tanstack/react-query";
import { Button, Input } from "antd";
import { useState } from "react";
import "./playground.css";

type Tool = { name: string; description: string; schema: object };
type Run = {
	id: number;
	time: string;
	file: string;
	name: string;
	args: string;
	output: string;
	elapsed: number;
	duration?: number;
	ok: boolean;
};
async function catalog(): Promise<Tool[]> {
	const res = await fetch("/api/dev/tools");
	if (!res.ok) throw Error("无法获取工具列表");
	return res.json();
}
export function Playground() {
	const tools = useQuery({ queryKey: ["tools"], queryFn: catalog, retry: 1 });
	const [file, pick] = useState<File>();
	const [index, select] = useState(0);
	const [args, change] = useState("{}");
	const [runs, save] = useState<Run[]>([]);
	const [active, show] = useState<Run>();
	const [busy, setBusy] = useState(false);
	const tool = tools.data?.[index];
	async function run() {
		if (!file || !tool || busy) return;
		const start = performance.now();
		const record: Run = {
			id: Date.now(),
			time: new Date().toLocaleTimeString(),
			file: file.name,
			name: tool.name,
			args,
			output: "",
			elapsed: 0,
			ok: false,
		};
		setBusy(true);
		try {
			if (file.size > 64 * 1024 ** 2) throw Error("文件超过 64 MiB");
			const parsed = JSON.parse(args);
			const res = await fetch(`/api/dev/tools/${tool.name}`, {
				method: "POST",
				body: file,
				headers: {
					"X-Tool-Args": JSON.stringify(parsed).replace(
						/[^ -~]/g,
						(c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`,
					),
				},
			});
			const body = await res.json();
			record.ok = res.ok;
			record.duration = body.duration_ms;
			record.output = JSON.stringify(res.ok ? body.result : body, null, 2);
		} catch (err) {
			record.output =
				err instanceof SyntaxError
					? "JSON 格式错误，请检查参数或服务响应。"
					: String(err);
		} finally {
			record.elapsed = Math.round(performance.now() - start);
			save((old) => [record, ...old].slice(0, 30));
			show(record);
			setBusy(false);
		}
	}
	return (
		<main className="lab">
			<div className="bar">
				<header>
					BookLint <span>Agent</span>
				</header>
				<a href="/">← 返回阅读页</a>
			</div>
			<h1>工具工作台</h1>
			<div className="grid">
				<section>
					<small>01　/　工作文件</small>
					<label className="picker">
						选择 EPUB
						<input
							aria-label="选择 EPUB"
							disabled={busy}
							type="file"
							accept=".epub"
							onChange={(e) => {
								pick(e.target.files?.[0]);
								show(undefined);
							}}
						/>
					</label>
					<p>
						{file ? file.name : "尚未选择文件"}
						<br />
						{file ? `${(file.size / 1024).toFixed(1)} KiB` : "最大 64 MiB"}
					</p>
					<small>02　/　工具</small>
					{tools.isError && (
						<Button onClick={() => tools.refetch()}>重新加载</Button>
					)}
					{tools.isPending && <p>加载中…</p>}
					{tools.data?.map((t, i) => (
						<button
							type="button"
							className="tool"
							aria-pressed={i === index}
							key={t.name}
							disabled={busy}
							onClick={() => {
								select(i);
								change("{}");
								show(undefined);
							}}
						>
							{t.name}　只读
						</button>
					))}
				</section>
				<section>
					<small>03　/　调用参数</small>
					<h2>{tool?.name}</h2>
					<p>{tool?.description}</p>
					<details>
						<summary>参数定义 · JSON Schema</summary>
						<pre>{JSON.stringify(tool?.schema, null, 2)}</pre>
					</details>
					<Input.TextArea
						aria-label="JSON 参数"
						rows={5}
						value={args}
						maxLength={512}
						onChange={(e) => change(e.target.value)}
						disabled={busy}
					/>
					<p>inspect 无需参数，使用空对象即可。</p>
					<Button
						type="primary"
						size="large"
						block
						disabled={!file || !tool}
						loading={busy}
						onClick={run}
					>
						运行工具
					</Button>
				</section>
				<section className="output">
					<small>04　/　原始结果</small>
					<div role="status">
						{busy ? (
							"运行中…"
						) : active ? (
							<>
								<p>
									{active.ok ? "成功" : "失败"} · {active.name} · {active.file}{" "}
									· {active.time}
								</p>
								<p>
									总计 {active.elapsed} ms　
									{active.duration !== undefined &&
										`工具 ${active.duration} ms`}
									　{new Blob([active.output]).size} B
								</p>
								<details>
									<summary>本次参数</summary>
									<pre>{active.args}</pre>
								</details>
								<pre>{active.output}</pre>
							</>
						) : (
							<p>选择一本书并运行工具，在这里检查返回值。</p>
						)}
					</div>
				</section>
			</div>
			<section>
				<div className="bar">
					<strong>调用历史 · {runs.length}</strong>
					<Button
						disabled={busy || !runs.length}
						onClick={() => {
							save([]);
							show(undefined);
						}}
					>
						清空记录
					</Button>
				</div>
				{!runs.length && <p>仅在本页保留最近 30 次调用，刷新后清除。</p>}
				{runs.map((r) => (
					<button
						key={r.id}
						type="button"
						disabled={busy}
						className="entry"
						aria-pressed={r.id === active?.id}
						onClick={() => show(r)}
					>
						<span>
							{r.time}　{r.name}　{r.file}
						</span>
						<b>
							{r.elapsed} ms　{r.ok ? "成功" : "失败"}
						</b>
					</button>
				))}
			</section>
		</main>
	);
}
