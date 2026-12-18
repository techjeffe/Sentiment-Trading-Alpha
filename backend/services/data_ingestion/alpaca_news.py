"""
Alpaca News API ingester (``GET /v1beta1/news``).

Low-latency, ticker-tagged headlines from the same Alpaca credentials already
used for execution. Returns ``NewsArticle`` objects so the result can flow
through the same freshness / Stage-0 / dedup path as RSS articles.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import httpx
from bs4 import BeautifulSoup

from services.data_ingestion.parser import NewsArticle

logger = logging.getLogger(__name__)

DATA_BASE = "https://data.alpaca.markets"
NEWS_PATH = "/v1beta1/news"
SOURCE_LABEL = "Alpaca News"
_MAX_PAGE_SIZE = 50  # Alpaca caps `limit` at 50 per page
_MAX_PAGES = 5


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = BeautifulSoup(raw, "html.parser").get_text(separator=" ", strip=True)
    return re.sub(r"\s+", " ", text)[:5000]


def _parse_ts(value: Any) -> datetime:
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class AlpacaNewsClient:
    """Thin client; silently returns [] when no Alpaca credentials are stored."""

    def __init__(self, timeout: float = 10.0) -> None:
        self.timeout = timeout

    @staticmethod
    def _credentials() -> Optional[Dict[str, str]]:
        try:
            from services.secret_store import get_alpaca_credentials
            creds = get_alpaca_credentials()
        except Exception as exc:  # keychain unavailable, etc.
            logger.info("Alpaca news skipped — credentials unavailable: %s", exc)
            return None
        if not creds.get("api_key") or not creds.get("secret_key"):
            return None
        return creds

    def fetch_news(
        self,
        symbols: List[str],
        start: Optional[datetime] = None,
        end: Optional[datetime] = None,
        limit: int = 50,
    ) -> List[NewsArticle]:
        symbols = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
        creds = self._credentials()
        if not symbols or creds is None:
            return []

        headers = {
            "APCA-API-KEY-ID": creds["api_key"],
            "APCA-API-SECRET-KEY": creds["secret_key"],
            "Accept": "application/json",
        }
        remaining = max(1, int(limit))
        params: Dict[str, Any] = {
            "symbols": ",".join(symbols),
            "limit": min(remaining, _MAX_PAGE_SIZE),
            "sort": "desc",
            "include_content": "true",
        }
        if start is not None:
            params["start"] = _iso(start)
        if end is not None:
            params["end"] = _iso(end)

        articles: List[NewsArticle] = []
        seen: set = set()
        page_token: Optional[str] = None
        for _ in range(_MAX_PAGES):
            page_params = dict(params)
            page_params["limit"] = min(remaining, _MAX_PAGE_SIZE)
            if page_token:
                page_params["page_token"] = page_token
            try:
                resp = httpx.get(
                    DATA_BASE + NEWS_PATH, headers=headers, params=page_params, timeout=self.timeout
                )
                resp.raise_for_status()
                payload = resp.json()
            except Exception as exc:
                logger.warning("Alpaca news fetch failed: %s", exc)
                break

            for item in payload.get("news") or []:
                url = str(item.get("url") or "").strip()
                if not url or url in seen:
                    continue
                seen.add(url)
                headline = str(item.get("headline") or "").strip()
                summary = _strip_html(str(item.get("summary") or ""))
                content = _strip_html(str(item.get("content") or "")) or summary
                articles.append(
                    NewsArticle(
                        title=headline,
                        link=url,
                        source=SOURCE_LABEL,
                        author=str(item.get("author") or "") or None,
                        published_date=_parse_ts(item.get("created_at") or item.get("updated_at")),
                        summary=summary,
                        content=content,
                        keywords=[str(s).upper() for s in (item.get("symbols") or [])],
                    )
                )
            remaining = max(0, int(limit) - len(articles))
            page_token = payload.get("next_page_token")
            if not page_token or remaining <= 0:
                break
        return articles
