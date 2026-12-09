"""Chat com o seu analista (local, sem IA paga).

Entende perguntas comuns de trading em português e responde com a ANÁLISE REAL do par
(analyst_engine sobre as velas do MT5). Não é uma IA de conversa livre: reconhece intenções
(analisar, comprar, vender, lote, tendência, níveis, notícias, melhores pares…) e monta a resposta.
"""

from __future__ import annotations

import re
import unicodedata

import analyst_engine
import mt5_connector as conn

ALIASES = {
    "ouro": "XAUUSD", "gold": "XAUUSD", "prata": "XAGUSD", "silver": "XAGUSD",
    "nasdaq": "NAS100", "nas": "NAS100", "dow": "US30", "dow jones": "US30", "sp500": "SP500", "s&p": "SP500",
    "dax": "DAX40", "bitcoin": "BTCUSD", "btc": "BTCUSD", "ethereum": "ETHUSD", "eth": "ETHUSD",
    "petroleo": "XTIUSD", "petróleo": "XTIUSD", "euro": "EURUSD", "libra": "GBPUSD", "cabo": "GBPUSD",
    "iene": "USDJPY", "yen": "USDJPY", "dolar iene": "USDJPY", "aussie": "AUDUSD", "kiwi": "NZDUSD",
    "loonie": "USDCAD", "franco": "USDCHF", "fiber": "EURUSD", "dragao": "GBPJPY", "dragão": "GBPJPY",
    # moeda sozinha → o par principal dela contra o dólar
    "aud": "AUDUSD", "australiano": "AUDUSD", "nzd": "NZDUSD", "neozelandes": "NZDUSD", "cad": "USDCAD",
    "canadense": "USDCAD", "chf": "USDCHF", "suico": "USDCHF", "jpy": "USDJPY", "gbp": "GBPUSD", "eur": "EURUSD",
}
TF_WORDS = [
    (r"\b(m1|1 ?min(uto)?s?)\b", "M1"), (r"\b(m5|5 ?min(utos)?)\b", "M5"), (r"\b(m15|15 ?min(utos)?)\b", "M15"),
    (r"\b(m30|30 ?min(utos)?)\b", "M30"), (r"\b(h1|1 ?h(ora)?)\b", "H1"), (r"\b(h4|4 ?h(oras)?)\b", "H4"),
    (r"\b(d1|diario|di[aá]rio|grafico diario)\b", "D1"),
]
NIGHT = ["USDJPY", "AUDUSD", "NZDUSD", "AUDJPY", "NZDJPY", "EURJPY", "GBPJPY", "CADJPY", "AUDNZD", "AUDCAD", "XAUUSD"]
DAY = ["EURUSD", "GBPUSD", "USDCAD", "USDCHF", "EURGBP", "XAUUSD", "NAS100", "US30", "SP500", "DAX40"]


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower())
    return "".join(c for c in s if unicodedata.category(c) != "Mn")


def _has(text: str, *words: str) -> bool:
    return any(re.search(rf"\b{w}", text) for w in words)


def _symbols() -> set[str]:
    try:
        return {s["name"] for s in conn.list_symbols()}
    except Exception:  # noqa: BLE001
        return set()


def detect(message: str, known: set[str]) -> tuple[str | None, str | None]:
    from symbols_catalog import resolve
    raw = message.upper().replace("/", "")
    # nomes com ponto (US100.cash, BRK.B) precisam de escape; comparação sem diferenciar maiúsculas
    sym = next((s for s in sorted(known, key=len, reverse=True)
                if len(s) >= 3 and re.search(rf"(?<![A-Z0-9]){re.escape(s.upper())}(?![A-Z0-9])", raw)), None)
    t = _norm(message)
    if not sym:
        for k, v in sorted(ALIASES.items(), key=lambda x: -len(x[0])):
            if re.search(rf"\b{re.escape(_norm(k))}\b", t):
                sym = resolve(v, known) if known else v   # NAS100 numa corretora, US100.cash em outra
                if sym:
                    break
    tf = next((v for pat, v in TF_WORDS if re.search(pat, t)), None)
    return sym, tf


def _num(pattern: str, text: str) -> float | None:
    m = re.search(pattern, text)
    return float(m.group(1).replace(",", ".")) if m else None


def _f(a: dict, v) -> str:
    return "—" if v is None else f"{v:.{a['digits']}f}"


def _plan_text(a: dict, p: dict | None, title: str) -> list[str]:
    if not p:
        return [f"Não vejo uma zona de {title.lower()} clara agora em {a['symbol']} {a['tf']}."]
    out = [f"**{title} em {a['symbol']} ({a['tf']})** — zona {_f(a, p['zone']['bottom'])} a {_f(a, p['zone']['top'])} ({p['zone_label']}).",
           f"• Entrada: **{_f(a, p['entry'])}**",
           f"• Stop: **{_f(a, p['sl'])}**",
           f"• Alvo 1: **{_f(a, p['tp1'])}** (1:{p['rr1']}) · Alvo 2: {_f(a, p['tp2'])} (1:{p['rr2']})",
           f"• Lote: **{p['lot']}** (arrisca US$ {p['risk_usd']})",
           f"• Confluências: {p['score']}/6 — " + ", ".join(c['text'] for c in p['checklist'] if c['ok'])]
    if p["distance_atr"] > 2:
        out.append(f"O preço ainda está a {p['distance_atr']} ATR da entrada: é ordem de espera, não entrada a mercado.")
    return out


def _explain(a: dict, t: str) -> str:
    """Explica em linguagem simples POR QUE o analista prefere um lado — e responde à leitura do usuário."""
    v, sym, tf, b = a["verdict"], a["symbol"], a["tf"], a["bias"]
    if _has(t, "compr", "long", "alta", "subir"):
        k = "buy"
    elif _has(t, "vend", "short", "cair", "queda"):
        k = "sell"
    else:
        k = "buy" if v["action"] == "COMPRA" else "sell" if v["action"] == "VENDA" else None
    p = a["plans"].get(k) if k else None
    other = a["plans"].get("sell" if k == "buy" else "buy") if k else None
    up = k == "buy"
    want = "ALTA" if up else "BAIXA"
    ev = a["structure"]["events"][-1] if a["structure"]["events"] else None
    c = a["candles"][-8:]
    atr = a["atr"] or 1e-9
    drop = (max(x["high"] for x in c) - c[-1]["close"]) / atr if c else 0     # quanto recuou da máxima recente
    rise = (c[-1]["close"] - min(x["low"] for x in c)) / atr if c else 0      # quanto subiu da mínima recente
    reds = sum(x["close"] < x["open"] for x in c)
    L = []

    # 1) responde à leitura do usuário
    user_pull_down = _has(t, "pullback", "correc", "retra", "caind", "baix", "descend")
    user_pull_up = _has(t, "subind", "alta", "repique")
    if p and up and user_pull_down:
        L.append(f"Boa leitura, chefe: o **{tf} fez sim um pullback de baixa** (das últimas {len(c)} velas, {reds} foram de baixa, "
                 f"recuou {drop:.1f} ATR da máxima recente). **E é justamente por isso que eu procuro compra.** 👇")
    elif p and not up and user_pull_up and not _has(t, "baix"):
        L.append(f"Boa leitura: o **{tf} deu um repique de alta** ({len(c) - reds} das últimas {len(c)} velas subiram, {rise:.1f} ATR desde a mínima). "
                 "**É exatamente esse repique que eu uso para vender.** 👇")
    else:
        L.append(f"Vou te explicar o meu raciocínio em **{sym} {tf}** passo a passo 👇")

    # 2) quadro maior
    L.append(f"**1. Quem manda é o tempo maior.** Diário em **{b['D1']}**, H4 em **{b['H4']}** e a estrutura do {tf} em "
             f"**{a['structure']['trend']}**.")
    if ev:
        kind = "BOS (rompimento que confirma a tendência)" if ev["type"] == "BOS" else "CHoCH (primeiro sinal de virada)"
        L.append(f"O último evento no {tf} foi um {kind} para **{'cima' if ev['dir'] == 'UP' else 'baixo'}** em {_f(a, ev['price'])}.")

    if not p:
        L.append(f"Não tenho uma zona de {'compra' if up else 'venda'} clara agora, então **não entro desse lado**. "
                 f"Veredito atual: **{v['action']}** — {v['headline']}.")
        return "\n".join(L)

    aligned = [x for x in (b["D1"], b["H4"], a["structure"]["trend"]) if x == want]
    # 3) por que a correção é oportunidade (ou alerta)
    if len(aligned) >= 2:
        L.append(f"**2. Correção contra a tendência = oportunidade.** Em tendência de {want.lower()}, o mercado não "
                 f"{'sobe' if up else 'cai'} em linha reta: ele {'desce' if up else 'sobe'} um pouco para pegar liquidez e "
                 f"depois continua. Um pullback no {tf} só vira problema se **quebrar a estrutura** (fechar além do último "
                 f"{'fundo' if up else 'topo'}). Enquanto não quebra, é a chance de entrar {'barato' if up else 'caro'}.")
    else:
        L.append(f"**2. Atenção:** o tempo maior **não** está todo a favor ({len(aligned)}/3 alinhados com {want.lower()}). "
                 "Aqui a entrada é mais arriscada — eu só entraria com confirmação na zona.")

    # 4) a zona
    z = p["zone"]
    price = a["price"]
    where = "**dentro da zona**" if z["bottom"] <= price <= z["top"] else (
        f"**acima** da zona ({p['distance_atr']} ATR)" if price > z["top"] else f"**abaixo** da zona ({p['distance_atr']} ATR)")
    L.append(f"**3. Onde entro:** zona {_f(a, z['bottom'])}–{_f(a, z['top'])} = **{p['zone_label']}**. É onde o preço "
             f"deixou rastro de {'compradores' if up else 'vendedores'} antes. Preço agora em {_f(a, price)}, {where}; "
             f"região de {a['region']}.")

    # 5) checklist honesto
    ok = [x["text"] for x in p["checklist"] if x["ok"]]
    bad = [x["text"] for x in p["checklist"] if not x["ok"]]
    L.append(f"**4. Confluências {p['score']}/6:** ✅ " + ("; ".join(ok) or "nenhuma"))
    if bad:
        L.append("⚠️ Contra: " + "; ".join(bad))

    # 6) o que me faria mudar de ideia
    L.append(f"**5. Quando eu estaria errado:** se o preço {'fechar abaixo' if up else 'fechar acima'} de "
             f"**{_f(a, p['sl'])}** (stop), a zona falhou e a leitura de {'pullback' if up else 'repique'} vira "
             f"**{'virada para baixo' if up else 'virada para cima'}** — aí eu saio e paro de procurar "
             f"{'compra' if up else 'venda'}. Risco US$ {p['risk_usd']} para buscar {_f(a, p['tp1'])} (1:{p['rr1']}).")

    # 7) o outro lado
    if other:
        L.append(f"**6. E o outro lado?** A {other['side'].lower()} está com {other['score']}/6 "
                 f"(zona {_f(a, other['zone']['bottom'])}–{_f(a, other['zone']['top'])}). "
                 + ("Por isso prefiro esta." if other["score"] < p["score"] else
                    "Está parecido — por isso eu ficaria de fora até um lado ganhar força." if other["score"] == p["score"] else
                    f"Na verdade a {other['side'].lower()} está mais forte agora — veredito: **{v['action']}**."))
    L.append(f"_Resumo: {v['headline']}._")
    return "\n".join(L)


def reply(message: str, symbol: str, tf: str, balance: float, risk: float) -> dict:
    known = _symbols()
    t = _norm(message)
    sym, new_tf = detect(message, known)
    symbol, tf = (sym or symbol).upper(), (new_tf or tf).upper()
    risk = _num(r"(\d+(?:[.,]\d+)?)\s*%", t) or risk
    bal = _num(r"(?:banca|conta|saldo)\D{0,12}(\d+(?:[.,]\d+)?)", t)
    balance = bal or balance

    # conversa do dia a dia (oi, parabéns, valeu, placar do dia, desabafo, tchau…)
    try:
        import chat_talk
        said = chat_talk.talk(t, bool(sym))
        if said:
            return {"reply": said, "symbol": symbol, "tf": tf}
    except Exception:  # noqa: BLE001
        pass

    # ajuda / saudação
    if _has(t, "ajuda", "o que (voce|vc) faz", "comandos", "como (te )?uso"):
        return {"reply": "\n".join([
            "Sou o seu analista. Posso:",
            "• **Analisar** um par: _\"analisa o ouro no H1\"_",
            "• Mostrar onde **comprar** ou **vender**: _\"onde compro o EURUSD?\"_",
            "• Calcular o **lote**: _\"qual o lote com 1% numa banca de 5000?\"_",
            "• Dizer a **tendência**, os **níveis**, a **liquidez** e os **FVG**",
            "• Listar os **melhores pares** agora: _\"quais pares estão bons?\"_",
            "• Ver **notícias** fortes: _\"tem notícia hoje?\"_"]), "symbol": symbol, "tf": tf}

    # melhores pares agora
    if _has(t, "melhores", "oportunidade", "quais pares", "qual par", "o que operar", "scanner", "varre"):
        import datetime as _dt
        import symbols_catalog
        tabs = {x["key"]: x["syms"] for x in symbols_catalog.catalog()["tabs"]}
        night, day = tabs.get("night") or NIGHT, tabs.get("day") or DAY   # só pares que existem na corretora
        hour = _dt.datetime.now().hour
        group = night if _has(t, "noite", "asia") else day if _has(t, "dia", "londres", "nova york", "ny") else (
            night if hour >= 19 or hour < 6 else day)
        found = []
        for s in group:
            try:
                a = analyst_engine.analyze(s, tf, balance, risk)
            except Exception:  # noqa: BLE001
                continue
            v = a["verdict"]["action"]
            if v in ("COMPRA", "VENDA"):
                p = a["plans"]["buy" if v == "COMPRA" else "sell"]
                found.append((p["score"], -p["distance_atr"], s, v, p, a))
        if not found:
            return {"reply": f"Varri {len(group)} pares no {tf}: nenhum com lado claro agora. Melhor esperar.", "symbol": symbol, "tf": tf}
        found.sort(reverse=True)
        lines = [f"Varri {len(group)} pares no {tf}. Os com lado mais claro agora:"]
        for score, _, s, v, p, a in found[:5]:
            lines.append(f"• **{s}** — {'▲' if v == 'COMPRA' else '▼'} {v} na zona {_f(a, p['zone']['bottom'])}–{_f(a, p['zone']['top'])}, "
                         f"{score}/6 confluências, a {p['distance_atr']} ATR do preço")
        lines.append("Me diga qual quer ver que eu abro no gráfico.")
        return {"reply": "\n".join(lines), "symbol": symbol, "tf": tf}

    try:
        a = analyst_engine.analyze(symbol, tf, balance, risk)
    except Exception as exc:  # noqa: BLE001
        return {"reply": f"Não consegui ler {symbol} no MetaTrader: {exc}", "symbol": symbol, "tf": tf}
    v = a["verdict"]
    pref = a["plans"]["buy" if v["action"] == "COMPRA" else "sell"] if v["action"] != "ESPERAR" else None

    if _has(t, "noticia", "calendario", "news", "payroll", "fomc", "cpi"):
        try:
            import news_engine
            m = news_engine.get_macro_context()
            cal = [e for e in m["calendar"] if e.get("impact") == "High"]
            lines = ["**Notícias fortes (USD/EUR) nas próximas horas:**"] + [
                f"• {e['time_brt']} — [{e['currency']}] {e['title']}" for e in cal[:6]] if cal else ["Nenhuma notícia forte de USD/EUR nas próximas horas."]
            if m["is_blackout"]:
                lines.append(f"⚠️ Agora é janela de notícia: {m['blackout_reason']}. Evite entrar.")
            return {"reply": "\n".join(lines), "symbol": symbol, "tf": tf}
        except Exception as exc:  # noqa: BLE001
            return {"reply": f"Não consegui ler o calendário agora ({exc}).", "symbol": symbol, "tf": tf}

    if _has(t, "lote", "quanto (eu )?entro", "quanto arrisc", "tamanho da (mao|posicao)", "risco"):
        lines = [f"Com banca de **US$ {balance:,.0f}** e risco de **{risk}%** (US$ {balance * risk / 100:,.2f} por operação):".replace(",", ".")]
        for k, name in (("buy", "Compra"), ("sell", "Venda")):
            p = a["plans"][k]
            if p:
                lines.append(f"• {name}: **{p['lot']} lote** (stop de {_f(a, abs(p['entry'] - p['sl']))} → arrisca US$ {p['risk_usd']})")
        lines.append("O lote já respeita o mínimo e o passo da sua corretora.")
        return {"reply": "\n".join(lines), "symbol": symbol, "tf": tf, "balance": balance, "risk": risk}

    # "por que compra?", "reveja", "explica", "pra mim tá caindo" → explica o raciocínio, não só o plano
    why = _has(t, "explic", "revej", "revis", "motivo", "justific", "nao entendi", "como assim", "tem certeza",
               "por que", "por q", "pq", "porque (seria|e|ta|esta|voce|vc)", "faz sentido", "discord")
    if why or (_has(t, "porque") and _has(t, "compr", "vend", "entrada", "pullback", "baix", "alta")):
        return {"reply": _explain(a, t), "symbol": symbol, "tf": tf}

    asks_trend = _has(t, "tendencia", "vies", "direcao", "estrutura", "contexto", "esta de alta", "esta de baixa")
    if not asks_trend and _has(t, "compr", "long", "subir"):
        return {"reply": "\n".join(_plan_text(a, a["plans"]["buy"], "Compra")), "symbol": symbol, "tf": tf}
    if not asks_trend and _has(t, "vend", "short", "cair", "queda"):
        return {"reply": "\n".join(_plan_text(a, a["plans"]["sell"], "Venda")), "symbol": symbol, "tf": tf}

    if asks_trend:
        ev = a["structure"]["events"][-1] if a["structure"]["events"] else None
        lines = [f"**Tendência de {symbol}:** Diário {a['bias']['D1']}, H4 {a['bias']['H4']}, {tf} {a['bias'][tf]}.",
                 f"Estrutura do {tf}: **{a['structure']['trend']}**."]
        if ev:
            lines.append(f"Último evento: {ev['type']} para {'cima' if ev['dir'] == 'UP' else 'baixo'} em {_f(a, ev['price'])}.")
        lines.append(f"Preço na região de {a['region']}. RSI {a['rsi']}.")
        return {"reply": "\n".join(lines), "symbol": symbol, "tf": tf}

    if _has(t, "nive", "suporte", "resistencia", "liquidez", "poc", "maxima", "minima", "regi"):
        L = a["levels"]
        lines = [f"**Níveis de {symbol} ({tf})** — preço {_f(a, a['price'])}:",
                 f"• Máxima de ontem {_f(a, L['pdh'])} · Mínima de ontem {_f(a, L['pdl'])}",
                 f"• POC {_f(a, L['poc'])} · Área de valor {_f(a, L['val'])} – {_f(a, L['vah'])}"]
        up = [x for x in a["liquidity"] if x["side"] == "acima"]
        dn = [x for x in a["liquidity"] if x["side"] == "abaixo"]
        if up: lines.append("• Liquidez acima: " + ", ".join(_f(a, x["price"]) for x in up))
        if dn: lines.append("• Liquidez abaixo: " + ", ".join(_f(a, x["price"]) for x in dn))
        return {"reply": "\n".join(lines), "symbol": symbol, "tf": tf}

    if _has(t, "fvg", "gap", "imbalance", "desequilibrio"):
        fv = a["fvgs"][-4:]
        lines = [f"**FVG em aberto em {symbol} ({tf}):**"] + [f"• {x['type'].lower()}: {_f(a, x['bottom'])} – {_f(a, x['top'])} ({x['filled']}% preenchido)" for x in fv] \
            if fv else [f"Nenhum FVG em aberto em {symbol} {tf}."]
        return {"reply": "\n".join(lines), "symbol": symbol, "tf": tf}

    if _has(t, "stop", "alvo", "tp", "sl", "saida", "gain"):
        if not pref:
            return {"reply": f"Agora o veredito é ESPERAR em {symbol}. " + v["headline"] + ".", "symbol": symbol, "tf": tf}
        return {"reply": "\n".join(_plan_text(a, pref, pref["side"].capitalize())), "symbol": symbol, "tf": tf}

    if _has(t, "spread", "sessao", "horario", "abert"):
        return {"reply": f"Spread de {symbol} agora: **{a['spread_points']} pontos**. ATR do {tf}: {_f(a, a['atr'])}. "
                         "À noite (sessão asiática) os spreads costumam abrir mais; pares com iene, AUD e NZD têm mais movimento.",
                "symbol": symbol, "tf": tf}

    # padrão: análise resumida
    greet = "Fala, chefe! " if _has(t, "oi", "ola", "bom dia", "boa tarde", "boa noite", "e ai", "salve") else ""
    if not greet and not sym and not new_tf and not _has(t, "analis", "como (esta|ta)", "o que (voce )?acha", "resumo", "veredito"):
        # conversa que eu não reconheço: responde como gente, sem despejar a análise inteira
        side = {"COMPRA": "puxando para **compra**", "VENDA": "puxando para **venda**"}.get(v["action"], "sem lado claro (melhor **esperar**)")
        return {"reply": "\n".join([
            f"Saquei, chefe. 😄 Sou melhor de mercado do que de papo, mas tô aqui contigo.",
            f"Enquanto isso: o **{symbol} {tf}** está em {_f(a, a['price'])}, {side}.",
            "_Pode falar comigo do jeito que quiser: \"como foi hoje?\", \"onde compro?\", \"tomei stop\", \"quais pares estão bons?\"._"]),
            "symbol": symbol, "tf": tf}
    lines = [f"{greet}**{symbol} {tf}** está em {_f(a, a['price'])}.",
             f"Diário {a['bias']['D1']}, H4 {a['bias']['H4']}, estrutura do {tf} em {a['structure']['trend']}, preço em {a['region']}.",
             f"**Veredito: {v['action']}** — {v['headline']}."]
    if pref:
        lines += [f"• Entrada {_f(a, pref['entry'])} · Stop {_f(a, pref['sl'])} · Alvo {_f(a, pref['tp1'])} (1:{pref['rr1']}) · **Lote {pref['lot']}**"]
    lines.append("_Pergunte \"onde compro?\", \"qual o lote?\", \"níveis\" ou \"quais pares estão bons?\"._")
    return {"reply": "\n".join(lines), "symbol": symbol, "tf": tf}
