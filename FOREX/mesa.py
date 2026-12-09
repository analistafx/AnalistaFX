"""Modo MESA PROPRIETÁRIA: o analista faz a gestão de risco de cada login.

A pessoa escolhe a etapa (1ª fase, 2ª fase ou aprovado) e informa as regras da mesa: tamanho da conta, perda máxima
diária %, perda máxima total % e a meta % (só nas fases). O analista então decide:
  • o risco por entrada (em US$ e %), de forma que ela aguente pelo menos 3 stops seguidos sem estourar o dia;
  • quantas entradas ainda cabem hoje;
  • bloqueia o PEGUEI quando o limite (com margem de segurança) é atingido ou quando a meta da fase é batida.

As contas usam as entradas registradas por esse login (PEGUEI / SAÍ AQUI) desde o início da etapa.
Perda diária: sobre o tamanho da conta, contando o saldo do dia (ganho devolve espaço); o dia vira à meia-noite.
Perda total: fixa, sobre o tamanho inicial da conta.
"""
from __future__ import annotations

import json
import math
import time
from datetime import datetime

import auth
import tracker

PHASES = {"f1": "1ª fase", "f2": "2ª fase", "ap": "Aprovado"}
DEFAULTS = {
    "f1": {"size": 100000, "daily": 5, "total": 10, "target": 8},
    "f2": {"size": 100000, "daily": 5, "total": 10, "target": 5},
    "ap": {"size": 100000, "daily": 5, "total": 10, "target": None},
}
# PERFIL de risco: quanto arriscar por entrada (% da conta). Conservador = o que deu certo na prática (US$ 50 numa banca de 10k).
PROFILES = {"cons": ("Conservador", 0.5), "mod": ("Moderado", 0.75), "arr": ("Arrojado", 1.0)}
BUF_DAY, BUF_TOTAL = 0.8, 0.9                     # para antes do limite real (spread/derrapagem): 80% do dia, 90% do total
MIN_PCT = 0.1                                     # abaixo de 0,1% da conta de espaço não vale abrir entrada
MIN_STOPS = 3                                     # sempre aguentar pelo menos 3 stops no dia
MAX_STOPS_DAY = 3                                 # limite DO ANALISTA: no máximo 3 stops por dia (bem abaixo do limite da mesa).
                                                  # Depois de 3 stops o mercado não está bom: melhor nem operar. 10k conservador = US$ 150/dia
GOAL_MIN_R, GOAL_IDEAL_R = 2, 3                   # META DO DIA: mínimo 2R (10k conservador = US$ 100), ideal 3R+ (US$ 150+), SEM teto:
                                                  # bateu 2R, o lucro fica travado em escada: nunca devolve mais que 1R do pico do dia
                                                  # (e nunca abaixo dos 2R). Tudo em R → vale igual para conta de 5k, 10k, 25k, 100k...


# ------------------------------------------------------------------ configuração (salva no login)
def get_cfg(user_id: int) -> dict:
    auth.init()
    with auth._db() as c:
        r = c.execute("SELECT mesa FROM prefs WHERE user_id = ?", (user_id,)).fetchone()
    try:
        cfg = json.loads(r["mesa"]) if r and r["mesa"] else {}
    except Exception:  # noqa: BLE001
        cfg = {}
    cfg.setdefault("phase", "f1")
    cfg.setdefault("profile", "cons")
    cfg.setdefault("phases", {})
    return cfg


def _last_id() -> int:
    """Última entrada já registrada: a etapa conta só as entradas registradas DEPOIS dela."""
    tracker.init_db()
    with tracker.db() as c:
        return int(c.execute("SELECT COALESCE(MAX(id), 0) FROM signals").fetchone()[0])


def _store(user_id: int, cfg: dict) -> None:
    with auth._lock, auth._db() as c:
        c.execute("INSERT INTO prefs(user_id, mesa) VALUES (?, ?) ON CONFLICT(user_id) DO UPDATE SET mesa = excluded.mesa",
                  (user_id, json.dumps(cfg)))


def save(user_id: int, phase: str, size=None, daily=None, total=None, target=None, reset: bool = False,
         profile: str | None = None, daystop=None, daygoal=None) -> dict:
    if phase not in PHASES:
        raise ValueError("Etapa inválida.")
    cfg = get_cfg(user_id)
    cfg["phase"] = phase
    if profile:
        if profile not in PROFILES:
            raise ValueError("Perfil inválido.")
        cfg["profile"] = profile
    if size is not None:
        size, daily, total = float(size), float(daily), float(total)
        if size < 100:
            raise ValueError("O tamanho da conta precisa ser de pelo menos US$ 100.")
        if not (0.5 <= daily <= 50) or not (0.5 <= total <= 100):
            raise ValueError("Perda diária e total precisam estar entre 0,5% e 50% / 100%.")
        if daily > total:
            raise ValueError("A perda diária não pode ser maior que a perda total.")
        tgt = None
        if phase != "ap":
            if target in (None, ""):
                raise ValueError("Informe a meta da fase (%).")
            tgt = float(target)
            if not (0.5 <= tgt <= 100):
                raise ValueError("A meta precisa estar entre 0,5% e 100%.")
        old = cfg["phases"].get(phase) or {}
        ds = None
        if daystop not in (None, ""):
            ds = float(daystop)
            if ds <= 0:
                raise ValueError("O stop do dia precisa ser maior que zero.")
        dg = None
        if daygoal not in (None, ""):
            dg = float(daygoal)
            if dg <= 0:
                raise ValueError("A meta do dia precisa ser maior que zero.")
        cfg["phases"][phase] = {"size": size, "daily": daily, "total": total, "target": tgt, "daystop": ds, "daygoal": dg,
                                "start": old.get("start") or int(time.time()),
                                "start_id": old.get("start_id") if old.get("start") else _last_id()}
    if reset and cfg["phases"].get(phase):
        cfg["phases"][phase]["start"] = int(time.time())       # recomeçou a etapa (ex.: comprou uma conta nova)
        cfg["phases"][phase]["start_id"] = _last_id()
    _store(user_id, cfg)
    return cfg


# ------------------------------------------------------------------ situação de hoje
def _rows(user: dict, after_id: int) -> list[dict]:
    tracker.init_db()
    own, args = tracker._own(user)
    with tracker.db() as c:
        return [dict(r) for r in c.execute(
            f"SELECT * FROM signals WHERE source = 'manual' AND {own} AND id > ?", [*args, after_id]).fetchall()]


def _br(v: float) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _day_start() -> int:
    now = datetime.now(tracker.BRT)
    return int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def status(user: dict) -> dict:
    cfg = get_cfg(user["id"])
    ph = cfg["phase"]
    p = cfg["phases"].get(ph)
    prof = cfg["profile"]
    out = {"phase": ph, "phase_name": PHASES[ph], "phases": cfg["phases"], "defaults": DEFAULTS, "configured": bool(p),
           "profile": prof, "profile_name": PROFILES[prof][0], "profiles": {k: {"name": v[0], "pct": v[1]} for k, v in PROFILES.items()}}
    if not p:
        return out
    size = p["size"]
    rows = _rows(user, p.get("start_id", 0))
    d0 = _day_start()
    closed = [r for r in rows if r["status"] == "FECHADA"]
    pnl = lambda r: (r.get("risk_usd") or 0) * (r.get("r") or 0)           # noqa: E731
    total_pnl = sum(pnl(r) for r in closed)
    today = [r for r in closed if (r.get("closed_at") or 0) >= d0]
    day_pnl = sum(pnl(r) for r in today)
    open_risk = sum((r.get("risk_usd") or 0) for r in rows if r["status"] == "ATIVA")   # após o alvo 1 o stop vai p/ entrada
    daily_lim, total_lim = size * p["daily"] / 100, size * p["total"] / 100
    base = size * PROFILES[prof][1] / 100
    day_cap = MAX_STOPS_DAY * base                                         # teto do analista: 3 stops (10k conservador = US$ 150)
    daystop = min(p.get("daystop") or day_cap, day_cap)                    # a pessoa escolhe, até o teto
    day_budget = min(daily_lim * BUF_DAY, daystop)                         # o menor: o dela ou 80% do limite da mesa
    room_day = day_budget + day_pnl - open_risk
    room_total = total_lim * BUF_TOTAL + total_pnl - open_risk
    room = max(0.0, min(room_day, room_total))
    per = min(base, daily_lim * BUF_DAY / MIN_STOPS, max(0.0, room_total) / MIN_STOPS)
    per = max(0.0, min(per, room))
    balance = size + total_pnl
    target_usd = size * p["target"] / 100 if p.get("target") else None
    blocked, reason = False, ""
    goal_min, goal_ideal = GOAL_MIN_R * base, GOAL_IDEAL_R * base
    acc = peak = 0.0                              # pico do dia (saldo acumulado na ordem em que as entradas fecharam)
    for r in sorted(today, key=lambda x: x.get("closed_at") or 0):
        acc += pnl(r); peak = max(peak, acc)
    fat = protected = None
    if peak >= goal_min:                          # meta mínima batida: trava o lucro em escada e arrisca só a gordura
        protected = max(goal_min, peak - base)
        fat = max(0.0, day_pnl - protected - open_risk)
        room = min(room, fat)
        per = min(per, fat)
    daygoal = p.get("daygoal") or goal_ideal                # META DO DIA: bateu, trava o dia (a pessoa escolhe; padrão 3 entradas de ganho)
    lock_kind = None
    if target_usd and total_pnl >= target_usd:
        blocked, reason = True, f"Meta da {PHASES[ph]} atingida (+US$ {_br(total_pnl)}). Pare de operar e aguarde a aprovação da mesa."
        lock_kind = "fase"
    elif day_pnl >= daygoal:
        blocked, reason = True, f"🎯 Meta do dia batida (+US$ {_br(day_pnl)} de US$ {_br(daygoal)}). Parabéns! Encerre por hoje e proteja o lucro."
        lock_kind = "win"
    elif fat is not None and fat < size * MIN_PCT / 100:
        blocked, reason = True, (f"🎯 Meta do dia batida (+US$ {_br(day_pnl)}). Encerre por hoje: o lucro de US$ {_br(protected)} está protegido"
                                 + (" (há uma entrada aberta usando a gordura)." if open_risk else "."))
    elif room < size * MIN_PCT / 100:
        blocked = True
        reason = ("Limite de perda TOTAL quase atingido. O analista parou as entradas para proteger a sua conta."
                  if room_total <= room_day else
                  f"Limite do dia atingido (US$ {_br(day_budget)}). O analista para aqui para proteger a conta e volta a liberar entradas amanhã.")
    min_room = size * MIN_PCT / 100
    if blocked and lock_kind is None:                       # o porquê do bloqueio, só pelo que JÁ fechou (entrada aberta não trava a tela)
        if fat is not None and day_pnl - protected < min_room:
            lock_kind = "win"
        elif total_lim * BUF_TOTAL + total_pnl < min_room:
            lock_kind = "total"
        elif day_budget + day_pnl < min_room:
            lock_kind = "loss"
    has_open = any(r["status"] in ("ATIVA", "ALVO1") for r in rows)
    day_lock = bool(blocked and lock_kind and not has_open)   # TRAVA DO DIA: a tela inteira fecha até 00:00
    if blocked:
        per = 0.0
    fits = 0 if per <= 0 else min(20, int(math.floor(room / per + 1e-9)))
    out.update({
        "cfg": p, "size": size, "balance": round(balance, 2), "total_pnl": round(total_pnl, 2), "day_pnl": round(day_pnl, 2),
        "open_risk": round(open_risk, 2), "daily_lim": round(daily_lim, 2), "total_lim": round(total_lim, 2),
        "day_budget": round(day_budget, 2), "max_stops_day": MAX_STOPS_DAY,
        "goal_min": round(goal_min, 2), "goal_ideal": round(goal_ideal, 2), "fat": round(fat, 2) if fat is not None else None,
        "protected": round(protected, 2) if protected is not None else None, "peak": round(peak, 2),
        "day_cap": round(day_cap, 2), "daystop": round(daystop, 2),
        "day_used": round(max(0.0, -day_pnl + open_risk) / day_budget * 100, 1) if day_budget else 0,
        "total_used": round(max(0.0, -total_pnl + open_risk) / total_lim * 100, 1) if total_lim else 0,
        "room": round(room, 2), "per_usd": round(per, 2), "per_pct": round(per / size * 100, 3) if size else 0,
        "risk_pct": round(per / balance * 100, 4) if balance > 0 else 0,
        "fits": fits, "target_usd": round(target_usd, 2) if target_usd else None,
        "target_done": round(total_pnl / target_usd * 100, 1) if target_usd else None,
        "trades": len(rows), "today_trades": sum((r.get("opened_at") or 0) >= d0 for r in rows),
        "today_losses": sum(r["result"] == "STOP" for r in today),
        "blocked": blocked, "reason": reason, "daygoal": round(daygoal, 2),
        "day_lock": day_lock, "lock_kind": lock_kind if day_lock else None,
    })
    return out
