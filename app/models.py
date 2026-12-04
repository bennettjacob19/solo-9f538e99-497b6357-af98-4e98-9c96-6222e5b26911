"""API 请求/响应模型。时间单位一律为整数纳秒（ns）。

时间字段使用 :data:`ExactNs`：请求体经 :mod:`app.exactjson` 的精确 JSON 解码后，
科学计数法/小数数字 token 是保留字面精度的 ``Decimal``，这里在进入 Pydantic
``int`` 校验前把**整数值**精确归一为 ``int``；遇到含小数部分的非整数时刻则
抛出校验错误，由 FastAPI 统一返回 422，并在 ``detail[].loc`` 中指出出错字段。
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, BeforeValidator, Field, field_validator, model_validator


def _coerce_exact_ns(value: object) -> object:
    """把时间数字精确归一为整数纳秒。

    ``int`` 原样返回（普通整数 token，任意精度）；``Decimal`` 来自精确 JSON
    解码器，整数值用 ``int()`` 无损转换，非整数直接拒绝；``float``/``str``
    仅出现在直接构造模型（非 HTTP 原始解析）的场景，交回 Pydantic 内建
    ``int`` 校验以保持既有宽松行为。
    """
    if value is None or isinstance(value, int):
        return value
    if isinstance(value, Decimal):
        if value != value.to_integral_value():
            raise ValueError(
                f"时间必须是整数纳秒（ns），但收到非整数时刻 {value}；"
                "请去掉小数部分，或使用表示整数纳秒的科学计数法（如 1.78e18）"
            )
        return int(value)
    return value


#: 精确整数纳秒字段类型：接受普通整数与表示整数值的科学计数法，拒绝非整数。
ExactNs = Annotated[int, BeforeValidator(_coerce_exact_ns)]


class GclEntryIn(BaseModel):
    """802.1Qbv 门控表项：本时段内开门的队列 + 时段长度。"""

    open_queues: list[int] = Field(
        default_factory=list,
        description="本时段内开门的队列号（0-7）；空列表表示全部关闭（保护带）",
    )
    duration_ns: ExactNs = Field(
        gt=0, description="本表项持续时间（ns），必须为整数；科学计数法按精确整数值解析"
    )

    @field_validator("open_queues")
    @classmethod
    def _check_queues(cls, v: list[int]) -> list[int]:
        for q in v:
            if not 0 <= q <= 7:
                raise ValueError(f"队列号 {q} 越界（应为 0-7）")
        if len(set(v)) != len(v):
            raise ValueError("同一表项内队列号重复")
        return v


class FrameIn(BaseModel):
    id: str = Field(min_length=1, description="帧标识，需唯一")
    queue: int = Field(ge=0, le=7, description="所属队列（0-7），队列号大者优先级高")
    size_bytes: int = Field(gt=0, description="帧长（字节）")
    overhead_bytes: int = Field(
        default=0, ge=0, description="线上额外开销字节（如前导码/帧间隙），计入占线时间"
    )
    arrival_time_ns: ExactNs = Field(
        ge=0,
        description="到达出口队列的时刻（ns），精确整数；科学计数法按字面精确值解析",
    )
    kind: Literal["control", "normal"] = Field(
        default="normal", description="control=控制帧（有截止时刻）；normal=普通帧（可延后）"
    )
    deadline_ns: Optional[ExactNs] = Field(
        default=None,
        ge=0,
        description="控制帧必须在此之前发完（ns），精确整数；控制帧必填",
    )

    @model_validator(mode="after")
    def _control_needs_deadline(self) -> "FrameIn":
        if self.kind == "control" and self.deadline_ns is None:
            raise ValueError(f"控制帧 {self.id} 必须填写 deadline_ns")
        return self


class PlanRequest(BaseModel):
    link_rate_bps: int = Field(gt=0, description="链路速率（bit/s），如 1000000000 表示 1G")
    old_base_time_ns: ExactNs = Field(
        ge=0,
        description="旧门控表循环基准时刻（ns，PTP 绝对时刻可到 1e18 量级），精确整数",
    )
    old_gcl: list[GclEntryIn] = Field(min_length=1, description="旧 802.1Qbv 门控表，按基准时刻循环")
    new_gcl: list[GclEntryIn] = Field(min_length=1, description="新 802.1Qbv 门控表，从生效时刻起循环")
    candidate_times_ns: list[ExactNs] = Field(
        min_length=1,
        description="候选生效时刻（ns），将从中选出可用的切换时刻；相差 1ns 的候选"
        "不会因科学计数法浮点舍入而被合并",
    )
    frames: list[FrameIn] = Field(default_factory=list, description="带到达时刻的帧记录")

    @field_validator("candidate_times_ns")
    @classmethod
    def _check_candidates(cls, v: list[int]) -> list[int]:
        for t in v:
            if t < 0:
                raise ValueError("候选生效时刻不能为负")
        return v

    @field_validator("frames")
    @classmethod
    def _check_frame_ids(cls, v: list[FrameIn]) -> list[FrameIn]:
        ids = [f.id for f in v]
        if len(set(ids)) != len(ids):
            raise ValueError("帧 id 重复")
        return v


class SentIntervalOut(BaseModel):
    frame_id: str
    queue: int
    start_ns: int = Field(description="发送开始时刻（ns）")
    end_ns: int = Field(description="发送完成时刻（ns）")
    table: Literal["old", "new"] = Field(description="发送时生效的门控表")


class ConflictOut(BaseModel):
    type: Literal["unschedulable", "not_scheduled", "deadline_missed"]
    frame_id: Optional[str]
    message: str


class CandidateOut(BaseModel):
    time_ns: int
    feasible: bool
    conflicts: list[ConflictOut]
    port_busy_ns: int = Field(description="该候选下出口总占线时间（ns）")
    last_tx_end_ns: Optional[int] = Field(description="该候选下最后一帧完成时刻（ns）")


class BaselineOut(BaseModel):
    """沿用旧表（不换表）的基线结果。"""

    feasible: bool
    conflicts: list[ConflictOut]
    schedule: list[SentIntervalOut]
    port_busy_ns: int
    last_tx_end_ns: Optional[int]


class PlanResponse(BaseModel):
    recommendation: Literal["switch", "keep_old_table"] = Field(
        description="switch=按选出的生效时刻换表；keep_old_table=无解，建议沿用旧表"
    )
    chosen_effective_time_ns: Optional[int] = Field(
        description="选中的生效时刻（ns）；无解时为 null"
    )
    schedule: list[SentIntervalOut] = Field(description="选中生效时刻下各帧的发送区间")
    candidates: list[CandidateOut] = Field(description="各候选生效时刻的评估结果")
    baseline_old_table: BaselineOut = Field(description="沿用旧表的基线仿真结果")
    notes: list[str] = Field(default_factory=list)
