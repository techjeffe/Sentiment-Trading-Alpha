"use client";

import Link from "next/link";
import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, ChevronRight, ShieldAlert } from "lucide-react";

type Severity = "critical" | "warn" | "info";
type Item = { id: string; severity: Severity; text: string; href: string; cta: string };

const RECENT_MS = 24 * 3600 * 1000;
const DISPATCH_RECENT_MS = 7 * 24 * 3600 * 1000;   // older unacknowledged errors are history, not action items
const asUtc = (iso: string) => new Date(/(Z|[+-]\d{2}:?\d{2})$/.test(iso) ? iso : iso + "Z").getTime();

async function getJson<T>(url: string): Promise<T | null> {
    try {
        const r = await fetch(url, { cache: "no-store" });
        return r.ok ? ((await r.json()) as T) : null;
    } catch {
        return null;
    }
}

/** One list of everything that needs a human, instead of hunting across pages. */
export function NeedsAttention() {
    const [items, setItems] = useState<Item[] | null>(null);

    useEffect(() => {
        let cancelled = false;
        const load = async () => {
            const [breaker, dispatchErrors, orphans, orders, summary] = await Promise.all([
                getJson<{ circuit_breaker_fired?: boolean; reason?: string | null }>("/api/v1/alpaca/circuit-breaker/status"),
                getJson<{ id: number; symbol: string; error_message: string; trading_mode: string; created_at: string | null }[]>("/api/v1/alpaca/dispatch-errors"),
                getJson<unknown[]>("/api/v1/alpaca/orphans"),
                getJson<{ status: string | null; symbol: string; side: string; error_message: string | null; trading_mode: string; created_at: string | null }[]>("/api/v1/alpaca/orders?limit=50&mode=live"),
                getJson<{ status_counts?: Record<string, number> }>("/api/v1/trade-list/summary"),
            ]);
            const next: Item[] = [];
            if (breaker?.circuit_breaker_fired) {
                next.push({ id: "breaker", severity: "critical", text: `Live trading circuit breaker tripped${breaker.reason ? `: ${breaker.reason}` : ""}. Execution is paused until you re-enable it.`, href: "/trading", cta: "Review" });
            }
            const liveDispatch = (dispatchErrors ?? []).filter((e) => e.trading_mode === "live" && e.created_at && Date.now() - asUtc(e.created_at) < DISPATCH_RECENT_MS);
            if (liveDispatch.length) {
                next.push({ id: "dispatch", severity: "critical", text: `${liveDispatch.length} live dispatch error${liveDispatch.length > 1 ? "s" : ""} in the last 7 days, unacknowledged (latest: ${liveDispatch[0].symbol}: ${liveDispatch[0].error_message}).`, href: "/trading", cta: "Open Trading" });
            }
            if (orphans && orphans.length) {
                next.push({ id: "orphans", severity: "warn", text: `${orphans.length} orphaned broker order${orphans.length > 1 ? "s" : ""} not linked to a trade.`, href: "/trading", cta: "Review" });
            }
            const now = Date.now();
            const failed = (orders ?? []).filter((o) => o.status === "error" && o.created_at && now - asUtc(o.created_at) < RECENT_MS);
            if (failed.length) {
                next.push({ id: "failed-orders", severity: "warn", text: `${failed.length} live order${failed.length > 1 ? "s" : ""} failed in the last 24h (latest: ${failed[0].symbol} ${failed[0].side.toUpperCase()}${failed[0].error_message ? `: ${failed[0].error_message.slice(0, 110)}` : ""}).`, href: "/trading", cta: "See orders" });
            }
            const watch = summary?.status_counts?.watchlist ?? 0;
            if (watch > 0) {
                next.push({ id: "watchlist", severity: "info", text: `${watch} Trade List opportunit${watch === 1 ? "y is" : "ies are"} on the watchlist awaiting review.`, href: "/trade-list", cta: "Review" });
            }
            if (!cancelled) setItems(next);
        };
        load();
        const t = setInterval(load, 60000);
        return () => { cancelled = true; clearInterval(t); };
    }, []);

    if (items === null) return null;
    if (items.length === 0) {
        return (
            <div className="flex items-center gap-2 rounded-xl border border-emerald-500/20 bg-emerald-500/5 px-4 py-2.5 text-xs text-emerald-300">
                <CheckCircle2 size={14} /> Nothing needs your attention.
            </div>
        );
    }
    const tone: Record<Severity, string> = {
        critical: "border-rose-500/40 bg-rose-500/10 text-rose-100",
        warn: "border-amber-500/30 bg-amber-500/10 text-amber-100",
        info: "border-slate-600/50 bg-slate-800/60 text-slate-200",
    };
    return (
        <section aria-label="Needs attention" className="space-y-2">
            <h2 className="label-caps">Needs attention · {items.length}</h2>
            {items.map((it) => (
                <Link key={it.id} href={it.href} className={`flex items-center gap-3 rounded-xl border px-4 py-2.5 text-sm hover:brightness-125 transition ${tone[it.severity]}`}>
                    {it.severity === "critical" ? <ShieldAlert size={16} className="shrink-0 text-rose-300" /> : <AlertTriangle size={16} className={`shrink-0 ${it.severity === "warn" ? "text-amber-300" : "text-slate-400"}`} />}
                    <span className="flex-1">{it.text}</span>
                    <span className="inline-flex items-center gap-0.5 text-xs font-semibold opacity-80">{it.cta}<ChevronRight size={12} /></span>
                </Link>
            ))}
        </section>
    );
}
