"""Indicators tests — 验证 MA 和 RSI 计算。

测试 seam: src.backtest.indicators.calculate_ma() / calculate_rsi()
输入: list[float]（每日收盘价序列）
输出: list[float | None]（每个时点的指标值，前 n-1 期为 None）
"""
import pytest
from src.backtest.indicators import calculate_ma, calculate_rsi


class TestCalculateMA:
    """简单移动平均。"""

    def test_ma3_basic(self):
        prices = [10, 11, 12, 13, 14]
        result = calculate_ma(prices, period=3)
        # MA3: [None, None, 11.0, 12.0, 13.0]
        assert result == [None, None, 11.0, 12.0, 13.0]

    def test_ma1_returns_prices(self):
        prices = [10, 20, 30]
        result = calculate_ma(prices, period=1)
        assert result == [10.0, 20.0, 30.0]

    def test_ma_longer_than_prices(self):
        prices = [10, 20]
        result = calculate_ma(prices, period=5)
        assert result == [None, None]

    def test_ma60_on_60_prices(self):
        prices = [float(i) for i in range(1, 61)]
        result = calculate_ma(prices, period=60)
        # 只有最后一个点有值 = (1+2+...+60)/60 = 30.5
        assert result[-1] == 30.5
        assert all(v is None for v in result[:-1])


class TestCalculateRSI:
    """相对强弱指数。"""

    def test_rsi_all_up_is_100(self):
        """连续上涨 → RSI = 100"""
        prices = [10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20]
        result = calculate_rsi(prices, period=6)
        # 有足够数据后，RSI 应接近 100
        assert result[-1] is not None
        assert result[-1] > 95

    def test_rsi_all_down_is_0(self):
        """连续下跌 → RSI = 0"""
        prices = [20, 19, 18, 17, 16, 15, 14, 13, 12, 11, 10]
        result = calculate_rsi(prices, period=6)
        assert result[-1] is not None
        assert result[-1] < 5

    def test_rsi_flat_is_50(self):
        """价格不变 → RSI = 50（没有涨跌）"""
        prices = [10.0] * 15
        result = calculate_rsi(prices, period=6)
        # 没有涨跌，gain=0, loss=0, RS=0/0 undefined，约定返回 50
        assert result[-1] == 50.0

    def test_rsi_period_too_long(self):
        prices = [10, 11, 12]
        result = calculate_rsi(prices, period=6)
        assert all(v is None for v in result)
