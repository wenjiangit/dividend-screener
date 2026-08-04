"""PercentileSignal — 分位数策略信号生成器。

与回测 run_real.py 第 4 轮逻辑完全对齐：
- 入场：股息率分位数 ≥ 80 AND 绝对股息率 ≥ 3.5% AND 冷却期已过
- 出场：股息率分位数 < 20 AND 绝对股息率 < 3.0% AND 超过最小持仓期

纯估值驱动，不使用任何技术指标（MA/RSI）。
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional


# ── 阈值 ──
ENTRY_PERCENTILE = 80         # 股息率 ≥ 80 分位 → 买入
EXIT_PERCENTILE = 20          # 股息率 < 20 分位 → 卖出
ENTRY_YIELD_MIN = 0.035       # 入场绝对底线：股息率 ≥ 3.5%
EXIT_YIELD_MAX = 0.025        # 出场绝对底线：股息率 < 2.5% → 全卖
PERCENTILE_WINDOW = 750       # 分位数窗口（约 3 年交易日）
DPS_GROWTH_EXIT_BLOCK = 0.10  # DPS CAGR ≥ 10% → 阻止出场（保护赢家）
RISK_PREMIUM = 0.01            # 入场风险溢价：国债 + 1%


def get_thresholds(risk_free_rate: float | None = None) -> tuple[float, float]:
    """获取利率联动的入场/出场股息率阈值。

    risk_free_rate: 十年期国债收益率（如 0.03 = 3%）。None 则回退默认值。

    返回 (entry_min, exit_max):
      - entry_min = risk_free_rate + 1%（风险溢价）
      - exit_max  = risk_free_rate（与国债打平即无持有理由）
    """
    if risk_free_rate is None:
        return (ENTRY_YIELD_MIN, EXIT_YIELD_MAX)
    return (risk_free_rate + RISK_PREMIUM, risk_free_rate)


@dataclass
class PercentileSignal:
    code: str
    name: str
    type: str           # "entry" | "exit"
    reason: str
    price: float
    dividend_yield: float
    percentile: float


def calc_percentile(yield_history: list[float], current_yield: float) -> float:
    """计算当前股息率在历史序列中的百分位数（0-100）。"""
    if not yield_history:
        return 50.0
    count_below = sum(1 for y in yield_history if y <= current_yield)
    return count_below / len(yield_history) * 100


def calc_dps_cagr(dividends: list[dict]) -> float:
    """计算每股分红（DPS）的年化复合增长率。

    按除权年份汇总每股现金分红，计算 CAGR。
    需要至少 2 年数据，否则返回 0。

    返回 CAGR 小数（如 0.15 = 15% 年增长）。
    """
    if not dividends:
        return 0.0

    # 按年份汇总 DPS
    year_dps: dict[int, float] = {}
    for div in dividends:
        if div.get("dividendFlag") != "是":
            continue
        ex_date_str = div.get("exDiviDate", "")
        if not ex_date_str or len(ex_date_str) != 8:
            continue
        try:
            year = int(ex_date_str[:4])
        except ValueError:
            continue
        dps = float(div.get("cashDiviRMB", 0)) / 10
        year_dps[year] = year_dps.get(year, 0.0) + dps

    if len(year_dps) < 2:
        return 0.0

    sorted_years = sorted(year_dps.keys())
    first_year = sorted_years[0]
    last_year = sorted_years[-1]
    n_years = last_year - first_year

    if n_years <= 0:
        return 0.0

    first_dps = year_dps[first_year]
    last_dps = year_dps[last_year]

    if first_dps <= 0:
        return 0.0

    # CAGR = (last / first) ^ (1 / n_years) - 1
    cagr = (last_dps / first_dps) ** (1.0 / n_years) - 1.0
    return cagr


def calc_trailing_12m_dividend(dividends: list[dict], current_date: str) -> float:
    """计算近 12 个月每股现金分红（给定日期）。"""
    current = datetime.strptime(current_date, "%Y-%m-%d")
    one_year_ago = current - timedelta(days=365)
    total = 0.0
    for div in dividends:
        if div.get("dividendFlag") != "是":
            continue
        ex_date_str = div.get("exDiviDate", "")
        if not ex_date_str or len(ex_date_str) != 8:
            continue
        try:
            ex_date = datetime.strptime(ex_date_str, "%Y%m%d")
        except ValueError:
            continue
        if one_year_ago <= ex_date <= current:
            total += float(div.get("cashDiviRMB", 0)) / 10
    return total


def build_yield_history(
    kline: list[dict],
    dividends: list[dict],
    window: int = PERCENTILE_WINDOW,
) -> tuple[list[float], float, float]:
    """从 K 线和分红记录构建股息率历史序列。

    返回 (历史股息率列表, 最新股息率, 最新价格)。
    kline: 按时间升序排列的日线数据。
    """
    prices = [bar["last"] for bar in kline]
    dates = [bar["date"] for bar in kline]

    if not prices:
        return [], 0.0, 0.0

    daily_yields: list[float] = []
    for i, date in enumerate(dates):
        price = prices[i]
        trailing_div = calc_trailing_12m_dividend(dividends, date)
        dyield = trailing_div / price if price > 0 else 0.0
        daily_yields.append(dyield)

    # 分位数窗口
    window_start = max(0, len(daily_yields) - window)
    window_yields = daily_yields[window_start:]

    current_yield = daily_yields[-1] if daily_yields else 0.0
    current_price = prices[-1] if prices else 0.0

    return window_yields, current_yield, current_price


def compute_signal_states(
    stocks_data: list[dict],
    holdings: dict[str, dict],
    last_signal_date: dict[str, str] | None = None,
    *,
    risk_free_rate: float | None = None,
    evaluation_date: str | None = None,
) -> list[PercentileSignal]:
    """计算所有股票的分位数信号状态（单一起源，供显示和信号生成共用）。

    返回每只股票的 PercentileSignal：
      - type 为 "entry"/"exit"/"exit_half" → 触发了信号
      - type 为 "" → 未触发信号，reason 含阻塞原因

    与 generate_percentile_signals 逻辑完全一致（含 DPS 增长保护）。

    evaluation_date: 信号评估基准日（YYYY-MM-DD）。None 时用当前时刻
      （实盘）；传入历史日期时，冷却期、持仓天数等以该日为基准（回测回放）。
      trailing 12M 分红窗口由调用方在构建 stocks_data 时按评估日确定。
    """
    states: list[PercentileSignal] = []
    if last_signal_date is None:
        last_signal_date = {}

    entry_min, exit_max = get_thresholds(risk_free_rate)
    eval_dt = datetime.strptime(evaluation_date, "%Y-%m-%d") if evaluation_date else datetime.now()

    for sd in stocks_data:
        code = sd["code"]
        name = sd["name"]
        yield_history = sd.get("yield_history", [])
        current_yield = sd["current_yield"]
        current_price = sd["current_price"]
        is_holding = code in holdings

        if not yield_history or current_yield <= 0:
            continue

        percentile = calc_percentile(yield_history, current_yield)

        if not is_holding:
            # 入场条件
            last_exit_str = last_signal_date.get(code, "")
            cooldown_ok = True
            if last_exit_str:
                try:
                    last_exit = datetime.strptime(last_exit_str, "%Y-%m-%d")
                    cooldown_ok = (eval_dt - last_exit).days >= 10
                except ValueError:
                    pass

            if cooldown_ok and percentile >= ENTRY_PERCENTILE and current_yield >= entry_min:
                states.append(PercentileSignal(
                    code=code, name=name, type="entry",
                    reason=f"股息率{current_yield:.1%}处于{percentile:.0f}分位"
                           f"（≥{ENTRY_PERCENTILE}分位），绝对股息率≥{entry_min:.1%}",
                    price=current_price, dividend_yield=current_yield,
                    percentile=percentile,
                ))
            else:
                blocks = []
                if not cooldown_ok:
                    blocks.append("冷却期")
                if percentile < ENTRY_PERCENTILE:
                    blocks.append(f"分位{percentile:.0f}<{ENTRY_PERCENTILE}")
                if current_yield < entry_min:
                    blocks.append(f"dy{current_yield:.1%}<{entry_min:.1%}")
                states.append(PercentileSignal(
                    code=code, name=name, type="",
                    reason=" | ".join(blocks) if blocks else "等待入场条件",
                    price=current_price, dividend_yield=current_yield,
                    percentile=percentile,
                ))
        else:
            # 出场条件（两级）
            holding_info = holdings[code]
            buy_date_str = holding_info.get("buy_date", "")
            halved = holding_info.get("halved", False)
            min_hold_ok = True
            days_held = 0
            if buy_date_str:
                try:
                    buy_date = datetime.strptime(buy_date_str, "%Y-%m-%d")
                    days_held = (eval_dt - buy_date).days
                    min_hold_ok = days_held >= 20
                except ValueError:
                    pass

            if not min_hold_ok:
                states.append(PercentileSignal(
                    code=code, name=name, type="",
                    reason=f"持仓{days_held}d<20d",
                    price=current_price, dividend_yield=current_yield,
                    percentile=percentile,
                ))
                continue

            # DPS 增长保护
            dividends = sd.get("dividends")
            dps_cagr = 0.0
            if dividends:
                dps_cagr = calc_dps_cagr(dividends)
                if dps_cagr >= DPS_GROWTH_EXIT_BLOCK:
                    states.append(PercentileSignal(
                        code=code, name=name, type="",
                        reason=f"DPS年增{dps_cagr:.0%}≥{DPS_GROWTH_EXIT_BLOCK:.0%}，保护持有",
                        price=current_price, dividend_yield=current_yield,
                        percentile=percentile,
                    ))
                    continue

            # 二级：股息率跌破绝对底线 → 全卖
            if current_yield < exit_max:
                states.append(PercentileSignal(
                    code=code, name=name, type="exit",
                    reason=f"股息率{current_yield:.1%}<{exit_max:.1%}，清仓",
                    price=current_price, dividend_yield=current_yield,
                    percentile=percentile,
                ))
            # 一级：分位走低但股息率还行 → 卖一半锁利
            elif not halved and percentile < EXIT_PERCENTILE:
                states.append(PercentileSignal(
                    code=code, name=name, type="exit_half",
                    reason=f"股息率{current_yield:.1%}分位降至{percentile:.0f}（<{EXIT_PERCENTILE}），卖一半锁利",
                    price=current_price, dividend_yield=current_yield,
                    percentile=percentile,
                ))
            else:
                blocks = []
                if percentile >= EXIT_PERCENTILE:
                    blocks.append(f"分位{percentile:.0f}≥{EXIT_PERCENTILE}")
                if current_yield >= exit_max:
                    blocks.append(f"dy{current_yield:.1%}≥{exit_max:.1%}")
                if halved:
                    blocks.append("已半卖")
                states.append(PercentileSignal(
                    code=code, name=name, type="",
                    reason=" | ".join(blocks) if blocks else "持有中",
                    price=current_price, dividend_yield=current_yield,
                    percentile=percentile,
                ))

    return states


def generate_percentile_signals(
    stocks_data: list[dict],
    holdings: dict[str, dict],
    last_signal_date: dict[str, str] | None = None,
    *,
    risk_free_rate: float | None = None,
    evaluation_date: str | None = None,
) -> list[PercentileSignal]:
    """生成分位数策略信号（仅返回触发信号的结果）。

    内部调用 compute_signal_states，过滤掉无信号的结果。
    evaluation_date 透传给 compute_signal_states（回测回放用）。
    """
    return [s for s in compute_signal_states(
        stocks_data, holdings, last_signal_date,
        risk_free_rate=risk_free_rate, evaluation_date=evaluation_date,
    ) if s.type]
