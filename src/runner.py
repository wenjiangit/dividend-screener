"""Runner — 编排器。

串联 data_fetcher → screener → signal_generator → notifier 完整管道。
可作为 CLI 运行：python -m src.runner --screen-data stocks.json --signal-data signals.json

也可被 automation 调用：先跑筛选输出标的池，再跑信号检测输出信号文本。
"""
import argparse
import json
import sys
from pathlib import Path

from src.data_fetcher import load_stock_data, load_signal_data
from src.screener import screen
from src.signal_generator import generate_signals
from src.notifier import format_signals


def run_screen(stock_json_path: str) -> str:
    """运行筛选管道：读取股票数据 → 筛选 → 输出标的池。"""
    stocks = load_stock_data(stock_json_path)
    pool = screen(stocks)
    result = [
        {"code": s.code, "name": s.name, "dividend_yield": s.dividend_yield}
        for s in pool
    ]
    return json.dumps(result, ensure_ascii=False, indent=2)


def run_signals(signal_json_path: str) -> str:
    """运行信号管道：读取信号数据 → 生成信号 → 输出格式化文本。"""
    stocks = load_signal_data(signal_json_path)
    signals = generate_signals(stocks)
    return format_signals(signals)


def main():
    parser = argparse.ArgumentParser(description="A股红利股投资助手")
    sub = parser.add_subparsers(dest="command")

    screen_parser = sub.add_parser("screen", help="运行筛选")
    screen_parser.add_argument("--data", required=True, help="股票数据 JSON 路径")

    signal_parser = sub.add_parser("signals", help="运行信号检测")
    signal_parser.add_argument("--data", required=True, help="信号数据 JSON 路径")

    args = parser.parse_args()

    if args.command == "screen":
        print(run_screen(args.data))
    elif args.command == "signals":
        output = run_signals(args.data)
        print(output)
        if "暂无" not in output and "无信号" not in output:
            print("\n⚠️ 有信号产生，请通过 automation 发送邮件通知。")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
