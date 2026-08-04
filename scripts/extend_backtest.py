#!/usr/bin/env python3
"""扩展回测数据到 2018 并重跑回测。

1. 重拉所有 kline 从 2018-01-01
2. 重拉分红数据 10 年
3. 重跑回测并输出报告
"""
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

DATA_DIR = Path(__file__).parent.parent / "data" / "backtest"
NODE_BIN = os.environ.get("WESTOCK_NODE_BIN", "/Users/wenjian/.workbuddy/binaries/node/versions/22.22.2/bin/node")
WESTOCK = os.environ.get("WESTOCK_SCRIPT", "/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/resources/builtin-skills/westock-data/scripts/index.js")

START_DATE = "2018-01-01"
END_DATE = "2026-07-31"


def run_westock(args: str) -> dict | list:
    cmd = f"{NODE_BIN} {WESTOCK} {args} --raw"
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=120)
    if r.returncode != 0:
        print(f"    ⚠ 失败: {r.stderr[:100]}")
        return {}
    try:
        return json.loads(r.stdout)
    except json.JSONDecodeError:
        return {}


def discover_codes() -> list[str]:
    """发现所有已有 kline 文件的股票代码。"""
    codes = set()
    for f in DATA_DIR.iterdir():
        name = f.name
        if name.endswith("_kline.json") and not name.startswith("sh000300"):
            code = name.replace("_kline.json", "")
            # 跳过损坏的文件名
            if " " in code:
                continue
            codes.add(code)
    return sorted(codes)


def main():
    codes = discover_codes()
    print(f"发现 {len(codes)} 只股票")

    fetched_kline = 0
    fetched_div = 0

    for i, code in enumerate(codes):
        kline_path = DATA_DIR / f"{code}_kline.json"
        div_path = DATA_DIR / f"{code}_dividend.json"

        # 1. K 线：2018 起
        print(f"[{i+1}/{len(codes)}] {code} 拉取K线 2018-01-01 ~ {END_DATE}...")
        raw = run_westock(f"kline {code} --period day --start {START_DATE} --end {END_DATE}")
        if isinstance(raw, list) and raw:
            # 存 westock 原始降序(新在前);run_real.load_kline 会 reverse 成升序
            kline_path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
            fetched_kline += 1
            print(f"    ✓ {len(raw)} bars, {raw[0].get('date','')} ~ {raw[-1].get('date','')}")

        # 2. 分红：10 年
        print(f"    分红...")
        raw_div = run_westock(f"dividend list {code} --years 10 --all")
        if isinstance(raw_div, list) and raw_div:
            div_path.write_text(json.dumps(raw_div, ensure_ascii=False), encoding="utf-8")
            fetched_div += 1

    print(f"\n拉取完成: K线 {fetched_kline}/{len(codes)}, 分红 {fetched_div}/{len(codes)}")

    # 3. 沪深 300 指数
    print("\n拉取沪深300指数...")
    csi_path = DATA_DIR / "sh000300_kline.json"
    raw_csi = run_westock(f"kline sh000300 --period day --start {START_DATE} --end {END_DATE}")
    if isinstance(raw_csi, list) and raw_csi:
        csi_path.write_text(json.dumps(raw_csi, ensure_ascii=False), encoding="utf-8")
        print(f"    ✓ {len(raw_csi)} bars")

    # 4. 清理损坏文件
    for f in DATA_DIR.iterdir():
        if " " in f.name:
            print(f"清理损坏文件: {f.name}")
            f.unlink()

    # 5. 跑回测
    print("\n" + "=" * 60)
    print("运行回测 (2018-2026)...")
    from src.backtest.run_real import run_backtest
    strategy_result, csi300_result = run_backtest()


if __name__ == "__main__":
    main()
