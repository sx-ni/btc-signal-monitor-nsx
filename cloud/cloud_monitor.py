"""
BTC 趋势策略监控 —— 云端兜底版（GitHub Actions 每5分钟跑）
方案C：4h定方向 + 1h 2/3指标共振入场 + 初始2倍ATR止损 + 浮盈1倍ATR后保本
"""
import json
import os
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

# ============ 配置 ============
SYMBOL = "BTCUSDT"
TREND_INTERVAL = "4h"
ENTRY_INTERVAL = "1h"
KLINE_LIMIT = 100
TREND_MA = 50
ENTRY_MA = 20
RSI_PERIOD = 14
RSI_OS = 35
RSI_OB = 65
ATR_PERIOD = 14
ATR_STOP_MULT = 2.0
BREAKEVEN_TRIGGER = 1.0     # 浮盈1倍ATR后保本
PULLBACK_TOL = 0.015
COOLDOWN_SEC = 3600          # 1小时冷却
BINANCE_BASE = "https://data-api.binance.vision"
SERVERCHAN_URL = "https://sctapi.ftqq.com"
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "")
STATE_FILE = "state.json"


def fetch(interval, limit=100):
    url = f"{BINANCE_BASE}/api/v3/klines?symbol={SYMBOL}&interval={interval}&limit={limit}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    return [{"ts": k[0], "o": float(k[1]), "h": float(k[2]),
             "l": float(k[3]), "c": float(k[4])} for k in data[:-1]]


def ema(vals, period):
    if len(vals) < period: return None
    k = 2 / (period + 1)
    e = sum(vals[:period]) / period
    for v in vals[period:]: e = v * k + e * (1 - k)
    return e


def sma(vals, period):
    if len(vals) < period: return None
    return sum(vals[-period:]) / period


def rsi_val(closes, idx, period=14):
    if idx < period + 1: return None
    g, l = [], []
    for i in range(idx - period + 1, idx + 1):
        d = closes[i] - closes[i - 1]
        g.append(max(d, 0)); l.append(max(-d, 0))
    ag = sum(g) / period; al = sum(l) / period
    if al == 0: return 100
    return 100 - 100 / (1 + ag / al)


def macd_hist(closes, idx):
    if idx < 40: return None, None
    difs = []
    for j in range(max(35, idx - 8), idx + 1):
        difs.append(ema(closes[:j + 1], 12) - ema(closes[:j + 1], 26))
    if len(difs) < 9: return None, None
    dea = sum(difs) / len(difs)
    h = (difs[-1] - dea) * 2
    dea_p = sum(difs[:-1]) / len(difs[:-1])
    h_p = (difs[-2] - dea_p) * 2
    return h, h_p


def atr_val(candles, idx, period=14):
    if idx < period + 1: return None
    trs = []
    for i in range(idx - period + 1, idx + 1):
        h, l, pc = candles[i]["h"], candles[i]["l"], candles[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    return sum(trs) / len(trs)


def trend_dir(h4_candles):
    closes = [c["c"] for c in h4_candles]
    if len(closes) < TREND_MA + 5: return None
    e = ema(closes, TREND_MA)
    p = closes[-1]
    if p > e * 1.002: return "LONG"
    if p < e * 0.998: return "SHORT"
    return "NEUTRAL"


def push(title, desp):
    if not SERVERCHAN_KEY:
        print("未配置 SERVERCHAN_KEY")
        return
    url = f"{SERVERCHAN_URL}/{SERVERCHAN_KEY}.send"
    data = urllib.parse.urlencode({"title": title, "desp": desp}).encode()
    req = urllib.request.Request(url, data=data)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            print("推送结果:", json.loads(r.read()))
    except Exception as e:
        print("推送失败:", e)


def main():
    now = time.time()
    state = {"LONG": 0, "SHORT": 0}
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)

    print(f"=== 方案C监控 {datetime.now().isoformat()} ===")

    h4 = fetch(TREND_INTERVAL, 100)
    h1 = fetch(ENTRY_INTERVAL, 100)
    if len(h4) < TREND_MA + 5 or len(h1) < 40:
        print("数据不足")
        return

    t_dir = trend_dir(h4)
    closes = [c["c"] for c in h1]
    price = closes[-1]
    i = len(h1) - 1

    ma20 = sma(closes[:i + 1], ENTRY_MA)
    r = rsi_val(closes, i, RSI_PERIOD)
    r_prev = rsi_val(closes, i - 1, RSI_PERIOD)
    h, h_prev = macd_hist(closes, i)
    a = atr_val(h1, i, ATR_PERIOD)

    print(f"4h趋势={t_dir} 价格={price:.0f} RSI={r:.1f} ATR={a:.1f}")

    if t_dir not in ("LONG", "SHORT") or not all([ma20, r, r_prev is not None, h is not None, a]):
        return

    near_ma = abs(price - ma20) / ma20 < PULLBACK_TOL
    signal = None
    reasons = []

    if t_dir == "LONG":
        hits = sum([
            near_ma,
            r_prev < RSI_OS and r > r_prev,
            h_prev <= 0 < h,
        ])
        print(f"做多命中: near_ma={near_ma} RSI拐头={r_prev < RSI_OS and r > r_prev} MACD转正={h_prev <= 0 < h} 共{hits}/3")
        if hits >= 2:
            signal = "LONG"
            reasons = [f"回调MA20附近" if near_ma else "",
                       f"RSI={r:.0f}从超卖拐头" if r_prev < RSI_OS else "",
                       "MACD柱转正" if h_prev <= 0 < h else ""]
    elif t_dir == "SHORT":
        hits = sum([
            near_ma,
            r_prev > RSI_OB and r < r_prev,
            h_prev >= 0 > h,
        ])
        print(f"做空命中: near_ma={near_ma} RSI拐头={r_prev > RSI_OB and r < r_prev} MACD转负={h_prev >= 0 > h} 共{hits}/3")
        if hits >= 2:
            signal = "SHORT"
            reasons = [f"回调MA20附近" if near_ma else "",
                       f"RSI={r:.0f}从超买拐头" if r_prev > RSI_OB else "",
                       "MACD柱转负" if h_prev >= 0 > h else ""]

    if not signal:
        print("未达2/3共振")
        return

    if now - state.get(signal, 0) < COOLDOWN_SEC:
        print(f"在冷却期")
        return

    state[signal] = now
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f)

    stop = price - ATR_STOP_MULT * a if signal == "LONG" else price + ATR_STOP_MULT * a
    stop_pct = abs(price - stop) / price * 100
    be_trigger = BREAKEVEN_TRIGGER * a
    direction_cn = "🟢做多" if signal == "LONG" else "🔴做空"
    tz = timezone(timedelta(hours=8))
    time_str = datetime.fromtimestamp(now, tz).strftime("%m-%d %H:%M")

    title_msg = f"{direction_cn} BTC {price:.0f}"
    desp = f"""**BTC趋势信号（方案C）**

- 方向：{direction_cn}
- 入场价：{price:.1f}
- 4h趋势：{t_dir}
- 入场条件：{', '.join([x for x in reasons if x])}
- 初始止损：{stop:.1f}（{stop_pct:.1f}%）
- 保本线：浮盈 {be_trigger:.0f}U 后止损上移到入场价
- 仓位建议：按 1万U 账户 5% 风险 = {(10000*0.05)/(stop_pct/100):.0f}U 名义仓位
- 杠杆建议：5x
- 时间：{time_str}

> 仅供参考，不构成投资建议"""
    push(title_msg, desp)


if __name__ == "__main__":
    main()
