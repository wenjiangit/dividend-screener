"""Indicators — 技术指标计算。

纯逻辑模块：从价格序列计算 MA 和 RSI。
不涉及外部数据获取。
"""
from typing import Optional


def calculate_ma(prices: list[float], period: int) -> list[Optional[float]]:
    """计算简单移动平均。

    返回与 prices 等长的列表，前 period-1 个为 None。
    """
    result: list[Optional[float]] = []
    for i in range(len(prices)):
        if i < period - 1:
            result.append(None)
        else:
            window = prices[i - period + 1 : i + 1]
            result.append(sum(window) / period)
    return result


def calculate_rsi(prices: list[float], period: int) -> list[Optional[float]]:
    """计算 RSI（相对强弱指数）。

    返回与 prices 等长的列表，前 period 个为 None。
    无涨跌时返回 50.0。
    """
    result: list[Optional[float]] = []
    for i in range(len(prices)):
        if i < period:
            result.append(None)
            continue

        gains = []
        losses = []
        for j in range(i - period + 1, i + 1):
            if j == 0:
                continue
            delta = prices[j] - prices[j - 1]
            gains.append(max(delta, 0))
            losses.append(max(-delta, 0))

        avg_gain = sum(gains) / len(gains) if gains else 0
        avg_loss = sum(losses) / len(losses) if losses else 0

        if avg_loss == 0:
            if avg_gain == 0:
                result.append(50.0)
            else:
                result.append(100.0)
        else:
            rs = avg_gain / avg_loss
            rsi = 100 - 100 / (1 + rs)
            result.append(rsi)

    return result
