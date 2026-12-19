import type { ReactNode } from "react";

type PageShellProps = {
  title: string;
  subtitle?: ReactNode;
  /** Optional leading icon rendered before the title. */
  icon?: ReactNode;
  /** Primary page actions, right-aligned in the header row. */
  actions?: ReactNode;
  /** Optional secondary row (tabs, segmented controls) pinned under the header. */
  toolbar?: ReactNode;
  /** Narrow reading width for prose pages (About). */
  narrow?: boolean;
  /** Content rendered above the header (banners). */
  banner?: ReactNode;
  children: ReactNode;
};

/**
 * Single page chrome for every route: one header row (title / subtitle / actions),
 * an optional toolbar, and a standard content width. The header sticks directly
 * below the global nav (h-14 → top-14) so the two never overlap.
 */
export function PageShell({ title, subtitle, icon, actions, toolbar, narrow, banner, children }: PageShellProps) {
  const width = narrow ? "max-w-5xl" : "max-w-7xl";
  return (
    <div className="min-h-screen" style={{ backgroundColor: "#0f172a", color: "#f8fafc" }}>
      {banner}
      <header className="border-b border-slate-800 bg-slate-900/90 backdrop-blur sticky top-14 z-40">
        <div className={`${width} mx-auto px-6 py-3 flex items-center justify-between gap-4 flex-wrap`}>
          <div className="min-w-0">
            <h1 className="text-xl font-bold text-white flex items-center gap-2">
              {icon}
              <span className="truncate">{title}</span>
            </h1>
            {subtitle && <p className="text-slate-400 text-xs mt-0.5">{subtitle}</p>}
          </div>
          {actions && <div className="flex items-center gap-2 flex-wrap shrink-0">{actions}</div>}
        </div>
        {toolbar && (
          <div className="border-t border-slate-800/70">
            <div className={`${width} mx-auto px-6 py-2`}>{toolbar}</div>
          </div>
        )}
      </header>
      <main className={`${width} mx-auto px-6 py-6 space-y-6`}>{children}</main>
    </div>
  );
}
