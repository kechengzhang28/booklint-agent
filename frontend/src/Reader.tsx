import { useMutation } from "@tanstack/react-query";
import { Button, Input, Select } from "antd";
import { useState } from "react";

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
				<p>选择 EPUB 文件（最大 64 MiB）。仅提取文本，刷新后清除预览。</p>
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
			{upload.data && <Preview key={upload.data.version} book={upload.data} />}
		</>
	);
}
function Preview({ book }: { book: Book }) {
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
