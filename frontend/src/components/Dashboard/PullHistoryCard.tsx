"use client";

import GlassCard from "./GlassCard";
import { AnalysisSnapshotItem } from "@/lib/types/analysis";
import { relativeAge, snapshotModelLabel } from "./LastRunStrip";
import { useMemo } from "react";

interface PullHistoryCardProps {
    snapshots: AnalysisSnapshotItem[];
    currentRequestId: string | undefined;
    /** Selecting a past run loads it into the active readout. */
    onSelect?: (requestId: string) => void;
    loadingId?: string | null;
}

export default function PullHistoryCard({ snapshots, currentRequestId, onSelect, loadingId }: PullHistoryCardProps) {
    const sorted = useMemo(() => [...snapshots].sort((a, b) => {
        if (!a.timestamp) return 1;
        if (!b.timestamp) return -1;
        return new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime();
    }), [snapshots]);

    const sigTone = (t?: string) => t === "LONG" ? "text-emerald-300 bg-emerald-500/15" : t === "SHORT" ? "text-red-300 bg-red-500/15" : "text-slate-300 bg-slate-700/50";

    return (
        <GlassCard>
            <div className="flex items-baseline justify-between mb-3">
                <h2 className="text-sm font-semibold text-slate-200">Analysis History</h2>
                <span className="text-xs text-slate-400">Select a run to load it on the Signal tab</span>
            </div>
            {sorted.length === 0 ? (
                <p className="text-sm text-slate-400">No saved analyses yet. Run an analysis to start your history.</p>
            ) : (
                <ul className="divide-y divide-slate-800/80">
                    {sorted.map((snap, idx) => {
                        const current = snap.request_id === currentRequestId;
                        const older = idx < sorted.length - 1 ? sorted[idx + 1] : null;
                        const flipped = !!older && (snap.signal_type ?? "HOLD") !== (older.signal_type ?? "HOLD");
                        const gap = !!older && older.posts_scraped - snap.posts_scraped >= 5 && snap.posts_scraped <= 3;
                        const disabled = !snap.snapshot_available;
                        return (
                            <li key={snap.request_id}>
                                <button
                                    type="button"
                                    disabled={disabled || !onSelect}
                                    onClick={() => onSelect?.(snap.request_id)}
                                    aria-current={current ? "true" : undefined}
                                    title={disabled ? "Snapshot no longer available" : snap.timestamp ? new Date(snap.timestamp).toLocaleString() : undefined}
                                    className={`w-full flex items-center gap-3 px-2 py-2 text-left text-xs rounded-lg transition-colors ${current ? "bg-blue-500/10" : "hover:bg-slate-800/50"} ${disabled ? "opacity-50 cursor-not-allowed" : ""}`}
                                >
                                    <span className="w-16 shrink-0 text-slate-300">{relativeAge(snap.timestamp)}</span>
                                    <span className={`w-14 shrink-0 text-center font-bold rounded px-1.5 py-0.5 ${sigTone(snap.signal_type)}`}>{snap.signal_type || "HOLD"}</span>
                                    <span className="flex-1 min-w-0 truncate font-mono text-slate-300">{snapshotModelLabel(snap)}</span>
                                    <span className="shrink-0 text-slate-400">{snap.posts_scraped} art.</span>
                                    <span className="hidden sm:inline shrink-0 font-mono text-slate-500">#{snap.request_id.slice(0, 8)}</span>
                                    <span className="shrink-0 flex items-center gap-1.5 min-w-[5rem] justify-end">
                                        {loadingId === snap.request_id && <span className="text-slate-400">Loading…</span>}
                                        {current && <span className="font-bold px-1.5 py-0.5 rounded bg-blue-500/20 text-blue-300">VIEWING</span>}
                                        {flipped && <span className="font-bold px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300" title={`${older!.signal_type || "HOLD"} → ${snap.signal_type || "HOLD"}`}>FLIP</span>}
                                        {gap && <span className="font-bold px-1.5 py-0.5 rounded bg-orange-500/20 text-orange-300">GAP</span>}
                                    </span>
                                </button>
                            </li>
                        );
                    })}
                </ul>
            )}
        </GlassCard>
    );
}
