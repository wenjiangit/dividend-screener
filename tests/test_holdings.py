"""Holdings tests — 验证信号→持仓状态变更。

测试 seam: src.holdings.apply_signals_to_holdings()
输入: signals(PercentileSignal), holdings, exit_log, today
输出: (new_holdings, new_exit_log)
"""
from src.percentile_signal import PercentileSignal
from src.holdings import apply_signals_to_holdings


def _sig(code: str, name: str, stype: str, price: float = 10.0) -> PercentileSignal:
    return PercentileSignal(code=code, name=name, type=stype, reason="",
                            price=price, dividend_yield=0.05, percentile=80)


class TestEntry:
    def test_entry_adds_holding(self):
        holdings, _ = apply_signals_to_holdings(
            [_sig("sh600036", "招商银行", "entry", 40.0)], [], [], "2026-08-04")
        assert len(holdings) == 1
        h = holdings[0]
        assert h["code"] == "sh600036"
        assert h["buy_price"] == 40.0
        assert h["buy_date"] == "2026-08-04"
        assert h["halved"] is False

    def test_entry_no_duplicate(self):
        """已持仓的 code 不重复加。"""
        existing = [{"code": "sh600036", "name": "招商银行", "buy_price": 30.0,
                     "buy_date": "2026-07-01", "halved": False}]
        holdings, _ = apply_signals_to_holdings(
            [_sig("sh600036", "招商银行", "entry", 40.0)], existing, [], "2026-08-04")
        assert len(holdings) == 1
        assert holdings[0]["buy_price"] == 30.0  # 原持仓不变


class TestExit:
    def test_exit_removes_and_logs(self):
        holdings = [{"code": "sh600036", "name": "招商银行", "buy_price": 30.0,
                     "buy_date": "2026-07-01", "halved": False}]
        holdings, exit_log = apply_signals_to_holdings(
            [_sig("sh600036", "招商银行", "exit", 50.0)], holdings, [], "2026-08-04")
        assert holdings == []
        assert len(exit_log) == 1
        assert exit_log[0] == {"code": "sh600036", "exit_date": "2026-08-04", "exit_price": 50.0}

    def test_exit_nonholding_noop(self):
        """无持仓的 exit 不记 exit_log。"""
        holdings, exit_log = apply_signals_to_holdings(
            [_sig("sh600036", "招商银行", "exit", 50.0)], [], [], "2026-08-04")
        assert holdings == []
        assert exit_log == []


class TestExitHalf:
    def test_exit_half_marks_halved(self):
        holdings = [{"code": "sh600036", "name": "招商银行", "buy_price": 30.0,
                     "buy_date": "2026-07-01", "halved": False}]
        holdings, _ = apply_signals_to_holdings(
            [_sig("sh600036", "招商银行", "exit_half", 40.0)], holdings, [], "2026-08-04")
        assert len(holdings) == 1
        assert holdings[0]["halved"] is True

    def test_exit_half_keeps_holding(self):
        """exit_half 不移除持仓。"""
        holdings = [{"code": "sh600036", "name": "招商银行", "buy_price": 30.0,
                     "buy_date": "2026-07-01", "halved": False}]
        holdings, _ = apply_signals_to_holdings(
            [_sig("sh600036", "招商银行", "exit_half", 40.0)], holdings, [], "2026-08-04")
        assert len(holdings) == 1


class TestComposite:
    def test_multiple_signals_different_codes(self):
        sigs = [_sig("sh600036", "招商银行", "entry", 40.0),
                _sig("sz000651", "格力电器", "entry", 30.0)]
        holdings, _ = apply_signals_to_holdings(sigs, [], [], "2026-08-04")
        assert len(holdings) == 2
        assert {h["code"] for h in holdings} == {"sh600036", "sz000651"}

    def test_entry_then_exit_same_code(self):
        """同 code 先入场后出场:加 active,再移出 + 记 exit_log。"""
        sigs = [_sig("sh600036", "招商银行", "entry", 40.0),
                _sig("sh600036", "招商银行", "exit", 50.0)]
        holdings, exit_log = apply_signals_to_holdings(sigs, [], [], "2026-08-04")
        assert holdings == []
        assert len(exit_log) == 1
        assert exit_log[0]["code"] == "sh600036"

    def test_today_injected(self):
        """today 参数注入 buy_date/exit_date,不依赖 now。"""
        holdings, _ = apply_signals_to_holdings(
            [_sig("sh600036", "招商银行", "entry", 40.0)], [], [], "2025-01-15")
        assert holdings[0]["buy_date"] == "2025-01-15"

    def test_exit_log_trimmed(self):
        """exit_log 超 max_exit_log 裁剪保留最近。"""
        holdings = [{"code": "sh600036", "name": "招商银行", "buy_price": 30.0,
                     "buy_date": "2026-07-01", "halved": False}]
        exit_log = [{"code": f"sh60000{i}", "exit_date": "2025-01-01", "exit_price": 10.0}
                    for i in range(50)]
        sigs = [_sig("sh600036", "招商银行", "exit", 50.0)]
        _, new_exit_log = apply_signals_to_holdings(
            sigs, holdings, exit_log, "2026-08-04", max_exit_log=50)
        assert len(new_exit_log) == 50
        assert new_exit_log[-1]["code"] == "sh600036"  # 最新保留

    def test_pure_function(self):
        """纯函数:不修改输入。"""
        holdings = [{"code": "sh600036", "name": "招商银行", "buy_price": 30.0,
                     "buy_date": "2026-07-01", "halved": False}]
        exit_log = [{"code": "sz000651", "exit_date": "2025-01-01", "exit_price": 20.0}]
        holdings_copy = [dict(h) for h in holdings]
        exit_log_copy = [dict(e) for e in exit_log]
        apply_signals_to_holdings(
            [_sig("sh600036", "招商银行", "exit", 50.0)], holdings, exit_log, "2026-08-04")
        assert holdings == holdings_copy
        assert exit_log == exit_log_copy
