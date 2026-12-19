/**
 * The scorer appends raw telemetry to the reasoning text, e.g.
 *   "... Signal: HOLD. policy=0.44 bluster=+1.00 confidence=80%."
 * Tables and summaries must show the prose only; the numbers go to dedicated
 * columns / the debug section of the drawer.
 */
const TELEMETRY = /\s*\bpolicy=([-+]?\d*\.?\d+)\s+bluster=([-+]?\d*\.?\d+)\s+confidence=(\d+(?:\.\d+)?)%?\.?/i;

export type ParsedReasoning = {
    text: string;
    policy: number | null;
    bluster: number | null;
    confidencePct: number | null;
    signal: string | null;
};

export function parseReasoning(raw: string | null | undefined): ParsedReasoning {
    const src = String(raw ?? "");
    const m = src.match(TELEMETRY);
    const text = src.replace(TELEMETRY, "").replace(/\s+/g, " ").trim();
    const sig = text.match(/Signal:\s*(BUY|SELL|HOLD|LONG|SHORT)\b/i);
    return {
        text,
        policy: m ? Number(m[1]) : null,
        bluster: m ? Number(m[2]) : null,
        confidencePct: m ? Number(m[3]) : null,
        signal: sig ? sig[1].toUpperCase() : null,
    };
}
