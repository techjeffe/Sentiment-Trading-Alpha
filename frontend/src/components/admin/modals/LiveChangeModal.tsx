"use client";

import { useEffect, useState } from "react";
import { ShieldAlert } from "lucide-react";

type Props = {
    open: boolean;
    title: string;
    description: string;
    /** Human-readable list of what will change (config keys / routing). */
    changes?: string[];
    accountLabel?: string;
    confirmLabel: string;
    busy?: boolean;
    onCancel: () => void;
    onConfirm: () => void;
};

const WORD = "LIVE";

/** Typed acknowledgement for anything that touches real-money execution. */
export function LiveChangeModal({ open, title, description, changes, accountLabel = "Alpaca LIVE account", confirmLabel, busy, onCancel, onConfirm }: Props) {
    const [text, setText] = useState("");
    useEffect(() => { if (open) setText(""); }, [open]);
    useEffect(() => {
        if (!open) return;
        const onKey = (e: KeyboardEvent) => { if (e.key === "Escape" && !busy) onCancel(); };
        document.addEventListener("keydown", onKey);
        return () => document.removeEventListener("keydown", onKey);
    }, [open, busy, onCancel]);
    if (!open) return null;
    const ok = text.trim().toUpperCase() === WORD;
    return (
        <div className="fixed inset-0 z-[70] flex items-center justify-center bg-black/70 backdrop-blur-sm p-4" role="dialog" aria-modal="true" aria-label={title}>
            <div className="w-full max-w-md rounded-2xl border border-rose-700/60 bg-slate-900 p-6 space-y-4 shadow-2xl">
                <div className="flex items-start gap-3">
                    <ShieldAlert className="text-rose-400 shrink-0 mt-0.5" size={22} />
                    <div>
                        <h2 className="text-base font-semibold text-white">{title}</h2>
                        <p className="text-sm text-slate-300 mt-1">{description}</p>
                    </div>
                </div>
                <div className="rounded-lg border border-rose-500/30 bg-rose-950/30 px-3 py-2 text-sm text-rose-100">
                    Target: <strong>{accountLabel}</strong> (real money)
                </div>
                {changes && changes.length > 0 && (
                    <ul className="text-sm text-slate-300 list-disc pl-5 space-y-0.5 max-h-40 overflow-y-auto">
                        {changes.map((c) => <li key={c}>{c}</li>)}
                    </ul>
                )}
                <label className="block text-xs text-slate-300">
                    Type <span className="font-mono font-bold text-rose-300">{WORD}</span> to confirm
                    <input
                        autoFocus
                        value={text}
                        onChange={(e) => setText(e.target.value)}
                        placeholder={WORD}
                        className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-sm font-mono text-white outline-none focus:border-rose-500"
                    />
                </label>
                <div className="flex justify-end gap-3">
                    <button type="button" onClick={onCancel} disabled={busy} className="px-4 py-2 text-sm text-slate-300 hover:text-white">Cancel</button>
                    <button
                        type="button"
                        disabled={!ok || busy}
                        onClick={onConfirm}
                        className="rounded-lg bg-rose-600 px-4 py-2 text-sm font-semibold text-white hover:bg-rose-500 disabled:opacity-40 disabled:cursor-not-allowed"
                    >
                        {busy ? "Working…" : confirmLabel}
                    </button>
                </div>
            </div>
        </div>
    );
}
