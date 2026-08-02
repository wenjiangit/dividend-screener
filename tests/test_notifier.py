"""Notifier tests — 验证信号格式化和邮件通知。

测试 seam: src.notifier.format_signals() / src.notifier.send_notification()
系统边界: 邮件发送（mock）
"""
import pytest
from src.notifier import format_signals, Signal
from unittest.mock import patch, MagicMock


def make_signal(**overrides):
    defaults = dict(
        code="sh600036",
        name="招商银行",
        type="entry",
        reason="股息率5.0% ≥ 3年均值4.0%+0.5%，价格接近MA60，RSI=35",
        price=35.0,
        dividend_yield=0.050,
    )
    defaults.update(overrides)
    return Signal(**defaults)


class TestFormatSignals:
    """format_signals 应把信号列表格式化为可读的邮件正文。"""

    def test_empty_signals_returns_no_signal_message(self):
        text = format_signals([])
        assert "无信号" in text or "暂无" in text

    def test_entry_signal_formatted(self):
        signal = make_signal(type="entry")
        text = format_signals([signal])
        assert "入场" in text
        assert "招商银行" in text
        assert "sh600036" in text

    def test_exit_signal_formatted(self):
        signal = make_signal(type="exit", reason="股息率2.2% < 2.5%，估值过高")
        text = format_signals([signal])
        assert "出场" in text
        assert "招商银行" in text

    def test_multiple_signals_all_formatted(self):
        signals = [
            make_signal(code="sh600036", name="招商银行", type="entry"),
            make_signal(code="sh601288", name="农业银行", type="exit",
                        reason="ROE连续两季同比下降>20%"),
        ]
        text = format_signals(signals)
        assert "招商银行" in text
        assert "农业银行" in text
        assert "入场" in text
        assert "出场" in text


class TestSendNotification:
    """send_notification 应调用邮件发送接口。"""

    @patch("src.notifier._send_email_smtp", return_value=True)
    def test_send_notification_calls_email(self, mock_send):
        signals = [make_signal()]
        from src.notifier import send_notification
        send_notification(signals)
        mock_send.assert_called_once()

    @patch("src.notifier._send_email_smtp", return_value=True)
    def test_send_notification_no_signal_no_email(self, mock_send):
        from src.notifier import send_notification
        result = send_notification([])
        assert result is True
        mock_send.assert_not_called()

    @patch("src.notifier._send_email_smtp", return_value=True)
    def test_email_subject_contains_signal_count(self, mock_send):
        signals = [make_signal(), make_signal(code="sh601288", name="农业银行")]
        from src.notifier import send_notification
        send_notification(signals)
        call_args = mock_send.call_args
        subject = call_args.kwargs.get("subject", "")
        assert "2" in subject
