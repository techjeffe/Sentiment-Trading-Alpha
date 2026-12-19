import { NextResponse } from "next/server";

import { getBackendApiUrl } from "@/lib/backend-api";

export async function GET(request: Request) {
    try {
        const backend = new URL(request.url).searchParams.get("backend");
        const qs = backend ? `?backend=${encodeURIComponent(backend)}` : "";
        const response = await fetch(`${getBackendApiUrl()}/api/v1/ollama/status${qs}`, { cache: "no-store" });
        if (!response.ok) {
            return NextResponse.json(
                { reachable: false, active_model: "", configured_model: "", available_models: [], resolution: "unreachable" },
                { status: response.status }
            );
        }
        return NextResponse.json(await response.json());
    } catch {
        return NextResponse.json(
            { reachable: false, active_model: "", configured_model: "", available_models: [], resolution: "unreachable" },
            { status: 503 }
        );
    }
}
