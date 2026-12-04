#!/usr/bin/env bash
# PTP 精确整数纳秒换表演练 —— 端到端演示脚本。
#
# 前置：服务已启动，例如
#   docker compose up --build        # 容器方式（默认 http://localhost:8000）
#   或 .venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8000
#
# 用法：
#   bash demo/demo_flow.sh                         # 默认 BASE_URL=http://localhost:8000
#   BASE_URL=http://127.0.0.1:8000 bash demo/demo_flow.sh
#
# 产出（demo/output/）：
#   report_scientific.json  科学计数法原始请求的完整报告（= 浏览器粘贴的同一次演练）
#   report_integer.json     同一时刻普通整数写法的报告（应与上者逐字段相同）
#   chosen_effective_time.txt  可直接复制的选中生效时刻
#   422_*.json              非整数时刻的 422 错误（含出错字段 loc）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE_URL="${BASE_URL:-http://localhost:8000}"
OUT="$ROOT/demo/output"
mkdir -p "$OUT"

PY="${PYTHON:-python3}"

echo "==> 等待服务健康检查：$BASE_URL/healthz"
for i in $(seq 1 60); do
  if curl -fsS "$BASE_URL/healthz" >/dev/null 2>&1; then break; fi
  sleep 1
  if [ "$i" -eq 60 ]; then echo "服务未就绪：$BASE_URL" >&2; exit 1; fi
done
curl -fsS "$BASE_URL/healthz"; echo

echo "==> 1) 浏览器粘贴等价的原始请求（科学计数法，含相差 1ns 的候选）"
curl -sS -X POST "$BASE_URL/api/v1/plan" \
  -H 'Content-Type: application/json' \
  --data-binary @"$ROOT/demo/ptp_plan_scientific.json" \
  -o "$OUT/report_scientific.json" -w '    POST /api/v1/plan -> HTTP %{http_code}\n'

echo "==> 2) 同一时刻改用普通整数写法"
curl -sS -X POST "$BASE_URL/api/v1/plan" \
  -H 'Content-Type: application/json' \
  --data-binary @"$ROOT/demo/ptp_plan_integer.json" \
  -o "$OUT/report_integer.json" -w '    POST /api/v1/plan -> HTTP %{http_code}\n'

echo "==> 3) 两种写法的报告逐字段比对"
"$PY" - "$OUT/report_scientific.json" "$OUT/report_integer.json" <<'PYEOF'
import json, sys
s = json.load(open(sys.argv[1], encoding="utf-8"))
i = json.load(open(sys.argv[2], encoding="utf-8"))
assert s == i, "两种写法的报告不一致！"
print("    两份报告完全一致；recommendation =", s["recommendation"],
      "；chosen =", s["chosen_effective_time_ns"])
for c in s["candidates"]:
    msg = c["conflicts"][0]["message"] if c["conflicts"] else "可行"
    print(f"    candidate {c['time_ns']}: feasible={c['feasible']}  {msg}")
PYEOF

echo "==> 4) 从同一次演练复制选中的生效时刻（旧脚本读取报告）"
"$PY" "$ROOT/scripts/read_plan_report.py" "$OUT/report_scientific.json" --chosen-only \
  | tee "$OUT/chosen_effective_time.txt"
"$PY" "$ROOT/scripts/read_plan_report.py" "$OUT/report_scientific.json" > "$OUT/reader_output.txt"
echo "    完整读取输出已保存：demo/output/reader_output.txt"

echo "==> 5) 非整数时刻 -> 整单 422，指出出错字段"
for name in candidate arrival deadline; do
  src="$ROOT/demo/bad_noninteger_${name}.json"
  code=$(curl -sS -X POST "$BASE_URL/api/v1/plan" \
    -H 'Content-Type: application/json' --data-binary @"$src" \
    -o "$OUT/422_${name}.json" -w '%{http_code}')
  echo "    bad_noninteger_${name}.json -> HTTP $code"
  "$PY" - "$OUT/422_${name}.json" <<'PYEOF'
import json, sys
d = json.load(open(sys.argv[1], encoding="utf-8"))["detail"][0]
print("      loc =", d["loc"], "| msg =", d["msg"][:80])
PYEOF
done

echo
echo "演示完成。报告：$OUT/report_scientific.json"
echo "浏览器方式：打开 $BASE_URL/docs -> POST /api/v1/plan -> Try it out ->"
echo "粘贴 demo/ptp_plan_scientific.json 原文 -> Execute，即可查看精确候选时刻与发帧区间。"
