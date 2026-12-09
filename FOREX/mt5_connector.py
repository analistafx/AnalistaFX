import MetaTrader5 as mt5
import pandas as pd
from datetime import datetime, timezone

TIMEFRAMES = {
    "M1": mt5.TIMEFRAME_M1,
    "M5": mt5.TIMEFRAME_M5,
    "M15": mt5.TIMEFRAME_M15,
    "M30": mt5.TIMEFRAME_M30,
    "H1": mt5.TIMEFRAME_H1,
    "H4": mt5.TIMEFRAME_H4,
    "D1": mt5.TIMEFRAME_D1,
}

_CONN = {"ok": False, "at": 0.0}


def ensure_connected():
    """Conecta UMA vez. mt5.initialize() custa ~0,4 s por chamada (o preço em si custa 0,03 ms) e era chamado antes de
    TODA consulta — isso deixava tudo lento. Agora: confere a conexão no máximo a cada 5 s (terminal_info, ~4 ms) e só
    chama initialize() de novo se ela tiver caído."""
    import time as _t
    now = _t.time()
    if _CONN["ok"] and now - _CONN["at"] < 5:
        return True
    if _CONN["ok"] and mt5.terminal_info() is not None:
        _CONN["at"] = now
        return True
    if not mt5.initialize():
        _CONN["ok"] = False
        raise RuntimeError(f"Erro ao conectar no MT5: {mt5.last_error()}")
    _CONN.update(ok=True, at=_t.time())
    return True

def get_account_snapshot():
    ensure_connected()
    acc = mt5.account_info()
    positions = mt5.positions_get() or []
    return {
        "login": acc.login,
        "server": acc.server,
        "balance": round(acc.balance, 2),
        "equity": round(acc.equity, 2),
        "profit": round(acc.profit, 2),
        "margin": round(acc.margin, 2),
        "free_margin": round(acc.margin_free, 2),
        "margin_level": round(acc.margin_level, 2) if acc.margin > 0 else 9999.0,
        "open_positions": [
            {
                "ticket": p.ticket,
                "symbol": p.symbol,
                "type": "BUY" if p.type == 0 else "SELL",
                "volume": p.volume,
                "price_open": p.price_open,
                "sl": p.sl,
                "tp": p.tp,
                "price_current": p.price_current,
                "profit": round(p.profit, 2),
            }
            for p in positions
        ],
    }

import threading as _threading
FAST = _threading.local()   # FAST.on = True: leitura rápida (sem esperar o MT5 baixar histórico)
TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}
_OFFSET = {"value": None, "at": 0.0}


def server_offset() -> int:
    """Quantos segundos o relógio do servidor da corretora está à frente do UTC (ex.: UTC+2 → 7200).

    O MT5 entrega as velas no horário do SERVIDOR; sem esta correção o gráfico fica horas adiantado.
    """
    import time as _t
    if _OFFSET["value"] is not None and _t.time() - _OFFSET["at"] < 600:
        return _OFFSET["value"]
    ensure_connected()
    newest = 0
    for ref in ("BTCUSD", "ETHUSD", "EURUSD", "XAUUSD", "GBPUSD"):   # cripto negocia 24 h: tick sempre recente
        mt5.symbol_select(ref, True)
        tk = mt5.symbol_info_tick(ref)
        if tk is not None:
            newest = max(newest, int(tk.time))
    if not newest:
        return _OFFSET["value"] or 0
    off = int(round((newest - _t.time()) / 1800.0)) * 1800      # fusos andam de meia em meia hora
    _OFFSET.update(value=off, at=_t.time())
    return off


def get_candles(mt5_symbol: str, tf: str = "M15", count: int = 120) -> pd.DataFrame:
    """Velas fechadas + a em formação, com ``time`` em UTC de verdade (já descontado o fuso do servidor)."""
    import time as _t
    ensure_connected()
    mt5.symbol_select(mt5_symbol, True)
    rates = mt5.copy_rates_from_pos(mt5_symbol, TIMEFRAMES[tf], 0, count)
    # par que não estava aberto no MT5: o 1º pedido devolve o histórico VELHO guardado no PC enquanto o
    # terminal baixa o atual. Espera (até ~4 s) a última vela ficar perto do último preço recebido.
    tick = mt5.symbol_info_tick(mt5_symbol)
    for _ in range(0 if getattr(FAST, "on", False) else 14):   # cards da tela: não esperam o histórico baixar
        if rates is None or len(rates) == 0 or tick is None:
            break
        if int(tick.time) - int(rates[-1]["time"]) <= 2 * TF_SECONDS.get(tf, 900):
            break
        _t.sleep(0.3)
        rates = mt5.copy_rates_from_pos(mt5_symbol, TIMEFRAMES[tf], 0, count)
        tick = mt5.symbol_info_tick(mt5_symbol)
    if rates is None or len(rates) == 0:
        return pd.DataFrame()
    df = pd.DataFrame(rates)
    df["time"] = df["time"].astype("int64") - server_offset()
    df["time_dt"] = pd.to_datetime(df["time"], unit="s", utc=True).dt.tz_convert("America/Sao_Paulo")
    return df

def get_symbol_specs(mt5_symbol: str):
    ensure_connected()
    mt5.symbol_select(mt5_symbol, True)
    info = mt5.symbol_info(mt5_symbol)
    tick = mt5.symbol_info_tick(mt5_symbol)
    if info is None or tick is None:
        raise ValueError(f"Símbolo {mt5_symbol} não encontrado no MT5")
    return {
        "symbol": mt5_symbol,
        "bid": tick.bid,
        "ask": tick.ask,
        "spread_points": info.spread,
        "point": info.point,
        "digits": info.digits,
        "tick_value": info.trade_tick_value,
        "tick_size": info.trade_tick_size,
        "vol_min": info.volume_min,
        "vol_max": info.volume_max,
        "vol_step": info.volume_step,
    }

def send_market_order(mt5_symbol: str, action: str, lot: float, sl: float, tp: float, comment: str = "AI_Desk"):
    ensure_connected()
    specs = get_symbol_specs(mt5_symbol)
    order_type = mt5.ORDER_TYPE_BUY if action == "BUY" else mt5.ORDER_TYPE_SELL
    price = specs["ask"] if action == "BUY" else specs["bid"]
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "symbol": mt5_symbol,
        "volume": float(lot),
        "type": order_type,
        "price": price,
        "sl": round(sl, specs["digits"]),
        "tp": round(tp, specs["digits"]),
        "deviation": 20,
        "magic": 202611,
        "comment": comment[:31],
        "type_time": mt5.ORDER_TIME_GTC,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    res = mt5.order_send(req)
    return {"retcode": res.retcode, "comment": res.comment, "order": res.order, "price": res.price}

def manage_position(ticket: int, mode: str):
    ensure_connected()
    pos = next((p for p in (mt5.positions_get() or []) if p.ticket == ticket), None)
    if not pos:
        return {"ok": False, "error": "Posição não encontrada"}

    info = mt5.symbol_info(pos.symbol)
    tick = mt5.symbol_info_tick(pos.symbol)

    if mode == "breakeven":
        offset = 5 * info.point
        new_sl = pos.price_open + offset if pos.type == 0 else pos.price_open - offset
        req = {
            "action": mt5.TRADE_ACTION_SLTP,
            "position": ticket,
            "symbol": pos.symbol,
            "sl": round(new_sl, info.digits),
            "tp": pos.tp,
        }
        res = mt5.order_send(req)
        return {"ok": res.retcode == mt5.TRADE_RETCODE_DONE, "comment": res.comment}

    close_vol = pos.volume if mode == "close" else max(info.volume_min, round((pos.volume / 2) / info.volume_step) * info.volume_step)
    order_type = mt5.ORDER_TYPE_SELL if pos.type == 0 else mt5.ORDER_TYPE_BUY
    price = tick.bid if pos.type == 0 else tick.ask
    req = {
        "action": mt5.TRADE_ACTION_DEAL,
        "position": ticket,
        "symbol": pos.symbol,
        "volume": float(round(close_vol, 2)),
        "type": order_type,
        "price": price,
        "deviation": 20,
        "magic": 202611,
        "type_filling": mt5.ORDER_FILLING_IOC,
    }
    res = mt5.order_send(req)
    return {"ok": res.retcode == mt5.TRADE_RETCODE_DONE, "comment": res.comment}


# --- O monitor automático roda em paralelo com o painel: a biblioteca do MT5 não aceita duas
# chamadas ao mesmo tempo, então cada função acima passa por uma trava (uma chamada por vez).
import functools
import threading

_LOCK = threading.RLock()


_WANT = [0]                      # quantos pedidos PRIORITÁRIOS (gráfico da tela, preço ao vivo) estão esperando/rodando
_WANT_LOCK = threading.Lock()
_DEPTH = threading.local()       # chamada aninhada da mesma thread (já tem a trava): não espera de novo


def _locked(fn):
    """Uma chamada ao MT5 por vez. Leituras de fundo (FAST.on: cards, pré-aquecimento) cedem a vez:
    enquanto houver pedido do gráfico que você está vendo, elas esperam — o gráfico nunca fica na fila."""
    import time as _t

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        depth = getattr(_DEPTH, "n", 0)
        low = getattr(FAST, "on", False)
        if low and depth == 0:
            # fundo: só entra quando ninguém do gráfico está esperando — e confere de novo já com a trava
            while True:
                while _WANT[0] > 0:
                    _t.sleep(0.02)
                _LOCK.acquire()
                if _WANT[0] == 0:
                    break
                _LOCK.release()
                _t.sleep(0.02)
        else:
            if not low:
                with _WANT_LOCK:
                    _WANT[0] += 1
            _LOCK.acquire()
        _DEPTH.n = depth + 1
        try:
            return fn(*args, **kwargs)
        finally:
            _DEPTH.n = depth
            _LOCK.release()
            if not (low and depth == 0) and not low:
                with _WANT_LOCK:
                    _WANT[0] -= 1
    return wrapper


from contextlib import contextmanager as _cm


_CARDS = [0]


@_cm
def cards():
    """Pedido dos cards da tela: o pré-aquecimento espera enquanto houver um em andamento."""
    with _WANT_LOCK:
        _CARDS[0] += 1
    try:
        yield
    finally:
        with _WANT_LOCK:
            _CARDS[0] -= 1


def cards_busy() -> bool:
    return _CARDS[0] > 0


@_cm
def priority():
    """Segura a vez durante uma análise inteira (várias consultas seguidas): o fundo não entra no meio."""
    with _WANT_LOCK:
        _WANT[0] += 1
    try:
        yield
    finally:
        with _WANT_LOCK:
            _WANT[0] -= 1


for _name in ("ensure_connected", "get_account_snapshot", "get_candles", "get_symbol_specs",
              "send_market_order", "manage_position", "server_offset"):
    globals()[_name] = _locked(globals()[_name])


@_locked
def list_symbols():
    """Pares do MT5: primeiro os da Observação do Mercado (os que você usa), depois o resto."""
    ensure_connected()
    out = []
    for s in mt5.symbols_get() or []:
        out.append({"name": s.name, "desc": s.description, "visible": bool(s.visible), "path": s.path})
    out.sort(key=lambda x: (not x["visible"], x["name"]))
    return out


@_locked
def live_tick(mt5_symbol: str, tf: str = "M15"):
    """Preço agora + a vela em formação (para o gráfico andar ao vivo)."""
    ensure_connected()
    mt5.symbol_select(mt5_symbol, True)
    tick = mt5.symbol_info_tick(mt5_symbol)
    rates = mt5.copy_rates_from_pos(mt5_symbol, TIMEFRAMES[tf], 0, 2)
    if tick is None or rates is None or len(rates) == 0:
        return None
    r = rates[-1]
    off = server_offset()
    return {"bid": tick.bid, "ask": tick.ask, "time": int(tick.time) - off,
            "candle": {"time": int(r["time"]) - off, "open": float(r["open"]), "high": float(r["high"]),
                       "low": float(r["low"]), "close": float(r["close"])}}
