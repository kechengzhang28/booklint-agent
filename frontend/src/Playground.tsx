import { useQuery } from "@tanstack/react-query";
import { Button, Input } from "antd";
import { useState } from "react";
import "./playground.css";

type Tool = { name: string; description: string; schema: object };
type Run = {
	id: number;
	time: string;
	file: string;
	selection: number;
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
	const [selection, increment] = useState(0);
	const [file, pick] = useState<File>();
	const [index, select] = useState(0);
	const [args, change] = useState("{}");
	const [runs, save] = useState<Run[]>([]);
	const [active, show] = useState<Run>();
	const [busy, setBusy] = useState(false);
	const tool = tools.data?.[index];
	const last =
		active?.ok &&
		active.name === "list" &&
		tool?.name === "list" &&
		active.args === args &&
		active.selection === selection
			? JSON.parse(active.output)
			: null;
	const page =
		active?.ok &&
		active.name === "read" &&
		tool?.name === "read" &&
		active.args === args &&
		active.selection === selection
			? JSON.parse(active.output)
			: null;
	function prepareRead(target: object) {
		const idx = tools.data?.findIndex((t) => t.name === "read") ?? -1;
		if (idx < 0) return;
		select(idx);
		change(JSON.stringify({ ...target, start: 1, limit: 10 }, null, 2));
		show(undefined);
	}
	async function run(input = args) {
		if (!file || !tool || busy) return;
		const start = performance.now();
		const record: Run = {
			id: Date.now(),
			time: new Date().toLocaleTimeString(),
			file: file.name,
			selection,
			name: tool.name,
			args: input,
			output: "",
			elapsed: 0,
			ok: false,
		};
		setBusy(true);
		try {
			if (file.size > 64 * 1024 ** 2) throw Error("文件超过 64 MiB");
			const parsed = JSON.parse(input);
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
								increment((n) => n + 1);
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
								change(
									t.name === "read"
										? JSON.stringify(
												{ spine_index: 1, start: 1, limit: 10 },
												null,
												2,
											)
										: t.name === "list"
											? JSON.stringify(
													{ view: "spine", offset: 0, limit: 20 },
													null,
													2,
												)
											: t.name === "search"
												? JSON.stringify(
														{
															query: "",
															scope: "content",
															offset: 0,
															limit: 20,
														},
														null,
														2,
													)
												: t.name === "check"
													? JSON.stringify(
															{ severity: "all", offset: 0, limit: 20 },
															null,
															2,
														)
													: "{}",
								);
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
						maxLength={1024}
						onChange={(e) => change(e.target.value)}
						disabled={busy}
					/>
					{tool?.name === "list" ? (
						<>
							<div
								style={{
									display: "flex",
									gap: 4,
									flexWrap: "wrap",
									marginTop: 10,
								}}
							>
								{[
									["spine", "阅读顺序"],
									["resources", "资源清单"],
									["exceptions", "读取异常"],
								].map(([view, label]) => (
									<Button
										size="small"
										key={view}
										disabled={busy}
										onClick={() =>
											change(
												JSON.stringify({ view, offset: 0, limit: 20 }, null, 2),
											)
										}
									>
										{label}
									</Button>
								))}
							</div>
							<p>选择预设后运行。offset 从 0 开始，每页 1–50 条。</p>
						</>
					) : tool?.name === "read" ? (
						<>
							<Button
								disabled={busy}
								onClick={() => prepareRead({ spine_index: 1 })}
							>
								正文段落
							</Button>
							<Button
								disabled={busy}
								onClick={() => prepareRead({ path: "META-INF/container.xml" })}
							>
								文件源码
							</Button>
							<p>
								spine_index 与 path 二选一。start 为起始段落或行号，从 1 开始。
							</p>
						</>
					) : (
						<p>inspect 无需参数，使用空对象即可。</p>
					)}
					<Button
						type="primary"
						size="large"
						block
						disabled={!file || !tool}
						loading={busy}
						onClick={() => run()}
					>
						运行工具
					</Button>
					{page?.next && (
						<Button
							block
							disabled={busy}
							onClick={() => {
								const input = JSON.stringify(
									{ ...JSON.parse(args), ...page.next },
									null,
									2,
								);
								change(input);
								run(input);
							}}
						>
							继续读取
						</Button>
					)}
					{page?.unit === "paragraph" && (
						<Button
							disabled={busy}
							block
							onClick={() => prepareRead({ path: page.path })}
						>
							切换至本章源码
						</Button>
					)}
					{last && (
						<div style={{ marginTop: 12 }}>
							当前共 {last.total} 条　
							<Button
								disabled={busy || !last.offset}
								onClick={() => {
									const params = JSON.parse(args);
									const input = JSON.stringify(
										{
											...params,
											offset: Math.max(0, last.offset - (params.limit ?? 20)),
										},
										null,
										2,
									);
									change(input);
									run(input);
								}}
							>
								上一页
							</Button>
							<Button
								disabled={busy || last.next_offset === null}
								onClick={() => {
									const input = JSON.stringify(
										{ ...JSON.parse(args), offset: last.next_offset },
										null,
										2,
									);
									change(input);
									run(input);
								}}
							>
								下一页
							</Button>
						</div>
					)}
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
								{last && (
									<details>
										<summary>选择条目，填入 read 参数</summary>
										{last.items.map(
											(item: {
												spine_index?: number;
												id?: string;
												path: string;
												reason?: string;
												status?: string;
											}) => (
												<div key={item.spine_index ?? item.id}>
													<p>{item.path}</p>
													{item.spine_index && !item.reason && (
														<Button
															onClick={() =>
																prepareRead({ spine_index: item.spine_index })
															}
														>
															读正文
														</Button>
													)}
													{item.reason !== "missing_resource" &&
														(!item.status || item.status === "present") &&
														/\.(x?html?|xml|opf|css|ncx|svg|txt)$/i.test(
															item.path,
														) && (
															<Button
																onClick={() => prepareRead({ path: item.path })}
															>
																读源码
															</Button>
														)}
												</div>
											),
										)}
									</details>
								)}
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
