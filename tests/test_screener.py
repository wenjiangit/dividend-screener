"""Screener tests — 验证硬门槛和质量筛选逻辑。

测试 seam: src.screener.screen()
输入: list[StockData]（纯数据，不涉及外部 API）
输出: list[StockData]（通过筛选的标的池）
"""
import pytest
from src.screener import screen, StockData

# ── 筛选阈值常量（与 screener 实现保持一致，测试用独立字面量断言）──
DIVIDEND_YIELD_MIN = 0.035       # 股息率 >= 3.5%
CONSECUTIVE_YEARS_MIN = 7        # 连续分红 >= 7年
MARKET_CAP_MIN = 500e8           # 市值 >= 500亿
ROE_MIN = 0.06                   # ROE >= 6%
PAYOUT_RATIO_MIN = 0.25          # 分红率 >= 25%
PAYOUT_RATIO_MAX = 0.80          # 分红率 <= 80%
CASHFLOW_RATIO_MIN = 0.80        # 经营现金流/净利润 >= 0.8


def make_stock(**overrides):
    """造一只全部达标的股票，测试时按需覆盖某字段。"""
    defaults = dict(
        code="sh600036",
        name="招商银行",
        dividend_yield=0.052,          # 5.2% >= 3.5%
        consecutive_dividend_years=10,  # >= 7
        is_st=False,                    # 非ST
        market_cap=800e8,               # 800亿 >= 500亿
        deducted_profit_positive_years=3,  # 近3年为正
        roe=0.15,                       # 15% >= 8%
        payout_ratio=0.35,             # 35%, 在 30%-70% 内
        debt_ratio=0.65,               # 65% < 70%
        operating_cashflow_to_profit=0.95,  # 0.95 >= 0.8
    )
    defaults.update(overrides)
    return StockData(**defaults)


class TestScreenHappyPath:
    """一只全部达标的股票应该进入标的池。"""

    def test_qualified_stock_passes_screen(self):
        stock = make_stock()
        result = screen([stock])
        assert len(result) == 1
        assert result[0].code == "sh600036"


class TestHardFilters:
    """硬门槛：任一不达标即排除。"""

    def test_low_dividend_yield_excluded(self):
        stock = make_stock(dividend_yield=0.029)  # 2.9% < 3.5%
        assert screen([stock]) == []

    def test_st_excluded(self):
        stock = make_stock(is_st=True)
        assert screen([stock]) == []

    def test_small_market_cap_excluded(self):
        stock = make_stock(market_cap=400e8)  # 400亿 < 500亿
        assert screen([stock]) == []

    def test_short_dividend_history_excluded(self):
        stock = make_stock(consecutive_dividend_years=6)  # 6 < 7
        assert screen([stock]) == []

    def test_negative_deducted_profit_excluded(self):
        stock = make_stock(deducted_profit_positive_years=2)  # < 3
        assert screen([stock]) == []


class TestQualityFilters:
    """质量筛选：ROE、分红率、负债率、现金流。"""

    def test_low_roe_excluded(self):
        stock = make_stock(roe=0.04)  # 4% < 6%
        assert screen([stock]) == []

    def test_payout_ratio_too_low_excluded(self):
        stock = make_stock(payout_ratio=0.20)  # 20% < 25%
        assert screen([stock]) == []

    def test_payout_ratio_too_high_excluded(self):
        stock = make_stock(payout_ratio=0.85)  # 85% > 80%
        assert screen([stock]) == []

    def test_low_cashflow_ratio_excluded(self):
        stock = make_stock(operating_cashflow_to_profit=0.60)  # 0.6 < 0.8
        assert screen([stock]) == []


class TestMixedStocks:
    """多只股票混合筛选。"""

    def test_mixed_stocks_only_qualified_pass(self):
        good = make_stock(code="sh600036")
        bad = make_stock(code="sz000001", dividend_yield=0.02)
        result = screen([good, bad])
        assert len(result) == 1
        assert result[0].code == "sh600036"
