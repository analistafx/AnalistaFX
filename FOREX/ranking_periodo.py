"""Ranking por SEMANA ou MÊS: os ativos que mais deram lucro (e os que mais tiraram), em R e em US$.

Fonte: as entradas do analista (auto) ou as suas (PEGUEI). O US$ usa o valor guardado na entrada (PEGUEI com a gestão
da mesa) ou, quando não tem, o risco por entrada do seu perfil (mesa) / da sua banca × risco.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import tracker

BRT = tracker.BRT
DONE = ("ALVO1", "ALVO2", "STOP", "MANUAL")
MESES = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro", "outubro", "novembro", "dezembro"]


def _bounds(mode: str, ref: date) -> tuple[date, date, str]:
    if mode == "month":
        a = ref.replace(day=1)
        b = (a + timedelta(days=32)).replace(day=1)
        return a, b, f"{MESES[a.month - 1].capitalize()} de {a.year}"
    a = ref - timedelta(days=ref.weekday())                 # semana de segunda a domingo
    b = a + timedelta(days=7)
    return a, b, f"Semana de {a:%d/%m} a {(b - timedelta(days=1)):%d/%m}"


def _ts(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=BRT).timestamp())


def _rows(user: dict | None, src: str, a: date, b: date, tf: str | None) -> list[dict]:
    tracker.init_db()
    q = "SELECT * FROM signals WHERE status = 'FECHADA' AND opened_at >= ? AND opened_at < ?"
    args: list = [_ts(a), _ts(b)]
    if src == "manual":
        own, oa = tracker._own(user)
        q += f" AND source = 'manual' AND {own} AND deleted_at IS NULL"; args += oa
    else:
        q += " AND COALESCE(source, 'ao vivo') != 'manual'"
    if tf:
        q += " AND tf = ?"; args.append(tf)
    with tracker.db() as c:
        return [dict(r) for r in c.execute(q, args).fetchall() if r["result"] in DONE]


def _win(r: dict) -> bool:
    return (r.get("r") or 0) > 0.05 if r["result"] == "MANUAL" else r["result"] in ("ALVO1", "ALVO2")


def _loss(r: dict) -> bool:
    return (r.get("r") or 0) < -0.05 if r["result"] == "MANUAL" else r["result"] == "STOP"


def _agg(rows: list[dict], risk: float) -> dict:
    by: dict[str, dict] = {}
    for r in rows:
        x = by.setdefault(r["symbol"], {"symbol": r["symbol"], "n": 0, "w": 0, "l": 0, "r": 0.0, "usd": 0.0, "tfs": {}, "sides": {}})
        rv = r.get("r") or 0
        x["n"] += 1; x["w"] += _win(r); x["l"] += _loss(r); x["r"] += rv
        x["usd"] += rv * (r["risk_usd"] if r.get("risk_usd") is not None else risk)
        x["tfs"][r["tf"]] = x["tfs"].get(r["tf"], 0.0) + rv
        x["sides"][r["side"]] = x["sides"].get(r["side"], 0.0) + rv
    out = []
    for x in by.values():
        d = x["w"] + x["l"]
        out.append({"symbol": x["symbol"], "n": x["n"], "w": x["w"], "l": x["l"], "rate": round(x["w"] / d * 100) if d else None,
                    "r": round(x["r"], 2), "exp": round(x["r"] / x["n"], 2) if x["n"] else 0, "usd": round(x["usd"], 2),
                    "best_tf": max(x["tfs"], key=x["tfs"].get) if x["tfs"] else None, "tfs": sorted(x["tfs"]),
                    "best_side": max(x["sides"], key=x["sides"].get) if x["sides"] else None})
    out.sort(key=lambda z: (-z["r"], -(z["rate"] or 0)))
    return {z["symbol"]: z for z in out}, out


def _risk(user: dict | None) -> tuple[float, str]:
    """Risco por entrada usado para o US$ das entradas que não guardaram valor."""
    try:
        import auth
        import mesa
        cfg = mesa.get_cfg(user["id"])
        p = cfg["phases"].get(cfg["phase"])
        if p:
            name, pct = mesa.PROFILES[cfg["profile"]]
            v = p["size"] * pct / 100
            return v, f"risco do seu perfil {name} na mesa de US$ {p['size']:,.0f}".replace(",", ".")
        if user.get("role") == "admin":
            from pathlib import Path
            s = json.loads(Path(__file__).with_name("settings.json").read_text(encoding="utf-8"))
        else:
            s = auth.get_prefs(user["id"]) or {}
        bal, rk = float(s.get("balance") or 10000), float(s.get("risk") or 0.5)
        return bal * rk / 100, f"banca de US$ {bal:,.0f} com {rk:g}% de risco".replace(",", ".")
    except Exception:  # noqa: BLE001
        return 50.0, "risco padrão"


def build(user: dict | None, mode: str = "week", ref: str | None = None, src: str = "auto", tf: str | None = None) -> dict:
    mode = "month" if mode == "month" else "week"
    d = date.fromisoformat(ref) if ref else datetime.now(BRT).date()
    a, b, label = _bounds(mode, d)
    risk, risk_label = _risk(user)
    rows = _rows(user, src, a, b, tf)
    _, ranked = _agg(rows, risk)
    pa, pb, plabel = _bounds(mode, a - timedelta(days=1))                     # período anterior (para ver quem subiu/caiu)
    prev_map, prev_ranked = _agg(_rows(user, src, pa, pb, tf), risk)
    prev_pos = {z["symbol"]: i + 1 for i, z in enumerate(prev_ranked)}
    for i, z in enumerate(ranked):
        z["pos"] = i + 1
        z["prev_pos"] = prev_pos.get(z["symbol"])
        z["prev_r"] = prev_map[z["symbol"]]["r"] if z["symbol"] in prev_map else None
    w = sum(_win(r) for r in rows); lo = sum(_loss(r) for r in rows)
    tot = {"n": len(rows), "w": w, "l": lo, "rate": round(w / (w + lo) * 100) if w + lo else None,
           "r": round(sum((r.get("r") or 0) for r in rows), 2),
           "usd": round(sum((r.get("r") or 0) * (r["risk_usd"] if r.get("risk_usd") is not None else risk) for r in rows), 2),
           "pairs": len(ranked), "green": sum(z["r"] > 0 for z in ranked)}
    weeks = []
    if mode == "month":                                                       # o mês dividido nas semanas
        s = a - timedelta(days=a.weekday())
        today = datetime.now(BRT).date()
        while s < b and s <= today:                                       # semanas que ainda não começaram ficam de fora
            e = s + timedelta(days=7)
            wr = [r for r in rows if _ts(max(s, a)) <= r["opened_at"] < _ts(min(e, b))]
            _, wk = _agg(wr, risk)
            weeks.append({"label": f"{max(s, a):%d/%m} a {(min(e, b) - timedelta(days=1)):%d/%m}", "n": len(wr),
                          "r": round(sum((r.get("r") or 0) for r in wr), 2),
                          "usd": round(sum((r.get("r") or 0) * (r["risk_usd"] if r.get("risk_usd") is not None else risk) for r in wr), 2),
                          "top": [{"symbol": z["symbol"], "r": z["r"]} for z in wk[:3] if z["r"] > 0]})
            s = e
    return {"mode": mode, "label": label, "from": a.isoformat(), "to": (b - timedelta(days=1)).isoformat(),
            "prev": (a - timedelta(days=1)).isoformat(), "next": b.isoformat(), "is_current": a <= datetime.now(BRT).date() < b,
            "prev_label": plabel, "src": src, "tf": tf, "risk": round(risk, 2), "risk_label": risk_label,
            "totals": tot, "top": [z for z in ranked if z["r"] > 0][:10],
            "worst": sorted([z for z in ranked if z["r"] < 0], key=lambda z: z["r"])[:5],
            "all": ranked, "weeks": weeks}
