# 红利股投资助手

A 股红利股自动筛选、信号生成、回测验证与邮件通知系统。

## 核心理念

只做一件事：**在优质红利股便宜的时候买入，在不划算的时候卖出。**
不追涨、不看 K 线、不听消息——只看股息率相对于历史的便宜程度。

## 项目结构

```
dividend_screener/
├── scripts/
│   ├── build_pool.py      # 构建标的池（全市场发现 → 筛选 → 排名）
│   └── daily_scan.py      # 每日扫描（信号检测 → 邮件通知）
├── src/
│   ├── screener.py         # 筛选器（硬门槛 + 质量筛选）
│   ├── ranker.py           # 排序器（7维度评分 + 护城河 + 行业分散）
│   ├── percentile_signal.py # 分位数策略信号生成器
│   ├── signal_generator.py  # 旧版信号生成器（MA+RSI，已弃用）
│   ├── data_pipeline.py    # 数据管道（调用 westock-data）
│   ├── notifier.py         # 邮件通知（SMTP）
│   └── backtest/
│       ├── engine.py       # 回测引擎（含两级出场）
│       ├── benchmark.py    # 基准（沪深300买入持有）
│       ├── indicators.py   # 技术指标（MA/RSI）
│       ├── report.py       # 回测报告格式化
│       └── run_real.py     # 真实数据回测入口
├── data/
│   ├── config.json         # 邮箱等配置
│   ├── screened_pool.json  # 当前标的池
│   ├── screened_full.json  # 全量筛选结果（供重新排名）
│   ├── holdings.json       # 纸面持仓
│   ├── daily_signals.json  # 最近一次信号
│   ├── signal_tracking.jsonl # 信号跟踪日志
│   └── backtest/           # 回测数据（K线+分红 JSON）
└── tests/                  # 单元测试
```

## 快速开始

### 1. 配置邮箱（一次性）

SMTP 凭据从 `~/.zshrc` 环境变量自动读取：

```bash
export MONITOR_EMAIL_USER='your@qq.com'
export MONITOR_EMAIL_PASS='授权码'
export MONITOR_SMTP_HOST='smtp.qq.com'
export MONITOR_SMTP_PORT='587'
```

> QQ 邮箱授权码获取：QQ邮箱 → 设置 → 账户 → POP3/SMTP服务 → 生成授权码

### 2. 构建标的池（首次 + 每月更新）

```bash
python scripts/build_pool.py
```

流程：沪深港通 3500+ 只 → 快筛（股息率 ≥ 3%）→ 精筛（10 维度基本面）→ 7 维度评分排序 → Top 20

### 3. 每日扫描

```bash
# 终端查看
python scripts/daily_scan.py

# 终端查看 + 邮件通知
python scripts/daily_scan.py --send
```

## 策略规则

### 筛选器阈值

| 条件 | 阈值 |
|------|------|
| 股息率 | ≥ 3.5% |
| 连续分红年限 | ≥ 7 年 |
| 市值 | ≥ 500 亿 |
| 扣非净利润为正 | ≥ 3 年 |
| ROE | ≥ 6% |
| 分红率 | 25% - 80% |
| 经营现金流/净利润 | ≥ 0.8 |
| ST | 排除 |

### 排名维度（7 维综合评分）

| 维度 | 权重 | 说明 |
|------|------|------|
| 护城河 | 20% | 强(3)/中(2)/弱(1)，评估持久竞争优势 |
| ROE | 20% | 在池中的百分位排名 |
| 股息率（相对）| 15% | 股息率分位数——"比自己历史便宜多少" |
| 分红稳定性 | 15% | 连续分红年限 / 15 |
| 股息率（绝对）| 10% | ≥ 4% 开始加分，≥ 7% 满分 |
| 分红率合理性 | 10% | 30-60% 区间最优 |
| 现金流 | 10% | 经营现金流/净利润的百分位 |

行业分散：单行业最多 4 只。

### 入场规则

```
入场条件（同时满足）：
  ✓ 股息率分位数 ≥ 80（处于自身历史高位）
  ✓ 绝对股息率 ≥ 3.5%
  ✓ 10天冷却期已过（上次出场后）
  ✓ 基本面体检通过（无利润暴跌、无股息率异常）
```

### 出场规则（两级）

```
一级出场（半卖锁利）：
  分位 < 20 且 股息率 ≥ 2.5% 且 未半卖 且 持仓 ≥ 20天
  → 卖出一半，锁定部分利润

二级出场（清仓）：
  股息率 < 2.5% 且 持仓 ≥ 20天
  → 卖出全部剩余
```

### 持仓管理

- 最多 8 只，等权分配
- 池外持仓：不再加仓但继续跟踪出场信号
- 半卖标记：`holdings.json` 中 `halved: true`

## 回测验证

```bash
python -m src.backtest.run_real                           # 默认(无滑点)
python -m src.backtest.run_real --slippage 0.001 --strict  # 含滑点 + 偏差声明
```

基于 2023-01 至 2026-07 的真实历史数据,当前 20 只标的池。**信号逻辑与每日扫描单一起源**(`compute_signal_states`),含 DPS 增长保护、利率联动阈值、两级出场。

### 回测结果(统一逻辑)

| 指标 | 策略 | 沪深300 |
|------|------|---------|
| 总收益率 | +78.61% | +18.01% |
| 超额收益 | +60.60% | — |
| 最大回撤 | 18.91% | — |
| 交易次数 | 12 | — |

### 与旧逻辑对照(已弃用)

| 指标 | 新(统一逻辑) | 旧(独立逻辑,已弃用) |
|------|---------------|----------------------|
| 总收益率 | +78.61% | +56.15% |
| 超额收益 | +60.60% | +38.13% |
| 最大回撤 | 18.91% | 15.90% |
| 标的池 | 20 只 | 19 只 |

**差异归因**(含反事实验证):新成绩较旧 +22.46%,非单一因素——
- 利率联动贡献约 +8%(反事实:关闭利率联动用默认 3.5%/2.5% 阈值,收益降至 70.34%)
- 其余约 +14% 来自 DPS 增长保护(持有高增长赢家)+ 两级出场逻辑统一 + 标的池构成变化(20 vs 19 只)
- ⚠️ **池子不同是混淆因素**:新旧对比混合了逻辑差异与池子差异,非纯粹逻辑对照。新成绩更高**不等于策略更优**,部分来自利率联动在低利率下的激进门槛(对利率假设敏感)。

### 偏差声明(成绩可信边界)

- **生存者/look-ahead 偏差**:标的池用当前基本面筛选后回测历史(`--strict` 标注,历史快照筛池未实现)
- **固定利率**:回测全程用当前国债收益率(1.7%),未用历史利率序列;利率联动使其对利率假设敏感(±8% 量级)
- **滑点**:默认 0(无滑点),可用 `--slippage` 配置
- **分红数据**:已按评估日截断,DPS CAGR 无 look-ahead

## 配置参考

### data/config.json

```json
{
  "email": "your@qq.com",
  "smtp_host": "smtp.qq.com",
  "smtp_port": 587,
  "smtp_password": ""
}
```

> SMTP 凭据优先从环境变量读取，config.json 作为回退。

### data/holdings.json

```json
{
  "holdings": [
    {"code": "sh600809", "name": "山西汾酒", "buy_price": 127.24, "buy_date": "2026-08-02", "halved": false}
  ],
  "note": "纸面跟踪持仓。halved=true 表示已卖出一半锁利"
}
```

## 数据依赖

所有数据通过 `westock-data` CLI 工具获取，无需外部 API Key。

- 行情：`westock-data quote` → 股息率、市值
- 财务：`westock-data finance --type lrb/zcfz/xjll` → ROE、负债率、现金流
- 分红：`westock-data dividend list` → 分红历史
- K 线：`westock-data kline` → 历史价格（回测 + 分位数计算）
- 行业：`westock-data profile` → 行业分类
- 沪深港通：`westock-data connect` → 候选标的发现
- 指数：`westock-data kline sh000300` → 沪深300基准

## 单元测试

```bash
python -m pytest tests/ -v
```
