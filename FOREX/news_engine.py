import re
import time
import requests
import feedparser
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

BRT = ZoneInfo("America/Sao_Paulo")
_CACHE = {"ts": 0, "data": None}

def get_macro_context(blackout_minutes: int = 5):
    now_ts = time.time()
    if _CACHE["data"] and now_ts - _CACHE["ts"] < 60:
        return _CACHE["data"]

    now_brt = datetime.now(BRT)
    events, high_alerts = [], []
    is_blackout = False
    blackout_reason = ""

    # Calendário semanal gratuito (ForexFactory JSON)
    try:
        if True:
            for ev in _calendar_all():
                if ev.get("country") not in ("USD", "EUR"):
                    continue
                ev_dt = datetime.fromisoformat(ev["date"]).astimezone(BRT)
                diff_min = (ev_dt - now_brt).total_seconds() / 60.0
                if -180 <= diff_min <= 240:
                    item = {
                        "time_brt": ev_dt.strftime("%d/%m %H:%M"),
                        "currency": ev.get("country"),
                        "impact": ev.get("impact"),
                        "title": ev.get("title"),
                        "forecast": ev.get("forecast", ""),
                        "previous": ev.get("previous", ""),
                        "actual": ev.get("actual", ""),
                        "minutes_away": round(diff_min, 1),
                    }
                    events.append(item)
                    if ev.get("impact") == "High" and abs(diff_min) <= blackout_minutes:
                        is_blackout = True
                        blackout_reason = f"Janela de notícia HIGH: {ev.get('title')} ({item['time_brt']})"
                    if ev.get("impact") == "High" and 0 <= diff_min <= 20:
                        high_alerts.append(f"{ev.get('title')} em {int(diff_min)} min")
    except Exception:
        pass

    # Manchetes RSS (Investing / FXStreet)
    headlines = []
    for url in [
        "https://www.fxstreet.com/rss/news",
        "https://www.investing.com/rss/news_1.rss",
    ]:
        try:
            feed = feedparser.parse(url)
            for entry in feed.entries[:6]:
                title = entry.get("title", "")
                if any(k in title.lower() for k in ["fed", "ecb", "gold", "xau", "eur", "dollar", "nasdaq", "powell", "inflation", "yield", "jobs"]):
                    headlines.append(title)
        except Exception:
            continue

    result = {
        "now_brt": now_brt.strftime("%d/%m/%Y %H:%M"),
        "is_blackout": is_blackout,
        "blackout_reason": blackout_reason,
        "upcoming_high_alerts": high_alerts,
        "calendar": events[:12],
        "headlines": headlines[:8],
    }
    _CACHE.update({"ts": now_ts, "data": result})
    return result


# ------------------------------------------------------------------ notícias de UM par (para a explicação do analista)
_CAL = {"ts": 0, "data": []}
_RSS = {"ts": 0, "data": []}
CCYS = ("USD", "EUR", "GBP", "JPY", "AUD", "NZD", "CAD", "CHF", "CNY")
NAMES = {"USD": "dólar americano", "EUR": "euro", "GBP": "libra", "JPY": "iene", "AUD": "dólar australiano",
         "NZD": "dólar neozelandês", "CAD": "dólar canadense", "CHF": "franco suíço", "CNY": "yuan chinês"}
# palavras que identificam manchetes de cada moeda / ativo
KEYS = {
    "USD": ["fed", "powell", "dollar", "usd", "treasury", "u.s.", "us ", "nonfarm", "payroll", "fomc", "cpi", "pce", "jobless"],
    "EUR": ["ecb", "lagarde", "euro", "eur", "eurozone", "germany", "german"],
    "GBP": ["boe", "bank of england", "pound", "sterling", "gbp", "uk ", "britain", "bailey"],
    "JPY": ["boj", "bank of japan", "yen", "jpy", "japan", "ueda"],
    "AUD": ["rba", "aussie", "aud", "australia"],
    "NZD": ["rbnz", "kiwi", "nzd", "new zealand"],
    "CAD": ["boc", "bank of canada", "loonie", "cad", "canada"],
    "CHF": ["snb", "franc", "chf", "swiss"],
    "XAU": ["gold", "xau", "bullion"], "XAG": ["silver", "xag"],
    "OIL": ["oil", "crude", "opec", "wti", "brent"], "BTC": ["bitcoin", "btc", "crypto"], "ETH": ["ethereum", "eth", "crypto"],
    "IDX": ["stocks", "wall street", "nasdaq", "s&p", "dow", "equities"],
}


def pair_currencies(symbol: str) -> tuple[list[str], list[str]]:
    """(moedas do calendário que mexem com o ativo, chaves de manchete)."""
    s = symbol.upper().split(".")[0].replace("/", "")
    if len(s) >= 6 and s[:3] in CCYS + ("XAU", "XAG") and s[3:6] in CCYS:
        cc = [c for c in (s[:3], s[3:6]) if c in CCYS]
        return cc, [s[:3], s[3:6]]
    if s.startswith(("XAU", "GOLD")): return ["USD"], ["XAU", "USD"]
    if s.startswith(("XAG", "SILVER")): return ["USD"], ["XAG", "USD"]
    if any(k in s for k in ("OIL", "WTI", "BRENT", "XTI", "XBR", "NGAS", "GAS")): return ["USD"], ["OIL", "USD"]
    if s.startswith(("BTC", "ETH", "XRP", "SOL", "LTC", "ADA", "DOGE", "BNB")): return ["USD"], [s[:3] if s[:3] in KEYS else "BTC", "USD"]
    if any(k in s for k in ("GER", "DAX", "EU50", "STOXX", "FRA", "SPA", "ITA")): return ["EUR"], ["IDX", "EUR"]
    if any(k in s for k in ("UK100", "FTSE")): return ["GBP"], ["IDX", "GBP"]
    if any(k in s for k in ("JP225", "NIK", "JPN")): return ["JPY"], ["IDX", "JPY"]
    if any(k in s for k in ("AUS200",)): return ["AUD"], ["IDX", "AUD"]
    if any(k in s for k in ("DXY", "USDX")): return ["USD"], ["USD"]
    if any(k in s for k in ("US100", "NAS", "US30", "DOW", "US500", "SP500", "SPX", "US2000", "RUS")): return ["USD"], ["IDX", "USD"]
    return ["USD"], ["USD"]                                   # ações americanas e o resto: o dólar/Fed manda


def _calendar_all() -> list[dict]:
    if time.time() - _CAL["ts"] < 900 and _CAL["data"]:
        return _CAL["data"]
    import json, pathlib
    disk = pathlib.Path(__file__).with_name("news_cache.json")
    try:
        r = requests.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json", timeout=8)
        if r.ok:
            _CAL.update(ts=time.time(), data=r.json())
            disk.write_text(json.dumps(_CAL["data"]), encoding="utf-8")
            return _CAL["data"]
    except Exception:
        pass
    # o site limita os acessos (erro 429): usa a última cópia salva e tenta de novo em 5 min
    _CAL["ts"] = time.time() - 600
    if not _CAL["data"] and disk.exists():
        try:
            _CAL["data"] = json.loads(disk.read_text(encoding="utf-8"))
        except Exception:
            pass
    return _CAL["data"]


def _headlines_all() -> list[dict]:
    if time.time() - _RSS["ts"] < 600 and _RSS["data"]:
        return _RSS["data"]
    out = []
    for url in ("https://www.fxstreet.com/rss/news", "https://www.investing.com/rss/news_1.rss",
                "https://www.investing.com/rss/news_95.rss"):
        try:
            for e in feedparser.parse(url).entries[:25]:
                out.append({"title": e.get("title", ""), "link": e.get("link", ""), "source": url.split("/")[2].replace("www.", ""),
                            "ts": time.mktime(e.published_parsed) if e.get("published_parsed") else None})
        except Exception:
            continue
    _RSS.update(ts=time.time(), data=out)
    return out


def _reading(ev: dict) -> str:
    """Leitura simples do número: saiu melhor ou pior que o esperado para a moeda."""
    def num(x):
        try:
            return float(str(x).replace("%", "").replace("K", "e3").replace("M", "e6").replace("B", "e9").replace("T", "e12"))
        except Exception:
            return None
    a, f = num(ev.get("actual")), num(ev.get("forecast"))
    if a is None or f is None or a == f:
        return ""
    lower_better = any(k in ev.get("title", "").lower() for k in ("unemployment", "claims", "jobless"))
    good = (a < f) if lower_better else (a > f)
    who = NAMES.get(ev.get("country"), ev.get("country"))
    return f"Saiu {ev['actual']} contra {ev['forecast']} esperado: {'melhor' if good else 'pior'} que o previsto, " \
           f"o que tende a {'fortalecer' if good else 'enfraquecer'} o {who}."


def pair_news(symbol: str) -> dict:
    ccys, keys = pair_currencies(symbol)
    now = datetime.now(BRT)
    events, recent = [], []
    for ev in _calendar_all():
        if ev.get("country") not in ccys or ev.get("impact") not in ("High", "Medium"):
            continue
        try:
            dt = datetime.fromisoformat(ev["date"]).astimezone(BRT)
        except Exception:
            continue
        mins = (dt - now).total_seconds() / 60
        if -72 * 60 <= mins < -360 and ev.get("impact") == "High":
            recent.append({"time": dt.strftime("%H:%M"), "day": dt.strftime("%d/%m"), "minutes": round(mins),
                           "currency": ev.get("country"), "impact": "High", "title": ev.get("title"),
                           "forecast": ev.get("forecast", ""), "previous": ev.get("previous", ""),
                           "actual": ev.get("actual", ""), "reading": _reading(ev)})
        if -360 <= mins <= 24 * 60:
            events.append({"time": dt.strftime("%H:%M"), "day": "hoje" if dt.date() == now.date() else dt.strftime("%d/%m"),
                           "minutes": round(mins), "currency": ev.get("country"), "impact": ev.get("impact"),
                           "title": ev.get("title"), "forecast": ev.get("forecast", ""), "previous": ev.get("previous", ""),
                           "actual": ev.get("actual", ""), "reading": _reading(ev)})
    events.sort(key=lambda e: e["minutes"])
    # relevância: o par escrito (EUR/USD) > moeda/ativo principal > a outra moeda
    pair = f"{keys[0]}/{keys[1]}".lower() if len(keys) > 1 and keys[0] in CCYS + ("XAU", "XAG") else None
    heads, seen = [], set()
    for h in _headlines_all():
        t = " " + h["title"].lower() + " "
        if not h["title"] or h["title"] in seen:
            continue
        hit = lambda k: any(re.search(rf"(?<![a-z]){re.escape(w.strip())}(?![a-z])", t) for w in KEYS.get(k, []))
        sc = (6 if pair and pair in t else 0) + 3 * hit(keys[0]) + sum(hit(k) for k in keys[1:])
        if sc:
            seen.add(h["title"]); heads.append(dict(h, score=sc))
    heads.sort(key=lambda h: (-h["score"], -(h["ts"] or 0)))
    soon = [e for e in events if e["impact"] == "High" and -15 <= e["minutes"] <= 30]
    return {"symbol": symbol, "currencies": ccys, "names": [NAMES.get(c, c) for c in ccys], "events": events[:10], "recent": recent[-4:][::-1],
            "headlines": heads[:6], "danger": soon[0] if soon else None, "now": now.strftime("%H:%M"),
            "calendar_ok": bool(_CAL["data"])}
