"use client";

import { useEffect, useMemo, useState } from "react";
import Link from "next/link";
import { useSearchParams } from "next/navigation";
import { Trash2, FileText, BarChart2, RefreshCw, Search, X, RotateCw } from "lucide-react";
import { SourceDetailModal } from "./components/SourceDetailModal";
import { PageShell } from "@/components/PageShell";
import { useSort, SortTh } from "@/components/trading/sortable";
import { useDebugMode } from "@/lib/useDebugMode";
import { parseReasoning } from "./parse";

interface TradingOpportunity {
  id: number;
  symbol: string;
  company_name: string | null;
  score: number;
  sentiment: string;
  reasoning: string;
  source_count: number;
  signal_count: number;
  is_pump_and_dump: boolean;
  flags: string[];
  sources: string[];
  max_insider_value: number | null;
  added_at: string;
  analyzed_at: string | null;
  status: string;
  notes: string | null;
}

interface TradeListSummary {
  status_counts: { [key: string]: number };
  average_score: number;
  total_opportunities: number;
  top_opportunities: Array<{
    symbol: string;
    score: number;
    sentiment: string;
  }>;
}

function scoreLabel(score: number): string {
  if (score >= 70) return "Strong signal";
  if (score >= 50) return "Moderate signal";
  if (score >= 30) return "Weak signal";
  return "Noise";
}

export default function TradeListPage() {
  const [opportunities, setOpportunities] = useState<TradingOpportunity[]>([]);
  const [summary, setSummary] = useState<TradeListSummary | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState("watchlist");
  const [minScore, setMinScore] = useState(0);
  const [newCount, setNewCount] = useState(0);
  const [discovering, setDiscovering] = useState(false);
  const [scanOptionsOpen, setScanOptionsOpen] = useState(false);
  const [scanMinScore, setScanMinScore] = useState(30);
  const [scanMaxResults, setScanMaxResults] = useState(20);
  const [lastScan, setLastScan] = useState<{ articles: number; tickers: number; found: number; secs: number | null } | null>(null);
  const [sourceModalOpp, setSourceModalOpp] = useState<TradingOpportunity | null>(null);
  const [analyzingId, setAnalyzingId] = useState<number | null>(null);
  const [analyzeError, setAnalyzeError] = useState<string | null>(null);
  const [analyzingAll, setAnalyzingAll] = useState(false);
  const [analyzeAllNote, setAnalyzeAllNote] = useState<string | null>(null);
  const [selected, setSelected] = useState<TradingOpportunity | null>(null);
  const [confirmRemove, setConfirmRemove] = useState(false);
  const [search, setSearch] = useState("");
  const [toast, setToast] = useState<{ kind: "ok" | "err"; msg: string } | null>(null);
  const [debugMode] = useDebugMode();

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 5000);
    return () => clearTimeout(t);
  }, [toast]);

  // Keep the open drawer in sync with refreshed data; close it if the row disappeared.
  useEffect(() => {
    setSelected((cur) => (cur ? opportunities.find((o) => o.id === cur.id) ?? null : cur));
  }, [opportunities]);
  useEffect(() => { setConfirmRemove(false); }, [selected?.id]);
  useEffect(() => {
    if (!selected) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setSelected(null); };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [selected]);

  // Human-readable labels for signal sources, shown inline so users don't
  // have to open the source modal to understand what drove the score.
  const SOURCE_LABELS: Record<string, string> = {
    NEWS: "News",
    SEC_INSIDER: "Insider Buying",
    SEC_FILING: "SEC Filing",
    REDDIT: "Reddit",
    TWITTER: "Twitter/X",
    STOCKTWITS: "StockTwits",
    OPTIONS_FLOW: "Options Flow",
    VOLUME_SPIKE: "Volume Spike",
    CONGRESS: "Congress Trading",
    POLYMARKET: "Polymarket",
  };

  const sourceLabel = (name: string) =>
    SOURCE_LABELS[name] || name.replace(/_/g, " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase());

  // Check if opportunity is new (added in last 24 hours)
  const isNew = (addedAt: string) => {
    const addedDate = new Date(addedAt);
    const now = new Date();
    const hoursDiff = (now.getTime() - addedDate.getTime()) / (1000 * 60 * 60);
    return hoursDiff <= 24;
  };

  const fetchTradeList = async () => {
    setLoading(true);
    setError(null);
    
    try {
      const [listResponse, summaryResponse] = await Promise.all([
        fetch(`/api/v1/trade-list/?status=${statusFilter}&min_score=${minScore}`),
        fetch('/api/v1/trade-list/summary'),
      ]);
      
      if (!listResponse.ok) {
        throw new Error(`API error: ${listResponse.status}`);
      }
      
      if (!summaryResponse.ok) {
        throw new Error(`Summary API error: ${summaryResponse.status}`);
      }
      
      const listData = await listResponse.json();
      const summaryData = await summaryResponse.json();
      
      setOpportunities(listData);
      setSummary(summaryData);
      
      // Count new opportunities (added in last 24 hours)
      const newOpps = listData.filter((opp: TradingOpportunity) => isNew(opp.added_at));
      setNewCount(newOpps.length);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to fetch trade list");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    fetchTradeList();
    // Poll for new opportunities every 2 minutes
    const interval = setInterval(fetchTradeList, 120000);
    return () => clearInterval(interval);
  }, [statusFilter, minScore]);

  const runDiscovery = async () => {
    setDiscovering(true);
    setError(null);
    try {
      // Note trailing slash: the route is /api/v1/discover/ ; hitting it
      // without the slash relies on a 307 redirect that some clients drop.
      const response = await fetch(`/api/v1/discover/?auto_add=true&min_score=${scanMinScore}&max_results=${scanMaxResults}`);
      if (!response.ok) {
        throw new Error(`Discovery API error: ${response.status}`);
      }
      const data = await response.json();
      setLastScan({
        articles: data.total_articles_processed ?? 0,
        tickers: data.tickers_discovered ?? 0,
        found: data.opportunities_found ?? 0,
        secs: typeof data.execution_time_seconds === "number" ? data.execution_time_seconds : null,
      });
      // Refresh the list so newly auto-added opportunities appear immediately.
      await fetchTradeList();
      setToast({ kind: "ok", msg: `Discovery complete: ${data.opportunities_found} opportunities found` });
    } catch (err) {
      setError(err instanceof Error ? err.message : "Discovery failed");
    } finally {
      setDiscovering(false);
    }
  };

  const removeFromTradeList = async (opportunityId: number, symbol: string) => {
    try {
      const response = await fetch(`/api/v1/trade-list/${opportunityId}`, { method: 'DELETE' });
      if (!response.ok) throw new Error(`API error: ${response.status}`);
      setToast({ kind: "ok", msg: `${symbol} removed from the trade list` });
      setSelected(null);
      fetchTradeList();
    } catch (err) {
      setToast({ kind: "err", msg: err instanceof Error ? err.message : 'Failed to remove' });
    }
  };

  const updateStatus = async (opportunityId: number, symbol: string, newStatus: string) => {
    try {
      const response = await fetch(`/api/v1/trade-list/${opportunityId}/status`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ status: newStatus }),
      });
      if (!response.ok) throw new Error(`API error: ${response.status}`);
      setToast({ kind: "ok", msg: `${symbol} moved to ${newStatus}` });
      fetchTradeList();
    } catch (err) {
      setToast({ kind: "err", msg: err instanceof Error ? err.message : 'Failed to update status' });
    }
  };

  const analyzeOpportunity = async (opp: TradingOpportunity) => {
    setAnalyzingId(opp.id);
    setAnalyzeError(null);
    try {
      const response = await fetch(`/api/v1/trade-list/${opp.id}/analyze`, {
        method: 'POST',
      });
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error(data?.detail || `Analysis failed (${response.status})`);
      }
      await fetchTradeList();
    } catch (err) {
      setAnalyzeError(err instanceof Error ? err.message : "Analysis failed");
    } finally {
      setAnalyzingId(null);
    }
  };

  const runAnalyzeAll = async () => {
    setAnalyzingAll(true);
    setAnalyzeAllNote(null);
    try {
      const response = await fetch('/api/v1/trade-list/analyze-all', {
        method: 'POST',
      });
      if (!response.ok) {
        const data = await response.json().catch(() => null);
        throw new Error(data?.detail || `Analysis failed (${response.status})`);
      }
      const data = await response.json();
      setAnalyzeAllNote(
        data.count > 0
          ? `Analysis started for ${data.count} opportunities — cards update as each symbol completes.`
          : "No opportunities to analyze."
      );
    } catch (err) {
      setAnalyzeError(err instanceof Error ? err.message : "Analysis failed");
    } finally {
      setAnalyzingAll(false);
    }
  };

  const scoreTone = (score: number) =>
    score >= 70 ? "bg-green-500" : score >= 50 ? "bg-blue-500" : score >= 30 ? "bg-yellow-500" : "bg-red-500";

  const formatMoney = (v: number) => {
    if (v >= 1_000_000) return `$${(v / 1_000_000).toFixed(2)}M`;
    if (v >= 1_000) return `$${(v / 1_000).toFixed(0)}K`;
    return `$${v.toFixed(0)}`;
  };

  const fmtWhen = (iso: string | null) => (iso ? new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—");

  const visible = useMemo(() => {
    const q = search.trim().toLowerCase();
    if (!q) return opportunities;
    return opportunities.filter((o) =>
      o.symbol.toLowerCase().includes(q) || (o.company_name ?? "").toLowerCase().includes(q) || o.sources.some((s) => sourceLabel(s).toLowerCase().includes(q)));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [opportunities, search]);

  const tableSort = useSort(visible, {
    score: (o) => o.score,
    ticker: (o) => o.symbol,
    company: (o) => o.company_name,
    sources: (o) => o.source_count,
    status: (o) => o.status,
    confidence: (o) => parseReasoning(o.reasoning).confidencePct,
    when: (o) => new Date(o.analyzed_at ?? o.added_at).getTime(),
  }, { key: "score", dir: "desc" });

  const statusPill = (status: string) =>
    status === "watchlist" ? "bg-slate-600/30 text-slate-200"
      : status === "trading" ? "bg-green-500/20 text-green-300" : "bg-gray-500/20 text-gray-300";

  const sel = selected;
  const selParsed = sel ? parseReasoning(sel.reasoning) : null;

  return (
    <PageShell
      title="Trade List"
      icon={<BarChart2 size={20} className="text-blue-400" />}
      subtitle="Opportunities discovered from news and filings — review, analyze, then start trading or dismiss"
      actions={
        <>
          {newCount > 0 && (
            <span className="px-3 py-1 bg-green-500 text-white text-xs font-bold rounded-full">{newCount} new</span>
          )}
          <button
            onClick={runAnalyzeAll}
            disabled={analyzingAll}
            className="border border-slate-600 hover:bg-slate-800 disabled:opacity-60 text-slate-100 px-4 py-2 rounded-lg text-sm font-medium transition-colors"
            title="Run full sentiment analysis on all watchlist and trading opportunities in the background"
          >
            {analyzingAll ? "Starting…" : "Analyze all"}
          </button>
          <div className="relative">
            <button
              onClick={() => setScanOptionsOpen((o) => !o)}
              aria-expanded={scanOptionsOpen}
              className="border border-slate-600 hover:bg-slate-800 text-slate-100 px-3 py-2 rounded-lg text-sm font-medium transition-colors"
              title="Scan options"
            >
              Scan options
            </button>
            {scanOptionsOpen && (
              <div className="absolute right-0 top-full mt-2 z-30 w-60 rounded-lg border border-slate-700 bg-slate-900 p-3 shadow-xl space-y-3">
                <label className="flex flex-col text-xs text-slate-400 gap-1">
                  Min score to keep
                  <input type="number" min={0} max={100} value={scanMinScore}
                    onChange={(e) => setScanMinScore(Number(e.target.value))}
                    className="bg-slate-800 border border-slate-700 rounded-md px-3 py-1.5 text-sm text-white focus:border-blue-500 focus:outline-none" />
                </label>
                <label className="flex flex-col text-xs text-slate-400 gap-1">
                  Max results
                  <input type="number" min={1} max={100} value={scanMaxResults}
                    onChange={(e) => setScanMaxResults(Number(e.target.value))}
                    className="bg-slate-800 border border-slate-700 rounded-md px-3 py-1.5 text-sm text-white focus:border-blue-500 focus:outline-none" />
                </label>
              </div>
            )}
          </div>
          <button
            onClick={runDiscovery}
            disabled={discovering}
            className="bg-blue-600 hover:bg-blue-500 disabled:opacity-60 text-white px-4 py-2 rounded-lg text-sm font-bold transition-colors"
            title="Run discovery to find new trading opportunities"
          >
            {discovering ? "Discovering…" : "Discover new"}
          </button>
        </>
      }
    >
      {lastScan && (
        <div className="card-secondary flex flex-wrap items-center gap-x-8 gap-y-2 text-sm">
          <span className="label-caps">Last scan</span>
          <span className="text-slate-300"><strong className="text-white num">{lastScan.articles}</strong> articles processed</span>
          <span className="text-slate-300"><strong className="text-blue-300 num">{lastScan.tickers}</strong> tickers discovered</span>
          <span className="text-slate-300"><strong className="text-green-300 num">{lastScan.found}</strong> opportunities (score ≥ {scanMinScore})</span>
          {lastScan.secs != null && <span className="text-slate-400 num">{lastScan.secs.toFixed(1)}s</span>}
          <button onClick={() => setLastScan(null)} className="ml-auto text-slate-400 hover:text-white" aria-label="Dismiss scan summary"><X size={14} /></button>
        </div>
      )}

      {/* Collapsible orientation for new users */}
      <details className="card-secondary text-sm text-slate-300" open={false}>
        <summary className="cursor-pointer font-medium text-slate-100">What is the Trade List?</summary>
        <div className="mt-2 space-y-1.5 text-slate-300">
          <p>It is <strong>automatically populated</strong> with opportunities found by scanning recent news and filings for mentioned tickers; high-scoring ones land here.</p>
          <p>Select any row to read the full rationale and act on it. This list is separate from <em>Tracked Symbols</em> in Admin, which controls ongoing sentiment monitoring — <em>Start Trading</em> adds a symbol there.</p>
        </div>
      </details>

      {/* Summary + filters in one flat toolbar */}
      <section className="card-secondary space-y-3">
        {summary && (
          <dl className="flex flex-wrap gap-x-8 gap-y-2 text-sm">
            <div><dt className="label-caps">Total</dt><dd className="text-lg font-bold text-white num">{summary.total_opportunities}</dd></div>
            <div><dt className="label-caps">Watchlist</dt><dd className="text-lg font-bold text-blue-300 num">{summary.status_counts?.watchlist || 0}</dd></div>
            <div><dt className="label-caps">Trading</dt><dd className="text-lg font-bold text-green-300 num">{summary.status_counts?.trading || 0}</dd></div>
            <div><dt className="label-caps">Avg score</dt><dd className="text-lg font-bold text-purple-300 num">{summary.average_score?.toFixed(1) || 0}</dd></div>
          </dl>
        )}
        <div className="flex items-end gap-3 flex-wrap">
          <div role="tablist" aria-label="Status" className="flex items-center gap-1 rounded-lg bg-slate-800/60 border border-slate-700/50 p-1">
            {([["watchlist", "Watchlist"], ["trading", "Trading"], ["closed", "Closed"]] as const).map(([id, label]) => (
              <button
                key={id}
                role="tab"
                aria-selected={statusFilter === id}
                onClick={() => setStatusFilter(id)}
                className={`px-3 py-1.5 rounded-md text-sm font-medium ${statusFilter === id ? "bg-slate-700 text-white" : "text-slate-400 hover:text-slate-200"}`}
              >
                {label}
              </button>
            ))}
          </div>
          <label className="flex flex-col text-xs text-slate-400 gap-1">
            Min score
            <input
              type="number" min={0} max={100} value={minScore}
              onChange={(e) => setMinScore(Number(e.target.value))}
              className="bg-slate-800 border border-slate-700 rounded-md px-3 py-1.5 w-24 text-sm text-white focus:border-blue-500 focus:outline-none"
            />
          </label>
          <label className="flex flex-col text-xs text-slate-400 gap-1 flex-1 min-w-[12rem]">
            Search
            <span className="relative">
              <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-slate-500" />
              <input
                value={search} onChange={(e) => setSearch(e.target.value)}
                placeholder="Ticker, company or source"
                className="w-full bg-slate-800 border border-slate-700 rounded-md pl-9 pr-3 py-1.5 text-sm text-white focus:border-blue-500 focus:outline-none"
              />
            </span>
          </label>
          <button onClick={fetchTradeList} className="flex items-center gap-1.5 border border-slate-600 hover:bg-slate-800 text-slate-200 px-3 py-1.5 rounded-md text-sm" title="Refresh">
            <RefreshCw size={14} className={loading ? "animate-spin" : ""} /> Refresh
          </button>
        </div>
      </section>

      {error && <div className="bg-red-500/10 border border-red-500/50 text-red-300 px-4 py-3 rounded-lg">Error: {error}</div>}
      {analyzeError && <div className="bg-red-500/10 border border-red-500/50 text-red-300 px-4 py-3 rounded-lg">Analysis error: {analyzeError}</div>}
      {analyzeAllNote && <div className="bg-purple-500/10 border border-purple-500/30 text-purple-200 px-4 py-3 rounded-lg">{analyzeAllNote}</div>}

      {loading && opportunities.length === 0 ? (
        <div className="card-secondary space-y-2 animate-pulse" aria-label="Loading trade list">
          {Array.from({ length: 6 }).map((_, i) => <div key={i} className="h-10 rounded bg-slate-800/60" />)}
        </div>
      ) : visible.length > 0 ? (
        <section className="card-secondary !p-0 overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-xs uppercase tracking-wider text-slate-400 border-b border-slate-800">
                  <SortTh label="Score" sortKey="score" sort={tableSort.sort} onToggle={tableSort.toggle} />
                  <SortTh label="Ticker" sortKey="ticker" sort={tableSort.sort} onToggle={tableSort.toggle} />
                  <SortTh label="Company" sortKey="company" sort={tableSort.sort} onToggle={tableSort.toggle} />
                  <SortTh label="Sources" sortKey="sources" sort={tableSort.sort} onToggle={tableSort.toggle} />
                  <SortTh label="Status" sortKey="status" sort={tableSort.sort} onToggle={tableSort.toggle} />
                  <SortTh label="Confidence" sortKey="confidence" sort={tableSort.sort} onToggle={tableSort.toggle} align="right" />
                  <SortTh label="Updated" sortKey="when" sort={tableSort.sort} onToggle={tableSort.toggle} align="right" />
                </tr>
              </thead>
              <tbody className="divide-y divide-slate-800/80">
                {tableSort.sorted.map((opp) => {
                  const parsed = parseReasoning(opp.reasoning);
                  const active = sel?.id === opp.id;
                  return (
                    <tr
                      key={opp.id}
                      tabIndex={0}
                      role="button"
                      aria-label={`Open details for ${opp.symbol}`}
                      onClick={() => setSelected(opp)}
                      onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); setSelected(opp); } }}
                      className={`cursor-pointer transition-colors ${active ? "bg-blue-500/10" : "hover:bg-slate-800/50"} focus:outline-none focus-visible:bg-slate-800/70`}
                    >
                      <td className="px-4 py-3 w-40">
                        <div className="flex items-center gap-2">
                          <div className="h-2 w-20 rounded-full bg-slate-800 overflow-hidden" aria-hidden>
                            <div className={`h-full ${scoreTone(opp.score)}`} style={{ width: `${Math.max(0, Math.min(100, opp.score))}%` }} />
                          </div>
                          <span className="font-bold text-white num w-8 text-right">{opp.score}</span>
                        </div>
                      </td>
                      <td className="px-4 py-3 whitespace-nowrap">
                        <span className="font-bold text-white">{opp.symbol}</span>
                        {isNew(opp.added_at) && <span className="ml-2 px-1.5 py-0.5 bg-green-500 text-white text-xs font-bold rounded">NEW</span>}
                        {opp.is_pump_and_dump && <span className="ml-2 px-1.5 py-0.5 bg-red-500/20 text-red-300 text-xs font-bold rounded border border-red-500/40" title="Pump-and-dump risk flagged">P&D RISK</span>}
                      </td>
                      <td className="px-4 py-3 text-slate-300 max-w-[16rem] truncate">{opp.company_name ?? "—"}</td>
                      <td className="px-4 py-3">
                        <div className="flex items-center gap-1 flex-wrap">
                          {opp.sources.slice(0, 2).map((src) => (
                            <span key={src} className="px-2 py-0.5 rounded-full text-xs bg-blue-500/10 text-blue-200 border border-blue-500/25">{sourceLabel(src)}</span>
                          ))}
                          {opp.sources.length > 2 && <span className="text-xs text-slate-400">+{opp.sources.length - 2}</span>}
                          {opp.sources.length === 0 && <span className="text-slate-500">—</span>}
                        </div>
                      </td>
                      <td className="px-4 py-3"><span className={`px-2 py-0.5 rounded-full text-xs font-medium ${statusPill(opp.status)}`}>{opp.status}</span></td>
                      <td className="px-4 py-3 text-right num text-slate-200">{parsed.confidencePct != null ? `${Math.round(parsed.confidencePct)}%` : "—"}</td>
                      <td className="px-4 py-3 text-right text-slate-400 whitespace-nowrap num">{fmtWhen(opp.analyzed_at ?? opp.added_at)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
          <p className="px-4 py-2 text-xs text-slate-400 border-t border-slate-800">
            {visible.length} of {opportunities.length} shown · click a row for details and actions
          </p>
        </section>
      ) : (
        <div className="card-secondary text-center py-12">
          <p className="text-slate-200 text-lg mb-2">
            {opportunities.length > 0 ? "No rows match your search" : `Nothing in ${statusFilter} yet`}
          </p>
          <p className="text-slate-400 text-sm max-w-md mx-auto">
            {opportunities.length > 0
              ? "Clear the search box or lower the minimum score."
              : "New opportunities are added automatically when news analysis finds them. You can also run discovery now."}
          </p>
          {opportunities.length === 0 && (
            <button onClick={runDiscovery} disabled={discovering} className="mt-4 bg-blue-600 hover:bg-blue-500 text-white px-4 py-2 rounded-lg text-sm font-bold">
              {discovering ? "Discovering…" : "Discover new"}
            </button>
          )}
        </div>
      )}

      {/* Toast */}
      {toast && (
        <div role="status" className={`fixed bottom-6 left-1/2 -translate-x-1/2 z-[70] px-4 py-2.5 rounded-lg text-sm shadow-xl border ${toast.kind === "ok" ? "bg-emerald-950 border-emerald-600/50 text-emerald-200" : "bg-red-950 border-red-600/50 text-red-200"}`}>
          {toast.msg}
        </div>
      )}

      {/* Detail drawer */}
      {sel && selParsed && (
        <div className="fixed inset-0 z-[60]" role="dialog" aria-modal="true" aria-label={`${sel.symbol} details`}>
          <div className="absolute inset-0 bg-black/50" onClick={() => setSelected(null)} />
          <aside className="absolute right-0 top-0 h-full w-full max-w-xl flex flex-col overflow-y-auto border-l border-slate-700 bg-slate-900 shadow-2xl">
            <header className="sticky top-0 z-10 flex items-start justify-between gap-3 border-b border-slate-800 bg-slate-900/95 backdrop-blur px-5 py-4">
              <div className="min-w-0">
                <div className="flex items-center gap-2 flex-wrap">
                  <h2 className="text-2xl font-black text-white">{sel.symbol}</h2>
                  <span className={`px-2 py-0.5 rounded-full text-xs font-medium ${statusPill(sel.status)}`}>{sel.status}</span>
                  {sel.is_pump_and_dump && <span className="px-2 py-0.5 rounded bg-red-500/20 text-red-300 text-xs font-bold border border-red-500/40">P&D RISK</span>}
                </div>
                <p className="text-sm text-slate-400 truncate">{sel.company_name ?? "Unknown company"}</p>
              </div>
              <button onClick={() => setSelected(null)} aria-label="Close details" className="p-1.5 rounded-md text-slate-400 hover:text-white hover:bg-slate-800"><X size={18} /></button>
            </header>

            <div className="px-5 py-4 space-y-5 flex-1">
              <div className="grid grid-cols-3 gap-3">
                <div className="card-secondary !p-3"><p className="label-caps">Score</p><p className="text-xl font-black text-white num">{sel.score}<span className="text-sm text-slate-400">/100</span></p><p className="text-xs text-slate-400">{scoreLabel(sel.score)}</p></div>
                <div className="card-secondary !p-3"><p className="label-caps">Confidence</p><p className="text-xl font-black text-white num">{selParsed.confidencePct != null ? `${Math.round(selParsed.confidencePct)}%` : "—"}</p></div>
                <div className="card-secondary !p-3"><p className="label-caps">Signal</p><p className="text-xl font-black text-white">{selParsed.signal ?? "—"}</p></div>
              </div>

              <section>
                <h3 className="label-caps mb-1.5">Rationale</h3>
                <p className="text-sm text-slate-200 leading-relaxed">{selParsed.text || "No analysis yet — run Analyze to generate one."}</p>
                <p className="text-xs text-slate-400 mt-2">
                  {sel.analyzed_at ? `Analyzed ${new Date(sel.analyzed_at).toLocaleString()}` : "Not analyzed yet"} · added {new Date(sel.added_at).toLocaleDateString()}
                </p>
              </section>

              {sel.flags.length > 0 && (
                <section className="rounded-lg border border-red-500/30 bg-red-500/10 p-3">
                  <h3 className="text-sm font-semibold text-red-300 mb-1">Risk flags</h3>
                  <p className="text-sm text-red-200">{sel.flags.join(" • ")}</p>
                </section>
              )}

              <section>
                <h3 className="label-caps mb-1.5">Sources</h3>
                <div className="flex items-center gap-2 flex-wrap">
                  {sel.sources.map((src) => (
                    <span key={src} className="px-2 py-0.5 rounded-full text-xs bg-blue-500/10 text-blue-200 border border-blue-500/25">{sourceLabel(src)}</span>
                  ))}
                  {sel.max_insider_value != null && sel.max_insider_value > 0 && (
                    <span className="px-2 py-0.5 rounded-full text-xs bg-emerald-500/10 text-emerald-200 border border-emerald-500/30" title="Largest insider open-market purchase">Insider buy {formatMoney(sel.max_insider_value)}</span>
                  )}
                </div>
                <button onClick={() => setSourceModalOpp(sel)} className="mt-2 flex items-center gap-1.5 text-sm text-blue-300 hover:underline">
                  <FileText size={14} /> {sel.source_count} source{sel.source_count !== 1 ? "s" : ""} · {sel.signal_count} signals — view details
                </button>
              </section>

              {debugMode && (
                <section className="rounded-lg border border-slate-700 bg-slate-950/60 p-3">
                  <h3 className="label-caps mb-2">Model telemetry (debug)</h3>
                  <dl className="grid grid-cols-3 gap-2 text-xs font-mono text-slate-300">
                    <div><dt className="text-slate-500">policy</dt><dd>{selParsed.policy ?? "—"}</dd></div>
                    <div><dt className="text-slate-500">bluster</dt><dd>{selParsed.bluster ?? "—"}</dd></div>
                    <div><dt className="text-slate-500">confidence</dt><dd>{selParsed.confidencePct != null ? `${selParsed.confidencePct}%` : "—"}</dd></div>
                  </dl>
                  <p className="mt-2 text-xs font-mono text-slate-400 break-words">{sel.reasoning}</p>
                </section>
              )}
            </div>

            <footer className="sticky bottom-0 border-t border-slate-800 bg-slate-900/95 backdrop-blur px-5 py-4 space-y-2">
              <div className="flex flex-wrap gap-2">
                <button
                  onClick={() => analyzeOpportunity(sel)}
                  disabled={analyzingId === sel.id}
                  className="flex items-center gap-1.5 bg-purple-600 hover:bg-purple-500 disabled:opacity-60 text-white px-4 py-2 rounded-lg text-sm font-medium"
                  title="Pull fresh news and run full sentiment analysis on this symbol"
                >
                  <RotateCw size={14} className={analyzingId === sel.id ? "animate-spin" : ""} />
                  {analyzingId === sel.id ? "Analyzing… (1–2 min)" : sel.analyzed_at ? "Re-analyze" : "Analyze"}
                </button>
                {sel.status === "watchlist" && (
                  <>
                    <button onClick={() => updateStatus(sel.id, sel.symbol, "trading")} className="bg-green-600 hover:bg-green-500 text-white px-4 py-2 rounded-lg text-sm font-medium">Start trading</button>
                    <button onClick={() => updateStatus(sel.id, sel.symbol, "closed")} className="bg-slate-700 hover:bg-slate-600 text-white px-4 py-2 rounded-lg text-sm font-medium">Mark closed</button>
                  </>
                )}
                <Link href={`/news?symbol=${sel.symbol}`} className="px-4 py-2 rounded-lg text-sm font-medium bg-slate-800 hover:bg-slate-700 text-blue-300">View news →</Link>
              </div>
              <div className="flex items-center gap-2">
                {!confirmRemove ? (
                  <button onClick={() => setConfirmRemove(true)} className="flex items-center gap-1.5 text-sm text-red-300 hover:text-red-200 border border-red-500/40 hover:bg-red-500/10 px-3 py-1.5 rounded-lg">
                    <Trash2 size={14} /> Remove
                  </button>
                ) : (
                  <>
                    <span className="text-sm text-red-200">Remove {sel.symbol} from the trade list?</span>
                    <button onClick={() => removeFromTradeList(sel.id, sel.symbol)} className="bg-red-600 hover:bg-red-500 text-white px-3 py-1.5 rounded-lg text-sm font-semibold">Yes, remove</button>
                    <button onClick={() => setConfirmRemove(false)} className="text-sm text-slate-300 hover:text-white px-2">Cancel</button>
                  </>
                )}
              </div>
            </footer>
          </aside>
        </div>
      )}

      {/* Source Detail Modal */}
      {sourceModalOpp && (
        <SourceDetailModal
          opportunityId={sourceModalOpp.id}
          symbol={sourceModalOpp.symbol}
          onClose={() => setSourceModalOpp(null)}
        />
      )}
    </PageShell>
  );
}
