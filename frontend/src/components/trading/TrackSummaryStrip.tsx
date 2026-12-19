"use client";

import { ShieldAlert, ShieldCheck } from "lucide-react";

export type TrackMode = "paper" | "live";

type Props = {
    mode: TrackMode;
    trackLabel: string;
    equityLabel?: string;
    equity: string;
    todayLabel?: string;
    today: string;
    todayTone?: "up" | "down" | "flat";
    openPositions: number;
    liveArmed: boolean;
    liveConfigured: boolean;
};

const tone = { up: "text-emerald-400", down: "text-red-400", flat: "text-white" } as const;

/** One strip replaces the old 8 stat tiles: Equity · Today's P&L · Open positions · Live armed state. */
export default function TrackSummaryStrip(p: Props) {
    const live = p.mode === "live";
    return (
        <section
            aria-label={`${p.trackLabel} summary`}
            className={`rounded-2xl border ${live ? "border-rose-500/60 bg-rose-950/25 shadow-lg shadow-rose-950/40" : "border-slate-700/60 bg-slate-800/50"}`}
        >
            <div className={`flex items-center gap-3 px-5 py-2.5 border-b ${live ? "border-rose-500/30 bg-rose-600/15" : "border-slate-700/50 bg-slate-900/40"}`}>
                <span className={`text-xs font-black tracking-widest px-2.5 py-1 rounded ${live ? "bg-rose-600 text-white" : "bg-slate-700 text-slate-200"}`}>
                    {live ? "LIVE · REAL MONEY" : "PAPER · SIMULATED"}
                </span>
                <span className={`text-sm font-semibold ${live ? "text-rose-100" : "text-slate-200"}`}>{p.trackLabel}</span>
            </div>
            <dl className="grid grid-cols-2 lg:grid-cols-4 divide-x divide-y lg:divide-y-0 divide-slate-700/40">
                <div className="px-5 py-4">
                    <dt className="label-caps">{p.equityLabel ?? "Equity"}</dt>
                    <dd className="text-2xl font-black text-white mt-1 num">{p.equity}</dd>
                </div>
                <div className="px-5 py-4">
                    <dt className="label-caps">{p.todayLabel ?? "Today's P&L"}</dt>
                    <dd className={`text-2xl font-black mt-1 num ${tone[p.todayTone ?? "flat"]}`}>{p.today}</dd>
                </div>
                <div className="px-5 py-4">
                    <dt className="label-caps">Open positions</dt>
                    <dd className="text-2xl font-black text-white mt-1 num">{p.openPositions}</dd>
                </div>
                <div className="px-5 py-4">
                    <dt className="label-caps">Live execution</dt>
                    <dd className={`mt-1 flex items-center gap-2 text-lg font-bold ${p.liveArmed ? "text-rose-300" : "text-slate-300"}`}>
                        {p.liveArmed ? <ShieldAlert size={20} className="text-rose-400" /> : <ShieldCheck size={20} className="text-slate-400" />}
                        {!p.liveConfigured ? "Not configured" : p.liveArmed ? "ARMED" : "Disarmed"}
                    </dd>
                    {p.liveArmed && <p className="text-xs text-rose-300/80 mt-0.5">Signals place real orders</p>}
                </div>
            </dl>
        </section>
    );
}
