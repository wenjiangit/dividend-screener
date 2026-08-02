"""Ranker — 标的池排序器。

按多维指标综合评分，含护城河评估 + 绝对股息率加成 + DGR 分红增长率。
选出 Top N 只兼具「便宜」+「优质」+「持久」+「成长」的红利股。
"""
from dataclasses import dataclass, field
from src.screener import StockData
from src.percentile_signal import calc_dps_cagr


# ── 护城河评分（1=弱, 2=中, 3=强）──
# 强: 品牌/成本/渠道/网络效应带来的持久竞争优势
# 中: 牌照/区位优势，有壁垒但天花板可见
# 弱: 周期性强、同质化竞争、或无定价权
MOAT_SCORES: dict[str, int] = {
    # 强护城河 (3)
    "sh600519": 3,  # 贵州茅台 — 品牌垄断
    "sh600036": 3,  # 招商银行 — 零售银行之王
    "sh600660": 3,  # 福耀玻璃 — 全球汽车玻璃成本领先
    "sh600887": 3,  # 伊利股份 — 液态奶渠道+品牌
    "sh601318": 3,  # 中国平安 — 综合金融交叉销售
    # 中等护城河 (2)
    "sz000333": 2,  # 美的集团 — 白电双寡头
    "sz000651": 2,  # 格力电器 — 空调技术壁垒
    "sh600600": 2,  # 青岛啤酒 — 百年品牌
    "sh600809": 2,  # 山西汾酒 — 清香型唯一龙头
    "sh600377": 2,  # 宁沪高速 — 最繁忙路段
    "sh600018": 2,  # 上港集团 — 全球第一大港
    "sh601298": 2,  # 青岛港 — 山东唯一大港
    "sh600585": 2,  # 海螺水泥 — T型战略成本优势
    "sh601088": 2,  # 中国神华 — 煤电运一体化
    # 弱护城河 (1) — 默认值，其余未列出均为 1
}


@dataclass
class RankedStock:
    code: str
    name: str
    dividend_yield: float
    roe: float
    payout_ratio: float
    debt_ratio: float
    consecutive_dividend_years: int
    operating_cashflow_to_profit: float
    market_cap: float

    # 分项得分（0-1）
    score_moat: float = 0.0
    score_dy_relative: float = 0.0           # 相对估值：分位数
    score_dy_absolute: float = 0.0           # 绝对股息率：>4% 加成
    score_quality: float = 0.0               # ROE
    score_stability: float = 0.0             # 分红年限
    score_payout: float = 0.0                # 分红率合理性
    score_cashflow: float = 0.0              # 现金流质量
    score_dgr: float = 0.0                   # 分红增长率（DGR）

    total_score: float = 0.0

    dps_cagr: float = 0.0                    # DPS 年化复合增长率


def _percentile_rank(values: list[float], val: float) -> float:
    """计算 val 在 values 中的百分位排名（0-1）。"""
    if not values:
        return 0.5
    below = sum(1 for v in values if v <= val)
    return below / len(values)


def _payout_score(payout: float) -> float:
    """分红率得分：30-60% 区间最优。"""
    if 0.30 <= payout <= 0.60:
        return 1.0
    if 0.25 <= payout < 0.30:
        return 0.7 + (payout - 0.25) / 0.05 * 0.3
    if 0.60 < payout <= 0.80:
        return 1.0 - (payout - 0.60) / 0.20 * 0.6
    if payout < 0.25:
        return max(0.0, payout / 0.25 * 0.7)
    return max(0.0, 0.4 - (payout - 0.80) / 0.20 * 0.4)


def _absolute_yield_score(dividend_yield: float) -> float:
    """绝对股息率得分：≥ 4% 开始加分，≥ 7% 满分。

    映射: 3.5%→0, 4.0%→0.14, 5.0%→0.43, 6.0%→0.71, 7.0%→1.0
    """
    if dividend_yield <= 0.035:
        return 0.0
    return min(1.0, (dividend_yield - 0.035) / 0.035)


def _moat_score(code: str) -> float:
    """护城河得分（0-1）。默认弱护城河=0.33。"""
    raw = MOAT_SCORES.get(code, 1)
    return raw / 3.0  # 归一化到 0-1


def _dgr_score(dps_cagr: float) -> float:
    """DGR 得分：分红增长率越高越好。

    映射: ≤0%→0, 5%→0.5, ≥10%→1.0
    """
    if dps_cagr <= 0:
        return 0.0
    return min(1.0, dps_cagr / 0.10)


def rank(stocks: list[StockData], top_n: int = 20, *,
         industries: dict[str, str] | None = None,
         max_per_industry: int = 4,
         dividends: dict[str, list[dict]] | None = None,
         group_constraints: dict[str, tuple[set[str], int]] | None = None,
         ) -> list[RankedStock]:
    """多维评分排序，返回 Top N，含行业分散 + 行业组相关性约束。

    评分维度与权重（8 维）：
      护城河 (18%): 定性评估企业持久竞争优势
      ROE (18%): 在池中的百分位排名
      股息率-相对 (12%): 在池中的百分位——"比自己历史便宜多少"
      股息率-绝对 (10%): 绝对股息率，≥4% 开始加分
      分红稳定性 (12%): 连续分红年限 / 15
      分红率合理性 (10%): 30-60% 区间最优
      现金流 (10%): 经营现金流/净利润的百分位
      分红增长率 (10%): DPS CAGR，≥10% 满分

    行业分散: 每个行业最多 max_per_industry 只（默认 4）。

    行业组约束: group_constraints = {"金融": ({"银行","非银金融"}, 5), ...}
    组内所有行业合计不超过上限。
    """
    if not stocks:
        return []

    dy_vals = [s.dividend_yield for s in stocks]
    roe_vals = [s.roe for s in stocks]
    cf_vals = [s.operating_cashflow_to_profit for s in stocks]

    ranked_all = []
    for s in stocks:
        score_moat = _moat_score(s.code)
        score_dy_relative = _percentile_rank(dy_vals, s.dividend_yield)
        score_dy_absolute = _absolute_yield_score(s.dividend_yield)
        score_quality = _percentile_rank(roe_vals, s.roe)
        score_stability = min(1.0, s.consecutive_dividend_years / 15.0)
        score_payout = _payout_score(s.payout_ratio)
        score_cashflow = _percentile_rank(cf_vals, s.operating_cashflow_to_profit)

        # DGR
        div_list = dividends.get(s.code, []) if dividends else []
        dps_cagr = calc_dps_cagr(div_list) if div_list else 0.0
        score_dgr = _dgr_score(dps_cagr)

        total = (
            0.18 * score_moat
            + 0.18 * score_quality
            + 0.12 * score_dy_relative
            + 0.10 * score_dy_absolute
            + 0.12 * score_stability
            + 0.10 * score_payout
            + 0.10 * score_cashflow
            + 0.10 * score_dgr
        )

        ranked_all.append(RankedStock(
            code=s.code, name=s.name,
            dividend_yield=s.dividend_yield, roe=s.roe,
            payout_ratio=s.payout_ratio, debt_ratio=s.debt_ratio,
            consecutive_dividend_years=s.consecutive_dividend_years,
            operating_cashflow_to_profit=s.operating_cashflow_to_profit,
            market_cap=s.market_cap,
            score_moat=score_moat,
            score_dy_relative=score_dy_relative,
            score_dy_absolute=score_dy_absolute,
            score_quality=score_quality,
            score_stability=score_stability,
            score_payout=score_payout,
            score_cashflow=score_cashflow,
            score_dgr=score_dgr,
            total_score=total,
            dps_cagr=dps_cagr,
        ))

    ranked_all.sort(key=lambda r: r.total_score, reverse=True)

    if (industries and max_per_industry > 0) or group_constraints:
        selected = []
        industry_counts: dict[str, int] = {}
        group_counts: dict[str, int] = {}

        # 初始化组计数器
        if group_constraints:
            for group_name in group_constraints:
                group_counts[group_name] = 0

        for r in ranked_all:
            code = r.code
            ind = industries.get(code, "其他") if industries else "其他"

            # 检查单行业上限
            count = industry_counts.get(ind, 0)
            if count >= max_per_industry:
                continue

            # 检查组上限
            blocked_by_group = False
            if group_constraints:
                for group_name, (group_industries, cap) in group_constraints.items():
                    if ind in group_industries:
                        if group_counts[group_name] >= cap:
                            blocked_by_group = True
                            break

            if blocked_by_group:
                continue

            selected.append(r)
            industry_counts[ind] = count + 1

            if group_constraints:
                for group_name, (group_industries, _) in group_constraints.items():
                    if ind in group_industries:
                        group_counts[group_name] += 1

            if len(selected) >= top_n:
                break

        return selected

    return ranked_all[:top_n]
