"""Corretora SIMULADA: substitui o envio de ordens ao MT5 (você escolheu "só simulação").

As operações ficam no SQLite local (trading_agent.db) e usam o preço REAL do MT5 (bid/ask) para
abrir, calcular o lucro e fechar. Nada é enviado à corretora. Stop e alvo são conferidos a cada
atualização do painel; ao fechar, a operação vai para a tabela ``trades`` do memory_db (é dela
que saem o "resultado de hoje", as perdas seguidas e a memória do agente).
"""

import os
import sqlite3
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import mt5_connector as conn
import memory_db as db

BRT = ZoneInfo("America/Sao_Paulo")
SIM_BALANCE = float(os.getenv("SIM_BALANCE", "10000"))
#: operações que acabaram de fechar (o monitor pede a lição ao Claude para cada uma)
CLOSED = []
_CLOSED_LOCK = threading.Lock()


def init_sim():
    with sqlite3.connect(db.DB_PATH) as c:
        c.execute("""
            CREATE TABLE IF NOT EXISTS sim_positions (
                ticket INTEGER PRIMARY KEY AUTOINCREMENT,
                asset TEXT, symbol TEXT, side TEXT, volume REAL,
                price_open REAL, sl REAL, tp REAL, opened_at TEXT, setup_name TEXT
            )
        """)
        cols = {r[1] for r in c.execute("PRAGMA table_info(sim_positions)")}
        if "sl_initial" not in cols:   # stop original: mede o 1R do 0x0 automático
            c.execute("ALTER TABLE sim_positions ADD COLUMN sl_initial REAL")
        if "be_done" not in cols:
            c.execute("ALTER TABLE sim_positions ADD COLUMN be_done INTEGER DEFAULT 0")


def _positions():
    with sqlite3.connect(db.DB_PATH) as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute("SELECT * FROM sim_positions ORDER BY ticket")]


def _profit(pos, specs, price):
    direction = 1 if pos["side"] == "BUY" else -1
    return (price - pos["price_open"]) * direction / specs["tick_size"] * specs["tick_value"] * pos["volume"]


def _close(pos, price, volume, reason):
    """Fecha ``volume`` lotes da posição ao ``price`` e grava o resultado no histórico."""
    specs = conn.get_symbol_specs(pos["symbol"])
    part = dict(pos, volume=volume)
    pnl = round(_profit(part, specs, price), 2)
    trade = {
        "ticket": int(time.time() * 1000),
        "date_brt": datetime.now(BRT).strftime("%Y-%m-%d %H:%M:%S"),
        "asset": pos["asset"], "side": pos["side"], "volume": volume,
        "entry": pos["price_open"], "sl": pos["sl"], "tp": pos["tp"],
        "exit_price": price, "pnl": pnl, "setup_name": f"{pos['setup_name']} [{reason}]",
    }
    db.save_trade_and_lesson(trade, "")
    with _CLOSED_LOCK:
        CLOSED.append(dict(trade, sl_initial=pos.get("sl_initial"), reason=reason))
    with sqlite3.connect(db.DB_PATH) as c:
        left = round(pos["volume"] - volume, 2)
        if left <= 0:
            c.execute("DELETE FROM sim_positions WHERE ticket = ?", (pos["ticket"],))
        else:
            c.execute("UPDATE sim_positions SET volume = ? WHERE ticket = ?", (left, pos["ticket"]))
    return pnl


def check_stops():
    """Fecha as posições que bateram stop ou alvo (preço de saída = nível do stop/alvo)."""
    for pos in _positions():
        specs = conn.get_symbol_specs(pos["symbol"])
        price = specs["bid"] if pos["side"] == "BUY" else specs["ask"]
        if pos["side"] == "BUY":
            if pos["sl"] and price <= pos["sl"]:
                _close(pos, pos["sl"], pos["volume"], "SL")
            elif pos["tp"] and price >= pos["tp"]:
                _close(pos, pos["tp"], pos["volume"], "TP")
        else:
            if pos["sl"] and price >= pos["sl"]:
                _close(pos, pos["sl"], pos["volume"], "SL")
            elif pos["tp"] and price <= pos["tp"]:
                _close(pos, pos["tp"], pos["volume"], "TP")


def get_account_snapshot():
    """Mesmo formato do mt5_connector.get_account_snapshot, mas da conta SIMULADA."""
    check_stops()
    with sqlite3.connect(db.DB_PATH) as c:
        realized = c.execute("SELECT COALESCE(SUM(pnl), 0) FROM trades").fetchone()[0]
    balance = round(SIM_BALANCE + realized, 2)
    open_positions, floating = [], 0.0
    for pos in _positions():
        specs = conn.get_symbol_specs(pos["symbol"])
        price = specs["bid"] if pos["side"] == "BUY" else specs["ask"]
        profit = round(_profit(pos, specs, price), 2)
        floating += profit
        open_positions.append({
            "ticket": pos["ticket"], "symbol": pos["symbol"], "type": pos["side"], "volume": pos["volume"],
            "price_open": pos["price_open"], "sl": pos["sl"], "tp": pos["tp"],
            "price_current": price, "profit": profit,
        })
    return {
        "login": "SIMULAÇÃO", "server": "local",
        "balance": balance, "equity": round(balance + floating, 2), "profit": round(floating, 2),
        "margin": 0.0, "free_margin": round(balance + floating, 2), "margin_level": 9999.0,
        "open_positions": open_positions,
    }


def send_market_order(asset, mt5_symbol, action, lot, sl, tp, comment="AI_Desk"):
    specs = conn.get_symbol_specs(mt5_symbol)
    price = specs["ask"] if action == "BUY" else specs["bid"]
    with sqlite3.connect(db.DB_PATH) as c:
        cur = c.execute(
            "INSERT INTO sim_positions (asset, symbol, side, volume, price_open, sl, tp, opened_at, setup_name,"
            " sl_initial, be_done) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (asset, mt5_symbol, action, float(lot), price, round(sl, specs["digits"]), round(tp, specs["digits"]),
             datetime.now(BRT).isoformat(), comment[:31], round(sl, specs["digits"])))
        ticket = cur.lastrowid
    return {"ok": True, "simulated": True, "order": ticket, "price": price}


def manage_position(ticket: int, mode: str):
    pos = next((p for p in _positions() if p["ticket"] == ticket), None)
    if not pos:
        return {"ok": False, "error": "Posição não encontrada"}
    specs = conn.get_symbol_specs(pos["symbol"])
    if mode == "breakeven":
        offset = 5 * specs["point"]
        new_sl = pos["price_open"] + offset if pos["side"] == "BUY" else pos["price_open"] - offset
        # igual ao MT5: stop do lado errado do preço atual é recusado ("invalid stops")
        if (pos["side"] == "BUY" and specs["bid"] <= new_sl) or (pos["side"] == "SELL" and specs["ask"] >= new_sl):
            return {"ok": False, "comment": "Preço ainda não andou o suficiente para 0x0 (o MT5 recusaria)"}
        with sqlite3.connect(db.DB_PATH) as c:
            c.execute("UPDATE sim_positions SET sl = ?, be_done = 1 WHERE ticket = ?",
                      (round(new_sl, specs["digits"]), ticket))
        return {"ok": True, "comment": "SL movido para 0x0 (simulação)"}
    price = specs["bid"] if pos["side"] == "BUY" else specs["ask"]
    if mode == "close":
        volume = pos["volume"]
    else:
        volume = max(specs["vol_min"], round((pos["volume"] / 2) / specs["vol_step"]) * specs["vol_step"])
        volume = min(round(volume, 2), pos["volume"])
    pnl = _close(pos, price, volume, "MANUAL" if mode == "close" else "50%")
    return {"ok": True, "comment": f"Fechado {volume} lote (simulação): {pnl:+.2f}"}


def pop_closed():
    """Entrega (e esvazia) a fila de operações recém-fechadas."""
    with _CLOSED_LOCK:
        items = CLOSED[:]
        CLOSED.clear()
    return items


def auto_breakeven():
    """0x0 automático: quando a operação anda +1R (distância do stop ORIGINAL), o stop vai para a entrada."""
    moved = []
    for pos in _positions():
        if pos.get("be_done") or not pos.get("sl_initial"):
            continue
        risk = abs(pos["price_open"] - pos["sl_initial"])
        if risk <= 0:
            continue
        specs = conn.get_symbol_specs(pos["symbol"])
        price = specs["bid"] if pos["side"] == "BUY" else specs["ask"]
        gain = (price - pos["price_open"]) * (1 if pos["side"] == "BUY" else -1)
        if gain >= risk:
            res = manage_position(pos["ticket"], "breakeven")
            if res.get("ok"):
                moved.append(pos)
    return moved
