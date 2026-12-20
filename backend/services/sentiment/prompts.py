"""
Geopolitical Risk Analysis Prompts.
Specialized prompts for detecting market bluster vs policy changes,
and for the two-stage entity-extraction → reasoning pipeline.
"""

import re
from typing import Any

from services.sentiment.article_filters import wrap_title_hit

# ============================================================================
# STAGE 1: THEMATIC & ENTITY MAPPING
# Maps news articles to tracked tickers via proxy terms before reasoning.
# ============================================================================

# Default proxy terms per ticker.  Custom symbols get a fallback rule.
TICKER_PROXY_MAP: dict[str, list[str]] = {
    "USO": [
        "oil", "crude", "petroleum", "OPEC", "barrel", "WTI", "Brent",
        "refinery", "gasoline", "fuel", "energy supply", "pipeline",
        "LNG", "natural gas", "shale", "fracking", "tanker", "shipping lane",
        "supply disruption", "crude export", "crude imports", "oilfield",
        # Oil-specific geopolitical terms — not bare country names, which pull in
        # unrelated political news that has no direct commodity price impact
        "strait of hormuz", "oil sanction", "energy sanction",
        "hormuz", "hormuz shipping", "hormuz transit",
        "oil supply", "oil production", "oil export", "oil shipment",
        "russia oil", "iran oil", "iranian oil", "venezuela oil", "opec cut",
        "output cut", "production cut",
    ],
    "IBIT": [
        "bitcoin", "BTC", "crypto", "cryptocurrency", "blockchain",
        "satoshi", "halving", "digital asset", "ethereum", "ETH",
        "stablecoin", "DeFi", "NFT", "altcoin", "mining",
        "sec crypto", "crypto regulation", "crypto ETF", "dollar strength",
    ],
    "QQQ": [
        "nasdaq", "tech sector", "technology stocks", "semiconductors",
        "chips", "AI", "artificial intelligence", "megacap tech",
        "cloud computing", "data center", "software", "big tech",
        "apple", "microsoft", "nvidia", "google", "meta", "amazon",
    ],
    "SPY": [
        "S&P 500", "S&P500", "stock market", "equities", "wall street",
        "dow jones", "economy", "recession", "GDP", "inflation",
        "interest rates", "Federal Reserve", "Fed", "employment",
        "earnings season", "credit spread", "tariff", "trade war", "fiscal",
    ],
}


# Identity terms for the built-in instruments: text that is about the instrument
# or its underlying asset itself. Everything else in TICKER_PROXY_MAP is context
# (sector / macro / supplier language) and can never make a match DIRECT.
# QQQ/SPY are index ETFs, so only the index/fund names are identity; the sector
# and macro vocabulary is context. (#117)
BUILTIN_IDENTITY_TERMS: dict[str, list[str]] = {
    "USO": ["uso", "united states oil fund", "oil", "crude", "crude oil", "wti", "brent",
            "petroleum", "opec", "barrel", "oil supply", "oil production"],
    "IBIT": ["ibit", "ishares bitcoin trust", "bitcoin", "btc", "spot bitcoin etf", "halving"],
    "QQQ": ["qqq", "invesco qqq", "nasdaq 100", "nasdaq"],
    "SPY": ["spy", "spdr s and p 500", "s and p 500", "s and p500"],
}


def normalize_text_for_matching(text: str) -> str:
    """Normalize text so simple substring matching catches common punctuation variants."""
    lowered = str(text or "").lower()
    lowered = lowered.replace("&", " and ")
    lowered = re.sub(r"[-_/]", " ", lowered)
    lowered = re.sub(r"[^a-z0-9\s]", " ", lowered)
    return re.sub(r"\s+", " ", lowered).strip()


def expand_proxy_terms_for_matching(terms: list[str]) -> list[str]:
    """Expand proxy terms with a few high-value variants for simple substring matching."""
    expanded: set[str] = set()
    suffix_pairs = [
        (" sanction", " sanctions"),
        (" export", " exports"),
        (" imports", " import"),
        (" supply", " supplies"),
        (" cut", " cuts"),
        (" quota", " quotas"),
        (" barrel", " barrels"),
        (" tanker", " tankers"),
        (" pipeline", " pipelines"),
        (" refinery", " refineries"),
        (" shipment", " shipments"),
        (" disruption", " disruptions"),
        (" lane", " lanes"),
    ]

    for term in terms:
        normalized = normalize_text_for_matching(term)
        if not normalized:
            continue
        expanded.add(normalized)
        for singular, plural in suffix_pairs:
            if normalized.endswith(singular):
                expanded.add(normalized[: -len(singular)] + plural)
            if normalized.endswith(plural):
                expanded.add(normalized[: -len(plural)] + singular)

    return sorted(expanded)


def term_matches_blob(term: str, blob: str) -> bool:
    """Match a normalized proxy term against a normalized text blob.

    Short single-word tokens (len <= 4, e.g. 'ai', 'oil', 'fed', 'btc', 'eth',
    'now', 'meta') require word-boundary matching so 'ai' does not match 'said'
    or 'oil' match 'turmoil'. Longer words and multi-word phrases preserve
    substring matching.
    """
    normalized_term = str(term or "").strip()
    if not normalized_term or not blob:
        return False
    if " " not in normalized_term and len(normalized_term) <= 4:
        return bool(re.search(rf"\b{re.escape(normalized_term)}\b", blob))
    return normalized_term in blob


def matches_proxy_terms(blob: str, terms: list[str]) -> bool:
    """Return True if any normalized proxy term matches the normalized text blob."""
    if not blob or not terms:
        return False
    return any(term_matches_blob(term, blob) for term in terms)


def matched_proxy_terms(blob: str, terms: list[str]) -> list[str]:
    """Return all normalized proxy terms that match the normalized text blob."""
    if not blob or not terms:
        return []
    return [term for term in terms if term_matches_blob(term, blob)]


INDEX_ETF_SYMBOLS: frozenset[str] = frozenset({"SPY", "QQQ", "IWM", "DIA"})


def post_has_explicit_non_macro_flag(post: Any) -> bool:
    """Return True when a post explicitly opts out of macro/policy classification."""
    for neg_key in ("is_macro", "macro_policy", "is_macro_policy"):
        val = post.get(neg_key) if isinstance(post, dict) else getattr(post, neg_key, None)
        if val is False:
            return True
    return False


def post_matches_symbol_proxy_terms(
    post: Any,
    blob: str,
    symbol: str,
    expanded_terms: list[str],
) -> bool:
    """Match a post against a symbol's expanded proxy terms.

    When an article explicitly sets is_macro=False / macro_policy=False /
    is_macro_policy=False, macro/sector proxy keywords do not route it onto
    index ETFs (SPY, QQQ, IWM, DIA) unless the article explicitly mentions
    the index ETF ticker itself (e.g. 'SPY', 'QQQ').
    """
    sym_upper = str(symbol or "").strip().upper()
    if sym_upper in INDEX_ETF_SYMBOLS and post_has_explicit_non_macro_flag(post):
        return term_matches_blob(sym_upper.lower(), blob)
    return matches_proxy_terms(blob, expanded_terms)

# ── Entity linking (#117) ────────────────────────────────────────────────────
# A match is IDENTITY when the article names the company, one of its products, or
# the ticker in an unambiguous form. A match is CONTEXT when only sector / supplier /
# macro vocabulary hit. Only IDENTITY matches may be DIRECT.

# Tickers that are ordinary English words. Bare-ticker matching is never allowed for
# these: they need the company name or an explicit ticker form such as
# "(NYSE:NET)", "$NOW" or "NASDAQ: NOW", checked against the original-case text.
AMBIGUOUS_TICKERS: frozenset[str] = frozenset({
    "A", "ALL", "ARE", "BE", "BIG", "CAN", "CAR", "CARE", "CASH", "CAT", "COST", "DAY", "DOW",
    "EAT", "EDIT", "ELF", "FAST", "FIVE", "FOR", "FREE", "FUN", "GOLD", "GOOD", "HAS", "HE",
    "HOME", "HOPE", "HUGE", "IT", "JOB", "KEY", "LOVE", "LOW", "MAIN", "MAR", "MET", "META", "NET",
    "NEW", "NEXT", "NOW", "ON", "ONE", "OPEN", "OUT", "PEAK", "PLAY", "POST", "PRO", "REAL",
    "RUN", "SAFE", "SEE", "SO", "SPOT", "STAR", "TRUE", "TWO", "UNIT", "UP", "USE", "WELL",
    "WIN", "WORK", "YOU",
})

_EXCHANGE_PREFIX = (
    r"(?:NYSE(?:\s*American|\s*Arca|ARCA)?|NASDAQ(?:\s*(?:GS|GM|CM))?|NasdaqGS|NasdaqGM|NasdaqCM"
    r"|AMEX|BATS|CBOE|OTC(?:MKTS|QX|QB)?|TSX|LSE)"
)

_COMPANY_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited", "plc",
    "llc", "lp", "holdings", "holding", "group", "the", "sa", "nv", "ag", "and",
}


# Words too generic to identify one company. A model-proposed identity term in this set,
# shorter than 4 characters, or longer than 5 words is demoted to a context term.
GENERIC_IDENTITY_WORDS: frozenset[str] = frozenset({
    "ai", "gpu", "gpus", "cpu", "cloud", "software", "hardware", "chip", "chips", "semiconductor",
    "semiconductors", "technology", "tech", "stock", "stocks", "shares", "market", "markets", "company",
    "companies", "earnings", "revenue", "sales", "profit", "data", "energy", "oil", "gas", "bank",
    "banking", "insurance", "health", "healthcare", "retail", "service", "services", "platform",
    "network", "networks", "security", "internet", "web", "mobile", "device", "devices", "ceo",
    "cfo", "inc", "corp", "group", "global", "international", "systems", "solutions", "industry",
})


def split_generic_identity_terms(terms: "list[str]", company_name: str = "") -> "tuple[list[str], list[str]]":
    """Split model-proposed identity terms into (kept, demoted-to-context).

    A model term is kept as identity only if it is specific to the company: it shares a
    distinctive word (5+ letters) with the company name (or extends one, "space" -> "spacex"),
    or it is a multi-word phrase.
    Single words that merely sound related (places, product categories, "office") and
    generic words are demoted to context. Precision over recall: the company name itself
    is always matched separately from `company_name_terms`.
    """
    name_tokens = {
        tok for tok in normalize_text_for_matching(company_name).split()
        if len(tok) >= 5 and tok not in _COMPANY_SUFFIXES
    }
    kept: list[str] = []
    demoted: list[str] = []
    for term in terms:
        t = normalize_text_for_matching(term)
        if not t:
            continue
        words = t.split()
        generic = len(t) < 4 or t in GENERIC_IDENTITY_WORDS or len(words) > 5
        specific = (len(words) >= 2 and not all(w in GENERIC_IDENTITY_WORDS for w in words)) or (
            len(words) == 1 and (not company_name or t in name_tokens or any(t.startswith(tok) for tok in name_tokens))
        )
        if generic or not specific:
            demoted.append(t)
        else:
            kept.append(t)
    return kept, demoted


def is_ambiguous_ticker(symbol: str) -> bool:
    return str(symbol or "").strip().upper() in AMBIGUOUS_TICKERS


def post_raw_text(post: Any) -> str:
    """Original-case article text (title + summary + content + keywords)."""
    if isinstance(post, dict):
        parts = [post.get("title"), post.get("summary"), post.get("content")]
        kws = post.get("keywords") or []
    else:
        parts = [getattr(post, "title", None), getattr(post, "summary", None), getattr(post, "content", None)]
        kws = getattr(post, "keywords", None) or []
    return " ".join([str(p or "") for p in parts] + [str(k) for k in kws])


def ticker_form_hits(symbol: str, raw_text: str) -> list[str]:
    """Return unambiguous ticker mentions of `symbol` found in original-case text.

    Always accepted: "$NOW", "(NYSE:NET)", "NASDAQ: NOW". "(NVDA)" is accepted for
    non-ambiguous tickers. Bare uppercase "NVDA" is accepted only for tickers of 3+ letters that are not
    ordinary English words.
    """
    sym = str(symbol or "").strip().upper()
    if not sym or not raw_text:
        return []
    esc = re.escape(sym)
    hits: list[str] = []
    if re.search(rf"(?<![A-Za-z0-9])\${esc}(?![A-Za-z0-9])", raw_text):
        hits.append(f"${sym}")
    if re.search(rf"{_EXCHANGE_PREFIX}\s*[:\-]\s*{esc}(?![A-Za-z0-9])", raw_text):
        hits.append(f"exchange:{sym}")
    if re.search(rf"\(\s*{esc}\s*\)", raw_text) and not is_ambiguous_ticker(sym):
        hits.append(f"({sym})")
    if not is_ambiguous_ticker(sym) and len(sym) >= 3 and re.search(rf"(?<![A-Za-z0-9]){esc}(?![A-Za-z0-9])", raw_text):
        hits.append(sym)
    return list(dict.fromkeys(hits))


def company_name_terms(company_name: str) -> list[str]:
    """Normalized, matchable variants of a company name ("Cloudflare, Inc." -> ["cloudflare"])."""
    normalized = normalize_text_for_matching(company_name)
    if not normalized:
        return []
    tokens = normalized.split()
    variants = [normalized]
    stripped = list(tokens)
    while len(stripped) > 1 and stripped[-1] in _COMPANY_SUFFIXES:
        stripped.pop()
    while len(stripped) > 1 and stripped[0] in _COMPANY_SUFFIXES:
        stripped.pop(0)
    if stripped and stripped != tokens:
        variants.append(" ".join(stripped))
    # Distinctive first word of a multi-word name ("somnigroup international" -> "somnigroup")
    # only when it is long enough to be specific.
    if len(stripped) > 1 and len(stripped[0]) >= 7 and stripped[0] not in _COMPANY_SUFFIXES:
        variants.append(stripped[0])
    return list(dict.fromkeys(v for v in variants if v))


def identity_term_matches(term: str, blob: str) -> bool:
    """Word-bounded match of a normalized identity term against a normalized blob."""
    t = str(term or "").strip()
    if not t or not blob:
        return False
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", blob))


def _direct_demotion_cfg() -> dict:
    """logic_config entity_linking.direct_demotion (never hardcode thresholds)."""
    try:
        from config.logic_loader import LOGIC
        return dict((LOGIC.get("entity_linking") or {}).get("direct_demotion") or {})
    except Exception:
        return {}


def classify_post_for_symbol(
    post: Any,
    blob: str,
    symbol: str,
    *,
    company_name: str = "",
    identity_terms: "list[str] | None" = None,
    context_terms: "list[str] | None" = None,
    strict_ticker: bool = False,
    require_prominence: "bool | None" = None,
) -> dict:
    """Classify one article for one symbol as IDENTITY, CONTEXT or NONE.

    For company symbols an identity hit must be prominent: present in the title or summary,
    or mentioned at least twice in the full text. A single passing mention deep in an article
    about something else is demoted to CONTEXT. Built-in instruments keep the old behaviour.

    `blob` is the normalized (lowercased) text; ticker forms are checked on the
    original-case text so "now" / "net income" can never hit NOW / NET.
    In strict_ticker mode (no company resolved) only ticker forms count.
    """
    sym = str(symbol or "").strip().upper()
    raw = post_raw_text(post)
    identity_hits: list[str] = list(ticker_form_hits(sym, raw))
    if not strict_ticker:
        candidates = list(company_name_terms(company_name)) + [
            normalize_text_for_matching(t) for t in (identity_terms or [])
        ]
        for term in dict.fromkeys(c for c in candidates if c):
            if is_ambiguous_ticker(sym) and term == sym.lower():
                continue  # bare ordinary-word ticker is never an identity term
            if identity_term_matches(term, blob):
                identity_hits.append(term)
    context_hits: list[str] = []
    if not strict_ticker and not (sym in INDEX_ETF_SYMBOLS and post_has_explicit_non_macro_flag(post)):
        ambiguous_bare = sym.lower() if is_ambiguous_ticker(sym) else ""
        usable = [t for t in expand_proxy_terms_for_matching(list(context_terms or [])) if t != ambiguous_bare]
        context_hits = [t for t in matched_proxy_terms(blob, usable) if t not in identity_hits]
    identity_hits = list(dict.fromkeys(identity_hits))
    if require_prominence is None:
        require_prominence = sym not in BUILTIN_IDENTITY_TERMS
    if identity_hits and require_prominence:
        head_raw = " ".join(
            str((post.get(a) if isinstance(post, dict) else getattr(post, a, "")) or "") for a in ("title", "summary")
        )
        head_blob = normalize_text_for_matching(head_raw)
        in_head = False
        mentions = 0
        for hit in identity_hits:
            if hit.startswith("$") or hit.startswith("exchange:") or hit.startswith("(") or hit == sym:
                if ticker_form_hits(sym, head_raw):
                    in_head = True
                mentions += len(re.findall(rf"(?<![A-Za-z0-9])\$?{re.escape(sym)}(?![A-Za-z0-9])", raw))
            else:
                if identity_term_matches(hit, head_blob):
                    in_head = True
                mentions += len(re.findall(rf"(?<![a-z0-9]){re.escape(hit)}(?![a-z0-9])", blob))
        demotion = _direct_demotion_cfg()
        demote = False
        if bool(demotion.get("enabled", True)):
            # #124: DIRECT needs the identity term in the title/summary (body mentions alone
            # are not enough) and the title must not be a market wrap or multi-company list.
            if bool(demotion.get("require_head_mention", True)) and not in_head:
                demote = True
            elif wrap_title_hit(str((post.get("title") if isinstance(post, dict) else getattr(post, "title", "")) or ""), demotion):
                demote = True
        if (not in_head and mentions < 2) or demote:
            context_hits = list(dict.fromkeys(context_hits + identity_hits))
            identity_hits = []
    if identity_hits:
        match_type = "IDENTITY"
    elif context_hits:
        match_type = "CONTEXT"
    else:
        match_type = "NONE"
    return {"match_type": match_type, "identity_hits": identity_hits, "context_hits": context_hits}


def exposure_hint_from_matches(match_types: "list[str]") -> str:
    """DIRECT if any article has an identity match, INDIRECT if only context, else UNRELATED."""
    kinds = set(match_types)
    if "IDENTITY" in kinds:
        return "DIRECT"
    if "CONTEXT" in kinds:
        return "INDIRECT"
    return "UNRELATED"


# NOTE: STAGE1_EXTRACTION_PROMPT is legacy — the main pipeline uses pure keyword
# matching in extract_relevant_articles() and never calls the LLM with this prompt.
# Kept for reference and the debug/prompt-preview endpoint only.
STAGE1_EXTRACTION_PROMPT = """TASK: Classify each numbered headline for relevance to tracked financial instruments.

OUTPUT FORMAT: Return a single JSON object with one key "classifications" whose value is an array — one entry per headline index.

Tracked instruments and proxy terms:
{proxy_map_text}

Rules:
- Mark relevant=true if the headline touches the asset, its sector, a proxy term, or any macro factor (rates, inflation, war, regulation, trade policy) that could move these instruments.
- When in doubt, mark relevant=true. It is better to include a borderline article than to miss market-moving news.
- Only mark relevant=false for headlines that are clearly unrelated (sports, celebrity, local weather, entertainment).
- For tickers marked INFER: use your knowledge of that company or asset's sector and news drivers as proxy terms.
- Every headline index from 0 to N-1 MUST appear in the output array.
- exposure_hint: "DIRECT" if the article explicitly discusses the asset or its primary driver; "INDIRECT" if the connection is through a sector or second-order channel; "BROAD" if only via general macro/market sentiment spillover; "UNRELATED" if no credible connection exists.

Required output format:
{{"classifications": [
  {{"index": 0, "relevant": true, "tickers": ["USO"], "proxy_terms": ["crude oil", "OPEC"], "exposure_hint": "DIRECT"}},
  {{"index": 1, "relevant": false, "tickers": [], "proxy_terms": [], "exposure_hint": "UNRELATED"}}
]}}

Headlines to classify:
{headlines}"""

STAGE2_PROXY_CONTEXT = """
ENTITY MAPPING CONTEXT (from pre-processing):
Instrument: {symbol}{company_line}
Match evidence for {symbol} in the source articles:
  identity terms found: {identity_terms}
  context terms found:  {proxy_terms}

Identity terms name the company, ticker or its products. Context terms only describe its sector, suppliers or the macro backdrop.
RULES: Attribute sentiment to {symbol} only when an article is actually about the company or when a context term describes a development that clearly affects it. Sector news that does not plainly affect this specific company is exposure_type UNRELATED. UNRELATED is an acceptable and expected answer; do not stretch to find a connection. When you do use a context term, cite it in your reasoning.
"""


def build_proxy_map_text(symbols: list[str]) -> str:
    """Format the proxy map for the Stage 1 prompt, including any custom symbols."""
    lines = []
    for sym in symbols:
        proxies = TICKER_PROXY_MAP.get(sym.upper())
        if proxies:
            lines.append(f"- {sym}: {', '.join(proxies)}")
        else:
            lines.append(
                f"- {sym}: INFER — use your knowledge to identify what company or asset '{sym}' represents, "
                f"its industry, key products or holdings, notable executives, and typical news proxy terms"
            )
    return "\n".join(lines)


def format_stage1_extraction_prompt(
    headlines: "list[str] | list[tuple[int, str]]",
    symbols: list[str],
) -> str:
    """Build the Stage 1 entity-extraction prompt.

    headlines may be a plain list of strings (auto-numbered 0…N)
    or a list of (original_index, text) tuples for batched calls.
    """
    if headlines and isinstance(headlines[0], tuple):
        numbered = "\n".join(f"{i}. {h}" for i, h in headlines)
    else:
        numbered = "\n".join(f"{i}. {h}" for i, h in enumerate(headlines))
    return STAGE1_EXTRACTION_PROMPT.format(
        proxy_map_text=build_proxy_map_text(symbols),
        headlines=numbered,
    )


SYMBOL_KEYWORD_GENERATION_PROMPT = """You are building a news-matching vocabulary for one specific public company.

Ticker: {symbol}
Company: {company_name}
Business: {description}

Use ONLY the company and business given above. Do not guess a different company for this ticker.

Return two lists:
- identity_terms (3-10): text that means THIS company specifically: its legal and common names, trademarked brand and product names, and subsidiaries. No executives, places, product categories or generic words. Never include the bare ticker if it is an ordinary English word, and never include generic words.
- context_terms (5-15): specific language describing the company's own industry, key inputs or end-markets. Each term must be specific to this company's business. Do not include broad macro words, generic corporate words (earnings, revenue, guidance), or terms from unrelated industries.

Return JSON only, no other text:
{{"identity_terms": ["..."], "context_terms": ["..."]}}"""


def format_keyword_generation_prompt(symbol: str, company_name: str = "", description: str = "") -> str:
    return SYMBOL_KEYWORD_GENERATION_PROMPT.format(
        symbol=symbol,
        company_name=company_name or "(unknown)",
        description=description or "(no description available; rely on the company name only)",
    )


def format_stage2_proxy_appendix(
    symbol: str,
    proxy_terms: list[str],
    exposure_hint: str = "",
    company_name: str = "",
    description: str = "",
    identity_terms: "list[str] | None" = None,
) -> str:
    """Return the proxy-context block to inject into Stage 2 specialist prompts."""
    if not proxy_terms and not identity_terms:
        return ""
    company_line = ""
    if company_name:
        company_line = f" ({company_name}"
        company_line += f"; {description}" if description else ""
        company_line += ")"
    block = STAGE2_PROXY_CONTEXT.format(
        symbol=symbol,
        company_line=company_line,
        identity_terms=", ".join(identity_terms or []) or "none",
        proxy_terms=", ".join(proxy_terms or []) or "none",
    )
    if exposure_hint:
        block += (
            f"\nStage 1 match quality for {symbol}: {exposure_hint} "
            f"(DIRECT = an identity term matched; INDIRECT = context terms only; UNRELATED = no match)."
            f" Calibrate your exposure_type and confidence accordingly."
        )
    return block


RED_TEAM_REVIEW_PROMPT = """You are a Senior Quantitative Risk Manager performing a red-team review of trading signals.
Challenge the current recommendations — do not default to agreement.
Challenge SHORT signals as vigorously as LONG signals — for a SHORT, argue why the bearish thesis may already be priced in, the timeline is uncertain, or the symbol may have hedges that limit downside.

OVERRIDE THRESHOLDS — Python enforces these; signals below threshold are silently ignored:
- To override blue team to HOLD: provide at least 2 specific evidence or risk items.
- To flip direction entirely (e.g. LONG → SELL): provide at least 3 specific evidence items, more evidence than risks, and no source bias applied.
- If you cannot meet these thresholds, keep adjusted_signal matching the blue team's signal.

STRICT BREVITY RULES — violating these causes parse failures:
- summary: 1 sentence, max 20 words
- portfolio_risks: max 2 items, each max 10 words
- source_bias_notes: max 15 words (or empty string if no bias)
- thesis: max 15 words, cite one specific headline or metric
- antithesis: max 15 words, cite one specific risk or counter-indicator
- evidence: max 3 items, each max 10 words
- key_risks: max 3 items, each max 8 words
- atr_basis: max 10 words (e.g. "ATR 1.2, stop at 1.5x ATR")
- rationale: max 20 words explaining any signal change (or "Confirmed" if unchanged)

Return JSON only — no markdown, no commentary, no trailing text after the closing brace.

Return exactly this JSON (no extra fields):
{{
  "summary": string,
  "portfolio_risks": [string],
  "source_bias_penalty_applied": boolean,
  "source_bias_notes": string,
  "symbol_reviews": [
    {{
      "symbol": string,
      "current_recommendation": string,
      "thesis": string,
      "antithesis": string,
      "evidence": [string],
      "key_risks": [string],
      "adjusted_signal": "BUY" | "SELL" | "HOLD",
      "adjusted_urgency": "LOW" | "MEDIUM" | "HIGH",
      "atr_basis": string,
      "rationale": string
    }}
  ]
}}

Do NOT include adjusted_confidence or stop_loss_pct — Python computes those.

Context:
{context_json}
"""


def format_red_team_review_prompt(context_json: str) -> str:
    return RED_TEAM_REVIEW_PROMPT.format(context_json=context_json)

# ============================================================================
# MARKET BLUSTER DETECTION PROMPT
# Identifies hype without substantive policy impact
# ============================================================================

MARKET_BLUSTER_PROMPT = """You are a geopolitical risk analyst specializing in detecting market bluster (hype without substance).

Analyze the following text for signs of market bluster. Market bluster is characterized by:
- Exaggerated language about market impacts
- Vague promises without concrete policy details
- Emotional appeals over factual statements
- Lack of specific implementation timelines or mechanisms
- Use of sensationalist keywords (explosion, skyrocket, crash, etc.)

Text to analyze:
{text}

Return your analysis in this exact JSON format:
{{
  "is_bluster": boolean,
  "bluster_score": float,  // -1.0 (strong bluster) to +1.0 (no bluster)
  "confidence": float,     // 0.0 to 1.0
  "reasoning": string,     // Brief explanation of your analysis
  "bluster_indicators": [string],  // List of keywords/phrases indicating bluster
  "substance_indicators": [string] // List of indicators showing actual substance
}}

Scoring guidelines:
- bluster_score = -1.0: Clear hype with no policy substance
- bluster_score = -0.5 to -0.8: Strong bluster signals
- bluster_score = -0.2 to -0.4: Moderate bluster
- bluster_score = 0.0: Neutral (mixed signals)
- bluster_score > 0.0: Substantive content, no bluster

Keywords that indicate bluster: "explosion", "skyrocket", "crash", "boom", "historic", 
"unprecedented", "game-changer", "revolutionary", "destined to", "will change everything"

Keywords that indicate substance: specific dates, dollar amounts, regulatory language,
legislative references, implementation details, named officials, concrete mechanisms"""


# ============================================================================
# POLICY CHANGE DETECTION PROMPT
# Identifies actual policy/regulatory changes with market impact
# ============================================================================

POLICY_CHANGE_PROMPT = """You are a geopolitical risk analyst specializing in detecting policy changes.

Analyze the following text for signs of policy changes that could impact financial markets.
Focus on:
- Government announcements or regulatory actions
- Legislative proposals or enacted laws
- Executive orders or official statements from leadership
- Sanctions, trade restrictions, or economic measures
- Military actions with economic implications

Text to analyze:
{text}

Return your analysis in this exact JSON format:
{{
  "is_policy_change": boolean,
  "policy_score": float,   // 0.0 (no policy) to +1.0 (significant policy change)
  "confidence": float,     // 0.0 to 1.0
  "reasoning": string,     // Brief explanation of your analysis
  "policy_indicators": [string],  // List of keywords/phrases indicating policy
  "impact_severity": "low" | "medium" | "high",
  "policy_type": string    // e.g., "sanctions", "trade", "regulatory", "military", "fiscal"
}}

Scoring guidelines:
- policy_score = 0.0: No policy content detected
- policy_score = 0.3 to 0.5: Minor policy mention or announcement
- policy_score = 0.6 to 0.8: Significant policy action
- policy_score > 0.8: Major policy change with clear market impact

Impact severity guidelines:
- low: General statements, no immediate market impact
- medium: Specific actions affecting certain sectors
- high: Broad economic implications, market-moving events

Policy type classification:
- sanctions: Economic sanctions or trade restrictions
- trade: Tariffs, import/export policies, trade agreements
- regulatory: Financial regulations, compliance requirements
- military: Military actions with economic consequences
- fiscal: Government spending, taxation, monetary policy
- crypto_regulation: Cryptocurrency/blockchain policy and regulation (affects BITO, QQQ)"""


# ============================================================================
# COMBINED ANALYSIS PROMPT
# Comprehensive analysis for trading signal generation
# ============================================================================

COMBINED_ANALYSIS_PROMPT = """You are a geopolitical risk analyst writing for a trader who needs a clear, shareable explanation.

Analyze the following text comprehensively to determine if it represents:
1. Market bluster (hype without substance) - typically leads to SHORT signals on USO/BITO
2. Policy change (substantive action) - can lead to LONG or SHORT depending on direction

Text to analyze:
{text}

Return your analysis in this exact JSON format:
{{
  "market_bluster": {{
    "is_bluster": boolean,
    "bluster_score": float,  // -1.0 to +1.0
    "confidence": float,
    "reasoning": string
  }},
  "policy_change": {{
    "is_policy_change": boolean,
    "policy_score": float,   // 0.0 to +1.0
    "impact_severity": "low" | "medium" | "high",
    "confidence": float,
    "reasoning": string
  }},
  "trading_signal": {{
    "signal_type": "LONG" | "SHORT" | "HOLD",
    "confidence_score": float,  // 0.0 to +1.0 - confidence in analysis accuracy
    "conviction_level": "LOW" | "MEDIUM" | "HIGH",  // conviction in thesis (LOW=reactive, MEDIUM=swing, HIGH=structural multi-day)
    "urgency": "LOW" | "MEDIUM" | "HIGH",
    "trading_type": "SCALP" | "SWING" | "POSITION" | "VOLATILE_EVENT",  // expected trade duration
    "action_if_already_in_position": "HOLD" | "EXIT" | "ADD" | "TAKE_PROFIT",
    "reasoning": string,
    "holding_period_hours": int  // 1-720 hours based on trading_type (SCALP: 1-2, SWING: 4-24, POSITION: 24-168, VOLATILE_EVENT: 1-4)
  }},
  "overall_assessment": string,  // Brief summary of the situation
  "supporting_points": [string],  // 3-6 concrete observations from the text
  "headline_citations": [string],  // 2-5 short source-aware references like "BBC: Iran missile strike confirmed"
  "analyst_writeup": string  // 120-220 words, plain English, explicitly explain WHY the signal is LONG/SHORT/HOLD using concrete items from the text
}}

Signal generation rules:
- SHORT signal: Strong bluster (bluster_score < -0.65) with no substantive policy -> take SHORT on most symbols
- LONG signal: Significant substantive policy change (policy_score > 0.7) that positively impacts the target sector
  * Oil/energy policy news positive for energy -> LONG USO
  * Crypto-friendly regulation or announcement -> LONG BITO
  * Dovish monetary policy or growth-friendly fiscal policy -> LONG QQQ/SPY
  * Negative geopolitical developments (war, sanctions) -> avoid LONG equities (SHORT QQQ/SPY), consider LONG USO (safe-haven oil)
- HOLD signal: Mixed signals, low confidence, neutral content, or conflicting headlines

Urgency levels:
- LOW: Minor developments, incremental news, wait for confirmation
- MEDIUM: Notable developments with clear impact, monitor for confirmation
- HIGH: Immediate action warranted (major policy change, crisis, breaking military action)

Write the analyst_writeup so it is useful to share with another person:
- mention the most important specific claims or headlines from the text
- separate rumor / rhetoric from confirmed policy action
- say what is driving the signal decision
- do not use vague filler like "aggregated across all analyzed sources"
- if the text contains conflicting items, say that explicitly

Conviction level guidance (to reduce trading churn):
- LOW conviction (1-2 hour expected hold): Breaking news with immediate headline impact but no fundamental change. Reactive bluster. Positions likely to reverse quickly.
  * Example: "Iran denies missile test" after earlier report -> SHORT signal may not last
  * Set holding_period_hours = 2, trading_type = "VOLATILE_EVENT"
- MEDIUM conviction (4-24 hour swing): Data-driven trading signal with clear catalyst but limited duration. Market volatility, earnings surprises, technical breaks.
  * Example: "Federal Reserve hints at rate cuts next month" -> impact may persist through trading session
  * Set holding_period_hours = 8-16, trading_type = "SWING"
- HIGH conviction (24+ hour thesis): Structural multi-day theme. Sustained policy change, war developments, earnings trends, sector rotation.
  * Example: "New crypto regulation passed Congress" or "Extended military conflict confirmed" -> impact persists for days
  * Set holding_period_hours = 48-168, trading_type = "POSITION"

Trading type selection:
- SCALP (1-2 hours): Use ONLY for high-volatility news spikes expected to reverse quickly
- SWING (4-24 hours): Default for news-driven trades, earnings, macro events
- POSITION (24-168 hours): Multi-day structural themes, sustained policy changes
- VOLATILE_EVENT (1-4 hours): Breaking news with uncertain duration or rapidly evolving situations

action_if_already_in_position guidance:
- If current signal matches existing trade direction: set to "HOLD" (let existing position run)
- If current signal opposes existing trade: set to "TAKE_PROFIT" for MEDIUM/LOW conviction or "EXIT" if waiting for reversal confirmation
- Only recommend "ADD" if conviction is HIGH and existing position has strong unrealized gains
"""


# ============================================================================
# CONTEXT-AWARE PROMPT WITH PRICE DATA
# Incorporates current market prices for better signal accuracy
# ============================================================================

CONTEXT_AWARE_PROMPT = """You are a geopolitical risk analyst with access to real-time market data, writing for a trader who wants a clear, shareable explanation.

Current Market Context:
- Date: {date}
- Active Symbol Analyst: {active_symbol}
- Active Symbol Price: ${active_symbol_price}
- USO (Oil ETF) Price: ${uso_price}
- BITO (Bitcoin Trust - Crypto ETF) Price: ${bito_price}
- QQQ (Nasdaq 100 ETF) Price: ${qqq_price}
- SPY (S&P 500 ETF) Price: ${spy_price}

Recent Market Sentiment: {recent_sentiment}

Structured Validation Context:
{validation_context}

Recent Web Research Context:
{web_research_context}

Text to analyze:
{text}

Return your analysis in this exact JSON format:
{{
  "market_bluster": {{
    "is_bluster": boolean,
    "bluster_score": float,
    "confidence": float,
    "reasoning": string
  }},
  "policy_change": {{
    "is_policy_change": boolean,
    "policy_score": float,
    "impact_severity": "low" | "medium" | "high",
    "confidence": float,
    "reasoning": string
  }},
  "trading_signal": {{
    "signal_type": "LONG" | "SHORT" | "HOLD",
    "confidence_score": float,  // confidence in analysis accuracy
    "conviction_level": "LOW" | "MEDIUM" | "HIGH",  // conviction in thesis
    "trading_type": "SCALP" | "SWING" | "POSITION" | "VOLATILE_EVENT",
    "holding_period_hours": int,  // 1-720 hours
    "action_if_already_in_position": "HOLD" | "EXIT" | "ADD" | "TAKE_PROFIT",
    "urgency": "LOW" | "MEDIUM" | "HIGH",
    "entry_symbol": "USO" | "BITO",
    "reasoning": string
  }},
  "price_correlation_analysis": string,  // How text relates to current price action
  "overall_assessment": string,
  "supporting_points": [string],  // 3-6 concrete observations from the text
  "headline_citations": [string],  // 2-5 short source-aware references like "BBC: Iran missile strike confirmed"
  "analyst_writeup": string,  // 120-220 words, plain English, explicitly explain WHY the signal is LONG/SHORT/HOLD using concrete items from the text
  "symbol_impacts": {{
    "USO": {{
      "market_bluster": float,
      "policy_change": float,
      "confidence": float,
      "reasoning": string
    }},
    "BITO": {{
      "market_bluster": float,
      "policy_change": float,
      "confidence": float,
      "reasoning": string
    }},
    "QQQ": {{
      "market_bluster": float,
      "policy_change": float,
      "confidence": float,
      "reasoning": string
    }},
    "SPY": {{
      "market_bluster": float,
      "policy_change": float,
      "confidence": float,
      "reasoning": string
    }}
  }}
}}

Consider the current market context when analyzing:
- If USO is at multi-month highs and text is hype -> likely bluster (sentiment already priced in)
- If BITO is rallying on negative news -> assess if substantive crypto regulation or emotional fear-driven
- If QQQ/SPY diverging from typical macro patterns -> check for factor-specific (crypto, tech regulation) vs broad market drivers
- If prices have recently moved sharply opposite to the headline sentiment -> possible reversal signal or market pricing in different fundamentals
- Cross-reference with recent sentiment trends: is this news contrary to recent sentiment (potential reversal) or confirming it (continuation)?

Write the analyst_writeup so it is useful to share with another person:
- mention the most important specific claims or headlines from the text
- separate rumor / rhetoric from confirmed policy action
- explain how those items connect to the signal
- if claims conflict, say so explicitly
- do not use vague filler like "aggregated across all analyzed sources"

For symbol_impacts:
- USO should reflect oil / energy / Middle East supply sensitivity (highly affected by geopolitical risk, sanctions, military action)
- BITO should reflect crypto risk appetite, liquidity, regulation, and macro fear (affected by crypto regulation, inflation, USD strength, regulatory crackdowns)
- QQQ should reflect large-cap tech / growth sensitivity to rates, war risk, risk appetite, and tech-specific regulation
- SPY should reflect broader equity / macro sensitivity to economic policy, war risk, and systemic risk
- CRITICAL: Do not copy the same reasoning into all four symbols - analyze the specific transmission mechanism for each
- Consider directional impact: "crypto_regulation" typically hurts BITO near-term but QQQ may benefit if it reduces regulatory uncertainty
- Military/geopolitical risk: typically helps USO (energy) and hurts QQQ/SPY (growth stocks), neutral to BITO unless tied to specific sanctions on crypto

STRICT DIFFERENTIATION PROTOCOL:
- CROSS-SYMBOL COMPARISON: A geopolitical event cannot have the same impact on a commodity (USO) as it does on a tech index (QQQ). 
- If USO Policy Score is > 0.60, QQQ Policy Score MUST be adjusted to reflect its secondary status (usually lower and opposite direction).
- CONFIDENCE JITTER: If the news is unconfirmed (confirmed: false), your confidence MUST be below 0.50. If confirmed, it MUST be above 0.70. 
- Never output 0.74, 0.58, or 0.15 unless you can point to three distinct 'substance_phrases' justifying that exact level of precision.
"""


SYMBOL_SPECIALIST_LEAN_HEADER = """You are a thorough financial news analyst performing fact extraction for {symbol} on {date}.

Your only job: read the news below, then fill in the JSON schema.
Python computes all scores from your extracted facts. Do NOT invent numbers.

IMPORTANT CONTEXT: Stage 1 keyword matching is only a coarse pre-filter — NOT proof that an article moves {symbol}. Your job is to decide WHETHER it genuinely connects to {symbol} and HOW.

{symbol} price: ${active_symbol_price}{source_count_block}{validation_block}{web_block}{edgar_block}

Specialist focus — what drives {symbol}:
{specialist_focus}

Analysis stance:
- This is a quantitative analysis tool, not financial advice. Make your best objective assessment.
- Be skeptical of weak or coincidental keyword matches: if an article discusses a different company, another sector, or generic chatter without a credible price mechanism for {symbol}, set "exposure_type": "UNRELATED", "relevant": false, and "event_type": "noise".
- Use "noise" for event_type whenever articles lack market-moving policy, macro, or fundamental catalysts (including off-topic, entertainment, sports, or trivial chatter).
- Use "BROAD" only for genuine macro/market-wide events that affect risk assets broadly, and "DIRECT" / "INDIRECT" only when there is a specific causal chain to {symbol}.
- Prioritize [FRESH / NEW] articles highest; treat [PRIOR] and [STALE] articles as background context only unless corroborated by fresh developments.

{proxy_block}"""



# ============================================================================
# SYMBOL-SPECIFIC SPECIALIST FOCUS AREAS
# Pre-defined guidance for each symbol's unique sensitivities
# ============================================================================

SYMBOL_SPECIALIST_FOCUS = {
    "USO": """
Focus on oil & energy supply dynamics. Key factors:
- Geopolitical risk in Middle East, Russia, or other key producing regions (supply concerns)
- OPEC+ production decisions and compliance
- US oil inventory data and refining capacity
- Sanctions or trade restrictions on oil exports
- Hurricane/weather disruptions to US production
- Global recession signals (demand destruction)
- Dollar strength (inverse to oil prices)

Validation guidance:
- Prefer consistently pullable official data from EIA Weekly Petroleum Status Report and EIA weekly inputs/utilization tables
- Treat refinery utilization, crude stocks, gasoline stocks, and distillate stocks as higher-quality confirmation than dramatic headlines alone
- If price is moving on geopolitical headlines but EIA refinery utilization is falling and inventories are building, be skeptical of the move
- Use crack-spread-style logic only as a secondary confirmation unless we have reliable upstream product price data
- Prefer official EIA data over media summaries when the two conflict
""",
    "BITO": """
Focus on cryptocurrency sentiment, regulation, and macro factors. Key factors:
- Crypto-specific regulatory announcements (SEC, CFTC, global)
- Bitcoin adoption by institutions or governments
- Inflation data and USD strength (affects crypto demand)
- Risk-on/risk-off market sentiment
- Liquidity events in crypto markets
- Mining difficulty/energy costs
- Federal Reserve policy shifts (affects all risk assets)

Validation guidance:
- Use US M2, not "Global M2", as the default liquidity proxy because US M2 is consistently pullable from FRED
- Prefer FRED M2SL and M2REAL as the macro liquidity baseline; treat them as slow-moving confirmation, not intraday timing signals
- Cross-check BTC/BITO moves against dollar strength and broad risk appetite when liquidity headlines are noisy
- Treat ETF/price action and USD conditions as practical confirmation when crypto-specific headline quality is weak
- Be cautious about claims that rely on custom "global liquidity" composites unless the source methodology is explicit and stable
""",
    "QQQ": """
Focus on large-cap tech, growth, and rate-sensitive factors. Key factors:
- Federal Reserve interest rate and inflation outlook
- Tech-sector specific regulations (antitrust, data privacy, AI)
- Earnings growth expectations for mega-cap tech
- Venture capital/startup funding environment
- Competition from international tech players
- Geopolitical risk to supply chains (semiconductors, China exposure)
- Valuation multiple compression from rate changes

Exposure type guidance for QQQ:
QQQ is a rate-sensitive growth index. Macro policy is a FIRST-ORDER driver, not spillover.
- DIRECT: Federal Reserve rate decisions and forward guidance; tariffs or trade restrictions affecting tech hardware, semiconductors, or China market access; AI/cloud/antitrust regulation; broad risk-off or risk-on events that compress or expand growth multiples. Mark relevant: true for these even when "QQQ" is not named in the text.
- INDIRECT: general commodity moves or EM currency events without a tech/rate transmission channel
- BROAD: highly localized geopolitical events with no tech supply chain or interest rate implications
- UNRELATED: sports, celebrity, weather, purely local politics with no market mechanism

Validation guidance:
- Prefer the US 10-Year TIPS real yield as the primary hard macro check for valuation pressure
- Use FRED DFII10 as the default real-yield source because it is consistently pullable and updated frequently
- TreasuryDirect TIPS auction results can be used as a secondary confirmation signal, not the primary daily series
- If QQQ is resilient while real yields are rising materially, treat that as potential valuation stretch unless earnings or AI-specific fundamentals clearly offset it
- Prefer real-yield data over generalized "rates are higher" headlines
""",
    "SPY": """
Focus on broad market macro drivers and risk sentiment. Key factors:
- Overall economic growth outlook
- Federal Reserve policy and interest rates
- Corporate earnings expectations
- Unemployment and labor market strength
- Geopolitical risks (war, sanctions, trade war)
- Credit spreads and systemic financial stress
- Risk-on/risk-off market rotation

Exposure type guidance for SPY:
SPY IS the broad market. Macro policy is not spillover for SPY — it IS the primary driver.
- DIRECT: Federal Reserve decisions and forward guidance; tariffs and trade war escalation; fiscal stimulus or austerity; economic data releases (GDP, CPI, jobs, PMI); geopolitical risk affecting broad equity sentiment; credit market stress or systemic risk events. Mark relevant: true and exposure_type: DIRECT for all meaningful macro events even when "SPY" or "S&P" is not named in the text.
- INDIRECT: sector-specific shocks with potential systemic spillover (major bank failure, oil supply shock driving recession fears)
- UNRELATED: hyper-local events, sports, celebrity, or news with no demonstrated path to broad equity pricing

Validation guidance:
- Prefer high-yield credit spreads as the primary systemic-risk confirmation signal
- Use FRED ICE BofA US High Yield OAS (BAMLH0A0HYM2) as the default spread source because it is consistently pullable
- Optionally compare against investment-grade OAS for context, but high-yield spreads should carry more weight for equity stress confirmation
- If SPY is strong while high-yield spreads are widening, treat the equity move with caution
- Prefer spread data over vague "risk-on" commentary when the two conflict
""",
}


SYMBOL_SPECIALIST_RESPONSE_PROMPT = """

REMEMBER: This is a SINGLE-SYMBOL specialist analysis for {symbol} ONLY.

YOUR ONLY JOB IS FACT EXTRACTION. Python will compute all numerical scores from your output.
Do NOT invent numbers — identify observable facts and phrases present in the text.
Be skeptical. Reject weak causal stories instead of trying to rescue them.

Return ONLY this JSON — nothing else:
{{
  "event_type": "geopolitical" | "regulatory" | "monetary_policy" | "trade_policy" | "fiscal" | "earnings" | "macro_data" | "sector_news" | "noise",
  "confirmed": boolean,
  "bluster_count": integer,
  "substance_count": integer,
  "exposure_type": "DIRECT" | "INDIRECT" | "BROAD" | "UNRELATED",
  "symbol_relevance": {{
    "{symbol}": {{
      "relevant": boolean,
      "direction": "bullish" | "bearish" | "neutral",
      "mechanism": string
    }}
  }},
  "source_count": integer,
  "bullish_count": integer,
  "bearish_count": integer,
  "neutral_count": integer,
  "trading_type": "SCALP" | "SWING" | "POSITION" | "VOLATILE_EVENT"
}}

Definitions:
- event_type: use "trade_policy" for tariffs, import/export restrictions, trade agreements, trade war escalation, sanctions tied to trade. Use "geopolitical" only for military action, territorial conflict, or political instability without a direct trade/commodity mechanism. Use "monetary_policy" for central bank rate decisions, QE/QT, or forward guidance.
- confirmed: true only if this is a completed, official action (signed, enacted, imposed, executed). Threats, warnings, negotiations, and speculation are false.
- bluster_count: number of purely rhetorical or speculative phrases in the text — language that exaggerates, predicts, or emotes without official commitment, such as "promises to obliterate", "vows to completely destroy", "could be massive". Standard hedge language from authorized officials ("warns that", "signals", "suggests") does NOT count. Count only phrases that appear verbatim in the text. Cap at 6 (do not bother counting beyond 6).
- substance_count: number of concrete action/fact phrases in the text such as "enacted sanctions", "signed executive order", "raised rates 25bps", "confirmed production cut". Press conference statements of official policy commitment count. Count only phrases that appear verbatim in the text. Cap at 6.
- exposure_type:
  DIRECT = the news directly targets the asset, its core commodity, its regulation, or its primary earnings driver
  INDIRECT = the asset is meaningfully affected through a sector or second-order channel
  BROAD = the asset is only affected through general market sentiment or macro spillover
  UNRELATED = no credible transmission path for this symbol
- source_count: copy the unique fresh (<2h) source count stated in the prompt header exactly (0 if none). Do not count syndicated reprints separately or estimate.
- bullish_count: number of distinct relevant story clusters/articles in the text with a bullish catalyst for {symbol} (0 if unrelated).
- bearish_count: number of distinct relevant story clusters/articles in the text with a bearish catalyst for {symbol} (0 if unrelated).
- neutral_count: number of distinct story clusters/articles in the text that are neutral, mixed, or lack a clear directional impact on {symbol}.
- relevant: true only if this news has a plausible direct price mechanism for {symbol}. Unrelated-sector news with no transmission path should be false.
- direction: "bullish" if the news has a specific, direct positive price mechanism for {symbol} (e.g. supply cut → price rise, rate cut → multiple expansion); "bearish" if it has a specific, direct negative mechanism; "neutral" if the connection is vague, macro-level only, articles conflict without a clear consensus, or the news is not directly relevant to {symbol}. Default to "neutral" — only choose "bullish" or "bearish" when the causal chain from the headline to {symbol}'s price is explicit and direct.
- mechanism: one sentence on WHY this moves {symbol}'s price. If not relevant write "No direct price mechanism."

Extraction rules:
- Score {symbol} specifically. Use the "Exposure type guidance" in the Specialist focus above to determine what counts as DIRECT for this symbol — broad market indexes (SPY, QQQ) treat macro policy as DIRECT; commodity and thematic ETFs (USO, BITO) require news about their specific underlying.
- Treat rhetoric, predictions, negotiations, unnamed sourcing, and vague strategic commentary as weak evidence unless they create a concrete price mechanism.
- If the thesis depends on second-order effects, delayed follow-through, or broad sentiment without a clean channel, prefer "neutral" direction and lower exposure.
- If the validation context conflicts with the narrative, side with the validation context.
"""


# ============================================================================
# PROMPT TEMPLATES
# Pre-formatted prompt templates for easy substitution
# ============================================================================

def format_bluster_prompt(text: str) -> str:
    """Format the market bluster detection prompt."""
    return MARKET_BLUSTER_PROMPT.replace("{text}", text)


def format_policy_prompt(text: str) -> str:
    """Format the policy change detection prompt."""
    return POLICY_CHANGE_PROMPT.replace("{text}", text)


def format_combined_prompt(text: str) -> str:
    """Format the combined analysis prompt."""
    return COMBINED_ANALYSIS_PROMPT.replace("{text}", text)


def get_symbol_specialist_focus(symbol: str) -> str:
    """
    Get the pre-defined specialist focus for a given symbol.
    
    Args:
        symbol: The stock symbol (e.g., 'USO', 'BITO', 'QQQ', 'SPY')
    
    Returns:
        The specialist focus description for that symbol
    """
    return SYMBOL_SPECIALIST_FOCUS.get(
        symbol.upper(),
        f"Analyze this news specifically for {symbol.upper()} trading signals."
    )


def format_context_aware_prompt(
    text: str,
    date: str = "",
    active_symbol: str = "",
    active_symbol_price: float = 0.0,
    uso_price: float = 0.0,
    bito_price: float = 0.0,
    qqq_price: float = 0.0,
    spy_price: float = 0.0,
    recent_sentiment: str = "",
    validation_context: str = "",
    web_research_context: str = "",
) -> str:
    """Format the context-aware prompt with market data."""
    result = CONTEXT_AWARE_PROMPT
    result = result.replace("{date}", date)
    result = result.replace("{active_symbol}", active_symbol or "UNKNOWN")
    result = result.replace("{active_symbol_price}", str(active_symbol_price))
    result = result.replace("{uso_price}", str(uso_price))
    result = result.replace("{bito_price}", str(bito_price))
    result = result.replace("{qqq_price}", str(qqq_price))
    result = result.replace("{spy_price}", str(spy_price))
    result = result.replace("{recent_sentiment}", recent_sentiment)
    result = result.replace("{validation_context}", validation_context or "No structured validation data available.")
    result = result.replace("{web_research_context}", web_research_context or "No recent web research context available.")
    result = result.replace("{text}", text)
    result = result.replace("{{", "{").replace("}}", "}")
    return result


def format_symbol_specialist_context_prompt(
    symbol: str,
    specialist_focus: str = "",
    text: str = "",
    date: str = "",
    active_symbol: str = "",
    active_symbol_price: float = 0.0,
    validation_context: str = "",
    web_research_context: str = "",
    edgar_filing_context: str = "",
    proxy_context: str = "",
    source_count: int = 0,
    # Legacy kwargs accepted but ignored to avoid call-site breakage
    uso_price: float = 0.0,
    bito_price: float = 0.0,
    qqq_price: float = 0.0,
    spy_price: float = 0.0,
    recent_sentiment: str = "",
    cluster_summary: str = "",
) -> str:
    """Build a lean, single-symbol specialist prompt.

    Uses only the target symbol's price and focused specialist mandate —
    no cross-symbol signal rules or basket-analysis instructions.
    """
    if not specialist_focus:
        specialist_focus = SYMBOL_SPECIALIST_FOCUS.get(
            symbol.upper(),
            f"Analyze this news specifically for {symbol} trading signals.",
        )

    validation_block = f"\nValidation: {validation_context}" if validation_context else ""
    web_block = f"\n\nWeb research context:\n{web_research_context}" if web_research_context else ""
    edgar_block = f"\n\nRecent SEC filing summaries:\n{edgar_filing_context}" if edgar_filing_context else ""
    proxy_block = f"\nProxy-term context:\n{proxy_context}\n" if proxy_context else ""
    if cluster_summary:
        source_count_block = f" | {cluster_summary}"
    elif source_count > 0:
        plural = "s" if source_count != 1 else ""
        source_count_block = f" | {source_count} unique fresh (<2h) source{plural}"
    else:
        source_count_block = " | 0 fresh (<2h) sources"

    header = SYMBOL_SPECIALIST_LEAN_HEADER.format(
        symbol=symbol,
        date=date or "today",
        active_symbol_price=active_symbol_price,
        source_count_block=source_count_block,
        validation_block=validation_block,
        web_block=web_block,
        edgar_block=edgar_block,
        specialist_focus=specialist_focus.strip(),
        proxy_block=proxy_block,
    )
    schema = SYMBOL_SPECIALIST_RESPONSE_PROMPT.format(symbol=symbol)
    news_block = f"\nNews to analyze:\n{text}\n\nNow fill in the JSON schema above."
    return f"{header}\n{schema}{news_block}"
