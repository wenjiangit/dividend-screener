"""SignalGenerator tests — 验证入场/出场信号逻辑。

测试 seam: src.signal_generator.generate_signals()
输入: list[StockSignalData]（纯数据，不涉及外部 API）
输出: list[Signal]（入场/出场信号列表）
"""
import pytest
from src.signal_generator import generate_signals, StockSignalData, Signal


def make_signal_stock(**overrides):
    """造一只不触发任何信号的股票，测试时按需覆盖某字段。"""
    defaults = dict(
        code="sh600036",
        name="招商银行",
        current_dividend_yield=0.045,     # 4.5%
        avg_dividend_yield_3y=0.040,      # 3年均值 4.0%，4.5% >= 4.0%+0.5%
        current_price=35.0,
        ma60=36.0,                        # 价格在 MA60 下方
        ma120=34.0,                       # 价格在 MA120 上方（不触发破位）
        rsi_14=42.0,                      # RSI < 50
        is_holding=False,                 # 未持仓（测试入场信号）
        roe_declined_two_quarters=False,  # 基本面正常
    )
    defaults.update(overrides)
    return StockSignalData(**defaults)


class TestEntrySignal:
    """入场信号：估值条件 AND 技术条件同时满足。"""

    def test_entry_signal_when_both_conditions_met(self):
        """估值+技术双确认 → 入场信号"""
        stock = make_signal_stock(
            current_dividend_yield=0.050,  # 5.0% >= 4.0%+0.5% = 4.5% ✓
            avg_dividend_yield_3y=0.040,
            current_price=34.0,
            ma60=36.0,   # 价格 < MA60 ✓
            rsi_14=35.0,  # RSI < 50 ✓
        )
        signals = generate_signals([stock])
        assert len(signals) == 1
        assert signals[0].type == "entry"
        assert signals[0].code == "sh600036"

    def test_no_entry_when_yield_not_attractive_enough(self):
        """股息率未超过3年均值+0.5% → 无信号"""
        stock = make_signal_stock(
            current_dividend_yield=0.042,  # 4.2% < 4.0%+0.5% = 4.5%
            avg_dividend_yield_3y=0.040,
        )
        signals = generate_signals([stock])
        assert len(signals) == 0

    def test_no_entry_when_rsi_too_high(self):
        """RSI >= 50（技术面过热）→ 无信号"""
        stock = make_signal_stock(
            current_dividend_yield=0.050,
            avg_dividend_yield_3y=0.040,
            rsi_14=55.0,  # >= 50
        )
        signals = generate_signals([stock])
        assert len(signals) == 0

    def test_no_entry_when_price_above_ma60_too_much(self):
        """股价远高于 MA60 → 无信号"""
        stock = make_signal_stock(
            current_dividend_yield=0.050,
            avg_dividend_yield_3y=0.040,
            current_price=40.0,
            ma60=36.0,  # 价格 > MA60 * 1.02
        )
        signals = generate_signals([stock])
        assert len(signals) == 0

    def test_entry_when_price_near_ma60(self):
        """股价在 MA60 附近（±2%内）→ 仍满足技术条件"""
        stock = make_signal_stock(
            current_dividend_yield=0.050,
            avg_dividend_yield_3y=0.040,
            current_price=36.5,  # MA60=36.0, 36.5/36.0 = 1.014 < 1.02
            rsi_14=45.0,
        )
        signals = generate_signals([stock])
        assert len(signals) == 1
        assert signals[0].type == "entry"


class TestExitSignal:
    """出场信号：估值过低 OR 基本面恶化 OR 技术破位（任一触发）。"""

    def test_exit_when_yield_too_low(self):
        """股息率 < 2.5% → 出场信号"""
        stock = make_signal_stock(
            is_holding=True,
            current_dividend_yield=0.022,  # 2.2% < 2.5%
        )
        signals = generate_signals([stock])
        assert len(signals) == 1
        assert signals[0].type == "exit"

    def test_exit_when_roe_declined(self):
        """ROE连续两季同比下降>20% → 出场信号"""
        stock = make_signal_stock(
            is_holding=True,
            current_dividend_yield=0.045,  # 股息率正常
            roe_declined_two_quarters=True,
        )
        signals = generate_signals([stock])
        assert len(signals) == 1
        assert signals[0].type == "exit"

    def test_exit_when_price_breaks_ma120(self):
        """股价跌破 MA120 → 出场信号"""
        stock = make_signal_stock(
            is_holding=True,
            current_dividend_yield=0.045,
            current_price=33.0,
            ma120=34.0,  # 价格 < MA120
        )
        signals = generate_signals([stock])
        assert len(signals) == 1
        assert signals[0].type == "exit"

    def test_no_exit_when_all_normal(self):
        """持仓但一切正常 → 无信号"""
        stock = make_signal_stock(
            is_holding=True,
            current_dividend_yield=0.045,
            current_price=35.0,
            ma120=34.0,
            roe_declined_two_quarters=False,
        )
        signals = generate_signals([stock])
        assert len(signals) == 0

    def test_no_exit_signal_for_non_holding(self):
        """未持仓的股票不产生出场信号"""
        stock = make_signal_stock(
            is_holding=False,
            current_dividend_yield=0.022,  # 股息率过低
        )
        signals = generate_signals([stock])
        assert len(signals) == 0
