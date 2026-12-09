"""Relatório do dia do analista: entradas, motivos dos wins, causas dos loss, plano de ação e evolução ontem → hoje.

Tudo vem das entradas reais que o rastreador acompanhou (ao vivo + refeitas pelas velas), as mesmas do Ranking.
As causas dos loss são medidas nas velas de M1 de cada entrada (quanto o preço andou a favor antes do stop).

Para DESFAZER: apague este arquivo e templates/relatorio.html e restaure app.py / analista.html de _backup_antes_relatorio.
"""

from __future__ import annotations

import threading
import time
from datetime import datetime

import learning
import mt5_connector as conn
import tracker

BRT = tracker.BRT
WIN = ("ALVO1", "ALVO2")
TF_SEC = tracker.TF_SEC
_CACHE: dict = {}
_M1C: dict = {}
_BUSY: set = set()
_LOCK = threading.Lock()
FRESH = 180         # segundos: o relatório é remontado em segundo plano nesse intervalo

CAUSES = {
    "quase": ("Chegou perto do alvo e voltou", "o preço andou 70% ou mais do caminho até o alvo 1 e depois voltou até o stop"),
    "devolveu": ("Deu lucro e devolveu", "chegou a ficar +0,5R ou mais a favor e voltou até o stop"),
    "rapido": ("Zona não segurou (stop rápido)", "o preço atravessou a zona logo na entrada: stop em até 3 velas, sem andar a favor"),
    "contra": ("Foi contra desde a entrada", "o preço quase não andou a favor (menos de 0,5R) e foi até o stop"),
}


def _closed(rows):
    return [r for r in rows if r["status"] == "FECHADA" and r["result"] in WIN + ("STOP",)]


def _summary(rows: list[dict]) -> dict:
    c = _closed(rows)
    w = sum(r["result"] in WIN for r in c)
    R = sum(r["r"] or 0 for r in c)
    return {"entries": len(rows), "closed": len(c), "win": w, "loss": len(c) - w,
            "open": sum(r["status"] in ("ATIVA", "ALVO1") for r in rows),
            "expired": sum(r["result"] == "EXPIRADA" for r in rows),
            "rate": round(w / len(c) * 100, 1) if c else None, "r": round(R, 2), "exp": round(R / len(c), 3) if c else None}


def _group(rows, keyf, minn=1):
    g: dict = {}
    for r in rows:
        k = keyf(r)
        if k:
            g.setdefault(k, []).append(r)
    out = []
    for k, v in g.items():
        s = _summary(v)
        if s["closed"] >= minn:
            out.append(dict(s, key=k))
    return out


def _zone(r):
    return (r.get("zone_label") or "").split(" + ")[0] or None


def _hour(r):
    return f"{datetime.fromtimestamp(r['opened_at'], BRT).hour:02d}h"


def _m1(symbols: list[str], since: int) -> dict:
    """Velas M1 de cada par desde o começo do dia (uma busca por par)."""
    n = int(min(5000, (time.time() - since) / 60 + 30))
    out = {}
    for s in symbols:
        c = _M1C.get((s, since))
        if c and time.time() - c[0] < FRESH:          # mesmas velas servem para todos os tempos gráficos
            out[s] = c[1]; continue
        try:
            conn.FAST.on = True                       # BAIXA prioridade: espera a tela (gráfico/preço) e nunca a atrasa
            try:
                df = conn.get_candles(s, "M1", n)
            finally:
                conn.FAST.on = False
            out[s] = [(int(b.time), float(b.high), float(b.low)) for b in df.itertuples() if int(b.time) >= since - 60]
            _M1C[(s, since)] = (time.time(), out[s])
        except Exception:  # noqa: BLE001
            out[s] = []
        time.sleep(0.05)                              # respira entre um par e outro
    return out


def _path(r: dict, bars: list) -> dict:
    """Mede a entrada vela a vela: quanto andou a favor (MFE em R) e o que teria dado com stop na entrada ao atingir +1R."""
    sell = r["side"] == "VENDA"
    risk = abs(r["entry"] - r["sl"]) or 1e-9
    end = r["closed_at"] or int(time.time())
    seg = [b for b in bars if r["opened_at"] <= b[0] <= end]
    mfe, armed, be_hit = 0.0, False, False
    stop_t = r["closed_at"] if r["result"] == "STOP" else None
    tp1_t = r.get("tp1_at") or (r["closed_at"] if r["result"] in WIN else None)
    for t, hi, lo in seg:
        last = (stop_t and t >= stop_t) or (tp1_t and t >= tp1_t)
        fav = (r["entry"] - lo) / risk if sell else (hi - r["entry"]) / risk
        back = hi >= r["entry"] if sell else lo <= r["entry"]
        if armed and back and t > armed_t and not be_hit:
            be_hit = True
        if last:
            break
        mfe = max(mfe, fav)
        if not armed and fav >= 1.0:
            armed, armed_t = True, t
    bars_n = max(1, round((end - r["opened_at"]) / TF_SEC.get(r["tf"], 60)))
    # cenário "stop na entrada ao atingir +1R": quem armou e voltou na entrada antes do alvo/stop sai com 0R
    be_r = 0.0 if (armed and be_hit) else (r["r"] or 0)
    return {"mfe": round(mfe, 2), "bars": bars_n, "be_r": be_r}


def _cause(r: dict, p: dict) -> str:
    if p["mfe"] >= 0.7 * (r["rr1"] or 2):
        return "quase"
    if p["mfe"] >= 0.5:
        return "devolveu"
    if p["bars"] <= 3:
        return "rapido"
    return "contra"


def _lesson_map(until: int, days: int = 30) -> dict:
    """O que a memória "sabe" até um momento: grupos com amostra e se rendem (+) ou perdem (−)."""
    rows = _closed(learning._auto_rows(until - days * 86400, until))
    m = {}
    for kind, f, minn in (("zona", lambda r: f"{_zone(r)} no {r['tf']}" if _zone(r) else None, 12),
                          ("par", lambda r: f"{r['symbol']} {r['tf']}", 10),
                          ("nota", lambda r: f"nota {r['score']}/6 no {r['tf']}" if r["score"] is not None else None, 12),
                          ("hora", lambda r: f"{_hour(r)} no {r['tf']}", 15)):
        for g in _group(rows, f, minn):
            m[(kind, g["key"])] = g
    return m


def _lbl(g):
    return "rende" if g["exp"] >= 0.1 else "perde" if g["exp"] <= -0.1 else "neutro"


def _key(day, tf):
    return (datetime.fromtimestamp(learning._day_start(day), BRT).strftime("%Y-%m-%d"), tf)


def report(day: str | None = None, tf: str | None = None) -> dict:
    """Devolve na hora o relatório já montado; se estiver velho, remonta em segundo plano."""
    key = _key(day, tf)
    c = _CACHE.get(key)
    if c:
        if time.time() - c[0] >= FRESH:
            _bg(day, tf)
        return dict(c[1], lab=_lab())          # laboratório sempre o mais novo
    return _build(day, tf)


def _bg(day, tf):
    key = _key(day, tf)
    with _LOCK:
        if key in _BUSY:
            return
        _BUSY.add(key)

    def run():
        try:
            _build(day, tf)
        except Exception:  # noqa: BLE001
            pass
        finally:
            _BUSY.discard(key)
    threading.Thread(target=run, daemon=True, name="relatorio").start()


def _lab():
    try:
        import plan_lab
        return plan_lab.get()
    except Exception:  # noqa: BLE001
        return None


def start():
    """Deixa o relatório de hoje sempre pronto (todos os tempos + M1/M5/M15)."""
    def loop():
        time.sleep(20)
        while True:
            for tf in (None, "M1", "M5", "M15"):
                try:
                    _build(None, tf)
                except Exception:  # noqa: BLE001
                    pass
                time.sleep(1)
            time.sleep(FRESH)
    threading.Thread(target=loop, daemon=True, name="relatorio-aquece").start()
    try:
        import plan_lab
        threading.Thread(target=plan_lab._safe, daemon=True, name="plano-lab").start()
    except Exception:  # noqa: BLE001
        pass


def _build(day: str | None = None, tf: str | None = None) -> dict:
    key = _key(day, tf)
    start = learning._day_start(day)
    end = start + 86400
    rows = sorted(learning._auto_rows(start, end, tf), key=lambda r: r["opened_at"])
    prev = learning._auto_rows(start - 86400, start, tf)
    S, P = _summary(rows), _summary(prev)

    # ---------------- caminho de cada entrada fechada (M1)
    closed = _closed(rows)
    bars = _m1(sorted({r["symbol"] for r in closed}), start) if closed else {}
    for i, r in enumerate(closed):
        r["path"] = _path(r, bars.get(r["symbol"], []))
        if i % 20 == 19:
            time.sleep(0.002)                         # cede a vez para a tela
    wins = [r for r in closed if r["result"] in WIN]
    losses = [r for r in closed if r["result"] == "STOP"]
    for r in losses:
        r["cause"] = _cause(r, r["path"])

    # ---------------- wins: motivos
    win_zones = sorted(_group(wins, _zone), key=lambda g: -g["win"])
    win_list = [dict(time=r["opened_at"], symbol=r["symbol"], tf=r["tf"], side=r["side"], why=r["zone_label"], score=r["score"],
                     result=r["result"], r=r["r"]) for r in sorted(wins, key=lambda r: -(r["r"] or 0))[:12]]

    # ---------------- loss: causas
    causes = []
    for k, (name, desc) in CAUSES.items():
        n = sum(r.get("cause") == k for r in losses)
        if n:
            causes.append({"key": k, "name": name, "desc": desc, "n": n, "pct": round(n / len(losses) * 100)})
    causes.sort(key=lambda c: -c["n"])
    zone_all = _group(closed, _zone, 4)
    zone_bad = sorted([g for g in zone_all if g["exp"] < 0], key=lambda g: g["exp"])
    zone_good = sorted([g for g in zone_all if g["exp"] > 0], key=lambda g: -g["exp"])
    pair_all = _group(closed, lambda r: r["symbol"], 3)
    hour_all = _group(closed, _hour, 4)
    score_all = sorted(_group(closed, lambda r: f"nota {r['score']}/6" if r["score"] is not None else None, 3), key=lambda g: g["key"])
    side_all = _group(closed, lambda r: r["side"], 1)

    # ---------------- pontos de atenção do dia (o PLANO DE AÇÃO testado vem do plan_lab)
    plan = []
    be_now = round(sum(r["path"]["be_r"] for r in closed), 2)
    for g in zone_bad[:2]:
        plan.append({"tipo": "zona", "titulo": f"Cuidado com \"{g['key']}\"",
                     "texto": f"Hoje: {g['win']}W/{g['loss']}L, {g['exp']:+.2f}R por entrada ({g['r']:+.2f}R no total).",
                     "status": "exigir mais confluência", "obs": ""})
    worst_pairs = sorted([g for g in pair_all if g["exp"] <= -0.3], key=lambda g: g["exp"])[:3]
    if worst_pairs:
        plan.append({"tipo": "pares", "titulo": "Pares que não respeitaram hoje",
                     "texto": ", ".join(f"{g['key']} ({g['win']}W/{g['loss']}L, {g['r']:+.1f}R)" for g in worst_pairs)
                              + ". Amanhã, só entrar neles depois que o Ranking mostrar RESPEITANDO.", "status": "evitar no começo do dia", "obs": ""})
    low = [g for g in score_all if g["exp"] < 0]
    high = [g for g in score_all if g["exp"] > 0]
    if low and high:
        plan.append({"tipo": "nota", "titulo": "Nota da entrada",
                     "texto": "Renderam: " + ", ".join(f"{g['key']} ({g['exp']:+.2f}R)" for g in high)
                              + ". Perderam: " + ", ".join(f"{g['key']} ({g['exp']:+.2f}R)" for g in low) + ".",
                     "status": "observar", "obs": ""})

    # ---------------- evolução: ontem → hoje
    mem_before, mem_now = _lesson_map(start), _lesson_map(min(end, int(time.time())))
    learned = []
    for k, g in mem_now.items():
        b = mem_before.get(k)
        now_l = _lbl(g)
        if b is None:
            if now_l != "neutro":
                learned.append({"kind": k[0], "key": k[1], "what": "aprendeu", "now": now_l, "exp": g["exp"], "n": g["closed"],
                                "txt": f"agora tem amostra ({g['closed']} entradas): {now_l} {g['exp']:+.2f}R por entrada"})
        elif _lbl(b) != now_l:
            learned.append({"kind": k[0], "key": k[1], "what": "mudou", "now": now_l, "exp": g["exp"], "n": g["closed"],
                            "txt": f"era {_lbl(b)} ({b['exp']:+.2f}R) e virou {now_l} ({g['exp']:+.2f}R)"})
    learned.sort(key=lambda x: -abs(x["exp"]))
    week = []
    for i in range(6, -1, -1):
        d0 = start - i * 86400
        s = _summary(learning._auto_rows(d0, d0 + 86400, tf))
        week.append(dict(s, day=datetime.fromtimestamp(d0, BRT).strftime("%d/%m"),
                         wd=["seg", "ter", "qua", "qui", "sex", "sáb", "dom"][datetime.fromtimestamp(d0, BRT).weekday()]))
    mem_total = len(_closed(learning._auto_rows(int(time.time()) - 30 * 86400)))

    def delta(a, b, k):
        return None if a.get(k) is None or b.get(k) is None else round(a[k] - b[k], 3)
    evo = {"rate": delta(S, P, "rate"), "exp": delta(S, P, "exp"), "r": delta(S, P, "r"),
           "fast_today": next((c["pct"] for c in causes if c["key"] == "rapido"), 0)}

    out = {"day": datetime.fromtimestamp(start, BRT).strftime("%Y-%m-%d"), "tf": tf, "built_at": int(time.time()), "summary": S, "yesterday": P, "evo": evo,
           "by_tf": sorted(_group(rows, lambda r: r["tf"]), key=lambda g: g["key"]),
           "by_side": side_all, "win_zones": win_zones[:6], "wins": win_list,
           "causes": causes, "zone_bad": zone_bad[:5], "zone_good": zone_good[:5],
           "pairs": sorted(pair_all, key=lambda g: -g["r"]), "hours": sorted(hour_all, key=lambda g: g["key"]),
           "scores": score_all, "plan": plan, "learned": learned[:10], "week": week, "memory_total": mem_total,
           "be_r": be_now, "lab": _lab(),
           "losses": [dict(time=r["opened_at"], symbol=r["symbol"], tf=r["tf"], side=r["side"], why=r["zone_label"], score=r["score"],
                           cause=CAUSES[r["cause"]][0], mfe=r["path"]["mfe"], bars=r["path"]["bars"]) for r in losses[-40:][::-1]]}
    _CACHE[key] = (time.time(), out)
    return out
