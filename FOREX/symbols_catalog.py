"""Catálogo de ativos montado a partir da lista REAL do MetaTrader 5 (cada corretora tem os seus nomes).

Separa por categoria (Forex, Metais, Índices, Cripto, Energia/Commodities, Ações) e monta as listas
"Noite (Ásia)" e "Dia (Londres/NY)" só com o que existe na corretora. Também resolve apelidos:
"nasdaq" vira NAS100 numa corretora e US100.cash em outra.
"""

from __future__ import annotations

import time

import mt5_connector as conn

# nome "genérico" → nomes possíveis em corretoras diferentes (o primeiro que existir é usado)
CANDIDATES = {
    "NAS100": ["NAS100", "US100.cash", "USTEC", "NDX100", "US100"],
    "US30": ["US30", "US30.cash", "DJ30", "DOW30"],
    "SP500": ["SP500", "US500.cash", "US500", "SPX500"],
    "DAX40": ["DAX40", "GER40.cash", "GER40", "DE40"],
    "UK100": ["UK100", "UK100.cash", "FTSE100"],
    "JP225": ["JPN225", "JP225.cash", "JP225", "NIKKEI"],
    "USOIL": ["XTIUSD", "USOIL.cash", "USOIL", "WTI"],
    "UKOIL": ["XBRUSD", "UKOIL.cash", "UKOIL", "BRENT"],
    "DXY": ["DXY.cash", "DXY", "USDX"],
}
NIGHT_BASE = ["USDJPY", "AUDUSD", "NZDUSD", "AUDJPY", "NZDJPY", "EURJPY", "GBPJPY", "CADJPY", "CHFJPY", "AUDNZD",
              "AUDCAD", "AUDCHF", "NZDCAD", "EURAUD", "GBPAUD", "XAUUSD", "JP225", "BTCUSD"]
DAY_BASE = ["EURUSD", "GBPUSD", "USDCAD", "USDCHF", "EURGBP", "EURJPY", "GBPJPY", "EURCHF", "GBPCHF", "EURCAD",
            "XAUUSD", "XAGUSD", "NAS100", "US30", "SP500", "DAX40", "UK100", "USOIL", "DXY"]
ORDER = ["Forex", "Metais", "Índices", "Cripto", "Energia e commodities", "Ações", "Outros"]
_CACHE = {"at": 0.0, "data": None}


def category(name: str, path: str) -> str:
    p, n = path.lower(), name.upper()
    if "oil" in n.lower() or "gas" in n.lower() or n.startswith(("XTI", "XBR", "XNG")) or "commodit" in p or "agric" in p or "energ" in p:
        return "Energia e commodities"
    if "metal" in p or n.startswith(("XAU", "XAG", "XPT", "XPD", "XCU")):
        return "Metais"
    if "crypto" in p or "cripto" in p:
        return "Cripto"
    if "forex" in p or "exotic" in p or "fx" in p.split("\\")[0]:
        return "Forex"
    if "cash" in p or "indic" in p or "index" in p or n.endswith(".cash") or n in ("NAS100", "US30", "SP500", "DAX40", "UK100", "JPN225"):
        return "Índices"
    if "equit" in p or "stock" in p or "share" in p or "acoes" in p:
        return "Ações"
    if len(n) == 6 and n.isalpha():
        return "Forex"
    return "Outros"


def resolve(name: str, known: set[str]) -> str | None:
    """Nome genérico ou da corretora → nome que existe neste MT5."""
    n = name.upper()
    if n in known:
        return n
    for generic, options in CANDIDATES.items():
        if n == generic or n in (o.upper() for o in options):
            return next((o for o in options if o in known), None)
    return None


def catalog(max_age: float = 300) -> dict:
    if _CACHE["data"] and time.time() - _CACHE["at"] < max_age:
        return _CACHE["data"]
    syms = conn.list_symbols()
    known = {s["name"] for s in syms}
    groups: dict[str, list[str]] = {k: [] for k in ORDER}
    for s in syms:
        groups[category(s["name"], s.get("path") or "")].append(s["name"])
    for k in groups:
        groups[k].sort()
    night = list(dict.fromkeys(r for r in (resolve(x, known) for x in NIGHT_BASE) if r))
    day = list(dict.fromkeys(r for r in (resolve(x, known) for x in DAY_BASE) if r))
    data = {
        "tabs": [{"key": "night", "name": "Noite (Ásia)", "icon": "🌙", "from": 19, "to": 6, "syms": night},
                 {"key": "day", "name": "Dia (Londres/NY)", "icon": "☀️", "from": 5, "to": 19, "syms": day}]
        + [{"key": k, "name": k, "icon": {"Forex": "💱", "Metais": "🥇", "Índices": "📈", "Cripto": "🪙",
                                           "Energia e commodities": "🛢️", "Ações": "🏢", "Outros": "•"}[k], "syms": v}
           for k, v in groups.items() if v]
        + [{"key": "all", "name": "Todos", "icon": "✦", "syms": sorted(known)}],
        "total": len(known),
    }
    _CACHE.update(at=time.time(), data=data)
    return data
