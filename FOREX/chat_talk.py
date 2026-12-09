"""Conversa do dia a dia com o seu analista (local, sem IA paga).

Antes de virar análise, o chat passa por aqui: saudação, parabéns, agradecimento, placar do dia,
desabafo depois de um stop, quem é você, que horas são, despedida… Se não for conversa, devolve None
e o chat_engine segue com a análise do par.
"""

from __future__ import annotations

import random
import re
from datetime import datetime, timedelta, timezone

BRT = timezone(timedelta(hours=-3))

# se aparecer qualquer uma destas, é pergunta de mercado → deixa para o analista
TRADING = ("compr", "vend", "lote", "analis", "tendencia", "nive", "fvg", "alvo", "noticia", "melhores", "quais pares",
           "qual par", "spread", "risco", "liquidez", "suporte", "resistencia", "entrada", "onde ", "grafico", "veredito",
           "zona", "poc", "estrutura", "short", "long", "subir", "cair", "operar", "scanner")


def _has(t: str, *pats: str) -> bool:
    return any(re.search(rf"\b{p}", t) for p in pats)


def _pick(*opts: str) -> str:
    return random.choice(opts)


def _fmt(v, d) -> str:
    return f"{v:.{int(d or 5)}f}"


def _today() -> dict:
    import tracker
    d = datetime.now(BRT).strftime("%Y-%m-%d")
    return tracker.history(d, d, None, None, None, None, "manual")


def _when(ts) -> str:
    return datetime.fromtimestamp(ts, BRT).strftime("%H:%M") if ts else "—"


def _trade_line(r: dict) -> str:
    side = "▲ compra" if r["side"] == "COMPRA" else "▼ venda"
    res = {"ALVO2": "bateu o **alvo 2** ✅", "ALVO1": "bateu o **alvo 1** ✅", "STOP": "tomou **stop** ❌",
           "EXPIRADA": "expirou sem resolver"}.get(r["result"], "ainda **em andamento** ⏳")
    rr = f" ({r['r']:+.2f}R)" if r.get("r") is not None and r["status"] == "FECHADA" else ""
    return f"• **{r['symbol']} {r['tf']}** {side} às {_when(r['opened_at'])}, entrada {_fmt(r['entry'], r['digits'])} — {res}{rr}"


def _scoreboard(intro: str) -> str:
    h = _today()
    s, rows = h["stats"], h["rows"]
    if not rows:
        return intro + "Hoje você ainda não registrou nenhuma entrada. Quando entrar, clica em **✅ PEGUEI** que eu passo a acompanhar."
    lines = [intro + f"Hoje: **{s['entries']} entrada(s)** · **{s['wins']} win** · **{s['losses']} loss**"
             + (f" · {s['open']} aberta(s)" if s["open"] else "") + f" · saldo **{s['r_total']:+.2f}R**."]
    lines += [_trade_line(r) for r in rows[:6]]
    return "\n".join(lines)


def _why_positive(t: str, wl) -> str:
    """Explica com números por que dá para ter mais loss que win e ainda ficar positivo."""
    w = l_ = r = None
    sym = None
    try:
        import learning
        P = learning.ranking()["pairs"]
        if wl:
            w, l_ = int(wl.group(1)), int(wl.group(2))
            hit = next((x for x in P if x["win"] == w and x["loss"] == l_), None)
        else:
            hit = next((x for x in P if x["symbol"].lower() in t), None) or (max(P, key=lambda x: x["loss"] - x["win"]) if P else None)
        if hit:
            w, l_, r, sym = hit["win"], hit["loss"], hit["r"], hit["symbol"]
    except Exception:  # noqa: BLE001
        pass
    lines = ["Boa pergunta, chefe! O segredo é que **o ganho de cada acerto é maior que a perda de cada erro.** 👇"]
    if w and l_ is not None and r is not None:
        won = r + l_                       # cada stop custa 1R → os acertos pagaram os stops + o saldo
        lines += [f"**{sym}: {w}W / {l_}L, saldo {r:+.2f}R**",
                  f"• Cada stop custa **1R** (o risco combinado). {l_} stops = **−{l_}R**.",
                  f"• Os {w} acertos somaram **+{won:.2f}R**, ou seja, cada acerto pagou em média **{won / w:.2f}R**.",
                  f"• Conta: +{won:.2f}R − {l_}R = **{r:+.2f}R**.",
                  f"• Acerto de {w / (w + l_) * 100:.0f}%. Com alvo de ~{won / w:.1f}x o stop, o empate seria acertar só "
                  f"{100 / (1 + won / w):.0f}%. Acima disso, fica no lucro."]
    elif w and l_ is not None:
        lines += [f"Com {w}W/{l_}L: cada stop custa 1R, então os {l_} stops custam {l_}R. Se cada acerto paga 3R, "
                  f"os {w} acertos dão {3 * w}R → saldo **{3 * w - l_:+d}R**."]
    lines += ["",
              "**Por isso:** o analista coloca o alvo **2 a 3 vezes** mais longe que o stop (1:2, 1:3).",
              "• Com 1:2, empata acertando **33%**. Com 1:3, empata acertando só **25%**.",
              "• Exemplo com 10 entradas a 1:3: 3 acertos (+9R) e 7 stops (−7R) = **+2R**, mesmo errando 70%.",
              "",
              "⚠️ Por isso olhe o **R por entrada**, não só o acerto. E a regra é **nunca mover o stop para longe** "
              "nem tirar o alvo antes: é isso que mantém a conta positiva."]
    return "\n".join(lines)


def talk(t: str, has_symbol: bool) -> str | None:
    """t = mensagem normalizada (minúscula, sem acento). Devolve a resposta ou None se for assunto de mercado."""
    trading = has_symbol or any(k in t for k in TRADING)
    now = datetime.now(BRT)

    # "como temos 15W/33L e estamos positivos?" → explica acerto x R (vale mesmo com palavras de mercado)
    wl = re.search(r"(\d+)\s*w(?:in)?s?\s*[/x,e ]\s*(\d+)\s*l", t)
    if wl or _has(t, "positiv", "mais (loss|stop|perda)", "acerta(ndo)? (pouco|menos)", "assertividade", "taxa de acerto",
                  "como (que )?(da|deu|ta|esta|estamos|fica) (no )?(lucro|positiv|verde)"):
        return _why_positive(t, wl)

    # placar / resultado do dia (vale mesmo com palavras de mercado)
    if _has(t, "placar", "resultado", "como (foi|fomos|estou|to|tamo|estamos)", "quantos? (win|loss|gain|green|red)",
            "historico", "meu dia", "nosso dia", "pegamos", "peguei", "ganhamos", "ganhei", "lucro", "green"):
        h = _today()
        best = next((r for r in h["rows"] if r["result"] in ("ALVO2", "ALVO1")), None)
        if best and _has(t, "pegamos", "peguei", "ganhamos", "ganhei", "sensacional", "top", "show", "boa", "green", "lucro"):
            intro = _pick("Pegamos sim, chefe! 🔥 ", "Que operação, hein! 🚀 ", "Essa foi de livro! 💚 ")
            intro += (f"A {('compra' if best['side'] == 'COMPRA' else 'venda')} no **{best['symbol']}** entrou em "
                      f"{_fmt(best['entry'], best['digits'])} e foi até o {'alvo 2' if best['result'] == 'ALVO2' else 'alvo 1'}"
                      f" — **{best['r']:+.2f}R**. Paciência na zona e disciplina no stop: é isso que paga.\n")
            return _scoreboard(intro)
        return _scoreboard("")

    # ranking do dia: quem está respeitando o operacional
    if _has(t, "respeit", "ranking", "evitar", r"quais? pares? .*hoje", r"qual par .*hoje"):
        import learning
        P = learning.ranking()["pairs"]
        ok = [x for x in P if x["status"] == "RESPEITANDO"][:5]
        bad = [x for x in P if x["status"] == "EVITAR"][:5]
        lines = ["**Ranking de hoje** (pelo saldo das minhas marcações, stop x alvo):"]
        lines += ["✅ **Respeitando:** " + (", ".join(f"{x['symbol']} ({x['r']:+.2f}R)" for x in ok) or "nenhum ainda")]
        lines += ["⛔ **Evitar hoje:** " + (", ".join(f"{x['symbol']} ({x['r']:+.2f}R)" for x in bad) or "nenhum dando stop seguido")]
        lines.append("_É o comportamento de hoje, não garantia. Prefira os que estão respeitando e cuidado com os de evitar._")
        return "\n".join(lines)

    # o que o agente aprendeu (memória)
    if _has(t, "aprendeu", "memoria", "evolu", "licoes", "o que (voce|vc) sabe"):
        import learning
        L = learning.lessons()
        if not L["total"]:
            return "Ainda estou juntando histórico. A cada dia eu guardo o resultado das minhas marcações e fico mais esperto. 🧠"
        f = lambda xs: ", ".join(f"{x['key']} ({x['exp']:+.2f}R, {x['n']})" for x in xs)
        lines = [f"🧠 **O que aprendi com {L['total']} entradas dos últimos {L['days']} dias:**"]
        if L["by_pair"]: lines.append(f"• Melhores pares: {f(L['by_pair'][:3])} · piores: {f(L['by_pair'][-2:])}")
        if L["by_zone"]: lines.append(f"• Zonas que mais rendem: {f(L['by_zone'][:3])}")
        if L["by_hour"]: lines.append(f"• Melhores horários: {f(L['by_hour'][:3])}")
        lines.append("_R = quanto cada entrada rende em média, em múltiplos do risco. Cada dia novo entra na conta._")
        return "\n".join(lines)

    # parabéns / elogio
    if _has(t, "parabens", "sensacional", "brabo", "monstro", "mito", "fera", "show de bola", "mandou bem", "arrasou", "top demais"):
        h = _today()
        extra = (f" Hoje estamos com {h['stats']['wins']} win e {h['stats']['losses']} loss." if h["rows"] else "")
        return _pick("Valeu, chefe! 🙌 Mas o mérito é seu: eu só marco a zona, quem tem a paciência de esperar e apertar o botão é você.",
                     "Obrigado! 💚 Trabalho em equipe: eu leio o gráfico, você executa com disciplina.",
                     "Tamo junto! 🚀 Agora o segredo é não devolver: proteger o lucro do dia vale mais que a próxima entrada.") + extra

    # agradecimento
    if _has(t, "obrigad", "valeu", "vlw", "tmj", "tamo junto", "agradeco"):
        return _pick("Tamo junto, chefe! Qualquer coisa é só chamar. 🤝", "Por nada! Fico aqui de olho no gráfico. 👀",
                     "É nóis! Se quiser, pergunta \"quais pares estão bons?\" que eu varro o mercado.")

    # desabafo depois de um stop / tilt
    if _has(t, "tomei (stop|loss)", "perdi", "triste", "chatead", "frustrad", "raiva", "puto", "estressad", "nervos",
            "recuperar", "dobrar a mao", "quebrei", r"red\b"):
        return _pick(
            "Calma, chefe. Stop faz parte: ele é o custo do negócio, não um erro. O que quebra conta é tentar **recuperar na raiva**. "
            "Respira, sai do gráfico 15 minutos e só volta numa zona com 4/6 confluências ou mais.",
            "Acontece com todo trader profissional. Se o stop foi no lugar certo, a operação foi **bem feita** mesmo perdendo. "
            "Regra de ouro: depois de 2 stops seguidos, encerra o dia. Amanhã tem mercado.",
            "Respira. 🧘 Não dobra a mão para recuperar — o mesmo risco de sempre (1%). "
            "Uma entrada boa recupera; três entradas com raiva afundam.")

    # tudo bem?
    if _has(t, "tudo (bem|certo|joia|tranquilo)", "td (bem|certo)", "como (voce|vc) (esta|ta)", "como vai", "beleza\\?", "blz\\?"):
        return _pick("Tudo certo por aqui, chefe! Lendo o MetaTrader ao vivo. E aí, vamos caçar uma entrada boa?",
                     "Tô ótimo, de olho no gráfico 24h. 😎 E você, como tá o dia?",
                     "Tudo em ordem! Mercado andando, e eu marcando as zonas. Quer que eu veja algum par?")

    # quem é você
    if _has(t, "quem (e|eh) (voce|vc)", "seu nome", "(voce|vc) e (uma )?(ia|robo|humano|pessoa)", "o que (e|eh) (voce|vc)"):
        return ("Sou o **seu analista** 🤖📈. Rodo aqui no seu PC, leio as velas do seu MetaTrader em tempo real e marco "
                "zonas, entrada, stop, alvos e lote. Não sou uma IA paga nem mando ordens: só analiso. "
                "Falo bem de mercado; de outros assuntos eu converso, mas sou meio limitado. 😅")

    # piada
    if _has(t, "piada", "me faz rir", "conta uma"):
        return _pick("Sabe por que o trader levou escada para o pregão? Porque ouviu que o mercado ia **subir**. 🪜😂",
                     "Trader iniciante: \"vou só olhar o gráfico 5 minutinhos\". Seis horas e 40 entradas depois… 😅",
                     "O stop é igual ao cinto de segurança: chato, mas quem tira descobre do pior jeito. 😂")

    # horas / sessão
    if _has(t, "que horas", "horas sao", "qual (a )?sessao", "mercado (esta|ta) aberto"):
        h = now.hour
        ses = ("sessão asiática (Tóquio/Sydney) — bom para pares com iene, AUD e NZD" if h >= 19 or h < 4 else
               "sessão de Londres — EUR, GBP e ouro se movem bem" if h < 9 else
               "Londres + Nova York juntas — o horário mais forte do dia" if h < 13 else
               "sessão de Nova York — índices, ouro e USD")
        return f"Agora são **{now:%H:%M}** (Brasília). Estamos na {ses}."

    # despedida
    if _has(t, "tchau", "falou", "fui", "ate (mais|amanha|logo|depois)", "vou (dormir|sair|descansar)", "bom descanso"):
        h = _today()
        tail = f" Hoje fechamos com {h['stats']['wins']} win e {h['stats']['losses']} loss ({h['stats']['r_total']:+.2f}R)." if h["rows"] else ""
        return _pick("Falou, chefe! Bom descanso. 👋", "Até mais! Vou continuar de olho por aqui. 👀",
                     "Valeu pelo dia! Descansa que amanhã tem mais. 💤") + tail

    # saudação pura
    if not trading and _has(t, "oi\\b", "ola\\b", "bom dia", "boa tarde", "boa noite", "e ai\\b", "eai\\b", "salve\\b", "fala\\b", "opa\\b"):
        p = "Bom dia" if 5 <= now.hour < 12 else "Boa tarde" if now.hour < 18 else "Boa noite"
        return _pick(f"{p}, chefe! 👋 Tô de olho no mercado. Quer que eu analise algum par ou veja os melhores agora?",
                     f"Fala, chefe! {p}! Pronto para trabalhar. Pergunta \"onde compro?\" ou \"quais pares estão bons?\".",
                     f"{p}! 😎 Mercado aberto e eu marcando as zonas. Bora?")

    # sim / não / ok soltos
    if not trading and re.fullmatch(r"\s*(sim|s|ok|blz|beleza|certo|entendi|show|massa|top|bora|vamos|nao|n)[\s!.?]*", t):
        return _pick("Fechou! 👍 Me diz o par ou pergunta \"quais pares estão bons?\".", "Beleza! Tô por aqui. 👀",
                     "Combinado! Quando quiser, é só perguntar.")

    if trading:
        return None
    return None  # deixa o chat_engine decidir (ele responde sem despejar análise)
