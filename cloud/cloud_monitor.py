"""
BTC 短线信号监控 —— 云端兜底版（GitHub Actions 每 5 分钟跑一次）
数据源：币安公开 REST API（不需要 Key，国内可通过 GitHub 服务器直连）
推送：Server酱（微信）
"""
import json
import os
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

# ============ 配置（这些可以改） ============
SYMBOL = "BTCUSDT"
INTERVALS = ["1m", "5m", "15m", "1h"]     # 监控周期
KLINE_LIMIT = 100                          # 拉多少根K线算指标
SIGNAL_THRESHOLD = 2                       # 几项指标共振才推
RSI_OVERSOLD = 35
RSI_OVERBOUGHT = 65
MA_FAST = 5
MA_SLOW = 20
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
BB_PERIOD = 20
BB_STD = 2.0
COOLDOWN_SEC = 600                         # 同方向信号冷却10分钟

BINANCE_BASE = "https://data-api.binance.vision"
SERVERCHAN_URL = "https://sctapi.ftqq.com"

# 从 GitHub Secrets 读 Key
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "")

STATE_FILE = "state.json"  # 记录上次信号时间，避免重复推


# ============ 指标计算 ============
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


def ema(vals, period):
    if len(vals) < period:
        return None
    k = 2 / (period + 1)
    e = sum(vals[:period]) / period
    for v in vals[period:]:
        e = v * k + e * (1 - k)
    return e


def macd(closes):
    if len(closes) < MACD_SLOW + MACD_SIGNAL:
        return None, None, None
    # 算 EMA 序列
    def ema_series(vals, period):
        k = 2 / (period + 1)
        e = sum(vals[:period]) / period
        out = [e]
        for v in vals[period:]:
            e = v * k + e * (1 - k)
            out.append(e)
        return out
    ef = ema_series(closes, MACD_FAST)
    es = ema_series(closes, MACD_SLOW)
    # 对齐
    diff = len(es) - len(ef)
    ef = ef[diff:]
    macd_line = [a - b for a, b in zip(ef, es)]
    sig = ema_series(macd_line, MACD_SIGNAL)
    hist_now = macd_line[-1] - sig[-1]
    hist_prev = macd_line[-2] - sig[-2] if len(macd_line) >= 2 else 0
    return hist_prev, hist_now, None


def bollinger(closes):
    if len(closes) < BB_PERIOD:
        return None, None, None
    window = closes[-BB_PERIOD:]
    mid = sum(window) / BB_PERIOD
    var = sum((x - mid) ** 2 for x in window) / BB_PERIOD
    std = var ** 0.5
    return mid + BB_STD * std, mid, mid - BB_STD * std


# ============ 拉币安数据 ============
def get_klines(interval):
    url = f"{BINANCE_BASE}/api/v3/klines?symbol={SYMBOL}&interval={interval}&limit={KLINE_LIMIT}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    # 只保留已收盘K线（最后一根可能还在走）
    candles = []
    for k in data[:-1]:
        candles.append({
            "time": k[0],
            "open": float(k[1]),
            "high": float(k[2]),
            "low": float(k[3]),
            "close": float(k[4]),
        })
    return candles


# ============ 信号检测 ============
def detect_signal(candles, interval):
    closes = [c["close"] for c in candles]
    price = closes[-1]

    ma_f = sma(closes, MA_FAST)
    ma_s = sma(closes, MA_SLOW)
    ma_f_prev = sma(closes[:-1], MA_FAST)
    ma_s_prev = sma(closes[:-1], MA_SLOW)

    r = rsi(closes)
    h_prev, h_now, _ = macd(closes)
    bb_up, bb_mid, bb_dn = bollinger(closes)

    long_hits, short_hits, reasons = [], [], []

    # 金叉
    if ma_f and ma_s and ma_f_prev and ma_s_prev:
        if ma_f_prev <= ma_s_prev and ma_f > ma_s:
            long_hits.append("MA金叉")
            reasons.append(f"MA{MA_FAST}上穿MA{MA_SLOW}")
        elif ma_f_prev >= ma_s_prev and ma_f < ma_s:
            short_hits.append("MA死叉")
            reasons.append(f"MA{MA_FAST}下穿MA{MA_SLOW}")

    # RSI 超卖反弹
    if r is not None:
        if r < RSI_OVERSOLD:
            long_hits.append("RSI超卖")
            reasons.append(f"RSI={r:.0f}<{RSI_OVERSOLD}")
        elif r > RSI_OVERBOUGHT:
            short_hits.append("RSI超买")
            reasons.append(f"RSI={r:.0f}>{RSI_OVERBOUGHT}")

    # MACD 柱由负转正 / 由正转负
    if h_prev is not None and h_now is not None:
        if h_prev <= 0 < h_now:
            long_hits.append("MACD柱翻红")
            reasons.append("MACD柱由负转正")
        elif h_prev >= 0 > h_now:
            short_hits.append("MACD柱翻绿")
            reasons.append("MACD柱由正转负")

    # 布林带触上下轨
    if bb_up and bb_dn:
        if price <= bb_dn:
            long_hits.append("触布林下轨")
            reasons.append(f"价格触布林下轨")
        elif price >= bb_up:
            short_hits.append("触布林上轨")
            reasons.append(f"价格触布林上轨")

    if len(long_hits) >= SIGNAL_THRESHOLD:
        return "LONG", price, reasons
    if len(short_hits) >= SIGNAL_THRESHOLD:
        return "SHORT", price, reasons
    return None, price, reasons


# ============ 推送 ============
def push(title, desp):
    if not SERVERCHAN_KEY:
        print("没有配置 SERVERCHAN_KEY，跳过推送")
        return
    url = f"{SERVERCHAN_URL}/{SERVERCHAN_KEY}.send"
    data = urllib.parse.urlencode({"title": title, "desp": desp}).encode()
    req = urllib.request.Request(url, data=data)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            print("推送结果:", json.loads(r.read()))
    except Exception as e:
        print("推送失败:", e)


# ============ 主流程 ============
def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"LONG": 0, "SHORT": 0}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f)


def main():
    now = time.time()
    state = load_state()

    print(f"=== BTC 云端监控 {datetime.now().isoformat()} ===")

    for iv in INTERVALS:
        try:
            candles = get_klines(iv)
            if len(candles) < MA_SLOW + 5:
                print(f"[{iv}] 数据不足，跳过")
                continue

            signal, price, reasons = detect_signal(candles, iv)
            print(f"[{iv}] 价格={price} 信号={signal} 原因={reasons}")

            if signal:
                last = state.get(signal, 0)
                if now - last < COOLDOWN_SEC:
                    print(f"[{iv}] {signal} 在冷却期，跳过")
                    continue
                state[signal] = now
                save_state(state)

                direction = "🟢 做多" if signal == "LONG" else "🔴 做空"
                tz = timezone(timedelta(hours=8))
                time_str = datetime.fromtimestamp(now, tz).strftime("%H:%M")
                title = f"{direction} BTC {price:.0f} [{iv}]"
                desp = f"""**BTC短线提醒**

- 方向：{direction}
- 周期：{iv}
- 价格：{price:.2f} USDT
- 时间：{time_str}
- 共振条件：{', '.join(reasons)}

> 仅供参考，不构成投资建议"""
                push(title, desp)
                break  # 推一个就够了
        except Exception as e:
            print(f"[{iv}] 出错: {e}")


if __name__ == "__main__":
    main()
