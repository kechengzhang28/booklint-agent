export async function checkHealth() {
	const response = await fetch("/api/health", { cache: "no-store" });
	if (!response.ok) throw Error("请求失败");
	const data = await response.json();
	if (data.service !== "booklint-agent" || data.status !== "ok")
		throw Error("服务响应异常");
	return data.service as string;
}
