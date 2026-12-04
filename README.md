# 802.1Qbv 单出口换表演练

产线换交换机门控表（GCL）前的演练工具：网管在 `/docs` 提交新旧 802.1Qbv 门控表、
候选生效时刻、链路速率和一段带到达时刻的帧记录，服务在单出口上仿真发送过程，
挑出一个不耽误控制报文的切换时刻，并列出各帧发送区间；无解时建议沿用旧表并指出冲突。

## 快速开始

```bash
docker compose up --build        # 启动服务
# 浏览器打开 http://localhost:8000/docs （Swagger UI，可直接试 POST /api/v1/plan）

docker compose --profile test run --rm tests   # 在容器内跑自测（27 项）

bash demo/demo_flow.sh           # 服务已在 8000 时，一键复现 PTP 1ns 科学计数法流程
```

本地（无 Docker）开发：

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
uvicorn app.main:app --reload    # 服务
pytest -q                        # 自测
```

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/v1/plan` | 评估候选生效时刻，返回换表方案 |
| GET  | `/api/v1/example` | 返回一份可直接粘贴到 `/docs` 的示例请求 |
| GET  | `/healthz` | 健康检查 |
| GET  | `/docs` | Swagger UI |

**时间一律按精确的整数纳秒（ns）处理**，队列号 0–7。

- 普通整数 token（`1780000000001000136`）与表示同一整数的科学计数法 token
  （`1.780000000001000136e18`、`9.9e5`）**完全等价**：服务端用自定义 JSON
  解码器把带指数/小数点的数字 token 先解析为保留字面精度的 `Decimal`，再无损
  归一为 Python 任意精度 `int`，全程不经过 float64。因此 PTP 绝对时刻
  （1e18 ns 量级，float64 分辨率只有 256 ns）下相差 1 ns 的相邻候选不会被
  舍入合并，候选判断、发送区间与超期结论对两种写法逐字段相同。
- 遇到含小数部分的非整数时刻（如 `1025000.25`、`1.23e1`），**整单返回
  422**，`detail[].loc` 指出出错字段，例如
  `["body","frames",0,"arrival_time_ns"]`、`["body","candidate_times_ns",0]`；
  错误文案同时给出收到的原始值。
- 响应里的时间字段（`chosen_effective_time_ns`、`candidates[].time_ns`、
  `schedule[].start_ns/end_ns`、`deadline_ns` 等）**仍是 JSON 数字**
  （完整十进制整数位，不转字符串），原有脚本可直接按整数读取。

请求体（`POST /api/v1/plan`）：

- `link_rate_bps`：链路速率（bit/s）。
- `old_base_time_ns` / `old_gcl`：旧门控表及其循环基准时刻。
- `new_gcl`：新门控表，从生效时刻起循环。
- `candidate_times_ns`：候选生效时刻，逐个仿真评估。
- `frames[]`：帧记录：`queue`、`size_bytes`（可加 `overhead_bytes` 线上开销）、
  `arrival_time_ns`、`kind`（`control` 需填 `deadline_ns`，`normal` 可延后）。

门控表项：`{"open_queues": [..], "duration_ns": ..}`，`open_queues` 为空表示全关（保护带）。

响应要点：

- `recommendation`：`switch`（附 `chosen_effective_time_ns` 与各帧 `schedule`）或
  `keep_old_table`（无解，建议沿用旧表）。
- `candidates[]`：每个候选时刻是否可行及冲突明细。
- `baseline_old_table`：沿用旧表的基线仿真（含各帧发送区间与自身冲突）。

## 修复：科学计数法相邻候选被合并（PTP 绝对时刻 1ns 问题）

**现象**：网管把 PTP 绝对时刻（2026 年约 `1.78e18 ns`）写进请求，候选以科学
计数法给出且相邻只差 1 ns 时，`POST /api/v1/plan` 会把两个候选合成一个，
误报 `recommendation=keep_old_table`。

**根因链**：

1. 标准库 `json` 把带指数/小数点的数字 token 解析成 `float`（float64）；
   在 `1.78e18` 量级 float64 的 ULP 为 `256 ns`，`T` 与 `T+1` 两个 token
   舍入到同一个 double（本仓库演示用例中二者都塌缩到 `T0+56` 网格点）。
2. Pydantic v2 的 `int` 字段在宽松模式下把该 float 静默强转为整数。
3. `planner.build_plan` 中 `sorted(set(req.candidate_times_ns))` 对重复值
   去重，两个候选变成一个偏晚的时刻；该时刻恰好错过截止期，于是唯一幸存
   候选不可行 → 误报只能沿用旧表（而旧表基线本身也无解）。

**修复内容**（时间链路全程整数，调度器 `app/scheduler.py` 本就无浮点）：

- 新增 `app/exactjson.py`：
  - `exact_json_loads()` / `ExactDecimalDecoder`：数字 token 精确解析，
    整数 token 仍为任意精度 `int`，浮点样式 token 为保留字面十进制值的
    `Decimal`；
  - `ExactJsonRoute(APIRoute)`：仅挂在 `/api/v1/plan` 上，在 FastAPI
    标准处理器读取 `request.json()` 前用精确解码器填充其缓存，OpenAPI
    请求体模型、Pydantic 校验、标准 422 形状与响应模型序列化全部不变；
    非法 JSON 仍走 FastAPI 原有的 `json_invalid` 422。
- `app/models.py` 新增 `ExactNs`（`BeforeValidator`），用于
  `old_base_time_ns`、`candidate_times_ns`、`duration_ns`、
  `arrival_time_ns`、`deadline_ns`：整数值 `Decimal` 无损转 `int`；
  非整数抛出中文字段错误（→ 422，`loc` 指向字段）。其余整数项
  （`link_rate_bps`、`size_bytes` 等）经同一解码器也获得精确解析。
- 响应模型字段仍为 `int`，回包时间字段仍是 JSON 数字。
- 新增回归测试 `tests/test_exact_time.py`（14 项）与报告读取脚本
  `scripts/read_plan_report.py`（纯标准库，可作为“原有脚本”读取报告的
  样例）、`demo/` 演示载荷与 `demo/demo_flow.sh`；Dockerfile 测试阶段
  一并复制 `scripts/`、`demo/`。

**修复前后对照**（`demo/ptp_plan_scientific.json`，候选
`1.780000000001000136e18` 与 `1.780000000001000137e18`，即
`1780000000001000136` 与 `+1`）：

| | 修复前 | 修复后 |
| --- | --- | --- |
| 候选数 | 2 个 token → 合并为 1 个 `1780000000001000192`（`T0+56`） | 2 个精确候选 `...136`、`...137` |
| 结论 | `keep_old_table`（误报） | `switch`，选中 `1780000000001000136` |
| `T0=...136` | 未被评估 | 可行；帧 `c-ptp` 区间 `[...136, ...648)`（512ns），恰在截止 `...648` 完成 |
| `T1=...137` | 未被评估 | `deadline_missed`，晚 **1 ns**（完成 `...649` > 截止 `...648`） |
| 整数写法 vs 科学写法 | — | 两份响应逐字段完全相同（各 1405 字节） |

## 浏览器 + Docker Compose 演示流程

```bash
docker compose up --build          # 启动 web（http://localhost:8000）
# 另开终端，或直接运行一键演示（服务已在 8000 时）：
bash demo/demo_flow.sh             # 也可 BASE_URL=http://127.0.0.1:8000 bash demo/demo_flow.sh
```

浏览器人工流程（与脚本等价）：

1. 打开 <http://localhost:8000/docs>（Swagger UI）；
2. 展开 `POST /api/v1/plan` → **Try it out**；
3. 把 `demo/ptp_plan_scientific.json` 的**原始文本**整段粘贴进请求体
   （里面的候选就是科学计数法 `1.780000000001000136e18` /
   `1.780000000001000137e18`）→ **Execute**；
4. 在响应里查看精确的 `candidates[].time_ns` 与
   `schedule[].start_ns/end_ns`（JSON 数字，完整 19 位）；
5. 从同一次演练复制 `chosen_effective_time_ns`（`1780000000001000136`）
   或复制整段响应 JSON 存为报告，交给原有脚本读取：

```bash
python3 scripts/read_plan_report.py demo/output/report_scientific.json      # 完整报告
python3 scripts/read_plan_report.py demo/output/report_scientific.json --chosen-only
# 输出：1780000000001000136
```

非整数时刻的粘贴演示：`demo/bad_noninteger_{candidate,arrival,deadline}.json`
分别返回 422，`loc` 依次为 `["body","candidate_times_ns",0]`、
`["body","frames",0,"arrival_time_ns"]`、
`["body","frames",0,"deadline_ns"]`。

> 本交付沙箱无 Docker 守护进程（无 docker.sock、无 root/用户命名空间），
> 未能实际执行 `docker compose up --build`；已用官方 Compose CLI
> `docker compose config`（含 `--profile test`）校验编排文件通过，并以
> Dockerfile 运行镜像的同一条 CMD（`uvicorn app.main:app --host 0.0.0.0
> --port 8000`）在装好锁定依赖的 Python 3.11 虚拟环境中实跑上述全部流程。
> 在有 Docker 的机器上按文件顶部命令首启即可（见文末待补项）。

## 实现

- **占线时间**：按线上总字节数 `size_bytes + overhead_bytes` 计算，
  `tx_ns = ceil(bytes*8*1e9 / link_rate_bps)`，整数运算无浮点误差。
- **门控窗口**：GCL 表项顺序循环；同一队列相邻表项合并为连续开窗，跨周期边界仍
  连续的窗口也合并（`app/scheduler.py: _iter_windows`）。旧表窗口在生效时刻处截断，
  生效时刻起由新表决定，因此**切换瞬间出口必然空闲**（不会安排跨切换点的帧）。
- **整帧约束**：一帧必须落在所属队列一段连续开门窗口内发完；窗口剩余放不下时
  等下一段窗口（`next_fit_start`）。
- **发送规则**：单出口同一时刻只发一帧；队列内严格 FIFO（队头阻塞）；多队列同时
  可发时按 802.1Q 严格优先级（队列号大者优先）。
- **判定**：控制帧完成时刻超过 `deadline_ns` 记 `deadline_missed`；门控表下找不到
  能容纳整帧的窗口记 `unschedulable`（含队头阻塞导致的 `not_scheduled`）。
  候选时刻无冲突即可行，取**最早可行**者；全部不可行则建议沿用旧表并列出各候选冲突。
- **仿真**：事件驱动（`simulate`），空闲时推进到最近的"下次可发/下一帧到达"事件。

## 实测（本次修复后复跑）

环境：Python 3.11.2 虚拟环境，依赖按 `requirements-dev.txt` 锁定安装
（fastapi 0.165.0 / pydantic 2.14.4 / uvicorn 0.55.0 / pytest 9.2.0 /
httpx 0.29.0）；服务以 Dockerfile 运行镜像的同一 CMD
`uvicorn app.main:app --host 0.0.0.0 --port 8000` 实跑。

1. **全量自测 `pytest -q`：27 passed**（原 13 项全部保持通过，新增
   `tests/test_exact_time.py` 14 项：精确解码器、1ns 候选不合并、整数/科学
   计数法报告逐字段相等、回包时间为完整精度 JSON 数字、OpenAPI 仍含
   `PlanRequest` 请求体、6 组非整数时刻 422 且 `loc` 指字段、整值科学计数法
   放行、畸形 JSON 标准 422、独立脚本读取报告）。
2. **修复前复现**（同一 PTP 载荷，改动前代码 + TestClient 原始报文）：
   两个科学计数法候选被 float 塌缩为同一整数
   `1780000000001000192`（= `T0+56`），`candidates` 只剩 1 条且
   `deadline_missed`（晚 56ns），响应 `recommendation=keep_old_table`、
   `chosen=null`——与网管所报现象一致。
3. **修复后 live curl / `bash demo/demo_flow.sh` 实测**（产物在
   `demo/output/`）：
   - `GET /healthz` 200、`/docs` 200、`/api/v1/example` 200、
     `/openapi.json` 200。
   - 科学计数法请求 `demo/ptp_plan_scientific.json` → **HTTP 200**，
     `recommendation=switch`，`chosen_effective_time_ns=1780000000001000136`
     （JSON 数字，19 位完整）；候选两条：`...136` 可行（c-ptp 发送区间
     `[1780000000001000136, 1780000000001000648)`，512ns，恰好等于截止），
     `...137` 不可行，冲突文案“完成时刻 `...649` 超过截止 `...648`（晚
     **1ns**）”；旧表基线 `feasible=false`（q7 窗口 100ns 容不下 512ns，
     `unschedulable` + `not_scheduled`）。
   - 整数写法 `demo/ptp_plan_integer.json` → HTTP 200，两份报告均 1405
     字节且解析后**完全相等**。
   - `python3 scripts/read_plan_report.py demo/output/report_scientific.json
     --chosen-only` 输出 `1780000000001000136`；完整读取输出见
     `demo/output/reader_output.txt`（系统 Python 3.11 无第三方依赖亦可）。
   - 三个非整数载荷均 **HTTP 422**，`detail[0].loc` 分别为
     `["body","candidate_times_ns",0]`、
     `["body","frames",0,"arrival_time_ns"]`、
     `["body","frames",0,"deadline_ns"]`（纯 JSON 响应存于
     `demo/output/422_*.json`）。
   - 原有示例场景回归不变：`GET /api/v1/example` 提交后
     `recommendation=switch`、`chosen=990000`、c2 区间
     `[1050000,1050512]`，候选 `1030000` 报晚 10512ns，基线 c2 晚 20512ns
     （报告 `demo/output/report_example.json`）。
4. **Compose 编排校验**：沙箱内无 Docker 守护进程且无 root/用户命名空间
   （`unshare -U` 被拒、无 docker.sock、无 KVM），无法真正 `up`；改用官方
   静态 Docker CLI 28.5.2 + Compose v2.40.0 执行
   `docker compose config` 与 `docker compose --profile test config`，
   均退出码 0，正确渲染 `web`（runtime target、8000 端口、healthcheck）
   与 `tests`（test profile、test target）两个服务。Dockerfile 测试阶段已
   改为同时复制 `scripts/`、`demo/`，容器内 `pytest -q` 会覆盖本次新增
   全部用例。

## 待补项

- **Docker 首启仍需在有守护进程的机器上实测**：本沙箱无法运行 dockerd
  （无 root、用户命名空间被禁、无 socket/KVM），`docker compose up --build`
  与 `docker compose --profile test run --rm tests` 仅完成编排配置校验和
  等价 CMD 的本地实跑；请在 Docker 主机上按“快速开始”首启并跑一次
  `bash demo/demo_flow.sh`（`BASE_URL` 指向映射端口）。
- 调度是确定性仿真（严格优先级 + FIFO），不是最优求解：存在"换个发送顺序就能赶上
  截止期"但被判不可行的情形；如需可叠加截止期感知（EDF）选帧或可行性证明。
- 假设：单一出口、存储转发、无抢占（frame preemption）、无帧间间隙之外的链路开销
  （可用 `overhead_bytes` 补）、候选时刻粒度为 ns。
- 未做鉴权/限流/持久化，演练结果不落库；如需审计可加请求日志与结果存档
  （当前完整报告即 `/api/v1/plan` 响应 JSON，可直接 `curl -o` 存档后交
  `scripts/read_plan_report.py` 或既有脚本读取）。
- 未建模切换本身的硬件耗时（GCL 重载时间），如需可在生效时刻前加保护带参数。
- Swagger UI 自身的 JSON 查看器可能以 JS number 显示超大整数（JS 双精度），
  但服务端原始响应文本与保存的报告均为精确整数；浏览器中请以响应原文/
  复制的 JSON 或 `scripts/read_plan_report.py` 输出为准。
