"""Ranking do dia + memória do agente (aprende com o próprio histórico, dia após dia).

- ranking(): para cada par, como as marcações do analista se saíram HOJE (stop x alvo) → RESPEITANDO / NEUTRO / EVITAR.
- memory_for(): antes de você entrar, o que o histórico diz sobre aquele tipo de entrada (par, zona, nota, horário).
  Tudo vem das entradas reais que o rastreador acompanhou (ao vivo + refeitas pelas velas). Cada dia que passa
  entra no histórico, então a memória fica maior e mais confiável sozinha.

Para DESFAZER: apague este arquivo e restaure app.py / tracker.py / analista.html da pasta _backup_antes_ranking.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta

import tracker

BRT = tracker.BRT
WIN = ("ALVO1", "ALVO2")
_REFRESH = {"running": False, "done": 0, "total": 0, "tf": None, "at": 0}


def _day_start(day: str | None = None) -> int:
    d = datetime.fromisoformat(day).replace(tzinfo=BRT) if day else datetime.now(BRT)
    return int(d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def _auto_rows(since: int, until: int | None = None, tf: str | None = None) -> list[dict]:
    tracker.init_db()
    q = "SELECT * FROM signals WHERE opened_at >= ? AND COALESCE(source,'ao vivo') != 'manual'"
    a: list = [since]
    if until:
        q += " AND opened_at < ?"; a.append(until)
    if tf:
        q += " AND tf = ?"; a.append(tf)
    with tracker.db() as c:
        return [dict(r) for r in c.execute(q, a).fetchall()]


def _stats(rows: list[dict]) -> dict:
    closed = [r for r in rows if r["status"] == "FECHADA" and r["result"] in WIN + ("STOP",)]
    w = sum(r["result"] in WIN for r in closed)
    l_ = sum(r["result"] == "STOP" for r in closed)
    R = round(sum(r["r"] or 0 for r in closed), 2)
    last = sorted(closed, key=lambda r: r["opened_at"])[-3:]
    return {"entries": len(rows), "open": sum(r["status"] in ("ATIVA", "ALVO1") for r in rows), "win": w, "loss": l_,
            "rate": round(w / (w + l_) * 100, 1) if w + l_ else None, "r": R,
            "last": ["W" if r["result"] in WIN else "L" for r in last]}


def classify(s: dict) -> tuple[str, str]:
    """Julga pelo RENDIMENTO por entrada (R médio), não só pelo acerto: o alvo é 2–3x o stop,
    então dá para ganhar no saldo acertando menos da metade."""
    n = s["win"] + s["loss"]
    if n < 2:
        return "POUCOS DADOS", "ainda não tem entradas fechadas suficientes hoje"
    e = s["r"] / n
    s["exp"] = round(e, 2)
    if e >= .3:
        return "RESPEITANDO", f"{s['win']}W/{s['loss']}L · rende {e:+.2f}R por entrada · saldo {s['r']:+.2f}R"
    if e <= -.3:
        return "EVITAR", f"{s['loss']} stops em {n} · perde {e:+.2f}R por entrada · saldo {s['r']:+.2f}R"
    return "NEUTRO", f"{s['win']}W/{s['loss']}L · {e:+.2f}R por entrada"


def ranking(tf: str | None = None, day: str | None = None) -> dict:
    start = _day_start(day)
    rows = _auto_rows(start, start + 86400, tf)
    by: dict = {}
    for r in rows:
        by.setdefault(r["symbol"], []).append(r)
    out = []
    for sym, rs in by.items():
        s = _stats(rs)
        st, why = classify(s)
        out.append(dict(s, symbol=sym, status=st, why=why, tfs=sorted({r["tf"] for r in rs})))
    order = {"RESPEITANDO": 0, "NEUTRO": 1, "POUCOS DADOS": 2, "EVITAR": 3}
    out.sort(key=lambda x: (order[x["status"]], -x["r"], -(x["rate"] or 0)))
    return {"day": datetime.fromtimestamp(start, BRT).strftime("%Y-%m-%d"), "tf": tf, "pairs": out,
            "refresh": dict(_REFRESH)}


def _universe() -> list[str]:
    import symbols_catalog
    try:
        tabs = {t["key"]: t["syms"] for t in symbols_catalog.catalog()["tabs"]}
    except Exception:  # noqa: BLE001
        return []
    keys = ["day", "night", "forex", "Forex"]
    syms = []
    for k in tabs:
        if k in keys or k.lower().startswith("forex"):
            syms += tabs[k]
    return list(dict.fromkeys(syms))


def refresh(tf: str = "M15") -> dict:
    """Refaz o dia (sem olhar o futuro) em todos os pares de forex + sessão, no tempo escolhido."""
    import mt5_connector as conn
    if _REFRESH["running"]:
        return dict(_REFRESH)
    pairs = _universe()

    def run():
        _REFRESH.update(running=True, done=0, total=len(pairs), tf=tf)
        for sym in pairs:
            try:
                conn.FAST.on = True
                try:
                    tracker.backfill_day(sym, tf)
                finally:
                    conn.FAST.on = False
            except Exception:  # noqa: BLE001
                pass
            _REFRESH["done"] += 1
        _REFRESH.update(running=False, at=int(time.time()))
    threading.Thread(target=run, daemon=True).start()
    return dict(_REFRESH, running=True, total=len(pairs), tf=tf)


# ------------------------------------------------------------------ memória do agente
def _rate(rows: list[dict]) -> dict:
    c = [r for r in rows if r["status"] == "FECHADA" and r["result"] in WIN + ("STOP",)]
    w = sum(r["result"] in WIN for r in c)
    R = sum(r["r"] or 0 for r in c)
    return {"n": len(c), "rate": round(w / len(c) * 100) if c else None, "r": round(R, 2), "exp": round(R / len(c), 2) if c else None}


def memory_for(symbol: str, tf: str, side: str, zone_label: str = "", score: int | None = None, days: int = 30) -> dict:
    since = int(time.time()) - days * 86400
    rows = _auto_rows(since)
    main = (zone_label or "").split(" + ")[0]
    hour = datetime.now(BRT).hour
    hr = lambda r: datetime.fromtimestamp(r["opened_at"], BRT).hour
    facts = []
    groups = [
        ("par", f"{side.lower()} em {symbol} {tf}", [r for r in rows if r["symbol"] == symbol and r["tf"] == tf and r["side"] == side]),
        ("zona", f"zona \"{main}\" no {tf} (todos os pares)", [r for r in rows if r["tf"] == tf and (r["zone_label"] or "").startswith(main)] if main else []),
        ("nota", f"entradas com nota {score}/6 no {tf}", [r for r in rows if r["tf"] == tf and r["score"] == score] if score is not None else []),
        ("hora", f"entradas entre {hour:02d}h e {hour + 1:02d}h (todos os pares)", [r for r in rows if abs(hr(r) - hour) <= 0]),
    ]
    num = den = 0.0
    for k, label, rs in groups:
        s = _rate(rs)
        if s["n"]:
            facts.append(dict(s, key=k, label=label))
        if s["n"] >= 8 and s["exp"] is not None:           # só pesa o que tem amostra
            wgt = min(s["n"], 60); num += s["exp"] * wgt; den += wgt
    conf = round(num / den, 2) if den else None               # R médio esperado por entrada
    level = None if conf is None else ("boa" if conf >= .3 else "neutra" if conf > -.1 else "fraca")
    total = len([r for r in rows if r["status"] == "FECHADA"])
    return {"symbol": symbol, "tf": tf, "side": side, "facts": facts, "confidence": conf, "level": level,
            "learned_from": total, "days": days,
            "first_day": datetime.fromtimestamp(min((r["opened_at"] for r in rows), default=time.time()), BRT).strftime("%d/%m")}


def lessons(days: int = 30) -> dict:
    """Resumo do que o agente aprendeu: melhores/piores pares, zonas, notas e horários."""
    rows = [r for r in _auto_rows(int(time.time()) - days * 86400) if r["status"] == "FECHADA" and r["result"] in WIN + ("STOP",)]
    def top(keyf, minn=6):
        g: dict = {}
        for r in rows:
            g.setdefault(keyf(r), []).append(r)
        st = [dict(_rate(v), key=k) for k, v in g.items() if k]
        st = [x for x in st if x["n"] >= minn]
        st.sort(key=lambda x: -x["exp"])
        return st
    return {"days": days, "total": len(rows), "by_pair": top(lambda r: f"{r['symbol']} {r['tf']}"),
            "by_zone": top(lambda r: (r["zone_label"] or "").split(" + ")[0]),
            "by_score": top(lambda r: f"nota {r['score']}/6" if r["score"] is not None else None),
            "by_hour": top(lambda r: f"{datetime.fromtimestamp(r['opened_at'], BRT).hour:02d}h")}
