import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

BRT = ZoneInfo("America/Sao_Paulo")
DB_PATH = "trading_agent.db"

def init_db():
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS trades (
                ticket INTEGER PRIMARY KEY,
                date_brt TEXT,
                asset TEXT,
                side TEXT,
                volume REAL,
                entry REAL,
                sl REAL,
                tp REAL,
                exit_price REAL,
                pnl REAL,
                setup_name TEXT,
                lesson TEXT
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS lessons (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                created_at TEXT,
                rule_text TEXT
            )
        """)

def get_today_stats():
    today = datetime.now(BRT).strftime("%Y-%m-%d")
    with sqlite3.connect(DB_PATH) as conn:
        rows = conn.execute("SELECT pnl FROM trades WHERE date_brt LIKE ? ORDER BY ticket DESC", (f"{today}%",)).fetchall()
    pnls = [r[0] for r in rows]
    consec_losses = 0
    for p in pnls:
        if p < 0:
            consec_losses += 1
        else:
            break
    return {"pnl_today": round(sum(pnls), 2), "trades_today": len(pnls), "consecutive_losses": consec_losses}

def get_learning_memory():
    with sqlite3.connect(DB_PATH) as conn:
        stats = conn.execute("""
            SELECT asset, COUNT(*), SUM(CASE WHEN pnl > 0 THEN 1 ELSE 0 END), ROUND(SUM(pnl), 2)
            FROM trades GROUP BY asset
        """).fetchall()
        lessons = conn.execute("SELECT rule_text FROM lessons ORDER BY id DESC LIMIT 10").fetchall()
    return {
        "performance_by_asset": [
            {"asset": r[0], "trades": r[1], "wins": r[2], "pnl": r[3]} for r in stats
        ],
        "learned_rules": [l[0] for l in lessons],
    }

def save_trade_and_lesson(trade: dict, lesson: str):
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("""
            INSERT OR REPLACE INTO trades (ticket, date_brt, asset, side, volume, entry, sl, tp, exit_price, pnl, setup_name, lesson)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (
            trade["ticket"], trade["date_brt"], trade["asset"], trade["side"], trade["volume"],
            trade["entry"], trade["sl"], trade["tp"], trade["exit_price"], trade["pnl"],
            trade.get("setup_name", ""), lesson
        ))
        if lesson:
            conn.execute("INSERT INTO lessons (created_at, rule_text) VALUES (?, ?)", (datetime.now(BRT).isoformat(), lesson))


def add_lesson(ticket: int, lesson: str):
    """Grava a lição do Claude de um trade já salvo (o monitor revisa depois que a operação fecha)."""
    if not lesson:
        return
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute("UPDATE trades SET lesson = ? WHERE ticket = ?", (lesson, ticket))
        conn.execute("INSERT INTO lessons (created_at, rule_text) VALUES (?, ?)", (datetime.now(BRT).isoformat(), lesson))
