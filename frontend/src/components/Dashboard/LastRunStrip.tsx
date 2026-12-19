"use client";

import { AnalysisSnapshotItem } from "@/lib/types/analysis";

export function relativeAge(ts: string | null | undefined, now = Date.now()): string {
    if (!ts) return "unknown time";
    const t = new Date(ts).getTime();
    if (Number.isNaN(t)) return "unknown time";
    const s = Math.max(0, Math.round((now - t) / 1000));
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.floor(s / 60)}m ago`;
    if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
    return `${Math.floor(s / 86400)}d ago`;
}

export function snapshotModelLabel(s: Pick<AnalysisSnapshotItem, "extraction_model" | "reasoning_model" | "model_name">): string {
    const ext = s.extraction_model?.trim();
    const rsn = s.reasoning_model?.trim();
    if (ext && rsn && ext !== rsn) return `${ext} → ${rsn}`;
    return ext || rsn || s.model_name || "unknown model";
}

/** Metadata for the active readout: model, article count, age, signal-flip badge. */
export default function LastRunStrip({
    snapshot,
    olderSnapshot,
    articles,
    isLive,
}: {
    snapshot: AnalysisSnapshotItem | null;
    olderSnapshot: AnalysisSnapshotItem | null;
    articles: number;
    isLive: boolean;
}) {
    const flipped = !!(snapshot && olderSnapshot && (snapshot.signal_type ?? "HOLD") !== (olderSnapshot.signal_type ?? "HOLD"));
    return (
        <div className="flex items-center gap-x-4 gap-y-1 flex-wrap text-xs text-slate-400">
            <span className={`px-2 py-0.5 rounded-full border font-semibold ${isLive ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-300" : "border-slate-600 bg-slate-800/60 text-slate-300"}`}>
                {isLive ? "Fresh run" : "Saved run"}
            </span>
            {snapshot && <span title={snapshot.timestamp ?? undefined}>{relativeAge(snapshot.timestamp)}</span>}
            {snapshot && <span className="font-mono text-slate-300 truncate max-w-[22rem]" title={snapshotModelLabel(snapshot)}>{snapshotModelLabel(snapshot)}</span>}
            <span>{articles} articles</span>
            {snapshot && <span className="font-mono">#{snapshot.request_id.slice(0, 8)}</span>}
            {flipped && (
                <span className="text-xs font-bold px-2 py-0.5 rounded bg-amber-500/20 text-amber-300 border border-amber-500/30">
                    SIGNAL FLIP: {olderSnapshot!.signal_type || "HOLD"} → {snapshot!.signal_type || "HOLD"}
                </span>
            )}
        </div>
    );
}
