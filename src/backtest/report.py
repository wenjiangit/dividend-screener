"""Report — 回测对比报告生成。

将策略回测结果与买入持有基准对比，输出可读的文本报告。
"""
from src.backtest.engine import BacktestResult


def format_report(strategy: BacktestResult, benchmark: BacktestResult, benchmark_label: str = "基准",
                  bias_notes: list[str] | None = None) -> str:
    """生成策略 vs 基准的对比报告。

    bias_notes: 偏差假设清单,显示在报告头部(供读者判断成绩可信边界)。
    """
    # 判断胜负
    if strategy.total_return_pct > benchmark.total_return_pct:
        verdict = "跑赢"
        diff = strategy.total_return_pct - benchmark.total_return_pct
    else:
        verdict = "跑输"
        diff = benchmark.total_return_pct - strategy.total_return_pct

    lines = [
        "红利股策略回测报告",
        "=" * 50,
        "",
    ]
    if bias_notes:
        lines.append("偏差假设声明（成绩可信边界）:")
        for note in bias_notes:
            lines.append(f"  - {note}")
        lines.append("")
        lines.append("-" * 50)
        lines.append("")
    lines += [
        f"{'指标':<16} {'策略':>12} {benchmark_label:>16} {'差值':>10}",
        "-" * 50,
        f"{'总收益率':<14} {strategy.total_return_pct:>11.2f}% {benchmark.total_return_pct:>15.2f}% {diff:>9.2f}%",
        f"{'最大回撤':<14} {strategy.max_drawdown_pct:>11.2f}% {benchmark.max_drawdown_pct:>15.2f}% "
        f"{strategy.max_drawdown_pct - benchmark.max_drawdown_pct:>9.2f}%",
        f"{'分红收入':<14} {strategy.total_dividends:>12.0f} {benchmark.total_dividends:>16.0f} "
        f"{strategy.total_dividends - benchmark.total_dividends:>10.0f}",
        f"{'最终市值':<14} {strategy.final_value:>12.0f} {benchmark.final_value:>16.0f} "
        f"{strategy.final_value - benchmark.final_value:>10.0f}",
        f"{'交易次数':<14} {len(strategy.trades):>12} {len(benchmark.trades):>16} "
        f"{len(strategy.trades) - len(benchmark.trades):>10}",
        "",
        "=" * 50,
        f"结论: 策略{verdict}基准 {diff:.2f}%",
    ]

    if verdict == "跑赢":
        lines.append("信号系统有效，入场/出场规则优于无脑持有。")
    else:
        lines.append("信号系统未跑赢买入持有，建议调整参数或改用定投策略。")

    return "\n".join(lines)
