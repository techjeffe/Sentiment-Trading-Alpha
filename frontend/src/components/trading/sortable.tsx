"use client";

import { useMemo, useState } from "react";
import { ChevronDown, ChevronUp } from "lucide-react";

export type SortDir = "asc" | "desc";
type Getter<T> = (row: T) => string | number | null | undefined;

/** Client-side sort state for a table. `getters` maps a column key to a sortable value. */
export function useSort<T>(rows: T[], getters: Record<string, Getter<T>>, initial?: { key: string; dir: SortDir }) {
    const [sort, setSort] = useState<{ key: string; dir: SortDir } | null>(initial ?? null);
    const sorted = useMemo(() => {
        if (!sort || !getters[sort.key]) return rows;
        const get = getters[sort.key];
        const mult = sort.dir === "asc" ? 1 : -1;
        return [...rows].sort((a, b) => {
            const av = get(a), bv = get(b);
            if (av == null && bv == null) return 0;
            if (av == null) return 1;   // empties always last
            if (bv == null) return -1;
            if (typeof av === "number" && typeof bv === "number") return (av - bv) * mult;
            return String(av).localeCompare(String(bv), undefined, { numeric: true }) * mult;
        });
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [rows, sort]);
    const toggle = (key: string) =>
        setSort((cur) => (cur?.key === key ? (cur.dir === "asc" ? { key, dir: "desc" } : null) : { key, dir: "asc" }));
    return { sorted, sort, toggle };
}

/** Sortable <th>. Click toggles asc → desc → unsorted. */
export function SortTh({
    label, sortKey, sort, onToggle, align = "left", className = "px-4 py-2.5",
}: {
    label: string;
    sortKey: string;
    sort: { key: string; dir: SortDir } | null;
    onToggle: (key: string) => void;
    align?: "left" | "right";
    className?: string;
}) {
    const active = sort?.key === sortKey;
    return (
        <th
            className={`${className} text-${align}`}
            aria-sort={active ? (sort!.dir === "asc" ? "ascending" : "descending") : "none"}
        >
            <button
                type="button"
                onClick={() => onToggle(sortKey)}
                className={`inline-flex items-center gap-1 uppercase tracking-wider hover:text-white ${active ? "text-white" : ""}`}
            >
                {label}
                {active ? (sort!.dir === "asc" ? <ChevronUp size={12} /> : <ChevronDown size={12} />) : <span className="w-3" />}
            </button>
        </th>
    );
}
