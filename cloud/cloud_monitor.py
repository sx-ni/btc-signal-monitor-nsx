"""
BTC 趋势跟踪监控 —— 云端兜底版（GitHub Actions 每 5 分钟跑一次）
策略核心：不猜底摸顶，只跟趋势
  1) 4小时图定方向：价格 > MA50 只做多，< MA50 只做空，纠缠 = 空仓
  2) 1小时图找入场：突破近20根K线高/低点才进场
  3) 风控：止损 = 2倍ATR，单笔风险 = 账户5%，杠杆建议5x
  4) 持仓：移动止盈跟踪，让利润跑
推送：Server酱（微信）
"""
import json
import os
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

# ============ 策略参数 ============
SYMBOL = "BTCUSDT"
TREND_INTERVAL = "4h"          # 大周期定方向
ENTRY_INTERVAL = "1h"          # 小周期找入场
TREND_MA_PERIOD = 50           # 趋势均线
BREAKOUT_PERIOD = 20           # 突破窗口（近N根K线高/低）
ATR_PERIOD = 14                # ATR 周期
ATR_STOP_MULT = 2.0            # 止损 = N倍ATR
RISK_PER_TRADE = 0.05          # 单笔风险 5%
LEVERAGE = 5                    # 建议杠杆
KLINE_LIMIT = 120
COOLDOWN_SEC = 7200            # 同方向信号冷却2小时（趋势单不能频繁进出）

BINANCE_BASE = "https://data-api.binance.vision"
SERVERCHAN_URL = "https://sctapi.ftqq.com"
SERVERCHAN_KEY = os.environ.get("SERVERCHAN_KEY", "")
STATE_FILE = "state.json"


def ema_arr(vals, period):
    if len(vals) < period:
        return None
    k = 2 / (period + 1)
    e = sum(vals[:period]) / period
    for v in vals[period:]:
        e = v * k + e * (1 - k)
    return e


def atr(candles, period=14):
    """平均真实波幅，返回占价格的百分比"""
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        h = candles[i]["high"]
        l = candles[i]["low"]
        pc = candles[i - 1]["close"]
        tr = max(h - l, abs(h - pc), abs(l - pc))
        trs.append(tr)
    return sum(trs[-period:]) / period


def get_klines(interval):
    url = f"{BINANCE_BASE}/api/v3/klines?symbol={SYMBOL}&interval={interval}&limit={KLINE_LIMIT}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read())
    candles = []
    for k in data:
        candles.append({
            "time": k[0],
            "open": float(k[1]),
            "high": float(k[2]),
            "low": float(k[3]),
            "close": float(k[4]),
        })
    return candles


def analyze():
    """返回趋势方向和入场信号"""
    trend_kl = get_klines(TREND_INTERVAL)
    entry_kl = get_klines(ENTRY_INTERVAL)

    closes_trend = [c["close"] for c in trend_kl]
    ma50 = ema_arr(closes_trend, TREND_MA_PERIOD)
    price_now = closes_trend[-1]

    # 第1步：定方向
    if ma50 is None:
        return None, "趋势数据不足"
    if price_now > ma50 * 1.002:       # 价格明显在均线上方
        trend = "LONG"
    elif price_now < ma50 * 0.998:     # 明显在下方
        trend = "SHORT"
    else:
        trend = "NEUTRAL"              # 均线纠缠，不交易

    # 第2步：找入场突破
    recent = entry_kl[-(BREAKOUT_PERIOD + 1):-1]   # 排除当前这根
    if len(recent) < BREAKOUT_PERIOD:
        return trend, "入场数据不足"
    upper = max(c["high"] for c in recent)
    lower = min(c["low"] for c in recent)
    entry_price = entry_kl[-1]["close"]

    # 第3步：算止损和仓位
    a = atr(entry_kl, ATR_PERIOD)
    if a is None:
        return trend, "ATR不足"
    stop_dist_pct = (ATR_STOP_MULT * a) / entry_price

    signal = None
    detail = {}
    if trend == "LONG" and entry_price > upper:
        signal = "LONG"
        stop_price = entry_price - ATR_STOP_MULT * a
        detail = {"entry": entry_price, "stop": stop_price,
                  "target": f"止损距离 {stop_dist_pct*100:.1f}%",
                  "reason": f"突破{BREAKOUT_PERIOD}根1h高点 {upper:.0f}"}
    elif trend == "SHORT" and entry_price < lower:
        signal = "SHORT"
        stop_price = entry_price + ATR_STOP_MULT * a
        detail = {"entry": entry_price, "stop": stop_price,
                  "target": f"止损距离 {stop_dist_pct*100:.1f}%",
                  "reason": f"跌破{BREAKOUT_PERIOD}根1h低点 {lower:.0f}"}

    info = {
        "trend": trend, "price": entry_price, "ma50": ma50,
        "upper": upper, "lower": lower, "atr_pct": stop_dist_pct * 100,
        "signal": signal, "detail": detail,
    }
    return signal, info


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


def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return {"LONG": 0, "SHORT": 0}


def main():
    now = time.time()
    state = load_state()
    print(f"=== BTC趋势监控 {datetime.now().isoformat()} ===")

    try:
        signal, info = analyze()
        if signal is None:
            print(f"无信号: 趋势={info.get('trend')} 价格={info.get('price')}")
            return

        if now - state.get(signal, 0) < COOLDOWN_SEC:
            print(f"{signal} 在冷却期")
            return
        state[signal] = now
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(state, f)

        d = info["detail"]
        direction = "🟢 做多" if signal == "LONG" else "🔴 做空"
        tz = timezone(timedelta(hours=8))
        time_str = datetime.fromtimestamp(now, tz).strftime("%m-%d %H:%M")
        stop_dist = d["target"].replace("止损距离 ", "").replace("%", "")
        stop_dist = float(stop_dist) / 100

        # 仓位计算：账户1万U示例
        account = 10000
        position = (account * RISK_PER_TRADE) / stop_dist
        leverage_pos = position / LEVERAGE

        title_msg = f"{direction} BTC突破 {info['price']:.0f}"
        desp = f"""**BTC趋势信号（不猜底，只跟趋势）**

- 方向：{direction}
- 时间：{time_str}
- 入场价：{info['price']:.2f} USDT
- 止损价：{d['stop']:.2f} USDT（{d['target']}）
- 触发原因：{d['reason']}
- 大周期趋势：{info['trend']}（4h价vs MA50={info['ma50']:.0f}）

**仓位建议（按1万U账户算）**
- 单笔风险：总资金5% = 500U
- 建议仓位：{position:.0f} U 名义
- 建议杠杆：{LEVERAGE}x（占用保证金 {leverage_pos:.0f} U）

> 移动止盈：浮盈达1倍ATR后，止损上移至成本价；再涨1倍ATR，止损再跟移。
> 仅供参考，不构成投资建议"""
        push(title_msg, desp)
    except Exception as e:
        print("出错:", e)


if __name__ == "__main__":
    main()
