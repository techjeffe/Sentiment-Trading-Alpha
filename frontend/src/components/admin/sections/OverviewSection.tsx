"use client";

import { AppConfig } from "@/lib/utils/config-normalizer";

type RiskOption = {
    key: string;
    label: string;
    tagline: string;
    description: string;
    maxLeverage: string;
    color: string;
};

type OverviewSectionProps = {
    config: AppConfig;
    setConfig: React.Dispatch<React.SetStateAction<AppConfig>>;
    isAdvancedMode: boolean;
    riskOptions: RiskOption[];
    onSelectRiskProfile: (profile: string) => void;
};

const activeColorStyles: Record<string, string> = {
    blue: "border-blue-400 bg-blue-500/10 text-blue-100",
    teal: "border-teal-400 bg-teal-500/10 text-teal-100",
    amber: "border-amber-400 bg-amber-500/10 text-amber-100",
    rose: "border-rose-400 bg-rose-500/10 text-rose-100",
};

export function OverviewSection({ config, setConfig, isAdvancedMode, riskOptions, onSelectRiskProfile }: OverviewSectionProps) {
    return (
        <section id="overview" className="scroll-mt-24 rounded-2xl border border-slate-800 bg-slate-900/70 p-5 space-y-5">

            {/* 1. Risk profile — TOP */}
            <div>
                <p className="text-xs text-slate-400 mb-3">Risk profile & leverage</p>
                <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                    {riskOptions.map((option) => {
                        const isActive = (config.risk_profile || "standard") === option.key;
                        return (
                            <button
                                key={option.key}
                                type="button"
                                onClick={() => onSelectRiskProfile(option.key)}
                                className={`rounded-xl border px-4 py-3 text-left transition-colors ${isActive
                                    ? activeColorStyles[option.color]
                                    : "border-slate-800 bg-slate-950/60 text-slate-300"
                                    }`}
                            >
                                <p className="text-sm font-semibold">{option.label}</p>
                                <p className="mt-0.5 text-xs text-slate-400 font-medium">{option.tagline}</p>
                                <p className="mt-1.5 text-xs text-slate-400">{option.description}</p>
                                <p className="mt-2 text-xs font-mono text-slate-500">{option.maxLeverage}</p>
                            </button>
                        );
                    })}
                </div>
            </div>

            {/* 4. Red-team — always visible */}
            <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-4">
                <label className="flex items-start gap-3 cursor-pointer">
                    <input
                        type="checkbox"
                        checked={config.red_team_enabled}
                        onChange={(e) => setConfig((c) => ({ ...c, red_team_enabled: e.target.checked }))}
                        className="mt-1 h-4 w-4 rounded border-slate-600 bg-slate-800 text-blue-500 focus:ring-blue-500"
                    />
                    <span className="block">
                        <span className="text-sm font-semibold text-slate-200">Red-team risk review</span>
                        <span className="block mt-1 text-xs text-slate-400 leading-relaxed">
                            Adversarial pass that re-reads the blue-team signal looking for bias, source skew, and overlooked risks.
                            Disabling saves one Ollama call per analysis (~30–60s on a slow box) at the cost of the bias countercheck.
                        </span>
                    </span>
                </label>
            </div>

            {/* 6. Advanced: article volume */}
            {isAdvancedMode && (
                <div>
                    <p className="text-xs text-slate-400 mb-1">Article volume</p>
                    <p className="text-xs text-slate-400 mb-3">
                        Max posts ingested per analysis. Lower = faster Stage 2. Higher = broader signal coverage.
                    </p>
                    <div className="grid grid-cols-4 gap-2">
                        {[5, 15, 25, 50].map((n) => (
                            <button
                                key={n}
                                type="button"
                                onClick={() => setConfig((c) => ({ ...c, max_posts: n }))}
                                className={`rounded-lg border px-3 py-2 text-sm transition-colors ${config.max_posts === n
                                    ? "border-blue-400 bg-blue-500/10 text-blue-100 font-semibold"
                                    : "border-slate-800 bg-slate-950/60 text-slate-300 hover:border-slate-700"
                                    }`}
                            >
                                {n}
                            </button>
                        ))}
                    </div>
                </div>
            )}

            {/* 7. Advanced: parallel Stage 2 slots */}
            {isAdvancedMode && (
                <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-4">
                    <label className="block">
                        <span className="text-sm font-semibold text-slate-200">Parallel Stage 2 slots</span>
                        <p className="mt-1 text-xs text-slate-400 leading-relaxed">
                            Number of Stage 2 specialist calls that may run concurrently. <span className="font-semibold text-slate-200">1</span> = serialized (safe default).
                        </p>
                        <input
                            type="number"
                            min={1}
                            max={8}
                            value={config.ollama_parallel_slots}
                            onChange={(e) => setConfig((c) => ({ ...c, ollama_parallel_slots: Math.max(1, Math.min(8, parseInt(e.target.value) || 1)) }))}
                            className="mt-3 w-full rounded-lg border border-slate-700 bg-slate-800 px-3 py-2 text-sm text-white outline-none focus:border-blue-400"
                        />
                        {config.ollama_parallel_slots > 1 && (
                            <p className="mt-2 text-xs text-amber-400 leading-relaxed">
                                ⚠ For local Ollama: requires GPU VRAM headroom AND <code className="font-mono text-amber-300">OLLAMA_NUM_PARALLEL={config.ollama_parallel_slots}</code> set on the Ollama side. For cloud APIs (OpenRouter, OpenAI): safe to increase to 4-8x for faster analysis.
                            </p>
                        )}
                    </label>
                </div>
            )}
        </section>
    );
}
