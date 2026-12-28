import { serveFetch } from "@/lib/serve";

// Pass serve's answer back as is: its status (404 for a profile you can't see, 403 for an owner's
// action) and its JSON, so the page can show serve's own reason.
export async function relay(path: string, init: RequestInit = {}): Promise<Response> {
	const upstream = await serveFetch(path, init);
	return new Response(await upstream.text(), {
		status: upstream.status,
		headers: { "content-type": upstream.headers.get("content-type") ?? "application/json" },
	});
}
