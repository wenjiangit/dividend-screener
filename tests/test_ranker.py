"""Ranker tests — 验证多维排序，含 DGR 维度和行业相关性约束。

测试 seam: src.ranker.rank()
输入: list[StockData], dividends dict, industries dict
输出: list[RankedStock]（按 total_score 降序）
"""
import pytest
from src.ranker import rank, RankedStock
from src.screener import StockData


# ── helpers ──

def _make_stock(code: str = "sh600036", name: str = "招商银行",
                dividend_yield: float = 0.052, consecutive_years: int = 10,
                roe: float = 0.15, payout_ratio: float = 0.35,
                cashflow_ratio: float = 0.95, market_cap: float = 800e8,
                **kwargs) -> StockData:
    return StockData(
        code=code, name=name, dividend_yield=dividend_yield,
        consecutive_dividend_years=consecutive_years,
        is_st=False, market_cap=market_cap,
        deducted_profit_positive_years=3,
        roe=roe, payout_ratio=payout_ratio,
        debt_ratio=0.65,
        operating_cashflow_to_profit=cashflow_ratio,
    )


def _make_divs(dps_sequence: list[tuple[int, float]]) -> list[dict]:
    """构建分红记录。dps_sequence: [(year, cash_per_10_shares), ...]"""
    return [
        {"exDiviDate": f"{year}0615", "cashDiviRMB": cash,
         "dividendFlag": "是", "reportEndDate": f"{year}1231"}
        for year, cash in dps_sequence
    ]


# ═══════════════════════════════════════════════════════════════
# 现有行为回归
# ═══════════════════════════════════════════════════════════════

class TestExistingRanking:
    """回归：现有 7 维排名逻辑不受损。"""

    def test_ranks_by_total_score_descending(self):
        stocks = [
            _make_stock(code="A", roe=0.20, dividend_yield=0.06),
            _make_stock(code="B", roe=0.10, dividend_yield=0.04),
        ]
        result = rank(stocks)
        assert len(result) == 2
        assert result[0].total_score >= result[1].total_score

    def test_top_n_limit(self):
        stocks = [_make_stock(code=f"s{i}") for i in range(10)]
        result = rank(stocks, top_n=3)
        assert len(result) == 3

    def test_industry_max_per_industry(self):
        industries = {"A": "银行", "B": "银行", "C": "食品饮料"}
        stocks = [
            _make_stock(code="A", roe=0.20, dividend_yield=0.06),
            _make_stock(code="B", roe=0.19, dividend_yield=0.05),
            _make_stock(code="C", roe=0.18, dividend_yield=0.04),
        ]
        result = rank(stocks, industries=industries, max_per_industry=2)
        # A, B same industry → both can stay (cap=2)
        assert len(result) == 3

    def test_industry_cap_enforced(self):
        industries = {"A": "银行", "B": "银行", "C": "银行", "D": "食品饮料"}
        stocks = [
            _make_stock(code="A", roe=0.20, dividend_yield=0.06),
            _make_stock(code="B", roe=0.19, dividend_yield=0.05),
            _make_stock(code="C", roe=0.18, dividend_yield=0.04),
            _make_stock(code="D", roe=0.17, dividend_yield=0.03),
        ]
        result = rank(stocks, industries=industries, max_per_industry=2)
        codes = {s.code for s in result}
        # A, B (top 2 银行) + D (食品饮料) = 3
        assert len(result) == 3
        assert "C" not in codes  # third 银行 kicked


# ═══════════════════════════════════════════════════════════════
# P1-1: DGR 维度
# ═══════════════════════════════════════════════════════════════

class TestDgrDimension:
    """DGR（分红增长率）作为第 8 个排名维度。"""

    def test_dgr_affects_ranking(self):
        """DGR 高的股票得分更高。"""
        # 两只股票除 DGR 外完全相同
        stocks = [
            _make_stock(code="A", roe=0.15, dividend_yield=0.05),
            _make_stock(code="B", roe=0.15, dividend_yield=0.05),
        ]
        dividends = {
            "A": _make_divs([(2025, 15.0), (2024, 13.5), (2023, 12.0), (2022, 10.8), (2021, 10.0)]),
            "B": _make_divs([(2025, 10.0), (2024, 10.0), (2023, 10.0), (2022, 10.0), (2021, 10.0)]),
        }

        result = rank(stocks, dividends=dividends)

        # A (DGR ~10%) 应排在 B (DGR ~0%) 前面
        assert result[0].code == "A"
        assert result[0].score_dgr > result[1].score_dgr

    def test_dgr_missing_dividends_defaults(self):
        """无分红数据时 DGR 得分默认为合理中值。"""
        stocks = [_make_stock(code="A")]
        result = rank(stocks)  # no dividends passed

        assert len(result) == 1
        assert result[0].score_dgr >= 0.0

    def test_dgr_score_in_range(self):
        """DGR 得分在 0-1 范围内。"""
        stocks = [
            _make_stock(code="A"),
            _make_stock(code="B"),
        ]
        dividends = {
            "A": _make_divs([(2025, 20.0), (2024, 10.0), (2023, 5.0)]),
            "B": _make_divs([(2025, 5.0), (2024, 10.0), (2023, 15.0)]),
        }

        result = rank(stocks, dividends=dividends)
        for r in result:
            assert 0.0 <= r.score_dgr <= 1.0, (
                f"{r.code} score_dgr={r.score_dgr} 不在 [0,1] 范围"
            )

    def test_negative_dgr_gets_low_score(self):
        """DGR 为负（分红下降）→ 低分。"""
        stocks = [_make_stock(code="A")]
        dividends = {"A": _make_divs([(2025, 5.0), (2024, 8.0), (2023, 10.0)])}

        result = rank(stocks, dividends=dividends)

        assert result[0].score_dgr < 0.5, f"DGR为负应得低分，实得 {result[0].score_dgr}"


# ═══════════════════════════════════════════════════════════════
# P1-2: 行业相关性约束
# ═══════════════════════════════════════════════════════════════

# 相关性行业组定义
FINANCIAL_GROUP = {"银行", "非银金融", "房地产"}
ENERGY_GROUP = {"石油石化", "煤炭", "有色金属"}


class TestIndustryGroupConstraint:
    """相关行业组总占比限制。"""

    def test_financial_group_capped(self):
        """金融组（银行+非银+房地产）总占比不超过 25%（top 20 中 5 只）。"""
        industries = {
            "A": "银行", "B": "银行", "C": "非银金融",
            "D": "非银金融", "E": "银行", "F": "银行",
            "G": "食品饮料", "H": "食品饮料",
            "I": "汽车", "J": "交通运输",
            "K": "钢铁", "L": "家用电器",
            "M": "石油石化", "N": "煤炭",
            "O": "有色金属", "P": "银行",
            "Q": "银行", "R": "非银金融",
            "S": "机械设备", "T": "医药",
        }
        stocks = [_make_stock(code=c, roe=0.15 - i * 0.002,
                   dividend_yield=0.06 - i * 0.002)
                   for i, c in enumerate(industries.keys())]

        result = rank(
            stocks, top_n=20, industries=industries, max_per_industry=4,
            group_constraints={
                "金融": (FINANCIAL_GROUP, 5),
                "能源资源": (ENERGY_GROUP, 4),
            },
        )

        # 金融组 ≤ 5 只
        financial_codes = {s.code for s in result
                           if industries.get(s.code, "") in FINANCIAL_GROUP}
        assert len(financial_codes) <= 5, (
            f"金融组 {len(financial_codes)} 只 > 上限 5: {financial_codes}"
        )

    def test_energy_group_capped(self):
        """能源资源组（石油石化+煤炭+有色）总占比限制。"""
        industries = {
            "A": "石油石化", "B": "煤炭", "C": "有色金属",
            "D": "有色金属", "E": "煤炭", "F": "石油石化",
            "G": "食品饮料", "H": "银行",
        }
        stocks = [_make_stock(code=c, roe=0.15 - i * 0.005,
                   dividend_yield=0.06 - i * 0.005)
                   for i, c in enumerate(industries.keys())]

        result = rank(
            stocks, industries=industries, max_per_industry=4,
            group_constraints={
                "能源资源": (ENERGY_GROUP, 3),
            },
        )

        energy_codes = {s.code for s in result
                        if industries.get(s.code, "") in ENERGY_GROUP}
        assert len(energy_codes) <= 3, (
            f"能源组 {len(energy_codes)} > 上限 3"
        )

    def test_individual_industry_still_respected(self):
        """单行业上限和组上限同时生效。"""
        industries = {
            "A": "银行", "B": "银行", "C": "银行",
            "D": "银行", "E": "银行", "F": "非银金融",
            "G": "食品饮料",
        }
        stocks = [_make_stock(code=c, roe=0.15 - i * 0.005,
                   dividend_yield=0.06 - i * 0.005)
                   for i, c in enumerate(industries.keys())]

        result = rank(
            stocks, industries=industries, max_per_industry=2,
            group_constraints={
                "金融": (FINANCIAL_GROUP, 3),
            },
        )

        # 单行业：银行 ≤ 2
        bank_codes = {s.code for s in result
                      if industries.get(s.code, "") == "银行"}
        assert len(bank_codes) <= 2, f"银行 {len(bank_codes)} > 上限 2"

        # 组：银行+非银 ≤ 3
        fin_codes = {s.code for s in result
                     if industries.get(s.code, "") in FINANCIAL_GROUP}
        assert len(fin_codes) <= 3, f"金融组 {len(fin_codes)} > 上限 3"

    def test_no_group_constraints_no_effect(self):
        """不传 group_constraints 时行为不变。"""
        stocks = [_make_stock(code=f"s{i}") for i in range(10)]
        result = rank(stocks, top_n=10)
        assert len(result) == 10
