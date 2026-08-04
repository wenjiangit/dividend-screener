"""Backtest engine tests — 验证交易模拟逻辑。

测试 seam: src.backtest.engine.BacktestEngine
输入: 股票日线数据 + 预计算信号
输出: 回测结果（总收益、分红、最大回撤、交易记录）
"""
import pytest
from src.backtest.engine import BacktestEngine, DailyBar, BacktestSignal, BacktestResult


def make_bar(date: str, price: float, dividend: float = 0.0, **kw) -> DailyBar:
    """造一根日线 K 线。"""
    return DailyBar(date=date, price=price, dividend=dividend, **kw)


def make_signal(date: str, code: str, stype: str) -> BacktestSignal:
    return BacktestSignal(date=date, code=code, type=stype)


class TestBasicTrading:
    """基本买卖模拟。"""

    def test_buy_signal_opens_position(self):
        """入场信号 → 买入"""
        bars = {
            "sh600036": [
                make_bar("2023-01-03", 10.0),
                make_bar("2023-01-04", 10.5),
            ]
        }
        signals = [make_signal("2023-01-04", "sh600036", "entry")]
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals)
        assert len(result.trades) == 1
        assert result.trades[0].action == "buy"
        assert result.trades[0].code == "sh600036"

    def test_exit_signal_closes_position(self):
        """出场信号 → 卖出"""
        bars = {
            "sh600036": [
                make_bar("2023-01-03", 10.0),
                make_bar("2023-01-04", 10.5),
                make_bar("2023-01-05", 11.0),
            ]
        }
        signals = [
            make_signal("2023-01-03", "sh600036", "entry"),
            make_signal("2023-01-05", "sh600036", "exit"),
        ]
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals)
        actions = [t.action for t in result.trades]
        assert actions == ["buy", "sell"]

    def test_no_signal_no_trade(self):
        """无信号 → 无交易"""
        bars = {"sh600036": [make_bar("2023-01-03", 10.0)]}
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals=[])
        assert len(result.trades) == 0


class TestPortfolioValue:
    """组合价值计算。"""

    def test_initial_value_equals_capital(self):
        bars = {"sh600036": [make_bar("2023-01-03", 10.0)]}
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals=[])
        assert result.final_value == 100000

    def test_value_after_buy(self):
        """买入后总价值 = 现金 + 持仓市值（扣除手续费）"""
        bars = {
            "sh600036": [
                make_bar("2023-01-03", 10.0),
                make_bar("2023-01-04", 10.0),
            ]
        }
        signals = [make_signal("2023-01-03", "sh600036", "entry")]
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals)
        # 买入花了 50000（等权 2 只的半仓，但这里只有 1 只，全仓）
        # 实际：初始 100000，买入 10000 股 * 10 元 = 100000，手续费 100000*0.00025=25
        # 但等权分散策略应该是 5-8 只，这里单只应限制仓位
        # 简化：单只信号买入时用 total_capital / max_positions
        assert result.final_value < 100000  # 扣了手续费
        assert result.final_value > 99000   # 手续费很小

    def test_dividend_recorded(self):
        """分红到账 → 计入收益"""
        bars = {
            "sh600036": [
                make_bar("2023-01-03", 10.0, dividend=0.0),
                make_bar("2023-01-04", 10.0, dividend=0.5),  # 每股分红 0.5
                make_bar("2023-01-05", 10.0, dividend=0.0),
            ]
        }
        signals = [make_signal("2023-01-03", "sh600036", "entry")]
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals)
        assert result.total_dividends > 0


class TestMetrics:
    """回测指标计算。"""

    def test_total_return_calculated(self):
        bars = {
            "sh600036": [
                make_bar("2023-01-03", 10.0),
                make_bar("2023-01-04", 11.0),  # 涨 10%
            ]
        }
        signals = [make_signal("2023-01-03", "sh600036", "entry")]
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals)
        assert result.total_return_pct > 0  # 有盈利

    def test_max_drawdown_calculated(self):
        """先涨后跌 → 最大回撤为正"""
        bars = {
            "sh600036": [
                make_bar("2023-01-03", 10.0),
                make_bar("2023-01-04", 12.0),  # 涨到 12
                make_bar("2023-01-05", 9.0),   # 跌到 9
                make_bar("2023-01-06", 8.0),   # 继续跌
            ]
        }
        signals = [make_signal("2023-01-03", "sh600036", "entry")]
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals)
        assert result.max_drawdown_pct > 0

    def test_max_drawdown_zero_when_no_loss(self):
        """持续上涨 → 最大回撤接近 0（仅手续费微小回撤）"""
        bars = {
            "sh600036": [
                make_bar("2023-01-03", 10.0),
                make_bar("2023-01-04", 11.0),
                make_bar("2023-01-05", 12.0),
            ]
        }
        signals = [make_signal("2023-01-03", "sh600036", "entry")]
        engine = BacktestEngine(initial_capital=100000)
        result = engine.run(bars, signals)
        # 买入手续费导致 < 0.01% 的微小回撤，可忽略
        assert result.max_drawdown_pct < 0.01


class TestSlippage:
    """滑点参数:买卖成交价偏离报价。"""

    def test_slippage_zero_unchanged(self):
        """滑点=0 时,买入成交价=报价(行为不变)。"""
        bars = {"sh600036": [make_bar("2023-01-03", 10.0), make_bar("2023-01-04", 10.0)]}
        signals = [make_signal("2023-01-03", "sh600036", "entry")]
        engine = BacktestEngine(initial_capital=100000, slippage_rate=0.0)
        result = engine.run(bars, signals)
        assert result.trades[0].price == 10.0

    def test_slippage_raises_buy_price(self):
        """滑点>0 时,买入成交价 > 报价(成本增加)。"""
        bars = {"sh600036": [make_bar("2023-01-03", 10.0), make_bar("2023-01-04", 10.0)]}
        signals = [make_signal("2023-01-03", "sh600036", "entry")]
        engine = BacktestEngine(initial_capital=100000, slippage_rate=0.01)
        result = engine.run(bars, signals)
        assert result.trades[0].price == pytest.approx(10.1)  # 10 * 1.01

    def test_slippage_lowers_sell_price(self):
        """滑点>0 时,卖出成交价 < 报价(收入减少)。"""
        bars = {"sh600036": [
            make_bar("2023-01-03", 10.0), make_bar("2023-01-04", 10.0), make_bar("2023-01-05", 10.0)
        ]}
        signals = [
            make_signal("2023-01-03", "sh600036", "entry"),
            make_signal("2023-01-05", "sh600036", "exit"),
        ]
        engine = BacktestEngine(initial_capital=100000, slippage_rate=0.01)
        result = engine.run(bars, signals)
        sell = [t for t in result.trades if t.action == "sell"][0]
        assert sell.price == pytest.approx(9.9)  # 10 * 0.99

    def test_slippage_reduces_final_value(self):
        """滑点>0 时,最终价值低于无滑点(双向成本增加)。"""
        bars = {"sh600036": [make_bar("2023-01-03", 10.0), make_bar("2023-01-04", 11.0)]}
        signals = [make_signal("2023-01-03", "sh600036", "entry")]
        no_slip = BacktestEngine(initial_capital=100000, slippage_rate=0.0).run(bars, signals)
        with_slip = BacktestEngine(initial_capital=100000, slippage_rate=0.02).run(bars, signals)
        assert with_slip.final_value < no_slip.final_value
