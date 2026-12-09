"""Analista local (sem IA paga): lê o gráfico do MT5 e monta a leitura completa do par.

Tudo é calculado com regras fixas sobre as velas reais — nada é inventado:
  • Contexto: tendência no D1 / H4 / tempo escolhido (média de 50 + estrutura de topos e fundos).
  • Estrutura: topos/fundos (fractais), quebra de estrutura (BOS) e mudança de caráter (CHoCH).
  • Liquidez: topos/fundos iguais e as máximas/mínimas do dia anterior (PDH/PDL).
  • FVG ainda não preenchidos, Volume Profile (POC, VAH, VAL) e região premium/desconto.
  • Zonas de COMPRA e VENDA com entrada, stop, alvos, risco/retorno e o LOTE para o risco escolhido.

Não é previsão garantida: são regiões técnicas e um checklist de confluências (quantas regras batem),
não uma probabilidade de acerto.
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

import mt5_connector as conn

FRACTAL = 2          # velas de cada lado para confirmar topo/fundo
LOOKBACK = 300       # velas do tempo escolhido


# ------------------------------------------------------------------ indicadores
def _atr(df: pd.DataFrame, n: int = 14) -> float:
    tr = pd.concat([df["high"] - df["low"], (df["high"] - df["close"].shift()).abs(),
                    (df["low"] - df["close"].shift()).abs()], axis=1).max(axis=1)
    return float(tr.rolling(n).mean().iloc[-1])


def _rsi(close: pd.Series, n: int = 14) -> float:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = up / dn.replace(0, np.nan)
    v = float((100 - 100 / (1 + rs)).iloc[-1])
    return 50.0 if math.isnan(v) else round(v, 1)


def _bias(df: pd.DataFrame) -> str:
    """ALTA / BAIXA / LATERAL pelo preço em relação à média de 50 e pela inclinação dela."""
    if len(df) < 55:
        return "LATERAL"
    ema = df["close"].ewm(span=50, adjust=False).mean()
    slope = ema.iloc[-1] - ema.iloc[-6]
    close = df["close"].iloc[-1]
    if close > ema.iloc[-1] and slope > 0:
        return "ALTA"
    if close < ema.iloc[-1] and slope < 0:
        return "BAIXA"
    return "LATERAL"


# ------------------------------------------------------------------ estrutura
def _swings(df: pd.DataFrame) -> tuple[list[dict], list[dict]]:
    highs, lows = [], []
    h, l = df["high"].values, df["low"].values
    for i in range(FRACTAL, len(df) - FRACTAL):
        win = slice(i - FRACTAL, i + FRACTAL + 1)
        if h[i] == h[win].max():
            highs.append({"i": i, "time": int(df["time"].iloc[i]), "price": float(h[i])})
        if l[i] == l[win].min():
            lows.append({"i": i, "time": int(df["time"].iloc[i]), "price": float(l[i])})
    return highs, lows


def _structure(df: pd.DataFrame, highs: list[dict], lows: list[dict]) -> dict:
    """Tendência pela sequência de topos/fundos e os rompimentos (BOS = a favor, CHoCH = virada)."""
    trend, events = "LATERAL", []
    pts = sorted([("H", s) for s in highs] + [("L", s) for s in lows], key=lambda x: x[1]["i"])
    last_h = last_l = None
    closes = df["close"].values
    broken = set()
    for kind, s in pts:
        if kind == "H":
            last_h = s
        else:
            last_l = s
        # procura o primeiro fechamento que rompe o último topo/fundo depois dele
        for ref, up in ((last_h, True), (last_l, False)):
            if ref is None or (ref["i"], up) in broken:
                continue
            after = closes[ref["i"] + 1: s["i"] + 1]
            hit = np.where(after > ref["price"])[0] if up else np.where(after < ref["price"])[0]
            if len(hit):
                broken.add((ref["i"], up))
                j = ref["i"] + 1 + int(hit[0])
                kind_ev = "BOS" if (up and trend == "ALTA") or (not up and trend == "BAIXA") else "CHoCH"
                trend = "ALTA" if up else "BAIXA"
                events.append({"time": int(df["time"].iloc[j]), "price": ref["price"], "type": kind_ev,
                               "dir": "UP" if up else "DOWN"})
    # rompimento ainda em aberto até a última vela
    for ref, up in ((last_h, True), (last_l, False)):
        if ref is None or (ref["i"], up) in broken:
            continue
        after = closes[ref["i"] + 1:]
        hit = np.where(after > ref["price"])[0] if up else np.where(after < ref["price"])[0]
        if len(hit):
            j = ref["i"] + 1 + int(hit[0])
            kind_ev = "BOS" if (up and trend == "ALTA") or (not up and trend == "BAIXA") else "CHoCH"
            trend = "ALTA" if up else "BAIXA"
            events.append({"time": int(df["time"].iloc[j]), "price": ref["price"], "type": kind_ev,
                           "dir": "UP" if up else "DOWN"})
    return {"trend": trend, "events": events[-6:]}


def _liquidity(highs: list[dict], lows: list[dict], atr: float, price: float) -> list[dict]:
    """Topos/fundos IGUAIS (stops acumulados) ainda não varridos."""
    out = []
    for group, side in ((highs[-40:], "acima"), (lows[-40:], "abaixo")):
        used = set()
        for a in range(len(group)):
            if a in used:
                continue
            cluster = [group[a]]
            for b in range(a + 1, len(group)):
                if abs(group[b]["price"] - group[a]["price"]) <= 0.12 * atr:
                    cluster.append(group[b]); used.add(b)
            if len(cluster) >= 2:
                lvl = max(c["price"] for c in cluster) if side == "acima" else min(c["price"] for c in cluster)
                if (side == "acima" and lvl > price) or (side == "abaixo" and lvl < price):
                    out.append({"price": lvl, "side": side, "touches": len(cluster),
                                "time": cluster[0]["time"], "label": f"Liquidez {side} ({len(cluster)} toques)"})
    above = sorted([x for x in out if x["side"] == "acima"], key=lambda x: x["price"])[:3]
    below = sorted([x for x in out if x["side"] == "abaixo"], key=lambda x: -x["price"])[:3]
    return above + below


def _fvgs(df: pd.DataFrame) -> list[dict]:
    """FVG (vazio de 3 velas) que o preço ainda NÃO preencheu por completo."""
    out = []
    h, l, t = df["high"].values, df["low"].values, df["time"].values
    for i in range(2, len(df)):
        if l[i] > h[i - 2]:                                   # FVG de alta
            bottom, top = h[i - 2], l[i]
            later = l[i + 1:]
            if not len(later) or later.min() > bottom:
                fill = 0 if not len(later) else max(0.0, (top - later.min()) / (top - bottom))
                out.append({"type": "ALTA", "top": float(top), "bottom": float(bottom), "time": int(t[i - 1]),
                            "filled": round(min(fill, 1.0) * 100)})
        if h[i] < l[i - 2]:                                   # FVG de baixa
            top, bottom = l[i - 2], h[i]
            later = h[i + 1:]
            if not len(later) or later.max() < top:
                fill = 0 if not len(later) else max(0.0, (later.max() - bottom) / (top - bottom))
                out.append({"type": "BAIXA", "top": float(top), "bottom": float(bottom), "time": int(t[i - 1]),
                            "filled": round(min(fill, 1.0) * 100)})
    return out[-8:]


def _volume_profile(df: pd.DataFrame, bins: int = 40) -> dict:
    sub = df.tail(150)
    lo, hi = float(sub["low"].min()), float(sub["high"].max())
    edges = np.linspace(lo, hi, bins + 1)
    hist = np.zeros(bins)
    for hgh, lw, vol in zip(sub["high"].values, sub["low"].values, sub["tick_volume"].values):
        a = max(0, min(bins - 1, int((lw - lo) / (hi - lo + 1e-12) * bins)))
        b = max(0, min(bins - 1, int((hgh - lo) / (hi - lo + 1e-12) * bins)))
        hist[a:b + 1] += vol / (b - a + 1)                    # volume espalhado no corpo da vela
    poc = int(hist.argmax())
    total, inside = hist.sum(), hist[poc]
    a = b = poc
    while inside < 0.70 * total and (a > 0 or b < bins - 1):  # área de valor (70% do volume)
        nxt_a = hist[a - 1] if a > 0 else -1
        nxt_b = hist[b + 1] if b < bins - 1 else -1
        if nxt_b >= nxt_a:
            b += 1; inside += hist[b]
        else:
            a -= 1; inside += hist[a]
    mid = lambda k: float((edges[k] + edges[k + 1]) / 2)
    return {"poc": mid(poc), "vah": float(edges[b + 1]), "val": float(edges[a])}


# ------------------------------------------------------------------ lote e planos
def lot_for(specs: dict, entry: float, sl: float, balance: float, risk_pct: float) -> dict:
    risk_usd = balance * risk_pct / 100.0
    dist = abs(entry - sl)
    if dist <= 0 or not specs.get("tick_size") or not specs.get("tick_value"):
        return {"lot": 0.0, "risk_usd": 0.0}
    loss_per_lot = dist / specs["tick_size"] * specs["tick_value"]
    raw = risk_usd / loss_per_lot
    step = specs["vol_step"] or 0.01
    lot = math.floor(raw / step) * step
    lot = max(specs["vol_min"], min(specs["vol_max"], lot))
    return {"lot": round(lot, 2), "risk_usd": round(lot * loss_per_lot, 2), "below_min": raw < specs["vol_min"]}


MIN_RR = 1.5


def _plan(side: str, zone: dict, targets: list[float], atr: float, specs: dict, balance: float,
          risk_pct: float, digits: int) -> dict:
    buy = side == "COMPRA"
    entry = zone["top"] if buy else zone["bottom"]           # entrada na borda mais próxima do preço
    sl = (zone["bottom"] - 0.3 * atr) if buy else (zone["top"] + 0.3 * atr)
    # stop nunca menor que 1 ATR nem que 3x o spread (stop "de 1 pip" é irreal e infla o lote)
    min_dist = max(1.0 * atr, 3 * specs["spread_points"] * specs["point"])
    if abs(entry - sl) < min_dist:
        sl = entry - min_dist if buy else entry + min_dist
    risk = abs(entry - sl)
    tgts = sorted({t for t in targets if (t > entry if buy else t < entry)}, reverse=not buy)
    # 1º alvo: a liquidez mais próxima que pague pelo menos 1:1.5; sem nenhuma, 2R
    tp1 = next((t for t in tgts if abs(t - entry) >= MIN_RR * risk), entry + (2 * risk if buy else -2 * risk))
    tp2 = next((t for t in tgts if abs(t - entry) >= abs(tp1 - entry) * 1.4),
               entry + (max(3 * risk, abs(tp1 - entry) * 1.5) if buy else -max(3 * risk, abs(tp1 - entry) * 1.5)))
    if abs(tp1 - entry) > 4 * risk:      # liquidez longe demais para 1º alvo: 2R primeiro, ela vira o 2º
        far = tp1
        tp1 = entry + (2 * risk if buy else -2 * risk)
        tp2 = far if abs(far - entry) <= 8 * risk else entry + (3 * risk if buy else -3 * risk)
    r = lambda v: round(float(v), digits)
    sizing = lot_for(specs, entry, sl, balance, risk_pct)
    return {"side": side, "zone": {"top": r(zone["top"]), "bottom": r(zone["bottom"])}, "zone_label": zone["label"],
            "entry": r(entry), "sl": r(sl), "tp1": r(tp1), "tp2": r(tp2),
            "rr1": round(abs(tp1 - entry) / risk, 2) if risk else 0, "rr2": round(abs(tp2 - entry) / risk, 2) if risk else 0,
            **sizing}


def _pick_zone(price: float, atr: float, fvgs, vp, swings, pd_level, buy: bool) -> dict | None:
    """Zona mais próxima do lado certo, priorizando onde várias referências se juntam."""
    cands = []
    for f in fvgs:
        if f["type"] == ("ALTA" if buy else "BAIXA"):
            cands.append({"top": f["top"], "bottom": f["bottom"], "label": f"FVG de {f['type'].lower()}", "w": 2})
    for name, lvl in (("POC", vp["poc"]), ("VAL" if buy else "VAH", vp["val"] if buy else vp["vah"]),
                      ("Mínima de ontem" if buy else "Máxima de ontem", pd_level)):
        if lvl:
            cands.append({"top": lvl + 0.25 * atr, "bottom": lvl - 0.25 * atr, "label": name, "w": 1})
    for s in swings[-6:]:
        cands.append({"top": s["price"] + (0.15 if buy else 0.35) * atr, "bottom": s["price"] - (0.35 if buy else 0.15) * atr,
                      "label": "Fundo anterior" if buy else "Topo anterior", "w": 1})
    side_ok = [c for c in cands if (c["top"] < price if buy else c["bottom"] > price)]
    if not side_ok:
        return None
    for c in side_ok:   # confluência: quantas outras referências encostam nesta zona
        c["conf"] = sum(1 for o in side_ok if o is not c and o["bottom"] <= c["top"] + 0.2 * atr
                        and o["top"] >= c["bottom"] - 0.2 * atr)
        c["dist"] = (price - c["top"]) if buy else (c["bottom"] - price)
    near = [c for c in side_ok if c["dist"] <= 4 * atr] or side_ok
    best = max(near, key=lambda c: (c["w"] + c["conf"], -c["dist"]))
    extras = [o["label"] for o in side_ok if o is not best and o["bottom"] <= best["top"] + 0.2 * atr
              and o["top"] >= best["bottom"] - 0.2 * atr and o["label"] != best["label"]]
    extras = list(dict.fromkeys(extras))
    label = best["label"] + (" + " + " + ".join(extras) if extras else "")
    top, bottom = best["top"], best["bottom"]
    if top - bottom > 1.0 * atr:          # zona larga (FVG grande): usa só a parte mais perto do preço
        if buy:
            bottom = top - 1.0 * atr
        else:
            top = bottom + 1.0 * atr
    return {"top": top, "bottom": bottom, "label": label, "confluences": 1 + len(extras)}


def _daily_from_h4(h4: pd.DataFrame) -> pd.DataFrame:
    """Monta velas diárias a partir das de 4h, no dia do SERVIDOR da corretora (igual ao D1 do MT5)."""
    if h4.empty:
        return h4
    day = ((h4["time"] + conn.server_offset()) // 86400).to_numpy()     # array (não Series): o pandas agrupa mais rápido
    g = h4.groupby(day, sort=True)
    return pd.DataFrame({"time": g["time"].first(), "open": g["open"].first(), "high": g["high"].max(),
                         "low": g["low"].min(), "close": g["close"].last(),
                         "tick_volume": g["tick_volume"].sum()}).reset_index(drop=True)


# ------------------------------------------------------------------ análise completa
def analyze(symbol: str, tf: str = "M15", balance: float = 10000.0, risk_pct: float = 0.5, frames=None) -> dict:
    """``frames=(df, h4_all, specs)`` permite analisar um momento do PASSADO (refazer o histórico do dia)."""
    if frames is not None:
        df, h4_all, specs = frames
    else:
        df = conn.get_candles(symbol, tf, LOOKBACK)
    if df.empty or len(df) < 60:
        raise ValueError(f"Sem velas suficientes de {symbol} em {tf} no MT5")
    # o diário vem das velas de 4h (o MT5 demora até 30 s para entregar o D1 de um ativo na 1ª vez;
    # o H4 sai em ~0,1 s). Mesmo resultado: máxima/mínima de ontem e tendência do diário.
    if frames is None:
        h4_all = conn.get_candles(symbol, "H4", 400)
    d1 = _daily_from_h4(h4_all)
    h4 = h4_all.tail(120).reset_index(drop=True)
    if frames is None:
        specs = conn.get_symbol_specs(symbol)
    digits = int(specs["digits"])
    price = float(df["close"].iloc[-1])
    atr = _atr(df)
    highs, lows = _swings(df)
    structure = _structure(df, highs, lows)
    liq = _liquidity(highs, lows, atr, price)
    fvgs = _fvgs(df)
    vp = _volume_profile(df)
    pdh = float(d1["high"].iloc[-2]) if len(d1) > 2 else None
    pdl = float(d1["low"].iloc[-2]) if len(d1) > 2 else None
    bias = {"D1": _bias(d1), "H4": _bias(h4), tf: _bias(df)}
    rsi = _rsi(df["close"])

    # faixa atual (último topo e último fundo relevantes) → premium (caro) / desconto (barato)
    rng_hi = max([s["price"] for s in highs[-5:]] or [float(df["high"].tail(50).max())])
    rng_lo = min([s["price"] for s in lows[-5:]] or [float(df["low"].tail(50).min())])
    eq = (rng_hi + rng_lo) / 2
    pos = (price - rng_lo) / (rng_hi - rng_lo) if rng_hi > rng_lo else 0.5
    region = "PREMIUM (caro)" if pos > 0.55 else ("DESCONTO (barato)" if pos < 0.45 else "EQUILÍBRIO (meio)")

    # máxima/mínima de ontem NÃO entram na análise (backtest A/B: sem elas rendeu um pouco mais).
    # Ficam só em "levels" para a camada "Ontem" do gráfico. Para voltar: _backup_antes_sem_ontemnalyst_engine.py
    up_targets = [s["price"] for s in highs[-12:]] + [x["price"] for x in liq if x["side"] == "acima"]
    dn_targets = [s["price"] for s in lows[-12:]] + [x["price"] for x in liq if x["side"] == "abaixo"]
    buy_zone = _pick_zone(price, atr, fvgs, vp, lows, None, True)
    sell_zone = _pick_zone(price, atr, fvgs, vp, highs, None, False)
    buy = _plan("COMPRA", buy_zone, up_targets, atr, specs, balance, risk_pct, digits) if buy_zone else None
    sell = _plan("VENDA", sell_zone, dn_targets, atr, specs, balance, risk_pct, digits) if sell_zone else None

    def checklist(side: str, zone: dict | None) -> list[dict]:
        up = side == "COMPRA"
        want = "ALTA" if up else "BAIXA"
        return [
            {"ok": bias["D1"] == want, "text": f"Diário em {bias['D1']}"},
            {"ok": bias["H4"] == want, "text": f"H4 em {bias['H4']}"},
            {"ok": structure["trend"] == want, "text": f"Estrutura do {tf} em {structure['trend']}"},
            {"ok": (pos < 0.5) if up else (pos > 0.5), "text": f"Preço em {region}"},
            {"ok": bool(zone and zone["confluences"] >= 2), "text": f"Zona com {zone['confluences'] if zone else 0} referência(s)"},
            {"ok": (rsi < 65) if up else (rsi > 35), "text": f"RSI {rsi} sem exagero contra"},
        ]

    for plan in (buy, sell):
        if plan:
            plan["checklist"] = checklist(plan["side"], buy_zone if plan["side"] == "COMPRA" else sell_zone)
            plan["score"] = sum(c["ok"] for c in plan["checklist"])
            plan["distance_atr"] = round(abs(price - plan["entry"]) / atr, 1) if atr else 0

    # veredito
    scores = {"COMPRA": buy["score"] if buy else -1, "VENDA": sell["score"] if sell else -1}
    best = max(scores, key=scores.get)
    best_plan = buy if best == "COMPRA" else sell
    if best_plan is None or scores[best] < 3 or abs(scores["COMPRA"] - scores["VENDA"]) < 1:
        verdict = {"action": "ESPERAR", "headline": "Sem lado claro agora: espere o preço chegar numa das zonas",
                   "color": "amber"}
    else:
        verdict = {"action": best, "color": "green" if best == "COMPRA" else "red",
                   "headline": f"Preferência de {best}: aguarde o preço na zona {best_plan['zone']['bottom']}–"
                               f"{best_plan['zone']['top']} ({best_plan['zone_label']})"}
        if region.startswith("EQUILÍBRIO"):
            verdict["headline"] += " — preço no meio da faixa, não entre no meio"

    narrative = _narrative(symbol, tf, price, bias, structure, region, rsi, atr, vp, pdh, pdl, liq, fvgs, buy, sell,
                           verdict, digits)
    r = lambda v: None if v is None else round(float(v), digits)
    return {
        "symbol": symbol, "tf": tf, "price": r(price), "bid": specs["bid"], "ask": specs["ask"],
        "spread_points": specs["spread_points"], "digits": digits, "atr": r(atr), "rsi": rsi,
        "bias": bias, "structure": structure, "region": region, "range": {"high": r(rng_hi), "low": r(rng_lo), "eq": r(eq)},
        "levels": {"poc": r(vp["poc"]), "vah": r(vp["vah"]), "val": r(vp["val"]), "pdh": r(pdh), "pdl": r(pdl)},
        "liquidity": [dict(x, price=r(x["price"])) for x in liq],
        "fvgs": [dict(f, top=r(f["top"]), bottom=r(f["bottom"])) for f in fvgs],
        "swings": {"highs": [dict(s, price=r(s["price"])) for s in highs[-8:]],
                   "lows": [dict(s, price=r(s["price"])) for s in lows[-8:]]},
        "plans": {"buy": buy, "sell": sell}, "verdict": verdict, "narrative": narrative,
        "risk": {"balance": balance, "risk_pct": risk_pct, "risk_usd": round(balance * risk_pct / 100, 2)},
        "candles": [{"time": int(t), "open": float(o), "high": float(h), "low": float(l), "close": float(c)}
                    for t, o, h, l, c in zip(df["time"], df["open"], df["high"], df["low"], df["close"])],
    }


def _narrative(symbol, tf, price, bias, structure, region, rsi, atr, vp, pdh, pdl, liq, fvgs, buy, sell, verdict, digits):
    f = lambda v: f"{v:.{digits}f}" if v is not None else "—"
    lines = [
        f"{symbol} está em {f(price)}. No diário a tendência é de {bias['D1']}, no H4 de {bias['H4']} e no "
        f"{tf} a estrutura está em {structure['trend']}.",
    ]
    if structure["events"]:
        ev = structure["events"][-1]
        what = "quebra de estrutura (BOS), confirmando o movimento" if ev["type"] == "BOS" else \
            "mudança de caráter (CHoCH), primeiro sinal de virada"
        lines.append(f"O último evento foi uma {what} para {'cima' if ev['dir'] == 'UP' else 'baixo'} em {f(ev['price'])}.")
    lines.append(f"O preço está na região de {region} da faixa atual. RSI em {rsi}; o tamanho médio de vela (ATR) é {f(atr)}.")
    lines.append(f"Volume: o preço mais negociado (POC) é {f(vp['poc'])}; a área de valor vai de {f(vp['val'])} a {f(vp['vah'])}.")
    above = [x for x in liq if x["side"] == "acima"]
    below = [x for x in liq if x["side"] == "abaixo"]
    if above or below:
        parts = []
        if above:
            parts.append(f"acima em {f(min(x['price'] for x in above))}")
        if below:
            parts.append(f"abaixo em {f(max(x['price'] for x in below))}")
        lines.append("Há stops acumulados (topos/fundos iguais) " + " e ".join(parts) + ": o preço costuma buscar essas regiões.")
    open_fvg = [x for x in fvgs if x["filled"] < 100]
    if open_fvg:
        x = open_fvg[-1]
        lines.append(f"Último FVG de {x['type'].lower()} em aberto: {f(x['bottom'])}–{f(x['top'])} ({x['filled']}% preenchido).")
    for p in (buy, sell):
        if p:
            lines.append(f"{p['side']}: zona {f(p['zone']['bottom'])}–{f(p['zone']['top'])} ({p['zone_label']}). Entrada "
                         f"{f(p['entry'])}, stop {f(p['sl'])}, alvos {f(p['tp1'])} (1:{p['rr1']}) e {f(p['tp2'])} "
                         f"(1:{p['rr2']}). Lote {p['lot']} arrisca US$ {p['risk_usd']}. Confluências {p['score']}/6.")
    lines.append(verdict["headline"] + ".")
    return lines
