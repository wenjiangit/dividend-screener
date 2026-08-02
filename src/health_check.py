"""HealthCheck — 股息陷阱检测增强。

检测三类隐性风险：
1. 借债分红：经营现金流为负但仍维持分红
2. 一次性特别股息：最新年分红大幅超出历史均值
3. 分红率渐进恶化：分红率连续多年持续攀升
"""
from dataclasses import dataclass
from src.percentile_signal import calc_dps_cagr


@dataclass
class HealthWarning:
    detected: bool
    reason: str = ""


# ═══════════════════════════════════════════════════════════════
# 1. 借债分红检测
# ═══════════════════════════════════════════════════════════════

def detect_borrow_to_pay(
    cashflows: list[dict],
    dividends: list[dict],
    *,
    consecutive_years: int = 2,
) -> HealthWarning:
    """检测借债分红：经营现金流持续为负但分红未中断。

    cashflows: 按日期降序排列的现金流量表数据
    dividends: 分红记录列表
    consecutive_years: 连续多少年现金流为负才触发警告（默认 2）
    """
    if not cashflows or not dividends:
        return HealthWarning(detected=False)

    # 提取有效分红的年份
    div_years: set[int] = set()
    for div in dividends:
        if div.get("dividendFlag") != "是":
            continue
        ex_date_str = div.get("exDiviDate", "")
        if not ex_date_str or len(ex_date_str) != 8:
            continue
        try:
            div_years.add(int(ex_date_str[:4]))
        except ValueError:
            continue

    # 按年份取现金流 TTM
    cf_by_year: dict[int, float] = {}
    for cf in cashflows:
        date_str = cf.get("_date", "")
        if len(date_str) < 4:
            continue
        year = int(date_str[:4])
        val = float(cf.get("NetOperateCashFlowTTM", 0) or 0)
        if year not in cf_by_year:
            cf_by_year[year] = val

    # 找到最近 N 年，看是否连续负现金流
    sorted_years = sorted(cf_by_year.keys(), reverse=True)
    negative_streak = 0
    for year in sorted_years:
        if cf_by_year.get(year, 0) < 0:
            negative_streak += 1
        else:
            break

    if negative_streak >= consecutive_years:
        # 确认这些年份里公司仍在分红
        recent_neg_years = [y for y in sorted_years[:negative_streak]
                            if cf_by_year.get(y, 0) < 0]
        paying_years = div_years & set(recent_neg_years)
        if paying_years:
            return HealthWarning(
                detected=True,
                reason=f"经营现金流连续{negative_streak}年为负，"
                       f"但仍维持分红（{', '.join(str(y) for y in sorted(paying_years))}），"
                       f"可能借债/融资分红",
            )

    return HealthWarning(detected=False)


# ═══════════════════════════════════════════════════════════════
# 2. 一次性特别股息检测
# ═══════════════════════════════════════════════════════════════

def detect_one_time_special_dividend(
    dividends: list[dict],
    *,
    spike_ratio: float = 2.0,
    min_history_years: int = 3,
) -> HealthWarning:
    """检测一次性特别股息：最新年 DPS 大幅超出历史均值。

    spike_ratio: 最新年 DPS / 历史年均值 > 此阈值时触发（默认 2x）
    min_history_years: 至少需要多少年数据（默认 3）
    """
    if not dividends:
        return HealthWarning(detected=False)

    # 按年汇总 DPS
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

    sorted_years = sorted(year_dps.keys())
    if len(sorted_years) < min_history_years:
        return HealthWarning(detected=False)

    # 最新年 vs 历史年（排除最新年）
    latest_year = sorted_years[-1]
    latest_dps = year_dps[latest_year]
    historical_years = sorted_years[:-1]
    historical_dps = [year_dps[y] for y in historical_years]
    avg_historical = sum(historical_dps) / len(historical_dps)

    if avg_historical <= 0:
        return HealthWarning(detected=False)

    ratio = latest_dps / avg_historical
    if ratio >= spike_ratio:
        # 豁免：如果 DPS 在持续高增长（CAGR ≥ 10%），
        # 且最新年相对上一年的跳跃不异常（≤ 2x 上年），
        # 则高分红是增长趋势而非一次性事件
        cagr = calc_dps_cagr(dividends)
        prev_year = sorted_years[-2]
        prev_dps = year_dps[prev_year]
        yoy_ratio = latest_dps / prev_dps if prev_dps > 0 else 999
        if cagr >= 0.10 and yoy_ratio <= 2.0:
            return HealthWarning(detected=False)

        return HealthWarning(
            detected=True,
            reason=f"最新年每股分红 {latest_dps:.2f} 是近{len(historical_years)}年均值"
                   f" {avg_historical:.2f} 的 {ratio:.1f} 倍，"
                   f"可能含一次性特别股息/资产出售收益",
        )

    return HealthWarning(detected=False)


# ═══════════════════════════════════════════════════════════════
# 3. 分红率渐进恶化检测
# ═══════════════════════════════════════════════════════════════

def detect_payout_deterioration(
    payouts: list[dict],
    *,
    consecutive_years: int = 3,
) -> HealthWarning:
    """检测分红率渐进恶化：连续 N 年持续攀升。

    payouts: 按日期降序排列的分红率数据，每个含 _date 和 payout_ratio
    consecutive_years: 连续攀升多少年触发警告（默认 3）
    """
    if not payouts or len(payouts) < consecutive_years:
        return HealthWarning(detected=False)

    # 按年份取分红率（同一多年份取第一期）
    year_payout: dict[int, float] = {}
    for p in payouts:
        date_str = p.get("_date", "")
        if len(date_str) < 4:
            continue
        year = int(date_str[:4])
        val = float(p.get("payout_ratio", 0) or 0)
        if val <= 0:
            continue
        if year not in year_payout:
            year_payout[year] = val

    if len(year_payout) < consecutive_years:
        return HealthWarning(detected=False)

    # 按年份升序排列
    sorted_years = sorted(year_payout.keys())
    recent = sorted_years[-consecutive_years:]

    # 检查是否连续攀升
    is_rising = True
    for i in range(1, len(recent)):
        if year_payout[recent[i]] <= year_payout[recent[i - 1]]:
            is_rising = False
            break

    if is_rising:
        latest = year_payout[recent[-1]]
        earliest = year_payout[recent[0]]
        return HealthWarning(
            detected=True,
            reason=f"分红率连续{consecutive_years}年攀升"
                   f"（{recent[0]}: {earliest:.0%} → {recent[-1]}: {latest:.0%}），"
                   f"分红可持续性在下降",
        )

    return HealthWarning(detected=False)
