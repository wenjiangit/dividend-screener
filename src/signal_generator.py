"""SignalGenerator — 入场/出场信号生成器。

纯逻辑模块：接收 StockSignalData 列表，按估值+技术双确认生成入场信号，
按估值过低/基本面恶化/技术破位生成出场信号。
不涉及任何外部 API 调用。
"""
from dataclasses import dataclass


@dataclass
class StockSignalData:
    code: str
    name: str
    current_dividend_yield: float       # 当前股息率
    avg_dividend_yield_3y: float        # 近3年平均股息率
    current_price: float                # 当前股价
    ma60: float                         # 60日均线
    ma120: float                        # 120日均线
    rsi_14: float                       # 14日RSI
    is_holding: bool                    # 是否已持仓
    roe_declined_two_quarters: bool     # ROE连续两季同比下降>20%（预计算）


@dataclass
class Signal:
    code: str
    name: str
    type: str           # "entry" | "exit"
    reason: str         # 触发原因
    price: float
    dividend_yield: float


# ── 信号阈值 ──
ENTRY_YIELD_PREMIUM = 0.005      # 股息率需超过3年均值+0.5%
ENTRY_RSI_MAX = 50.0             # RSI < 50
ENTRY_MA60_TOLERANCE = 1.02      # 股价在MA60上方2%以内仍算"附近"
EXIT_YIELD_MIN = 0.025           # 股息率 < 2.5% 触发出场


def generate_signals(stocks: list[StockSignalData]) -> list[Signal]:
    """生成入场和出场信号。"""
    signals = []
    for s in stocks:
        if s.is_holding:
            signal = _check_exit(s)
        else:
            signal = _check_entry(s)
        if signal:
            signals.append(signal)
    return signals


def _check_entry(s: StockSignalData) -> Signal | None:
    """入场信号：估值条件 AND 技术条件同时满足。"""
    valuation_ok = s.current_dividend_yield >= s.avg_dividend_yield_3y + ENTRY_YIELD_PREMIUM
    price_near_ma60 = s.current_price <= s.ma60 * ENTRY_MA60_TOLERANCE
    rsi_ok = s.rsi_14 < ENTRY_RSI_MAX
    technical_ok = price_near_ma60 and rsi_ok

    if valuation_ok and technical_ok:
        return Signal(
            code=s.code,
            name=s.name,
            type="entry",
            reason=f"股息率{s.current_dividend_yield:.1%} ≥ 3年均值{s.avg_dividend_yield_3y:.1%}+0.5%，"
                   f"价格接近MA60，RSI={s.rsi_14:.0f}",
            price=s.current_price,
            dividend_yield=s.current_dividend_yield,
        )
    return None


def _check_exit(s: StockSignalData) -> Signal | None:
    """出场信号：估值过低 OR 基本面恶化 OR 技术破位（任一触发）。"""
    if s.current_dividend_yield < EXIT_YIELD_MIN:
        return Signal(
            code=s.code,
            name=s.name,
            type="exit",
            reason=f"股息率{s.current_dividend_yield:.1%} < {EXIT_YIELD_MIN:.1%}，估值过高",
            price=s.current_price,
            dividend_yield=s.current_dividend_yield,
        )
    if s.roe_declined_two_quarters:
        return Signal(
            code=s.code,
            name=s.name,
            type="exit",
            reason="ROE连续两季同比下降>20%，基本面恶化",
            price=s.current_price,
            dividend_yield=s.current_dividend_yield,
        )
    if s.current_price < s.ma120:
        return Signal(
            code=s.code,
            name=s.name,
            type="exit",
            reason=f"股价{s.current_price:.2f}跌破MA120({s.ma120:.2f})，技术破位",
            price=s.current_price,
            dividend_yield=s.current_dividend_yield,
        )
    return None
