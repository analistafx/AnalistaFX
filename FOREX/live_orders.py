"""Envio de ordens ao MetaTrader quando você clica em PEGUEI — SÓ EM CONTA DEMO.

Proteções:
  • desligado por padrão: só envia se você ligar o botão "Ordens MT5" na tela (fica salvo em settings.json);
  • recusa conta REAL (account_info().trade_mode == REAL) — só DEMO/CONTEST (FTMO demo/desafio);
  • a tela pede confirmação com par, lado, lote, stop, alvo e risco em US$ antes de enviar;
  • o lote é recalculado com o SALDO REAL da conta do MT5 e o risco % da tela (máx. 2% por ordem);
  • ordem a mercado com stop e ALVO 2 (TP) já na ordem; recusa se o preço já passou do stop ou do alvo 1;
  • GESTÃO APROVADA NO PLANO DE AÇÃO (01/12): quando o preço bate o ALVO 1, o stop vai para o preço de entrada
    e a posição segue até o alvo 2 (se voltar, sai no zero a zero). Quem faz isso é o vigia protect_loop();
  • tudo que é enviado e a resposta da corretora vão para live_orders.log.
Não guarda login nem senha: usa o MetaTrader que já está aberto e logado no seu PC.

Para DESFAZER: apague este arquivo e restaure app.py / analista.html da pasta _backup_antes_ordens.
Para voltar a fechar tudo no alvo 1: restaure os arquivos da pasta _backup_antes_segura.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from pathlib import Path

import MetaTrader5 as mt5

import analyst_engine
import mt5_connector as conn

MAX_RISK_PCT = 2.0
MAGIC = 202612
LOG = Path(__file__).with_name("live_orders.log")
PROTECT = Path(__file__).with_name("live_protect.json")      # posições abertas pelo PEGUEI esperando o alvo 1
SETTINGS = Path(__file__).with_name("settings.json")
MODES = {0: "DEMO", 1: "CONTEST", 2: "REAL"}


def _settings() -> dict:
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def enabled() -> bool:
    return bool(_settings().get("live_orders"))


def set_enabled(on: bool) -> dict:
    s = _settings()
    s["live_orders"] = bool(on)
    SETTINGS.write_text(json.dumps(s), encoding="utf-8")
    _log({"event": "LIGADO" if on else "DESLIGADO"})
    return status()


def _log(d: dict) -> None:
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(json.dumps(dict(d, at=datetime.now().strftime("%Y-%m-%d %H:%M:%S")), ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


@conn._locked
def status() -> dict:
    conn.ensure_connected()
    acc, term = mt5.account_info(), mt5.terminal_info()
    if acc is None:
        return {"connected": False, "enabled": enabled(), "error": "MetaTrader aberto, mas sem conta logada"}
    mode = MODES.get(acc.trade_mode, str(acc.trade_mode))
    return {"connected": True, "enabled": enabled(), "login": acc.login, "server": acc.server, "name": acc.name,
            "mode": mode, "demo": mode != "REAL", "balance": round(acc.balance, 2), "equity": round(acc.equity, 2),
            "currency": acc.currency, "algo_trading": bool(term and term.trade_allowed),
            "account_trade_allowed": bool(acc.trade_allowed and acc.trade_expert)}


def _fillings(sym_info) -> list[int]:
    fm = getattr(sym_info, "filling_mode", 0) or 0
    out = []
    if fm & 1:
        out.append(mt5.ORDER_FILLING_FOK)
    if fm & 2:
        out.append(mt5.ORDER_FILLING_IOC)
    out.append(mt5.ORDER_FILLING_RETURN)
    return out


def _check(symbol: str, side: str, sl: float, tp: float, tp1: float | None = None) -> tuple[dict, dict, float]:
    st = status()
    if not st.get("connected"):
        raise RuntimeError(st.get("error") or "MetaTrader não conectado")
    if not st["enabled"]:
        raise RuntimeError("Envio de ordens está DESLIGADO (ligue o botão 'Ordens MT5')")
    if not st["demo"]:
        raise RuntimeError(f"A conta {st['login']} ({st['server']}) é REAL. Por segurança, só envio em conta DEMO.")
    if not st["algo_trading"]:
        raise RuntimeError("Ligue o botão 'Algo Trading' no MetaTrader (fica verde) para ele aceitar ordens.")
    if not st["account_trade_allowed"]:
        raise RuntimeError("A corretora não está permitindo operação automática nesta conta agora.")
    specs = conn.get_symbol_specs(symbol)
    price = specs["ask"] if side == "COMPRA" else specs["bid"]
    if side == "COMPRA" and not (sl < price < tp):
        raise RuntimeError(f"O preço agora ({price}) já está fora do plano (stop {sl} / alvo {tp}). Não enviei.")
    if side == "VENDA" and not (tp < price < sl):
        raise RuntimeError(f"O preço agora ({price}) já está fora do plano (stop {sl} / alvo {tp}). Não enviei.")
    if tp1 is not None and ((side == "COMPRA" and price >= tp1) or (side == "VENDA" and price <= tp1)):
        raise RuntimeError(f"O preço agora ({price}) já passou do alvo 1 ({tp1}). Não enviei: a entrada já andou.")
    return st, specs, price


def preview(symbol: str, side: str, sl: float, tp: float, risk_pct: float, tp1: float | None = None) -> dict:
    """O que SERIA enviado (para a confirmação na tela). Não envia nada. tp = alvo 2 (TP da ordem); tp1 = onde o stop vai para a entrada."""
    risk_pct = min(float(risk_pct), MAX_RISK_PCT)
    st, specs, price = _check(symbol, side, sl, tp, tp1)
    size = analyst_engine.lot_for(specs, price, sl, st["balance"], risk_pct)
    return {"symbol": symbol, "side": side, "price": price, "sl": sl, "tp": tp, "tp1": tp1, "lot": size["lot"], "risk_usd": size["risk_usd"],
            "below_min": size.get("below_min", False), "risk_pct": risk_pct, "account": st}


def send(symbol: str, side: str, sl: float, tp: float, risk_pct: float, lot: float | None = None, tp1: float | None = None) -> dict:
    """Envia a ordem a MERCADO com stop e alvo. Só depois das checagens de segurança."""
    pv = preview(symbol, side, sl, tp, risk_pct, tp1)
    vol = float(lot if lot is not None else pv["lot"])
    if lot is not None and abs(vol - pv["lot"]) > 1e-9:
        raise RuntimeError("O lote mudou desde a confirmação (o preço andou). Clique em PEGUEI de novo.")
    if vol <= 0:
        raise RuntimeError("Lote calculado é zero.")
    out = _send_locked(symbol, side, vol, sl, tp, pv)
    if tp1 is not None and out.get("ticket"):
        _watch(out["ticket"], symbol, side, float(tp1))
        out["protect"] = f"no alvo 1 ({tp1}) o stop vai para a entrada"
    return out


@conn._locked
def _send_locked(symbol, side, vol, sl, tp, pv):
    info = mt5.symbol_info(symbol)
    mt5.symbol_select(symbol, True)
    tick = mt5.symbol_info_tick(symbol)
    buy = side == "COMPRA"
    price = tick.ask if buy else tick.bid
    d = info.digits
    last = None
    for filling in _fillings(info):
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": symbol, "volume": vol,
               "type": mt5.ORDER_TYPE_BUY if buy else mt5.ORDER_TYPE_SELL, "price": price,
               "sl": round(sl, d), "tp": round(tp, d), "deviation": 20, "magic": MAGIC,
               "comment": "FX Analista PEGUEI", "type_time": mt5.ORDER_TIME_GTC, "type_filling": filling}
        res = mt5.order_send(req)
        last = res
        if res is not None and res.retcode != mt5.TRADE_RETCODE_INVALID_FILL:
            break
    if last is None:
        err = mt5.last_error()
        _log({"event": "ERRO", "symbol": symbol, "side": side, "lot": vol, "error": str(err)})
        raise RuntimeError(f"O MetaTrader não respondeu à ordem: {err}")
    ok = last.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED)
    out = {"ok": ok, "retcode": last.retcode, "comment": last.comment, "ticket": last.order, "deal": last.deal,
           "price": last.price, "volume": last.volume or vol, "symbol": symbol, "side": side, "sl": round(sl, d), "tp": round(tp, d),
           "account": pv["account"]["login"], "server": pv["account"]["server"], "risk_usd": pv["risk_usd"]}
    _log(dict(out, event="ORDEM"))
    if not ok:
        raise RuntimeError(f"A corretora recusou ({last.retcode}): {last.comment}")
    # confere se o STOP e o ALVO ficaram gravados na posição; se não, marca agora (TRADE_ACTION_SLTP)
    out["sltp"] = "ok"
    for _ in range(10):
        pos = next((p for p in (mt5.positions_get(symbol=symbol) or [])
                    if p.ticket == last.order or (p.magic == MAGIC and abs(p.volume - out["volume"]) < 1e-9)), None)
        if pos:
            break
        time.sleep(0.2)
    if pos is None:
        out["sltp"] = "posição não encontrada para conferir — veja no MetaTrader"
    elif abs(pos.sl - round(sl, d)) > info.point / 2 or abs(pos.tp - round(tp, d)) > info.point / 2:
        r2 = mt5.order_send({"action": mt5.TRADE_ACTION_SLTP, "position": pos.ticket, "symbol": symbol,
                             "sl": round(sl, d), "tp": round(tp, d), "magic": MAGIC})
        fixed = r2 is not None and r2.retcode == mt5.TRADE_RETCODE_DONE
        out["sltp"] = "marcado depois da abertura" if fixed else f"NÃO ficou marcado ({getattr(r2, 'comment', mt5.last_error())}) — coloque no MetaTrader"
        _log({"event": "SLTP", "ticket": pos.ticket, "result": out["sltp"]})
    out["ticket"] = pos.ticket if pos else out["ticket"]
    return out


# ------------------------------------------------------------------ vigia: no ALVO 1, stop vai para a entrada
_PLOCK = threading.Lock()


def _pload() -> dict:
    try:
        return json.loads(PROTECT.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _psave(d: dict) -> None:
    try:
        PROTECT.write_text(json.dumps(d), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _watch(ticket: int, symbol: str, side: str, tp1: float) -> None:
    with _PLOCK:
        d = _pload()
        d[str(ticket)] = {"symbol": symbol, "side": side, "tp1": tp1, "at": int(time.time())}
        _psave(d)


@conn._locked
def _protect_once() -> None:
    with _PLOCK:
        d = _pload()
        if not d:
            return
        changed = False
        for tk, w in list(d.items()):
            pos = mt5.positions_get(ticket=int(tk))
            if not pos:                                    # posição já fechou (stop/alvo/manual)
                d.pop(tk); changed = True
                continue
            p = pos[0]
            tick = mt5.symbol_info_tick(p.symbol)
            if tick is None:
                continue
            buy = p.type == mt5.POSITION_TYPE_BUY
            hit = tick.bid >= w["tp1"] if buy else tick.ask <= w["tp1"]
            if not hit:
                continue
            be = p.price_open
            if (buy and p.sl >= be) or (not buy and p.sl and p.sl <= be):
                d.pop(tk); changed = True                  # já está protegido
                continue
            info = mt5.symbol_info(p.symbol)
            r = mt5.order_send({"action": mt5.TRADE_ACTION_SLTP, "position": p.ticket, "symbol": p.symbol,
                                "sl": round(be, info.digits), "tp": p.tp, "magic": MAGIC})
            ok = r is not None and r.retcode == mt5.TRADE_RETCODE_DONE
            if ok:
                d.pop(tk); changed = True
            elif not w.get("err"):
                w["err"] = True; changed = True
            _log({"event": "PROTEGIDA" if ok else "PROTEGER-FALHOU", "ticket": p.ticket, "symbol": p.symbol, "sl": be,
                  "result": "stop na entrada (alvo 1 atingido)" if ok else str(getattr(r, "comment", mt5.last_error()))})
        if changed:
            _psave(d)


def protect_loop() -> None:
    """Roda sempre (mesmo com o botão desligado): protege as posições que o PEGUEI abriu."""
    def run():
        while True:
            try:
                if PROTECT.exists() and _pload():
                    _protect_once()
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.0)
    threading.Thread(target=run, daemon=True, name="vigia-alvo1").start()


# ================================================================== ORDEM PENDENTE pelo PEGUEI (entrada sem delay)
# PEGUEI com a entrada AGUARDANDO → coloca SELL/BUY LIMIT (ou STOP) no preço exato do analista, com stop e alvo 2.
# Um vigia (1 s) acompanha cada pendente:
#   • executou  → registra no histórico com o preço REAL do MT5 e liga a proteção do alvo 1 (stop vai p/ entrada);
#   • o plano mudou/sumiu (2 conferências seguidas), a mesa bloqueou ou passou da validade → cancela no MT5;
#   • você cancelou no MT5 → só tira da lista.
# Só no login do administrador e só em conta DEMO. Para desfazer: restaurar de _backup_antes_pendente.
PENDING = Path(__file__).with_name("live_pending.json")
PEND_MIN = 30                                   # validade padrão (min)
PLAN_EVERY = 15                                 # confere o plano a cada 15 s
PLAN_TOL = 0.30                                 # entrada do plano andou mais que 30% do stop → plano mudou
_QLOCK = threading.Lock()
_EVENTS: list[dict] = []
_SEQ = [0]
_LAST_PLAN: dict[str, float] = {}
_CHARTS: dict[str, str] = {}


def _qload() -> dict:
    try:
        return json.loads(PENDING.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def _qsave(d: dict) -> None:
    try:
        PENDING.write_text(json.dumps(d), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass


def _event(kind: str, w: dict, msg: str, **extra) -> None:
    with _QLOCK:
        _SEQ[0] += 1
        _EVENTS.append(dict(extra, seq=_SEQ[0], kind=kind, msg=msg, symbol=w.get("symbol"), tf=w.get("tf"), side=w.get("side"),
                            ticket=w.get("ticket"), at=int(time.time())))
        del _EVENTS[:-50]
    _log({"event": "PENDENTE-" + kind, "ticket": w.get("ticket"), "symbol": w.get("symbol"), "msg": msg})


def _pend_kind(side: str, entry: float, bid: float, ask: float) -> tuple[int, str]:
    if side == "VENDA":
        return (mt5.ORDER_TYPE_SELL_LIMIT, "SELL LIMIT") if entry > bid else (mt5.ORDER_TYPE_SELL_STOP, "SELL STOP")
    return (mt5.ORDER_TYPE_BUY_LIMIT, "BUY LIMIT") if entry < ask else (mt5.ORDER_TYPE_BUY_STOP, "BUY STOP")


def pending_check(symbol: str, side: str, entry: float, sl: float, tp1: float, tp2: float) -> tuple[dict, dict, str]:
    """Checagens de segurança antes de colocar a pendente. Devolve (conta, specs, tipo)."""
    st = status()
    if not st.get("connected"):
        raise RuntimeError(st.get("error") or "MetaTrader não conectado")
    if not st["demo"]:
        raise RuntimeError(f"A conta {st['login']} ({st['server']}) é REAL. Por segurança, só envio em conta DEMO.")
    if not st["algo_trading"]:
        raise RuntimeError("Ligue o botão 'Algo Trading' no MetaTrader (fica verde) para ele aceitar ordens.")
    if not st["account_trade_allowed"]:
        raise RuntimeError("A corretora não está permitindo operação automática nesta conta agora.")
    sell = side == "VENDA"
    if sell and not (tp2 <= tp1 < entry < sl) or (not sell and not (sl < entry < tp1 <= tp2)):
        raise RuntimeError("Entrada, stop e alvos fora de ordem. Não enviei.")
    specs = conn.get_symbol_specs(symbol)
    px = specs["bid"] if sell else specs["ask"]
    if (sell and px >= sl) or (not sell and px <= sl):
        raise RuntimeError(f"O preço agora ({px}) já passou do stop ({sl}). Não enviei.")
    if (sell and px <= tp1) or (not sell and px >= tp1):
        raise RuntimeError(f"O preço agora ({px}) já passou do alvo 1 ({tp1}). Não enviei.")
    with _QLOCK:
        if any(w["symbol"] == symbol for w in _qload().values()):
            raise RuntimeError(f"Já existe uma ordem pendente em {symbol}. Cancele ela antes.")
    _, name = _pend_kind(side, entry, specs["bid"], specs["ask"])
    return st, specs, name


def place_pending(symbol: str, tf: str, side: str, entry: float, sl: float, tp1: float, tp2: float, lot: float,
                  risk_usd: float, user: dict, zone_label: str = "", score=None, minutes: int = PEND_MIN,
                  snap: dict | None = None, chart: str | None = None) -> dict:
    st, specs, _ = pending_check(symbol, side, entry, sl, tp1, tp2)
    if lot <= 0:
        raise RuntimeError("Lote calculado é zero.")
    out = _place_locked(symbol, side, float(lot), entry, sl, tp2)
    w = {"ticket": out["ticket"], "symbol": symbol, "tf": tf, "side": side, "entry": out["price"], "sl": out["sl"], "tp1": tp1,
         "tp2": out["tp"], "lot": float(lot), "risk_usd": risk_usd, "kind": out["kind"], "user_id": user["id"], "role": user.get("role"),
         "zone_label": zone_label, "score": score, "placed": int(time.time()), "expires": int(time.time()) + int(minutes) * 60,
         "account": st["login"], "server": st["server"], "snap": snap or None}
    if chart:
        _CHARTS[str(out["ticket"])] = chart                # foto do gráfico (memória) → PDF quando executar
    with _QLOCK:
        d = _qload(); d[str(out["ticket"])] = w; _qsave(d)
    _event("COLOCADA", w, f"{out['kind']} {out['price']} · {lot} lt · stop {out['sl']} · alvo {out['tp']}")
    return w


@conn._locked
def _place_locked(symbol, side, vol, entry, sl, tp):
    info = mt5.symbol_info(symbol)
    mt5.symbol_select(symbol, True)
    tick = mt5.symbol_info_tick(symbol)
    typ, name = _pend_kind(side, entry, tick.bid, tick.ask)
    d = info.digits
    last = None
    for filling in _fillings(info):
        req = {"action": mt5.TRADE_ACTION_PENDING, "symbol": symbol, "volume": vol, "type": typ, "price": round(entry, d),
               "sl": round(sl, d), "tp": round(tp, d), "deviation": 10, "magic": MAGIC, "comment": "FX Analista pendente",
               "type_time": mt5.ORDER_TIME_GTC, "type_filling": filling}
        last = mt5.order_send(req)
        if last is not None and last.retcode != mt5.TRADE_RETCODE_INVALID_FILL:
            break
    if last is None:
        raise RuntimeError(f"O MetaTrader não respondeu à ordem: {mt5.last_error()}")
    out = {"ok": last.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED), "retcode": last.retcode, "comment": last.comment,
           "ticket": last.order, "price": round(entry, d), "sl": round(sl, d), "tp": round(tp, d), "volume": vol, "kind": name, "symbol": symbol}
    _log(dict(out, event="PENDENTE"))
    if not out["ok"]:
        raise RuntimeError(f"A corretora recusou ({last.retcode}): {last.comment}")
    return out


@conn._locked
def _remove_locked(ticket: int) -> tuple[bool, str]:
    if not mt5.orders_get(ticket=ticket):
        return False, "a ordem já não está pendente"
    r = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": ticket, "magic": MAGIC})
    ok = r is not None and r.retcode == mt5.TRADE_RETCODE_DONE
    return ok, "" if ok else str(getattr(r, "comment", mt5.last_error()))


def cancel_pending(ticket: int, reason: str = "cancelada por você") -> dict:
    ok, err = _remove_locked(int(ticket))
    with _QLOCK:
        d = _qload(); w = d.get(str(ticket))
    if ok and w:
        with _QLOCK:
            d = _qload(); d.pop(str(ticket), None); _qsave(d)
        _event("CANCELADA", w, reason)
        _CHARTS.pop(str(ticket), None)
    elif not ok:
        _check_one(str(ticket))                          # talvez já tenha executado: o vigia resolve
        if err != "a ordem já não está pendente":
            raise RuntimeError(f"Não consegui cancelar: {err}")
    return {"ok": ok, "ticket": ticket}


@conn._locked
def _order_state(ticket: int) -> tuple[str, dict | None]:
    """PENDENTE | EXECUTOU (com preço/hora/lote) | FECHADA_SEM_EXECUTAR."""
    if mt5.orders_get(ticket=ticket):
        return "PENDENTE", None
    deals = mt5.history_deals_get(position=ticket) or []
    ins = [x for x in deals if x.entry == mt5.DEAL_ENTRY_IN]
    if ins:
        x = ins[0]
        return "EXECUTOU", {"price": x.price, "time": x.time - conn.server_offset(), "volume": x.volume}
    h = mt5.history_orders_get(ticket=ticket)
    if not h:
        return "SUMIU", None
    return "FECHADA_SEM_EXECUTAR", None


def _plan_ok(w: dict) -> str:
    """'' se o plano ainda vale; senão o motivo. Só olha a cada PLAN_EVERY s."""
    import analyst_engine as ae
    a = ae.analyze(w["symbol"], w["tf"])
    act = a["verdict"]["action"]
    p = a["plans"].get("sell" if w["side"] == "VENDA" else "buy")
    if act not in ("ESPERAR", w["side"]):
        return f"o analista virou para {act}"
    if not p:
        return "o plano dessa entrada sumiu"
    if abs(p["entry"] - w["entry"]) > PLAN_TOL * abs(w["entry"] - w["sl"]):
        return f"a entrada do plano mudou para {p['entry']}"
    return ""


def _check_one(tk: str) -> None:
    with _QLOCK:
        w = _qload().get(tk)
    if not w:
        return
    state, fill = _order_state(int(tk))
    if state == "PENDENTE":
        now = time.time()
        reason = ""
        if now >= w["expires"]:
            reason = f"passou da validade ({PEND_MIN} min) sem o preço chegar"
        else:
            try:
                import mesa
                ms = mesa.status({"id": w["user_id"], "role": w.get("role")})
                if ms.get("configured") and ms.get("blocked"):
                    reason = "a mesa bloqueou: " + ms.get("reason", "")
            except Exception:  # noqa: BLE001
                pass
            if not reason and now - _LAST_PLAN.get(tk, 0) >= PLAN_EVERY:
                _LAST_PLAN[tk] = now
                try:
                    why = _plan_ok(w)
                except Exception:  # noqa: BLE001
                    why = ""
                w["bad"] = (w.get("bad", 0) + 1) if why else 0
                with _QLOCK:
                    d = _qload()
                    if tk in d:
                        d[tk]["bad"] = w["bad"]; _qsave(d)
                if w["bad"] >= 2:                    # 2 conferências seguidas (≈30 s): não cancela por oscilação
                    reason = why
        if reason:
            ok, err = _remove_locked(int(tk))
            if ok:
                with _QLOCK:
                    d = _qload(); d.pop(tk, None); _qsave(d)
                _event("CANCELADA", w, "o analista cancelou: " + reason)
                _CHARTS.pop(tk, None)
        return
    with _QLOCK:
        d = _qload(); d.pop(tk, None); _qsave(d)
    _LAST_PLAN.pop(tk, None)
    if state != "EXECUTOU":
        _CHARTS.pop(tk, None)
        _event("CANCELADA", w, "a ordem saiu do MT5 sem executar (cancelada no MetaTrader ou expirou)")
        return
    trade = None
    try:
        import tracker
        specs = conn.get_symbol_specs(w["symbol"])
        risk_usd = round(fill["volume"] * abs(fill["price"] - w["sl"]) / specs["tick_size"] * specs["tick_value"], 2)
        trade = tracker.add_manual(w["symbol"], w["tf"], w["side"], float(fill["price"]), w["sl"], w["tp1"], w["tp2"],
                                   opened_at=int(fill["time"]), zone_label=w.get("zone_label") or "", score=w.get("score"),
                                   user_id=w["user_id"], lot=fill["volume"], risk_usd=risk_usd)
    except Exception as exc:  # noqa: BLE001
        _event("EXECUTOU", w, f"executou a {fill['price']}, mas NÃO consegui registrar no histórico ({exc}) — use o PEGUEI")
        return
    try:
        import trade_pdf
        trade_pdf.save_note(trade["id"], w.get("snap"), _CHARTS.pop(tk, None))   # PDF da entrada
    except Exception:  # noqa: BLE001
        pass
    _watch(int(tk), w["symbol"], w["side"], float(w["tp1"]))          # no alvo 1, stop vai para a entrada
    _event("EXECUTOU", w, f"executou a {fill['price']} · {fill['volume']} lt — registrada no histórico", trade=trade)


def pending_list(since: int = 0) -> dict:
    with _QLOCK:
        d = _qload()
        ev = [e for e in _EVENTS if e["seq"] > since]
        seq = _SEQ[0]
    return {"pending": [{k: v for k, v in w.items() if k != "snap"} for w in d.values()], "events": ev, "seq": seq}


def pending_loop() -> None:
    def run():
        while True:
            try:
                for tk in list(_qload().keys()):
                    _check_one(tk)
            except Exception:  # noqa: BLE001
                pass
            time.sleep(1.0)
    threading.Thread(target=run, daemon=True, name="vigia-pendentes").start()
