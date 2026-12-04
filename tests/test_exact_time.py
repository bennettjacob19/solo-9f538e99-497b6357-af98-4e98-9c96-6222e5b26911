"""精确整数纳秒修复的回归测试。

覆盖任务要求的三条自测主线：
1. 相差 1ns 的 PTP 量级候选以科学计数法上送时不再被 float64 合并；
2. 同一时刻写成普通整数或科学计数法，结论/区间完全一致；
3. 非整数时刻整单 422 且 ``loc`` 指出出错字段；响应时间字段仍是 JSON 数字；
4. 保存下来的完整报告可被标准库脚本 ``scripts/read_plan_report.py`` 读取。
"""

from __future__ import annotations

import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.exactjson import exact_json_loads
from app.main import app

ROOT = Path(__file__).resolve().parents[1]
DEMO_SCI = ROOT / "demo" / "ptp_plan_scientific.json"
DEMO_INT = ROOT / "demo" / "ptp_plan_integer.json"
READER = ROOT / "scripts" / "read_plan_report.py"

B = 1_780_000_000_000_000_000
T0 = B + 1_000_136          # 候选 1（精确，mod 256 = 200）
T1 = T0 + 1                 # 候选 2，与 T0 相差 1ns
DEADLINE = T0 + 512         # T0 的帧 [T0, T0+512) 恰好卡在截止时刻

client = TestClient(app)


def post_raw(raw: str | bytes, content_type: str = "application/json"):
    if isinstance(raw, str):
        raw = raw.encode("utf-8")
    return client.post(
        "/api/v1/plan", content=raw, headers={"content-type": content_type}
    )


# ---------------------------------------------------------------------------
# 精确解码器单元行为
# ---------------------------------------------------------------------------


def test_exact_json_decoder_preserves_scientific_integer_tokens():
    assert exact_json_loads("1780000000001000136") == T0
    assert isinstance(exact_json_loads("1780000000001000136"), int)

    sci = exact_json_loads("1.780000000001000136e18")
    assert sci == Decimal("1780000000001000136")
    assert isinstance(sci, Decimal)

    # 小量级科学计数法同样精确
    assert exact_json_loads("9.9e5") == Decimal("990000")
    assert exact_json_loads("1e3") == Decimal("1000")

    # 对照：标准 json 会把相邻候选塌缩到同一个 float
    assert int(float("1.780000000001000136e18")) == \
        int(float("1.780000000001000137e18")) == T0 + 56


# ---------------------------------------------------------------------------
# 1ns 候选 + 科学计数法端到端
# ---------------------------------------------------------------------------


def test_scientific_1ns_candidates_are_not_merged_and_pick_exact_t0():
    raw = DEMO_SCI.read_text(encoding="utf-8")
    r = post_raw(raw)
    assert r.status_code == 200, r.text
    body = r.json()

    # 两个候选都在，且保持精确的 1ns 差异（旧实现会被合并成 T0+56 一个）
    assert [c["time_ns"] for c in body["candidates"]] == [T0, T1]
    by_t = {c["time_ns"]: c for c in body["candidates"]}
    assert by_t[T0]["feasible"] is True
    assert by_t[T1]["feasible"] is False
    assert by_t[T1]["conflicts"][0]["type"] == "deadline_missed"
    assert "晚 1ns" in by_t[T1]["conflicts"][0]["message"]

    # 选中最早可行的精确 T0，而不是被浮点舍入后的 T0+56
    assert body["recommendation"] == "switch"
    assert body["chosen_effective_time_ns"] == T0
    assert isinstance(body["chosen_effective_time_ns"], int)

    assert body["schedule"] == [
        {
            "frame_id": "c-ptp",
            "queue": 7,
            "start_ns": T0,
            "end_ns": T0 + 512,
            "table": "new",
        }
    ]
    # 旧表 q7 窗口只有 100ns，放不下 512ns 帧 -> 基线确实无解
    assert body["baseline_old_table"]["feasible"] is False


def test_integer_and_scientific_notation_give_identical_report():
    r_sci = post_raw(DEMO_SCI.read_text(encoding="utf-8"))
    r_int = client.post("/api/v1/plan", json=json.loads(DEMO_INT.read_text()))
    assert r_sci.status_code == 200, r_sci.text
    assert r_int.status_code == 200, r_int.text
    # 同一时刻的两种写法：候选判断、发送区间、超期结论逐字段相同
    assert r_sci.json() == r_int.json()


def test_all_four_time_categories_in_scientific_notation_match_integer():
    # 旧表基准、候选、帧到达、截止时刻全部写成科学计数法（Decimal 精确整数值）
    raw = DEMO_SCI.read_text(encoding="utf-8")
    raw = raw.replace(
        '"old_base_time_ns": 1780000000000000000',
        '"old_base_time_ns": 1.78e18',
    )
    raw = raw.replace(
        '"arrival_time_ns": 1780000000000000000',
        '"arrival_time_ns": 1.78e18',
    )
    raw = raw.replace(
        '"deadline_ns": 1780000000001000648',
        '"deadline_ns": 1.780000000001000648e18',
    )
    r_all_sci = post_raw(raw)
    r_int = client.post("/api/v1/plan", json=json.loads(DEMO_INT.read_text()))
    assert r_all_sci.status_code == 200, r_all_sci.text
    assert r_all_sci.json() == r_int.json()
    body = r_all_sci.json()
    assert body["chosen_effective_time_ns"] == T0
    assert body["schedule"][0]["end_ns"] == DEADLINE


def test_response_time_fields_remain_json_numbers_with_full_precision():
    r = post_raw(DEMO_SCI.read_text(encoding="utf-8"))
    assert r.status_code == 200
    text = r.text
    # 紧凑 JSON 中大整数必须以完整数字位出现，而不是科学计数法/字符串
    assert f'"chosen_effective_time_ns":{T0}' in text
    assert f'"start_ns":{T0}' in text
    assert f'"end_ns":{T0 + 512}' in text
    assert f'"chosen_effective_time_ns":"{T0}"' not in text
    body = r.json()
    assert type(body["chosen_effective_time_ns"]) is int
    assert type(body["candidates"][0]["time_ns"]) is int


def test_openapi_still_exposes_plan_request_body_for_swagger_paste():
    schema = app.openapi()
    assert "/api/v1/plan" in schema["paths"]
    op = schema["paths"]["/api/v1/plan"]["post"]
    assert op["requestBody"]["content"]["application/json"]["schema"]
    assert "PlanRequest" in schema["components"]["schemas"]


# ---------------------------------------------------------------------------
# 非整数时刻 -> 整单 422，且指出出错字段
# ---------------------------------------------------------------------------

MINIMAL_RAW = """
{
  "link_rate_bps": 1000000000,
  "old_base_time_ns": @@BASE@@,
  "old_gcl": [
    {"open_queues": [7], "duration_ns": @@OLD_DUR@@},
    {"open_queues": [], "duration_ns": 80000}
  ],
  "new_gcl": [
    {"open_queues": [7], "duration_ns": 30000},
    {"open_queues": [], "duration_ns": 70000}
  ],
  "candidate_times_ns": [@@CAND@@],
  "frames": [
    {"id": "c1", "queue": 7, "size_bytes": 64,
     "arrival_time_ns": @@ARR@@, "kind": "control", "deadline_ns": @@DL@@}
  ]
}
"""


def _raw_with(**overrides: str) -> str:
    values = {
        "BASE": "0",
        "OLD_DUR": "20000",
        "CAND": "1500",
        "ARR": "0",
        "DL": "500000",
    }
    values.update(overrides)
    out = MINIMAL_RAW
    for key, val in values.items():
        out = out.replace(f"@@{key}@@", val)
    return out


@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"CAND": "999.5"}, "candidate_times_ns"),
        ({"CAND": "1.23e1"}, "candidate_times_ns"),       # 12.3 非整数
        ({"BASE": "12.5"}, "old_base_time_ns"),
        ({"ARR": "1025000.25"}, "arrival_time_ns"),
        ({"DL": "1080000.75"}, "deadline_ns"),
        ({"OLD_DUR": "20000.5"}, "duration_ns"),
    ],
)
def test_non_integer_time_returns_422_naming_field(overrides, field):
    r = post_raw(_raw_with(**overrides))
    assert r.status_code == 422, r.text
    detail = r.json()["detail"]
    assert isinstance(detail, list) and detail
    locs = [error.get("loc", []) for error in detail]
    assert any(field in loc for loc in locs), (field, locs, detail)
    # 错误必须是字段级校验错误，而不是 500 或其它状态
    assert all(error.get("type") != "json_invalid" for error in detail)


def test_integer_valued_scientific_time_is_accepted():
    # 1.5e3 == 1500（整数值），与普通整数等价，不应 422
    r = post_raw(_raw_with(CAND="1.5e3"))
    assert r.status_code == 200, r.text
    assert r.json()["candidates"][0]["time_ns"] == 1500


def test_malformed_json_still_returns_standard_422():
    r = post_raw('{"candidate_times_ns": [')
    assert r.status_code == 422
    assert r.json()["detail"][0]["type"] == "json_invalid"


# ---------------------------------------------------------------------------
# 旧脚本读取完整报告
# ---------------------------------------------------------------------------


def test_report_can_be_read_by_standalone_script(tmp_path):
    r = post_raw(DEMO_SCI.read_text(encoding="utf-8"))
    assert r.status_code == 200
    report_path = tmp_path / "report.json"
    report_path.write_text(r.text, encoding="utf-8")

    # --chosen-only：复制选中的生效时刻
    proc = subprocess.run(
        [sys.executable, str(READER), str(report_path), "--chosen-only"],
        capture_output=True, text=True, check=True,
    )
    assert proc.stdout.strip() == str(T0)

    # 完整报告读取：候选精确时刻、1ns 超期结论、发帧区间都能被旧脚本解析
    proc_full = subprocess.run(
        [sys.executable, str(READER), str(report_path)],
        capture_output=True, text=True, check=True,
    )
    out = proc_full.stdout
    assert str(T0) in out
    assert str(T1) in out
    assert "晚 1ns" in out
    assert f"[{T0}, {T0 + 512})" in out
    assert "switch" in out
