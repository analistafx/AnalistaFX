"""Monitor automático (roda em segundo plano junto com o servidor).

A cada 5 s:   confere stop/alvo das operações simuladas e faz o 0x0 automático em +1R.
              Cada operação que fecha é revisada pelo Claude e vira uma lição na memória.
A cada M15:   ~20 s depois do fechamento da vela, analisa os 4 ativos com o Claude — só os que
              estão na própria janela de horário, fora do rollover e sem notícia forte (pré-filtro,
              para não gastar chamadas à toa). Setup aprovado pelo Escudo de Risco vira ALERTA no
              painel (com som). Em MODE=AUTO ele mesmo registra a operação SIMULADA.
"""

import itertools
import os
import threading
import time
import traceback
from collections import deque
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import claude_analyst as ai
import memory_db as db
import mt5_connector as conn
import news_engine as news
import risk_engine as risk
import sim_broker as sim
import smc_volume_engine as smc
from config import ANTHROPIC_API_KEY, ASSET_RULES, MODE, RISK_CONFIG, SYMBOL_MAP

BRT = ZoneInfo("America/Sao_Paulo")
SCAN_DELAY_SECONDS = 20
LAST_PLANS = {}
EVENTS = deque(maxlen=60)
_ids = itertools.count(1)
STATE = {"enabled": os.getenv("MONITOR", "ON").upper() != "OFF", "mode": MODE, "scanning": False,
         "last_scan": None, "next_scan": None, "last_error": None, "has_key": bool(ANTHROPIC_API_KEY)
         and ANTHROPIC_API_KEY != "sua_chave_aqui"}
_scan_lock = threading.Lock()


def event(kind: str, text: str, asset: str = "", data: dict | None = None):
    EVENTS.appendleft({"id": next(_ids), "at": datetime.now(BRT).strftime("%H:%M:%S"), "kind": kind,
                       "asset": asset, "text": text, "data": data})


# ------------------------------------------------------------------ análise (botão e monitor)
def analyze(asset: str) -> dict:
    """Mesmo fluxo do botão "Analisar Agora": pacote de mercado → Claude → Escudo de Risco."""
    sym = SYMBOL_MAP[asset]
    acc = sim.get_account_snapshot()
    specs = conn.get_symbol_specs(sym)
    macro = news.get_macro_context()
    packet = smc.build_market_packet(sym, conn.get_candles)
    memory = db.get_learning_memory()
    today_stats = db.get_today_stats()

    plan = ai.analyze_asset(asset, packet, specs, acc, macro, memory)
    approved, lot, risk_msg = (False, 0.0, "Aguardando setup claro (WAIT).")
    if plan["action"] in ("BUY", "SELL"):
        approved, lot, risk_msg = risk.validate_and_size(asset, plan, acc, specs, macro, today_stats)

    result = {"asset": asset, "plan": plan, "risk": {"approved": approved, "lot": lot, "message": risk_msg},
              "at": datetime.now(BRT).strftime("%H:%M:%S")}
    LAST_PLANS[asset] = result
    return result


def prefilter(asset: str, acc: dict, macro: dict, today: dict) -> str | None:
    """Motivo para NEM chamar o Claude agora (as mesmas travas do Escudo que não dependem do plano)."""
    rules = ASSET_RULES[asset]
    now = datetime.now(BRT)
    start_ro, end_ro = RISK_CONFIG["rollover_block_brt"]
    if start_ro <= now.strftime("%H:%M") <= end_ro:
        return "rollover"
    if not any(s <= now.hour < e for s, e in rules["sessions_brt"]):
        return "fora do horário do ativo"
    if macro["is_blackout"]:
        return macro["blackout_reason"]
    if today["pnl_today"] <= -(acc["balance"] * RISK_CONFIG["daily_loss_limit_pct"]):
        return "stop diário atingido"
    if today["consecutive_losses"] >= RISK_CONFIG["max_consecutive_losses"]:
        return "trava anti-revenge (2 stops seguidos)"
    if any(p["symbol"] == SYMBOL_MAP[asset] for p in acc["open_positions"]):
        return "já tem posição aberta neste ativo"
    if len(acc["open_positions"]) >= RISK_CONFIG["max_open_trades_total"]:
        return "máximo de posições abertas"
    return None


def execute(asset: str) -> dict:
    item = LAST_PLANS.get(asset)
    if not item or not item["risk"]["approved"]:
        return {"ok": False, "error": "Ordem bloqueada pelo Escudo de Risco."}
    sym = SYMBOL_MAP[asset]
    plan, lot = item["plan"], item["risk"]["lot"]
    res = sim.send_market_order(asset, sym, plan["action"], lot, plan["sl"], plan["tp1"], comment=plan["setup_name"])
    item["risk"]["approved"] = False   # o mesmo plano não é executado duas vezes
    event("EXEC", f"{plan['action']} {lot} lote registrada (simulação) @ {res['price']}", asset)
    return {"ok": res["ok"], "mt5": res}


def scan(reason: str = "vela M15") -> None:
    """Analisa os 4 ativos (os que passam no pré-filtro)."""
    if not _scan_lock.acquire(blocking=False):
        return
    STATE["scanning"] = True
    try:
        if not STATE["has_key"]:
            event("INFO", "Monitor sem chave do Claude: preencha ANTHROPIC_API_KEY no .env e reinicie.")
            return
        acc = sim.get_account_snapshot()
        macro = news.get_macro_context()
        today = db.get_today_stats()
        skipped = []
        for asset in SYMBOL_MAP:
            why = prefilter(asset, acc, macro, today)
            if why:
                skipped.append(f"{asset} ({why})")
                continue
            try:
                r = analyze(asset)
            except Exception as exc:  # noqa: BLE001 - um ativo com erro não para os outros
                event("ERROR", f"falha na análise: {exc}", asset)
                continue
            p = r["plan"]
            if p["action"] == "WAIT":
                event("WAIT", f"WAIT · {p['decision_reason'][:140]}", asset, r)
            elif r["risk"]["approved"]:
                event("SETUP", f"{p['action']} aprovado · {p['setup_name']} · confiança {p['confidence']}% · "
                               f"{r['risk']['message']}", asset, r)
                if STATE["mode"] == "AUTO":
                    execute(asset)
            else:
                event("BLOCKED", f"{p['action']} vetado pelo Escudo: {r['risk']['message']}", asset, r)
        if skipped:
            event("SKIP", "Sem análise agora: " + "; ".join(skipped))
        STATE["last_scan"] = datetime.now(BRT).strftime("%H:%M:%S") + f" ({reason})"
    except Exception as exc:  # noqa: BLE001
        STATE["last_error"] = str(exc)
        event("ERROR", f"varredura falhou: {exc}")
    finally:
        STATE["scanning"] = False
        _scan_lock.release()


def _next_m15(now: datetime) -> datetime:
    base = now.replace(second=0, microsecond=0, minute=(now.minute // 15) * 15)
    return base + timedelta(minutes=15, seconds=SCAN_DELAY_SECONDS)


def _housekeeping():
    sim.get_account_snapshot()                    # confere stop/alvo
    for pos in sim.auto_breakeven():
        event("BE", f"0x0 automático: andou +1R, stop movido para a entrada ({pos['price_open']})", pos["asset"])
    for trade in sim.pop_closed():
        event("CLOSED", f"{trade['side']} fechada ({trade['reason']}) · resultado {trade['pnl']:+.2f}", trade["asset"])
        if STATE["has_key"]:
            try:
                lesson = ai.review_closed_trade(trade)
                db.add_lesson(trade["ticket"], lesson)
                if lesson:
                    event("LESSON", lesson, trade["asset"])
            except Exception as exc:  # noqa: BLE001
                event("ERROR", f"lição não gravada: {exc}", trade["asset"])


def loop():
    nxt = _next_m15(datetime.now(BRT))
    STATE["next_scan"] = nxt.strftime("%H:%M:%S")
    event("INFO", f"Monitor ligado · modo {STATE['mode']} · próxima varredura {STATE['next_scan']}")
    while True:
        try:
            _housekeeping()
            now = datetime.now(BRT)
            if now >= nxt:
                nxt = _next_m15(now)
                STATE["next_scan"] = nxt.strftime("%H:%M:%S")
                if STATE["enabled"]:
                    threading.Thread(target=scan, daemon=True).start()
        except Exception as exc:  # noqa: BLE001 - o monitor nunca morre
            STATE["last_error"] = str(exc)
            traceback.print_exc()
        time.sleep(5)


def start():
    threading.Thread(target=loop, daemon=True, name="monitor").start()


def status() -> dict:
    return {**STATE, "events": list(EVENTS)[:30]}
