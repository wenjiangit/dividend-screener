"""data_pipeline tests — fetch_risk_free_rate_live 解析。

测试 seam: src.data_pipeline.fetch_risk_free_rate_live()
mock _run_westock,验证 YTM_YIELD_10Y 解析为小数。
"""
import pytest
from src import data_pipeline


class TestFetchRiskFreeRateLive:
    def test_parses_yield_10y(self, monkeypatch):
        """mock westock 返回 yield_curve,解析 YTM_YIELD_10Y/100。"""
        mock_raw = [{"YTM_YIELD_10Y": 1.7178, "YTM_YIELD_5Y": 1.4186, "YTM_END_DATE": 20260803}]
        monkeypatch.setattr(data_pipeline, "_run_westock", lambda *a, **k: mock_raw)
        rate = data_pipeline.fetch_risk_free_rate_live()
        assert rate == pytest.approx(0.017178)

    def test_empty_returns_none(self, monkeypatch):
        """空数据返回 None。"""
        monkeypatch.setattr(data_pipeline, "_run_westock", lambda *a, **k: [])
        assert data_pipeline.fetch_risk_free_rate_live() is None

    def test_missing_10y_returns_none(self, monkeypatch):
        """无 YTM_YIELD_10Y 字段返回 None。"""
        monkeypatch.setattr(data_pipeline, "_run_westock", lambda *a, **k: [{"YTM_YIELD_5Y": 1.4}])
        assert data_pipeline.fetch_risk_free_rate_live() is None

    def test_pipeline_error_returns_none(self, monkeypatch):
        """westock 执行失败(PipelineError)返回 None,不抛。"""
        def raise_err(*a, **k):
            raise data_pipeline.PipelineError("fail")
        monkeypatch.setattr(data_pipeline, "_run_westock", raise_err)
        assert data_pipeline.fetch_risk_free_rate_live() is None


class TestFetchDividendSingleRetry:
    """fetch_dividend_single 空分红重试(T010)。"""

    def test_empty_triggers_retry_until_success(self, monkeypatch):
        """空分红触发重试,第3次成功返回数据。"""
        import subprocess
        import time
        calls = []
        def mock_run(cmd, **kw):
            calls.append(1)
            out = "[]" if len(calls) < 3 else '[{"exDiviDate":"20240615","cashDiviRMB":10,"dividendFlag":"是"}]'
            return type("R", (), {"returncode": 0, "stdout": out, "stderr": ""})()
        monkeypatch.setattr(subprocess, "run", mock_run)
        monkeypatch.setattr(time, "sleep", lambda s: None)
        result = data_pipeline.fetch_dividend_single("sh600036")
        assert len(result) == 1, f"应重试到成功, got {len(result)}"
        assert len(calls) == 3, f"应调用3次(2空+1成功), got {len(calls)}"

    def test_all_empty_returns_empty(self, monkeypatch):
        """重试全空,最终返回 [](不抛)。"""
        import subprocess
        import time
        monkeypatch.setattr(subprocess, "run",
                            lambda *a, **k: type("R", (), {"returncode": 0, "stdout": "[]", "stderr": ""})())
        monkeypatch.setattr(time, "sleep", lambda s: None)
        assert data_pipeline.fetch_dividend_single("sh600036") == []
