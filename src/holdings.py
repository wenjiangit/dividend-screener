"""Holdings — 持仓状态机。

纯逻辑模块:将信号映射为持仓状态变更(entry 加仓 / exit 清仓 + 记出场 /
exit_half 标半卖)。不涉及任何文件 IO。

holdings.json 结构:
  {"holdings": [active...], "exit_log": [{code, exit_date, exit_price}...]}
active holdings 每条:{code, name, buy_price, buy_date, halved}
exit_log 供冷却期派生 last_signal_date(出场后 N 天不重复入场)。
"""
from src.percentile_signal import PercentileSignal

# exit_log 裁剪上限(保留最近 N 条出场记录,防爆增长)
MAX_EXIT_LOG = 50


def apply_signals_to_holdings(
    signals: list[PercentileSignal],
    holdings: list[dict],
    exit_log: list[dict],
    today: str,
    *,
    max_exit_log: int = MAX_EXIT_LOG,
) -> tuple[list[dict], list[dict]]:
    """将信号应用为持仓状态变更,返回 (new_holdings, new_exit_log)。

    纯函数:不修改输入,不读写文件。

    signals: PercentileSignal 列表(compute_signal_states 产出,type 非空)
    holdings: active holdings 列表(当前持仓)
    exit_log: 出场记录列表(供冷却期)
    today: 评估日 "YYYY-MM-DD"(注入,不依赖 now)
    """
    # 复制,避免改输入
    new_holdings = [dict(h) for h in holdings]
    new_exit_log = [dict(e) for e in exit_log]
    holding_codes = {h["code"] for h in new_holdings}

    for sig in signals:
        code = sig.code

        if sig.type == "entry":
            # 加仓:已持仓则跳过(防重复)
            if code not in holding_codes:
                new_holdings.append({
                    "code": code,
                    "name": sig.name,
                    "buy_price": sig.price,
                    "buy_date": today,
                    "halved": False,
                })
                holding_codes.add(code)

        elif sig.type == "exit":
            # 清仓:移出 active + 记 exit_log
            if code in holding_codes:
                new_holdings = [h for h in new_holdings if h["code"] != code]
                holding_codes.discard(code)
                new_exit_log.append({
                    "code": code,
                    "exit_date": today,
                    "exit_price": sig.price,
                })

        elif sig.type == "exit_half":
            # 半卖:标 halved,不移除
            for h in new_holdings:
                if h["code"] == code:
                    h["halved"] = True
                    break

    # 裁剪 exit_log 保留最近 max_exit_log 条
    if len(new_exit_log) > max_exit_log:
        new_exit_log = new_exit_log[-max_exit_log:]

    return new_holdings, new_exit_log
