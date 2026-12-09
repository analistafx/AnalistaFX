"""Laboratório do plano de ação: testa correções nas entradas REAIS do analista, vela a vela (M1), sem olhar o futuro.

Cada ação ataca uma causa de loss do relatório. O teste refaz todas as entradas fechadas dos últimos dias com a regra
nova e compara com o que aconteceu de verdade (mesma simulação para os dois lados, para ser justo).
Decisão:  APROVADA  = rende mais por entrada, não derruba o saldo e melhora na maioria dos dias
          PROMISSORA = melhora no total, mas ainda não em dias suficientes
          REPROVADA  = não melhora

Nada aqui muda o analista sozinho: o laboratório só mostra o que funcionaria. Aplicar é uma decisão sua.
Para DESFAZER: apague este arquivo (o relatório continua funcionando sem ele).
"""

from __future__ import annotations

import bisect
import threading
import time
from datetime import datetime

import learning
import mt5_connector as conn
import tracker

BRT = tracker.BRT
TF_SEC = tracker.TF_SEC
HOLD = tracker.EXPIRE_BARS
_CACHE: dict = {"at": 0, "data": None}
_RUN = threading.Lock()
EVERY = 3600          # refaz o laboratório a cada 1 hora (entra o que aconteceu de novo)
MODE = "segura"       # base = gestão APLICADA em 01/12: no alvo 1 o stop vai para a entrada e segura até o alvo 2
APPLIED = {"segura": "01/12/2026"}
APPLIED_AT = 1796146612           # 01/12/2026 14:36 (Brasília): a partir daqui as ordens do PEGUEI usam a gestão nova


# ------------------------------------------------------------------ simulação de uma entrada
def _sim(t: dict, bars: list, be_at=None, partial_at=None, tp1_only=False, tp_scale=1.0, entry=None, start=None, mode=None):
    """Devolve o R da entrada (ou None se não deu para simular). Stop conta primeiro na mesma vela (conservador);
    na vela da entrada o alvo não conta. O que acontece DEPOIS do alvo 1 depende do modo de gestão:
      "rastreador": se chegar no alvo 2 → alvo 2; se voltar na entrada → alvo 1 (é como o histórico conta; otimista)
      "tudo":       fecha tudo no alvo 1
      "segura":     no alvo 1 o stop vai para a entrada e segura até o alvo 2 (volta → 0)
      "metade":     fecha metade no alvo 1, o resto com stop na entrada até o alvo 2
    Se o tempo acabar com a entrada aberta, sai no preço de fechamento da última vela."""
    mode = "tudo" if tp1_only else (mode or MODE)
    sell = t["side"] == "VENDA"
    d = -1 if sell else 1
    e = entry if entry is not None else t["entry"]
    risk = abs(e - t["sl"])
    if risk <= 0:
        return None
    rr1 = (t["tp1"] - e) * d / risk * tp_scale
    rr2 = (t["tp2"] - e) * d / risk
    if rr1 <= 0:
        return None
    t0 = start if start is not None else t["opened_at"]
    times = bars["t"]
    i = bisect.bisect_left(times, t0)
    end = t0 + HOLD * TF_SEC.get(t["tf"], 900)
    stop_r, locked, pos, alvo1, arm_next, last = -1.0, 0.0, 1.0, False, None, 0.0
    for j in range(i, len(times)):
        bt = times[j]
        if bt > end:
            break
        hi, lo = bars["h"][j], bars["l"][j]
        best = ((hi - e) if not sell else (e - lo)) / risk
        worst = ((lo - e) if not sell else (e - hi)) / risk
        last = (bars["c"][j] - e) * d / risk
        if arm_next is not None:
            stop_r = max(stop_r, arm_next); arm_next = None
        if not alvo1:
            if worst <= stop_r:
                return locked + pos * stop_r
            if bt == t0:
                if be_at is not None and best >= be_at:
                    arm_next = 0.0
                continue
            if best >= rr1:
                if mode == "tudo":
                    return locked + pos * rr1
                alvo1 = True
                if mode == "metade":
                    locked += pos * .5 * rr1; pos *= .5
                if best >= rr2:
                    return locked + pos * rr2
                stop_r = 0.0
                continue
            if partial_at is not None and pos == 1.0 and best >= partial_at:
                locked += .5 * partial_at; pos = .5; arm_next = 0.0
            if be_at is not None and best >= be_at:
                arm_next = 0.0
        else:
            if best >= rr2:
                return locked + pos * rr2
            if worst <= 0:
                return locked + pos * (rr1 if mode == "rastreador" else 0.0)
    if alvo1 and mode == "rastreador":
        return locked + pos * rr1
    if mode == "rastreador":
        return locked
    return locked + pos * max(stop_r, last)


def _confirm(t: dict, bars: list, wait=3, mode=None):
    """Gatilho com confirmação: depois do toque, espera uma vela do tempo da entrada FECHAR a favor
    (de volta para fora da zona). Entra no fechamento dela, com o mesmo stop e os mesmos alvos.
    Se o stop vier antes da confirmação → a entrada nem acontece (loss evitado)."""
    sell = t["side"] == "VENDA"
    tf = TF_SEC.get(t["tf"], 900)
    t0 = t["opened_at"]
    b0 = t0 - t0 % tf
    times = bars["t"]
    for k in range(wait):
        cs, ce = b0 + k * tf, b0 + (k + 1) * tf
        i, j = bisect.bisect_left(times, max(cs, t0)), bisect.bisect_left(times, ce)
        if i >= j:
            return None
        o = bars["o"][bisect.bisect_left(times, cs)]
        for x in range(i, j):
            if (bars["h"][x] >= t["sl"]) if sell else (bars["l"][x] <= t["sl"]):
                return "skip"
        c = bars["c"][j - 1]
        ok = (c < t["entry"] and c < o) if sell else (c > t["entry"] and c > o)
        if ok:
            if (c <= t["tp1"]) if sell else (c >= t["tp1"]):
                return "skip"
            return _sim(t, bars, entry=c, start=ce, mode=mode)
    return "skip"


# ------------------------------------------------------------------ as ações do plano
ACTIONS = [
    {"key": "tudo", "cause": "devolveu", "titulo": "Como era antes: fechar tudo no alvo 1",
     "faz": "A gestão antiga, para comparar: a ordem fechava tudo no alvo 1.",
     "run": lambda t, b: _sim(t, b, mode="tudo")},
    {"key": "metade", "cause": "devolveu", "titulo": "No alvo 1, realizar metade e segurar o resto",
     "faz": "Fecha 50% no alvo 1; a outra metade vai com stop na entrada até o alvo 2.",
     "run": lambda t, b: _sim(t, b, mode="metade")},
    {"key": "be1", "cause": "devolveu", "titulo": "Proteger no +1R (stop na entrada antes do alvo)",
     "faz": "Quando a entrada chegar a +1R a favor, o stop vai para a entrada. Se voltar, sai no zero a zero em vez de tomar stop.",
     "run": lambda t, b: _sim(t, b, be_at=1.0)},
    {"key": "tp_near", "cause": "quase", "titulo": "Alvo 1 mais perto (70% do caminho)",
     "faz": "O alvo 1 fica a 70% da distância atual, porque muitos stops chegaram perto do alvo e voltaram.",
     "run": lambda t, b: _sim(t, b, tp_scale=.7)},
    {"key": "confirm", "cause": "rapido", "titulo": "Gatilho com confirmação (vela de rejeição)",
     "faz": "Não entra no toque da zona: espera uma vela fechar a favor, de volta para fora da zona (até 3 velas). Se o stop vier antes, a entrada nem acontece.",
     "run": _confirm},
    {"key": "conf2", "cause": "rapido", "titulo": "Só zonas com 2 ou mais confluências",
     "faz": "Só entra quando a zona junta pelo menos dois motivos (ex.: FVG + Topo anterior). Zona sozinha fica de fora.",
     "filter": lambda t: "+" in (t.get("zone_label") or "")},
    {"key": "score5", "cause": "contra", "titulo": "Só nota 5/6 ou mais",
     "faz": "Só entra quando a nota da entrada for 5 ou 6.",
     "filter": lambda t: (t.get("score") or 0) >= 5},
]


def _bars(symbols, since):
    out = {}
    n = int(min(99000, (time.time() - since) / 60 + 200))
    for s in symbols:
        try:
            conn.FAST.on = True                       # BAIXA prioridade: espera a tela (gráfico/preço) e nunca a atrasa
            try:
                df = conn.get_candles(s, "M1", n)
            finally:
                conn.FAST.on = False
            time.sleep(0.05)
            df = df[df["time"] >= since - 120]
            out[s] = {"t": df["time"].astype(int).tolist(), "o": df["open"].astype(float).tolist(), "h": df["high"].astype(float).tolist(),
                      "l": df["low"].astype(float).tolist(), "c": df["close"].astype(float).tolist()}
        except Exception:  # noqa: BLE001
            pass
    return out


def _stats(vals):
    n = len(vals)
    R = sum(vals)
    return {"n": n, "win": sum(v > 0.05 for v in vals), "r": round(R, 2), "exp": round(R / n, 3) if n else None,
            "rate": round(sum(v > 0.05 for v in vals) / n * 100, 1) if n else None}


def run(days: int = 30) -> dict:
    with _RUN:
        since = int(time.time()) - days * 86400
        trades = [r for r in learning._auto_rows(since) if r["status"] == "FECHADA"]
        bars = _bars(sorted({t["symbol"] for t in trades}), min((t["opened_at"] for t in trades), default=since))
        trades = [t for t in trades if t["symbol"] in bars and bars[t["symbol"]]["t"] and bars[t["symbol"]]["t"][0] <= t["opened_at"]]
        day = lambda t: datetime.fromtimestamp(t["opened_at"], BRT).strftime("%d/%m")
        base = {}
        for t in trades:
            v = _sim(t, bars[t["symbol"]])
            if v is not None:
                base[t["id"]] = v
        trades = [t for t in trades if t["id"] in base]
        days_all = sorted({day(t) for t in trades}, key=lambda d: d[3:] + d[:2])
        big_days = [d for d in days_all if sum(day(t) == d for t in trades) >= 20]
        B = _stats(list(base.values()))
        out = []
        for a in ACTIONS:
            res, by_day_new, by_day_old = [], {}, {}
            for n_, t in enumerate(trades):
                if n_ % 25 == 24:
                    time.sleep(0.002)                 # cede a vez para a tela
                if "filter" in a:
                    v = base[t["id"]] if a["filter"](t) else None
                else:
                    v = a["run"](t, bars[t["symbol"]])
                    v = None if v in (None, "skip") else v
                by_day_old.setdefault(day(t), []).append(base[t["id"]])
                if v is not None:
                    res.append(v); by_day_new.setdefault(day(t), []).append(v)
            S = _stats(res)
            better = []
            for d in big_days:
                old = sum(by_day_old.get(d, [])) / max(1, len(by_day_old.get(d, [])))
                new_l = by_day_new.get(d, [])
                new = sum(new_l) / len(new_l) if new_l else 0
                better.append({"day": d, "old": round(old, 3), "new": round(new, 3), "ok": new > old})
            n_ok = sum(b["ok"] for b in better)
            gain = (S["exp"] or 0) - (B["exp"] or 0)
            if gain >= .05 and S["r"] >= B["r"] * .9 and big_days and n_ok >= max(2, round(len(big_days) * .6)):
                verdict = "APROVADA"
            elif gain > 0 and S["r"] >= B["r"] * .8:
                verdict = "PROMISSORA"
            else:
                verdict = "REPROVADA"
            out.append({k: a[k] for k in ("key", "cause", "titulo", "faz")} | {"stats": S, "gain": round(gain, 3), "days": better,
                                                                              "days_ok": n_ok, "verdict": verdict})
        order = {"APROVADA": 0, "PROMISSORA": 1, "REPROVADA": 2}
        out.sort(key=lambda x: (order[x["verdict"]], -x["gain"]))
        tracker_view = _stats([v for v in (_sim(t, bars[t["symbol"]], mode="rastreador") for t in trades) if v is not None])
        compare = _compare(trades, bars, base, day)
        data = {"at": int(time.time()), "trades": len(trades), "days": big_days, "base": B, "tracker": tracker_view, "actions": out,
                "compare": compare,
                "applied": [{"titulo": "No alvo 1, proteger e segurar até o alvo 2", "since": APPLIED["segura"],
                             "faz": "Ao bater o alvo 1, o stop vai para a entrada e a posição segue até o alvo 2 (TP da ordem). Se voltar, sai no zero a zero."}]}
        _CACHE.update(at=time.time(), data=data)
        return data


def _compare(trades, bars, new_r, day) -> dict:
    """ANTES (fechava tudo no alvo 1) x DEPOIS (no alvo 1 protege e segura até o alvo 2), nas mesmas entradas."""
    import json as _j
    rows = []
    for t in trades:
        old = _sim(t, bars[t["symbol"]], mode="tudo")
        if old is None:
            continue
        rows.append({"day": day(t), "at": t["opened_at"], "old": old, "new": new_r[t["id"]]})

    def pack(rs):
        n = len(rs)
        o, w = sum(r["old"] for r in rs), sum(r["new"] for r in rs)
        return {"n": n, "old_r": round(o, 2), "new_r": round(w, 2), "old_exp": round(o / n, 3) if n else None,
                "new_exp": round(w / n, 3) if n else None,
                "old_win": sum(r["old"] > .05 for r in rs), "new_win": sum(r["new"] > .05 for r in rs),
                "gained": sum(r["new"] > r["old"] + .05 for r in rs),        # foi até o alvo 2: ganhou mais
                "lost": sum(r["new"] < r["old"] - .05 for r in rs),          # bateu o alvo 1 e voltou: saiu no zero
                "gained_r": round(sum(r["new"] - r["old"] for r in rs if r["new"] > r["old"]), 2),
                "lost_r": round(sum(r["old"] - r["new"] for r in rs if r["new"] < r["old"]), 2)}
    days = sorted({r["day"] for r in rows}, key=lambda d: d[3:] + d[:2])
    by_day = [dict(pack([r for r in rows if r["day"] == d]), day=d) for d in days]
    since = [r for r in rows if r["at"] >= APPLIED_AT]
    still_open = [r for r in learning._auto_rows(APPLIED_AT) if r["status"] in ("ATIVA", "ALVO1")]
    live = {"orders": 0, "protected": 0, "failed": 0}
    try:
        from live_orders import LOG
        for line in LOG.read_text(encoding="utf-8").splitlines():
            e = _j.loads(line)
            if datetime.strptime(e.get("at", "1970-01-01 00:00:00"), "%Y-%m-%d %H:%M:%S").timestamp() < APPLIED_AT:
                continue
            if e.get("event") == "ORDEM" and e.get("ok"):
                live["orders"] += 1
            elif e.get("event") == "PROTEGIDA":
                live["protected"] += 1
            elif e.get("event") == "PROTEGER-FALHOU":
                live["failed"] += 1
    except Exception:  # noqa: BLE001
        pass
    return {"applied_at": APPLIED_AT, "all": pack(rows), "by_day": by_day, "since": pack(since),
            "since_open": len(still_open), "live": live}


def get() -> dict | None:
    """Resultado pronto (ou None enquanto o primeiro teste roda). Refaz em segundo plano quando fica velho."""
    if time.time() - _CACHE["at"] > EVERY and not _RUN.locked():
        threading.Thread(target=lambda: _safe(), daemon=True, name="plano-lab").start()
    return _CACHE["data"]


def _safe():
    try:
        run()
    except Exception:  # noqa: BLE001
        pass
