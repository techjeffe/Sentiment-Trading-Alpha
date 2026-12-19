import { NextResponse } from "next/server";

import { adminHeaders, getBackendApiUrl } from "@/lib/backend-api";

export async function GET() {
    try {
        const r = await fetch(`${getBackendApiUrl()}/api/v1/alpha/score-validation`, {
            cache: "no-store",
            headers: adminHeaders(),
        });
        if (!r.ok) {
            const body = await r.json().catch(() => ({} as { detail?: string }));
            return NextResponse.json(
                { error: body.detail || `Backend API error (${r.status})` },
                { status: r.status },
            );
        }
        return NextResponse.json(await r.json());
    } catch {
        return NextResponse.json({ error: "Backend unreachable" }, { status: 503 });
    }
}
