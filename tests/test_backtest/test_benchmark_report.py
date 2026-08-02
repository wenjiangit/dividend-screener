"""Benchmark & Report tests — 验证买入持有基准和报告生成。

测试 seam:
  - src.backtest.benchmark.run_benchmark()
  - src.backtest.report.format_report()
"""
import pytest
from src.backtest.engine import DailyBar, BacktestResult, Trade
from src.backtest.benchmark import run_benchmark
from src.backtest.report import format_report


def make_bar(date: str, price: float, dividend: float = 0.0) -> DailyBar:
    return DailyBar(date=date, price=price, dividend=dividend)


class TestBenchmark:
    """买入持有基准：每年初等权买入，持有不卖。"""

    def test_benchmark_buys_all_stocks_on_day1(self):
        """基准在第一天买入所有股票"""
        bars = {
            "sh600036": [make_bar("2023-01-03", 10.0), make_bar("2023-01-04", 11.0)],
            "sh601919": [make_bar("2023-01-03", 15.0), make_bar("2023-01-04", 16.0)],
        }
        result = run_benchmark(bars, initial_capital=100000)
        # 第一天应该买入 2 只
        buy_trades = [t for t in result.trades if t.action == "buy"]
        assert len(buy_trades) == 2

    def test_benchmark_no_sell_trades(self):
        """基准只买不卖"""
        bars = {
            "sh600036": [make_bar("2023-01-03", 10.0), make_bar("2023-01-04", 11.0)],
        }
        result = run_benchmark(bars, initial_capital=100000)
        sell_trades = [t for t in result.trades if t.action == "sell"]
        assert len(sell_trades) == 0

    def test_benchmark_dividends_collected(self):
        """基准也收集分红"""
        bars = {
            "sh600036": [
                make_bar("2023-01-03", 10.0),
                make_bar("2023-01-04", 10.0, dividend=0.5),
            ],
        }
        result = run_benchmark(bars, initial_capital=100000)
        assert result.total_dividends > 0

    def test_benchmark_returns_positive_when_prices_rise(self):
        """价格上涨 → 基准收益为正"""
        bars = {
            "sh600036": [make_bar("2023-01-03", 10.0), make_bar("2023-01-04", 12.0)],
        }
        result = run_benchmark(bars, initial_capital=100000)
        assert result.total_return_pct > 0


class TestReport:
    """回测报告格式化。"""

    def test_report_contains_strategy_and_benchmark(self):
        """报告应包含策略和基准两列对比"""
        strategy = BacktestResult(
            trades=[], final_value=105000, total_dividends=3000,
            total_return_pct=5.0, max_drawdown_pct=8.0, initial_capital=100000,
        )
        benchmark = BacktestResult(
            trades=[], final_value=103000, total_dividends=2500,
            total_return_pct=3.0, max_drawdown_pct=5.0, initial_capital=100000,
        )
        report = format_report(strategy, benchmark)
        assert "策略" in report
        assert "基准" in report

    def test_report_shows_return_comparison(self):
        """报告应显示收益率对比"""
        strategy = BacktestResult(
            total_return_pct=5.0, max_drawdown_pct=8.0,
            total_dividends=3000, final_value=105000, initial_capital=100000,
        )
        benchmark = BacktestResult(
            total_return_pct=3.0, max_drawdown_pct=5.0,
            total_dividends=2500, final_value=103000, initial_capital=100000,
        )
        report = format_report(strategy, benchmark)
        assert "5.0" in report
        assert "3.0" in report

    def test_report_shows_verdict_when_strategy_wins(self):
        """策略跑赢基准时报告应显示跑赢"""
        strategy = BacktestResult(
            total_return_pct=8.0, max_drawdown_pct=10.0,
            total_dividends=4000, final_value=108000, initial_capital=100000,
        )
        benchmark = BacktestResult(
            total_return_pct=5.0, max_drawdown_pct=12.0,
            total_dividends=3000, final_value=105000, initial_capital=100000,
        )
        report = format_report(strategy, benchmark)
        assert "跑赢" in report

    def test_report_shows_verdict_when_strategy_loses(self):
        """策略跑输基准时报告应显示跑输"""
        strategy = BacktestResult(
            total_return_pct=2.0, max_drawdown_pct=15.0,
            total_dividends=2000, final_value=102000, initial_capital=100000,
        )
        benchmark = BacktestResult(
            total_return_pct=5.0, max_drawdown_pct=10.0,
            total_dividends=3000, final_value=105000, initial_capital=100000,
        )
        report = format_report(strategy, benchmark)
        assert "跑输" in report
