# T006 — 运行闭环:持仓自动维护+利率自动刷新 (spec)

## 问题陈述

当前系统是"纸面跟踪":信号仅供参考,持仓手动编辑 `holdings.json`,利率缓存 `risk_free_rate.json` 手动维护。两个断点:

1. **持仓不自动更新**:扫描触发 entry/exit/exit_half 信号后,`holdings.json` 不变,下次扫描仍按旧持仓算出场。冷却期依赖空的 `daily_signals.json`(`last_signal_date` 永远为空)→ 冷却期从未生效。
2. **利率缓存无人自动更新**:`risk_free_rate.json` 过期(>7天)后 `fetch_risk_free_rate` 静默回退默认 3.5%/2.5%,用户无感知,利率联动阈值无声失效。

用户已确认:系统从纸面建议转为自动执行(信号触发自动维护持仓)。

## 解决方案

1. **持仓自动维护**:扫描产生信号时自动更新 `holdings.json`——entry 加仓、exit 清仓并记 `exit_log`、exit_half 标 halved。冷却期从 `exit_log` 派生(替代空的 `daily_signals.json`)。
2. **利率自动刷新**:daily_scan 时若利率缓存过期/缺失,自动调 `westock macro yield_curve` 拉 10 年期国债收益率写回;刷新失败/过期回退时显式告警(替代静默)。

## 用户故事

1. 作为投资者,我希望入场信号后自动建仓 holdings.json,这样持仓状态实时反映信号。
2. 作为投资者,我希望出场信号后自动清仓并记出场日期,这样冷却期能正确生效。
3. 作为投资者,我希望半卖信号后自动标记 halved,这样后续不重复半卖。
4. 作为投资者,我希望冷却期从出场记录自动派生,这样上次出场 10 天内不重复入场(修复当前冷却期失效)。
5. 作为投资者,我希望利率缓存过期时自动从 westock 刷新,这样利率联动阈值始终用最新国债收益率。
6. 作为投资者,我希望利率刷新失败时看到明确告警,而非静默回退(当前静默导致利率联动失效无感知)。
7. 作为投资者,我希望 holdings.json 保留出场记录(exit_log),这样冷却期有据可查。
8. 作为维护者,我希望 compute_signal_states 不被改动,这样 backtest-trust 的单一起源保持稳定,回测/实盘仍一致。
9. 作为维护者,我希望 apply_signals_to_holdings 是纯函数,这样可单测信号→状态变更。
10. 作为维护者,我希望 fetch_risk_free_rate_live 可 mock 测试,这样不依赖网络也能验证 10Y 解析。
11. 作为投资者,我希望自动建仓时用当前价记 buy_price,这样持仓成本准确。
12. 作为投资者,我希望池外持仓(已退出池)也参与自动出场,这样不留死仓。
13. 作为投资者,我希望自动维护有审计痕迹(exit_log 含日期/价格),这样能追溯每次出场。

## 实现决策

- **持仓自动维护模块**:新纯函数 `apply_signals_to_holdings(signals, holdings, exit_log, today) -> (holdings, exit_log)`。
  - entry→追加 `{code, name, buy_price=信号当前价, buy_date=today, halved=false}`
  - exit→从 active holdings 移除该 code;exit_log 追加 `{code, exit_date=today, exit_price=信号当前价}`
  - exit_half→active holdings 该 code 标 `halved=true`
  - daily_scan 在 `compute_signal_states` 产出信号后调用,写回 holdings.json

- **holdings.json 结构**:`{"holdings": [active...], "exit_log": [{code, exit_date, exit_price}, ...]}`。exit_log 保留最近出场记录供冷却期,裁剪保留最近 N 条(如 50)防爆增长。

- **冷却期**:daily_scan 从 exit_log 构造 `last_signal_date = {code: exit_date}` 传 `compute_signal_states`。**compute_signal_states 不改**(`is_holding = code in holdings`,holdings 只含 active)。保护 backtest-trust 单一起源。

- **利率自动刷新**:新函数 `fetch_risk_free_rate_live() -> float | None`,调 `westock macro indicator yield_curve --raw`,取首条(最新)`YTM_YIELD_10Y / 100` 转小数。`fetch_risk_free_rate` 扩展:文件缺失/过期时调 live 刷新,成功则写回 `risk_free_rate.json`(updated=今日)+ 返回;失败则告警 + 回退默认。

- **告警**:利率刷新失败或过期回退时,daily_scan 终端显式打印告警(当前静默)。

- **触发时机**:daily_scan 开始调 `fetch_risk_free_rate`(内部自动刷新)。build_pool 不需利率(用绝对阈值)。回测 run_real 用缓存(不触发刷新,回测固定利率是 T004 声明的偏差)。

- **池外持仓**:daily_scan 已支持池外持仓扫描(grandfathered);自动出场对池外持仓同样生效(exit 信号触发即清仓)。

## 测试决策

- 好测试原则:纯函数测外部行为(信号→状态),不测文件 IO。

- **主测 `apply_signals_to_holdings`(纯函数)**:参数化 entry/exit/exit_half 三种信号,断言 holdings + exit_log 状态变更。覆盖:entry 加仓、exit 移出+记 exit_log、exit_half 标 halved、多信号叠加、同 code 先入场后出场。

- **测 `fetch_risk_free_rate_live`**:mock westock 返回 yield_curve 样本数据,断言正确解析 `YTM_YIELD_10Y` 为小数(如 1.7178 → 0.017178);空数据/异常返回 None。

- **冷却期集成**:apply_signals 出场后写 exit_log → 构造 last_signal_date → compute_signal_states 验证 10 天内不入场(组合测,不单测 daily_scan)。

- **compute_signal_states 不新增测试**(backtest-trust 已覆盖,不动)。

- 先验:`test_percentile_signal.py`(信号逻辑)、`test_engine.py`(状态变更模式参照)。

## 范围外

- 阶段三:删除旧版 signal_generator/runner/data_fetcher 链路、硬编码路径配置化、护城河评分外置。
- 历史基本面快照筛池(`--strict` 完整形态)。
- 持仓自动维护的事务性/回滚(信号应用中途失败的恢复)——本期假设单次扫描原子应用。
- 仓位管理(等权/调仓)——当前固定等权,自动维护只管开/平,不管仓位大小。
- 利率历史序列(回测用历史利率)——回测仍用固定当前利率(T004 声明)。

## 补充说明

- 本 spec 解决 P1"持仓状态无自动更新"和"利率联动依赖无人更新的文件"。系统从纸面跟踪转为自动执行(用户已确认此语义转变)。
- 关键约束:不动 `compute_signal_states`(backtest-trust 单一起源),持仓状态机通过 holdings/exit_log + last_signal_date 适配层接入,回测不受影响。
- feature slug: `runtime-loop`。后续 to-tickets 拆:① `apply_signals_to_holdings` + holdings 结构 + 测试;② daily_scan 接入自动维护 + 冷却期迁移;③ `fetch_risk_free_rate_live` + 自动刷新 + 告警。
