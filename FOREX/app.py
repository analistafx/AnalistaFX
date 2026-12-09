import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from config import SYMBOL_MAP
import mt5_connector as conn
import smc_volume_engine as smc
import news_engine as news
import memory_db as db
import sim_broker as sim  # SIMULAÇÃO: conta e ordens locais com preço real do MT5
import monitor            # análise (botão e automática), alertas, 0x0 automático e lições
import analyst_engine     # o SEU analista: leitura completa do par escolhido (local, sem IA paga)

db.init_db()
sim.init_sim()


def _warm_symbols():
    """Pré-aquece todos os ativos no MT5 (a 1ª leitura de cada um leva ~3 s; depois, 0,1 s).

    Roda uma vez em segundo plano, devagar, com pausas para não atrapalhar a análise da tela."""
    import time as _t
    _t.sleep(8)
    try:
        import symbols_catalog
        tabs = {t["key"]: t["syms"] for t in symbols_catalog.catalog()["tabs"]}
        order = ["night", "day", "Forex", "Metais", "Índices", "Cripto", "Energia e commodities", "Outros", "Ações", "all"]
        names = list(dict.fromkeys(x for k in order for x in tabs.get(k, [])))   # o que você mais usa primeiro
    except Exception:  # noqa: BLE001
        return
    for name in names:
        while conn.cards_busy():               # cards na tela têm a vez antes do pré-aquecimento
            _t.sleep(0.2)
        try:
            conn.FAST.on = True
            conn.get_candles(name, "H4", 400)  # 1ª leitura do ativo no MT5 (depois fica instantâneo)
        except Exception:  # noqa: BLE001
            pass
        finally:
            conn.FAST.on = False
        _t.sleep(0.4)


@asynccontextmanager
async def lifespan(app: FastAPI):
    monitor.start()
    import tracker as _tracker
    _tracker.start()                    # histórico de WIN/LOSS das marcações (segundo plano)
    import threading as _th
    _th.Thread(target=_warm_symbols, daemon=True, name="aquece-ativos").start()
    try:
        import report_engine as _rep
        _rep.start()                    # relatório do analista sempre pronto (abre na hora)
    except Exception:  # noqa: BLE001
        pass
    try:
        import live_orders as _lo
        _lo.protect_loop()              # no alvo 1, stop vai para a entrada (plano de ação aprovado)
        _lo.pending_loop()              # ordens pendentes do PEGUEI: registra quando executa / cancela se o plano mudar
    except Exception:  # noqa: BLE001
        pass
    yield


app = FastAPI(title="Institutional AI Desk", lifespan=lifespan)
templates = Jinja2Templates(directory="templates")
from fastapi.staticfiles import StaticFiles
from pathlib import Path as _Path
app.mount("/static", StaticFiles(directory="static"), name="static")

# ------------------------------------------------------------------ LOGIN: tudo exige estar logado (menos a tela de login)
import auth
from fastapi.responses import JSONResponse, RedirectResponse
from urllib.parse import quote as _q

_OPEN = ("/login", "/api/login", "/api/setup", "/static/", "/favicon.ico")
# só o ADMINISTRADOR: ordens no MetaTrader, a mesa antiga e os botões de refazer. Cliente só vê a análise.
_ADMIN_ONLY = ("/api/live/", "/api/execute/", "/api/manage/", "/api/monitor/", "/api/ranking/refresh", "/api/report/refresh",
               "/api/history/backfill", "/mesa", "/api/analyze/", "/api/state", "/api/plan/", "/api/chart/")


@app.middleware("http")
async def _require_login(request: Request, call_next):
    path = request.url.path
    if path.startswith(_OPEN):
        return await call_next(request)
    user = auth.user_from_token(request.cookies.get(auth.COOKIE))
    if not user:
        if path.startswith("/api/"):
            return JSONResponse({"ok": False, "error": "login necessário"}, status_code=401)
        nxt = path + (("?" + request.url.query) if request.url.query else "")
        return RedirectResponse("/login" + ("" if nxt == "/" else "?next=" + _q(nxt)), status_code=303)
    if user["role"] != "admin" and path.startswith(_ADMIN_ONLY):
        if path.startswith("/api/"):
            return JSONResponse({"ok": False, "error": "Função disponível só para o administrador."}, status_code=403)
        return RedirectResponse("/", status_code=303)
    request.state.user = user
    return await call_next(request)


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    if auth.user_from_token(request.cookies.get(auth.COOKIE)):
        return RedirectResponse("/", status_code=303)
    return templates.TemplateResponse("login.html", {"request": request, "setup": not auth.has_users()}, headers=NO_CACHE)


def _ip(request: Request) -> str:
    return request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?")


def _with_cookie(token: str, ttl: int | None, request: Request) -> JSONResponse:
    r = JSONResponse({"ok": True})
    r.set_cookie(auth.COOKIE, token, max_age=ttl, httponly=True, samesite="lax",
                 secure=request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https")
    return r


@app.post("/api/login")
async def api_login(request: Request):
    try:
        d = await request.json()
        token, ttl = auth.login(d.get("username", ""), d.get("password", ""), _ip(request), bool(d.get("remember")))
        return _with_cookie(token, ttl if d.get("remember") else None, request)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}
    except Exception:  # noqa: BLE001
        return {"ok": False, "error": "Não foi possível entrar agora."}


@app.post("/api/setup")
async def api_setup(request: Request):
    """Cria a PRIMEIRA conta (administrador). Depois que existe um usuário, não faz mais nada."""
    try:
        d = await request.json()
        auth.setup_admin(d.get("username", ""), d.get("password", ""), d.get("name", ""))
        token, ttl = auth.login(d.get("username", ""), d.get("password", ""), _ip(request), True)
        return _with_cookie(token, ttl, request)
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/logout")
def logout(request: Request):
    auth.logout(request.cookies.get(auth.COOKIE))
    r = RedirectResponse("/login", status_code=303)
    r.delete_cookie(auth.COOKIE)
    return r


@app.get("/api/me")
def api_me(request: Request):
    return {"ok": True, **request.state.user}


@app.get("/api/agent")
def api_agent():
    """Qual personagem mostrar: o SEU (static/agente) ou o robô analista padrão."""
    folder = _Path("static/agente")
    for name, kind in (("cena.mp4", "scene"), ("cena.webm", "scene"), ("cena.jpg", "scene"), ("cena.png", "scene"), ("cena.webp", "scene"),
                       ("agente.glb", "glb"), ("agente.png", "image"), ("agente.webp", "image")):
        f = folder / name
        if f.exists():
            return {"kind": kind, "url": f"/static/agente/{name}?v={int(f.stat().st_mtime)}"}
    return {"kind": "robot", "url": "/static/models/RobotExpressive.glb"}
LAST_PLANS = monitor.LAST_PLANS

NO_CACHE = {"Cache-Control": "no-store, max-age=0"}   # o navegador nunca mostra uma versão velha da tela

@app.get("/", response_class=HTMLResponse)
def analista(request: Request):
    u = request.state.user
    return templates.TemplateResponse("analista.html", {"request": request, "admin": u["role"] == "admin",
                                      "ukey": "" if u["role"] == "admin" else f"u{u['id']}_"}, headers=NO_CACHE)

@app.get("/historico", response_class=HTMLResponse)
def historico(request: Request):
    return templates.TemplateResponse("historico.html", {"request": request}, headers=NO_CACHE)


@app.get("/ranking", response_class=HTMLResponse)
def ranking_page(request: Request):
    return templates.TemplateResponse("ranking.html", {"request": request}, headers=NO_CACHE)


@app.get("/api/ranking/period")
def api_ranking_period(request: Request, mode: str = "week", ref: str | None = None, src: str = "auto", tf: str | None = None):
    """Top 10 da semana/mês: ativos que mais deram lucro, em R e US$ (ranking_periodo.py)."""
    import ranking_periodo
    return ranking_periodo.build(request.state.user, mode, ref, "manual" if src == "manual" else "auto", (tf or "").upper() or None)


@app.get("/relatorio", response_class=HTMLResponse)
def relatorio(request: Request):
    return templates.TemplateResponse("relatorio.html", {"request": request}, headers=NO_CACHE)


@app.post("/api/report/refresh")
def api_report_refresh():
    """Refaz AGORA o laboratório (antes x depois) e o relatório de hoje."""
    import plan_lab
    import report_engine
    try:
        plan_lab.run()
        report_engine._build(None, None)
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@app.get("/api/report")
def api_report(day: str | None = None, tf: str | None = None):
    """Relatório do dia do analista (report_engine.py)."""
    import report_engine
    try:
        return report_engine.report(day or None, tf.upper() if tf else None)
    except Exception as exc:  # noqa: BLE001
        return {"error": f"não consegui montar o relatório: {exc}"}


import tracker


@app.get("/api/history")
def api_history(request: Request, date_from: str | None = None, date_to: str | None = None, symbol: str | None = None,
                side: str | None = None, result: str | None = None, tf: str | None = None, source: str = "manual",
                balance: float | None = None, risk: float | None = None):
    """Histórico com filtros e placar. source=manual (padrão: só as que você pegou) · auto · all.
    Com balance e risk, cada entrada vem com o LOTE (mesma regra do painel: o stop custa no máximo banca × risco%)."""
    out = tracker.history(date_from, date_to, symbol, side, result, tf, source, user=request.state.user)
    if balance and risk:
        for r in out.get("rows", []):
            if r.get("risk_usd") is not None:                    # entrada com lote/valor guardados no PEGUEI
                continue
            sp = _specs_cached(r["symbol"])
            if sp:
                r.update(analyst_engine.lot_for(sp, r["entry"], r["sl"], balance, risk))
    return out


_SPECS: dict = {}


def _specs_cached(symbol: str):
    """Dados do contrato (valor do tick, lote mínimo...) — mudam quase nunca: guarda 10 min."""
    import time as _t
    hit = _SPECS.get(symbol)
    if hit and _t.time() - hit[0] < 600:
        return hit[1]
    try:
        with conn.priority():
            sp = conn.get_symbol_specs(symbol)
    except Exception:  # noqa: BLE001
        sp = hit[1] if hit else None
    _SPECS[symbol] = (_t.time(), sp)
    return sp


class TradeIn(_BM2 := __import__("pydantic").BaseModel):
    symbol: str
    tf: str = "M15"
    side: str
    sl: float
    tp1: float
    tp2: float
    entry: float | None = None          # vazio = preço de agora (bid na venda, ask na compra)
    zone_label: str = ""
    score: int | None = None
    opened_at: int | None = None        # hora (UTC) em que a entrada foi ativada; vazio = agora
    snap: dict | None = None            # a análise no momento do PEGUEI (vai para o PDF da entrada)
    chart: str | None = None            # foto do gráfico (data:image/jpeg;base64,...)


@app.post("/api/trade")
def api_trade(body: TradeIn, request: Request):
    """'Peguei essa entrada': registra no histórico e passa a acompanhar até stop / alvo."""
    import mesa
    try:
        u = request.state.user
        st = mesa.status(u)
        if st.get("configured") and st["blocked"]:          # gestão da mesa: limite do dia/total ou meta atingida
            return {"ok": False, "error": st["reason"], "mesa": st}
        with conn.priority():
            entry = body.entry
            if entry is None:
                sp = conn.get_symbol_specs(body.symbol)
                entry = sp["bid"] if body.side == "VENDA" else sp["ask"]
        if st.get("configured"):
            bal, rk = st["balance"], st["risk_pct"]
        else:
            s = api_settings_get(request)
            bal, rk = float(s.get("balance") or 10000), float(s.get("risk") or 0.5)
        specs = _specs_cached(body.symbol)
        lr = analyst_engine.lot_for(specs, float(entry), body.sl, bal, rk) if specs else {}
        if st.get("configured") and lr.get("risk_usd", 0) > st["room"] + 0.5:
            return {"ok": False, "error": f"Essa entrada arriscaria US$ {lr['risk_usd']:.2f} (lote mínimo {lr.get('lot')}), "
                                          f"mais do que você ainda pode arriscar hoje (US$ {st['room']:.2f}). Escolha um stop mais curto ou pule."}
        with conn.priority():
            row = tracker.add_manual(body.symbol, body.tf, body.side, float(entry), body.sl, body.tp1, body.tp2,
                                     opened_at=body.opened_at, zone_label=body.zone_label, score=body.score,
                                     user_id=u["id"], lot=lr.get("lot"), risk_usd=lr.get("risk_usd"))
        try:
            import trade_pdf
            trade_pdf.save_note(row["id"], body.snap, body.chart)
        except Exception:  # noqa: BLE001
            pass
        return {"ok": True, "trade": row}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@app.get("/api/trade/{trade_id}/pdf")
def api_trade_pdf(trade_id: int, request: Request, dl: int = 0):
    """PDF da entrada (só do dono): motivo da entrada, contexto, gráfico e resultado."""
    import trade_pdf
    from fastapi.responses import Response
    u = request.state.user
    tracker.init_db()
    own, args = tracker._own(u)
    with tracker.db() as c:
        r = c.execute(f"SELECT * FROM signals WHERE id = ? AND source = 'manual' AND {own}", [trade_id, *args]).fetchone()
    if not r:
        return JSONResponse({"error": "Entrada não encontrada."}, status_code=404)
    row = dict(r)
    pdf = trade_pdf.build(row, u.get("name") or u.get("username") or "")
    from datetime import datetime
    day = datetime.fromtimestamp(row["opened_at"], tracker.BRT).strftime("%Y-%m-%d_%Hh%M") if row.get("opened_at") else "entrada"
    fn = f"FX_Analista_{row['symbol']}_{row['side']}_{day}_#{row['id']}.pdf".replace("#", "n")
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'{"attachment" if dl else "inline"}; filename="{fn}"', "Cache-Control": "no-store"})   # abre no leitor do navegador


@app.post("/api/trade/{trade_id}/close")
async def api_trade_close(trade_id: int, request: Request):
    """'Saí aqui': registra a sua saída (preço do MT5, de agora ou digitado). preview=true só calcula."""
    try:
        d = await request.json()
    except Exception:  # noqa: BLE001
        d = {}
    try:
        px = d.get("exit_price")
        with conn.priority():
            tg = int(d["target"]) if d.get("target") in (1, 2, "1", "2") else None
            return {"ok": True, **tracker.close_manual(trade_id, float(px) if px not in (None, "") else None, bool(d.get("preview")),
                                                       user=request.state.user, target=tg)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@app.delete("/api/trade/{trade_id}")
def api_trade_delete(trade_id: int, request: Request):
    try:
        return {"ok": tracker.delete_manual(trade_id, user=request.state.user)}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


_BACKFILL = {"running": False, "done": 0, "total": 0, "added": 0}


@app.post("/api/history/backfill")
def api_backfill(symbol: str | None = None, tf: str = "M15"):
    """Refaz HOJE as marcações do analista (velas reais, sem olhar o futuro) e grava as entradas que aconteceram."""
    import threading as _th
    if _BACKFILL["running"]:
        return dict(_BACKFILL)
    pairs = [(symbol, tf)] if symbol else tracker._watchlist()

    def run():
        _BACKFILL.update(running=True, done=0, total=len(pairs), added=0)
        for sym, t in pairs:
            try:
                conn.FAST.on = True
                try:
                    _BACKFILL["added"] += tracker.backfill_day(sym, t)["added"]
                finally:
                    conn.FAST.on = False
            except Exception:  # noqa: BLE001
                pass
            _BACKFILL["done"] += 1
        _BACKFILL["running"] = False
    _th.Thread(target=run, daemon=True).start()
    return dict(_BACKFILL, running=True, total=len(pairs))


@app.get("/api/history/backfill")
def api_backfill_status():
    return dict(_BACKFILL)


@app.post("/api/watch/{symbol}")
def api_watch(symbol: str, tf: str = "M15"):
    """A tela avisa qual par você está vendo: ele passa a ser rastreado no histórico."""
    tracker.watch(symbol, tf)
    return {"ok": True}


@app.get("/mesa", response_class=HTMLResponse)
def home(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.get("/api/symbols")
def api_symbols():
    return conn.list_symbols()

import symbols_catalog

@app.get("/api/catalog")
def api_catalog():
    """Abas de ativos montadas com a lista REAL do seu MT5 (por categoria + noite/dia)."""
    return symbols_catalog.catalog()

@app.get("/api/analysis/{symbol}")
def api_analysis(symbol: str, tf: str = "M15", balance: float = 10000, risk: float = 0.5):
    try:
        with conn.priority():            # o gráfico da tela passa na frente de cards e pré-aquecimento
            return analyst_engine.analyze(symbol, tf, balance, risk)
    except Exception as exc:  # noqa: BLE001 - o painel mostra o motivo
        return {"error": str(exc)}

_OVERVIEW = {}

_LIGHT = {}


def _light_card(sym: str, tf: str) -> dict:
    """Card rápido: preço, variação e mini gráfico só com as velas do tempo escolhido (sem diário/H4)."""
    df = conn.get_candles(sym, tf, 60)
    if df.empty:
        raise ValueError("sem velas")
    closes = [round(float(x), 6) for x in df["close"].tail(48)]
    digits = int(conn.get_symbol_specs(sym)["digits"])
    return {"symbol": sym, "price": round(closes[-1], digits), "digits": digits, "spark": closes,
            "change": round((closes[-1] / closes[0] - 1) * 100, 2) if closes[0] else 0,
            "last": int(df["time"].iloc[-1])}


@app.get("/api/overview")
def api_overview(symbols: str, tf: str = "M15", light: bool = False):
    """Resumo dos pares para os cards.

    light=1 → só preço/variação/mini gráfico (rápido) + veredito se já houver um recente.
    light=0 → análise completa (veredito). Cache de 45 s por par; os cards têm prioridade sobre o pré-aquecimento."""
    import time as _t
    syms = [x.strip() for x in symbols.split(",") if x.strip()][:12]
    if not light:   # tudo já calculado há pouco: responde da memória, sem tocar no MT5 (aguenta aba antiga repetindo)
        hits = [_OVERVIEW.get((x, tf)) for x in syms]
        if all(h and _t.time() - h[0] < 45 for h in hits):
            return [h[1] for h in hits]
    out = []
    with conn.cards():
        for sym in syms:
            if light:
                hit = _LIGHT.get((sym, tf))
                if not (hit and _t.time() - hit[0] < 30):
                    try:
                        conn.FAST.on = True
                        try:
                            item = _light_card(sym, tf)
                        finally:
                            conn.FAST.on = False
                    except Exception as exc:  # noqa: BLE001
                        item = {"symbol": sym, "error": str(exc)[:120]}
                    _LIGHT[(sym, tf)] = hit = (_t.time(), item)
                item = dict(hit[1])
                full = _OVERVIEW.get((sym, tf))
                if full and _t.time() - full[0] < 300 and "verdict" in full[1]:
                    item.update(verdict=full[1]["verdict"], d1=full[1]["d1"], region=full[1]["region"])
                out.append(item)
                continue
            out.append(_full_card(sym, tf))
    return out


def _full_card(sym: str, tf: str) -> dict:
    import time as _t
    hit = _OVERVIEW.get((sym, tf))
    if hit and _t.time() - hit[0] < 45:
        return hit[1]
    if True:
        try:
            conn.FAST.on = True          # card: leitura rápida; o histórico completo chega na próxima rodada
            try:
                a = analyst_engine.analyze(sym, tf)
            finally:
                conn.FAST.on = False
            closes = [c["close"] for c in a["candles"][-48:]]
            item = {"symbol": sym, "price": a["price"], "digits": a["digits"], "spark": closes,
                    "change": round((closes[-1] / closes[0] - 1) * 100, 2) if closes and closes[0] else 0,
                    "verdict": a["verdict"]["action"], "d1": a["bias"]["D1"], "region": a["region"].split(" ")[0],
                    "last": a["candles"][-1]["time"]}
        except Exception as exc:  # noqa: BLE001
            item = {"symbol": sym, "error": str(exc)[:120]}
        _OVERVIEW[(sym, tf)] = (_t.time(), item)
        return item

# ---------------------------------------------------------------- banca/risco salvos no disco (settings.json)
import json as _json
_SETTINGS = _Path(__file__).with_name("settings.json")


def _settings_file() -> dict:
    try:
        return _json.loads(_SETTINGS.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


@app.get("/api/mesa")
def api_mesa(request: Request):
    """Gestão da mesa proprietária desse login: etapa, limites, quanto ainda pode arriscar hoje."""
    import mesa
    return mesa.status(request.state.user)


@app.post("/api/mesa")
async def api_mesa_set(request: Request):
    import mesa
    d = await request.json()
    try:
        u = request.state.user
        mesa.save(u["id"], d.get("phase", "f1"), d.get("size"), d.get("daily"), d.get("total"), d.get("target"), bool(d.get("reset")),
                  d.get("profile"), d.get("daystop"), d.get("daygoal"))
        return {"ok": True, **mesa.status(u)}
    except ValueError as exc:
        return {"ok": False, "error": str(exc)}


@app.get("/api/settings")
def api_settings_get(request: Request):
    """Banca e risco DESSE login. O administrador continua usando o settings.json de sempre."""
    u = request.state.user
    try:                                   # com a gestão da mesa ativa, banca e risco vêm dela (o analista define)
        import mesa
        st = mesa.status(u)
        if st.get("configured") and st.get("risk_pct"):
            return {"balance": st["balance"], "risk": st["risk_pct"], "mesa": True}
    except Exception:  # noqa: BLE001
        pass
    if u["role"] == "admin":
        return _settings_file()
    return auth.get_prefs(u["id"]) or {"balance": 10000, "risk": 0.5}


@app.post("/api/settings")
async def api_settings_set(request: Request):
    d = await request.json()
    u = request.state.user
    cur = _settings_file() if u["role"] == "admin" else dict(auth.get_prefs(u["id"]) or {"balance": 10000, "risk": 0.5})
    for k in ("balance", "risk"):
        if k in d:
            v = float(d[k])
            if v <= 0 or (k == "risk" and v > 10):
                return {"ok": False, "error": f"valor inválido para {k}"}
            cur[k] = v
    if u["role"] == "admin":
        _SETTINGS.write_text(_json.dumps(cur), encoding="utf-8")
    else:
        auth.set_prefs(u["id"], float(cur["balance"]), float(cur["risk"]))
    return {"ok": True, **cur}


# ---------------------------------------------------------------- ORDENS NO MT5 (só conta DEMO) — live_orders.py
# para desfazer: apagar live_orders.py e restaurar app.py/analista.html de _backup_antes_ordens
@app.get("/api/live/status")
def api_live_status():
    try:
        import live_orders
        return live_orders.status()
    except Exception as exc:  # noqa: BLE001
        return {"connected": False, "enabled": False, "error": str(exc)}


@app.post("/api/live/toggle")
async def api_live_toggle(request: Request):
    import live_orders
    d = await request.json()
    return live_orders.set_enabled(bool(d.get("on")))


@app.post("/api/live/preview")
async def api_live_preview(request: Request):
    d = await request.json()
    try:
        import live_orders
        with conn.priority():
            return {"ok": True, **live_orders.preview(d["symbol"], d["side"], float(d["sl"]), float(d["tp"]), float(d.get("risk", 0.5)),
                                                      float(d["tp1"]) if d.get("tp1") is not None else None)}
    except Exception as exc:  # noqa: BLE001
        try:
            live_orders._log({"event": "RECUSADA", "symbol": d.get("symbol"), "side": d.get("side"), "error": str(exc)})
        except Exception:  # noqa: BLE001
            pass
        return {"ok": False, "error": str(exc)}


@app.post("/api/live/order")
async def api_live_order(request: Request):
    d = await request.json()
    try:                                                    # trava do dia (stop ou meta do dia batidos): não manda ordem
        import mesa
        st = mesa.status(request.state.user)
        if st.get("configured") and st.get("blocked"):
            return {"ok": False, "error": st["reason"]}
    except Exception:  # noqa: BLE001
        pass
    try:
        import live_orders
        with conn.priority():
            return {"ok": True, **live_orders.send(d["symbol"], d["side"], float(d["sl"]), float(d["tp"]),
                                                   float(d.get("risk", 0.5)), d.get("lot"),
                                                   float(d["tp1"]) if d.get("tp1") is not None else None)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


# ---------------------------------------------------------------- ORDEM PENDENTE pelo PEGUEI (só admin + conta DEMO)
def _pend_size(request: Request, symbol: str, entry: float, sl: float) -> dict:
    """Lote e risco da pendente com a MESMA gestão do PEGUEI (mesa ou banca × risco)."""
    import mesa
    u = request.state.user
    st = mesa.status(u)
    if st.get("configured") and st["blocked"]:
        raise RuntimeError(st["reason"])
    if st.get("configured"):
        bal, rk = st["balance"], st["risk_pct"]
    else:
        s = api_settings_get(request)
        bal, rk = float(s.get("balance") or 10000), float(s.get("risk") or 0.5)
    specs = _specs_cached(symbol)
    lr = analyst_engine.lot_for(specs, entry, sl, bal, rk) if specs else {}
    if not lr.get("lot"):
        raise RuntimeError("Não consegui calcular o lote.")
    if st.get("configured") and lr.get("risk_usd", 0) > st["room"] + 0.5:
        raise RuntimeError(f"Essa entrada arriscaria US$ {lr['risk_usd']:.2f}, mais do que você ainda pode arriscar hoje (US$ {st['room']:.2f}).")
    return lr


@app.post("/api/live/pending/preview")
async def api_pending_preview(request: Request):
    d = await request.json()
    try:
        import live_orders
        with conn.priority():
            e, sl, t1, t2 = float(d["entry"]), float(d["sl"]), float(d["tp1"]), float(d["tp2"])
            st, specs, kind = live_orders.pending_check(d["symbol"], d["side"], e, sl, t1, t2)
            lr = _pend_size(request, d["symbol"], e, sl)
        return {"ok": True, "kind": kind, "lot": lr["lot"], "risk_usd": lr["risk_usd"], "minutes": live_orders.PEND_MIN,
                "account": {k: st[k] for k in ("login", "server", "mode", "balance", "currency")}}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@app.post("/api/live/pending")
async def api_pending_place(request: Request):
    d = await request.json()
    try:
        import live_orders
        with conn.priority():
            e, sl = float(d["entry"]), float(d["sl"])
            lr = _pend_size(request, d["symbol"], e, sl)
            if d.get("lot") is not None and abs(float(d["lot"]) - lr["lot"]) > 1e-9:
                raise RuntimeError("O lote mudou desde a confirmação. Clique em PEGUEI de novo.")
            w = live_orders.place_pending(d["symbol"], d.get("tf", "M1"), d["side"], e, sl, float(d["tp1"]), float(d["tp2"]),
                                          lr["lot"], lr["risk_usd"], request.state.user, d.get("zone_label") or "", d.get("score"),
                                          snap=d.get("snap"), chart=d.get("chart"))
        return {"ok": True, **w}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@app.get("/api/live/pending")
def api_pending_list(since: int = 0):
    import live_orders
    return live_orders.pending_list(since)


@app.post("/api/live/pending/{ticket}/cancel")
def api_pending_cancel(ticket: int):
    try:
        import live_orders
        with conn.priority():
            return live_orders.cancel_pending(ticket)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


import chat_engine
from pydantic import BaseModel as _BM


class ChatIn(_BM):
    message: str
    symbol: str = "XAUUSD"
    tf: str = "M15"
    balance: float = 10000
    risk: float = 0.5


@app.post("/api/chat")
def api_chat(body: ChatIn, request: Request):
    """Conversa com o analista: responde com a análise real do par (local, sem IA paga)."""
    tracker.CURRENT_USER.set(request.state.user)      # "minhas entradas" no chat = as desse login
    try:
        with conn.priority():
            return chat_engine.reply(body.message[:500], body.symbol, body.tf, body.balance, body.risk)
    except Exception as exc:  # noqa: BLE001
        return {"reply": f"Tive um problema para responder: {exc}", "symbol": body.symbol, "tf": body.tf}

_MTF = {}

@app.get("/api/mtf/{symbol}")
def api_mtf(symbol: str):
    """Veredito do mesmo par em M5, M15 e H1 (cache de 30 s) — mostra se os tempos estão alinhados."""
    import time as _t
    out = {}
    for tf in ("M5", "M15", "H1"):
        hit = _MTF.get((symbol, tf))
        if hit and _t.time() - hit[0] < 30:
            out[tf] = hit[1]; continue
        try:
            conn.FAST.on = True          # baixa prioridade: nunca atrasa o gráfico da tela
            try:
                a = analyst_engine.analyze(symbol, tf)
            finally:
                conn.FAST.on = False
            v = a["verdict"]["action"]
            p = a["plans"]["sell" if v == "VENDA" else "buy"] if v != "ESPERAR" else None
            item = {"verdict": v, "entry": p["entry"] if p else None, "sl": p["sl"] if p else None, "tp1": p["tp1"] if p else None}
        except Exception as exc:  # noqa: BLE001
            item = {"verdict": "—", "error": str(exc)[:80]}
        _MTF[(symbol, tf)] = (_t.time(), item)
        out[tf] = item
    return out

@app.get("/api/ranking")
def api_ranking(tf: str | None = None, day: str | None = None):
    """Ranking do dia: quais pares estão respeitando o operacional (stop x alvo das marcações de hoje)."""
    import learning
    return learning.ranking(tf.upper() if tf else None, day)


@app.post("/api/ranking/refresh")
def api_ranking_refresh(tf: str = "M15"):
    """Refaz o dia em todos os pares de forex/sessão no tempo escolhido (roda em segundo plano)."""
    import learning
    return learning.refresh(tf.upper())


@app.get("/api/memory/{symbol}")
def api_memory(symbol: str, tf: str = "M15", side: str = "COMPRA", zone: str = "", score: int | None = None):
    """Memória do agente: como esse tipo de entrada se saiu nos últimos 30 dias."""
    import learning
    return learning.memory_for(symbol, tf.upper(), side.upper(), zone, score)


@app.get("/api/lessons")
def api_lessons(days: int = 30):
    import learning
    return learning.lessons(days)


@app.get("/api/arrows/{symbol}")
def api_arrows(symbol: str, tf: str = "M1", hours: float = 24, min_score: int = 3, pref: int = 1):
    """Setas O.B (ESTUDO, módulo separado): toque na zona + rejeição. Placar por expiração 1/3/5 velas."""
    try:
        import arrows_engine
        with conn.cards():                     # prioridade baixa: nunca atrasa o gráfico
            return arrows_engine.scan(symbol, tf.upper(), min(hours, 72), min_score, bool(pref))
    except Exception as exc:  # noqa: BLE001
        return {"symbol": symbol, "arrows": [], "stats": {}, "error": str(exc)}


@app.get("/api/news/{symbol}")
def api_news(symbol: str):
    """Calendário (alto/médio impacto) e manchetes das moedas que mexem com o ativo. Não usa o MT5."""
    try:
        return news.pair_news(symbol)
    except Exception as exc:  # noqa: BLE001
        return {"symbol": symbol, "events": [], "headlines": [], "danger": None, "error": str(exc)}


@app.get("/api/tick/{symbol}")
def api_tick(symbol: str, tf: str = "M15"):
    with conn.priority():
        return conn.live_tick(symbol, tf) or {}

@app.get("/api/state")
def api_state():
    acc = sim.get_account_snapshot()
    macro = news.get_macro_context()
    today_stats = db.get_today_stats()
    memory = db.get_learning_memory()
    return {"account": acc, "macro": macro, "today": today_stats, "memory": memory, "monitor": monitor.status()}

@app.get("/api/chart/{asset}")
def api_chart(asset: str, tf: str = "M15"):
    sym = SYMBOL_MAP[asset]
    df = conn.get_candles(sym, tf, 120)
    candles = [
        {"time": int(r["time"]), "open": float(r["open"]), "high": float(r["high"]), "low": float(r["low"]), "close": float(r["close"])}
        for _, r in df.iterrows()
    ]
    vp = smc.calc_volume_profile(df)
    fvgs = smc.detect_fvgs(df)
    return {"candles": candles, "poc": vp["poc"], "fvgs": fvgs}

@app.post("/api/analyze/{asset}")
def api_analyze(asset: str):
    return monitor.analyze(asset)

@app.get("/api/plan/{asset}")
def api_plan(asset: str):
    return LAST_PLANS.get(asset) or {}

@app.post("/api/execute/{asset}")
def api_execute(asset: str):
    return monitor.execute(asset)

@app.post("/api/manage/{ticket}/{mode}")
def api_manage(ticket: int, mode: str):
    return sim.manage_position(ticket, mode)

@app.post("/api/monitor/toggle")
def api_monitor_toggle():
    monitor.STATE["enabled"] = not monitor.STATE["enabled"]
    return monitor.status()

@app.post("/api/monitor/scan")
def api_monitor_scan():
    threading.Thread(target=monitor.scan, kwargs={"reason": "manual"}, daemon=True).start()
    return {"ok": True}

if __name__ == "__main__":
    import uvicorn
    # access_log=False: não escreve uma linha na janela preta a cada pedido (dezenas por segundo). No Windows essa
    # escrita trava o servidor inteiro, principalmente se você clica dentro da janela (modo de seleção congela tudo).
    try:                                   # desliga o "modo de seleção" da janela preta (clicar nela congelava o servidor)
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-10)
        mode = ctypes.c_uint32()
        if k.GetConsoleMode(h, ctypes.byref(mode)):
            k.SetConsoleMode(h, (mode.value & ~0x0040) | 0x0080)
    except Exception:  # noqa: BLE001
        pass
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)
