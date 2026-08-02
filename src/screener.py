"""Screener — 红利股筛选器。

纯逻辑模块：接收 StockData 列表，按硬门槛和质量筛选过滤，返回标的池。
不涉及任何外部 API 调用。
"""
from dataclasses import dataclass


@dataclass
class StockData:
    code: str
    name: str
    dividend_yield: float              # 股息率，0.052 = 5.2%
    consecutive_dividend_years: int     # 连续分红年限
    is_st: bool                         # ST 状态
    market_cap: float                   # 市值（元）
    deducted_profit_positive_years: int  # 扣非净利润连续为正年数
    roe: float                          # ROE，0.15 = 15%
    payout_ratio: float                 # 分红率，0.35 = 35%
    debt_ratio: float                   # 资产负债率，0.65 = 65%
    operating_cashflow_to_profit: float  # 经营现金流/净利润


# ── 筛选阈值 ──
DIVIDEND_YIELD_MIN = 0.035       # 股息率 >= 3.5%
CONSECUTIVE_YEARS_MIN = 7        # 连续分红 >= 7年
MARKET_CAP_MIN = 500e8           # 市值 >= 500亿
DEDUCTED_PROFIT_YEARS_MIN = 3    # 扣非净利润近3年为正
ROE_MIN = 0.06                   # ROE >= 6%
PAYOUT_RATIO_MIN = 0.25          # 分红率 >= 25%
PAYOUT_RATIO_MAX = 0.80          # 分红率 <= 80%
# 资产负债率不作为硬门槛（银行天然高负债），仅保留字段供参考
CASHFLOW_RATIO_MIN = 0.80        # 经营现金流/净利润 >= 0.8


def screen(stocks: list[StockData]) -> list[StockData]:
    """按硬门槛和质量筛选过滤股票，返回标的池。"""
    result = []
    for s in stocks:
        if not _passes_hard_filters(s):
            continue
        if not _passes_quality_filters(s):
            continue
        result.append(s)
    return result


def _passes_hard_filters(s: StockData) -> bool:
    """硬门槛：任一不达标即排除。"""
    if s.dividend_yield < DIVIDEND_YIELD_MIN:
        return False
    if s.consecutive_dividend_years < CONSECUTIVE_YEARS_MIN:
        return False
    if s.is_st:
        return False
    if s.market_cap < MARKET_CAP_MIN:
        return False
    if s.deducted_profit_positive_years < DEDUCTED_PROFIT_YEARS_MIN:
        return False
    return True


def _passes_quality_filters(s: StockData) -> bool:
    """质量筛选：ROE、分红率、负债率、现金流。"""
    if s.roe < ROE_MIN:
        return False
    if not (PAYOUT_RATIO_MIN <= s.payout_ratio <= PAYOUT_RATIO_MAX):
        return False
    if s.operating_cashflow_to_profit < CASHFLOW_RATIO_MIN:
        return False
    return True
