import numpy as np
import pandas as pd

def calc_rsi(series: pd.Series, period: int = 14) -> float:
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, np.nan)
    rsi = 100 - (100 / (1 + rs))
    return round(float(rsi.iloc[-1]), 2) if not np.isnan(rsi.iloc[-1]) else 50.0

def calc_atr(df: pd.DataFrame, period: int = 14) -> float:
    hl = df["high"] - df["low"]
    hc = (df["high"] - df["close"].shift()).abs()
    lc = (df["low"] - df["close"].shift()).abs()
    tr = pd.concat([hl, hc, lc], axis=1).max(axis=1)
    return float(tr.rolling(period).mean().iloc[-1])

def calc_volume_profile(df: pd.DataFrame, bins: int = 30):
    sub = df.tail(60)
    lo, hi = sub["low"].min(), sub["high"].max()
    edges = np.linspace(lo, hi, bins + 1)
    hist = np.zeros(bins)
    for _, row in sub.iterrows():
        mid = (row["high"] + row["low"] + row["close"]) / 3
        idx = min(bins - 1, max(0, int((mid - lo) / (hi - lo + 1e-9) * bins)))
        hist[idx] += row["tick_volume"]
    poc_idx = int(np.argmax(hist))
    poc = round(float((edges[poc_idx] + edges[poc_idx + 1]) / 2), 5)
    total = hist.sum() or 1
    lvn_zones = [
        [round(float(edges[i]), 5), round(float(edges[i + 1]), 5)]
        for i in range(bins)
        if hist[i] < (total / bins) * 0.35
    ]
    return {"poc": poc, "range_high": round(float(hi), 5), "range_low": round(float(lo), 5), "lvn_vacuums": lvn_zones[:4]}

def detect_fvgs(df: pd.DataFrame):
    bull_fvgs, bear_fvgs = [], []
    last_close = float(df["close"].iloc[-1])
    for i in range(2, len(df)):
        c1, c3 = df.iloc[i - 2], df.iloc[i]
        if c1["high"] < c3["low"] and last_close > c1["high"]:
            bull_fvgs.append({"bottom": round(float(c1["high"]), 5), "top": round(float(c3["low"]), 5)})
        if c1["low"] > c3["high"] and last_close < c1["low"]:
            bear_fvgs.append({"bottom": round(float(c3["high"]), 5), "top": round(float(c1["low"]), 5)})
    return {"bullish_fvg": bull_fvgs[-3:], "bearish_fvg": bear_fvgs[-3:]}

def detect_structure(df: pd.DataFrame):
    sub = df.tail(50).reset_index(drop=True)
    swing_highs, swing_lows = [], []
    for i in range(2, len(sub) - 2):
        if sub.loc[i, "high"] > sub.loc[i - 1, "high"] and sub.loc[i, "high"] > sub.loc[i + 1, "high"]:
            swing_highs.append(float(sub.loc[i, "high"]))
        if sub.loc[i, "low"] < sub.loc[i - 1, "low"] and sub.loc[i, "low"] < sub.loc[i + 1, "low"]:
            swing_lows.append(float(sub.loc[i, "low"]))
    close = float(sub["close"].iloc[-1])
    last_sh = swing_highs[-1] if swing_highs else float(sub["high"].max())
    last_sl = swing_lows[-1] if swing_lows else float(sub["low"].min())
    bias = "ALTA" if close > float(sub["close"].ewm(span=50).mean().iloc[-1]) else "BAIXA"
    return {
        "ema50_bias": bias,
        "recent_swing_high": round(last_sh, 5),
        "recent_swing_low": round(last_sl, 5),
        "bos_bullish": close > last_sh,
        "bos_bearish": close < last_sl,
    }

def build_market_packet(mt5_symbol: str, get_candles_fn):
    d1 = get_candles_fn(mt5_symbol, "D1", 30)
    h4 = get_candles_fn(mt5_symbol, "H4", 50)
    h1 = get_candles_fn(mt5_symbol, "H1", 80)
    m15 = get_candles_fn(mt5_symbol, "M15", 100)
    m5 = get_candles_fn(mt5_symbol, "M5", 40)

    rel_vol = float(m15["tick_volume"].iloc[-1] / (m15["tick_volume"].tail(20).mean() + 1e-9))
    last_20_m15 = [
        {
            "time": r["time_dt"].strftime("%d/%m %H:%M"),
            "o": round(float(r["open"]), 5),
            "h": round(float(r["high"]), 5),
            "l": round(float(r["low"]), 5),
            "c": round(float(r["close"]), 5),
            "v": int(r["tick_volume"]),
        }
        for _, r in m15.tail(20).iterrows()
    ]
    return {
        "d1": {"bias": detect_structure(d1)["ema50_bias"], "rsi": calc_rsi(d1["close"]), "pdh": float(d1["high"].iloc[-2]), "pdl": float(d1["low"].iloc[-2])},
        "h4": {"bias": detect_structure(h4)["ema50_bias"], "rsi": calc_rsi(h4["close"])},
        "h1": detect_structure(h1),
        "m15": {
            "structure": detect_structure(m15),
            "fvgs": detect_fvgs(m15),
            "volume_profile": calc_volume_profile(m15),
            "relative_volume": round(rel_vol, 2),
            "atr14": round(calc_atr(m15), 5),
            "last_20_candles": last_20_m15,
        },
        "m5_last_6": [
            {"t": r["time_dt"].strftime("%H:%M"), "o": float(r["open"]), "h": float(r["high"]), "l": float(r["low"]), "c": float(r["close"])}
            for _, r in m5.tail(6).iterrows()
        ],
    }
