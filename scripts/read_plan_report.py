#!/usr/bin/env python3
"""读取 POST /api/v1/plan 保存下来的完整报告 JSON（仅用标准库）。

用法：
    python scripts/read_plan_report.py demo/report_scientific.json
    python scripts/read_plan_report.py demo/report_scientific.json --chosen-only

设计为“原有脚本”的读取侧：不依赖 FastAPI/Pydantic，直接按报告既有字段
（recommendation / chosen_effective_time_ns / candidates / schedule /
baseline_old_table / notes）解析，时间字段始终按 JSON 整数纳秒精确读取，
因此 1e18 量级的 PTP 绝对时刻也不会丢精度。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def read_report(path: str | Path) -> dict:
    with Path(path).open("r", encoding="utf-8") as fh:
        return json.load(fh, parse_int=int)  # 显式：整数 token 不经过 float


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="读取 802.1Qbv 换表演练报告")
    parser.add_argument("report", help="报告 JSON 文件路径（curl -o 保存的 /api/v1/plan 响应）")
    parser.add_argument(
        "--chosen-only",
        action="store_true",
        help="只打印选中的生效时刻（ns）；无解时打印 null",
    )
    args = parser.parse_args(argv)

    report = read_report(args.report)

    if args.chosen_only:
        chosen = report.get("chosen_effective_time_ns")
        print("null" if chosen is None else str(chosen))
        return 0

    print(f"建议结论        : {report.get('recommendation')}")
    chosen = report.get("chosen_effective_time_ns")
    print(f"选中生效时刻 ns : {chosen if chosen is not None else '（无，建议沿用旧表）'}")

    print("\n候选评估（精确整数 ns）:")
    for c in report.get("candidates", []):
        verdict = "可行" if c.get("feasible") else "不可行"
        print(f"  - t={c['time_ns']}  {verdict}  "
              f"占线 {c.get('port_busy_ns')}ns  最后完成 {c.get('last_tx_end_ns')}")
        for conflict in c.get("conflicts", []):
            print(f"      [{conflict['type']}] {conflict.get('frame_id')}: {conflict['message']}")

    print("\n选中方案发送区间:")
    for s in report.get("schedule", []):
        print(f"  - {s['frame_id']:>8} q{s['queue']} {s['table']:>3} "
              f"[{s['start_ns']}, {s['end_ns']})  ({s['end_ns'] - s['start_ns']}ns)")
    if not report.get("schedule"):
        print("  （无发送区间）")

    baseline = report.get("baseline_old_table") or {}
    print(f"\n旧表基线        : feasible={baseline.get('feasible')}，"
          f"区间 {len(baseline.get('schedule', []))} 段，"
          f"冲突 {len(baseline.get('conflicts', []))} 条")
    for conflict in baseline.get("conflicts", []):
        print(f"  [{conflict['type']}] {conflict.get('frame_id')}: {conflict['message']}")

    print("\n备注:")
    for note in report.get("notes", []):
        print(f"  * {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
