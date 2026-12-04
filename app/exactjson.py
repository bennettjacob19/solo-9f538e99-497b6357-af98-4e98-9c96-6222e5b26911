"""精确整数纳秒的 JSON 数字解析。

背景
----
网管使用 PTP 绝对时刻（2026 年量级约 ``1.78e18 ns``）演练换表时，请求体里的
时刻可能以科学计数法书写，例如 ``1.780000000001000136e18``。Python 标准库
:mod:`json` 会把**带小数点或指数的数字 token** 一律解析成 ``float``（float64）。
在 ``1.78e18`` 这个量级，float64 的分辨率只有 ``256 ns``（``2^60-52``），于是
相差 ``1 ns`` 的两个相邻候选会被舍入成同一个 float；Pydantic 的 ``int`` 字段
在宽松模式下又会把该 float 静默强转为整数，``planner`` 里的
``sorted(set(candidate_times_ns))`` 随即把两个候选去重成一个——真正可行的
``T0`` 候选被抹掉，只剩舍入后偏晚的 ``G``，演练误报 ``keep_old_table``。

修复
----
所有数字 token 按其**字面精确值**解析：

* 纯整数 token（无小数点、无指数，如 ``1780000000001000136``）→ 内置 ``int``，
  任意精度，本来就无损；
* 带小数点或指数的 token（如 ``9.9e5``、``1.780000000001000136e18``、``12.5``）
  → :class:`decimal.Decimal`，保留 JSON 文本里的精确十进制值。随后 Pydantic 的
  ``int`` 校验（或模型里的 ``exact_ns`` 前置校验）会把**整数值**精确转成
  ``int``；含小数部分的非整数时刻直接产生 422，并在 ``loc`` 中指出出错字段。

响应方向不受影响：Pydantic 输出仍是 Python ``int``，FastAPI 序列化回 JSON
数字（完整十进制位），不会变成字符串。
"""

from __future__ import annotations

import json
from decimal import Decimal
from typing import Any

from fastapi import Request
from fastapi.routing import APIRoute

__all__ = ["ExactDecimalDecoder", "exact_json_loads", "ExactJsonRoute"]


class ExactDecimalDecoder(json.JSONDecoder):
    """把浮点样式数字 token 解析为 :class:`Decimal` 的 JSON 解码器。"""

    def __init__(self) -> None:
        super().__init__(parse_float=Decimal)


def exact_json_loads(text: str | bytes | bytearray) -> Any:
    """按字面精确值解析 JSON；浮点样式数字得到 ``Decimal``，整数得到 ``int``。"""
    return json.loads(text, cls=ExactDecimalDecoder)


class ExactJsonRoute(APIRoute):
    """对挂载的路由启用 :func:`exact_json_loads` 的路由类。

    FastAPI 在其路由处理器内部通过 ``await request.json()`` 读取并解析请求体，
    而 Starlette 的 :meth:`starlette.requests.Request.json` 会把结果缓存在
    ``request._json``。这里在原处理器运行前先用精确解码器解析原始字节并填充
    该缓存，于是 FastAPI/Pydantic 后续看到的就是精确数字结构；OpenAPI 文档、
    请求模型校验、422 响应形状与响应模型序列化全部保持原流程不变。

    非法 JSON 不在此处理：不填充缓存，交由 FastAPI 标准的 ``json_invalid``
    422 流程返回。
    """

    def get_route_handler(self):  # type: ignore[override]
        original_handler = super().get_route_handler()

        async def exact_json_route_handler(request: Request):
            body = await request.body()
            if body:
                try:
                    request._json = exact_json_loads(body)  # type: ignore[attr-defined]
                except json.JSONDecodeError:
                    # 留给 FastAPI 原处理器做标准 JSON 解析并产出 422
                    pass
            return await original_handler(request)

        return exact_json_route_handler
