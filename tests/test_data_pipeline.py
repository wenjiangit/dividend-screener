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
