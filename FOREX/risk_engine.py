from datetime import datetime
from zoneinfo import ZoneInfo
from config import RISK_CONFIG, ASSET_RULES

BRT = ZoneInfo("America/Sao_Paulo")

def validate_and_size(asset_key: str, plan: dict, account: dict, specs: dict, macro: dict, stats_today: dict):
    rules = ASSET_RULES[asset_key]
    now = datetime.now(BRT)
    hhmm = now.strftime("%H:%M")

    # 1. Bloqueio de Rollover
    start_ro, end_ro = RISK_CONFIG["rollover_block_brt"]
    if start_ro <= hhmm <= end_ro:
        return False, 0.0, f"Bloqueado no horário de Rollover ({start_ro}–{end_ro} BRT)."

    # 2. Bloqueio de Sessão do Ativo
    if not any(s <= now.hour < e for s, e in rules["sessions_brt"]):
        return False, 0.0, f"{asset_key} fora da janela de liquidez institucional ({rules['sessions_brt']})."

    # 3. Bloqueio de Notícia
    if macro["is_blackout"]:
        return False, 0.0, macro["blackout_reason"]

    # 4. Bloqueio de Spread
    if specs["spread_points"] > rules["max_spread_points"]:
        return False, 0.0, f"Spread alto ({specs['spread_points']} pts > máx {rules['max_spread_points']})."

    # 5. Stop Diário Pessoal e Anti-Revenge
    daily_limit = -(account["balance"] * RISK_CONFIG["daily_loss_limit_pct"])
    if stats_today["pnl_today"] <= daily_limit:
        return False, 0.0, f"Stop diário pessoal atingido ({stats_today['pnl_today']:.2f}). Volte amanhã!"
    if stats_today["consecutive_losses"] >= RISK_CONFIG["max_consecutive_losses"]:
        return False, 0.0, "2 stops seguidos hoje: trava anti-revenge ativada!"

    # 6. Limite de posições e correlação
    open_pos = account["open_positions"]
    if len(open_pos) >= RISK_CONFIG["max_open_trades_total"]:
        return False, 0.0, "Máximo de posições simultâneas atingido."
    if any(p["symbol"] == specs["symbol"] for p in open_pos):
        return False, 0.0, f"Já existe 1 posição aberta em {specs['symbol']} (proibido preço médio)."

    # 7. Validação de SL/TP e Risco/Retorno
    entry = specs["ask"] if plan["action"] == "BUY" else specs["bid"]
    sl, tp = float(plan["sl"]), float(plan["tp1"])
    stop_dist = abs(entry - sl)
    tp_dist = abs(tp - entry)
    if stop_dist <= 0 or (tp_dist / stop_dist) < RISK_CONFIG["min_rr"]:
        return False, 0.0, f"Risco/Retorno insuficiente (mínimo 1:{RISK_CONFIG['min_rr']})."

    # 8. Cálculo EXATO do lote pelo risco fixo em dólares
    risk_usd = account["balance"] * RISK_CONFIG["risk_per_trade_pct"]
    ticks_in_stop = stop_dist / specs["tick_size"]
    loss_per_lot = ticks_in_stop * specs["tick_value"]
    if loss_per_lot <= 0:
        return False, 0.0, "Erro ao calcular valor do tick no MT5."

    raw_lot = risk_usd / loss_per_lot
    step = specs["vol_step"]
    lot = max(specs["vol_min"], min(specs["vol_max"], round((raw_lot // step) * step, 2)))
    real_risk = round(lot * loss_per_lot, 2)

    return True, lot, f"Aprovado pelo Escudo: {lot} lote | Risco máx: -${real_risk}"
