"""Markets: currency rates, stock indices and crypto from free sources that need no key.

- Currency: Frankfurter (api.frankfurter.dev, European Central Bank reference rates, one update per working day).
- Indices: Yahoo Finance public chart data.
- Crypto: CoinGecko simple price.

What to follow is the sensor's config (Control Center → Computer → sensor "markets", or PUT /overseer/sensors/markets):
{"fx_base": "USD", "fx": ["INR", ...], "indices": {"Nifty 50": "^NSEI", ...}, "crypto": ["bitcoin", ...],
 "move_alert": {"fx": 1.0, "index": 2.0, "crypto": 5.0}}   (percent change in a day that counts as a notable move)

Each quote is one WorldItem per symbol per day (source "market"), updated in place as the day goes on; a notable move
becomes a `market.move` event the Brain and the daily world digest see. Only public prices go in; nothing about the
owner goes out."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from agentoodle.overseer.events import emit
from agentoodle.overseer.models import WorldItem

log = logging.getLogger(__name__)
UA = {"User-Agent": "agentoodle-overseer/1.0"}
DEFAULTS: dict[str, Any] = {
    "fx_base": "USD", "fx": ["INR", "EUR", "GBP"],
    "indices": {"Nifty 50": "^NSEI", "Sensex": "^BSESN", "S&P 500": "^GSPC", "Nasdaq": "^IXIC"},
    "crypto": ["bitcoin", "ethereum"],
    "move_alert": {"fx": 1.0, "index": 2.0, "crypto": 5.0},
    "every_minutes": 60,
}


def _fx(base: str, symbols: list[str]) -> list[dict[str, Any]]:
    if not symbols:
        return []
    end = datetime.now(timezone.utc).date()
    r = httpx.get(f"https://api.frankfurter.dev/v1/{end - timedelta(days=7)}..{end}",
                  params={"from": base, "to": ",".join(symbols)}, headers=UA, timeout=20, follow_redirects=True)
    r.raise_for_status()
    rates = r.json().get("rates") or {}
    days = sorted(rates)
    if not days:
        return []
    last, prev = rates[days[-1]], rates[days[-2]] if len(days) > 1 else {}
    return [{"kind": "fx", "symbol": f"{base}/{s}", "name": f"{base}/{s}", "value": last[s],
             "change_pct": round((last[s] / prev[s] - 1) * 100, 2) if prev.get(s) else None, "as_of": days[-1]}
            for s in symbols if s in last]


def _index(name: str, symbol: str) -> dict[str, Any] | None:
    r = httpx.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}", params={"range": "5d", "interval": "1d"},
                  headers=UA, timeout=20)
    r.raise_for_status()
    res = ((r.json().get("chart") or {}).get("result") or [None])[0]
    if not res:
        return None
    meta = res.get("meta") or {}
    price, prev = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
    closes = [c for c in (((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []) if c]
    if len(closes) >= 2:   # the last daily close is today's (live) price when the market has traded today
        prev = closes[-2] if price and abs(price - closes[-1]) <= abs(price) * 1e-4 else closes[-1]
    when = datetime.fromtimestamp(meta.get("regularMarketTime") or 0, timezone.utc).date().isoformat()
    return {"kind": "index", "symbol": symbol, "name": name, "value": price, "currency": meta.get("currency"),
            "change_pct": round((price / prev - 1) * 100, 2) if price and prev else None, "as_of": when}


def _crypto(ids: list[str]) -> list[dict[str, Any]]:
    if not ids:
        return []
    r = httpx.get("https://api.coingecko.com/api/v3/simple/price",
                  params={"ids": ",".join(ids), "vs_currencies": "usd", "include_24hr_change": "true"}, headers=UA, timeout=20)
    r.raise_for_status()
    d = r.json()
    today = datetime.now(timezone.utc).date().isoformat()
    return [{"kind": "crypto", "symbol": i, "name": i.title(), "value": d[i]["usd"], "currency": "USD",
             "change_pct": round(d[i].get("usd_24h_change") or 0, 2), "as_of": today} for i in ids if i in d]


def quotes(cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    c = {**DEFAULTS, **(cfg or {})}
    out, errors = [], []
    try:
        out += _fx(c["fx_base"], list(c["fx"]))
    except Exception as exc:  # noqa: BLE001 - one source down never stops the others
        errors.append(f"currency: {exc}")
    for name, sym in (c["indices"] or {}).items():
        try:
            q = _index(name, sym)
            if q:
                out.append(q)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
    try:
        out += _crypto(list(c["crypto"]))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"crypto: {exc}")
    return out, errors


def _fmt(v: float) -> str:
    """26,034.15 / 92.78 / 0.7685: plain digits, never 2.6e+04."""
    v = float(v)
    return f"{v:,.2f}" if abs(v) >= 10 else f"{v:,.4f}"


def poll_markets(db: Session, cfg: dict[str, Any]) -> int | None:
    c = {**DEFAULTS, **(cfg or {})}
    last = db.scalar(select(WorldItem.seen_at).where(WorldItem.source == "market").order_by(WorldItem.seen_at.desc()).limit(1))
    if last and datetime.now(timezone.utc) - (last if last.tzinfo else last.replace(tzinfo=timezone.utc)) < timedelta(minutes=int(c["every_minutes"])):
        return None
    qs, errors = quotes(c)
    alert = {**DEFAULTS["move_alert"], **(c.get("move_alert") or {})}
    for q in qs:
        chg = q.get("change_pct")
        title = f"{q['name']}: {_fmt(q['value'])} {q.get('currency') or ''}".strip() + (f" ({chg:+.2f}% vs previous close)" if chg is not None else "")
        url = f"market:{q['kind']}:{q['symbol']}:{q['as_of']}"
        w = db.scalar(select(WorldItem).where(WorldItem.url == url))
        level = "L6" if q["kind"] == "index" and str(q.get("currency")) == "INR" else "L8"
        data = {**q, "level": level, "area": "Economy & Markets", "general": True}
        notable = chg is not None and abs(chg) >= float(alert.get(q["kind"], 99))
        if w is None:
            db.add(WorldItem(source="market", url=url, title=title, summary=f"as of {q['as_of']}", published=q["as_of"],
                             relevance=0.6 if notable else 0.0, data=data))
        else:
            w.title, w.data, w.seen_at = title, data, datetime.now(timezone.utc)
            was = (w.relevance or 0) >= 0.5
            w.relevance = 0.6 if notable else 0.0
            notable = notable and not was   # announce a move once a day
        if notable:
            emit(db, source="market", kind="market.move", actor="World Observer (markets)", severity=2, subject_type="topic",
                 subject_id="markets", message=f"Notable move: {title}", data={**data, "url": url},
                 dedupe_key=f"market:{q['symbol']}:{q['as_of']}", commit=False)
    if errors:
        log.info("markets: %s", "; ".join(errors))
    return len(qs)
