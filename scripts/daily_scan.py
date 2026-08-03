#!/usr/bin/env python3
"""每日扫描脚本：拉取数据 → 基本面快速体检 → 分位数信号检测 → 输出报告。

信号逻辑与回测 run_real.py 第 4 轮完全对齐。
当前为纸面跟踪模式——信号仅供参考，不构成买入建议。

运行: python scripts/daily_scan.py [--send]
  --send  发送邮件通知（不传则仅输出到终端）
"""
import json
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data_pipeline import _run_westock, fetch_batch_dividends, fetch_batch_finance, fetch_batch_quotes
from src.percentile_signal import (
    generate_percentile_signals,
    build_yield_history,
    calc_percentile,
    get_thresholds,
    ENTRY_PERCENTILE,
    EXIT_PERCENTILE,
)
from src.health_check import (
    detect_borrow_to_pay,
    detect_one_time_special_dividend,
    detect_payout_deterioration,
)
from src.notifier import format_signals, send_notification

DATA_DIR = Path(__file__).parent.parent / "data"
POOL_PATH = DATA_DIR / "screened_pool.json"
HOLDINGS_PATH = DATA_DIR / "holdings.json"
SIGNALS_PATH = DATA_DIR / "daily_signals.json"
TRACKING_LOG = DATA_DIR / "signal_tracking.jsonl"


def load_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_holdings() -> dict[str, dict]:
    if not HOLDINGS_PATH.exists():
        return {}
    raw = load_json(HOLDINGS_PATH)
    return {h["code"]: h for h in raw.get("holdings", [])}


# ── P1: 基本面快速体检 ──

@dataclass
class HealthCheck:
    """快速体检结果。"""
    passed: bool
    warnings: list[str]  # 警告信息


def quick_health_check(codes: list[str]) -> dict[str, HealthCheck]:
    """对标的池做快速基本面体检。

    检查项：
    1. ROE 是否突然转负或暴跌 50%+
    2. 股息率是否异常飙升（> 3x 历史均值 → 股价崩了但分红还没砍）

    返回 {code: HealthCheck}。
    """
    quotes = fetch_batch_quotes(codes)
    lrb_data = fetch_batch_finance(codes, "lrb", num=5)

    results: dict[str, HealthCheck] = {}

    for code in codes:
        warnings = []
        quote = quotes.get(code, {})
        lrb = lrb_data.get(code, [])

        # 检查 1: ROE 相关——净利润是否突然恶化
        if len(lrb) >= 5:
            # 最近两个同季度同比
            current_q_np = float(lrb[0].get("NPParentCompanyOwners_Q", 0) or 0)
            # 尝试找去年同期（约 4 个位置之前）
            prev_year_idx = None
            current_date = lrb[0].get("_date", "")
            for j in range(1, len(lrb)):
                if lrb[j].get("_date", "")[:4] == str(int(current_date[:4]) - 1):
                    prev_year_idx = j
                    break
            if prev_year_idx is None and len(lrb) >= 5:
                prev_year_idx = 4  # 回退 4 期作为近似

            if prev_year_idx:
                prev_q_np = float(lrb[prev_year_idx].get("NPParentCompanyOwners_Q", 0) or 0)
                if prev_q_np > 0:
                    if current_q_np <= 0:
                        warnings.append(f"单季净利润转负（{current_q_np/1e8:.1f}亿）")
                    elif current_q_np < prev_q_np * 0.5:
                        warnings.append(f"单季净利润同比降{100 - current_q_np/prev_q_np*100:.0f}%")

            # 检查 TTM 净利润趋势
            ttm_current = float(lrb[0].get("NPParentCompanyOwnersTTM", 0) or 0)
            ttm_prev = float(lrb[4].get("NPParentCompanyOwnersTTM", 0) or 0) if len(lrb) >= 5 else 0
            if ttm_prev > 0 and ttm_current < ttm_prev * 0.5:
                warnings.append(f"TTM净利润同比降{100 - ttm_current/ttm_prev*100:.0f}%")

        # 检查 2: 股息率异常飙升（股价崩盘陷阱）
        current_dy = quote.get("dividend_yield", 0)
        name = quote.get("name", code)
        if current_dy > 0.10:  # 股息率 > 10% 通常意味着股价暴跌
            warnings.append(f"股息率{current_dy:.1%}异常偏高，可能股价暴跌")

        results[code] = HealthCheck(
            passed=len(warnings) == 0,
            warnings=warnings,
        )

    return results


def append_tracking_log(signals: list, health: dict[str, HealthCheck]):
    """追加信号跟踪日志。"""
    entry = {
        "date": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "signals": [
            {
                "code": s.code,
                "name": s.name,
                "type": s.type,
                "price": s.price,
                "dividend_yield": s.dividend_yield,
                "percentile": s.percentile,
                "health_warnings": health.get(s.code, HealthCheck(True, [])).warnings,
            }
            for s in signals
        ],
    }
    with open(TRACKING_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")


def run_daily_scan(send_email: bool = False):
    """执行每日扫描。"""
    today_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"红利股每日扫描 — {today_str}")
    print("📋 纸面跟踪模式 — 信号仅供参考，不构成投资建议")
    print("=" * 60)

    # 1. 加载标的池
    if not POOL_PATH.exists():
        print("⚠️  未找到标的池文件，请先运行 scripts/build_pool.py")
        return

    pool = load_json(POOL_PATH)
    scan_codes = [s["code"] for s in pool]
    pool_code_set = set(scan_codes)

    # 1b. 持仓中有但不在池中的 → 加入扫描（标记为池外）
    holdings = load_holdings()
    grandfathered = set(holdings.keys()) - pool_code_set
    scan_codes = scan_codes + sorted(grandfathered)
    if grandfathered:
        print(f"\n标的池: {len(scan_codes)} 只 + {len(grandfathered)} 只池外持仓")
    else:
        print(f"\n标的池: {len(scan_codes)} 只")

    # 2. 显示持仓
    if holdings:
        print(f"当前持仓: {len(holdings)} 只")
        for code, h in holdings.items():
            in_pool = "✓" if code in pool_code_set else "池外"
            print(f"  [{in_pool}] {code} 买入价:{h.get('buy_price','?')} 日期:{h.get('buy_date','?')}")
    else:
        print("当前持仓: 无（纸面跟踪）")

    # 3. 快速体检
    print("\n🔍 基本面快速体检...")
    health = quick_health_check(scan_codes)
    unhealthy = {c: h for c, h in health.items() if not h.passed}
    if unhealthy:
        print(f"  ⚠️  {len(unhealthy)} 只触发警告:")
        for code, hc in unhealthy.items():
            name = next((s["name"] for s in pool if s["code"] == code), code)
            for w in hc.warnings:
                print(f"    {name}({code}): {w}")
    else:
        print("  全部通过")

    # 4. 加载上次出场日期（冷却期用）
    last_signal_date: dict[str, str] = {}
    if SIGNALS_PATH.exists():
        old_signals = load_json(SIGNALS_PATH)
        for sig in old_signals:
            if sig.get("type") == "exit":
                code = sig["code"]
                date = sig.get("date", "")
                if code not in last_signal_date or date > last_signal_date[code]:
                    last_signal_date[code] = date

    # 4b. 利率联动阈值（TODO: 从外部数据源获取十年期国债收益率）
    risk_free_rate = None  # None = 使用默认硬编码阈值 3.5%/2.5%
    entry_min, exit_max = get_thresholds(risk_free_rate)

    # 5. 计算每只股票的股息率分位数
    print(f"\n{'='*60}")
    if risk_free_rate is not None:
        print(f"  利率联动: 国债{risk_free_rate:.1%} → 入场≥{entry_min:.1%} 出场<{exit_max:.1%}")
    header = f"{'股票':<14} {'股息率':>6} {'分位':>5} {'价格':>7} {'体检':>4} {'信号':>6}  {'说明'}"
    print(header)
    print(f"{'-'*60}")

    dividends = fetch_batch_dividends(scan_codes, years=10, max_workers=3)

    # 3b. 增强体检：借债分红 / 一次性特别股息 / 分红率恶化
    quotes_all = fetch_batch_quotes(scan_codes)
    xjll_data = fetch_batch_finance(scan_codes, "xjll", num=5)
    lrb_multi = fetch_batch_finance(scan_codes, "lrb", num=5)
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

        # 分红率渐进恶化：从 lrb 多期数据计算趋势
        payouts = []
        for lr in lr_data:
            date_str = lr.get("_date", "")
            if len(date_str) < 4:
                continue
            net_profit_ttm = float(lr.get("NPParentCompanyOwnersTTM", 0) or 0)
            total_shares = float(quote.get("total_shares", 0) or 0)
            if net_profit_ttm <= 0 or total_shares <= 0:
                continue
            price = float(quote.get("price", 0))
            dy = float(quote.get("dividend_yield", 0))
            dps = dy * price
            payout_ratio = (dps * total_shares) / net_profit_ttm
            if payout_ratio > 0:
                payouts.append({"_date": date_str, "payout_ratio": payout_ratio})
        pd = detect_payout_deterioration(payouts)
        if pd.detected:
            hc.warnings.append(pd.reason)
            hc.passed = False

        health[code] = hc

    # 构建扫描列表：池内标的 + 池外持仓
    scan_items = []  # [(code, name, in_pool), ...]
    for s in pool:
        scan_items.append((s["code"], s["name"], True))
    for code in grandfathered:
        h = holdings.get(code, {})
        name = h.get("name", code)
        scan_items.append((code, name, False))

    stocks_data = []

    for code, name, in_pool in scan_items:
        div_list = dividends.get(code, [])

        # 获取 K 线（3 年）
        end = datetime.now().strftime("%Y-%m-%d")
        start = f"{datetime.now().year - 3}-01-01"
        raw_kl = _run_westock(
            f"kline {code} --period day --start {start} --end {end}",
            retries=2, validator=lambda r: isinstance(r, list),
        )
        kline = raw_kl if isinstance(raw_kl, list) else []
        if kline:
            kline.reverse()

        yield_history, current_yield, current_price = build_yield_history(kline, div_list)

        if current_yield <= 0:
            print(f"  {'—':>4} {name:<10} {'N/A':>6} {'?':>5} {'?':>7}       {'—':>6}  无股息率数据")
            continue

        percentile = calc_percentile(yield_history, current_yield)
        is_holding = code in holdings

        stocks_data.append({
            "code": code,
            "name": name,
            "yield_history": yield_history,
            "current_yield": current_yield,
            "current_price": current_price,
            "dividends": div_list,
        })

        hc = health.get(code, HealthCheck(True, []))
        health_icon = "✓" if hc.passed else "⚠"

        # 标记池外状态
        pool_tag = "" if in_pool else " [池外]"

        if is_holding:
            hold_info = holdings[code]
            buy_date = hold_info.get("buy_date", "?")
            halved = hold_info.get("halved", False)
            days_held = "?"
            try:
                bd = datetime.strptime(buy_date, "%Y-%m-%d")
                days_held = (datetime.now() - bd).days
            except ValueError:
                pass

            exit_full = current_yield < exit_max
            exit_half = not halved and percentile < EXIT_PERCENTILE
            min_hold_ok = isinstance(days_held, int) and days_held >= 20

            blocks = []
            if not min_hold_ok:
                blocks.append(f"持仓{days_held}d<20d")
            elif exit_full:
                signal_type = "全卖"
            elif exit_half:
                signal_type = "半卖"
            else:
                signal_type = "—"
                if percentile >= EXIT_PERCENTILE:
                    blocks.append(f"分位{percentile:.0f}≥{EXIT_PERCENTILE}")
                if current_yield >= exit_max:
                    blocks.append(f"dy{current_yield:.1%}≥{exit_max:.1%}")
                if halved:
                    blocks.append("已半卖")

            block_str = " | ".join(blocks) if blocks else ""
            halved_str = " [已半卖]" if halved else ""
            print(f"  {signal_type:>4} {name:<10} {current_yield:>5.1%} {percentile:>4.0f} {current_price:>6.2f}  "
                  f"{health_icon:>4}  {signal_type:>4}  持仓{days_held}d{halved_str}{pool_tag} {block_str}")
        else:
            # 池外股票不生成入场信号
            if not in_pool:
                signal_type = "—"
                blocks = ["池外"]
                block_str = " | ".join(blocks)
                print(f"  {signal_type:>4} {name:<10} {current_yield:>5.1%} {percentile:>4.0f} {current_price:>6.2f}  "
                      f"{health_icon:>4}  {signal_type:>4}  {block_str}")
                continue

            last_exit = last_signal_date.get(code, "")
            cooldown_ok = True
            if last_exit:
                try:
                    le = datetime.strptime(last_exit, "%Y-%m-%d")
                    cooldown_ok = (datetime.now() - le).days >= 10
                except ValueError:
                    pass

            pct_ok = percentile >= ENTRY_PERCENTILE
            yield_ok = current_yield >= entry_min
            cool_ok = cooldown_ok

            blocks = []
            if not pct_ok:
                blocks.append(f"分位{percentile:.0f}<{ENTRY_PERCENTILE}")
            if not yield_ok:
                blocks.append(f"dy{current_yield:.1%}<{entry_min:.1%}")
            if not cool_ok:
                blocks.append("冷却期")

            signal_ok = pct_ok and yield_ok and cool_ok
            if signal_ok and not hc.passed:
                signal_type = "⚠入场"
                blocks.append(f"体检:{';'.join(hc.warnings)}")
            elif signal_ok:
                signal_type = "入场"
            else:
                signal_type = "—"

            block_str = " | ".join(blocks) if blocks else ""
            print(f"  {signal_type:>4} {name:<10} {current_yield:>5.1%} {percentile:>4.0f} {current_price:>6.2f}  "
                  f"{health_icon:>4}  {signal_type:>4}  {block_str}")

    # 6. 生成信号（仅体检通过的才作为正式信号）
    signals = generate_percentile_signals(
        stocks_data, holdings, last_signal_date, risk_free_rate=risk_free_rate,
    )

    # 将体检未通过的信号标记为警告
    clean_signals = []
    warned_signals = []
    for sig in signals:
        hc = health.get(sig.code, HealthCheck(True, []))
        if hc.passed:
            clean_signals.append(sig)
        else:
            warned_signals.append(sig)

    from src.signal_generator import Signal
    all_legacy = [
        Signal(code=s.code, name=s.name, type=s.type, reason=s.reason,
               price=s.price, dividend_yield=s.dividend_yield)
        for s in signals
    ]

    # 保存信号
    signals_json = [
        {"code": s.code, "name": s.name, "type": s.type, "reason": s.reason,
         "price": s.price, "dividend_yield": s.dividend_yield,
         "percentile": s.percentile, "date": today_str,
         "health_ok": s in clean_signals}
        for s in signals
    ]
    save_json(SIGNALS_PATH, signals_json)
    append_tracking_log(signals, health)

    # 7. 输出报告
    print(f"\n{'='*60}")
    if clean_signals:
        clean_legacy = [
            Signal(code=s.code, name=s.name, type=s.type, reason=s.reason,
                   price=s.price, dividend_yield=s.dividend_yield)
            for s in clean_signals
        ]
        print(format_signals(clean_legacy))
    elif warned_signals:
        print("⚠️  有信号但体检未通过（已拦截）:")
        for s in warned_signals:
            hc = health.get(s.code, HealthCheck(True, []))
            print(f"  {s.name}({s.code}): {s.reason}")
            for w in hc.warnings:
                print(f"    ⚠ {w}")
    else:
        print("今日无信号。")

    if warned_signals:
        print(f"\n⚠️  {len(warned_signals)} 条信号被体检拦截")

    # 8. 统计
    entry_count = sum(1 for s in clean_signals if s.type == "entry")
    exit_count = sum(1 for s in clean_signals if s.type == "exit")
    print(f"\n总结: {entry_count} 入场, {exit_count} 出场, "
          f"{len(scan_codes) - entry_count - exit_count} 无信号"
          f"{' (另有' + str(len(warned_signals)) + '条被拦截)' if warned_signals else ''}")
    print("📋 纸面跟踪模式 — 以上信号仅供观察，非买入建议")

    # 9. 邮件（含体检拦截和纸面声明）
    if send_email:
        print("\n📧 发送邮件通知...")
        if clean_signals or warned_signals:
            lines = ["红利股信号报告（纸面跟踪）", "=" * 40, "",
                     "📋 纸面跟踪模式 — 以下信号仅供观察，非买入建议", ""]

            if clean_signals:
                lines.append(format_signals([
                    Signal(code=s.code, name=s.name, type=s.type, reason=s.reason,
                           price=s.price, dividend_yield=s.dividend_yield)
                    for s in clean_signals
                ]))
            else:
                lines.append("今日无有效信号。")

            if warned_signals:
                lines.append("")
                lines.append("⚠️  以下信号被体检拦截（基本面有异常）：")
                for s in warned_signals:
                    hc = health.get(s.code, HealthCheck(True, []))
                    lines.append(f"  {s.name}({s.code}): {s.reason}")
                    for w in hc.warnings:
                        lines.append(f"    ⚠ {w}")

            lines.append("")
            lines.append("=" * 40)
            lines.append("本信号由红利股投资助手自动生成，仅供参考，不构成投资建议。")

            from src.notifier import _send_email_smtp
            subject = f"红利股信号（纸面）: {len(clean_signals)} 条 + {len(warned_signals)} 条拦截"
            ok = _send_email_smtp(subject=subject, body="\n".join(lines))
            if ok:
                print("  邮件发送成功")
            else:
                print("  邮件发送失败，请检查 SMTP 配置")
        else:
            print("  今日无信号，跳过邮件发送。")

    # 10. 构建投资面板
    print(f"\n{'='*60}")
    print("📊 构建投资面板...")
    from scripts.build_dashboard import build
    build()


if __name__ == "__main__":
    send = "--send" in sys.argv
    run_daily_scan(send_email=send)
