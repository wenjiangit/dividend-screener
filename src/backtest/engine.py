"""Backtest engine — 交易模拟引擎。

纯逻辑模块：接收日线数据和预计算信号，模拟买卖交易，
跟踪持仓、现金、分红和手续费，输出回测结果。
"""
from dataclasses import dataclass, field
from typing import Optional


# ── 交易成本 ──
COMMISSION_RATE = 0.00025    # 佣金 0.025%（双边）
STAMP_DUTY_RATE = 0.0005     # 印花税 0.05%（卖出单边）
MAX_POSITIONS = 8            # 最大持仓数（等权分散）


@dataclass
class DailyBar:
    """单只股票单日数据。"""
    date: str
    price: float
    dividend: float = 0.0    # 每股分红（当日除权时）


@dataclass
class BacktestSignal:
    """预计算的交易信号。"""
    date: str
    code: str
    type: str                # "entry" | "exit"


@dataclass
class Trade:
    """一笔交易记录。"""
    date: str
    code: str
    action: str              # "buy" | "sell"
    price: float
    shares: int
    cost: float              # 交易成本


@dataclass
class BacktestResult:
    """回测结果。"""
    trades: list[Trade] = field(default_factory=list)
    final_value: float = 0.0
    total_dividends: float = 0.0
    total_return_pct: float = 0.0
    max_drawdown_pct: float = 0.0
    initial_capital: float = 0.0


class BacktestEngine:
    """回测引擎：模拟信号驱动的交易。"""

    def __init__(self, initial_capital: float = 1_000_000, max_positions: int = MAX_POSITIONS,
                 slippage_rate: float = 0.0):
        self.initial_capital = initial_capital
        self.max_positions = max_positions
        self.slippage_rate = slippage_rate

    def run(
        self,
        bars: dict[str, list[DailyBar]],
        signals: list[BacktestSignal],
    ) -> BacktestResult:
        """执行回测。

        bars: {code: [DailyBar, ...]} 每只股票的日线序列
        signals: 按 date 排序的信号列表
        """
        cash = self.initial_capital
        positions: dict[str, int] = {}  # code -> shares
        trades: list[Trade] = []
        total_dividends = 0.0
        peak_value = self.initial_capital
        max_drawdown = 0.0
        last_price: dict[str, float] = {}  # code -> 最后已知价，停牌/缺 bar 日前向填充

        # 按日期索引信号
        signal_map: dict[str, list[BacktestSignal]] = {}
        for sig in signals:
            signal_map.setdefault(sig.date, []).append(sig)

        # 收集所有日期并排序
        all_dates: set[str] = set()
        for code_bars in bars.values():
            for bar in code_bars:
                all_dates.add(bar.date)
        sorted_dates = sorted(all_dates)

        # 按日期索引行情
        price_map: dict[str, dict[str, DailyBar]] = {}  # date -> code -> bar
        for code, code_bars in bars.items():
            for bar in code_bars:
                price_map.setdefault(bar.date, {})[code] = bar

        for date in sorted_dates:
            day_bars = price_map.get(date, {})

            # 1. 处理分红
            for code, shares in positions.items():
                bar = day_bars.get(code)
                if bar and bar.dividend > 0:
                    div = bar.dividend * shares
                    cash += div
                    total_dividends += div

            # 2. 处理信号
            day_signals = signal_map.get(date, [])
            for sig in day_signals:
                bar = day_bars.get(sig.code)
                if not bar:
                    continue

                if sig.type == "entry" and sig.code not in positions:
                    if len(positions) >= self.max_positions:
                        continue
                    # 等权买入（含滑点：成交价 = 报价 × (1+滑点)）
                    buy_price = bar.price * (1 + self.slippage_rate)
                    buy_amount = self.initial_capital / self.max_positions
                    if cash < buy_amount:
                        buy_amount = cash
                    shares = int(buy_amount / buy_price)
                    if shares <= 0:
                        continue
                    cost = shares * buy_price * COMMISSION_RATE
                    cash -= shares * buy_price + cost
                    positions[sig.code] = shares
                    trades.append(Trade(date, sig.code, "buy", buy_price, shares, cost))

                elif sig.type == "exit" and sig.code in positions:
                    shares = positions.pop(sig.code)
                    sell_price = bar.price * (1 - self.slippage_rate)
                    proceeds = shares * sell_price
                    cost = proceeds * (COMMISSION_RATE + STAMP_DUTY_RATE)
                    cash += proceeds - cost
                    trades.append(Trade(date, sig.code, "sell", sell_price, shares, cost))

                elif sig.type == "exit_half" and sig.code in positions:
                    current_shares = positions[sig.code]
                    sell_shares = current_shares // 2
                    sell_price = bar.price * (1 - self.slippage_rate)
                    if sell_shares <= 0:
                        sell_shares = current_shares
                        positions.pop(sig.code)
                    else:
                        positions[sig.code] = current_shares - sell_shares
                    proceeds = sell_shares * sell_price
                    cost = proceeds * (COMMISSION_RATE + STAMP_DUTY_RATE)
                    cash += proceeds - cost
                    trades.append(Trade(date, sig.code, "sell_half", sell_price, sell_shares, cost))

            # 3. 计算组合价值（停牌/缺 bar 日用最后已知价前向填充，避免净值被低估）
            portfolio_value = cash
            for code, shares in positions.items():
                bar = day_bars.get(code)
                if bar:
                    last_price[code] = bar.price
                portfolio_value += shares * last_price.get(code, 0)

            # 4. 跟踪最大回撤
            if portfolio_value > peak_value:
                peak_value = portfolio_value
            drawdown = (peak_value - portfolio_value) / peak_value if peak_value > 0 else 0
            if drawdown > max_drawdown:
                max_drawdown = drawdown

        # 最终价值（用最后一天的行情）
        final_value = cash
        last_bars = price_map.get(sorted_dates[-1], {}) if sorted_dates else {}
        for code, shares in positions.items():
            bar = last_bars.get(code)
            if bar:
                final_value += shares * bar.price
            else:
                # 用最后一根可用 bar
                code_bars = bars.get(code, [])
                if code_bars:
                    final_value += shares * code_bars[-1].price

        total_return_pct = (final_value - self.initial_capital) / self.initial_capital * 100

        return BacktestResult(
            trades=trades,
            final_value=final_value,
            total_dividends=total_dividends,
            total_return_pct=total_return_pct,
            max_drawdown_pct=max_drawdown * 100,
            initial_capital=self.initial_capital,
        )
