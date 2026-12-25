import { useMutation } from "@tanstack/react-query";
import { Button, Input, Select } from "antd";
import { useMemo, useState } from "react";

type Chapter = {
	title: string;
	path: string;
	paragraphs: string[];
	warning?: string;
};
type Book = { title: string; chapters: Chapter[]; version: string };
async function inspect(file: File): Promise<Book> {
	if (file.size > 64 * 1024 ** 2) throw Error("文件超过 64 MiB");
	const res = await fetch("/api/epub/inspect", { method: "POST", body: file });
	if (!res.ok) throw Error((await res.json()).detail);
	return res.json();
}
export function Reader() {
	const upload = useMutation({ mutationFn: inspect });
	return (
		<>
			<section className="reader">
				<small>EPUB　/　正文预览</small>
				<h1>打开一本书</h1>
				<p>选择 EPUB 文件（最大 64 MiB）。原书保持不变，刷新后清除预览。</p>
				<input
					aria-label="选择 EPUB"
					type="file"
					accept=".epub"
					disabled={upload.isPending}
					onChange={(e) => {
						const file = e.target.files?.[0];
						if (file) upload.mutate(file);
						e.target.value = "";
					}}
				/>
				{upload.isPending && <p role="status">正在解析…</p>}
				{upload.error && <p role="alert">{upload.error.message}</p>}
			</section>
			{upload.data && upload.variables && (
				<Preview
					file={upload.variables}
					key={upload.data.version}
					book={upload.data}
				/>
			)}
		</>
	);
}
function Preview({ book, file }: { book: Book; file: File }) {
	const [index, select] = useState(0);
	const [term, search] = useState("");
	const [page, setPage] = useState(0);
	const chapters = book.chapters;
	const chapter = chapters[index];
	const skipped = chapters.filter((c) => c.warning).length;
	const rows = (term ? chapters : [chapter]).flatMap((c, i) =>
		c.paragraphs
			.map((text, j) => ({ text, id: `${(term ? i : index) + 1}.${j + 1}` }))
			.filter((r) => r.text.includes(term)),
	);
	return (
		<section className="reader">
			<small>
				{chapters.length} 个阅读条目 · {skipped} 个未读取
			</small>
			<h2>{book.title}</h2>
			<Review book={book} file={file} />
			<Input
				allowClear
				placeholder="全文精确搜索"
				value={term}
				onChange={(e) => {
					search(e.target.value);
					setPage(0);
				}}
			/>
			{term ? (
				<p>命中 {rows.length} 个段落</p>
			) : (
				<>
					<Select
						aria-label="选择章节"
						style={{ width: "100%", marginTop: 16 }}
						value={index}
						options={chapters.map((c, i) => ({
							label: `${i + 1}. ${c.title}${c.warning ? " · 未读取" : ""}`,
							value: i,
						}))}
						onChange={(i) => {
							select(i);
							setPage(0);
						}}
					/>
					<p>
						{chapter.warning ?? (rows.length ? chapter.path : "无可预览文本")}
					</p>
				</>
			)}
			{rows.length > 50 && (
				<div>
					<Button disabled={!page} onClick={() => setPage(page - 1)}>
						上一页
					</Button>{" "}
					{page + 1} / {Math.ceil(rows.length / 50)}{" "}
					<Button
						disabled={(page + 1) * 50 >= rows.length}
						onClick={() => setPage(page + 1)}
					>
						下一页
					</Button>
				</div>
			)}
			{rows.slice(page * 50, page * 50 + 50).map((row) => (
				<div className="line" key={row.id}>
					<small>{row.id}</small>
					<span>{row.text}</span>
				</div>
			))}
		</section>
	);
}

type Report = {
	total: number;
	issues: {
		code: string;
		level: string;
		message: string;
		locations: { path?: string; line?: number }[];
	}[];
};
async function post(file: File, route: string) {
	const response = await fetch(`/api/epub/${route}`, {
		method: "POST",
		body: file,
	});
	if (!response.ok) {
		const detail = (await response.json()).detail;
		throw Error(typeof detail === "string" ? detail : "请求失败");
	}
	return response;
}
function Review({ book, file }: { book: Book; file: File }) {
	const [current, setCurrent] = useState(0);
	const hits = useMemo(() => {
		const list: {
			chapter: number;
			paragraph: number;
			start: number;
			mark: string;
			context: string;
		}[] = [];
		for (const [i, c] of book.chapters.entries()) {
			for (const [j, text] of c.paragraphs.entries()) {
				for (const m of text.matchAll(/([，。])\1/gu)) {
					const k = m.index;
					list.push({
						chapter: i + 1,
						paragraph: j + 1,
						start: Array.from(text.slice(0, k)).length,
						mark: m[1],
						context: text.slice(Math.max(k - 16, 0), k + 18),
					});
					if (list.length === 100) return list;
				}
			}
		}
		return list;
	}, [book]);
	const hit = hits[current];
	const verify = useMutation({
		mutationFn: async (): Promise<Report> =>
			(await post(file, "validate")).json(),
	});
	const revise = useMutation({
		mutationFn: async () => {
			const params = new URLSearchParams({
				version: book.version,
				chapter: String(hit.chapter),
				paragraph: String(hit.paragraph),
				start: String(hit.start),
				mark: hit.mark,
			});
			const res = await post(file, `revise?${params}`);
			const a = document.createElement("a");
			a.href = URL.createObjectURL(await res.blob());
			a.download = `${file.name.replace(/\.epub$/i, "")}-修订-${hit.chapter}-${hit.paragraph}-${hit.start}.epub`;
			a.click();
			setTimeout(() => URL.revokeObjectURL(a.href), 30000);
			return `已生成单处修订副本。校验问题数：原书 ${res.headers.get("X-Issues-Before")}，副本 ${res.headers.get("X-Issues-After")}。`;
		},
	});
	const busy = verify.isPending || revise.isPending;
	return (
		<div className="review">
			<Button
				disabled={busy}
				loading={verify.isPending}
				onClick={() => verify.mutate()}
			>
				用 EPUBCheck 校验原书
			</Button>
			{verify.error && <p role="alert">{verify.error.message}</p>}
			{verify.data && (
				<div role="status">
					校验发现 {verify.data.total} 个问题
					{verify.data.total > 50 ? "（显示前 50 个）" : ""}
					{verify.data.issues.map((issue) => (
						<p key={JSON.stringify(issue)}>
							{issue.level} · {issue.code} {issue.locations[0]?.path}{" "}
							{issue.locations[0]?.line}
							<br />
							{issue.message}
						</p>
					))}
				</div>
			)}
			<h3>重复标点复核</h3>
			{!hit ? (
				<p>已读取的正文中没有连续中文逗号或句号。</p>
			) : (
				<>
					<small>
						第 {current + 1} / {hits.length} 处
						{hits.length === 100 ? "（最多列出 100 处）" : ""}　段落{" "}
						{hit.chapter}.{hit.paragraph} · 第 {hit.start + 1} 字
					</small>
					<blockquote>{hit.context}</blockquote>
					<p>
						建议将「{hit.mark.repeat(2)}」改为「{hit.mark}
						」。每次从原书生成副本，仅包含当前一处修改。
					</p>
					<Button
						disabled={busy || current === 0}
						onClick={() => {
							setCurrent(current - 1);
							revise.reset();
						}}
					>
						上一处
					</Button>
					<Button
						disabled={busy || current === hits.length - 1}
						onClick={() => {
							setCurrent(current + 1);
							revise.reset();
						}}
					>
						下一处
					</Button>
					<Button
						type="primary"
						disabled={busy}
						loading={revise.isPending}
						onClick={() => revise.mutate()}
					>
						确认修改、校验并下载
					</Button>
					{revise.error && <p role="alert">{revise.error.message}</p>}
					{revise.data && <p role="status">{revise.data}</p>}
				</>
			)}
		</div>
	);
}
