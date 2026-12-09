"""PDF de cada entrada registrada no PEGUEI: o CRITÉRIO DE ANÁLISE completo da operação.

Para quando a mesa proprietária pergunta "qual critério você usou nessa operação?". Não é para copiar e mandar: é
para a pessoa ENTENDER o método e conseguir remontar a análise na própria tela e explicar com as próprias palavras.

Conteúdo: resumo para explicar em 30 s · plano · método passo a passo (tendência D1/H4, estrutura, premium/desconto,
zona, entrada, stop, alvos, checklist, gestão de risco) · contexto · leitura do analista · gráfico · como remontar no
MT5/TradingView · o que invalidaria · resultado · perguntas que a mesa pode fazer · glossário.

As regras descritas aqui são as MESMAS do analyst_engine.py (média de 50, fractal de 2 velas, FVG de 3 velas, Volume
Profile de 150 velas / 70%, stop = zona + 0,3 ATR com mínimo de 1 ATR, alvo 1 ≥ 1:1,5...). Se o motor mudar, mudar aqui.

A "foto" da análise (trade_notes) é guardada no momento do PEGUEI. Entradas antigas (sem foto) mostram as regras e os
dados guardados na entrada. Para desfazer: apagar este arquivo e restaurar de _backup_antes_pdf.
"""
from __future__ import annotations

import base64
import io
import json
import time
from datetime import datetime
from pathlib import Path

from fpdf import FPDF

import tracker

ORANGE, GREEN, RED, GREY, DARK, LIGHT = (255, 106, 26), (24, 160, 90), (214, 48, 79), (110, 110, 120), (20, 20, 24), (244, 244, 246)
BLUE = (40, 110, 200)
RES = {"ALVO1": "ALVO 1 (WIN)", "ALVO2": "ALVO 2 (WIN)", "STOP": "STOP (LOSS)", "MANUAL": "SAÍDA MANUAL", "EXPIRADA": "EXPIRADA"}


# ------------------------------------------------------------------ foto da análise (guardada no PEGUEI)
def init() -> None:
    with tracker.db() as c:
        c.execute("CREATE TABLE IF NOT EXISTS trade_notes(signal_id INTEGER PRIMARY KEY, created_at INTEGER, snap TEXT, chart BLOB)")


def save_note(signal_id: int, snap: dict | None, chart_data_url: str | None) -> None:
    """Guarda a análise do momento da entrada (+ imagem do gráfico em base64 'data:image/...')."""
    if not snap and not chart_data_url:
        return
    img = None
    if chart_data_url and "," in chart_data_url:
        try:
            img = base64.b64decode(chart_data_url.split(",", 1)[1])
            if len(img) > 3_000_000:
                img = None
        except Exception:  # noqa: BLE001
            img = None
    init()
    with tracker.db() as c:
        c.execute("INSERT OR REPLACE INTO trade_notes VALUES (?,?,?,?)",
                  (int(signal_id), int(time.time()), json.dumps(snap or {}, ensure_ascii=False)[:300_000], img))


def get_note(signal_id: int) -> tuple[dict, bytes | None]:
    init()
    with tracker.db() as c:
        r = c.execute("SELECT snap, chart FROM trade_notes WHERE signal_id = ?", (int(signal_id),)).fetchone()
    if not r:
        return {}, None
    try:
        snap = json.loads(r["snap"] or "{}")
    except Exception:  # noqa: BLE001
        snap = {}
    return snap, r["chart"]


# ------------------------------------------------------------------ PDF base
def _font_paths() -> tuple[str, str] | None:
    for reg, bold in (("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
                      ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")):
        if Path(reg).exists() and Path(bold).exists():
            return reg, bold
    return None


class _Doc(FPDF):
    fam = "helvetica"

    def footer(self):
        self.set_y(-14)
        self.set_font(self.fam, "", 7.5)
        self.set_text_color(*GREY)
        self.multi_cell(0, 3.6, self.t("Material educativo gerado pelo FX Analista para estudo do critério da operação. Não é recomendação "
                                       f"de investimento: operar envolve risco de perda. Página {self.page_no()}"), align="C")

    def t(self, s) -> str:
        s = "" if s is None else str(s)
        if self.fam == "helvetica":                      # sem fonte TTF: só latin-1
            s = s.replace("−", "-").replace("–", "-").replace("—", "-").replace("≥", ">=").replace("≤", "<=")
            s = s.encode("latin-1", "ignore").decode("latin-1")
        return "".join(ch for ch in s if ord(ch) < 0x2190 or ch in "−–—•…≥≤→≈")         # tira emojis/símbolos sem glifo


def _usd(v) -> str:
    if v is None:
        return "—"
    s = f"{abs(v):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return ("+" if v > 0 else "−" if v < 0 else "") + "US$ " + s


def _num(v, n=2) -> str:
    return f"{v:,.{n}f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _session(ts: int) -> str:
    h = datetime.fromtimestamp(ts, tracker.BRT).hour
    if 4 <= h < 9:
        return "sessão de Londres"
    if 9 <= h < 13:
        return "Londres + Nova York juntas (horário de maior volume)"
    if 13 <= h < 18:
        return "sessão de Nova York"
    return "sessão da Ásia (volume menor)"


# ------------------------------------------------------------------ PDF
def build(row: dict, user_name: str = "") -> bytes:  # noqa: C901 (relatório longo de propósito)
    snap, img = get_note(row["id"])
    d = int(row.get("digits") or 5)
    pt = 10 ** -d
    sell = row["side"] == "VENDA"
    lado, lado_min = ("VENDA", "venda") if sell else ("COMPRA", "compra")
    side_col = RED if sell else GREEN
    tf = row["tf"]
    fx = lambda v: "—" if v is None else f"{float(v):.{d}f}"                    # noqa: E731

    def dist(a, b) -> str:
        p = round(abs(a - b) / pt)
        return f"{p} pontos" + (f" = {p / 10:g} pips" if d in (3, 5) else "")

    plan = snap.get("plan") or {}
    v = snap.get("verdict") or {}
    bias = snap.get("bias") or {}
    atr = snap.get("atr")
    zone = plan.get("zone")
    zl = plan.get("zone_label") or row.get("zone_label") or ""
    rng = snap.get("range") or {}
    lv = snap.get("levels") or {}
    liq = snap.get("liquidity") or []
    sw = snap.get("swings") or {}
    ms = snap.get("mesa") or {}
    risk = row.get("risk_usd")
    entry, sl, tp1, tp2 = row["entry"], row["sl"], row["tp1"], row["tp2"]
    p_entry = plan.get("entry")
    sc = plan.get("score", row.get("score"))
    checklist = plan.get("checklist") or []
    when = datetime.fromtimestamp(row["opened_at"], tracker.BRT) if row.get("opened_at") else None
    zone_reg = None                                  # onde fica a ZONA de entrada na faixa (premium / desconto)
    if zone and rng.get("high") is not None and rng["high"] > rng["low"]:
        zpos = ((zone["top"] + zone["bottom"]) / 2 - rng["low"]) / (rng["high"] - rng["low"])
        zone_reg = "premium (cara)" if zpos > 0.55 else "desconto (barata)" if zpos < 0.45 else "equilíbrio (meio)"

    def target_label(t) -> str:
        """De onde veio o alvo: liquidez, topo/fundo anterior ou múltiplo do risco."""
        if t is None:
            return ""
        for x in liq:
            if abs(x["price"] - t) <= 1.5 * pt:
                return f"liquidez {x['side']} ({x['touches']} topos/fundos iguais = stops acumulados)"
        for s in (sw.get("lows") if sell else sw.get("highs")) or []:
            if abs(s["price"] - t) <= 1.5 * pt:
                return "fundo anterior (onde o preço já virou antes)" if sell else "topo anterior (onde o preço já virou antes)"
        rr = abs(t - (p_entry or entry)) / abs((p_entry or entry) - sl) if sl != (p_entry or entry) else 0
        if any(abs(rr - k) < 0.06 for k in (2, 3)):
            return f"{round(rr)}x o risco (não havia referência no caminho, então usa-se um múltiplo do stop)"
        return ("fundo anterior / liquidez abaixo" if sell else "topo anterior / liquidez acima") + " (referência onde o preço já virou antes)"

    pdf = _Doc(format="A4")
    fp = _font_paths()
    if fp:
        pdf.add_font("ui", "", fp[0]); pdf.add_font("ui", "B", fp[1]); pdf.fam = "ui"
    pdf.set_auto_page_break(True, 18)
    pdf.set_margins(14, 12, 14)
    pdf.add_page()
    W = pdf.w - 28
    F = lambda style="", size=10: pdf.set_font(pdf.fam, style, size)          # noqa: E731
    T = pdf.t

    # ---------------- cabeçalho
    pdf.set_fill_color(*DARK); pdf.rect(0, 0, pdf.w, 30, "F")
    pdf.set_xy(14, 7); F("B", 17); pdf.set_text_color(255, 255, 255); pdf.cell(0, 8, T("FX ANALISTA · CRITÉRIO DA OPERAÇÃO"), new_x="LMARGIN", new_y="NEXT")
    F("", 9.5); pdf.set_text_color(200, 200, 205)
    pdf.cell(0, 5, T(f"Entrada #{row['id']} · {when:%d/%m/%Y às %H:%M} (Brasília)" if when else f"Entrada #{row['id']}")
             + T(f" · {user_name}" if user_name else ""))
    pdf.set_xy(pdf.w - 74, 8); F("B", 15); pdf.set_text_color(*side_col)
    pdf.cell(60, 8, T(f"{lado}  {row['symbol']}"), align="R")
    pdf.set_xy(pdf.w - 74, 16); F("", 9.5); pdf.set_text_color(200, 200, 205)
    pdf.cell(60, 5, T(f"tempo gráfico {tf}"), align="R")
    pdf.set_y(36)

    def section(title: str):
        if pdf.get_y() > pdf.h - 45:
            pdf.add_page()
        pdf.ln(2); F("B", 11.5); pdf.set_text_color(*ORANGE); pdf.cell(0, 7, T(title.upper()), new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(*ORANGE); pdf.set_line_width(0.4); pdf.line(14, pdf.get_y(), 14 + W, pdf.get_y()); pdf.ln(2.5)
        pdf.set_text_color(*DARK)

    def sub(title: str):
        if pdf.get_y() > pdf.h - 35:
            pdf.add_page()
        pdf.ln(1.2); F("B", 10); pdf.set_text_color(*BLUE); pdf.multi_cell(0, 5, T(title), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(*DARK)

    def kv_grid(items: list[tuple[str, str, tuple | None]], cols: int = 4):
        cw = W / cols
        for i in range(0, len(items), cols):
            if pdf.get_y() > pdf.h - 34:
                pdf.add_page()
            y = pdf.get_y()
            for j, (k, val, col) in enumerate(items[i:i + cols]):
                x = 14 + j * cw
                pdf.set_fill_color(*LIGHT); pdf.rect(x + 0.5, y, cw - 1, 14, "F")
                pdf.set_xy(x + 3, y + 1.6); F("", 7.5); pdf.set_text_color(*GREY); pdf.cell(cw - 6, 4, T(k.upper()))
                size = 11
                F("B", size)
                while size > 6.5 and pdf.get_string_width(T(val)) > cw - 6:      # texto comprido: diminui a letra
                    size -= 0.5; F("B", size)
                pdf.set_xy(x + 3, y + 6.2); pdf.set_text_color(*(col or DARK)); pdf.cell(cw - 6, 6, T(val))
            pdf.set_y(y + 16)
        pdf.set_text_color(*DARK)

    def para(text: str, size: float = 9.5, style: str = "", col=DARK):
        F(style, size); pdf.set_text_color(*col); pdf.multi_cell(0, 4.8, T(text), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(*DARK)

    def bullet(text: str, ok: bool | None = None, label: str = ""):
        if pdf.get_y() > pdf.h - 26:                    # não deixa a bolinha sozinha no fim da página
            pdf.add_page()
        y = pdf.get_y() + 1.9
        col = GREY if ok is None else GREEN if ok else RED
        pdf.set_fill_color(*col); pdf.ellipse(16, y - 1.2, 2.4, 2.4, "F")
        pdf.set_x(21)
        if label:
            F("B", 9.5); pdf.set_text_color(*DARK)
            pdf.write(4.8, T(label + " "))
        F("", 9.5); pdf.set_text_color(*DARK)
        pdf.multi_cell(W - 7 if not label else 0, 4.8, T(text), new_x="LMARGIN", new_y="NEXT")

    def rule(text: str):
        """Caixinha cinza: a REGRA usada (igual para toda operação)."""
        F("", 8.6); pdf.set_text_color(*GREY)
        pdf.set_fill_color(248, 248, 250)
        pdf.multi_cell(0, 4.3, T("Regra: " + text), fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(*DARK); pdf.ln(0.8)

    # ================= 0. RESUMO
    section("Resumo: como explicar esta operação em 30 segundos")
    favor = [c["text"] for c in checklist if c.get("ok")]
    tend = " e ".join(f"{k} em {bv.lower()}" for k, bv in bias.items() if k in ("D1", "H4"))
    want = "BAIXA" if sell else "ALTA"
    a_favor_tend = all(bias.get(k) == want for k in ("D1", "H4")) if bias else None
    resumo = [f"Fiz uma {lado_min} em {row['symbol']} no gráfico de {tf}"
              + (f", {_session(row['opened_at'])}" if row.get("opened_at") else "") + "."]
    if tend:
        resumo.append(f"O contexto maior estava com {tend}" + (", então a operação foi A FAVOR da tendência." if a_favor_tend
                                                                 else ", então a operação NÃO estava 100% alinhada com a tendência maior (por isso o risco controlado)."))
    if zl:
        resumo.append(f"Esperei o preço {'subir' if sell else 'cair'} até uma zona de {lado_min} formada por {zl}"
                      + (f" ({fx(zone['bottom'])} a {fx(zone['top'])})" if zone else "")
                      + (f", na região {zone_reg} da faixa" if zone_reg else "") + ".")
    resumo.append(f"Entrei em {fx(entry)}, com stop em {fx(sl)} ({dist(entry, sl)}) "
                  f"{'acima' if sell else 'abaixo'} da zona — se o preço passar dali, a ideia está errada.")
    resumo.append(f"Alvos: {fx(tp1)} (1:{row.get('rr1')}) e {fx(tp2)} (1:{row.get('rr2')}), nas próximas referências "
                  f"{'abaixo' if sell else 'acima'}.")
    if risk:
        resumo.append(f"Risco de {_usd(risk).replace('+', '')} nessa entrada"
                      + (f" ({ms['per_pct']:g}% da conta de US$ {_num(ms['size'], 0)})" if ms.get("per_pct") and ms.get("size") else "")
                      + f", lote {row['lot']:.2f} calculado para o stop custar exatamente esse valor." if row.get("lot") is not None else ".")
    if sc is not None:
        resumo.append(f"O checklist do método tinha {sc} de 6 pontos a favor" + (f" ({', '.join(favor[:4]).lower()})" if favor else "") + ".")
    para(" ".join(resumo), 10)

    # ================= 1. PLANO
    section("1. O plano da entrada")
    kv_grid([("Entrada", fx(entry), None), ("Stop", fx(sl), RED),
             ("Alvo 1", f"{fx(tp1)}  (1:{row.get('rr1')})", GREEN), ("Alvo 2", f"{fx(tp2)}  (1:{row.get('rr2')})", GREEN),
             ("Lote", f"{row['lot']:.2f}" if row.get("lot") is not None else "—", None), ("Risco no stop", _usd(-risk) if risk else "—", RED),
             ("Ganho no alvo 1", _usd(risk * row["rr1"]) if risk and row.get("rr1") else "—", GREEN),
             ("Ganho no alvo 2", _usd(risk * row["rr2"]) if risk and row.get("rr2") else "—", GREEN),
             ("Distância do stop", dist(entry, sl), None), ("Distância do alvo 1", dist(entry, tp1), None),
             ("Horário", f"{when:%H:%M}" if when else "—", None), ("Sessão", _session(row["opened_at"]).split(" (")[0] if row.get("opened_at") else "—", None)])

    # ================= 2. MÉTODO PASSO A PASSO
    section("2. O método, passo a passo (do maior para o menor)")
    para("A análise sempre segue a mesma ordem: primeiro o contexto maior (para qual lado operar), depois a estrutura no tempo da "
         "entrada, depois ONDE entrar (zona), e só então entrada, stop, alvo e tamanho da posição.", 9.2, col=GREY)

    sub("Passo 1 — Tendência maior (Diário e H4): para qual lado operar")
    if bias:
        for k, bv in bias.items():
            bullet(f"{k}: {bv}", (bv == want) if bv in ("ALTA", "BAIXA") else None)
    rule("média móvel exponencial de 50 períodos em cada tempo. Preço ACIMA da média e média SUBINDO = ALTA; preço ABAIXO e "
         "média CAINDO = BAIXA; fora disso = LATERAL. Prioridade: operar a favor do Diário e do H4.")

    sub(f"Passo 2 — Estrutura no {tf}: o mercado está fazendo topos e fundos mais altos ou mais baixos?")
    st = snap.get("structure") or {}
    if st.get("trend"):
        bullet(f"Estrutura do {tf}: {st['trend']}", st["trend"] == want)
    for e in (st.get("events") or [])[-3:]:
        when_e = datetime.fromtimestamp(e["time"], tracker.BRT).strftime("%H:%M") if e.get("time") else ""
        bullet(f"{e.get('type')} para {'cima' if e.get('dir') == 'UP' else 'baixo'} em {fx(e.get('price'))}" + (f" às {when_e}" if when_e else "")
               + (" — rompimento A FAVOR da tendência (confirma)." if e.get("type") == "BOS" else " — mudança de caráter (primeiro sinal de virada)."))
    rule("topo/fundo = vela com a máxima (ou mínima) maior que as 2 velas de cada lado (fractal). Quando uma vela FECHA além do último "
         "topo/fundo: se for a favor da tendência é BOS (quebra de estrutura, confirma); se for contra é CHoCH (mudança de caráter, "
         "primeiro sinal de virada).")

    sub("Passo 3 — Premium ou desconto: o preço está caro ou barato?")
    if rng.get("high") is not None:
        bullet(f"Faixa atual: do fundo {fx(rng['low'])} ao topo {fx(rng['high'])}; meio (equilíbrio) em {fx(rng.get('eq'))}.")
    if snap.get("region"):
        bullet(f"No momento do clique o preço ({fx(snap.get('price'))}) estava em {snap['region']}.")
    if zone_reg:
        bullet(f"A zona de entrada ({fx(zone['bottom'])} a {fx(zone['top'])}) fica na parte {zone_reg} da faixa"
               + (" — lugar certo para vender." if sell and zone_reg.startswith("prem") else " — lugar certo para comprar." if not sell and zone_reg.startswith("desc")
                  else " — não é o lado ideal da faixa para essa operação."),
               zone_reg.startswith("prem") if sell else zone_reg.startswith("desc"))
    rule("a faixa vai do menor fundo ao maior topo dos últimos 5 topos/fundos. Acima de 55% da faixa = PREMIUM (caro, lugar de vender); "
         "abaixo de 45% = DESCONTO (barato, lugar de comprar); no meio = equilíbrio (evitar entrar no meio).")

    sub(f"Passo 4 — A zona de {lado_min}: ONDE entrar")
    if zl:
        bullet(f"Zona: {zl}" + (f", de {fx(zone['bottom'])} a {fx(zone['top'])}" if zone else "") + ".")
        parts = [x.strip() for x in zl.split("+")]
        expl = {"FVG de baixa": "FVG de baixa: um 'vazio' de 3 velas deixado por uma queda forte (a máxima da 3ª vela ficou abaixo da mínima "
                                "da 1ª). O preço costuma voltar nesse vazio e reagir.",
                "FVG de alta": "FVG de alta: um 'vazio' de 3 velas deixado por uma subida forte (a mínima da 3ª vela ficou acima da máxima "
                               "da 1ª). O preço costuma voltar nesse vazio e reagir.",
                "Topo anterior": "Topo anterior: um topo recente onde o preço já foi rejeitado; vendedores costumam aparecer de novo ali.",
                "Fundo anterior": "Fundo anterior: um fundo recente onde o preço já foi rejeitado; compradores costumam aparecer de novo ali.",
                "POC": "POC (Point of Control): o preço com MAIS volume negociado nas últimas 150 velas; funciona como ímã e suporte/resistência.",
                "VAH": "VAH: topo da área de valor (onde aconteceram 70% dos negócios); acima dela o preço está 'caro'.",
                "VAL": "VAL: fundo da área de valor (onde aconteceram 70% dos negócios); abaixo dela o preço está 'barato'.",
                "Máxima de ontem": "Máxima de ontem: referência do dia anterior onde costuma haver ordens.",
                "Mínima de ontem": "Mínima de ontem: referência do dia anterior onde costuma haver ordens."}
        for p_ in parts:
            if p_ in expl:
                bullet(expl[p_])
        n_ref = len(parts)
        bullet(f"Confluência: {n_ref} referência{'s' if n_ref > 1 else ''} no mesmo lugar" + (" — quanto mais referências juntas, mais forte a zona." if n_ref > 1 else "."),
               n_ref >= 2)
    rule("entre FVGs, POC/VAH/VAL e topos/fundos recentes do lado certo do preço, escolhe-se a zona mais próxima (até 4 ATR) com MAIS "
         "referências encostadas (confluência). Se a zona for larga, usa-se só a parte de 1 ATR mais perto do preço.")

    sub("Passo 5 — Entrada: em que preço e como")
    bullet(f"Entrada planejada na borda {'de baixo' if sell else 'de cima'} da zona (a primeira que o preço toca): {fx(p_entry if p_entry else entry)}.")
    if p_entry and abs(p_entry - entry) > 0.5 * pt:
        bullet(f"Entrada executada: {fx(entry)} — diferença de {dist(entry, p_entry)} em relação ao plano "
               f"({'melhor' if (entry > p_entry) == sell else 'pior'} que o planejado).")
    if snap.get("exec") == "pendente":
        bullet(f"Execução: ordem pendente ({'SELL' if sell else 'BUY'} LIMIT/STOP) deixada no preço do plano, com stop e alvo já na ordem.")
    elif snap.get("exec") == "mercado":
        bullet("Execução: a mercado, quando o preço chegou na zona.")
    rule("não se entra no meio do caminho: espera-se o preço chegar na zona. Se o preço já andou mais de 35% do stop a favor sem você, "
         "não se persegue a entrada.")

    sub("Passo 6 — Stop: onde a ideia fica errada")
    bullet(f"Stop em {fx(sl)}, {dist(entry, sl)} da entrada.")
    if zone and atr:
        base = zone["top"] + 0.3 * atr if sell else zone["bottom"] - 0.3 * atr
        if abs(base - sl) <= 1.5 * pt:
            bullet(f"Posição: {'acima do topo' if sell else 'abaixo do fundo'} da zona ({fx(zone['top'] if sell else zone['bottom'])}) "
                   f"+ uma folga de 0,3 ATR ({fx(0.3 * atr)}) para o ruído normal do preço.")
        else:
            bullet(f"Posição: a distância mínima de 1 ATR ({fx(atr)}) — a zona era estreita e um stop menor seria tirado pelo ruído.")
    rule(f"stop {'acima' if sell else 'abaixo'} da zona + 0,3 ATR (ATR = tamanho médio das últimas 14 velas). Nunca menor que 1 ATR nem "
         "que 3x o spread. Se o preço passa da zona, quem estava defendendo ali desistiu: a ideia acabou.")

    sub("Passo 7 — Alvos: onde realizar")
    bullet(f"Alvo 1 em {fx(tp1)} (1:{row.get('rr1')}): {target_label(tp1)}.")
    bullet(f"Alvo 2 em {fx(tp2)} (1:{row.get('rr2')}): {target_label(tp2)}.")
    rule("alvo 1 = a primeira referência (liquidez ou topo/fundo anterior) que pague PELO MENOS 1:1,5 do risco; alvo 2 = a próxima que "
         "fique pelo menos 1,4x mais longe. Sem referência no caminho: 2x e 3x o risco. O preço costuma ir buscar os stops acumulados "
         "(liquidez) em topos/fundos iguais.")

    sub("Passo 8 — Checklist de confirmação (nota de 0 a 6)")
    if checklist:
        expl_c = ["Diário a favor", "H4 a favor", "Estrutura do tempo da entrada a favor", "Preço no lado certo da faixa (premium p/ vender, desconto p/ comprar)",
                  "Zona com 2 ou mais referências juntas", "RSI sem exagero contra (não vender com RSI abaixo de 35 / comprar acima de 65)"]
        for i, c in enumerate(checklist):
            bullet(f"{c.get('text')}" + (f"  —  item: {expl_c[i]}" if i < len(expl_c) else ""), bool(c.get("ok")))
        bullet(f"Nota: {sc} de 6.", (sc or 0) >= 4)
    elif sc is not None:
        bullet(f"Nota do sinal: {sc} de 6.")
    rule("cada item vale 1 ponto. O analista só indica um lado com nota 3 ou mais E pelo menos 1 ponto acima do outro lado; "
         "senão a recomendação é ESPERAR.")
    if snap.get("mtf"):
        bullet(f"Alinhamento M5 · M15 · H1 no momento: {snap['mtf']}.")

    sub("Passo 9 — Gestão de risco: quanto arriscar")
    if risk and row.get("lot") is not None:
        loss_lot = risk / row["lot"] if row["lot"] else 0
        bullet(f"Risco por entrada: {_usd(risk).replace('+', '')}"
               + (f" = {ms['per_pct']:g}% da conta (perfil {ms.get('profile_name', '')})" if ms.get("per_pct") else "") + ".")
        bullet(f"Lote = risco ÷ (distância do stop × valor por lote) → {_num(risk)} ÷ ({dist(entry, sl)} × ~US$ {_num(loss_lot / max(1, round(abs(entry - sl) / pt)), 2)} "
               f"por ponto por lote) ≈ {row['lot']:.2f} lote.")
    if ms:
        if ms.get("phase_name"):
            bullet(f"Conta: {ms.get('phase_name')} · US$ {_num(ms.get('size', 0), 0)} · perda máxima diária {ms.get('daily', '—')}% · total {ms.get('total', '—')}%"
                   + (f" · meta {ms['target']}%" if ms.get("target") else "") + ".")
        if ms.get("day_pnl") is not None:
            bullet(f"Situação do dia antes da entrada: {_usd(ms['day_pnl'])} no dia, {ms.get('today_trades', 0)} entrada(s), "
                   f"{ms.get('today_losses', 0)} stop(s); ainda cabiam {ms.get('fits', '—')} entrada(s) dentro do limite.")
    rule("risco fixo por operação (0,5% conservador · 0,75% moderado · 1% arrojado); no máximo 3 stops por dia e parada antes de 80% do "
         "limite diário da mesa. Meta do dia: a partir de 2R o lucro fica protegido (nunca devolver mais de 1R do pico).")

    # ================= 3. CONTEXTO
    if snap:
        section("3. Contexto do mercado no momento da entrada")
        items = [(f"Tendência {k}", str(bv), RED if bv == "BAIXA" else GREEN if bv == "ALTA" else None) for k, bv in bias.items()]
        if snap.get("region"):
            items.append(("Região do preço", str(snap["region"]).split(" (")[0], None))
        if snap.get("rsi") is not None:
            items.append(("RSI (14)", f"{snap['rsi']}", None))
        if atr is not None:
            items.append(("ATR (14)", f"{fx(atr)}", None))
        if snap.get("price") is not None:
            items.append(("Preço no clique", fx(snap["price"]), None))
        if snap.get("spread_points") is not None:
            items.append(("Spread", f"{snap['spread_points']} pts", None))
        kv_grid(items[:12])
        names = {"poc": "POC", "vah": "VAH", "val": "VAL", "pdh": "Máxima de ontem", "pdl": "Mínima de ontem"}
        lv_txt = " · ".join(f"{names[k]} {fx(lv[k])}" for k in names if lv.get(k) is not None)
        if lv_txt:
            bullet("Níveis de referência: " + lv_txt + ".")
        for x in liq[:6]:
            bullet(f"Liquidez {x['side']} em {fx(x['price'])} ({x['touches']} topos/fundos iguais).")
        if snap.get("narrative"):
            section("4. Leitura do analista (texto do momento)")
            for n in [x for x in snap["narrative"] if not str(x).startswith(("COMPRA:", "VENDA:"))][:8]:
                para(n); pdf.ln(0.6)

    # ================= 5. GRÁFICO
    if img:
        try:
            section("5. O gráfico no momento da entrada")
            ih = W * 0.56
            if pdf.get_y() + ih > pdf.h - 20:
                pdf.add_page()
            pdf.image(io.BytesIO(img), x=14, w=W)
            pdf.ln(2)
        except Exception:  # noqa: BLE001
            pass

    # ================= 6. COMO REMONTAR
    section("6. Como remontar esta análise na sua tela (MT5 ou TradingView)")
    steps = [
        "Coloque uma Média Móvel EXPONENCIAL de 50 períodos e olhe o Diário e o H4: preço acima e média subindo = alta; abaixo e caindo = baixa."
        + (f" Aqui: {tend}." if tend else ""),
        f"Abra o {tf}. Marque os últimos topos e fundos (vela mais alta/baixa que as 2 de cada lado) e veja se os rompimentos foram BOS ou CHoCH.",
        "Trace a faixa do menor fundo ao maior topo recentes e o meio dela: acima do meio = premium (vender), abaixo = desconto (comprar)."
        + (f" Faixa: {fx(rng.get('low'))} a {fx(rng.get('high'))}." if rng.get("high") is not None else ""),
        "Coloque o Volume Profile (Visible Range / Fixed Range nas últimas ~150 velas, área de valor 70%) e marque POC, VAH e VAL."
        + (f" No momento: POC {fx(lv.get('poc'))}, VAH {fx(lv.get('vah'))}, VAL {fx(lv.get('val'))}." if lv.get("poc") else ""),
        "Marque os FVGs ainda abertos (vazio entre a vela 1 e a vela 3 de um movimento forte) e os topos/fundos iguais (liquidez).",
        f"Desenhe a zona de {lado_min} onde as referências se juntam" + (f": {fx(zone['bottom'])} a {fx(zone['top'])} ({zl})." if zone else "."),
        f"Use a ferramenta de posição ({'Short' if sell else 'Long'} Position): entrada {fx(p_entry or entry)}, stop {fx(sl)}, alvos {fx(tp1)} e {fx(tp2)}.",
        "Calcule o lote pelo risco em dinheiro (calculadora de posição ou a própria ferramenta de posição) — nunca pelo 'achismo'.",
    ]
    for i, s_ in enumerate(steps, 1):
        bullet(s_, None, f"{i}.")

    # ================= 7. INVALIDAÇÃO
    section("7. O que invalidaria (cancelaria) a operação")
    for s_ in [f"Preço fechar {'acima' if sell else 'abaixo'} do stop ({fx(sl)}): quem defendia a zona desistiu.",
               f"Antes da entrada: o H4 virar para {'ALTA' if sell else 'BAIXA'} ou aparecer um BOS contra no {tf}.",
               "Notícia forte no horário (spread abre e o preço fica imprevisível): não entrar ou cancelar a pendente.",
               "O preço já ter andado mais de 35% do stop sem você: não perseguir.",
               "Limite do dia atingido (3 stops ou 80% da perda diária da mesa): parar de operar."]:
        bullet(s_)

    # ================= 8. RESULTADO
    section("8. Resultado e revisão")
    if row.get("status") == "FECHADA":
        r = row.get("r") or 0
        col = GREEN if r > 0.05 else RED if r < -0.05 else GREY
        dur = ""
        if row.get("closed_at") and row.get("opened_at"):
            m = int((row["closed_at"] - row["opened_at"]) // 60)
            dur = f"{m // 60}h{m % 60:02d}" if m >= 60 else f"{m} min"
        kv_grid([("Resultado", RES.get(row.get("result"), row.get("result") or "—"), col), ("Saída", fx(row.get("exit_price")), None),
                 ("Em R", f"{'+' if r > 0 else ''}{r:.2f}R", col), ("Em US$", _usd(r * risk) if risk else "—", col),
                 ("Duração", dur or "—", None)])
        if row.get("result") == "STOP":
            para("Revisão: o stop é parte do método — a perda ficou limitada ao risco planejado (1R). Uma operação perdida com o plano "
                 "seguido é uma operação CERTA; o resultado vem da soma de muitas operações com alvo maior que o stop.", 9.2)
        elif r > 0:
            para("Revisão: o preço respeitou a zona e foi buscar a referência do alvo, como o plano previa.", 9.2)
    else:
        para("Operação ainda em andamento quando este PDF foi gerado" + (" (alvo 1 já atingido)." if row.get("status") == "ALVO1" else "."))

    # ================= 9. PERGUNTAS DA MESA
    section("9. Perguntas que a mesa pode fazer (e como responder)")
    qa = [
        ("Qual é o seu setup / estratégia?",
         f"Opero a favor da tendência do Diário e do H4, esperando o preço voltar numa zona de {'oferta' if sell else 'demanda'} "
         f"(FVG, topo/fundo anterior e Volume Profile) na região de {'premium' if sell else 'desconto'}, com stop técnico e alvo na liquidez."),
        ("Por que entrou nesse preço?",
         f"Porque era a borda da zona de {lado_min}" + (f" ({zl})" if zl else "") + ", onde várias referências se juntavam."),
        ("Por que o stop ali?", f"Logo {'acima' if sell else 'abaixo'} da zona com uma folga de volatilidade (0,3 ATR, mínimo 1 ATR). "
                                "Se o preço passa dali, a zona falhou e a ideia acabou."),
        ("Por que esse alvo?", f"Alvo 1 na primeira referência que paga pelo menos 1:1,5 ({target_label(tp1).split(' (')[0]}); "
                               f"alvo 2 na próxima ({target_label(tp2).split(' (')[0]})."),
        ("Quanto arriscou e como calculou o lote?",
         (f"{_usd(risk).replace('+', '')}" + (f" ({ms['per_pct']:g}% da conta)" if ms.get("per_pct") else "") + "; o lote foi calculado para "
          "que o stop custe exatamente esse valor.") if risk else "Risco fixo por operação; o lote é calculado para o stop custar esse valor."),
        ("Como você controla o risco do dia?", "No máximo 3 stops por dia e paro antes de 80% do limite diário da mesa. Bateu a meta do dia "
                                               "(2R), protejo o lucro e só arrisco o que veio a mais."),
        ("Usa robô / EA?", "A análise é feita com uma ferramenta de apoio que marca zonas e calcula o lote, mas a decisão de entrar, o "
                           "acompanhamento e a gestão são meus."),
    ]
    for q, a in qa:
        if pdf.get_y() > pdf.h - 30:
            pdf.add_page()
        para(q, 9.6, "B", BLUE); para(a, 9.3); pdf.ln(1)

    # ================= 10. GLOSSÁRIO
    section("10. Glossário rápido")
    for k_, v_ in [("FVG (Fair Value Gap)", "vazio deixado por 3 velas de movimento forte; o preço costuma voltar e reagir nele."),
                   ("BOS", "quebra de estrutura a favor da tendência (confirma o movimento)."),
                   ("CHoCH", "mudança de caráter: o primeiro rompimento contra a tendência (sinal de virada)."),
                   ("POC / VAH / VAL", "preço de maior volume / topo / fundo da área onde aconteceram 70% dos negócios (Volume Profile)."),
                   ("Premium / Desconto", "metade de cima (cara) / metade de baixo (barata) da faixa atual de preço."),
                   ("Liquidez", "topos ou fundos iguais onde se acumulam stops; o preço costuma ir buscá-los."),
                   ("ATR", "tamanho médio das velas (volatilidade). Usado para a folga do stop."),
                   ("RSI", "índice de força (0 a 100). Acima de 65 = esticado para cima; abaixo de 35 = esticado para baixo."),
                   ("R / 1:2", "R = o valor do risco. 1:2 = o alvo paga 2 vezes o que o stop custa."),
                   ("Spread", "diferença entre o preço de compra e o de venda. Venda sai pelo preço de compra (ASK).")]:
        bullet(v_, None, k_ + ":")

    pdf.ln(2)
    F("", 8); pdf.set_text_color(*GREY)
    pdf.multi_cell(0, 4, T(f"Gerado em {datetime.now(tracker.BRT).strftime('%d/%m/%Y %H:%M')} (Brasília)."
                           + ("" if snap else " Entrada registrada antes da foto da análise existir: os números do momento (tendência, zona, "
                                              "níveis) não foram guardados; as regras acima valem igual.")),
                   new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())
