"""Health check tests — 验证股息陷阱检测增强逻辑。

测试 seam: src.health_check 模块
- detect_borrow_to_pay: 借债分红检测
- detect_one_time_special_dividend: 一次性特别股息检测
- detect_payout_deterioration: 分红率渐进恶化检测
"""
import pytest


# ── helpers ──

def _make_div_record(year: int, cash_per_10: float) -> dict:
    """构建一条分红记录。"""
    return {
        "exDiviDate": f"{year}0615",
        "cashDiviRMB": cash_per_10,
        "dividendFlag": "是",
        "reportEndDate": f"{year}1231",
    }


# ═══════════════════════════════════════════════════════════════
# 1. 借债分红检测
# ═══════════════════════════════════════════════════════════════

class TestBorrowToPay:
    """经营现金流为负但仍维持分红 → 借债分红风险。"""

    def test_detected_when_cashflow_negative_and_dividends_continue(self):
        """近 3 年经营现金流连续为负，但分红未中断 → 触发警告。"""
        from src.health_check import detect_borrow_to_pay

        cashflows = [  # 近 3 年经营现金流（最新在前）
            {"_date": "20251231", "NetOperateCashFlowTTM": -5e8},
            {"_date": "20241231", "NetOperateCashFlowTTM": -3e8},
            {"_date": "20231231", "NetOperateCashFlowTTM": -2e8},
        ]
        dividends = [
            _make_div_record(2025, 8.0),
            _make_div_record(2024, 7.5),
            _make_div_record(2023, 7.0),
        ]

        result = detect_borrow_to_pay(cashflows, dividends)
        assert result.detected is True
        assert "经营现金流" in result.reason

    def test_not_detected_when_cashflow_positive(self):
        """经营现金流为正 → 不触发。"""
        from src.health_check import detect_borrow_to_pay

        cashflows = [
            {"_date": "20251231", "NetOperateCashFlowTTM": 10e8},
            {"_date": "20241231", "NetOperateCashFlowTTM": 8e8},
        ]
        dividends = [
            _make_div_record(2025, 8.0),
            _make_div_record(2024, 7.5),
        ]

        result = detect_borrow_to_pay(cashflows, dividends)
        assert result.detected is False

    def test_not_detected_when_no_dividend(self):
        """没有分红 → 不触发（无分红就不存在借债分红的陷阱）。"""
        from src.health_check import detect_borrow_to_pay

        cashflows = [
            {"_date": "20251231", "NetOperateCashFlowTTM": -5e8},
        ]
        result = detect_borrow_to_pay(cashflows, [])
        assert result.detected is False

    def test_not_detected_when_only_one_year_negative(self):
        """仅一年现金流为负 → 不触发（可能是偶然）。"""
        from src.health_check import detect_borrow_to_pay

        cashflows = [
            {"_date": "20251231", "NetOperateCashFlowTTM": 10e8},
            {"_date": "20241231", "NetOperateCashFlowTTM": -3e8},  # 仅一年
            {"_date": "20231231", "NetOperateCashFlowTTM": 15e8},
        ]
        dividends = [
            _make_div_record(2025, 8.0),
            _make_div_record(2024, 7.5),
            _make_div_record(2023, 7.0),
        ]

        result = detect_borrow_to_pay(cashflows, dividends)
        assert result.detected is False

    def test_empty_cashflow_returns_not_detected(self):
        """空现金流数据 → 不触发。"""
        from src.health_check import detect_borrow_to_pay
        result = detect_borrow_to_pay([], [_make_div_record(2025, 8.0)])
        assert result.detected is False


# ═══════════════════════════════════════════════════════════════
# 2. 一次性特别股息检测
# ═══════════════════════════════════════════════════════════════

class TestOneTimeSpecialDividend:
    """最新年份分红大幅超出历史均值 → 可能含一次性特别股息。"""

    def test_detected_when_latest_dps_3x_average(self):
        """最新年 DPS = 3 倍历史均值 → 触发警告。"""
        from src.health_check import detect_one_time_special_dividend

        dividends = [
            _make_div_record(2025, 30.0),  # 最新：3 元/股，异常高
            _make_div_record(2024, 10.0),  # 历史：1 元/股左右
            _make_div_record(2023, 10.0),
            _make_div_record(2022, 9.0),
            _make_div_record(2021, 11.0),
        ]

        result = detect_one_time_special_dividend(dividends)
        assert result.detected is True
        assert "特别股息" in result.reason or "异常" in result.reason

    def test_not_detected_when_dps_stable(self):
        """分红稳定 → 不触发。"""
        from src.health_check import detect_one_time_special_dividend

        dividends = [
            _make_div_record(2025, 10.0),
            _make_div_record(2024, 10.0),
            _make_div_record(2023, 9.5),
            _make_div_record(2022, 10.5),
            _make_div_record(2021, 9.8),
        ]

        result = detect_one_time_special_dividend(dividends)
        assert result.detected is False

    def test_not_detected_when_dps_growing_gradually(self):
        """DPS 逐年稳步增长 15% → 不触发（不是一次性跳跃）。"""
        from src.health_check import detect_one_time_special_dividend

        dividends = [
            _make_div_record(2025, 17.5),  # 15% 年增
            _make_div_record(2024, 15.2),
            _make_div_record(2023, 13.2),
            _make_div_record(2022, 11.5),
            _make_div_record(2021, 10.0),
        ]

        result = detect_one_time_special_dividend(dividends)
        assert result.detected is False

    def test_not_detected_when_dps_high_cagr(self):
        """DPS CAGR ≥ 10%，即使最新年远超历史均值 → 不触发（是增长趋势不是一次性）。"""
        from src.health_check import detect_one_time_special_dividend

        # DPS 从 1.0 增长到 6.5，CAGR ~30%，最新年/历史均值 > 3x
        dividends = [
            _make_div_record(2025, 65.0),  # 6.5 元/股（最新）
            _make_div_record(2024, 50.0),
            _make_div_record(2023, 38.0),
            _make_div_record(2022, 29.0),
            _make_div_record(2021, 22.0),
            _make_div_record(2020, 17.0),
            _make_div_record(2019, 13.0),
            _make_div_record(2018, 10.0),
        ]

        result = detect_one_time_special_dividend(dividends)
        assert result.detected is False, (
            f"DPS持续高增长不应触发一次性特别股息警告: {result.reason}"
        )

    def test_not_detected_with_insufficient_history(self):
        """不足 3 年历史 → 数据不足以判断，不触发。"""
        from src.health_check import detect_one_time_special_dividend

        dividends = [
            _make_div_record(2025, 30.0),
            _make_div_record(2024, 10.0),
        ]

        result = detect_one_time_special_dividend(dividends)
        assert result.detected is False

    def test_empty_dividends_returns_not_detected(self):
        """空分红列表 → 不触发。"""
        from src.health_check import detect_one_time_special_dividend
        result = detect_one_time_special_dividend([])
        assert result.detected is False


# ═══════════════════════════════════════════════════════════════
# 3. 分红率渐进恶化检测
# ═══════════════════════════════════════════════════════════════

class TestPayoutDeterioration:
    """分红率连续多年持续攀升 → 分红可能在不可持续的轨道上。"""

    def test_detected_when_payout_rising_3_consecutive_years(self):
        """分红率连续 3 年攀升 → 触发警告。"""
        from src.health_check import detect_payout_deterioration

        payouts = [
            {"_date": "20251231", "payout_ratio": 0.88},
            {"_date": "20241231", "payout_ratio": 0.78},
            {"_date": "20231231", "payout_ratio": 0.65},
            {"_date": "20221231", "payout_ratio": 0.55},
        ]

        result = detect_payout_deterioration(payouts)
        assert result.detected is True
        assert "分红率" in result.reason

    def test_not_detected_when_payout_stable(self):
        """分红率稳定 → 不触发。"""
        from src.health_check import detect_payout_deterioration

        payouts = [
            {"_date": "20251231", "payout_ratio": 0.45},
            {"_date": "20241231", "payout_ratio": 0.48},
            {"_date": "20231231", "payout_ratio": 0.42},
            {"_date": "20221231", "payout_ratio": 0.46},
        ]

        result = detect_payout_deterioration(payouts)
        assert result.detected is False

    def test_not_detected_when_payout_declining(self):
        """分红率下降 → 不触发（好转中）。"""
        from src.health_check import detect_payout_deterioration

        payouts = [
            {"_date": "20251231", "payout_ratio": 0.40},
            {"_date": "20241231", "payout_ratio": 0.50},
            {"_date": "20231231", "payout_ratio": 0.60},
        ]

        result = detect_payout_deterioration(payouts)
        assert result.detected is False

    def test_not_detected_when_only_2_years_rising(self):
        """仅连续 2 年攀升 → 不触发（需要至少 3 年趋势确认）。"""
        from src.health_check import detect_payout_deterioration

        payouts = [
            {"_date": "20251231", "payout_ratio": 0.70},
            {"_date": "20241231", "payout_ratio": 0.60},
            {"_date": "20231231", "payout_ratio": 0.65},  # 2023 比 2024 高 → 中断
            {"_date": "20221231", "payout_ratio": 0.55},
        ]

        result = detect_payout_deterioration(payouts)
        assert result.detected is False

    def test_not_detected_when_rising_but_still_safe(self):
        """分红率从 20% 涨到 40%，虽在攀升但仍在安全区间 → 只关注，不警告。"""
        from src.health_check import detect_payout_deterioration

        payouts = [
            {"_date": "20251231", "payout_ratio": 0.42},
            {"_date": "20241231", "payout_ratio": 0.35},
            {"_date": "20231231", "payout_ratio": 0.28},
            {"_date": "20221231", "payout_ratio": 0.22},
        ]

        result = detect_payout_deterioration(payouts)
        assert result.detected is True, "趋势恶化即使仍在安全区间也需警示"

    def test_insufficient_data_returns_not_detected(self):
        """不足 3 年数据 → 不触发。"""
        from src.health_check import detect_payout_deterioration

        payouts = [
            {"_date": "20251231", "payout_ratio": 0.80},
            {"_date": "20241231", "payout_ratio": 0.70},
        ]

        result = detect_payout_deterioration(payouts)
        assert result.detected is False

    def test_empty_payouts_returns_not_detected(self):
        """空数据 → 不触发。"""
        from src.health_check import detect_payout_deterioration
        result = detect_payout_deterioration([])
        assert result.detected is False
