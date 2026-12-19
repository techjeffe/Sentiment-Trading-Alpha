"use client";

import { useCallback, useEffect, useState } from "react";

const KEY = "sta.debugMode";

/** Shared "show debug telemetry" flag (Dashboard debug tab, Trade List drawer). Persisted per browser. */
export function useDebugMode(): [boolean, (v: boolean) => void] {
    const [on, setOn] = useState(false);
    useEffect(() => {
        try { setOn(localStorage.getItem(KEY) === "1"); } catch { /* ignore */ }
    }, []);
    const set = useCallback((v: boolean) => {
        setOn(v);
        try { localStorage.setItem(KEY, v ? "1" : "0"); } catch { /* ignore */ }
    }, []);
    return [on, set];
}
