import { useQuery } from "@tanstack/react-query";
import { Button, Input, Modal, Segmented, Select, Switch } from "antd";
import {
	BrainCircuit,
	MessagesSquare,
	Settings2,
	SlidersHorizontal,
	UserRound,
} from "lucide-react";
import { useEffect, useState } from "react";
import { defaults, type Preferences, usePreferences } from "./preferences";

const sections = [
	{ title: "通用", icon: UserRound, keys: ["name", "theme", "grid", "mode"] },
	{ title: "对话", icon: MessagesSquare, keys: ["shortcut", "expanded"] },
	{ title: "模型", icon: BrainCircuit, keys: ["main", "child", "compact"] },
	{ title: "自定义指令", icon: SlidersHorizontal, keys: ["instructions"] },
];
export function PreferencesButton() {
	const { values, show, save } = usePreferences();
	const [draft, setDraft] = useState(values);
	const [open, setOpen] = useState(false);
	const [tab, change] = useState(0);
	const [notice, setNotice] = useState("");
	const [confirm, setConfirm] = useState(false);
	const dirty = JSON.stringify(values) !== JSON.stringify(draft);
	const pool = useQuery({
		queryKey: ["delegation"],
		enabled: open,
		retry: false,
		queryFn: async () => {
			const response = await fetch("/api/sessions/settings/delegation");
			if (!response.ok) throw Error("请先配置模型池");
			return (await response.json()) as {
				models: string[];
				max_children: number;
			};
		},
	});
	function update(patch: Partial<Preferences>) {
		setNotice("");
		setDraft({ ...draft, ...patch });
		if (patch.theme) show(patch.theme);
	}
	function close() {
		setOpen(false);
		show();
		setConfirm(false);
	}
	function commit() {
		if (!dirty || !draft.name.trim()) return;
		const local = save(draft);
		setNotice(local ? "保存成功" : "浏览器存储不可用，仅本页生效");
	}
	useEffect(() => {
		if (!open) return;
		const handle = (event: KeyboardEvent) => {
			if (
				(event.ctrlKey || event.metaKey) &&
				event.key === "Enter" &&
				!confirm
			) {
				event.preventDefault();
				commit();
			}
		};
		window.addEventListener("keydown", handle);
		return () => window.removeEventListener("keydown", handle);
	});
	return (
		<>
			<button
				className="profile"
				type="button"
				aria-label="个人设置"
				onClick={() => {
					setDraft(values);
					setNotice("");
					setOpen(true);
				}}
			>
				<span>{values.name.slice(0, 1)}</span>
				{values.name}
				<Settings2 />
			</button>
			<Modal
				open={open}
				width={790}
				title="个人设置"
				onCancel={() => (dirty ? setConfirm(true) : close())}
				footer={null}
			>
				<div className="preferences">
					<div className="prefTabs">
						{sections.map(({ title, icon: Icon }, index) => (
							<Button
								type={tab === index ? "default" : "text"}
								key={title}
								onClick={() => change(index)}
								icon={<Icon size={16} />}
							>
								{title}
							</Button>
						))}
					</div>
					<div className="prefBody">
						<h3>{sections[tab].title}</h3>
						{tab === 0 && (
							<>
								<label htmlFor="pref-1">
									显示名称
									<Input
										id="pref-1"
										maxLength={24}
										value={draft.name}
										onChange={(e) => update({ name: e.target.value })}
									/>
								</label>
								<label htmlFor="pref-2">
									外观
									<Segmented
										id="pref-2"
										options={[
											{ value: "light", label: "浅色" },
											{ value: "dark", label: "深色" },
										]}
										value={draft.theme}
										onChange={(theme) => update({ theme })}
									/>
								</label>
								<label htmlFor="pref-3">
									默认书库视图
									<Segmented
										id="pref-3"
										options={["列表", "书架"]}
										value={draft.grid ? "书架" : "列表"}
										onChange={(v) => update({ grid: v === "书架" })}
									/>
								</label>
								<label htmlFor="pref-4">
									默认自主模式
									<Select
										id="pref-4"
										value={draft.mode}
										onChange={(mode) => update({ mode })}
										options={[
											{ label: "写作模式", value: "writing" },
											{ label: "标准模式", value: "standard" },
											{ label: "自动模式", value: "automatic" },
										]}
									/>
								</label>
							</>
						)}
						{tab === 1 && (
							<>
								<label htmlFor="pref-5">
									发送快捷键
									<Select
										id="pref-5"
										value={draft.shortcut}
										onChange={(shortcut) => update({ shortcut })}
										options={[
											{ label: "Enter", value: "enter" },
											{ label: "Ctrl / ⌘ + Enter", value: "ctrl" },
										]}
									/>
								</label>
								<label htmlFor="pref-6">
									默认展开执行记录
									<Switch
										id="pref-6"
										checked={draft.expanded}
										onChange={(expanded) => update({ expanded })}
									/>
								</label>
								<p>Shift + Enter 换行，运行中 Alt + Enter 排队。</p>
							</>
						)}
						{tab === 2 && (
							<>
								{(["main", "child", "compact"] as const).map((role, i) => (
									<label key={role} htmlFor={role}>
										{["主 Agent", "子 Agent", "上下文压缩"][i]}
										<Select
											id={role}
											value={draft[role]}
											onChange={(v) => update({ [role]: v })}
											options={[
												{ label: i ? "跟随主模型" : "部署默认", value: "" },
												...(pool.data?.models ?? []).map((value) => ({
													value,
													label: value,
												})),
											]}
										/>
									</label>
								))}
								<p>
									{pool.isError
										? "模型池不可用。"
										: "使用部署者配置的模型。修改只应用于新任务。"}
								</p>
							</>
						)}
						{tab === 3 && (
							<>
								<p>作为个人偏好随新任务发送给主 Agent。请勿填写密码或密钥。</p>
								<Input.TextArea
									aria-label="自定义指令"
									value={draft.instructions}
									onChange={(e) => update({ instructions: e.target.value })}
									maxLength={4000}
									showCount
									rows={8}
									placeholder="例如，保留作者的用字习惯，优先核对人名和地名。"
								/>
							</>
						)}
					</div>
				</div>
				<div className="prefFoot">
					<Button
						type="text"
						onClick={() =>
							update(
								Object.fromEntries(
									sections[tab].keys.map((k) => [
										k,
										defaults[k as keyof Preferences],
									]),
								),
							)
						}
					>
						恢复默认
					</Button>
					<span role="status">
						{notice || (!draft.name.trim() ? "请输入显示名称" : "")}
					</span>
					<Button onClick={close}>取消</Button>
					<Button
						type="primary"
						disabled={!dirty || !draft.name.trim()}
						onClick={commit}
					>
						保存
					</Button>
				</div>
			</Modal>
			<Modal
				open={confirm}
				title="放弃未保存的设置？"
				okText="放弃更改"
				cancelText="继续编辑"
				onCancel={() => setConfirm(false)}
				onOk={close}
			/>
		</>
	);
}
