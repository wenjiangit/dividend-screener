#!/usr/bin/env python3
"""构建标的池：从沪深港通 + 沪深300 自动发现 → 预筛选 → 基本面筛选 → 保存标的池。

数据源：沪深港通（connect）+ 沪深300 成分股，覆盖 A 股核心大中盘标的。
分两步：
  1. 快筛：批量 quote 过滤掉股息率 < 3% 的（减少后续 API 调用）
  2. 精筛：对快筛通过的跑完整基本面 pipeline + screener

用法: python scripts/build_pool.py
输出: data/screened_pool.json
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data_pipeline import build_stock_data, fetch_batch_quotes, fetch_industries, fetch_batch_dividends, _run_westock
from src.screener import screen
from src.ranker import rank, RankedStock

DATA_DIR = Path(__file__).parent.parent / "data"

# ── 行业相关性组约束 ──
# 同一组内的行业在利率/宏观因子上高度相关，需限制总占比
# 在当前 Top 20 池子中：金融组 ≤ 5，能源资源组 ≤ 4
GROUP_CONSTRAINTS = {
    "金融": ({"银行", "非银金融", "房地产"}, 5),
    "能源资源": ({"石油石化", "煤炭", "有色金属"}, 4),
}


def discover_hs300() -> list[dict]:
    """从沪深300指数成分股发现候选股票。返回 [{code, name}, ...]。"""
    raw = _run_westock("index constituent sh000300")
    items = raw if isinstance(raw, list) else raw.get("data", [])
    candidates: list[dict] = []
    for item in items:
        code = item.get("code", "")
        if code:
            candidates.append({"code": code, "name": item.get("name", code)})
    return candidates


def discover_candidates() -> list[dict]:
    """从沪深港通 + 沪深300 发现候选股票（去重）。返回 [{code, name}, ...]。"""
    candidates: list[dict] = []
    seen = set()

    # 来源1: 沪深港通
    for exchange in ["sh", "sz"]:
        offset = 0
        while True:
            raw = _run_westock(f"connect --exchange {exchange} --limit 100 --offset {offset}")
            items = raw if isinstance(raw, list) else raw.get("data", [])
            if not items:
                break
            for item in items:
                code = item.get("code", "")
                if code and code not in seen:
                    seen.add(code)
                    candidates.append({"code": code, "name": item.get("name", code)})
            if len(items) < 100:
                break
            offset += 100

    # 来源2: 沪深300 成分股（补充 connect 未覆盖的大蓝筹）
    hs300 = discover_hs300()
    added = 0
    for item in hs300:
        code = item["code"]
        if code not in seen:
            seen.add(code)
            candidates.append(item)
            added += 1

    return candidates


def quick_filter(candidates: list[dict], min_yield: float = 0.03) -> list[str]:
    """批量 quote 快筛：只保留股息率 ≥ min_yield 的股票。"""
    all_codes = [c["code"] for c in candidates]
    passed = []

    # 小批量查询 + 逐只降级（API 批量模式在非交易时段不稳定）
    BATCH = 10
    for i in range(0, len(all_codes), BATCH):
        chunk = all_codes[i:i + BATCH]
        quotes = fetch_batch_quotes(chunk)

        # 批量失败时逐只降级查询
        if not quotes:
            for code in chunk:
                try:
                    single = fetch_batch_quotes([code])
                    quotes.update(single)
                except Exception:
                    continue

        for code in chunk:
            q = quotes.get(code, {})
            dy = q.get("dividend_yield", 0)
            name = q.get("name", code)
            if "ST" in name or "*ST" in name:
                continue
            if dy >= min_yield:
                passed.append(code)

    return passed


def main():
    # 1. 发现候选
    print("🔍 发现候选标的（沪深港通 + 沪深300）...")
    candidates = discover_candidates()
    print(f"  共 {len(candidates)} 只")
    if not candidates:
        print("⚠️  未获取到候选标的，请检查网络")
        return

    # 2. 快筛
    print(f"\n⚡ 快筛（股息率 ≥ 3%，排除 ST）...")
    pre_passed = quick_filter(candidates)
    print(f"  通过: {len(pre_passed)}/{len(candidates)}")

    if not pre_passed:
        print("⚠️  无股票通过快筛")
        return

    # 3. 精筛
    print(f"\n🔬 精筛（基本面 pipeline）...")
    stocks = build_stock_data(pre_passed, show_progress=True)
    pool = screen(stocks)

    print(f"\n{'='*60}")
    print(f"筛选结果: {len(pool)}/{len(stocks)} 通过")

    # 4. 保存全量筛选结果（供后续调整排名参数时复用）
    full_pool_path = DATA_DIR / "screened_full.json"
    full_data = [
        {"code": s.code, "name": s.name, "dividend_yield": s.dividend_yield,
         "roe": s.roe, "payout_ratio": s.payout_ratio, "debt_ratio": s.debt_ratio,
         "consecutive_dividend_years": s.consecutive_dividend_years,
         "operating_cashflow_to_profit": s.operating_cashflow_to_profit,
         "market_cap": s.market_cap}
        for s in pool
    ]
    full_pool_path.write_text(json.dumps(full_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # 5. 排序 + Top 20（行业分散：单行业最多 4 只）
    print(f"\n🔢 获取行业分类...")
    pool_codes = [s.code for s in pool]
    industries = fetch_industries(pool_codes)
    # 统计行业分布
    ind_counts: dict[str, int] = {}
    for s in pool:
        ind = industries.get(s.code, "其他")
        ind_counts[ind] = ind_counts.get(ind, 0) + 1
    print(f"  行业分布: {len(ind_counts)} 个行业")
    for ind, cnt in sorted(ind_counts.items(), key=lambda x: -x[1]):
        print(f"    {ind}: {cnt} 只")

    # 获取分红数据（用于 DGR 维度）
    print(f"\n📡 获取分红历史...")
    div_data = fetch_batch_dividends(pool_codes, years=10, max_workers=3)

    print(f"\n🔢 多维评分排序（8维含DGR），取 Top 20（单行业 ≤ 4，行业组约束）...")
    ranked = rank(pool, top_n=20, industries=industries, max_per_industry=4,
                  dividends=div_data, group_constraints=GROUP_CONSTRAINTS)

    # 未护城河评分提示(T013:外置后新进池股票需人工补评)
    from src.ranker import _load_moat_scores
    unscored = [r.name for r in ranked if r.code not in _load_moat_scores()]
    if unscored:
        print(f"\n⚠️  {len(unscored)} 只未护城河评分(默认弱护城河,建议补评 data/moat_scores.json):")
        print(f"   {', '.join(unscored)}")

    print(f"\n{'排名':<4} {'股票':<12} {'行业':<10} {'得分':>5} {'股息率':>6} {'ROE':>6} {'DGR':>6}")
    print("-" * 60)
    for i, r in enumerate(ranked, 1):
        ind = industries.get(r.code, "其他")
        print(f"  {i:<3} {r.name:<10} {ind:<10} {r.total_score:>4.2f} {r.dividend_yield:>5.1%} "
              f"{r.roe:>5.1%} {r.dps_cagr:>+5.1%}")

    # 输出通过但未进 Top 20 的
    top_codes = {r.code for r in ranked}
    outside = [s for s in pool if s.code not in top_codes]
    if outside:
        print(f"\n未进 Top 20 ({len(outside)} 只):")
        for s in outside:
            ind = industries.get(s.code, "?")
            print(f"  ✗ {s.name}({s.code}) {ind}")

    # 失败原因统计
    fail_stats = {}
    for s in stocks:
        if s in pool:
            continue
        reasons = []
        if s.dividend_yield < 0.035: reasons.append("股息率")
        if s.consecutive_dividend_years < 7: reasons.append("分红年限")
        if s.is_st: reasons.append("ST")
        if s.market_cap < 200e8: reasons.append("市值")
        if s.deducted_profit_positive_years < 3: reasons.append("扣非")
        if s.roe < 0.06: reasons.append("ROE")
        if s.payout_ratio < 0.25: reasons.append("分红率过低")
        if s.payout_ratio > 0.80: reasons.append("分红率过高")
        if s.operating_cashflow_to_profit < 0.80: reasons.append("现金流")
        for r in reasons:
            fail_stats[r] = fail_stats.get(r, 0) + 1

    if fail_stats:
        print(f"\n{'失败原因统计':-^40}")
        for reason, count in sorted(fail_stats.items(), key=lambda x: -x[1]):
            print(f"  {reason}: {count} 只")

    # 5. 保存（Top 20，含 DGR 字段）
    pool_data = [
        {
            "code": r.code,
            "name": r.name,
            "dividend_yield": r.dividend_yield,
            "roe": r.roe,
            "payout_ratio": r.payout_ratio,
            "debt_ratio": r.debt_ratio,
            "total_score": round(r.total_score, 3),
            "dps_cagr": round(r.dps_cagr, 4),
            "score_dgr": round(r.score_dgr, 3),
        }
        for r in ranked
    ]

    output_path = DATA_DIR / "screened_pool.json"
    output_path.write_text(json.dumps(pool_data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n标的池已保存到 {output_path}")
    print(f"共 {len(ranked)} 只标的（从 {len(pool)} 只通过筛选中排序选出）")


if __name__ == "__main__":
    main()
