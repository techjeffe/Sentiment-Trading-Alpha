"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { useState, useEffect, useRef } from "react";
import { Activity, TrendingUp, FileText, Heart, Settings, BarChart3, Menu, X, Search, List, ChevronDown, Clock } from "lucide-react";
import { useAnalysis } from "@/lib/context/AnalysisContext";

type NavItem = {
  href: string;
  label: string;
  icon: React.ReactNode;
  /** One plain-language line: what is this page for? Shown in menus/tooltips for new users. */
  desc: string;
};

// Primary workflows stay prominent in the bar.
const primaryItems: NavItem[] = [
  { href: "/", label: "Dashboard", icon: <Activity size={16} />, desc: "Run an analysis and see today's BUY / SELL / HOLD signals" },
  { href: "/trading", label: "Trading", icon: <TrendingUp size={16} />, desc: "Paper and live accounts, positions, orders and P&L" },
  { href: "/trade-list", label: "Trade List", icon: <List size={16} />, desc: "Candidate trades to review, start or close" },
  { href: "/admin", label: "Admin", icon: <Settings size={16} />, desc: "Models, risk profile, data sources and broker keys" },
];

// Observability / research routes live under a quieter overflow menu.
const secondaryItems: NavItem[] = [
  { href: "/alpha", label: "Alpha Analytics", icon: <BarChart3 size={16} />, desc: "How well past signals actually performed" },
  { href: "/news", label: "News & Filings", icon: <FileText size={16} />, desc: "The headlines and filings feeding the model" },
  { href: "/discovery", label: "Discovery", icon: <Search size={16} />, desc: "Find new tickers worth adding to the watchlist" },
  { href: "/health", label: "Health", icon: <Heart size={16} />, desc: "Is every service, feed and model working?" },
];

export function GlobalNav() {
  const pathname = usePathname();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);
  const moreRef = useRef<HTMLDivElement>(null);
  const { isAnalyzing, config, configLoaded, countdown, latestResult } = useAnalysis();

  // "analyzing" covers both auto-runs and manual runs started on the Dashboard.
  const status: "idle" | "analyzing" | "ready" = isAnalyzing
    ? "analyzing"
    : latestResult || config.last_analysis_completed_at
      ? "ready"
      : "idle";
  const statusLabel = status === "analyzing" ? "Analyzing" : status === "ready" ? "Ready" : "Idle";
  const statusColor = status === "analyzing" ? "text-yellow-400" : status === "ready" ? "text-emerald-400" : "text-slate-400";
  const dotColor = status === "analyzing" ? "bg-yellow-400 animate-pulse" : status === "ready" ? "bg-emerald-400" : "bg-slate-500";

  const mm = Math.floor(countdown / 60);
  const ss = String(countdown % 60).padStart(2, "0");
  const autoRun = configLoaded && config.auto_run_enabled && !isAnalyzing ? `${mm}:${ss}` : null;

  useEffect(() => {
    setMobileMenuOpen(false);
    setMoreOpen(false);
  }, [pathname]);

  // Close the overflow menu on outside click / Escape.
  useEffect(() => {
    if (!moreOpen) return;
    const onDown = (e: MouseEvent) => {
      if (moreRef.current && !moreRef.current.contains(e.target as Node)) setMoreOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") setMoreOpen(false); };
    document.addEventListener("mousedown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [moreOpen]);

  const isActive = (href: string) => (href === "/" ? pathname === "/" : pathname?.startsWith(href) ?? false);
  const secondaryActive = secondaryItems.some((i) => isActive(i.href));

  return (
    <nav className="border-b border-slate-800 bg-slate-900/95 backdrop-blur sticky top-0 z-50">
      <div className="max-w-7xl mx-auto px-4 sm:px-6">
        <div className="flex items-center justify-between h-14 gap-3">
          <Link href="/" className="flex items-center gap-2 shrink-0" aria-label="Sentiment Trading Alpha home">
            <div className="w-8 h-8 rounded-lg bg-gradient-to-br from-blue-500 to-emerald-500 flex items-center justify-center">
              <Activity size={18} className="text-white" />
            </div>
            <span className="hidden lg:block text-sm font-bold text-white leading-none">Sentiment Trading Alpha</span>
          </Link>

          {/* Desktop navigation */}
          <div className="hidden md:flex items-center gap-1 flex-1 ml-2">
            {primaryItems.map((item) => (
              <Link
                key={item.href}
                href={item.href}
                title={item.desc}
                aria-current={isActive(item.href) ? "page" : undefined}
                className={`flex items-center gap-2 px-3 py-2 rounded-lg text-sm font-medium transition-colors ${
                  isActive(item.href)
                    ? "bg-slate-800 text-white"
                    : "text-slate-300 hover:text-white hover:bg-slate-800/60"
                }`}
              >
                {item.icon}
                <span>{item.label}</span>
              </Link>
            ))}

            <span className="mx-1 h-5 w-px bg-slate-800" aria-hidden />

            <div className="relative" ref={moreRef}>
              <button
                onClick={() => setMoreOpen((v) => !v)}
                aria-haspopup="menu"
                aria-expanded={moreOpen}
                className={`flex items-center gap-1.5 px-2.5 py-2 rounded-lg text-sm transition-colors ${
                  secondaryActive || moreOpen
                    ? "bg-slate-800/80 text-slate-100"
                    : "text-slate-400 hover:text-slate-200 hover:bg-slate-800/60"
                }`}
              >
                More
                <ChevronDown size={14} className={moreOpen ? "rotate-180 transition-transform" : "transition-transform"} />
              </button>
              {moreOpen && (
                <div role="menu" className="absolute left-0 top-full mt-2 w-72 rounded-xl border border-slate-700 bg-slate-900 shadow-xl shadow-black/40 p-1.5">
                  {secondaryItems.map((item) => (
                    <Link
                      key={item.href}
                      href={item.href}
                      role="menuitem"
                      aria-current={isActive(item.href) ? "page" : undefined}
                      className={`flex items-start gap-2.5 px-3 py-2 rounded-lg text-sm transition-colors ${
                        isActive(item.href) ? "bg-slate-800 text-white" : "text-slate-300 hover:bg-slate-800/70 hover:text-white"
                      }`}
                    >
                      <span className="mt-0.5 shrink-0">{item.icon}</span>
                      <span className="min-w-0">
                        <span className="block font-medium">{item.label}</span>
                        <span className="block text-xs text-slate-400 leading-snug">{item.desc}</span>
                      </span>
                    </Link>
                  ))}
                </div>
              )}
            </div>
          </div>

          {/* Compact status: dot + label, with auto-run countdown folded in */}
          <div className="flex items-center gap-2 ml-auto md:ml-0">
            <div
              className="hidden sm:flex items-center gap-2 px-2.5 py-1 rounded-full bg-slate-800/60 border border-slate-800"
              title={autoRun ? `Pipeline ${statusLabel.toLowerCase()} · next auto-run in ${autoRun}` : `Pipeline ${statusLabel.toLowerCase()}`}
            >
              <span className={`w-2 h-2 rounded-full ${dotColor}`} />
              <span className={`text-xs font-medium ${statusColor}`}>{statusLabel}</span>
              {autoRun && (
                <span className="hidden lg:flex items-center gap-1 text-xs text-slate-400 border-l border-slate-700 pl-2">
                  <Clock size={12} />
                  {autoRun}
                </span>
              )}
            </div>

            <button
              onClick={() => setMobileMenuOpen(!mobileMenuOpen)}
              className="md:hidden p-2 rounded-lg text-slate-400 hover:text-white hover:bg-slate-800 transition-colors"
              aria-label="Toggle menu"
              aria-expanded={mobileMenuOpen}
            >
              {mobileMenuOpen ? <X size={20} /> : <Menu size={20} />}
            </button>
          </div>
        </div>

        {/* Mobile / side-panel menu */}
        {mobileMenuOpen && (
          <div className="md:hidden border-t border-slate-800 py-2 pb-4">
            <div className="space-y-1">
              {primaryItems.map((item) => (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`flex items-center gap-3 px-4 py-2.5 rounded-lg text-sm font-medium ${
                    isActive(item.href) ? "bg-slate-800 text-white" : "text-slate-300 hover:bg-slate-800/60"
                  }`}
                >
                  <span className="shrink-0">{item.icon}</span>
                  <span className="min-w-0">
                    <span className="block">{item.label}</span>
                    <span className="block text-xs font-normal text-slate-400">{item.desc}</span>
                  </span>
                </Link>
              ))}
            </div>
            <p className="label-caps px-4 mt-4 mb-1">More</p>
            <div className="space-y-1">
              {secondaryItems.map((item) => (
                <Link
                  key={item.href}
                  href={item.href}
                  className={`flex items-center gap-3 px-4 py-2 rounded-lg text-sm ${
                    isActive(item.href) ? "bg-slate-800 text-white" : "text-slate-400 hover:bg-slate-800/60 hover:text-slate-200"
                  }`}
                >
                  <span className="shrink-0">{item.icon}</span>
                  <span className="min-w-0">
                    <span className="block">{item.label}</span>
                    <span className="block text-xs font-normal text-slate-400">{item.desc}</span>
                  </span>
                </Link>
              ))}
            </div>
            <div className="mt-4 mx-4 flex items-center gap-2 text-xs text-slate-400">
              <span className={`w-2 h-2 rounded-full ${dotColor}`} />
              <span className={statusColor}>{statusLabel}</span>
              {autoRun && <span>· auto-run in {autoRun}</span>}
            </div>
          </div>
        )}
      </div>
    </nav>
  );
}
