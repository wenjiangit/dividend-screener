"""真实数据回测脚本（第 4 轮：分位数 + 绝对股息率双保险）。

在第 3 轮纯分位数策略基础上叠加绝对股息率门槛：
- 入场：股息率 ≥ 绝对底线 AND 分位数 ≥ 80
- 出场：股息率 < 绝对底线 AND 分位数 < 20（双重确认才卖）
防止把尚在高息区间的优质标的过早卖出。
"""
import json
from datetime import datetime, timedelta
from pathlib import Path

from src.backtest.engine import BacktestEngine, DailyBar, BacktestSignal
from src.backtest.benchmark import run_benchmark, run_csi300_benchmark
from src.backtest.report import format_report
from src.percentile_signal import compute_signal_states
from src.data_pipeline import fetch_risk_free_rate

# ── 配置 ──
DATA_DIR = Path(__file__).parent.parent.parent / "data" / "backtest"
INITIAL_CAPITAL = 1_000_000

# 已知的股票名称映射（未映射的用代码作为名称）
STOCK_NAMES = {
    "sh600329": "达仁堂", "sh600219": "南山铝业", "sh601216": "君正集团",
    "sh600153": "建发股份", "sz002271": "东方雨虹", "sh600066": "宇通客车",
    "sh601717": "中创智领", "sz002007": "华兰生物", "sh603833": "欧派家居",
    "sz000651": "格力电器", "sz000858": "五粮液", "sz000568": "泸州老窖",
    "sh600398": "海澜之家", "sh600023": "浙能电力", "sh600566": "济川药业",
    "sh601919": "中远海控", "sh600803": "新奥股份", "sh603565": "中谷物流",
    "sh600582": "天地科技", "sz002027": "分众传媒", "sh600015": "华夏银行",
    "sh600970": "中材国际", "sz002032": "苏泊尔", "sh600741": "华域汽车",
    "sz300979": "华利集团", "sh601668": "中国建筑", "sh601166": "兴业银行",
    "sz000895": "双汇发展", "sh600177": "雅戈尔", "sh600011": "华能国际",
    "sh601818": "光大银行", "sh601229": "上海银行", "sh600295": "鄂尔多斯",
    "sh603816": "顾家家居", "sh600098": "广州发展", "sh600575": "淮河能源",
    "sh600039": "四川路桥", "sh600642": "申能股份", "sh600132": "重庆啤酒",
    "sh601169": "北京银行", "sz000157": "中联重科", "sh600873": "梅花生物",
    "sh600016": "民生银行", "sz002895": "川恒股份", "sh601997": "贵阳银行",
    "sh601766": "中国中车", "sh600809": "山西汾酒", "sz002555": "三七互娱",
    "sz000001": "平安银行", "sh600887": "伊利股份",
}

# ── 回测参数（信号阈值已统一到 src.percentile_signal，此处仅保留回测专用参数）──
PERCENTILE_WINDOW = 750       # 分位数窗口（约 3 年交易日）
MIN_DATA_DAYS = 60            # 至少 60 天数据才生成信号


def discover_stocks() -> dict[str, str]:
    """扫描 data/backtest 目录，自动发现所有有 K 线数据的股票。"""
    stocks = {}
    for kline_file in DATA_DIR.glob("*_kline.json"):
        code = kline_file.stem.replace("_kline", "")
        name = STOCK_NAMES.get(code, code)
        stocks[code] = name
    return stocks


def load_kline(code: str) -> list[dict]:
    path = DATA_DIR / f"{code}_kline.json"
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    # 原始 kline 顺序不保证（个股正序、指数倒序），按日期升序排序，避免 look-ahead
    data.sort(key=lambda b: b["date"])
    return data


def load_dividends(code: str) -> list[dict]:
    path = DATA_DIR / f"{code}_dividend.json"
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    return data if data else []


def calc_trailing_12m_dividend(dividends: list[dict], current_date: str) -> float:
    """计算近 12 个月每股派息金额。"""
    current = datetime.strptime(current_date, "%Y-%m-%d")
    one_year_ago = current - timedelta(days=365)
    total_cash = 0.0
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
            total_cash += float(div.get("cashDiviRMB", 0)) / 10
    return total_cash


def calc_percentile(yield_series: list[float], current_yield: float) -> float:
    """计算当前值在历史序列中的百分位数（0-100）。"""
    if not yield_series:
        return 50.0
    count_below = sum(1 for y in yield_series if y <= current_yield)
    return count_below / len(yield_series) * 100


def load_csi300_kline() -> list[DailyBar]:
    """加载沪深300指数日线数据。"""
    path = DATA_DIR / "sh000300_kline.json"
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    data.sort(key=lambda b: b["date"])
    return [DailyBar(date=bar["date"], price=bar["last"]) for bar in data]


def get_dividend_on_date(dividends: list[dict], date_str: str) -> float:
    date_compact = date_str.replace("-", "")
    for div in dividends:
        if div.get("exDiviDate") == date_compact and div.get("dividendFlag") == "是":
            return float(div.get("cashDiviRMB", 0)) / 10
    return 0.0


def load_pool(pool_path: str | None = None) -> set[str] | None:
    """加载标的池文件，返回 code 集合；无池文件则返回 None（不限制）。"""
    if pool_path is None:
        pool_path = DATA_DIR.parent / "screened_pool.json"
    else:
        pool_path = Path(pool_path)
    if not pool_path.exists():
        return None
    pool_codes = set()
    with open(pool_path, encoding="utf-8") as f:
        for item in json.load(f):
            pool_codes.add(item["code"])
    return pool_codes


def run_backtest(pool_path: str | None = None, *, slippage_rate: float = 0.0, strict: bool = False):
    print("加载数据...")
    STOCKS = discover_stocks()
    pool_codes = load_pool(pool_path)
    if pool_codes:
        STOCKS = {c: n for c, n in STOCKS.items() if c in pool_codes}
        print(f"  发现 {len(STOCKS)} 只股票（已按标的池过滤，池中 {len(pool_codes)} 只）")
    else:
        print(f"  发现 {len(STOCKS)} 只股票（无标的池限制）")
    # 利率联动阈值（回测用当前缓存值；历史利率序列留范围外，由 T004 声明为偏差源）
    risk_free_rate = fetch_risk_free_rate()

    all_bars: dict[str, list[DailyBar]] = {}
    all_signals: list[BacktestSignal] = []
    stock_indicators: dict[str, dict] = {}

    for code, name in STOCKS.items():
        print(f"  {name}({code})...")
        kline = load_kline(code)
        dividends = load_dividends(code)

        prices = [bar["last"] for bar in kline]
        dates = [bar["date"] for bar in kline]

        # 计算每日 trailing 12M 股息率
        daily_yields: list[float] = []
        for i, date in enumerate(dates):
            price = prices[i]
            trailing_div = calc_trailing_12m_dividend(dividends, date)
            dyield = trailing_div / price if price > 0 else 0.0
            daily_yields.append(dyield)

        bars = []
        indicators = {}
        # per-code 回测状态，映射到 compute_signal_states 的 holdings / last_signal_date
        holding = False
        halved = False
        buy_date_str = ""
        last_exit_str = ""

        for i, date in enumerate(dates):
            price = prices[i]
            div_amount = get_dividend_on_date(dividends, date)
            bars.append(DailyBar(date=date, price=price, dividend=div_amount))

            dyield = daily_yields[i]
            # 分位数（截至该日，不含未来）
            window_start = max(0, i - PERCENTILE_WINDOW)
            window_yields = daily_yields[window_start:i + 1]
            percentile = calc_percentile(window_yields, dyield)

            indicators[date] = {
                "dyield": dyield, "percentile": percentile, "price": price,
            }

            # 生成信号：复用 compute_signal_states（与实盘单一起源）
            # 含 DPS 增长保护、利率联动、冷却期、两级出场
            if i >= MIN_DATA_DAYS and dyield > 0:
                # dividends 截断到评估日前，防 DPS CAGR 用未来分红（look-ahead）
                date_compact = date.replace("-", "")
                dividends_known = [
                    d for d in dividends
                    if d.get("exDiviDate", "") <= date_compact
                ]

                stock_input = {
                    "code": code, "name": name,
                    "yield_history": window_yields,
                    "current_yield": dyield,
                    "current_price": price,
                    "dividends": dividends_known,
                }
                holdings_input = {
                    code: {"code": code, "name": name,
                           "buy_date": buy_date_str, "halved": halved},
                } if holding else {}
                last_signal_input = {code: last_exit_str} if last_exit_str else {}

                states = compute_signal_states(
                    [stock_input], holdings_input, last_signal_input,
                    risk_free_rate=risk_free_rate, evaluation_date=date,
                )
                state = states[0] if states else None

                if state and state.type:
                    all_signals.append(BacktestSignal(date, code, state.type))
                    if state.type == "entry":
                        holding = True
                        halved = False
                        buy_date_str = date
                    elif state.type == "exit":
                        holding = False
                        halved = False
                        buy_date_str = ""
                        last_exit_str = date
                    elif state.type == "exit_half":
                        halved = True

        all_bars[code] = bars
        stock_indicators[code] = indicators

    print(f"\n数据加载完成: {len(all_bars)} 只股票, {len(all_signals)} 个信号")

    print("\n运行策略回测...")
    engine = BacktestEngine(initial_capital=INITIAL_CAPITAL, slippage_rate=slippage_rate)
    strategy_result = engine.run(all_bars, all_signals)

    # 沪深300基准
    print("加载沪深300基准...")
    csi300_bars = load_csi300_kline()
    csi300_result = run_csi300_benchmark(csi300_bars, initial_capital=INITIAL_CAPITAL)

    # 偏差假设声明(成绩可信边界)
    rate_desc = f"{risk_free_rate:.2%}" if risk_free_rate is not None else "默认阈值(无利率数据)"
    bias_notes = [
        f"生存者/look-ahead 偏差:标的池用当前基本面筛选后回测历史"
        f"{'（--strict 已标注,历史快照筛池未实现）' if strict else '（未启用 --strict）'}",
        f"固定利率:回测全程用当前国债收益率 {rate_desc},未用历史利率序列",
        f"滑点: {slippage_rate:.2%}（0=无滑点）",
        "分红数据:已按评估日截断,DPS CAGR 无 look-ahead",
    ]

    print("\n" + "=" * 60)
    report = format_report(strategy_result, csi300_result, benchmark_label="沪深300",
                           bias_notes=bias_notes)
    print(report)

    # 信号明细（最多 50 个）
    show_count = min(50, len(all_signals))
    print(f"\n策略信号明细 ({len(all_signals)} 个，显示前 {show_count} 个):")
    for sig in all_signals[:show_count]:
        ind = stock_indicators.get(sig.code, {}).get(sig.date, {})
        name = STOCKS.get(sig.code, sig.code)
        dy = ind.get("dyield", 0) * 100
        pct = ind.get("percentile", 0)
        price = ind.get("price", 0)
        print(f"  {sig.date} {sig.type:5s} {name}({sig.code}) "
              f"价格:{price:.2f} 股息率:{dy:.1f}% 分位:{pct:.0f}")

    # 交易记录（最多 50 笔）
    show_trades = min(50, len(strategy_result.trades))
    print(f"\n策略交易记录 ({len(strategy_result.trades)} 笔，显示前 {show_trades} 笔):")
    for t in strategy_result.trades[:show_trades]:
        print(f"  {t.date} {t.action:4s} {t.code} {t.shares}股 @ {t.price:.2f} 成本:{t.cost:.2f}")

    return strategy_result, csi300_result


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="真实数据回测（信号逻辑与实盘单一起源）")
    p.add_argument("--pool", default=None, help="标的池文件路径（默认 data/screened_pool.json）")
    p.add_argument("--slippage", type=float, default=0.0, help="滑点率，如 0.001=0.1%%")
    p.add_argument("--strict", action="store_true", help="声明性标注 look-ahead 未缓解（历史快照筛池未实现）")
    args = p.parse_args()
    run_backtest(pool_path=args.pool, slippage_rate=args.slippage, strict=args.strict)
