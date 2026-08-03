"""DailyHealth — 每日扫描基本面快速体检。

包含 quick_health_check 和增强体检整合逻辑。
"""
from dataclasses import dataclass

from src.data_pipeline import fetch_batch_quotes, fetch_batch_finance
from src.health_check import (
    detect_borrow_to_pay,
    detect_one_time_special_dividend,
    detect_payout_deterioration,
)
from src.percentile_signal import calc_trailing_12m_dividend


@dataclass
class HealthCheck:
    """快速体检结果。"""
    passed: bool
    warnings: list[str]


def quick_health_check(
    codes: list[str],
    quotes: dict | None = None,
    lrb_data: dict | None = None,
) -> dict[str, HealthCheck]:
    """对标的池做快速基本面体检。

    检查项：
    1. ROE 是否突然转负或暴跌 50%+
    2. 股息率是否异常飙升（> 10% → 股价崩盘陷阱）

    quotes/lrb_data: 可选，传入已获取的数据避免重复调用 API。
    返回 {code: HealthCheck}。
    """
    if quotes is None:
        quotes = fetch_batch_quotes(codes)
    if lrb_data is None:
        lrb_data = fetch_batch_finance(codes, "lrb", num=5)

    results: dict[str, HealthCheck] = {}

    for code in codes:
        warnings: list[str] = []
        quote = quotes.get(code, {})
        lrb = lrb_data.get(code, [])

        # 检查 1: ROE 相关——净利润是否突然恶化
        if len(lrb) >= 5:
            current_q_np = float(lrb[0].get("NPParentCompanyOwners_Q", 0) or 0)
            current_date = lrb[0].get("_date", "")
            prev_year_idx = None
            for j in range(1, len(lrb)):
                if lrb[j].get("_date", "")[:4] == str(int(current_date[:4]) - 1):
                    prev_year_idx = j
                    break
            if prev_year_idx is None and len(lrb) >= 5:
                prev_year_idx = 4

            if prev_year_idx:
                prev_q_np = float(lrb[prev_year_idx].get("NPParentCompanyOwners_Q", 0) or 0)
                if prev_q_np > 0:
                    if current_q_np <= 0:
                        warnings.append(f"单季净利润转负（{current_q_np/1e8:.1f}亿）")
                    elif current_q_np < prev_q_np * 0.5:
                        warnings.append(f"单季净利润同比降{100 - current_q_np/prev_q_np*100:.0f}%")

            ttm_current = float(lrb[0].get("NPParentCompanyOwnersTTM", 0) or 0)
            ttm_prev = float(lrb[4].get("NPParentCompanyOwnersTTM", 0) or 0) if len(lrb) >= 5 else 0
            if ttm_prev > 0 and ttm_current < ttm_prev * 0.5:
                warnings.append(f"TTM净利润同比降{100 - ttm_current/ttm_prev*100:.0f}%")

        # 检查 2: 股息率异常飙升
        current_dy = quote.get("dividend_yield", 0)
        if current_dy > 0.10:
            warnings.append(f"股息率{current_dy:.1%}异常偏高，可能股价暴跌")

        results[code] = HealthCheck(
            passed=len(warnings) == 0,
            warnings=warnings,
        )

    return results


def run_enhanced_health_checks(
    scan_codes: list[str],
    health: dict[str, HealthCheck],
    quotes_all: dict,
    dividends: dict,
    lrb_multi: dict,
) -> dict[str, HealthCheck]:
    """执行增强体检：借债分红、一次性特别股息、分红率恶化。

    health: 已有的 quick_health_check 结果，会被就地更新。
    xjll_data: 从外部传入以避免重复获取。
    """
    from src.data_pipeline import fetch_batch_finance

    xjll_data = fetch_batch_finance(scan_codes, "xjll", num=5)

    for code in scan_codes:
        hc = health.get(code, HealthCheck(True, []))
        div_list = dividends.get(code, [])
        cf_data = xjll_data.get(code, [])
        lr_data = lrb_multi.get(code, [])
        quote = quotes_all.get(code, {})

        # 借债分红
        bp = detect_borrow_to_pay(cf_data, div_list)
        if bp.detected:
            hc.warnings.append(bp.reason)
            hc.passed = False

        # 一次性特别股息
        sp = detect_one_time_special_dividend(div_list)
        if sp.detected:
            hc.warnings.append(sp.reason)
            hc.passed = False

        # 分红率渐进恶化
        payouts = []
        for lr in lr_data:
            date_str = lr.get("_date", "")
            if len(date_str) < 4:
                continue
            net_profit_ttm = float(lr.get("NPParentCompanyOwnersTTM", 0) or 0)
            total_shares = float(quote.get("total_shares", 0) or 0)
            if net_profit_ttm <= 0 or total_shares <= 0:
                continue
            period_dps = calc_trailing_12m_dividend(div_list, date_str)
            payout_ratio = (period_dps * total_shares) / net_profit_ttm
            if payout_ratio > 0:
                payouts.append({"_date": date_str, "payout_ratio": payout_ratio})
        pd = detect_payout_deterioration(payouts)
        if pd.detected:
            hc.warnings.append(pd.reason)
            hc.passed = False

        health[code] = hc

    return health
