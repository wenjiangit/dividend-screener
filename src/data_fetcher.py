"""DataFetcher — 数据转换层。

将外部数据源（westock-data/westock-tool 返回的 JSON）转换为
Screener 和 SignalGenerator 所需的 StockData / StockSignalData 对象。

本模块不直接调用外部 API——数据由 automation 通过 skill 命令获取后
写入 JSON 文件，本模块负责读取和转换。
"""
import json
from pathlib import Path
from src.screener import StockData
from src.signal_generator import StockSignalData


def load_stock_data(json_path: str | Path) -> list[StockData]:
    """从 JSON 文件加载原始股票数据，转换为 StockData 列表。"""
    path = Path(json_path)
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)

    stocks = []
    for item in raw:
        stocks.append(StockData(
            code=item["code"],
            name=item["name"],
            dividend_yield=item["dividend_yield"],
            consecutive_dividend_years=item["consecutive_dividend_years"],
            is_st=item["is_st"],
            market_cap=item["market_cap"],
            deducted_profit_positive_years=item["deducted_profit_positive_years"],
            roe=item["roe"],
            payout_ratio=item["payout_ratio"],
            debt_ratio=item["debt_ratio"],
            operating_cashflow_to_profit=item["operating_cashflow_to_profit"],
        ))
    return stocks


def load_signal_data(json_path: str | Path) -> list[StockSignalData]:
    """从 JSON 文件加载信号检测数据，转换为 StockSignalData 列表。"""
    path = Path(json_path)
    with open(path, encoding="utf-8") as f:
        raw = json.load(f)

    stocks = []
    for item in raw:
        stocks.append(StockSignalData(
            code=item["code"],
            name=item["name"],
            current_dividend_yield=item["current_dividend_yield"],
            avg_dividend_yield_3y=item["avg_dividend_yield_3y"],
            current_price=item["current_price"],
            ma60=item["ma60"],
            ma120=item["ma120"],
            rsi_14=item["rsi_14"],
            is_holding=item.get("is_holding", False),
            roe_declined_two_quarters=item.get("roe_declined_two_quarters", False),
        ))
    return stocks
