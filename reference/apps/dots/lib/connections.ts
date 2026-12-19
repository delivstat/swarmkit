// serve's GET /api/oauth/my-credentials, as the rows dots' Connections page renders.

export interface ConnectionRow {
	credential_id: string;
	display_name: string;
	/** true or false for an account a person connects; null for a shared or machine one. */
	connected: boolean | null;
	used_by: string[];
}

export interface MyCredentials {
	credentials?: Array<{
		credential_id: string;
		label?: string | null;
		connected?: boolean | null;
		used_by?: Array<{ id: string; name?: string } | string>;
	}>;
}

/** serve's `credentials` as the rows the page renders. */
export function connectionRows(body: MyCredentials): ConnectionRow[] {
	return (body.credentials ?? []).map((c) => ({
		credential_id: c.credential_id,
		display_name: c.label || c.credential_id,
		connected: c.connected ?? null,
		used_by: (c.used_by ?? []).map((u) => (typeof u === "string" ? u : u.id)),
	}));
}
