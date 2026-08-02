"""Benchmark — 基准策略。

支持两种基准：
1. 买入持有 — 等权买入标的池所有股票，持有不卖
2. 沪深300 — 全仓买入沪深300指数，持有不动
"""
from src.backtest.engine import BacktestEngine, DailyBar, BacktestResult, BacktestSignal


def run_benchmark(
    bars: dict[str, list[DailyBar]],
    initial_capital: float = 1_000_000,
) -> BacktestResult:
    """运行买入持有基准。

    在第一个交易日等权买入所有股票，持有不卖。
    """
    if not bars:
        return BacktestResult(initial_capital=initial_capital)

    # 找到第一个交易日
    first_date = min(
        bar.date for code_bars in bars.values() for bar in code_bars
    )

    # 为每只股票生成入场信号
    signals = [
        BacktestSignal(date=first_date, code=code, type="entry")
        for code in bars
    ]

    # 基准买入所有股票，不限持仓数
    num_stocks = len(bars)
    engine = BacktestEngine(initial_capital=initial_capital, max_positions=num_stocks)
    return engine.run(bars, signals)


def run_csi300_benchmark(
    index_bars: list[DailyBar],
    initial_capital: float = 1_000_000,
) -> BacktestResult:
    """运行沪深300买入持有基准。

    在第一个交易日全仓买入指数，持有不卖。
    index_bars: 沪深300指数的日线数据（代码固定为 sh000300）
    """
    if not index_bars:
        return BacktestResult(initial_capital=initial_capital)

    first_date = index_bars[0].date
    first_price = index_bars[0].price
    if first_price <= 0:
        return BacktestResult(initial_capital=initial_capital)

    # 计算买入份额（忽略最小交易单位，指数投资可精确到小数）
    shares = initial_capital / first_price

    # 跟踪组合价值
    peak_value = initial_capital
    max_drawdown = 0.0

    for bar in index_bars:
        portfolio_value = shares * bar.price
        if portfolio_value > peak_value:
            peak_value = portfolio_value
        drawdown = (peak_value - portfolio_value) / peak_value if peak_value > 0 else 0
        if drawdown > max_drawdown:
            max_drawdown = drawdown

    final_value = shares * index_bars[-1].price
    total_return_pct = (final_value - initial_capital) / initial_capital * 100

    return BacktestResult(
        trades=[],
        final_value=final_value,
        total_dividends=0.0,
        total_return_pct=total_return_pct,
        max_drawdown_pct=max_drawdown * 100,
        initial_capital=initial_capital,
    )
