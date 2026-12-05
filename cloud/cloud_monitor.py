"""
BTC 短线信号监控 —— 云端兜底版（GitHub Actions 每 5 分钟跑一次）
数据源：币安公开 REST API（不需要 Key）
推送：Server酱（微信）
"""
import json
import os
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

# ============ 配置 ============
SYMBOL = "BTCUSDT"
INTERVALS = ["1h"]                      # 云端只看大周期1h
KLINE_LIMIT = 100
SIGNAL_THRESHOLD = 3                    # 3项共振才推
RSI_OVERSOLD = 35
RSI_OVERBOUGHT = 65
MA_FAST = 5
MA_SLOW = 20
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
BB_PERIOD = 20
BB_STD = 2.0
COOLDOWN_SEC = 3600                     # 1小时冷却

BINANCE_BASE = "https://data-api.binance.vision"
SERVERCHAN_URL = "https://sctapi.ftqq.com"
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "")
STATE_FILE = "state.json"

def sma(vals, period):
    if len(vals) < period:
        return None
    return sum(vals[-period:]) / period

def rsi(closes, period=14):
    if len(closes) < period + 1:
        return None
    gains, losses = [], []
    for i in range(1, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(d, 0))
        losses.append(max(-d, 0))
    avg_g = sum(gains[-period:]) / period
    avg_l = sum(losses[-period:]) / period
    if avg_l == 0:
        return 100
    rs = avg_g / avg_l
    return 100 - 100 / (1 + rs)

def ema_series(vals, period):
    k = 2 / (period + 1)
    e = sum(vals[:period]) / period
    out = [e]
    for v in vals[period:]:
        e = v * k + e * (1 - k)
        out.append(e)
    return out

def macd(closes):
    if len(closes) < MACD_SLOW + MACD_SIGNAL:
        return None, None
    ef = ema_series(closes, MACD_FAST)
    es = ema_series(closes, MACD_SLOW)
    diff = len(es) - len(ef)
    ef = ef[diff:]
    macd_line = [a - b for a, b in zip(ef, es)]
    sig = ema_series(macd_line, MACD_SIGNAL)
    h_now = macd_line[-1] - sig[-1]
    h_prev = macd_line[-2] - sig[-2] if len(macd_line) >= 2 else 0
    return h_prev, h_now

def bollinger(closes):
    if len(closes) < BB_PERIOD:
        return None, None
    window = closes[-BB_PERIOD:]
    mid = sum(window) / BB_PERIOD
    var = sum((x - mid) ** 2 for x in window) / BB_PERIOD
    std = var ** 0.5
    return mid + BB_STD * std, mid - BB_STD * std

def get_klines(interval):
    url = f"{BINANCE_BASE}/api/v3/klines?symbol={SYMBOL}&interval={interval}&limit={KLINE_LIMIT}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    candles = []
    for k in data[:-1]:
        candles.append({"close": float(k[4])})
    return candles

def detect_signal(candles):
    closes = [c["close"] for c in candles]
    price = closes[-1]
    ma_f = sma(closes, MA_FAST)
    ma_s = sma(closes, MA_SLOW)
    ma_f_prev = sma(closes[:-1], MA_FAST)
    ma_s_prev = sma(closes[:-1], MA_SLOW)
    r = rsi(closes)
    h_prev, h_now = macd(closes)
    bb_up, bb_dn = bollinger(closes)
    long_hits, short_hits, reasons = [], [], []

    if ma_f and ma_s and ma_f_prev and ma_s_prev:
        if ma_f_prev <= ma_s_prev and ma_f > ma_s:
            long_hits.append("MA金叉"); reasons.append("MA金叉")
        elif ma_f_prev >= ma_s_prev and ma_f < ma_s:
            short_hits.append("MA死叉"); reasons.append("MA死叉")
    if r is not None:
        if r < RSI_OVERSOLD:
            long_hits.append("RSI超卖"); reasons.append(f"RSI={r:.0f}")
        elif r > RSI_OVERBOUGHT:
            short_hits.append("RSI超买"); reasons.append(f"RSI={r:.0f}")
    if h_prev is not None and h_now is not None:
        if h_prev <= 0 < h_now:
            long_hits.append("MACD翻红"); reasons.append("MACD翻红")
        elif h_prev >= 0 > h_now:
            short_hits.append("MACD翻绿"); reasons.append("MACD翻绿")
    if bb_up and bb_dn:
        if price <= bb_dn:
            long_hits.append("触布林下轨"); reasons.append("触布林下轨")
        elif price >= bb_up:
            short_hits.append("触布林上轨"); reasons.append("触布林上轨")

    if len(long_hits) >= SIGNAL_THRESHOLD:
        return "LONG", price, reasons
    if len(short_hits) >= SIGNAL_THRESHOLD:
        return "SHORT", price, reasons
    return None, price, reasons

def push(title, desp):
    if not SERVERCHAN_KEY:
        print("没配置 SERVERCHAN_KEY")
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

    print(f"=== BTC云端监控 {datetime.now().isoformat()} ===")
    for iv in INTERVALS:
        try:
            candles = get_klines(iv)
            if len(candles) < MA_SLOW + 5:
                continue
            signal, price, reasons = detect_signal(candles)
            print(f"[{iv}] 价格={price} 信号={signal} 原因={reasons}")
            if signal:
                if now - state.get(signal, 0) < COOLDOWN_SEC:
                    print(f"[{iv}] 在冷却期")
                    continue
                state[signal] = now
                with open(STATE_FILE, "w", encoding="utf-8") as f:
                    json.dump(state, f)
                direction = "🟢 做多" if signal == "LONG" else "🔴 做空"
                tz = timezone(timedelta(hours=8))
                time_str = datetime.fromtimestamp(now, tz).strftime("%H:%M")
                title_msg = f"{direction} BTC {price:.0f} [{iv}]"
                desp = f"**BTC短线提醒**\n\n- 方向：{direction}\n- 周期：{iv}\n- 价格：{price:.2f}\n- 时间：{time_str}\n- 共振：{', '.join(reasons)}\n\n> 仅供参考"
                push(title_msg, desp)
        except Exception as e:
            print(f"[{iv}] 出错: {e}")

if __name__ == "__main__":
    main()
