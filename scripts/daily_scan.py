#!/usr/bin/env python3
"""每日扫描脚本：拉取数据 → 基本面快速体检 → 分位数信号检测 → 输出报告。

信号逻辑与回测 run_real.py 第 4 轮完全对齐。
当前为纸面跟踪模式——信号仅供参考，不构成买入建议。

运行: python scripts/daily_scan.py [--send]
  --send  发送邮件通知（不传则仅输出到终端）
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data_pipeline import _run_westock, fetch_batch_dividends, fetch_batch_finance, fetch_batch_quotes, fetch_kline_cached, fetch_risk_free_rate
from src.daily_health import HealthCheck, quick_health_check, run_enhanced_health_checks
from src.percentile_signal import (
    compute_signal_states,
    generate_percentile_signals,
    build_yield_history,
    calc_percentile,
    get_thresholds,
    ENTRY_PERCENTILE,
    EXIT_PERCENTILE,
)
from src.notifier import format_signals, send_notification

DATA_DIR = Path(__file__).parent.parent / "data"
POOL_PATH = DATA_DIR / "screened_pool.json"
HOLDINGS_PATH = DATA_DIR / "holdings.json"
SIGNALS_PATH = DATA_DIR / "daily_signals.json"
TRACKING_LOG = DATA_DIR / "signal_tracking.jsonl"
HISTORY_LOG = DATA_DIR / "daily_history.jsonl"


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


def load_exit_log() -> list[dict]:
    """读取出场记录(exit_log,冷却期派生用)。"""
    if not HOLDINGS_PATH.exists():
        return []
    raw = load_json(HOLDINGS_PATH)
    return raw.get("exit_log", [])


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
    exit_log = load_exit_log()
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

    # 3. 统一拉取基本面数据（后面复用，避免重复调用 API）
    print("\n🔍 基本面快速体检...")
    quotes_all = fetch_batch_quotes(scan_codes)
    lrb_multi = fetch_batch_finance(scan_codes, "lrb", num=5)
    health = quick_health_check(scan_codes, quotes=quotes_all, lrb_data=lrb_multi)
    unhealthy = {c: h for c, h in health.items() if not h.passed}
    if unhealthy:
        print(f"  ⚠️  {len(unhealthy)} 只触发警告:")
        for code, hc in unhealthy.items():
            name = next((s["name"] for s in pool if s["code"] == code), code)
            for w in hc.warnings:
                print(f"    {name}({code}): {w}")
    else:
        print("  全部通过")

    # 4. 冷却期:从 exit_log 派生上次出场日期(替代 daily_signals.json)
    last_signal_date: dict[str, str] = {}
    for e in exit_log:
        code = e.get("code", "")
        date = e.get("exit_date", "")
        if code and date and (code not in last_signal_date or date > last_signal_date[code]):
            last_signal_date[code] = date

    # 4b. 利率联动阈值
    risk_free_rate = fetch_risk_free_rate()
    entry_min, exit_max = get_thresholds(risk_free_rate)

    # 5. 计算每只股票的股息率分位数
    print(f"\n{'='*60}")
    if risk_free_rate is not None:
        print(f"  利率联动: 国债{risk_free_rate:.1%} → 入场≥{entry_min:.1%} 出场<{exit_max:.1%}")
    header = f"{'股票':<14} {'股息率':>6} {'分位':>5} {'价格':>7} {'体检':>4} {'信号':>6}  {'说明'}"
    print(header)
    print(f"{'-'*60}")

    dividends = fetch_batch_dividends(scan_codes, years=10, max_workers=3)

    # 持仓股分红数据保护:空分红会导致出场信号漏触发(T010)
    for code in holdings:
        if not dividends.get(code):
            name = holdings[code].get("name", code)
            print(f"  ⚠️  持仓股 {name}({code}) 无分红数据,出场信号可能漏触发")

    # 3b. 增强体检：借债分红 / 一次性特别股息 / 分红率恶化
    health = run_enhanced_health_checks(scan_codes, health, quotes_all, dividends, lrb_multi)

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

        kline = fetch_kline_cached(code, lookback_years=3)
        yield_history, current_yield, current_price = build_yield_history(kline, div_list)

        if current_yield <= 0:
            print(f"  {'—':>4} {name:<10} {'N/A':>6} {'?':>5} {'?':>7}       {'—':>6}  无股息率数据")
            continue

        stocks_data.append({
            "code": code,
            "name": name,
            "yield_history": yield_history,
            "current_yield": current_yield,
            "current_price": current_price,
            "dividends": div_list,
        })

    # 6. 统一计算信号状态（单一起源）
    all_states = compute_signal_states(
        stocks_data, holdings, last_signal_date, risk_free_rate=risk_free_rate,
    )
    signal_map = {s.code: s for s in all_states}
    signals = [s for s in all_states if s.type]

    # 7. 显示扫描结果（由 signal_map 驱动，逻辑与信号计算完全一致）
    # 重建 scan_items 对应的 name/pool 映射用于显示
    pool_lookup = {s["code"]: s["name"] for s in pool}
    pool_code_set = {s["code"] for s in pool}

    for sd in stocks_data:
        code = sd["code"]
        name = pool_lookup.get(code, sd["name"])
        in_pool = code in pool_code_set

        ss = signal_map.get(code)
        if not ss:
            continue

        percentile = ss.percentile
        current_yield = ss.dividend_yield
        current_price = ss.price
        signal_type = ss.type or "—"
        reason = ss.reason

        is_holding = code in holdings
        hc = health.get(code, HealthCheck(True, []))
        health_icon = "✓" if hc.passed else "⚠"

        # 显示信号类型映射
        display_type = signal_type
        if signal_type == "exit":
            display_type = "全卖"
        elif signal_type == "exit_half":
            display_type = "半卖"
        elif signal_type == "entry":
            if not hc.passed:
                display_type = "⚠入场"
                reason = f"体检:{';'.join(hc.warnings)} | {reason}"
            else:
                display_type = "入场"

        # 持仓天数
        extra_info = ""
        if is_holding:
            hold_info = holdings[code]
            buy_date = hold_info.get("buy_date", "?")
            halved = hold_info.get("halved", False)
            days_held = "?"
            try:
                days_held = (datetime.now() - datetime.strptime(buy_date, "%Y-%m-%d")).days
            except ValueError:
                pass
            halved_str = " [已半卖]" if halved else ""
            extra_info = f"  持仓{days_held}d{halved_str}"
        elif not in_pool:
            display_type = "—"
            reason = "池外"
            extra_info = " [池外]"

        print(f"  {display_type:>4} {name:<10} {current_yield:>5.1%} {percentile:>4.0f} {current_price:>6.2f}  "
              f"{health_icon:>4}  {display_type:>4}{extra_info} {reason}")

    # 保存扫描历史（供分位趋势分析）
    history_entry = {
        "date": today_str,
        "risk_free_rate": risk_free_rate,
        "entry_min": entry_min,
        "exit_max": exit_max,
        "stocks": [
            {
                "code": s.code, "name": s.name,
                "yield": s.dividend_yield, "percentile": s.percentile,
                "price": s.price, "signal": s.type,
            }
            for s in all_states
        ],
    }
    with open(HISTORY_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(history_entry, ensure_ascii=False) + "\n")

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

    # 自动维护持仓:体检通过的信号触发后更新 holdings.json(用户已确认自动执行语义)
    # warned_signals(体检拦截)不应用——拦截即不交易
    from src.holdings import apply_signals_to_holdings
    today_date = datetime.now().strftime("%Y-%m-%d")
    new_holdings_list, new_exit_log = apply_signals_to_holdings(
        clean_signals, list(holdings.values()), exit_log, today_date)

    if clean_signals:
        print(f"\n📦 持仓自动更新:")
        for s in clean_signals:
            if s.type == "entry":
                print(f"  + 加仓 {s.name}({s.code}) @{s.price:.2f}")
            elif s.type == "exit":
                print(f"  - 清仓 {s.name}({s.code}) @{s.price:.2f}")
            elif s.type == "exit_half":
                print(f"  ~ 半卖 {s.name}({s.code}) @{s.price:.2f}")

    save_json(HOLDINGS_PATH, {
        "holdings": new_holdings_list,
        "exit_log": new_exit_log,
        "note": "自动维护。halved=true 表示已半卖锁利;exit_log 供冷却期派生",
    })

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
    build(quotes_cache=quotes_all)


if __name__ == "__main__":
    send = "--send" in sys.argv
    run_daily_scan(send_email=send)
