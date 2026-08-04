"""PercentileSignal tests — 验证分位数策略出场逻辑，含 DPS 增长率保护。

测试 seam: src.percentile_signal.generate_percentile_signals()
输入: stocks_data (list[dict]), holdings (dict), last_signal_date (dict)
输出: list[PercentileSignal]
"""
import pytest
from datetime import datetime, timedelta
from src.percentile_signal import (
    generate_percentile_signals,
    PercentileSignal,
    calc_percentile,
    ENTRY_PERCENTILE,
    EXIT_PERCENTILE,
    ENTRY_YIELD_MIN,
    EXIT_YIELD_MAX,
)


# ── helpers ──

def _make_yield_history(target_percentile: float, current_yield: float,
                        win_size: int = 750) -> tuple[list[float], float]:
    """构建股息率历史序列，使当前股息率处于 target_percentile 分位。

    target_percentile: 0-100, 目标分位。80 = 80% 的历史值 ≤ current_yield。
    current_yield: 当前股息率。
    win_size: 序列长度。

    返回 (history, actual_percentile)。
    """
    if current_yield <= 0:
        return [0.01] * win_size, 50.0

    # 低于当前值的数量
    below_count = int(win_size * (target_percentile / 100))
    above_count = win_size - below_count

    history = []
    # 构建低于 current 的值：从 current * 0.3 ~ current * 0.95
    for i in range(below_count):
        val = current_yield * 0.3 + (current_yield * 0.65) * i / max(below_count, 1)
        history.append(val)
    # 当前值本身
    history.append(current_yield)
    # 构建高于 current 的值：从 current * 1.05 ~ current * 3.0
    for i in range(above_count):
        val = current_yield * 1.05 + (current_yield * 1.95) * i / max(above_count, 1)
        history.append(val)

    pct = calc_percentile(history, current_yield)
    return history, pct


def _make_stock(code: str, name: str, current_yield: float, current_price: float,
                target_pct: float = 85.0) -> dict:
    """构建 stocks_data 条目。target_pct=85 确保触发入场（≥80）。"""
    history, _ = _make_yield_history(target_pct, current_yield)
    return {
        "code": code,
        "name": name,
        "yield_history": history,
        "current_yield": current_yield,
        "current_price": current_price,
    }


def _buy_date(days_ago: int) -> str:
    """生成 N 天前的日期字符串。"""
    return (datetime.now() - timedelta(days=days_ago)).strftime("%Y-%m-%d")


def _make_holdings(entries: list[tuple[str, str, float, str, bool]]) -> dict[str, dict]:
    """构建 holdings dict。

    entries: [(code, name, buy_price, buy_date, halved), ...]
    """
    return {
        code: {"code": code, "name": name, "buy_price": price,
               "buy_date": date, "halved": halved}
        for code, name, price, date, halved in entries
    }


# ── DPS Growth fixtures ──

def _make_growing_dps_dividends() -> list[dict]:
    """构建 DPS 年增 15% 的分红记录（近 5 年）。"""
    records = []
    now = datetime.now()
    for year_offset in range(5):
        year = now.year - year_offset
        ex_date = f"{year}0615"
        # DPS: 从 5 年前倒推，base=0.8，年增 15%
        dps = 0.8 * (1.15 ** (4 - year_offset))
        records.append({
            "exDiviDate": ex_date,
            "cashDiviRMB": round(dps * 10, 2),  # 每 10 股
            "dividendFlag": "是",
            "reportEndDate": f"{year}1231",
        })
    return records


def _make_flat_dps_dividends() -> list[dict]:
    """构建 DPS 多年不变的分红记录。"""
    records = []
    now = datetime.now()
    for year_offset in range(5):
        year = now.year - year_offset
        ex_date = f"{year}0615"
        records.append({
            "exDiviDate": ex_date,
            "cashDiviRMB": 10.0,  # 每股 1 元 / 10
            "dividendFlag": "是",
            "reportEndDate": f"{year}1231",
        })
    return records


def _make_declining_dps_dividends() -> list[dict]:
    """构建 DPS 年降 10% 的分红记录。"""
    records = []
    now = datetime.now()
    for year_offset in range(5):
        year = now.year - year_offset
        ex_date = f"{year}0615"
        dps = 1.5 * (0.9 ** (4 - year_offset))
        records.append({
            "exDiviDate": ex_date,
            "cashDiviRMB": round(dps * 10, 2),
            "dividendFlag": "是",
            "reportEndDate": f"{year}1231",
        })
    return records


# ═══════════════════════════════════════════════════════════
# 现有行为回归测试（确保不改坏已有逻辑）
# ═══════════════════════════════════════════════════════════

class TestExistingEntryBehavior:
    """回归：入场逻辑不变。"""

    def test_entry_triggered_when_conditions_met(self):
        """分位 ≥ 80, 股息率 ≥ 3.5%, 无冷却期 → 触发入场。"""
        stock = _make_stock("sh600036", "招商银行", 0.052, 40.0)
        holdings = {}

        signals = generate_percentile_signals([stock], holdings)

        assert len(signals) == 1
        assert signals[0].type == "entry"

    def test_no_entry_when_percentile_low(self):
        """分位不足 → 不触发入场。"""
        # current_yield 在序列末尾很低 → 分位 ≈ 0
        history = [0.08] * 700 + [0.08, 0.08, 0.03]
        stock = {
            "code": "sh600036", "name": "招商银行",
            "yield_history": history, "current_yield": 0.03,
            "current_price": 50.0,
        }
        signals = generate_percentile_signals([stock], {})
        assert signals == []

    def test_no_entry_when_yield_too_low(self):
        """绝对股息率不够 → 不触发入场。"""
        stock = _make_stock("sh600036", "招商银行", 0.030, 50.0)
        signals = generate_percentile_signals([stock], {})
        assert signals == []


class TestExistingExitBehavior:
    """回归：现有出场逻辑。"""

    def test_exit_triggered_when_yield_below_absolute_min(self):
        """股息率 < 2.5% → 触发清仓。"""
        stock = _make_stock("sh600036", "招商银行", 0.020, 80.0)
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, _buy_date(60), False),
        ])

        signals = generate_percentile_signals([stock], holdings)

        exit_signals = [s for s in signals if s.type.startswith("exit")]
        assert len(exit_signals) == 1
        assert exit_signals[0].type == "exit"

    def test_exit_half_when_percentile_low(self):
        """分位 < 20, 未半卖, 股息率还行 → 触发半卖。"""
        history, pct = _make_yield_history(10.0, 0.065)
        assert pct < EXIT_PERCENTILE, f"测试前提不成立：分位={pct:.0f} >= {EXIT_PERCENTILE}"
        stock = {
            "code": "sh600036", "name": "招商银行",
            "yield_history": history, "current_yield": 0.065,
            "current_price": 30.0,
        }
        holdings = _make_holdings([
            ("sh600036", "招商银行", 30.0, _buy_date(60), False),
        ])

        signals = generate_percentile_signals([stock], holdings)

        half_signals = [s for s in signals if s.type == "exit_half"]
        assert len(half_signals) >= 1

    def test_no_exit_when_min_hold_not_met(self):
        """持仓不足 20 天 → 不出场。"""
        stock = _make_stock("sh600036", "招商银行", 0.020, 80.0)
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, _buy_date(5), False),
        ])

        signals = generate_percentile_signals([stock], holdings)
        assert signals == []

    def test_no_exit_for_non_holding(self):
        """非持仓不检测出场。"""
        stock = _make_stock("sh600036", "招商银行", 0.020, 80.0)
        signals = generate_percentile_signals([stock], {})
        exit_signals = [s for s in signals if s.type.startswith("exit")]
        assert exit_signals == []


# ═══════════════════════════════════════════════════════════
# P0-1: DPS 增长率保护 — 新测试
# ═══════════════════════════════════════════════════════════

class TestExitBlockedByDpsGrowth:
    """DPS 高增长时，不应因股价上涨导致收益率压缩而触发卖出。"""

    def test_no_exit_when_dps_growing_and_yield_compressed(self):
        """DPS 年增 ≥ 10%，股息率 < 2.5%（因股价大涨）→ 不应清仓。"""
        # 股息率被股价推低到 2.0%
        stock = _make_stock("sh600036", "招商银行", 0.020, 100.0)
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, _buy_date(60), False),
        ])
        # DPS 年增 15%
        growing_divs = _make_growing_dps_dividends()
        # 注入分红数据
        stock["dividends"] = growing_divs

        signals = generate_percentile_signals([stock], holdings)
        exit_signals = [s for s in signals if s.type == "exit"]
        assert exit_signals == [], (
            f"DPS增长15%，不应因股价涨而清仓，但触发了: {exit_signals}"
        )

    def test_no_exit_half_when_dps_growing_and_percentile_low(self):
        """DPS 年增 ≥ 10%，分位 < 20（因股价持续大涨）→ 不应半卖。"""
        history, pct = _make_yield_history(10.0, 0.065)
        assert pct < EXIT_PERCENTILE, f"测试前提不成立：分位={pct:.0f} >= {EXIT_PERCENTILE}"
        stock = {
            "code": "sh600036", "name": "招商银行",
            "yield_history": history, "current_yield": 0.065,
            "current_price": 60.0,
            "dividends": _make_growing_dps_dividends(),
        }

        holdings = _make_holdings([
            ("sh600036", "招商银行", 30.0, _buy_date(60), False),
        ])

        signals = generate_percentile_signals([stock], holdings)
        exit_signals = [s for s in signals if s.type.startswith("exit")]
        assert exit_signals == [], (
            f"DPS增长15%，不应因分位低而半卖，但触发了: {exit_signals}"
        )

    def test_exit_still_fires_when_dps_growing_but_below_threshold(self):
        """DPS 年增 < 10%（如 5%）→ 出场逻辑照常触发。"""
        # 构建低增长的 DPS
        low_growth = [
            {"exDiviDate": f"{datetime.now().year - i}0615",
             "cashDiviRMB": round(10.0 * (1.05 ** (4 - i)), 2),
             "dividendFlag": "是", "reportEndDate": f"{datetime.now().year - i}1231"}
            for i in range(5)
        ]
        stock = _make_stock("sh600036", "招商银行", 0.020, 100.0)
        stock["dividends"] = low_growth
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, _buy_date(60), False),
        ])

        signals = generate_percentile_signals([stock], holdings)
        exit_signals = [s for s in signals if s.type == "exit"]
        assert len(exit_signals) >= 1, "DPS增长<10%，应正常清仓"

    def test_exit_still_fires_when_dps_declining(self):
        """DPS 下降 → 出场逻辑照常触发（不影响）。"""
        stock = _make_stock("sh600036", "招商银行", 0.020, 100.0)
        stock["dividends"] = _make_declining_dps_dividends()
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, _buy_date(60), False),
        ])

        signals = generate_percentile_signals([stock], holdings)
        exit_signals = [s for s in signals if s.type == "exit"]
        assert len(exit_signals) >= 1, "DPS下降，应正常清仓"

    def test_no_dividend_data_no_block(self):
        """无分红数据（空/缺失）→ 不阻止出场，保持现有行为。"""
        stock = _make_stock("sh600036", "招商银行", 0.020, 100.0)
        # 不注入 dividends 字段
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, _buy_date(60), False),
        ])

        signals = generate_percentile_signals([stock], holdings)
        exit_signals = [s for s in signals if s.type == "exit"]
        assert len(exit_signals) >= 1, "无分红数据时应正常清仓"


class TestDpsGrowthRateCalculation:
    """DPS CAGR 计算。"""

    def test_dps_cagr_growing_15_percent(self):
        """DPS 年增 15%，CAGR 约为 15%。"""
        from src.percentile_signal import calc_dps_cagr
        divs = _make_growing_dps_dividends()
        cagr = calc_dps_cagr(divs)
        assert 0.12 <= cagr <= 0.18, f"期望 ~15%, 得到 {cagr:.1%}"

    def test_dps_cagr_flat(self):
        """DPS 不变，CAGR 约为 0。"""
        from src.percentile_signal import calc_dps_cagr
        divs = _make_flat_dps_dividends()
        cagr = calc_dps_cagr(divs)
        assert abs(cagr) < 0.03, f"期望 ~0%, 得到 {cagr:.1%}"

    def test_dps_cagr_declining(self):
        """DPS 下降，CAGR 为负。"""
        from src.percentile_signal import calc_dps_cagr
        divs = _make_declining_dps_dividends()
        cagr = calc_dps_cagr(divs)
        assert cagr < -0.05, f"期望负值, 得到 {cagr:.1%}"

    def test_dps_cagr_empty_returns_zero(self):
        """空分红列表返回 0。"""
        from src.percentile_signal import calc_dps_cagr
        assert calc_dps_cagr([]) == 0.0

    def test_dps_cagr_single_year_returns_zero(self):
        """只有 1 年数据，无法计算 CAGR。"""
        from src.percentile_signal import calc_dps_cagr
        single = [{"exDiviDate": "20250615", "cashDiviRMB": 10.0,
                    "dividendFlag": "是", "reportEndDate": "20251231"}]
        assert calc_dps_cagr(single) == 0.0


# ═══════════════════════════════════════════════════════════════
# P2: 利率联动阈值
# ═══════════════════════════════════════════════════════════════

class TestRateLinkedThresholds:
    """入场/出场阈值随十年期国债收益率联动。"""

    def test_defaults_when_no_rate(self):
        """不提供利率 → 回退硬编码默认值 3.5% / 2.5%。"""
        from src.percentile_signal import get_thresholds
        entry, exit_max = get_thresholds()
        assert entry == 0.035
        assert exit_max == 0.025

    def test_entry_is_rate_plus_premium(self):
        """入场 = 国债 + 1% 风险溢价。"""
        from src.percentile_signal import get_thresholds
        entry, _ = get_thresholds(risk_free_rate=0.030)
        assert entry == 0.040  # 3% + 1%

    def test_exit_is_rate(self):
        """出场 = 国债收益率（无溢价）。"""
        from src.percentile_signal import get_thresholds
        _, exit_max = get_thresholds(risk_free_rate=0.030)
        assert exit_max == 0.030

    def test_high_rate_raises_both(self):
        """国债 4% → 入场 5%，出场 4%。"""
        from src.percentile_signal import get_thresholds
        entry, exit_max = get_thresholds(risk_free_rate=0.040)
        assert entry == 0.050
        assert exit_max == 0.040

    def test_low_rate_lowers_both(self):
        """国债 1.5% → 入场 2.5%。"""
        from src.percentile_signal import get_thresholds
        entry, exit_max = get_thresholds(risk_free_rate=0.015)
        assert entry == 0.025
        assert exit_max == 0.015

    def test_zero_rate(self):
        """国债 0%（极端情况）→ 入场 1%，出场 0%。"""
        from src.percentile_signal import get_thresholds
        entry, exit_max = get_thresholds(risk_free_rate=0.0)
        assert entry == 0.01
        assert exit_max == 0.0

    def test_none_rate_same_as_no_arg(self):
        """risk_free_rate=None 等同于不传。"""
        from src.percentile_signal import get_thresholds
        e1, x1 = get_thresholds()
        e2, x2 = get_thresholds(risk_free_rate=None)
        assert e1 == e2
        assert x1 == x2


class TestSignalWithRateLinkedThresholds:
    """信号生成使用动态阈值。"""

    def test_entry_blocked_when_below_rate_linked_threshold(self):
        """国债 4% → 入场阈值 5%，4.5% 股息率不够 → 不触发入场。"""
        from src.percentile_signal import generate_percentile_signals

        # 当前股息率 4.5%，分位 ≥ 80（触发入场），但低于利率联动阈值 5%
        history, pct = _make_yield_history(85.0, 0.045)
        assert pct >= ENTRY_PERCENTILE, f"测试前提: 分位{pct:.0f}≥80"
        stock = {
            "code": "sh600036", "name": "招商银行",
            "yield_history": history, "current_yield": 0.045,
            "current_price": 40.0,
        }

        # 无利率联动时 4.5% ≥ 3.5%，应触发
        signals_default = generate_percentile_signals([stock], {})
        assert len(signals_default) >= 1, "默认阈值下应触发入场"

        # 有利率联动时 4.5% < 5.0%（rate=4%），不应触发
        signals_linked = generate_percentile_signals(
            [stock], {}, risk_free_rate=0.040,
        )
        assert signals_linked == [], (
            f"国债4%时入场阈值5%，4.5%不应触发，但得到: {signals_linked}"
        )

    def test_exit_triggered_earlier_with_higher_rate(self):
        """国债 4% → 出场阈值 4%，3% 股息率触发清仓（旧阈值 2.5% 不会触发）。"""
        from src.percentile_signal import generate_percentile_signals

        stock = {
            "code": "sh600036", "name": "招商银行",
            "yield_history": [0.06] * 750,
            "current_yield": 0.030, "current_price": 60.0,
        }
        holdings = {
            "sh600036": {"code": "sh600036", "name": "招商银行",
                         "buy_price": 40.0, "buy_date": "2026-06-01", "halved": False},
        }

        # 旧阈值: 3.0% ≥ 2.5% → 不触发出场
        signals_old = generate_percentile_signals([stock], holdings)
        exit_old = [s for s in signals_old if s.type == "exit"]
        assert exit_old == [], f"旧阈值2.5%时3%不应触发: {exit_old}"

        # 新阈值: 3.0% < 4.0%（国债4%）→ 触发清仓
        signals_new = generate_percentile_signals(
            [stock], holdings, risk_free_rate=0.040,
        )
        exit_new = [s for s in signals_new if s.type == "exit"]
        assert len(exit_new) >= 1, f"国债4%时出场阈值4%，3%应触发清仓: {exit_new}"

    def test_risk_free_rate_does_not_affect_entry_percentile_check(self):
        """利率联动只影响绝对股息率阈值，不影响分位数条件。"""
        from src.percentile_signal import generate_percentile_signals

        # 分位极低（5%），即使股息率高达 6%，也不应入场
        history = [0.10] * 700 + [0.09] * 50
        stock = {
            "code": "sh600036", "name": "招商银行",
            "yield_history": history, "current_yield": 0.06,
            "current_price": 30.0,
        }

        signals = generate_percentile_signals([stock], {}, risk_free_rate=0.030)
        assert signals == [], "分位不够，即使股息率超过利率联动阈值也不应入场"


# ═══════════════════════════════════════════════════════════════
# T002: evaluation_date 历史回放 — 冷却期/持仓天数以评估日为基准
# ═══════════════════════════════════════════════════════════════

class TestEvaluationDateReplay:
    """evaluation_date 参数:回测回放时,冷却期与持仓天数以评估日而非当前日为基准。

    注:trailing 12M 分红窗口由调用方在构建 stocks_data 时按评估日确定
    （compute_signal_states 消费已构建的 yield_history），故此处不直接测试。
    """

    EVAL_DATE = "2024-06-15"

    def _date_before(self, days: int) -> str:
        """评估日 N 天前的日期字符串。"""
        d = datetime.strptime(self.EVAL_DATE, "%Y-%m-%d") - timedelta(days=days)
        return d.strftime("%Y-%m-%d")

    def test_cooldown_blocks_entry_within_10_days(self):
        """上次出场距评估日 5 天 < 10 → 冷却期未过,不入场。"""
        stock = _make_stock("sh600036", "招商银行", 0.052, 40.0, target_pct=85)
        last_exit = {"sh600036": self._date_before(5)}
        signals = generate_percentile_signals(
            [stock], {}, last_exit, evaluation_date=self.EVAL_DATE,
        )
        assert signals == [], f"冷却期5天<10,不应入场: {signals}"

    def test_cooldown_allows_entry_after_10_days(self):
        """上次出场距评估日 15 天 ≥ 10 → 冷却期过,入场。"""
        stock = _make_stock("sh600036", "招商银行", 0.052, 40.0, target_pct=85)
        last_exit = {"sh600036": self._date_before(15)}
        signals = generate_percentile_signals(
            [stock], {}, last_exit, evaluation_date=self.EVAL_DATE,
        )
        assert len(signals) == 1 and signals[0].type == "entry"

    def test_cooldown_uses_eval_date_not_now(self):
        """同一 last_exit,评估日不同 → 冷却判定不同(证明用评估日而非 now)。"""
        stock = _make_stock("sh600036", "招商银行", 0.052, 40.0, target_pct=85)
        last_exit = {"sh600036": "2024-06-10"}  # 距 06-15 为 5 天,距 06-30 为 20 天
        sig_cooldown = generate_percentile_signals(
            [stock], {}, last_exit, evaluation_date="2024-06-15",
        )
        sig_ok = generate_percentile_signals(
            [stock], {}, last_exit, evaluation_date="2024-06-30",
        )
        assert sig_cooldown == [], "评估日06-15时冷却中(5天<10),不应入场"
        assert len(sig_ok) == 1 and sig_ok[0].type == "entry", "评估日06-30时冷却过(20天),应入场"

    def test_holding_days_block_exit_before_20_days(self):
        """持仓距评估日 5 天 < 20 → 不出场。"""
        stock = _make_stock("sh600036", "招商银行", 0.020, 80.0)  # 2% 触发清仓
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, self._date_before(5), False),
        ])
        signals = generate_percentile_signals(
            [stock], holdings, evaluation_date=self.EVAL_DATE,
        )
        assert signals == [], f"持仓5天<20,不应出场: {signals}"

    def test_holding_days_allows_exit_after_20_days(self):
        """持仓距评估日 25 天 ≥ 20 → 可出场。"""
        stock = _make_stock("sh600036", "招商银行", 0.020, 80.0)
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, self._date_before(25), False),
        ])
        signals = generate_percentile_signals(
            [stock], holdings, evaluation_date=self.EVAL_DATE,
        )
        exit_sigs = [s for s in signals if s.type == "exit"]
        assert len(exit_sigs) == 1

    def test_holding_days_uses_eval_date_not_now(self):
        """同一 buy_date,评估日不同 → 持仓天数判定不同。"""
        stock = _make_stock("sh600036", "招商银行", 0.020, 80.0)
        holdings = _make_holdings([
            ("sh600036", "招商银行", 50.0, "2024-06-01", False),
        ])
        sig_block = generate_percentile_signals(
            [stock], holdings, evaluation_date="2024-06-10",
        )
        sig_exit = generate_percentile_signals(
            [stock], holdings, evaluation_date="2024-07-01",
        )
        assert sig_block == [], "评估日06-10时持仓9天<20,不应出场"
        assert any(s.type == "exit" for s in sig_exit), "评估日07-01时持仓30天≥20,应清仓"

    def test_evaluation_date_none_equivalent_to_now(self):
        """evaluation_date=None 时,行为与不传一致(实盘回归)。"""
        stock = _make_stock("sh600036", "招商银行", 0.052, 40.0, target_pct=85)
        s1 = generate_percentile_signals([stock], {})
        s2 = generate_percentile_signals([stock], {}, evaluation_date=None)
        assert len(s1) == len(s2)
        assert all(a.type == b.type for a, b in zip(s1, s2))
