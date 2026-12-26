import { useQuery } from "@tanstack/react-query";
import { Button, Input } from "antd";
import { useState } from "react";
import "./playground.css";

type Book = {
	book_id: string;
	current_version: string;
	original_version: string;
};
function editTemplate(version: string) {
	return JSON.stringify(
		{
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
		},
		null,
		2,
	);
}
type SourceHit = {
	path: string;
	line: number;
	column: number;
	match: string;
	context: string;
};
type Hit = {
	spine_index: number;
	paragraph: number;
	start: number;
	original: string;
	context: string;
};
type Difference = Hit & {
	path: string;
	kind: string;
	status: string;
	replacement: string;
	truncated: boolean;
	coarse: boolean;
	target_start?: number;
};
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
	const [book, setBook] = useState<Book>();
	const [preview, setPreview] = useState<Run>();
	const [message, setMessage] = useState("");
	const tool = tools.data?.[index];
	const current =
		active?.ok &&
		active.selection === selection &&
		active.args === args &&
		active.name === tool?.name
			? JSON.parse(active.output)
			: null;
	const comparison = tool?.name === "diff" ? current : null;
	const deletionCount =
		tool?.name === "edit" && current
			? current.changes.filter(
					(entry: { op?: string }) => entry.op === "delete",
				).length
			: 0;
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
	function prepareFileChange(
		op: "move" | "delete",
		path: string,
		version: string,
	) {
		const idx = tools.data?.findIndex((t) => t.name === "edit") ?? -1;
		if (idx < 0) return;
		select(idx);
		setPreview(undefined);
		show(undefined);
		const action = op === "move" ? { op, path, destination: "" } : { op, path };
		change(
			JSON.stringify({ expected_version: version, changes: [action] }, null, 2),
		);
	}
	function prepareRead(target: object) {
		const idx = tools.data?.findIndex((t) => t.name === "read") ?? -1;
		if (idx < 0) return;
		select(idx);
		change(JSON.stringify({ start: 1, limit: 10, ...target }, null, 2));
		show(undefined);
	}
	async function persist() {
		if (!file || busy) return;
		setBusy(true);
		setMessage("");
		try {
			if (file.size > 64 * 1024 ** 2) throw Error("文件超过 64 MiB");
			const res = await fetch("/api/books", {
				method: "POST",
				body: file,
				headers: { "Content-Type": "application/epub+zip" },
			});
			const saved = await res.json();
			if (!res.ok) throw Error(saved.detail || "入库失败");
			setBook(saved);
			increment((n) => n + 1);
			show(undefined);
			setPreview(undefined);
			if (tool?.name === "edit") change(editTemplate(saved.current_version));
			const check = await fetch(`/api/books/${saved.book_id}/tools/inspect`, {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: "{}",
			});
			if (!check.ok) {
				setMessage("已入库，未能读取诊断信息。请运行 inspect。");
				return;
			}
			const { result } = await check.json();
			if (result.status === "container_only") {
				setMessage(
					`已入库，${result.stage} 解析失败。请查看全部文件或运行 check。正文编辑暂不可用。`,
				);
				const idx = tools.data?.findIndex((t) => t.name === "list") ?? -1;
				if (idx >= 0) {
					select(idx);
					change(
						JSON.stringify(
							{ view: "container", offset: 0, limit: 20 },
							null,
							2,
						),
					);
				}
			} else if (result.status === "partial") {
				setMessage("部分章节不可读，请通过 list 查看读取异常。");
			}
		} catch (error) {
			setMessage(String(error));
		} finally {
			setBusy(false);
		}
	}
	async function run(input = args, commit = false) {
		if (!file || !tool || busy) return;
		if (
			commit &&
			(!book ||
				tool.name !== "edit" ||
				!preview ||
				preview !== active ||
				preview.args !== input ||
				preview.selection !== selection)
		)
			return;
		setPreview(undefined);
		const start = performance.now();
		const record: Run = {
			id: Date.now(),
			time: new Date().toLocaleTimeString(),
			file: file.name,
			selection,
			name: commit ? "edit · 提交" : tool.name,
			args: input,
			output: "",
			elapsed: 0,
			ok: false,
		};
		setBusy(true);
		try {
			if (file.size > 64 * 1024 ** 2) throw Error("文件超过 64 MiB");
			const parsed = JSON.parse(input);
			const res = book
				? await fetch(
						`/api/books/${book.book_id}/${commit ? "patches" : `tools/${tool.name}`}`,
						{
							method: "POST",
							headers: { "Content-Type": "application/json" },
							body: JSON.stringify(parsed),
						},
					)
				: await fetch(`/api/dev/tools/${tool.name}`, {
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
			record.output = JSON.stringify(
				res.ok && !commit ? body.result : body,
				null,
				2,
			);
			if (res.ok && book && tool.name === "edit") {
				if (commit) {
					setBook({ ...book, current_version: body.version });
					change(editTemplate(body.version));
					setMessage("已提交工作版本。请运行 inspect 或 check 复核。");
				} else setPreview(record);
			}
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
								setBook(undefined);
								setMessage("");
								setPreview(undefined);
								change("{}");
								show(undefined);
							}}
						/>
					</label>
					<p>
						{file ? file.name : "尚未选择文件"}
						<br />
						{file ? `${(file.size / 1024).toFixed(1)} KiB` : "最大 64 MiB"}
					</p>
					{file && (
						<Button block disabled={busy} onClick={persist}>
							{book ? "刷新工作版本" : "保存到本地书库"}
						</Button>
					)}
					{message && <p role="alert">{message}</p>}
					{book ? (
						<p style={{ overflowWrap: "anywhere" }}>
							书籍 ID {book.book_id}
							<br />
							当前版本 {book.current_version.slice(0, 12)} ·
							后续工具读取工作副本
						</p>
					) : (
						<p>临时上传不会保存。使用 edit 和 diff 前请先入库。</p>
					)}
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
								setPreview(undefined);
								change(
									t.name === "edit"
										? editTemplate(book?.current_version ?? "")
										: t.name === "read"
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
							{t.name}　{t.name === "edit" ? "预览与提交" : "只读"}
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
						maxLength={book ? 1000000 : 1024}
						onChange={(e) => {
							change(e.target.value);
							setPreview(undefined);
						}}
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
									["container", "全部文件"],
									["spine", "阅读顺序"],
									["resources", "资源清单"],
									["navigation", "导航目标"],
									["navigation_issues", "导航异常"],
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
					) : tool?.name === "edit" && book ? (
						<>
							<Button
								disabled={busy}
								onClick={() => {
									setPreview(undefined);
									change(
										JSON.stringify(
											{
												expected_version: book.current_version,
												changes: [
													{
														op: "create",
														path: "mimetype",
														content: "application/epub+zip",
													},
												],
											},
											null,
											2,
										),
									);
								}}
							>
								填入缺失的 mimetype
							</Button>
							<p>
								删除仅影响新版本。仍有引用时请先核对来源，可同批提交源码替换。移动请单独提交。可从
								list 的全部文件选择来源，填写 destination 后预览引用更新。
							</p>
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
						<p>
							{tool?.name === "edit"
								? "正文用章节和段落，源码用 path 和 line（从 1 开始）。start 和 column 从 0 开始。两类修改请分批预览和提交。"
								: tool?.name === "diff"
									? "默认比较原书与当前版本。指定 base 和 target 可比较历史版本。"
									: tool?.name === "inspect"
										? "inspect 无需参数，使用空对象即可。"
										: "参数说明见上方 JSON Schema。"}
						</p>
					)}
					<Button
						type="primary"
						size="large"
						block
						disabled={
							!file || !tool || (!book && ["edit", "diff"].includes(tool.name))
						}
						loading={busy}
						onClick={() => run()}
					>
						{tool?.name === "edit" ? "预览修改" : "运行工具"}
					</Button>
					{preview &&
						active === preview &&
						tool?.name === "edit" &&
						preview.args === args && (
							<Button
								danger
								block
								disabled={busy}
								onClick={() => run(args, true)}
							>
								{deletionCount
									? `确认从工作副本删除 ${deletionCount} 个文件并提交`
									: "确认提交到工作副本"}
							</Button>
						)}
					{active?.ok &&
						book &&
						active.selection === selection &&
						active.name === "edit · 提交" && (
							<Button
								block
								disabled={busy}
								onClick={() => {
									select(tools.data?.findIndex((t) => t.name === "diff") ?? 0);
									change(
										JSON.stringify(
											{
												view: JSON.parse(active.output).changes[0].path
													? "resource"
													: "patch",
												base: JSON.parse(active.output).base,
												target: JSON.parse(active.output).version,
											},
											null,
											2,
										),
									);
									show(undefined);
								}}
							>
								填入本次 diff 参数
							</Button>
						)}
					{active?.ok &&
						active.name === "diff" &&
						tool?.name === "diff" &&
						active.selection === selection &&
						active.args === args &&
						JSON.parse(active.output).next_offset != null && (
							<Button
								block
								disabled={busy}
								onClick={() => {
									const result = JSON.parse(active.output);
									const input = JSON.stringify(
										{
											...JSON.parse(args),
											base: result.base,
											target: result.target,
											offset: result.next_offset,
										},
										null,
										2,
									);
									change(input);
									run(input);
								}}
							>
								下一页差异
							</Button>
						)}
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
												path_truncated?: boolean;
												status?: string;
												line?: number;
												href?: string;
											}) => (
												<div key={item.spine_index ?? item.id ?? item.path}>
													<p>
														{item.path}
														{last.summary && (
															<>
																{" "}
																· {item.line && `第${item.line}行 · `}
																{item.href} · {item.status}
															</>
														)}
													</p>
													{item.spine_index && !item.reason && (
														<Button
															onClick={() =>
																prepareRead({ spine_index: item.spine_index })
															}
														>
															读正文
														</Button>
													)}
													{book &&
														last.view === "container" &&
														!item.path_truncated &&
														!item.path.endsWith("/") &&
														item.path !== "mimetype" &&
														!item.path.startsWith("META-INF/") && (
															<>
																<Button
																	disabled={busy}
																	onClick={() =>
																		prepareFileChange(
																			"move",
																			item.path,
																			last.version,
																		)
																	}
																>
																	移动文件
																</Button>
																{!item.path.toLowerCase().endsWith(".opf") && (
																	<Button
																		danger
																		disabled={busy}
																		onClick={() =>
																			prepareFileChange(
																				"delete",
																				item.path,
																				last.version,
																			)
																		}
																	>
																		准备删除
																	</Button>
																)}
															</>
														)}
													{!item.path_truncated &&
														item.reason !== "missing_resource" &&
														(!item.status ||
															item.status === "present" ||
															(last.summary &&
																item.status !== "missing_navigation")) &&
														/^mimetype$|\.(x?html?|xml|opf|css|ncx|svg|txt)$/i.test(
															item.path,
														) && (
															<Button
																onClick={() =>
																	prepareRead({
																		path: item.path,
																		start: item.line ?? 1,
																	})
																}
															>
																读源码
															</Button>
														)}
												</div>
											),
										)}
									</details>
								)}
								{book &&
									(current?.scope === "content" ||
										current?.scope === "source") &&
									tool?.name === "search" &&
									current.items.map((hit: Hit | SourceHit) => (
										<div
											className="revision"
											key={
												"line" in hit
													? `${hit.path}-${hit.line}-${hit.column}`
													: `${hit.spine_index}-${hit.paragraph}-${hit.start}`
											}
										>
											<b>
												{"line" in hit
													? `${hit.path} · 行 ${hit.line} · 列 ${hit.column}`
													: `阅读序号 ${hit.spine_index} · 段落 ${hit.paragraph} · 位置 ${hit.start}`}
											</b>
											<p>{hit.context}</p>
											<Button
												disabled={busy}
												onClick={() => {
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
													select(
														tools.data?.findIndex((t) => t.name === "edit") ??
															0,
													);
													change(
														JSON.stringify(
															{
																expected_version: current.version,
																changes: [
																	{
																		...location,
																		replacement: location.original,
																	},
																],
															},
															null,
															2,
														),
													);
													show(undefined);
													setPreview(undefined);
												}}
											>
												带入 edit
											</Button>
										</div>
									))}
								{comparison && (
									<>
										<div className="views">
											{Object.entries({
												all: "汇总",
												resource: "资源",
												paragraph: "段落",
												patch: "逐处",
											}).map(([view, label]) => (
												<Button
													key={view}
													disabled={busy}
													aria-pressed={comparison.view === view}
													onClick={() => {
														const input = JSON.stringify(
															{
																...JSON.parse(args),
																base: comparison.base,
																target: comparison.target,
																view,
																offset: 0,
															},
															null,
															2,
														);
														change(input);
														run(input);
													}}
												>
													{label}
												</Button>
											))}
										</div>
										<p>
											共 {comparison.total} 条 · {comparison.base.slice(0, 8)} →{" "}
											{comparison.target.slice(0, 8)}
										</p>
										{comparison.items.map((item: Difference) => (
											<div
												className="revision"
												key={`${item.path}-${item.paragraph}-${item.start}`}
											>
												<b>{item.path}</b>
												{item.kind === "resource" ? (
													<p>{item.status}</p>
												) : (
													<>
														<p>
															阅读序号 {item.spine_index} · 段落{" "}
															{item.paragraph} · 位置 {item.start}
															{item.target_start != null &&
																` → ${item.target_start}`}
														</p>
														<del>− {item.original || "（空）"}</del>
														<ins>＋ {item.replacement || "（空）"}</ins>
														{item.coarse && <p>长文本已合并展示</p>}
														{item.truncated && <p>文本已截断，详见 read</p>}
													</>
												)}
											</div>
										))}
									</>
								)}
								{comparison || (book && current?.scope === "content") ? (
									<details>
										<summary>原始 JSON</summary>
										<pre>{active.output}</pre>
									</details>
								) : (
									<pre>{active.output}</pre>
								)}
							</>
						) : (
							<p>
								选择一本书并{tool?.name === "edit" ? "预览修改" : "运行工具"}
								，在这里检查返回值。
							</p>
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
