import { NextRequest, NextResponse } from "next/server";

import { adminHeaders, getBackendApiUrl } from "@/lib/backend-api";

export async function POST(req: NextRequest) {
    try {
        const body = await req.text();
        const r = await fetch(`${getBackendApiUrl()}/api/v1/alpaca/positions/close-all`, {
            method: "POST",
            cache: "no-store",
            headers: adminHeaders({ "Content-Type": "application/json" }),
            body,
        });
        const payload = await r.json().catch(() => ({} as { detail?: string }));
        if (!r.ok) {
            return NextResponse.json({ error: payload.detail || "Failed to close positions" }, { status: r.status });
        }
        return NextResponse.json(payload);
    } catch {
        return NextResponse.json({ error: "Backend unreachable" }, { status: 503 });
    }
}
