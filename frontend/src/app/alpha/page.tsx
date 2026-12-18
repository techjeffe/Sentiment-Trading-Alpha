"use client";

import { useState, useEffect, useCallback } from "react";
import { AppHeader } from "@/components/AppHeader";
import { RefreshCw, BarChart2, ShieldCheck, Activity } from "lucide-react";

// ── Types ─────────────────────────────────────────────────────────────────────

type BucketRow = {
  label: string;
  n: number;
  matured: number;
  immature: number;
  fwd: Record<string, number | null>;
  alpha: Record<string, number | null>;
};
type SymbolRow = {
  symbol: string;
  score: number;
  as_of: string;
  status: string;
  has_prices: boolean;
  fwd: Record<string, number>;
  alpha: Record<string, number>;
};
type ScoreValidationResponse = {
  as_of: string;
  benchmark: string;
  total_opportunities: number;
  matured: number;
  immature: number;
  horizons: string[];
  buckets: BucketRow[];
  symbols: SymbolRow[];
  hit_rate_5d: { positive: number; n: number };
  last_refresh: string | null;
  error?: string;
};

const HORIZON_LABELS: Record<string, string> = { "5": "5d", "10": "10d", "20": "20d" };

function fmt(v: number | null | undefined, decimals = 2): string {
  if (v == null) return "—";
  return `${v >= 0 ? "+" : ""}${v.toFixed(decimals)}%`;
}

function cellClass(v: number | null | undefined): string {
  if (v == null) return "text-slate-600 italic";
  if (v > 0) return "text-emerald-400";
  if (v < 0) return "text-red-400";
  return "text-slate-300";
}

function Section({ title, subtitle, icon, children }: {
  title: string; subtitle?: string; icon: React.ReactNode; children: React.ReactNode;
}) {
  return (
    <section className="bg-slate-900 border border-slate-700 rounded-xl p-5">
      <div className="flex items-center gap-2 mb-1">
        <span>{icon}</span>
        <h2 className="text-slate-200 font-semibold text-sm">{title}</h2>
      </div>
      {subtitle && <p className="text-xs text-slate-500 mb-3">{subtitle}</p>}
      {children}
    </section>
  );
}

// ── Main page ─────────────────────────────────────────────────────────────────

export default function AlphaPage() {
  const [data, setData] = useState<ScoreValidationResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch("/api/alpha/score-validation", { cache: "no-store" });
      if (!res.ok) {
        setData(null);
        setError("Backend unreachable — is the API running on port 8000?");
        return;
      }
      const json = await res.json();
      if (json?.error) {
        setData(null);
        setError(json.error);
        return;
      }
      setData(json);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const horizons = data?.horizons ?? [];
  const hasBuckets = (data?.buckets ?? []).some(b => b.n > 0);
  const hasSymbols = (data?.symbols ?? []).length > 0;

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      <AppHeader
        title="Alpha Analytics"
        titleGradient="from-violet-400 to-emerald-400"
        subtitle="Score → outcome validation — does a high rating actually beat a low one?"
      >
        <button
          onClick={load}
          disabled={loading}
          className="flex items-center gap-1.5 text-xs bg-violet-600 hover:bg-violet-500 disabled:opacity-50 text-white px-3 py-1.5 rounded-lg transition-colors"
        >
          <RefreshCw size={12} className={loading ? "animate-spin" : ""} />
          Refresh
        </button>
      </AppHeader>

      <main className="max-w-6xl mx-auto px-6 py-6 space-y-6">
        {error && (
          <div className="bg-red-900/30 border border-red-700 text-red-300 rounded-lg px-4 py-3 text-sm">{error}</div>
        )}

        {data && (
          <>
            {/* ── Overview chips ── */}
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
              <div className="rounded-xl border border-slate-700 bg-slate-900 p-4">
                <div className="text-xs text-slate-500 mb-1">Opportunities</div>
                <div className="text-2xl font-bold text-white">{data.total_opportunities}</div>
              </div>
              <div className="rounded-xl border border-slate-700 bg-slate-900 p-4">
                <div className="text-xs text-slate-500 mb-1">Matured outcomes</div>
                <div className="text-2xl font-bold text-emerald-400">
                  {data.matured}<span className="text-sm text-slate-500 ml-1">/ {data.total_opportunities}</span>
                </div>
                <div className="text-[11px] text-slate-500 mt-1">forward windows elapsed</div>
              </div>
              <div className="rounded-xl border border-slate-700 bg-slate-900 p-4">
                <div className="text-xs text-slate-500 mb-1">5d hit rate</div>
                <div className="text-2xl font-bold text-white">
                  {data.matured > 0
                    ? `${Math.round((data.hit_rate_5d.positive / data.hit_rate_5d.n) * 100)}%`
                    : "—"}
                </div>
                <div className="text-[11px] text-slate-500 mt-1">
                  {data.matured > 0 ? `${data.hit_rate_5d.positive}/${data.hit_rate_5d.n} positive` : "not enough data yet"}
                </div>
              </div>
              <div className="rounded-xl border border-slate-700 bg-slate-900 p-4">
                <div className="text-xs text-slate-500 mb-1">Price data last refreshed</div>
                <div className="text-base font-bold text-slate-200">{data.last_refresh ?? "—"}</div>
                <div className="text-[11px] text-slate-500 mt-1">auto-refreshed daily vs {data.benchmark}</div>
              </div>
            </div>

            {/* ── Truth gate ── */}
            {data.matured === 0 && (
              <div className="bg-amber-900/20 border border-amber-700/60 rounded-xl px-4 py-3 text-sm text-amber-200">
                <span className="font-semibold">No conclusions yet.</span> All {data.total_opportunities} scored
                opportunities are still immature — their 5/10/20-day forward windows haven't elapsed. The scores are a
                hypothesis until this table fills with matured outcomes. The auto-run scheduler refreshes price data
                daily; check back as windows mature.
              </div>
            )}
            {data.matured > 0 && (
              <div className="bg-emerald-900/20 border border-emerald-700/60 rounded-xl px-4 py-3 text-sm text-emerald-200">
                {data.matured} matured outcomes in the table — a bucket only earns the right to be "trusted"
                when it shows consistent positive alpha vs {data.benchmark} across a healthy sample.
              </div>
            )}

            {/* ── Bucket table ── */}
            <Section
              title="Mean forward return & alpha by score bucket"
              subtitle={`Each bucket shows the average return over horizon trading days after the score was assigned, plus alpha vs ${data.benchmark}. Means report only matured rows.`}
              icon={<BarChart2 size={14} className="text-violet-400" />}
            >
              {hasBuckets ? (
                <table className="w-full text-sm">
                  <thead>
                    <tr className="text-left text-xs text-slate-500 border-b border-slate-700">
                      <th className="py-2 pr-3">Score</th>
                      <th className="py-2 pr-3">n</th>
                      <th className="py-2 pr-3">immature</th>
                      {horizons.map(h => (
                        <th key={h} className="py-2 pr-3">{HORIZON_LABELS[h] ?? h} return</th>
                      ))}
                      {horizons.map(h => (
                        <th key={`a-${h}`} className="py-2 pr-3 text-violet-300">α vs {data.benchmark}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {data.buckets.map(b => (
                      <tr key={b.label} className="border-b border-slate-800">
                        <td className="py-2 pr-3 font-semibold text-slate-200">{b.label}</td>
                        <td className="py-2 pr-3 text-slate-300">{b.n}</td>
                        <td className="py-2 pr-3 text-amber-400/80">{b.immature}</td>
                        {horizons.map(h => (
                          <td key={h} className={`py-2 pr-3 ${cellClass(b.fwd[h])}`}>{fmt(b.fwd[h])}</td>
                        ))}
                        {horizons.map(h => (
                          <td key={`a-${h}`} className={`py-2 pr-3 ${cellClass(b.alpha[h])}`}>{fmt(b.alpha[h])}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              ) : (
                <p className="text-xs text-slate-500">No scored opportunities yet — run discovery and analysis to populate ratings.</p>
              )}
            </Section>

            {/* ── Per-symbol table ── */}
            <Section
              title="Per-symbol outcomes"
              subtitle="Every scored opportunity and its realized forward returns (dash = window not yet matured, or no price history for the symbol)."
              icon={<Activity size={14} className="text-emerald-400" />}
            >
              {hasSymbols ? (
                <div className="max-h-96 overflow-y-auto">
                  <table className="w-full text-sm">
                    <thead className="sticky top-0 bg-slate-900">
                      <tr className="text-left text-xs text-slate-500 border-b border-slate-700">
                        <th className="py-2 pr-3">Symbol</th>
                        <th className="py-2 pr-3">Score</th>
                        <th className="py-2 pr-3">Status</th>
                        <th className="py-2 pr-3">Scored</th>
                        {horizons.map(h => (
                          <th key={h} className="py-2 pr-3">{HORIZON_LABELS[h] ?? h} return</th>
                        ))}
                        {horizons.map(h => (
                          <th key={`a-${h}`} className="py-2 pr-3 text-violet-300">α</th>
                        ))}
                      </tr>
                    </thead>
                    <tbody>
                      {[...data.symbols]
                        .sort((a, b) => b.score - a.score)
                        .map(s => (
                          <tr key={`${s.symbol}-${s.as_of}`} className="border-b border-slate-800">
                            <td className="py-1.5 pr-3 font-semibold text-slate-200">
                              {s.symbol}
                              {!s.has_prices && <span className="ml-1 text-[10px] text-red-400" title="No price history">⚠</span>}
                            </td>
                            <td className="py-1.5 pr-3">
                              <span className={`px-2 py-0.5 rounded-full text-xs font-bold ${s.score >= 70 ? "bg-green-500/20 text-green-300" : s.score >= 50 ? "bg-blue-500/20 text-blue-300" : s.score >= 30 ? "bg-yellow-500/20 text-yellow-300" : "bg-red-500/20 text-red-300"}`}>
                                {s.score}
                              </span>
                            </td>
                            <td className="py-1.5 pr-3 text-slate-400">{s.status}</td>
                            <td className="py-1.5 pr-3 text-slate-500">{s.as_of}</td>
                            {horizons.map(h => (
                              <td key={h} className={`py-1.5 pr-3 ${cellClass(s.fwd[h] ?? null)}`}>{fmt(s.fwd[h] ?? null)}</td>
                            ))}
                            {horizons.map(h => (
                              <td key={`a-${h}`} className={`py-1.5 pr-3 ${cellClass(s.alpha[h] ?? null)}`}>{fmt(s.alpha[h] ?? null)}</td>
                            ))}
                          </tr>
                        ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="text-xs text-slate-500">No scored opportunities yet.</p>
              )}
            </Section>

            {/* ── Confidence caveat ── */}
            <Section
              title="What this does (and doesn't) prove"
              icon={<ShieldCheck size={14} className="text-amber-400" />}
            >
              <ul className="text-xs text-slate-400 space-y-1.5 list-disc list-inside">
                <li><span className="text-slate-200">Alpha</span> is excess return vs {data.benchmark} — a score "working" means high buckets beat low buckets <em>after the fact</em>, not that it felt predictive.</li>
                <li><span className="text-slate-200">Score ≠ profitability.</span> The rating measures catalyst + corroboration (insider buys, filings, volume, news), not expected return — a "good" score can still mean the event already got priced in.</li>
                <li><span className="text-slate-200">Small samples lie.</span> A few matured rows per bucket prove nothing; withhold trust until each bucket has a healthy sample of matured outcomes.</li>
                <li>Ratings are recomputed on analyze from stored evidence (insider + filings + volume + news). The listed forward windows are measured from when the score was assigned.</li>
              </ul>
            </Section>
          </>
        )}

        {!data && !error && (
          <div className="text-center py-12">
            <div className="inline-block animate-spin rounded-full h-8 w-8 border-b-2 border-violet-500"></div>
            <p className="mt-2 text-slate-400 text-sm">Loading score validation…</p>
          </div>
        )}
      </main>
    </div>
  );
}
