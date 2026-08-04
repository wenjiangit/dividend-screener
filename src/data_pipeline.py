"""DataPipeline — 基本面数据管道。

调用 westock-data Node 脚本获取 quote / finance / dividend 数据，
组装为 StockData 供 screener 筛选。
支持批量查询以减少 CLI 调用次数。
"""
import json
import os
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Optional

from src.screener import StockData

# ── 路径配置 ──
NODE_BIN = os.environ.get("WESTOCK_NODE_BIN", "/Users/wenjian/.workbuddy/binaries/node/versions/22.22.2/bin/node")
WESTOCK_SCRIPT = os.environ.get("WESTOCK_SCRIPT", "/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/resources/builtin-skills/westock-data/scripts/index.js")


class PipelineError(Exception):
    """数据管道异常。"""
    pass


def _run_westock(args: str, *, retries: int = 2, validator: Callable[[object], bool] | None = None) -> object:
    """执行 westock-data 命令并返回解析后的 JSON。

    retries: 最大重试次数（首次执行不算重试），遇到网络/解析错误时重试。
    validator: 可选的结果校验函数，返回 False 视为失败并重试。
    """
    last_error: Exception | None = None

    for attempt in range(retries + 1):
        if attempt > 0:
            delay = 1.0 * (2 ** (attempt - 1))  # 1s, 2s, 4s ...
            time.sleep(delay)

        cmd = f"{NODE_BIN} {WESTOCK_SCRIPT} {args} --raw"
        result = subprocess.run(
            cmd, shell=True, capture_output=True, text=True, timeout=60,
        )
        if result.returncode != 0:
            last_error = PipelineError(f"westock-data 执行失败: {result.stderr[:500]}")
            continue

        try:
            parsed = json.loads(result.stdout)
        except json.JSONDecodeError:
            last_error = PipelineError(f"westock-data 返回非 JSON: {result.stdout[:200]}")
            continue

        if validator is not None and not validator(parsed):
            last_error = PipelineError("westock-data 返回数据格式校验不通过")
            continue

        return parsed

    raise last_error  # type: ignore[misc]


# ── 批量获取 ──

def fetch_batch_quotes(codes: list[str]) -> dict[str, dict]:
    """批量获取实时行情，返回 {code: {dividend_ratio_ttm, total_market_cap, name, price}}。"""
    codes_str = ",".join(codes)
    raw = _run_westock(f"quote {codes_str}")

    result = {}
    if isinstance(raw, dict) and "data" in raw:
        for item in raw["data"]:
            code = item.get("symbol", "")
            data = item.get("data", {})
            result[code] = {
                "dividend_yield": float(data.get("dividend_ratio_ttm", 0)) / 100,
                "market_cap": float(data.get("total_market_cap", 0)),
                "name": data.get("name", code),
                "price": float(data.get("price", 0)),
                "total_shares": float(data.get("total_shares", 0)),
            }
    elif isinstance(raw, list):
        for item in raw:
            code = item.get("code", "")
            if not code:
                continue
            result[code] = {
                "dividend_yield": float(item.get("dividend_ratio_ttm", 0)) / 100,
                "market_cap": float(item.get("total_market_cap", 0)),
                "name": item.get("name", code),
                "price": float(item.get("price", 0)),
                "total_shares": float(item.get("total_shares", 0)),
            }
    return result


def fetch_batch_finance(codes: list[str], finance_type: str, num: int = 1) -> dict[str, list[dict]]:
    """批量获取财务数据，返回 {code: [period_dict, ...]}。

    API 有单次查询上限（~25 只），超出会被静默截断，因此分块查询。
    """
    CHUNK_SIZE = 20
    result: dict[str, list[dict]] = {}

    for i in range(0, len(codes), CHUNK_SIZE):
        chunk = codes[i:i + CHUNK_SIZE]
        codes_str = ",".join(chunk)
        raw = _run_westock(f"finance {codes_str} --type {finance_type} --num {num}")

        # 批量格式：[{symbol, ...字段...}, ...]
        # 单只格式：[{...字段...}, ...]
        if isinstance(raw, list) and raw:
            if "symbol" in raw[0]:
                for item in raw:
                    code = item.pop("symbol", "")
                    if code:
                        if code not in result:
                            result[code] = []
                        result[code].append(item)
            else:
                code = raw[0].get("SecuCode", chunk[0])
                result[code] = raw

    return result


def fetch_dividend_single(code: str, years: int = 10) -> list[dict]:
    """获取单只股票分红历史（batch 模式下 sections 无 code 标识，不可靠）。

    空分红视为拉取失败(红利股池应有分红),触发 _run_westock 重试(应对并发限流)。
    重试仍空则返回 [](由调用方决定告警)。
    """
    try:
        raw = _run_westock(
            f"dividend list {code} --years {years} --all",
            retries=2,
            validator=lambda r: isinstance(r, list) and bool(r),
        )
    except PipelineError:
        return []
    if isinstance(raw, list):
        return raw
    return []


def fetch_batch_dividends(codes: list[str], years: int = 10, max_workers: int = 5) -> dict[str, list[dict]]:
    """并行获取分红历史，返回 {code: [dividend_record, ...]}。

    因 batch dividend 返回的 sections 无 code 标识且顺序不固定，
    改为分只并行查询以确保数据正确性。
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    result: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_code = {
            executor.submit(fetch_dividend_single, code, years): code
            for code in codes
        }
        for future in as_completed(future_to_code):
            code = future_to_code[future]
            try:
                result[code] = future.result()
            except Exception:
                result[code] = []
    return result


# ── 计算派生字段 ──

def compute_consecutive_dividend_years(dividends: list[dict]) -> int:
    """从分红记录计算连续分红年限。

    按 reportEndDate 的年份去重，统计连续（最多间隔 1 年）的年份数。
    """
    years_set: set[int] = set()
    for div in dividends:
        if div.get("dividendFlag") != "是":
            continue
        end_date = div.get("reportEndDate", "")
        if len(end_date) == 8:
            year = int(end_date[:4])
            years_set.add(year)

    if not years_set:
        return 0

    sorted_years = sorted(years_set, reverse=True)
    consecutive = 1
    for i in range(1, len(sorted_years)):
        gap = sorted_years[i - 1] - sorted_years[i]
        if gap <= 2:  # 允许间隔 1 年（有些公司偶尔隔年分红一次）
            consecutive += 1
        else:
            break
    return consecutive


def compute_deducted_profit_positive_years(finance_periods: list[dict]) -> int:
    """计算扣非净利润连续为正的年数。

    finance_periods 应为 zcfz 类型的多期数据（含 NPDeductNonRecurringPL）。
    按 _date 的年份去重，统计最近连续为正的年份数。
    """
    years_data: dict[int, float] = {}
    for period in finance_periods:
        date_str = period.get("_date", "")
        if len(date_str) >= 4:
            year = int(date_str[:4])
            val = float(period.get("NPDeductNonRecurringPL", 0) or 0)
            # 同一年可能有多期（Q1/Q2/Q3/年报），取年报或最后一期
            if year not in years_data:
                years_data[year] = val

    sorted_years = sorted(years_data.keys(), reverse=True)
    count = 0
    for y in sorted_years:
        if years_data[y] > 0:
            count += 1
        else:
            break
    return count


def compute_trailing_12m_dividend(dividends: list[dict]) -> float:
    """计算近 12 个月每股现金分红总额。"""
    now = datetime.now()
    one_year_ago = now - timedelta(days=365)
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
        if one_year_ago <= ex_date <= now:
            total += float(div.get("cashDiviRMB", 0)) / 10
    return total


# ── 组装 ──

@dataclass
class PipelineStockResult:
    """单个股票的数据管道结果，含原始数据和错误信息。"""
    code: str
    stock_data: Optional[StockData] = None
    error: Optional[str] = None


def build_stock_data(
    codes: list[str],
    *,
    show_progress: bool = True,
) -> list[StockData]:
    """从 westock-data 获取基本面数据并组装为 StockData 列表。

    管道步骤：
    1. 批量 quote → 股息率、市值、名称（含ST检测）
    2. 批量 dividend list → 连续分红年限、近12月分红总额
    3. 批量 finance lrb → 净利润 TTM
    4. 批量 finance zcfz → 净资产、负债、扣非净利润
    5. 批量 finance xjll → 经营现金流 TTM
    6. 计算派生字段 → 组装 StockData
    """
    if not codes:
        return []

    def log(msg: str):
        if show_progress:
            print(f"  {msg}", file=sys.stderr)

    # 1. Quote
    log(f"获取行情 ({len(codes)} 只)...")
    quotes = fetch_batch_quotes(codes)

    # 2. Dividend
    log("获取分红历史...")
    dividends = fetch_batch_dividends(codes, years=10, max_workers=3)

    # 3. Finance: 利润表
    log("获取利润表...")
    lrb_data = fetch_batch_finance(codes, "lrb", num=1)

    # 4. Finance: 资产负债表（多拉几期，覆盖扣非净利润历史）
    log("获取资产负债表...")
    zcfz_data = fetch_batch_finance(codes, "zcfz", num=16)

    # 5. Finance: 现金流量表
    log("获取现金流量表...")
    xjll_data = fetch_batch_finance(codes, "xjll", num=1)

    # 6. 组装
    log("组装 StockData...")
    results: list[StockData] = []
    skipped = 0
    for code in codes:
        quote = quotes.get(code, {})
        div_list = dividends.get(code, [])
        lrb = lrb_data.get(code, [None])[0] if lrb_data.get(code) else None
        zcfz_list = zcfz_data.get(code, [])
        xjll = xjll_data.get(code, [None])[0] if xjll_data.get(code) else None

        # 名称和 ST 检测
        name = quote.get("name", code)
        is_st = "ST" in name

        # 股息率
        dividend_yield = quote.get("dividend_yield", 0.0)

        # 市值
        market_cap = quote.get("market_cap", 0.0)

        # 连续分红年限
        consecutive_years = compute_consecutive_dividend_years(div_list)

        # 扣非净利润连续为正年数
        deducted_profit_years = compute_deducted_profit_positive_years(zcfz_list)

        # ROE = 净利润 TTM / 股东权益
        net_profit_ttm = float(lrb.get("NPParentCompanyOwnersTTM", 0) or 0) if lrb else 0.0
        equity = float(zcfz_list[0].get("TotalShareholderEquity", 0) or 0) if zcfz_list else 0.0
        roe = net_profit_ttm / equity if equity > 0 else 0.0

        # 分红率 = 近12月每股分红 / 每股收益 TTM
        price = quote.get("price", 0.0)
        total_shares = quote.get("total_shares", 0.0)
        dps = dividend_yield * price  # 每股年分红（dividend_yield * price）
        eps_ttm = net_profit_ttm / total_shares if total_shares > 0 else 0.0
        payout_ratio = dps / eps_ttm if eps_ttm > 0 else 0.0

        # 负债率 = 总负债 / 总资产
        total_liability = float(zcfz_list[0].get("TotalLiability", 0) or 0) if zcfz_list else 0.0
        total_equity_section = equity + total_liability
        debt_ratio = total_liability / total_equity_section if total_equity_section > 0 else 0.0

        # 经营现金流 / 净利润
        operating_cf = float(xjll.get("NetOperateCashFlowTTM", 0) or 0) if xjll else 0.0
        cashflow_ratio = operating_cf / net_profit_ttm if net_profit_ttm > 0 else 0.0

        if market_cap <= 0:
            skipped += 1
            continue

        results.append(StockData(
            code=code,
            name=name,
            dividend_yield=dividend_yield,
            consecutive_dividend_years=consecutive_years,
            is_st=is_st,
            market_cap=market_cap,
            deducted_profit_positive_years=deducted_profit_years,
            roe=roe,
            payout_ratio=payout_ratio,
            debt_ratio=debt_ratio,
            operating_cashflow_to_profit=cashflow_ratio,
        ))

    log(f"组装完成: {len(results)} 只有效数据, 跳过 {skipped} 只")
    return results


def fetch_industries(codes: list[str]) -> dict[str, str]:
    """批量获取行业分类，返回 {code: industry_name}。"""
    CHUNK_SIZE = 30
    result: dict[str, str] = {}
    for i in range(0, len(codes), CHUNK_SIZE):
        chunk = codes[i:i + CHUNK_SIZE]
        raw = _run_westock(f"profile {','.join(chunk)}")
        data = raw.get("data", [])
        for item in data:
            code = item.get("symbol", "")
            profile_data = item.get("data", {})
            industry = profile_data.get("industry", "其他")
            if code:
                result[code] = industry
    return result


def fetch_and_screen(codes: list[str]) -> list[StockData]:
    """完整管道：获取数据 → 筛选 → 返回标的池。"""
    from src.screener import screen
    stocks = build_stock_data(codes)
    pool = screen(stocks)
    return pool


# ── 无风险利率 ──

def fetch_risk_free_rate_live() -> float | None:
    """从 westock 实时拉十年期国债收益率。

    调 `macro indicator yield_curve`,取最新条 YTM_YIELD_10Y(转小数)。
    失败返回 None(不抛)。
    """
    try:
        raw = _run_westock(
            "macro indicator yield_curve --raw",
            retries=1,
            validator=lambda r: isinstance(r, list) and bool(r),
        )
    except PipelineError:
        return None
    if not isinstance(raw, list) or not raw:
        return None
    yield_10y = raw[0].get("YTM_YIELD_10Y")
    if yield_10y is None:
        return None
    try:
        return float(yield_10y) / 100
    except (TypeError, ValueError):
        return None


def fetch_risk_free_rate(
    rate_file: Path | None = None,
    max_age_days: int = 7,
) -> float | None:
    """获取十年期国债收益率(无风险利率)。

    缓存有效则返回;过期/缺失时自动调 fetch_risk_free_rate_live 刷新并写回;
    刷新失败则告警 + 回退(缓存或 None,不再静默)。
    文件格式: {"rate": 0.01705, "updated": "2026-08-03", "source": "...", ...}
    """
    import os

    if rate_file is None:
        rate_file = Path(__file__).parent.parent / "data" / "risk_free_rate.json"

    # 读缓存
    cached_rate: float | None = None
    is_expired = True
    if rate_file.exists():
        try:
            data = json.loads(rate_file.read_text(encoding="utf-8"))
            rate = data.get("rate")
            updated_str = data.get("updated", "")
            if rate is not None:
                cached_rate = float(rate)
                is_expired = False
                if updated_str:
                    updated = datetime.strptime(updated_str, "%Y-%m-%d")
                    if (datetime.now() - updated).days > max_age_days:
                        is_expired = True
        except (json.JSONDecodeError, ValueError, OSError):
            pass

    # 缓存有效 → 直接返回
    if not is_expired and cached_rate is not None:
        return cached_rate

    # 缓存缺失/过期 → 自动刷新
    live_rate = fetch_risk_free_rate_live()
    if live_rate is not None:
        try:
            os.makedirs(str(rate_file.parent), exist_ok=True)
            rate_file.write_text(json.dumps({
                "rate": live_rate,
                "source": "westock-yield_curve",
                "updated": datetime.now().strftime("%Y-%m-%d"),
                "note": "10年期国债收益率,自动刷新",
            }, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"  利率已自动刷新: 10年国债 {live_rate:.2%}", file=sys.stderr)
            return live_rate
        except OSError:
            return live_rate  # 写回失败也返回 live 值

    # 刷新失败 → 告警 + 回退(替代静默)
    if cached_rate is not None:
        print(f"  ⚠️ 利率刷新失败,使用过期缓存 {cached_rate:.2%}(利率联动可能不准)",
              file=sys.stderr)
        return cached_rate
    print("  ⚠️ 利率数据不可用,回退默认阈值 3.5%/2.5%(利率联动失效)",
          file=sys.stderr)
    return None


# ── K 线缓存 ──

def fetch_kline_cached(
    code: str,
    cache_dir: Path | None = None,
    lookback_years: int = 3,
) -> list[dict]:
    """获取 K 线数据，优先使用本地缓存，仅增量拉取新日期。

    缓存文件：{cache_dir}/{code}_kline.json
    返回升序排列的日线列表。
    """
    import os

    if cache_dir is None:
        cache_dir = Path(__file__).parent.parent / "data" / "backtest"

    cache_path = cache_dir / f"{code}_kline.json"
    today = datetime.now().strftime("%Y-%m-%d")

    # 读本地缓存
    cached: list[dict] = []
    last_cached_date: str | None = None
    if cache_path.exists():
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(cached, list) and cached:
                last_cached_date = cached[-1].get("date", "")
        except (json.JSONDecodeError, OSError):
            cached = []

    # 确定拉取区间
    if last_cached_date and last_cached_date >= today:
        return cached

    if last_cached_date:
        # 增量：从最后缓存日 + 1 天开始
        from datetime import timedelta
        try:
            lcd = datetime.strptime(last_cached_date, "%Y-%m-%d")
            fetch_start = (lcd + timedelta(days=1)).strftime("%Y-%m-%d")
        except ValueError:
            fetch_start = f"{datetime.now().year - lookback_years}-01-01"
    else:
        fetch_start = f"{datetime.now().year - lookback_years}-01-01"

    # 拉取增量
    raw = _run_westock(
        f"kline {code} --period day --start {fetch_start} --end {today}",
        retries=2,
        validator=lambda r: isinstance(r, list),
    )

    new_bars: list[dict] = raw if isinstance(raw, list) else []

    if not new_bars:
        return cached

    # 合并：去重，保持升序
    existing_dates = {b["date"] for b in cached}
    for bar in reversed(new_bars):  # API 返回降序，翻转后追加
        if bar.get("date") not in existing_dates:
            cached.append(bar)
            existing_dates.add(bar.get("date"))

    # 确保升序
    cached.sort(key=lambda b: b.get("date", ""))

    # 写回缓存
    os.makedirs(str(cache_dir), exist_ok=True)
    cache_path.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")

    return cached
