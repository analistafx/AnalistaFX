import os
from dotenv import load_dotenv

load_dotenv()

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5-5")
MODE = os.getenv("MODE", "COPILOT")  # COPILOT | AUTO

# Ajuste o valor da direita exatamente para o nome que aparece no seu MT5!
SYMBOL_MAP = {
    "XAUUSD": "XAUUSD",
    "EURUSD": "EURUSD",
    "NAS100": "NAS100",  # na FivePercentOnline o nome é NAS100 (USTEC não existe)
    "US30": "US30",      # mude para DJ30 se sua corretora usar DJ30
}

ASSET_RULES = {
    "XAUUSD": {
        "corr_group": "USD_ANTI",
        "max_spread_points": 65,     # $0.65
        "sessions_brt": [(4, 17), (20, 23)],
        "decimals": 2,
    },
    "EURUSD": {
        "corr_group": "USD_ANTI",
        "max_spread_points": 12,     # 1.2 pips
        "sessions_brt": [(4, 13)],
        "decimals": 5,
    },
    "NAS100": {
        "corr_group": "US_INDEX",
        "max_spread_points": 250,
        "sessions_brt": [(10, 17)],  # Foco na sessão de Nova York
        "decimals": 2,
    },
    "US30": {
        "corr_group": "US_INDEX",
        "max_spread_points": 350,
        "sessions_brt": [(10, 17)],  # Foco na sessão de Nova York
        "decimals": 2,
    },
}

RISK_CONFIG = {
    "risk_per_trade_pct": 0.004,     # 0.4% por trade ($40 numa conta $10K)
    "daily_loss_limit_pct": 0.015,   # -1.5% trava pessoal no dia (-$150)
    "daily_profit_target_pct": 0.015,# +1.5% aviso para encerrar o dia
    "max_consecutive_losses": 2,     # 2 stops seguidos = trava 12h
    "max_open_trades_total": 2,
    "max_open_per_symbol": 1,        # PROIBIDO metralhar várias ordens juntas
    "min_rr": 1.35,                  # Risco/Retorno mínimo 1:1.35
    "news_blackout_minutes": 5,      # Janela proibida de notícias HIGH (regra de mesa)
    "rollover_block_brt": ("18:50", "20:20"),
}
