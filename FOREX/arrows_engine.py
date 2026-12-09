"""Setas O.B (ESTUDO) — módulo separado do analista.

Ideia: só dá seta quando o preço TOCA uma zona do analista (com confluências) e a vela mostra REJEIÇÃO
(pavio grande contra a zona e fechamento de volta para fora dela). A seta vale para a(s) próxima(s) vela(s):
  ▼ = tocou a zona de VENDA e rejeitou  ·  ▲ = tocou a zona de COMPRA e rejeitou.

Resultado de cada seta (como na binária): entrada no fechamento da vela do sinal; ganha se, depois de
1 / 3 / 5 velas, o fechamento estiver a favor; igual = empate. O replay nunca olha o futuro: em cada vela o
analista vê só as velas que já tinham fechado.

Para DESFAZER este recurso: apague este arquivo e restaure app.py/analista.html da pasta _backup_antes_setas.
"""

from __future__ import annotations

import threading
import time

import analyst_engine
import mt5_connector as conn

TF_SEC = {"M1": 60, "M5": 300, "M15": 900}
EXPIRIES = (1, 2, 3, 5)
# VERSÃO 2 (melhoria proposta pelo analista com o replay de 3.130 setas, 10 pares, 72 h de M1):
#   só das 04h às 17h (Brasília) · score >= 5 · vela anterior vindo contra (impulso até a zona) ·
#   ignora rejeição em vela gigante (> 2x a média) · duração 2, 3 ou 5 velas (1 vela é quase moeda: 48%).
# VERSÃO 3 (03/12, estudo de 72h · 14 pares · 6.150 rejeições): o "impulso" atrapalhava e 04h-09h acertava 49%.
#   Sem impulso + só 09h-17h: 337 setas (antes 316), 59,5% na de 3 velas (antes 55,2%), as duas metades do teste
#   acima de 58% e 59% mesmo entrando 1 vela depois. Para voltar à v2: _backup_antes_ob_v3/arrows_engine.py
HOURS_OK = (9, 17)
REQUIRE_IMPULSE = False
MIN_SCORE_V2 = 5
MAX_RANGE_ATR = 2.0
DURATIONS = (2, 3, 5)              # a duração indicada é a que mais acertou nesse par nas últimas setas
EXCLUDE = ("XAUUSD",)   # ouro: 21% de acerto em 25 setas (teste 03/12) → sem setas O.B
COOLDOWN = 3            # velas sem nova seta depois de uma seta
STEP = 2                # recalcula as zonas a cada 2 velas (rápido e sem olhar o futuro)
_cache: dict = {}
_lock = threading.Lock()


def _hour(t: int) -> int:
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.fromtimestamp(t, ZoneInfo("America/Sao_Paulo")).hour


def _signal(bars: list[dict], i: int, a: dict, min_score: int, pref: bool = True) -> dict | None:
    bar = bars[i]
    o, h, l, c = bar["open"], bar["high"], bar["low"], bar["close"]
    rng = h - l
    if rng <= 0 or i < 15:
        return None
    if not (HOURS_OK[0] <= _hour(bar["time"]) < HOURS_OK[1]):         # fora de Londres/NY ela mais erra
        return None
    atr = sum(b["high"] - b["low"] for b in bars[i - 14:i]) / 14
    if atr and rng > MAX_RANGE_ATR * atr:                              # vela gigante: rejeição engana (37%)
        return None
    prev = bars[i - 1]
    min_score = max(min_score, MIN_SCORE_V2)
    for key, side in (("sell", "VENDA"), ("buy", "COMPRA")):
        p = a["plans"].get(key)
        if not p or p["score"] < min_score:
            continue
        # O.B (binária) NÃO tem spread: o filtro de spread do forex não vale aqui. Se o analista barrou só pelo filtro,
        # o lado original continua valendo para a seta (teste 03/12: o filtro cortava pares de 58-71% sem ganhar nada).
        act = a["verdict"]["action"]
        if act == "ESPERAR" and a["verdict"].get("blocked"):
            act = a["verdict"]["blocked"]["side"]
        if pref and act != side:                              # só a favor do veredito do analista (melhor versão no teste)
            continue
        z = p["zone"]
        impulse = prev["close"] > prev["open"] if side == "VENDA" else prev["close"] < prev["open"]   # chegou com força
        if REQUIRE_IMPULSE and not impulse:
            continue
        if side == "VENDA":
            wick = h - max(o, c)
            ok = h >= z["bottom"] and wick >= .4 * rng and c < z["bottom"] and (c - l) <= .6 * rng
        else:
            wick = min(o, c) - l
            ok = l <= z["top"] and wick >= .4 * rng and c > z["top"] and (h - c) <= .6 * rng
        if ok:
            return {"dir": "DOWN" if side == "VENDA" else "UP", "zone_label": p["zone_label"], "score": p["score"],
                    "zone": z, "wick_pct": round(wick / rng * 100)}
    return None


def _outcome(arrow: dict, bars: list[dict], idx: int) -> None:
    """Preenche o resultado em 1/3/5 velas (WIN / LOSS / EMPATE / None se ainda não fechou)."""
    entry = arrow["price"]
    for k in EXPIRIES:
        j = idx + k
        if j >= len(bars):
            arrow[f"r{k}"] = None
            continue
        close = bars[j]["close"]
        if abs(close - entry) < 1e-12:
            arrow[f"r{k}"] = "EMPATE"
        else:
            arrow[f"r{k}"] = "WIN" if (close < entry) == (arrow["dir"] == "DOWN") else "LOSS"


def scan(symbol: str, tf: str = "M1", hours: float = 24, min_score: int = 3, pref: bool = True) -> dict:
    """Setas das últimas `hours` horas (replay sem olhar o futuro) + placar por expiração."""
    tfs = TF_SEC.get(tf, 60)
    if symbol in EXCLUDE:
        return {"symbol": symbol, "tf": tf, "arrows": [], "stats": {}, "total": 0, "excluded": True,
                "note": f"{symbol} fora das setas O.B: no estudo acertou só 21% (rejeição no ouro engana)"}
    n_new = int(hours * 3600 / tfs)
    key = ("v3", symbol, tf, min_score, pref)
    df_all = conn.get_candles(symbol, tf, analyst_engine.LOOKBACK + n_new + 10)
    h4_all = conn.get_candles(symbol, "H4", 400)
    specs = conn.get_symbol_specs(symbol)
    if df_all.empty or len(df_all) < 80:
        return {"symbol": symbol, "tf": tf, "arrows": [], "stats": {}, "note": "sem velas"}
    bars = [{"time": int(t), "open": float(o), "high": float(h), "low": float(l), "close": float(c)}
            for t, o, h, l, c in zip(df_all["time"], df_all["open"], df_all["high"], df_all["low"], df_all["close"])]
    now = int(time.time())
    last_closed = len(bars) - 1 if bars[-1]["time"] + tfs <= now else len(bars) - 2      # a última pode estar aberta
    with _lock:
        c = _cache.get(key)
        arrows = [dict(x) for x in c["arrows"]] if c else []
        done_t = c["done_t"] if c else 0
        cool_t = c["cool_t"] if c else 0
    first_t = bars[last_closed]["time"] - n_new * tfs
    a = None
    for i in range(analyst_engine.LOOKBACK, last_closed + 1):
        t = bars[i]["time"]
        if t <= done_t or t < first_t:
            continue
        if a is None or i % STEP == 0:
            df = df_all.iloc[: i + 1].tail(analyst_engine.LOOKBACK).reset_index(drop=True)
            h4 = h4_all[h4_all["time"] + 14400 <= t + tfs].reset_index(drop=True)
            try:
                a = analyst_engine.analyze(symbol, tf, frames=(df, h4, specs))
            except Exception:  # noqa: BLE001
                continue
        if t < cool_t:
            continue
        sig = _signal(bars, i, a, min_score, pref)
        if sig:
            arrows.append(dict(sig, time=t, price=bars[i]["close"], digits=int(specs["digits"])))
            cool_t = t + (COOLDOWN + 1) * tfs
    idx = {b["time"]: i for i, b in enumerate(bars)}
    arrows = [x for x in arrows if x["time"] >= first_t]
    for x in arrows:
        if x["time"] in idx and any(x.get(f"r{k}") is None for k in EXPIRIES):
            _outcome(x, bars[: last_closed + 1], idx[x["time"]])
    with _lock:
        _cache[key] = {"arrows": arrows, "done_t": bars[last_closed]["time"], "cool_t": cool_t}
    stats = {}
    for k in EXPIRIES:
        res = [x.get(f"r{k}") for x in arrows if x.get(f"r{k}")]
        w, l_ = res.count("WIN"), res.count("LOSS")
        stats[f"m{k}"] = {"win": w, "loss": l_, "draw": res.count("EMPATE"), "rate": round(w / (w + l_) * 100, 1) if w + l_ else None}
    # duração indicada: a de 2/3/5 velas que mais acertou nesse par (com pelo menos 15 setas nas últimas 72 h); sem dados, 3 velas (melhor no estudo geral)
    cand = [(stats[f"m{k}"]["rate"], k) for k in DURATIONS if stats[f"m{k}"]["rate"] is not None and stats[f"m{k}"]["win"] + stats[f"m{k}"]["loss"] >= 15]
    best = max(cand)[1] if cand else 3
    mins = TF_SEC.get(tf, 60) // 60
    for x in arrows:
        x["exp"] = best; x["exp_min"] = best * mins; x["rb"] = x.get(f"r{best}")
    h0 = bars[last_closed]["time"]
    return {"symbol": symbol, "tf": tf, "hours": hours, "min_score": max(min_score, MIN_SCORE_V2), "pref": pref, "arrows": arrows,
            "stats": stats, "total": len(arrows), "last_bar": h0, "best_exp": best, "best_min": best * mins,
            "window": f"{HOURS_OK[0]:02d}h às {HOURS_OK[1]:02d}h", "in_window": HOURS_OK[0] <= _hour(h0 + TF_SEC.get(tf, 60)) < HOURS_OK[1],
            "version": 3}
