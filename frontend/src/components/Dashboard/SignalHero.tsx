"use client";

import GlassCard from "./GlassCard";
import { Recommendation, PnLTrade } from "@/lib/types/analysis";
import { RedTeamReview } from "@/lib/types/analysis";
import { SentimentEntry } from "@/lib/types/analysis";
import RecommendationBadge from "./RecommendationBadge";
import RecommendationTooltip from "./RecommendationTooltip";
import { formatSignedScore } from "@/lib/utils/timing";
import { signalColor, signalBadge } from "@/lib/utils/formatters";
import { ChevronDown, ChevronUp, Shield } from "lucide-react";
import { useState } from "react";

interface SignalHeroProps {
    signal: any;
    redTeamReview: RedTeamReview | null | undefined;
    sentimentScores: Record<string, SentimentEntry>;
    trackedSymbols: string[];
    trackedTrades: PnLTrade[];
    onRecommendationClick: (rec: Recommendation) => void;
}

export default function SignalHero({
    signal,
    redTeamReview,
    sentimentScores,
    trackedSymbols,
    trackedTrades,
    onRecommendationClick,
}: SignalHeroProps) {
    const [showRedTeam, setShowRedTeam] = useState(false);

    if (!signal) return null;

    const recommendations: Recommendation[] = signal.recommendations ?? [];
    const overallSignal = signal.signal_type || "HOLD";
    const confidenceScore = signal.confidence_score ?? 0;
    const isDataGapHold = signal.data_gap_hold === true;
    const displaySignal = isDataGapHold ? "HOLD" : overallSignal;
    const displayLabel = isDataGapHold ? "HOLD (insufficient data)" : overallSignal;

    return (
        <GlassCard>
            {/* Hero Signal */}
            <div className="text-center mb-6">
                <p className="text-xs uppercase tracking-[0.3em] text-slate-400 mb-2">Overall Trading Signal</p>
                <div className="flex items-center justify-center gap-3 mb-2">
                    <span className={`text-5xl font-black ${signalColor(displaySignal)}`}>{displayLabel}</span>
                    <span className={`text-sm font-bold px-3 py-1 rounded-lg border ${signalBadge(displaySignal)}`}>
                        {Math.round(confidenceScore * 100)}% confidence
                    </span>
                </div>
                {isDataGapHold && (
                    <p className="text-xs text-orange-400 max-w-2xl mx-auto mt-2">
                        ⚠ Article count dropped significantly from the previous run. Positions are preserved until adequate data returns.
                    </p>
                )}
                {signal.summary && !isDataGapHold && (
                    <p className="text-sm text-slate-400 max-w-2xl mx-auto mt-2">{signal.summary}</p>
                )}
            </div>

            {/* Recommendations Grid */}
            {recommendations.length > 0 && (
                <div className="mb-6">
                    <p className="text-xs uppercase tracking-wider text-slate-400 mb-3">Recommendations</p>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        {recommendations.map((rec, idx) => {
                            const underlying = rec.underlying_symbol || rec.symbol;
                            const executionSymbol = rec.symbol || underlying;
                            const isProxy = executionSymbol !== underlying;
                            const isShort = rec.thesis === "SHORT" || rec.action === "SELL";
                            const thesisLabel = rec.thesis || (isShort ? "SHORT" : "LONG");
                            return (
                                <button
                                    key={idx}
                                    type="button"
                                    onClick={() => onRecommendationClick(rec)}
                                    className={`text-left rounded-xl border p-4 transition-colors hover:bg-slate-800/40 ${isShort
                                        ? "border-red-500/20 bg-red-500/5"
                                        : "border-emerald-500/20 bg-emerald-500/5"
                                        }`}
                                >
                                    <div className="flex items-center justify-between mb-2">
                                        <div>
                                            <span className="text-lg font-bold text-white">{executionSymbol}</span>
                                            {isProxy && (
                                                <p className="text-xs text-slate-400">Expresses a {thesisLabel} view on {underlying}</p>
                                            )}
                                        </div>
                                        <RecommendationBadge action={rec.action} />
                                    </div>
                                    <div className="flex items-center gap-2 text-xs">
                                        <span className="text-slate-400">{rec.leverage}</span>
                                        <span className={`font-bold ${isShort ? "text-red-400" : "text-emerald-400"}`}>
                                            {thesisLabel}
                                        </span>
                                    </div>
                                </button>
                            );
                        })}
                    </div>
                </div>
            )}

            {/* Per-symbol cards */}
            <div className="mb-6">
                <p className="label-caps mb-3">By symbol</p>
                {(() => {
                    // Include any scored symbol, even ones outside the tracked list (e.g. discovered tickers).
                    const withData = [...trackedSymbols.filter((sym) => sentimentScores[sym]), ...Object.keys(sentimentScores).filter((sym) => !trackedSymbols.includes(sym))];
                    const noData = trackedSymbols.filter((sym) => !sentimentScores[sym]);
                    return (
                        <>
                            <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-4 gap-3">
                                {withData.map((symbol) => {
                                    const sent = sentimentScores[symbol];
                                    const rec = recommendations.find((r) => (r.underlying_symbol || r.symbol) === symbol);
                                    const action: "BUY" | "SELL" | "HOLD" = rec?.action === "BUY" || rec?.action === "SELL" ? rec.action : "HOLD";
                                    const tone = action === "BUY"
                                        ? "border-emerald-500/40 bg-emerald-500/5"
                                        : action === "SELL" ? "border-red-500/40 bg-red-500/5" : "border-slate-700/60 bg-slate-800/30";
                                    const badge = action === "BUY"
                                        ? "bg-emerald-500/20 text-emerald-300"
                                        : action === "SELL" ? "bg-red-500/20 text-red-300" : "bg-slate-700/60 text-slate-300";
                                    const row = (label: string, val: string, cls: string) => (
                                        <div className="flex justify-between text-xs">
                                            <span className="text-slate-400">{label}</span>
                                            <span className={`font-mono font-bold ${cls}`}>{val}</span>
                                        </div>
                                    );
                                    return (
                                        <div key={symbol} className={`rounded-xl border p-3 ${tone}`}>
                                            <div className="flex items-center justify-between mb-2">
                                                <span className="text-sm font-bold text-white">{symbol}</span>
                                                <span className={`text-xs font-bold px-2 py-0.5 rounded ${badge}`}>{action}</span>
                                            </div>
                                            <div className="space-y-1">
                                                {row("Bluster", formatSignedScore(sent.market_bluster), sent.market_bluster >= 0 ? "text-emerald-400" : "text-red-400")}
                                                {row("Policy", formatSignedScore(sent.policy_change), sent.policy_change >= 0 ? "text-emerald-400" : "text-red-400")}
                                                {row("Confidence", `${Math.round(sent.confidence * 100)}%`, "text-blue-400")}
                                            </div>
                                        </div>
                                    );
                                })}
                            </div>
                            {withData.length === 0 && (
                                <p className="text-sm text-slate-400">No symbol-level scores were produced in this run.</p>
                            )}
                            {noData.length > 0 && (
                                <p className="text-xs text-slate-400 mt-3">
                                    No articles scored this run: <span className="font-mono text-slate-300">{noData.join(", ")}</span>
                                </p>
                            )}
                        </>
                    );
                })()}
            </div>

            {/* Red Team Review */}
            {redTeamReview && redTeamReview.symbol_reviews && redTeamReview.symbol_reviews.length > 0 && (
                <div>
                    <button
                        type="button"
                        onClick={() => setShowRedTeam(!showRedTeam)}
                        className="flex items-center gap-2 text-xs font-semibold text-slate-400 hover:text-slate-200 transition-colors"
                    >
                        <Shield size={14} />
                        <span>Red Team Review</span>
                        {showRedTeam ? <ChevronUp size={12} /> : <ChevronDown size={12} />}
                    </button>
                    {showRedTeam && (
                        <div className="mt-3 space-y-3">
                            <div className="rounded-lg border border-slate-700/50 bg-slate-900/50 px-4 py-3">
                                <p className="text-xs text-slate-400 mb-2">{redTeamReview.summary}</p>
                                {redTeamReview.portfolio_risks && redTeamReview.portfolio_risks.length > 0 && (
                                    <ul className="space-y-1">
                                        {redTeamReview.portfolio_risks.map((risk, idx) => (
                                            <li key={idx} className="text-xs text-slate-400">• {risk}</li>
                                        ))}
                                    </ul>
                                )}
                            </div>
                            {redTeamReview.symbol_reviews.map((review, idx) => (
                                <div key={idx} className="rounded-lg border border-slate-700/50 bg-slate-800/30 p-4">
                                    <div className="flex items-center justify-between mb-2">
                                        <span className="text-sm font-bold text-white">{review.symbol}</span>
                                        <RecommendationBadge action={review.adjusted_signal === "HOLD" ? (review.current_recommendation === "BUY" ? "SELL" : "BUY") : (review.adjusted_signal as "BUY" | "SELL")} />
                                    </div>
                                    <p className="text-xs text-slate-400 mb-2">{review.rationale}</p>
                                    <div className="grid grid-cols-2 gap-2 text-xs">
                                        <div>
                                            <span className="text-slate-400">Stop Loss: </span>
                                            <span className="font-mono text-red-400">{review.stop_loss_pct}%</span>
                                        </div>
                                        <div>
                                            <span className="text-slate-400">Urgency: </span>
                                            <span className={`font-mono font-bold ${review.adjusted_urgency === "HIGH" ? "text-red-400" :
                                                review.adjusted_urgency === "MEDIUM" ? "text-yellow-400" : "text-slate-400"
                                                }`}>{review.adjusted_urgency}</span>
                                        </div>
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            )}
        </GlassCard>
    );
}
