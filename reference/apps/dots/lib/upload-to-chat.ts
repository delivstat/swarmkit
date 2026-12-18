// The attach button's upload (design/details/dots-files.md §2): the file goes to dots' own server,
// which puts it in the chat's simple-kb base, and comes back as the AG-UI source CopilotKit sends
// with the message. Browser-side; no secrets here.

/** Images up to this size also travel inline, so the model sees them as well as being able to
 * search them. */
export const INLINE_IMAGE_BYTES = 5 * 1024 * 1024;

export interface ChatFile {
	kb: string;
	path: string;
	name: string;
	size: number;
}

export type UploadedSource =
	| {
			type: "data";
			value: string;
			mimeType: string;
			metadata: Record<string, unknown>;
	  }
	| {
			type: "url";
			value: string;
			mimeType?: string;
			metadata: Record<string, unknown>;
	  };

function base64Of(bytes: ArrayBuffer): string {
	let s = "";
	const view = new Uint8Array(bytes);
	for (let i = 0; i < view.length; i += 0x8000) {
		s += String.fromCharCode(...view.subarray(i, i + 0x8000));
	}
	return btoa(s);
}

/** Upload one file into the chat and return what the message carries for it. */
export async function uploadToChat(
	dotId: string,
	threadId: string,
	file: File,
	doFetch: typeof fetch = fetch,
): Promise<UploadedSource> {
	const qs = `dotId=${encodeURIComponent(dotId)}&threadId=${encodeURIComponent(threadId)}`;
	const res = await doFetch(`/api/files?${qs}`, {
		method: "POST",
		headers: {
			"content-type": file.type || "application/octet-stream",
			"x-file-name": encodeURIComponent(file.name),
		},
		body: file,
	});
	if (!res.ok) {
		const body = (await res.json().catch(() => ({}))) as { detail?: string };
		throw new Error(body.detail ?? `Couldn't attach ${file.name} (HTTP ${res.status}).`);
	}
	const saved = (await res.json()) as ChatFile;
	// What serve names in the run's input: where the agent can read it, and how big it is.
	const metadata = { kb: saved.kb, path: saved.path, size: saved.size };
	if (file.type.startsWith("image/") && file.size <= INLINE_IMAGE_BYTES) {
		return {
			type: "data",
			value: base64Of(await file.arrayBuffer()),
			mimeType: file.type,
			metadata,
		};
	}
	// serve never fetches a part's URL; this one only names the file in the chat's base.
	return {
		type: "url",
		value: `skb:${saved.kb}/${saved.path}`,
		mimeType: file.type || undefined,
		metadata,
	};
}
