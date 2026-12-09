import json
from anthropic import Anthropic
from config import ANTHROPIC_API_KEY, CLAUDE_MODEL

client = Anthropic(api_key=ANTHROPIC_API_KEY)

SYSTEM_PROMPT = """
Você é um Especialista Sênior em Análise Institucional e Fluxo de Ordens (Smart Money / Wyckoff / Volume Profile) operando como mesa proprietária.
Ativos permitidos: XAUUSD, EURUSD, NAS100, US30.

SUAS REGRAS INEGOCIÁVEIS:
1. Visão Top-Down: alinhe D1/H4 com a estrutura de M15/H1. Nunca invente entrada contra tendência forte sem CHoCH claro + captura de liquidez.
2. Só recomende BUY ou SELL se houver confluência real (Varredura de Liquidez / Weak High-Low + FVG ou POC do Volume Profile + confirmação de fechamento de candle + alinhamento macro/notícias).
3. Se o preço estiver no meio do range, esticado ou perto de notícia HIGH, responda obrigatoriamente "WAIT".
4. Seja 100% DIDÁTICO em português: explique o porquê da macro/notícias, o rastro das baleias (liquidez, FVG, POC) e onde está o ponto de invalidação.
5. Considere suas 'learned_rules' e 'performance_by_asset' para evoluir continuamente e não repetir erros.

Responda EXCLUSIVAMENTE em JSON válido com esta estrutura exata:
{
  "action": "BUY" | "SELL" | "WAIT",
  "confidence": 0-100,
  "setup_name": "nome curto do setup",
  "entry": numero,
  "sl": numero,
  "tp1": numero,
  "tp2": numero,
  "macro_summary": "explicação curta das notícias/macro de hoje",
  "technical_summary": "explicação didática de estrutura, FVG, POC e liquidez",
  "decision_reason": "por que entrar agora OU por que ficar de fora esperando"
}
"""

# Formato garantido pela API (structured outputs): a resposta SEMPRE vem como JSON válido neste molde.
PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "action": {"type": "string", "enum": ["BUY", "SELL", "WAIT"]},
        "confidence": {"type": "integer"},
        "setup_name": {"type": "string"},
        "entry": {"type": "number"},
        "sl": {"type": "number"},
        "tp1": {"type": "number"},
        "tp2": {"type": "number"},
        "macro_summary": {"type": "string"},
        "technical_summary": {"type": "string"},
        "decision_reason": {"type": "string"},
    },
    "required": ["action", "confidence", "setup_name", "entry", "sl", "tp1", "tp2",
                 "macro_summary", "technical_summary", "decision_reason"],
    "additionalProperties": False,
}

# Se o modelo principal recusar, a própria API refaz a pergunta num modelo reserva (fallbacks "default").
FALLBACK = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


def _wait_plan(reason: str) -> dict:
    return {"action": "WAIT", "confidence": 0, "setup_name": "-", "entry": 0, "sl": 0, "tp1": 0, "tp2": 0,
            "macro_summary": "-", "technical_summary": "-", "decision_reason": reason}


def analyze_asset(asset: str, market_packet: dict, specs: dict, account: dict, macro: dict, memory: dict) -> dict:
    payload = {
        "asset": asset,
        "live_price": {"bid": specs["bid"], "ask": specs["ask"], "spread_pts": specs["spread_points"]},
        "account": {"balance": account["balance"], "equity": account["equity"], "open_positions": account["open_positions"]},
        "market_structure": market_packet,
        "macro_and_news": macro,
        "agent_memory": memory,
    }
    # max_tokens alto: o Sonnet 5.5 pensa antes de responder e esse raciocínio conta no limite
    resp = client.beta.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": "Analise este pacote completo de mercado:\n" + json.dumps(payload, ensure_ascii=False)}],
        output_config={"format": {"type": "json_schema", "schema": PLAN_SCHEMA}},
        **FALLBACK,
    )
    if resp.stop_reason == "refusal":
        return _wait_plan("O Claude recusou esta análise (todos os modelos). Fique de fora.")
    if resp.stop_reason == "max_tokens":
        return _wait_plan("A análise foi cortada no limite de tamanho. Tente de novo.")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text)

def review_closed_trade(trade: dict) -> str:
    resp = client.beta.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=4000,
        system="Você é um mentor de mesa revisando um trade encerrado. Gere UMA regra objetiva curta (máx 180 caracteres) em português para o agente evoluir.",
        messages=[{"role": "user", "content": json.dumps(trade, ensure_ascii=False)}],
        output_config={"effort": "low"},
        **FALLBACK,
    )
    if resp.stop_reason == "refusal":
        return ""
    return "".join(b.text for b in resp.content if b.type == "text").strip()[:220]
