"""Rastreador de entradas: grava o histórico de WIN/LOSS das marcações do analista.

Roda em segundo plano enquanto o painel está ligado (só leitura do MT5, nenhuma ordem é enviada):
  1. Para cada par vigiado (pares da sessão + os que você abre no gráfico), pega o plano preferido
     do analista (entrada, stop, alvo 1, alvo 2) e deixa ele PENDENTE.
  2. Se, nas velas de M1 seguintes, o preço chegar na entrada → registra a ENTRADA.
  3. Acompanha vela a vela (M1): STOP antes do alvo 1 = LOSS · ALVO 1 = WIN · se depois chegar no
     ALVO 2 = WIN no alvo 2 (se voltar na entrada antes, fecha como alvo 1).
     Stop e alvo na mesma vela de M1 contam como STOP (conservador).
  4. Sem resolver em 40 velas do tempo gráfico → EXPIRADA (não conta como win nem loss).

Resultado em "R" (múltiplos do risco): STOP = −1R, ALVO 1 = +RR1, ALVO 2 = +RR2.
Observação: simulação sobre as velas (preço bid); na VENDA, stop/alvo pelo ASK tick a tick (como o MT5). Sem slippage.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import analyst_engine
import mt5_connector as conn

DB = "analyst_history.db"
BRT = ZoneInfo("America/Sao_Paulo")
TF_SEC = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
TRACK_TFS = ["M1", "M5"]                 # tempos vigiados para os pares da sessão
EXPIRE_BARS = 40
COOLDOWN_BARS = 3
LOOP_SECONDS = 30

_pending: dict[tuple[str, str], dict] = {}
_viewed: dict[tuple[str, str], float] = {}     # pares que você abriu no gráfico (vigiados por 3 h)
_status = {"running": False, "last_cycle": None, "watching": 0, "errors": 0}
_lock = threading.Lock()

# login que está pedindo (cada usuário vê e mexe só nas entradas DELE). None = uso interno (sem filtro).
import contextvars as _cv
CURRENT_USER: _cv.ContextVar = _cv.ContextVar("fx_user", default=None)


def _own(user: dict | None) -> tuple[str, list]:
    """Filtro SQL 'entrada desse login'. As entradas antigas (sem dono) são do administrador."""
    if not user:
        return "1=1", []
    return "(user_id = ? OR (user_id IS NULL AND ? = 1))", [user["id"], 1 if user.get("role") == "admin" else 0]


def db():
    c = sqlite3.connect(DB, timeout=30)
    c.row_factory = sqlite3.Row
    return c


def init_db():
    with db() as c:
        c.execute("""CREATE TABLE IF NOT EXISTS signals (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            symbol TEXT, tf TEXT, side TEXT, entry REAL, sl REAL, tp1 REAL, tp2 REAL,
            rr1 REAL, rr2 REAL, zone_label TEXT, score INTEGER, digits INTEGER,
            planned_at INTEGER, opened_at INTEGER, status TEXT, result TEXT,
            tp1_at INTEGER, closed_at INTEGER, exit_price REAL, r REAL, checked_at INTEGER)""")
        cols = {r[1] for r in c.execute("PRAGMA table_info(signals)")}
        if "source" not in cols:
            c.execute("ALTER TABLE signals ADD COLUMN source TEXT DEFAULT 'ao vivo'")
        if "deleted_at" not in cols:                 # excluída pelo usuário: some do histórico, mas CONTINUA contando na gestão do dia
            c.execute("ALTER TABLE signals ADD COLUMN deleted_at INTEGER")
        if "user_id" not in cols:
            c.execute("ALTER TABLE signals ADD COLUMN user_id INTEGER")
        for col in ("lot", "risk_usd"):                  # lote e US$ em risco no momento do PEGUEI (gestão da mesa)
            if col not in cols:
                c.execute(f"ALTER TABLE signals ADD COLUMN {col} REAL")
        c.execute("CREATE INDEX IF NOT EXISTS ix_signals_open ON signals(status)")
        c.execute("CREATE TABLE IF NOT EXISTS watched (symbol TEXT, tf TEXT, at INTEGER, PRIMARY KEY (symbol, tf))")
        c.execute("CREATE INDEX IF NOT EXISTS ix_signals_time ON signals(opened_at)")


def watch(symbol: str, tf: str):
    """O painel avisa qual par/tempo você está vendo: entra na vigilância por 24 h (salvo no banco,
    sobrevive a reinícios). Na 1ª vez do dia, o dia desse par/tempo é refeito pelas velas."""
    first = (symbol, tf) not in _viewed
    with _lock:
        _viewed[(symbol, tf)] = time.time()
    try:
        with db() as c:
            c.execute("INSERT OR REPLACE INTO watched (symbol, tf, at) VALUES (?, ?, ?)", (symbol, tf, int(time.time())))
    except Exception:  # noqa: BLE001
        pass
    if first:
        threading.Thread(target=_safe_backfill, args=(symbol, tf), daemon=True).start()


def _safe_backfill(symbol: str, tf: str):
    try:
        conn.FAST.on = True
        try:
            backfill_day(symbol, tf)
        finally:
            conn.FAST.on = False
    except Exception:  # noqa: BLE001
        pass


def _watchlist() -> list[tuple[str, str]]:
    import symbols_catalog
    out = []
    try:
        tabs = {t["key"]: t["syms"] for t in symbols_catalog.catalog()["tabs"]}
        session = list(dict.fromkeys(tabs.get("night", []) + tabs.get("day", [])))
    except Exception:  # noqa: BLE001
        session = []
    for s in session:
        for tf in TRACK_TFS:
            out.append((s, tf))
    try:
        with db() as c:
            for r in c.execute("SELECT symbol, tf, at FROM watched WHERE at > ?", (int(time.time()) - 86400,)).fetchall():
                with _lock:
                    _viewed.setdefault((r["symbol"], r["tf"]), r["at"])
    except Exception:  # noqa: BLE001
        pass
    with _lock:
        for k, t in list(_viewed.items()):
            if time.time() - t > 86400:
                _viewed.pop(k, None)
            elif k not in out:
                out.insert(0, k)
    return out


def _m1_after(symbol: str, since: int):
    """Velas de M1 fechadas/em formação a partir de ``since`` (UTC epoch)."""
    n = int(min(1440, max(5, (time.time() - since) / 60 + 5)))
    df = conn.get_candles(symbol, "M1", n)
    if df.empty:
        return []
    return [r for r in df.itertuples() if int(r.time) >= since]


@conn._locked
def _ask_bars(symbol: str, since: int) -> dict:
    """VENDA sai pelo ASK (bid + spread), não pelo preço do gráfico (bid). Máxima e mínima do ASK por minuto, tick a
    tick, igual ao MetaTrader. {minuto UTC: (ask máx, ask mín)}."""
    import MetaTrader5 as mt5
    off = conn.server_offset()
    ticks = mt5.copy_ticks_range(symbol, int(since) + off, int(time.time()) + off + 60, mt5.COPY_TICKS_ALL)
    out: dict = {}
    if ticks is None:
        return out
    for tt, ask in zip(ticks["time"], ticks["ask"]):
        if ask <= 0:
            continue
        m = (int(tt) - off) // 60 * 60
        hi, lo = out.get(m, (ask, ask))
        out[m] = (max(hi, ask), min(lo, ask))
    return out


def _track_open(c, t: sqlite3.Row):
    """Avança uma entrada aberta vela a vela (M1)."""
    sell = t["side"] == "VENDA"
    since = max(t["opened_at"], t["checked_at"] or t["opened_at"])
    bars = _m1_after(t["symbol"], since)
    asks = {}
    if sell:
        try:
            asks = _ask_bars(t["symbol"], since)
        except Exception:  # noqa: BLE001
            asks = {}
    status = t["status"]
    upd = {}
    for b in bars:
        hi, lo, bt = float(b.high), float(b.low), int(b.time)
        if sell:                                           # venda: stop/alvo pelo ASK (como o MT5 executa)
            spr = (getattr(b, "spread", 0) or 0) * 10 ** -(t["digits"] or 5)
            hi, lo = asks.get(bt, (hi + spr, lo + spr))
        if status == "ATIVA":
            hit_sl = hi >= t["sl"] if sell else lo <= t["sl"]
            hit_tp1 = lo <= t["tp1"] if sell else hi >= t["tp1"]
            if hit_sl:                                     # stop (inclusive na mesma vela do alvo: conservador)
                upd = dict(status="FECHADA", result="STOP", closed_at=bt, exit_price=t["sl"], r=-1.0); break
            if hit_tp1 and bt == t["opened_at"]:
                continue                                   # vela da entrada: ordem desconhecida → não conta alvo
            if hit_tp1:
                status = "ALVO1"; upd = dict(status="ALVO1", result="ALVO1", tp1_at=bt, r=t["rr1"])
                hit_tp2 = lo <= t["tp2"] if sell else hi >= t["tp2"]
                if hit_tp2:
                    upd = dict(status="FECHADA", result="ALVO2", tp1_at=bt, closed_at=bt, exit_price=t["tp2"], r=t["rr2"]); break
                continue
        elif status == "ALVO1":
            hit_tp2 = lo <= t["tp2"] if sell else hi >= t["tp2"]
            back = hi >= t["entry"] if sell else lo <= t["entry"]
            if back and not hit_tp2:                       # voltou na entrada: fica com o alvo 1
                upd = dict(upd, status="FECHADA", result="ALVO1", closed_at=bt, exit_price=t["tp1"], r=t["rr1"]); break
            if hit_tp2:
                upd = dict(upd, status="FECHADA", result="ALVO2", closed_at=bt, exit_price=t["tp2"], r=t["rr2"]); break
    last_t = int(bars[-1].time) if bars else since
    if not upd.get("closed_at"):
        age = (time.time() - t["opened_at"]) / TF_SEC.get(t["tf"], 900)
        if age > EXPIRE_BARS:
            if status == "ALVO1":
                upd = dict(status="FECHADA", result="ALVO1", closed_at=last_t, exit_price=t["tp1"], r=t["rr1"])
            else:
                px = float(bars[-1].close) if bars else t["entry"]
                upd = dict(status="FECHADA", result="EXPIRADA", closed_at=last_t, exit_price=px, r=0.0)
    upd["checked_at"] = last_t
    sets = ", ".join(f"{k} = ?" for k in upd)
    c.execute(f"UPDATE signals SET {sets} WHERE id = ?", (*upd.values(), t["id"]))


def _process(symbol: str, tf: str):
    with db() as c:
        for t in c.execute("SELECT * FROM signals WHERE symbol = ? AND tf = ? AND status IN ('ATIVA','ALVO1')", (symbol, tf)).fetchall():
            _track_open(c, t)
        busy = c.execute("SELECT 1 FROM signals WHERE symbol = ? AND tf = ? AND status IN ('ATIVA','ALVO1')", (symbol, tf)).fetchone()
        last = c.execute("SELECT MAX(closed_at) FROM signals WHERE symbol = ? AND tf = ?", (symbol, tf)).fetchone()[0]
    key = (symbol, tf)
    cooling = last and time.time() - last < COOLDOWN_BARS * TF_SEC.get(tf, 900)
    # 1) o plano pendente da rodada anterior foi tocado?
    p = _pending.get(key)
    if p and not busy and not cooling:
        sell = p["side"] == "VENDA"
        for b in _m1_after(symbol, p["since"]):
            hi, lo = float(b.high), float(b.low)
            touched = hi >= p["entry"] if sell else lo <= p["entry"]
            blown = hi >= p["sl"] if sell else lo <= p["sl"]
            if touched:
                if blown:      # tocou entrada e stop na mesma vela: não dá para saber a ordem → descarta
                    break
                with db() as c:
                    c.execute("""INSERT INTO signals (symbol, tf, side, entry, sl, tp1, tp2, rr1, rr2, zone_label, score, digits,
                                 planned_at, opened_at, status, result, checked_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                              (symbol, tf, p["side"], p["entry"], p["sl"], p["tp1"], p["tp2"], p["rr1"], p["rr2"], p["zone_label"],
                               p["score"], p["digits"], p["since"], int(b.time), "ATIVA", "EM ANDAMENTO", int(b.time)))
                busy = True
                break
    # 2) novo plano pendente (o preferido do analista agora)
    a = analyst_engine.analyze(symbol, tf)
    v = a["verdict"]["action"]
    if v in ("COMPRA", "VENDA") and not busy:
        pl = a["plans"]["buy" if v == "COMPRA" else "sell"]
        last_bar = a["candles"][-1]["time"]
        _pending[key] = dict(side=pl["side"], entry=pl["entry"], sl=pl["sl"], tp1=pl["tp1"], tp2=pl["tp2"], rr1=pl["rr1"],
                             rr2=pl["rr2"], zone_label=pl["zone_label"], score=pl["score"], digits=a["digits"],
                             since=int(time.time()) // 60 * 60)
    else:
        _pending.pop(key, None)


def loop():
    while True:                               # banco ocupado na hora de ligar não pode matar o rastreador
        try:
            init_db()
            break
        except Exception:  # noqa: BLE001
            _status["errors"] += 1
            time.sleep(5)
    _status["running"] = True
    time.sleep(15)

    def _startup_backfill():              # ao ligar, refaz o dia desde 00:00 (não fica buraco quando o painel ficou desligado)
        for sym, tf in _watchlist():      # roda à parte: o acompanhamento ao vivo não espera por ele
            _safe_backfill(sym, tf)
        _status["backfilled"] = datetime.now(BRT).strftime("%H:%M:%S")
    threading.Thread(target=_startup_backfill, daemon=True, name="refaz-dia").start()
    while True:
        started = time.time()
        try:
            wl = _watchlist()
        except Exception:  # noqa: BLE001
            _status["errors"] += 1
            time.sleep(10)
            continue
        _status["watching"] = len(wl)
        for sym, tf in wl:
            try:
                conn.FAST.on = True                     # baixa prioridade: nunca atrasa a tela
                try:
                    _process(sym, tf)
                finally:
                    conn.FAST.on = False
            except Exception:  # noqa: BLE001 - um par com problema não para os outros
                _status["errors"] += 1
        _status["last_cycle"] = datetime.now(BRT).strftime("%H:%M:%S")
        time.sleep(max(5, LOOP_SECONDS - (time.time() - started)))


def start():
    threading.Thread(target=loop, daemon=True, name="rastreador").start()


# ------------------------------------------------------------------ consultas do painel
def history(date_from: str | None, date_to: str | None, symbol: str | None, side: str | None,
            result: str | None, tf: str | None, source: str | None = "manual", user: dict | None = None) -> dict:
    init_db()
    user = user or CURRENT_USER.get()
    own, own_args = _own(user)
    q, args = "SELECT * FROM signals WHERE deleted_at IS NULL", []
    if source == "manual":                       # padrão: só as entradas que VOCÊ (esse login) pegou
        q += f" AND source = 'manual' AND {own}"; args += own_args
    elif source == "auto":                       # sinais do analista (rastreados sozinhos), para estudo
        q += " AND COALESCE(source, 'ao vivo') != 'manual'"
    else:                                        # tudo: sinais do analista + as entradas desse login
        q += f" AND (COALESCE(source, 'ao vivo') != 'manual' OR {own})"; args += own_args
    if date_from:
        q += " AND opened_at >= ?"; args.append(int(datetime.fromisoformat(date_from).replace(tzinfo=BRT).timestamp()))
    if date_to:
        q += " AND opened_at < ?"; args.append(int((datetime.fromisoformat(date_to).replace(tzinfo=BRT) + timedelta(days=1)).timestamp()))
    if symbol:
        q += " AND symbol = ?"; args.append(symbol)
    if side in ("COMPRA", "VENDA"):
        q += " AND side = ?"; args.append(side)
    if tf:
        q += " AND tf = ?"; args.append(tf)
    if result == "WIN":
        q += " AND result IN ('ALVO1','ALVO2')"
    elif result == "LOSS":
        q += " AND result = 'STOP'"
    elif result in ("ALVO1", "ALVO2", "STOP", "EXPIRADA"):
        q += " AND result = ?"; args.append(result)
    elif result == "ABERTA":
        q += " AND status IN ('ATIVA','ALVO1')"
    q += " ORDER BY opened_at DESC LIMIT 2000"
    with db() as c:
        rows = [dict(r) for r in c.execute(q, args).fetchall()]
        symbols = [r[0] for r in c.execute("SELECT DISTINCT symbol FROM signals ORDER BY symbol").fetchall()]   # lista todos os ativos
    closed = [r for r in rows if r["status"] == "FECHADA"]
    wins = [r for r in closed if r["result"] in ("ALVO1", "ALVO2")]
    losses = [r for r in closed if r["result"] == "STOP"]
    decided = len(wins) + len(losses)
    by_day: dict[str, dict] = {}
    for r in closed:
        d = datetime.fromtimestamp(r["opened_at"], BRT).strftime("%Y-%m-%d")
        x = by_day.setdefault(d, {"day": d, "win": 0, "loss": 0, "r": 0.0})
        x["win"] += r["result"] in ("ALVO1", "ALVO2"); x["loss"] += r["result"] == "STOP"; x["r"] += r["r"] or 0
    stats = {
        "entries": len(rows), "open": sum(r["status"] in ("ATIVA", "ALVO1") for r in rows),
        "wins": len(wins), "losses": len(losses), "alvo1": sum(r["result"] == "ALVO1" for r in closed),
        "alvo2": sum(r["result"] == "ALVO2" for r in closed), "expired": sum(r["result"] == "EXPIRADA" for r in closed),
        "winrate": round(len(wins) / decided * 100, 1) if decided else None,
        "r_total": round(sum(r["r"] or 0 for r in closed), 2),
        "by_day": sorted(by_day.values(), key=lambda x: x["day"]),
    }
    return {"rows": rows, "stats": stats, "symbols": symbols, "tracker": dict(_status)}



# ------------------------------------------------------------------ refazer o dia (velas reais, sem olhar o futuro)
def _resolve(t: dict, bars) -> dict:
    """Mesma regra do acompanhamento ao vivo, sobre uma lista de velas M1 já conhecidas."""
    sell = t["side"] == "VENDA"
    status, upd = "ATIVA", {}
    for b in bars:
        hi, lo, bt = float(b.high), float(b.low), int(b.time)
        if status == "ATIVA":
            hit_sl = hi >= t["sl"] if sell else lo <= t["sl"]
            hit_tp1 = lo <= t["tp1"] if sell else hi >= t["tp1"]
            if hit_sl:
                return dict(status="FECHADA", result="STOP", closed_at=bt, exit_price=t["sl"], r=-1.0)
            if hit_tp1 and bt == t["opened_at"]:
                continue
            if hit_tp1:
                status = "ALVO1"; upd = dict(status="ALVO1", result="ALVO1", tp1_at=bt, r=t["rr1"])
                if (lo <= t["tp2"] if sell else hi >= t["tp2"]):
                    return dict(status="FECHADA", result="ALVO2", tp1_at=bt, closed_at=bt, exit_price=t["tp2"], r=t["rr2"])
        else:
            hit_tp2 = lo <= t["tp2"] if sell else hi >= t["tp2"]
            back = hi >= t["entry"] if sell else lo <= t["entry"]
            if hit_tp2:
                return dict(upd, status="FECHADA", result="ALVO2", closed_at=bt, exit_price=t["tp2"], r=t["rr2"])
            if back:
                return dict(upd, status="FECHADA", result="ALVO1", closed_at=bt, exit_price=t["tp1"], r=t["rr1"])
        if (bt - t["opened_at"]) / TF_SEC.get(t["tf"], 900) > EXPIRE_BARS:
            if status == "ALVO1":
                return dict(upd, status="FECHADA", result="ALVO1", closed_at=bt, exit_price=t["tp1"], r=t["rr1"])
            return dict(status="FECHADA", result="EXPIRADA", closed_at=bt, exit_price=float(b.close), r=0.0)
    return upd or dict(status="ATIVA", result="EM ANDAMENTO")


def backfill_day(symbol: str, tf: str = "M15") -> dict:
    """Refaz HOJE (desde 00:00 de Brasília) as marcações do analista nesse par e grava as entradas que aconteceram.

    Em cada vela fechada, o analista vê só o que existia até ali (velas fechadas do tempo e do H4); o plano
    preferido fica pendente até a próxima vela; se o M1 tocou a entrada, a operação é simulada até stop/alvo.
    """
    init_db()
    tfs = TF_SEC.get(tf, 900)
    start = int(datetime.now(BRT).replace(hour=0, minute=0, second=0, microsecond=0).timestamp())
    now = int(time.time())
    n_tf = analyst_engine.LOOKBACK + (now - start) // tfs + 5
    df_all = conn.get_candles(symbol, tf, int(n_tf))
    h4_all = conn.get_candles(symbol, "H4", 400)
    specs = conn.get_symbol_specs(symbol)
    m1 = _m1_after(symbol, start - 60)
    if df_all.empty or not m1:
        return {"symbol": symbol, "added": 0, "note": "sem velas"}
    with db() as c:
        existing = [dict(r) for r in c.execute("SELECT opened_at, closed_at, status FROM signals WHERE symbol = ? AND tf = ? AND opened_at >= ?",
                                               (symbol, tf, start - 86400)).fetchall()]
    def overlaps(t0):
        for e in existing:
            end = e["closed_at"] or now
            if e["opened_at"] - tfs <= t0 <= end + COOLDOWN_BARS * tfs:
                return True
        return False
    added, busy_until, pending = [], 0, None
    times = df_all["time"].tolist()
    for i, t_open in enumerate(times):
        t_close = int(t_open) + tfs
        if t_close < start or t_close > now:
            continue
        # 1) o plano pendente da vela anterior foi tocado até esta vela fechar?
        if pending and t_close > busy_until:
            sell = pending["side"] == "VENDA"
            for b in m1:
                bt = int(b.time)
                if bt < pending["since"] or bt >= t_close:
                    continue
                touched = float(b.high) >= pending["entry"] if sell else float(b.low) <= pending["entry"]
                blown = float(b.high) >= pending["sl"] if sell else float(b.low) <= pending["sl"]
                if touched:
                    if not blown and not overlaps(bt):
                        t = dict(pending, symbol=symbol, tf=tf, opened_at=bt)
                        res = _resolve(t, [x for x in m1 if int(x.time) >= bt])
                        row = dict(t, **res)
                        added.append(row)
                        busy_until = (res.get("closed_at") or now) + COOLDOWN_BARS * tfs
                    break
        pending = None
        if t_close <= busy_until:
            continue
        # 2) o que o analista marcaria com o que existia neste momento
        df = df_all.iloc[: i + 1].tail(analyst_engine.LOOKBACK).reset_index(drop=True)
        h4 = h4_all[h4_all["time"] + 14400 <= t_close].reset_index(drop=True)
        if len(df) < 60 or len(h4) < 20:
            continue
        time.sleep(0.004)          # cede a vez: refazer o dia é trabalho de fundo, a tela (preço/gráfico) passa na frente
        try:
            a = analyst_engine.analyze(symbol, tf, frames=(df, h4, specs))
        except Exception:  # noqa: BLE001
            continue
        v = a["verdict"]["action"]
        if v in ("COMPRA", "VENDA"):
            pl = a["plans"]["buy" if v == "COMPRA" else "sell"]
            pending = dict(side=pl["side"], entry=pl["entry"], sl=pl["sl"], tp1=pl["tp1"], tp2=pl["tp2"], rr1=pl["rr1"],
                           rr2=pl["rr2"], zone_label=pl["zone_label"], score=pl["score"], digits=a["digits"], since=t_close)
    with db() as c:
        for r in added:
            c.execute("""INSERT INTO signals (symbol, tf, side, entry, sl, tp1, tp2, rr1, rr2, zone_label, score, digits, planned_at,
                         opened_at, status, result, tp1_at, closed_at, exit_price, r, checked_at, source)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                      (r["symbol"], r["tf"], r["side"], r["entry"], r["sl"], r["tp1"], r["tp2"], r["rr1"], r["rr2"], r["zone_label"],
                       r["score"], r["digits"], r["since"], r["opened_at"], r["status"], r.get("result", "EM ANDAMENTO"),
                       r.get("tp1_at"), r.get("closed_at"), r.get("exit_price"), r.get("r"),
                       r.get("closed_at") or int(time.time()), "refeito"))
    return {"symbol": symbol, "added": len(added),
            "rows": [{k: r.get(k) for k in ("side", "entry", "sl", "tp1", "tp2", "opened_at", "result", "r")} for r in added]}



# ------------------------------------------------------------------ entradas que VOCÊ pegou
def add_manual(symbol: str, tf: str, side: str, entry: float, sl: float, tp1: float, tp2: float,
               opened_at: int | None = None, zone_label: str = "", score: int | None = None, user_id: int | None = None,
               lot: float | None = None, risk_usd: float | None = None) -> dict:
    """Registra uma entrada que você pegou. O rastreador acompanha até stop / alvo 1 / alvo 2 (mesma regra)."""
    init_db()
    sell = side == "VENDA"
    if (sell and not (tp2 <= tp1 < entry < sl)) and (sell and not (tp1 < entry < sl)):
        raise ValueError("Na venda o stop tem que estar acima da entrada e o alvo abaixo.")
    if (not sell) and not (sl < entry < tp1):
        raise ValueError("Na compra o stop tem que estar abaixo da entrada e o alvo acima.")
    risk = abs(entry - sl)
    rr1, rr2 = round(abs(tp1 - entry) / risk, 2), round(abs(tp2 - entry) / risk, 2)
    digits = int(conn.get_symbol_specs(symbol)["digits"])
    t0 = int(opened_at or time.time()) // 60 * 60
    with db() as c:
        cur = c.execute("""INSERT INTO signals (symbol, tf, side, entry, sl, tp1, tp2, rr1, rr2, zone_label, score, digits, planned_at,
                           opened_at, status, result, checked_at, source, user_id, lot, risk_usd)
                           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'manual', ?, ?, ?)""",
                        (symbol, tf, side, round(entry, digits), round(sl, digits), round(tp1, digits), round(tp2, digits), rr1, rr2,
                         zone_label, score, digits, t0, t0, "ATIVA", "EM ANDAMENTO", t0, user_id, lot, risk_usd))
        new_id = cur.lastrowid
        row = c.execute("SELECT * FROM signals WHERE id = ?", (new_id,)).fetchone()
        _track_open(c, row)                      # se já passou tempo (registro atrasado), resolve com as velas
        row = dict(c.execute("SELECT * FROM signals WHERE id = ?", (new_id,)).fetchone())
    with _lock:                                  # o par passa a ser vigiado para acompanhar a entrada
        _viewed[(symbol, tf)] = time.time()
    return row


@conn._locked
def _mt5_exit(symbol: str, since: int):
    """Última SAÍDA desse par no MetaTrader depois que a entrada abriu (preço e hora reais). None se não achar."""
    import MetaTrader5 as mt5
    conn.ensure_connected()
    off = conn.server_offset()
    deals = mt5.history_deals_get(since + off - 3600, int(time.time()) + off + 3600) or []
    outs = [d for d in deals if d.symbol == symbol and d.entry in (mt5.DEAL_ENTRY_OUT, mt5.DEAL_ENTRY_OUT_BY) and int(d.time) - off >= since - 120]
    if not outs:
        return None
    d = max(outs, key=lambda x: x.time)
    return {"price": float(d.price), "at": int(d.time) - off, "profit": float(d.profit)}


def close_manual(trade_id: int, exit_price: float | None = None, preview: bool = False, user: dict | None = None,
                 target: int | None = None) -> dict:
    """"Saí aqui": encerra uma entrada SUA com o preço em que você saiu (do MT5, ou o preço de agora, ou o que você digitar).
    Lucro conta como WIN (alvo 1, ou alvo 2 se passou dele), prejuízo como LOSS (stop) e zero a zero não conta."""
    init_db()
    with db() as c:
        own, own_args = _own(user)
        row = c.execute(f"SELECT * FROM signals WHERE id = ? AND source = 'manual' AND {own}", [trade_id, *own_args]).fetchone()
    if not row:
        raise ValueError("Entrada não encontrada no seu histórico.")
    t = dict(row)
    if target in (1, 2):
        # "Saí no alvo 1 / alvo 2": registra a saída EXATAMENTE no alvo, com o R do alvo. Vale também para corrigir
        # uma entrada que o rastreador já fechou (ex.: contou alvo 2, mas você saiu no alvo 1).
        px = t["tp1"] if target == 1 else t["tp2"]
        rv = t["rr1"] if target == 1 else t["rr2"]
        res = "ALVO1" if target == 1 else "ALVO2"
        at = (t["closed_at"] if t["status"] == "FECHADA" and t["result"] == res else None) or              (t["tp1_at"] if target == 1 and t.get("tp1_at") else None) or int(time.time())
        out = {"id": trade_id, "symbol": t["symbol"], "side": t["side"], "entry": t["entry"], "exit_price": px, "r": rv,
               "result": res, "source": f"saída no alvo {target}", "closed_at": at, "profit": None, "digits": t["digits"]}
        if not preview:
            with db() as c:
                c.execute("UPDATE signals SET status = 'FECHADA', result = ?, exit_price = ?, closed_at = ?, r = ?, checked_at = ?, "
                          "tp1_at = COALESCE(tp1_at, ?) WHERE id = ?", (res, px, at, rv, at, at, trade_id))
        return out
    if t["status"] == "FECHADA":
        raise ValueError("Essa entrada já está encerrada no histórico.")
    sell = t["side"] == "VENDA"
    src, at, profit = "digitado por você", int(time.time()), None
    if exit_price is None:
        mx = None
        try:                                          # a saída real no MT5 só vale para o administrador (o MT5 é dele)
            mx = _mt5_exit(t["symbol"], t["opened_at"]) if (not user or user.get("role") == "admin") else None
        except Exception:  # noqa: BLE001
            mx = None
        if mx:
            exit_price, at, profit, src = mx["price"], mx["at"], mx["profit"], "sua saída no MetaTrader"
        else:
            sp = conn.get_symbol_specs(t["symbol"])
            exit_price, src = (sp["ask"] if sell else sp["bid"]), "preço de agora"
    exit_price = round(float(exit_price), t["digits"] or 5)
    risk = abs(t["entry"] - t["sl"]) or 1e-9
    r = round(((t["entry"] - exit_price) if sell else (exit_price - t["entry"])) / risk, 2)
    if r > 0.05:
        result = "ALVO2" if r >= (t["rr2"] or 99) else "ALVO1"
    elif r < -0.05:
        result = "STOP"
    else:
        result = "EXPIRADA"                       # zero a zero: não conta como win nem loss
    out = {"id": trade_id, "symbol": t["symbol"], "side": t["side"], "entry": t["entry"], "exit_price": exit_price, "r": r,
           "result": result, "source": src, "closed_at": at, "profit": profit, "digits": t["digits"]}
    if preview:
        return out
    with db() as c:
        c.execute("UPDATE signals SET status = 'FECHADA', result = ?, exit_price = ?, closed_at = ?, r = ?, checked_at = ?, "
                  "tp1_at = CASE WHEN ? IN ('ALVO1','ALVO2') THEN COALESCE(tp1_at, ?) ELSE tp1_at END WHERE id = ?",
                  (result, exit_price, at, r, at, result, at, trade_id))
    return out


DELETE_WINDOW = 5 * 60          # só dá para excluir uma entrada ABERTA nos primeiros 5 min (corrigir registro errado)


def delete_manual(trade_id: int, user: dict | None = None) -> bool:
    """Excluir NÃO apaga: a entrada some do histórico, mas continua contando no stop/meta do dia (não dá para burlar a trava).
    Entrada encerrada não pode ser excluída; aberta, só nos primeiros 5 minutos."""
    init_db()
    own, own_args = _own(user)
    with db() as c:
        row = c.execute(f"SELECT * FROM signals WHERE id = ? AND source = 'manual' AND {own} AND deleted_at IS NULL",
                        [trade_id, *own_args]).fetchone()
        if not row:
            raise ValueError("Entrada não encontrada no seu histórico.")
        if row["status"] == "FECHADA":
            raise ValueError("Essa entrada já foi encerrada e não pode ser excluída: ela conta no resultado do dia (stop e meta do dia).")
        if time.time() - (row["opened_at"] or 0) > DELETE_WINDOW + 60:
            raise ValueError("Só dá para excluir nos primeiros 5 minutos depois de registrar (para corrigir um registro errado). "
                             "Essa entrada continua valendo.")
        c.execute("UPDATE signals SET deleted_at = ? WHERE id = ?", (int(time.time()), trade_id))
    return True
