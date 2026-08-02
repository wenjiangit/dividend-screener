#!/usr/bin/env python3
"""构建投资面板 HTML — 纸面持仓 + 关注池一览。

读取 data/ 下 JSON + 拉取实时行情 → 注入 HTML 模板 → 输出 dashboard.html。
双击 dashboard.html 即可在浏览器中查看。

用法: python scripts/build_dashboard.py
"""
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.data_pipeline import _run_westock, fetch_batch_quotes, fetch_batch_dividends
from src.percentile_signal import get_thresholds

# ── 路径 ──
DATA_DIR = Path(__file__).parent.parent / "data"
HOLDINGS_PATH = DATA_DIR / "holdings.json"
POOL_PATH = DATA_DIR / "screened_pool.json"
OUTPUT_PATH = Path(__file__).parent.parent / "dashboard.html"

# ── 资金模型 ──
TOTAL_CAPITAL = 500_000
MAX_POSITIONS = 8
PER_POSITION_ALLOCATION = TOTAL_CAPITAL / MAX_POSITIONS  # 62,500


# ═══════════════════════════════════════════════════════════════
# 数据加载
# ═══════════════════════════════════════════════════════════════

def load_holdings() -> list[dict]:
    """加载纸面持仓。"""
    if not HOLDINGS_PATH.exists():
        return []
    raw = json.loads(HOLDINGS_PATH.read_text(encoding="utf-8"))
    return raw.get("holdings", [])


def load_pool() -> list[dict]:
    """加载标的池（已含排名和得分）。"""
    if not POOL_PATH.exists():
        return []
    return json.loads(POOL_PATH.read_text(encoding="utf-8"))


# ═══════════════════════════════════════════════════════════════
# 盈亏计算
# ═══════════════════════════════════════════════════════════════

def compute_position_summary(holding: dict, current_price: float,
                              trailing_div_per_share: float) -> dict:
    """计算单笔持仓的盈亏摘要。

    holding: {code, name, buy_price, buy_date, halved?}
    current_price: 当前股价
    trailing_div_per_share: 买入后每股累计分红（仅含除权日在买入日期之后的分红）

    返回 summary dict。
    """
    code = holding["code"]
    name = holding.get("name", code)
    buy_price = holding.get("buy_price", 0)
    buy_date = holding.get("buy_date", "")
    halved = holding.get("halved", False)

    # 按等权分配计算买入股数（向下取整到 100 股）
    allocation = PER_POSITION_ALLOCATION
    if halved:
        allocation /= 2  # 已半卖，剩余仓位减半

    raw_shares = allocation / buy_price if buy_price > 0 else 0
    shares = int(raw_shares // 100) * 100

    cost = shares * buy_price
    current_value = shares * current_price
    dividend_income = shares * trailing_div_per_share

    # 总回报 = 当前市值 + 已收分红 - 成本
    total_return = current_value + dividend_income - cost
    total_return_pct = total_return / cost * 100 if cost > 0 else 0

    # 纯价格回报
    price_return = current_value - cost
    price_return_pct = price_return / cost * 100 if cost > 0 else 0

    return {
        "code": code,
        "name": name,
        "buy_price": buy_price,
        "buy_date": buy_date,
        "current_price": current_price,
        "shares": shares,
        "allocation": allocation,
        "cost": round(cost, 2),
        "current_value": round(current_value, 2),
        "dividend_income": round(dividend_income, 2),
        "total_return": round(total_return, 2),
        "total_return_pct": round(total_return_pct, 2),
        "price_return_pct": round(price_return_pct, 2),
        "halved": halved,
        "trailing_div_per_share": round(trailing_div_per_share, 4),
    }


def _dividend_since_buy(dividends: list[dict], buy_date: str) -> float:
    """计算买入日期之后的每股累计现金分红。

    只含除权日 >= buy_date 的分红记录。
    """
    if not buy_date:
        return 0.0
    try:
        buy_dt = datetime.strptime(buy_date, "%Y-%m-%d")
    except ValueError:
        return 0.0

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
        if ex_date >= buy_dt:
            total += float(div.get("cashDiviRMB", 0)) / 10
    return total


# ═══════════════════════════════════════════════════════════════
# 决策标签
# ═══════════════════════════════════════════════════════════════

def determine_label(code: str, current_yield: float, pool_codes: set[str]) -> dict:
    """根据信号逻辑确定持仓决策标签。

    返回 {"label": str, "class": str, "reason": str}
    """
    # 池外持仓
    if code not in pool_codes:
        return {
            "label": "⦿ 观望",
            "class": "label-watch",
            "reason": "已不在标的池中，不再加仓，继续跟踪出场",
        }

    # 清仓条件：股息率跌破绝对底线（利率联动）
    _, exit_max = get_thresholds()
    if current_yield < exit_max:
        return {
            "label": "✕ 该走了",
            "class": "label-exit",
            "reason": f"股息率 {current_yield:.1%} < {exit_max:.1%}，触发清仓条件",
        }

    # 正常持有
    return {
        "label": "✓ 持有",
        "class": "label-hold",
        "reason": "未触发出场条件",
    }


# ═══════════════════════════════════════════════════════════════
# 入池理由生成
# ═══════════════════════════════════════════════════════════════

def _moat_desc(score: int) -> str:
    if score == 3:
        return "强护城河"
    if score == 2:
        return "中等护城河"
    return "护城河较弱"


def _score_highlight(stock: dict) -> list[str]:
    """找出得分最高的 2-3 个维度用于生成总结句。"""
    highlights = []

    if stock.get("moat", 1) >= 2:
        highlights.append(_moat_desc(stock["moat"]))

    roe = stock.get("roe", 0)
    if roe >= 0.15:
        highlights.append(f"ROE {roe:.0%}")

    dy = stock.get("dividend_yield", 0)
    if dy >= 0.05:
        highlights.append(f"股息率 {dy:.1%}")

    payout = stock.get("payout_ratio", 0)
    if 0.30 <= payout <= 0.60:
        highlights.append("分红率合理")

    return highlights[:3]


def generate_entry_reason(stock: dict, rank: int) -> str:
    """为标的池股票生成人类可读的入池理由总结句。"""
    highlights = _score_highlight(stock)

    if not highlights:
        return "综合评分入选标的池"

    parts = "、".join(highlights)

    total_score = stock.get("total_score", 0)
    score_display = f"{total_score * 100:.0f}" if total_score <= 1 else f"{total_score:.1f}"

    return f"{parts}，综合得分 {score_display}分，池内排第 {rank}"


# ═══════════════════════════════════════════════════════════════
# HTML 模板
# ═══════════════════════════════════════════════════════════════

HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN" data-theme="dark">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>红利股投资面板</title>
<style>
  :root {
    /* Dataviz validated palette — dark mode (UI chrome adapted for readability) */
    --page:        #0d0d0d;
    --surface-1:   #1a1a19;
    --card-bg:     #242422;  /* lifted from surface-1 for card hierarchy */
    --border:      #383835;  /* baseline — visible card separation */
    --border-subtle: #2c2c2a;  /* hairline — inner dividers */
    --text-primary:   #ffffff;
    --text-secondary: #c3c2b7;
    --text-muted:     #898781;

    /* Categorical (fixed order, never cycled) */
    --series-1: #3987e5;  /* blue */
    --series-2: #d95926;  /* orange */
    --series-3: #199e70;  /* aqua */
    --series-4: #c98500;  /* yellow */

    /* Status (reserved — never reused for series) */
    --status-good:     #0ca30c;
    --status-warning:  #fab219;
    --status-serious:  #ec835a;
    --status-critical: #d03b3b;

    /* Sequential blue ramp (dark steps) */
    --seq-600: #184f95;
    --seq-500: #256abf;
    --seq-400: #3987e5;

    font-family: system-ui, -apple-system, "Segoe UI", "PingFang SC",
                 "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  }
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { background: var(--page); color: var(--text-primary); min-height: 100vh; }
  a { color: var(--series-1); text-decoration: none; }

  /* ── Top Bar (KPI Row) ── */
  .topbar {
    display: flex; gap: 1px; padding: 16px 24px;
    background: var(--surface-1); border-bottom: 1px solid var(--border);
  }
  .stat-card {
    flex: 1; padding: 14px 18px; border-radius: 8px;
    background: var(--card-bg); border: 1px solid var(--border);
    text-align: center;
  }
  .stat-card .value {
    font-size: 22px; font-weight: 700; font-variant-numeric: tabular-nums;
    color: var(--text-primary);
  }
  .stat-card .label { font-size: 12px; color: var(--text-secondary); margin-top: 4px; }
  .stat-card .value.up { color: var(--status-good); }
  .stat-card .value.down { color: var(--status-critical); }

  /* ── Main Layout ── */
  .main {
    display: flex; gap: 1px; padding: 1px 24px 24px;
    min-height: calc(100vh - 120px);
  }
  .column { flex: 1; display: flex; flex-direction: column; gap: 1px; }

  .section-header {
    padding: 12px 18px; font-size: 12px; font-weight: 600;
    color: var(--text-muted); letter-spacing: 0.08em; text-transform: uppercase;
    background: var(--surface-1); border-radius: 8px 8px 0 0;
    border: 1px solid var(--border); border-bottom: none;
  }

  /* ── Position Card ── */
  .pos-card {
    background: var(--card-bg); border: 1px solid var(--border);
    border-radius: 0; padding: 16px 18px;
    cursor: pointer; transition: background .12s;
  }
  .pos-card:hover { background: #2c2c2a; }
  .pos-card:last-child { border-radius: 0 0 8px 8px; }

  .pos-card .row1 {
    display: flex; align-items: center; justify-content: space-between;
  }
  .pos-card .stock-name { font-size: 16px; font-weight: 600; color: var(--text-primary); }
  .pos-card .stock-code { font-size: 12px; color: var(--text-secondary); margin-left: 8px; }

  .pos-card .row2 {
    display: flex; align-items: baseline; gap: 12px; margin-top: 8px;
  }
  .pos-card .price-line { font-size: 13px; color: var(--text-secondary); }
  .pos-card .price-line span { color: var(--text-primary); font-weight: 500; }
  .pos-card .pnl { font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; }
  .pos-card .pnl.up { color: var(--status-good); }
  .pos-card .pnl.down { color: var(--status-critical); }
  .pos-card .pnl-amount { font-size: 13px; color: var(--text-secondary); margin-top: 2px; }

  /* ── Labels (status palette, always with icon+label) ── */
  .label-tag {
    display: inline-flex; align-items: center; gap: 4px;
    padding: 2px 10px; border-radius: 10px;
    font-size: 11px; font-weight: 600; letter-spacing: 0.03em;
  }
  .label-hold { background: rgba(12,163,12,.12); color: var(--status-good); }
  .label-exit { background: rgba(208,59,59,.12); color: var(--status-critical); }
  .label-watch { background: rgba(236,131,90,.12); color: var(--status-serious); }
  .label-entry { background: rgba(57,135,229,.12); color: var(--series-1); }

  /* ── Expandable detail ── */
  .pos-detail {
    display: none; margin-top: 12px; padding-top: 12px;
    border-top: 1px solid var(--border-subtle);
    font-size: 13px; color: var(--text-secondary); line-height: 1.8;
  }
  .pos-card.open .pos-detail { display: block; }
  .pos-detail strong { color: var(--text-primary); font-weight: 600; }
  .expand-hint { font-size: 11px; color: var(--text-muted); margin-left: 8px; }

  /* ── Cash bar ── */
  .cash-bar {
    background: var(--card-bg); border: 1px solid var(--border);
    border-radius: 0 0 8px 8px; padding: 14px 18px;
    display: flex; justify-content: space-between; align-items: center;
  }
  .cash-bar .cash-label { font-size: 14px; color: var(--text-secondary); }
  .cash-bar .cash-value { font-size: 18px; font-weight: 700; font-variant-numeric: tabular-nums; color: var(--text-primary); }

  /* ── Pool list ── */
  .pool-item {
    background: var(--card-bg); border: 1px solid var(--border);
    border-radius: 0; padding: 14px 18px;
    transition: background .12s;
  }
  .pool-item:hover { background: #242422; }
  .pool-item:last-child { border-radius: 0 0 8px 8px; }

  .pool-item .rank {
    display: inline-flex; align-items: center; justify-content: center;
    width: 28px; height: 28px; border-radius: 6px; font-size: 12px; font-weight: 700;
    background: var(--page); color: var(--text-muted); margin-right: 10px;
    font-variant-numeric: tabular-nums;
  }
  .pool-item .rank.top3 { background: rgba(201,133,0,.15); color: var(--series-4); }
  .pool-item .stock-name { font-size: 14px; font-weight: 600; color: var(--text-primary); }
  .pool-item .score { font-size: 13px; color: var(--series-1); font-weight: 600; margin-left: 8px; font-variant-numeric: tabular-nums; }
  .pool-item .reason { font-size: 12px; color: var(--text-secondary); margin-top: 6px; line-height: 1.6; }
  .pool-item .tags { margin-top: 6px; display: flex; gap: 6px; flex-wrap: wrap; }
  .pool-item .tag {
    font-size: 10px; padding: 2px 8px; border-radius: 8px;
    background: var(--page); border: 1px solid var(--border-subtle); color: var(--text-muted);
  }
  .pool-item .tag.highlight { color: var(--series-1); }

  .pool-item .held-badge {
    display: inline-flex; align-items: center; gap: 3px;
    font-size: 10px; padding: 1px 8px; border-radius: 8px;
    background: rgba(12,163,12,.12); color: var(--status-good); margin-left: 8px;
    vertical-align: middle;
  }

  /* ── Empty / Error state ── */
  .empty-state {
    background: var(--card-bg); border: 1px solid var(--border);
    border-radius: 0 0 8px 8px; padding: 48px 18px; text-align: center;
    color: var(--text-muted); font-size: 14px;
  }

  /* ── Footer ── */
  .footer {
    text-align: center; padding: 12px; font-size: 11px; color: var(--text-muted);
  }
</style>
</head>
<body>

<!-- ═══ Top Bar ═══ -->
<div class="topbar">
  <div class="stat-card">
    <div class="value">¥{total_assets}</div>
    <div class="label">总资产</div>
  </div>
  <div class="stat-card">
    <div class="value {pnl_class}">{total_pnl_pct}</div>
    <div class="label">总盈亏 ({total_pnl_amount})</div>
  </div>
  <div class="stat-card">
    <div class="value">¥{cash_amount}</div>
    <div class="label">现金 ({cash_pct})</div>
  </div>
  <div class="stat-card">
    <div class="value">{pos_count}/{max_positions}</div>
    <div class="label">持仓</div>
  </div>
  <div class="stat-card">
    <div class="value">{pool_count}</div>
    <div class="label">标的池</div>
  </div>
</div>

<!-- ═══ Main Content ═══ -->
<div class="main">
  <!-- Left: Positions -->
  <div class="column">
    <div class="section-header">纸面持仓</div>
    {positions_html}
    {cash_html}
  </div>

  <!-- Right: Watch Pool -->
  <div class="column">
    <div class="section-header">关注池</div>
    {pool_html}
  </div>
</div>

<div class="footer">
  红利股投资助手 · 纸面跟踪 · 生成于 {build_time} · 仅供参考，不构成投资建议
</div>

<script>
document.querySelectorAll('.pos-card').forEach(card => {
  card.addEventListener('click', () => card.classList.toggle('open'));
});
</script>
</body>
</html>"""


# ═══════════════════════════════════════════════════════════════
# HTML 片段构建
# ═══════════════════════════════════════════════════════════════

def _fmt_price(p: float) -> str:
    return f"{p:.2f}"


def _fmt_amount(v: float) -> str:
    if abs(v) >= 10000:
        return f"{v/10000:.1f}万"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    return f"{v:.2f}"


def _pnl_class_attr(pnl_pct: float) -> str:
    if pnl_pct > 0:
        return "up"
    if pnl_pct < 0:
        return "down"
    return ""


def build_positions_html(summaries: list[dict]) -> str:
    if not summaries:
        return '<div class="empty-state">暂无持仓</div>'

    cards = []
    for s in summaries:
        pnl_class = _pnl_class_attr(s["total_return_pct"])
        pnl_sign = "+" if s["total_return"] >= 0 else ""
        label = s.get("label", {})
        halved_note = " <span style='color:var(--orange);font-size:11px'>已半卖</span>" if s["halved"] else ""

        card = f"""<div class="pos-card">
  <div class="row1">
    <span>
      <span class="stock-name">{s["name"]}</span>
      <span class="stock-code">{s["code"]}</span>
    </span>
    <span>
      <span class="label-tag {label.get("class", "")}">{label.get("label", "—")}</span>
      <span class="expand-hint">▼</span>
    </span>
  </div>
  <div class="row2">
    <span class="price-line">
      成本 <span>¥{_fmt_price(s["buy_price"])}</span>
      &nbsp;→&nbsp;
      现价 <span>¥{_fmt_price(s["current_price"])}</span>
      {halved_note}
    </span>
  </div>
  <div class="pnl {pnl_class}">{pnl_sign}{s["total_return_pct"]}%</div>
  <div class="pnl-amount">{pnl_sign}¥{_fmt_amount(s["total_return"])}（含分红 ¥{_fmt_amount(s["dividend_income"])}）</div>
  <div class="pos-detail">
    <strong>买入日期：</strong>{s["buy_date"]}<br>
    <strong>买入价：</strong>¥{_fmt_price(s["buy_price"])}
    &nbsp;|&nbsp;
    <strong>当前价：</strong>¥{_fmt_price(s["current_price"])}<br>
    <strong>持仓股数：</strong>{s["shares"]:,} 股
    &nbsp;|&nbsp;
    <strong>分配金额：</strong>¥{_fmt_amount(s["allocation"])}<br>
    <strong>投入成本：</strong>¥{_fmt_amount(s["cost"])}
    &nbsp;|&nbsp;
    <strong>当前市值：</strong>¥{_fmt_amount(s["current_value"])}<br>
    <strong>累计分红：</strong>¥{_fmt_amount(s["dividend_income"])}
    （每股 ¥{s["trailing_div_per_share"]:.4f}）<br>
    <strong>价格回报：</strong>{s["price_return_pct"]:+.2f}%
    &nbsp;|&nbsp;
    <strong>总回报（含分红）：</strong>{s["total_return_pct"]:+.2f}%<br>
    <strong>决策标签：</strong>{label.get("reason", "")}
  </div>
</div>"""
        cards.append(card)

    return "\n".join(cards)


def build_cash_html(cash: float) -> str:
    pct = cash / TOTAL_CAPITAL * 100
    return f"""<div class="cash-bar">
  <span class="cash-label">💵 可用现金</span>
  <span class="cash-value">¥{_fmt_amount(cash)} <span style="font-size:13px;color:var(--text-dim);font-weight:400">({pct:.1f}%)</span></span>
</div>"""


def build_pool_html(pool_stocks: list[dict], held_codes: set[str]) -> str:
    if not pool_stocks:
        return '<div class="empty-state">标的池为空，请先运行 scripts/build_pool.py</div>'

    items = []
    for i, s in enumerate(pool_stocks):
        rank = i + 1
        rank_class = "top3" if rank <= 3 else ""
        score = s.get("total_score", 0)
        score_str = f"{score * 100:.0f}" if score <= 1 else f"{score:.1f}"

        reason = generate_entry_reason(s, rank)
        is_held = s["code"] in held_codes

        # 维度标签
        tags = []
        moat = s.get("moat", 1)
        tags.append(f'<span class="tag{" highlight" if moat >= 3 else ""}">🛡 {_moat_desc(moat)}</span>')
        roe = s.get("roe", 0)
        tags.append(f'<span class="tag{" highlight" if roe >= 0.15 else ""}">ROE {roe:.1%}</span>')
        dy = s.get("dividend_yield", 0)
        tags.append(f'<span class="tag{" highlight" if dy >= 0.05 else ""}">股息率 {dy:.1%}</span>')

        held_badge = ' <span class="held-badge">已持有</span>' if is_held else ""

        items.append(f"""<div class="pool-item">
  <span class="rank {rank_class}">{rank}</span>
  <span class="stock-name">{s["name"]}</span>{held_badge}
  <span class="score">{score_str}分</span>
  <div class="reason">{reason}</div>
  <div class="tags">{''.join(tags)}</div>
</div>""")

    return "\n".join(items)


# ═══════════════════════════════════════════════════════════════
# 主流程
# ═══════════════════════════════════════════════════════════════

def build():
    print("🏗️  构建投资面板...")

    # 1. 加载数据
    holdings = load_holdings()
    pool = load_pool()
    pool_codes = {s["code"] for s in pool}

    print(f"  持仓: {len(holdings)} 只")
    print(f"  标的池: {len(pool)} 只")

    # 2. 收集需要行情的所有代码
    all_codes = [h["code"] for h in holdings]
    # 关注池中已持有的不需要重复拉
    held_set = {h["code"] for h in holdings}
    for s in pool:
        if s["code"] not in held_set:
            all_codes.append(s["code"])

    # 3. 拉取实时行情
    print(f"  📡 获取行情 ({len(all_codes)} 只)...")
    quotes = fetch_batch_quotes(all_codes) if all_codes else {}

    # 4. 拉取分红数据（用于含分红回报）
    holding_codes = [h["code"] for h in holdings]
    div_data = {}
    if holding_codes:
        print(f"  📡 获取分红数据 ({len(holding_codes)} 只)...")
        div_data = fetch_batch_dividends(holding_codes, years=1, max_workers=3)

    # 5. 计算每只持仓的盈亏摘要
    summaries = []
    total_cost = 0.0
    total_value = 0.0
    total_div = 0.0

    for h in holdings:
        code = h["code"]
        quote = quotes.get(code, {})
        current_price = quote.get("price", h.get("buy_price", 0))
        current_yield = quote.get("dividend_yield", 0)

        # 只算买入日期之后的分红
        buy_date = h.get("buy_date", "")
        div_list = div_data.get(code, [])
        trailing_div = _dividend_since_buy(div_list, buy_date)

        summary = compute_position_summary(h, current_price, trailing_div)

        # 决策标签
        label = determine_label(code, current_yield, pool_codes)
        summary["label"] = label

        summaries.append(summary)
        total_cost += summary["cost"]
        total_value += summary["current_value"]
        total_div += summary["dividend_income"]

    # 6. 汇总计算
    cash = TOTAL_CAPITAL - total_cost
    total_assets = total_value + cash + total_div
    total_pnl = total_value + total_div - total_cost
    total_pnl_pct = total_pnl / total_cost * 100 if total_cost > 0 else 0

    # 7. 构建 HTML
    pnl_class = "up" if total_pnl >= 0 else "down"
    pnl_sign = "+" if total_pnl >= 0 else ""

    positions_html = build_positions_html(summaries)
    cash_html = build_cash_html(cash)
    pool_html = build_pool_html(pool, held_set)

    html = (HTML_TEMPLATE
        .replace("{total_assets}", _fmt_amount(total_assets))
        .replace("{total_pnl_pct}", f"{pnl_sign}{total_pnl_pct:.2f}%")
        .replace("{total_pnl_amount}", f"{pnl_sign}¥{_fmt_amount(total_pnl)}")
        .replace("{pnl_class}", pnl_class)
        .replace("{cash_amount}", _fmt_amount(cash))
        .replace("{cash_pct}", f"{cash / TOTAL_CAPITAL * 100:.1f}%")
        .replace("{pos_count}", str(len(holdings)))
        .replace("{max_positions}", str(MAX_POSITIONS))
        .replace("{pool_count}", str(len(pool)))
        .replace("{positions_html}", positions_html)
        .replace("{cash_html}", cash_html)
        .replace("{pool_html}", pool_html)
        .replace("{build_time}", datetime.now().strftime("%Y-%m-%d %H:%M")))

    # 8. 写出
    OUTPUT_PATH.write_text(html, encoding="utf-8")
    print(f"\n✅ 面板已生成: {OUTPUT_PATH}")
    print(f"   总资产 ¥{_fmt_amount(total_assets)}"
          f"  |  总盈亏 {pnl_sign}{total_pnl_pct:.1f}%"
          f"  |  现金 ¥{_fmt_amount(cash)}")
    print(f"   在浏览器中打开: open {OUTPUT_PATH}")


if __name__ == "__main__":
    build()
