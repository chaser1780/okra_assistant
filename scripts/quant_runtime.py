"""quant_runtime.py — 量化模块依赖降级入口（WP-A，契约 §1）。

设计原则：
- 旧规则路径、app\\ 热路径不得 import numpy/scipy（包括间接 import），因此本模块
  以及所有 quant_* / portfolio_models / style_analysis / manager_ability /
  overfit_guard 都**不在模块顶层 import numpy/scipy**，统一通过 require_quant()
  在函数内部延迟获取。
- 测试时可用环境变量 OKRA_QUANT_DISABLE=1 强制视为不可用，便于验证降级链路。
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any

_DISABLE_ENV = "OKRA_QUANT_DISABLE"

_CACHE: dict[str, Any] = {}


class QuantUnavailableError(RuntimeError):
    """numpy/scipy 不可用时抛出的明确异常（消息为中文）。"""


def quant_available() -> bool:
    """尝试 import numpy 与 scipy.optimize/scipy.stats，结果缓存。

    OKRA_QUANT_DISABLE=1 时强制返回 False。
    """
    if "ok" in _CACHE:
        return bool(_CACHE["ok"])
    if os.environ.get(_DISABLE_ENV, "") == "1":
        _CACHE["ok"] = False
        return False
    try:
        import numpy  # noqa: F401
        import scipy.optimize  # noqa: F401
        import scipy.stats  # noqa: F401

        _CACHE["ok"] = True
    except Exception:
        _CACHE["ok"] = False
    return bool(_CACHE["ok"])


def require_quant() -> tuple[Any, Any]:
    """返回 (numpy, scipy)；不可用时抛 QuantUnavailableError（中文消息）。"""
    if not quant_available():
        raise QuantUnavailableError("numpy/scipy 未安装，量化模块不可用")
    import numpy
    import scipy

    return numpy, scipy


def unavailable_payload(kind: str, report_date: str, reason: str) -> dict:
    """标准降级产物（契约 §1）：status=unavailable，退出链路不得阻断主流程。"""
    return {
        "schema_version": "quant.v1",
        "kind": kind,
        "report_date": report_date,
        "status": "unavailable",
        "reason": reason,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "warnings": [reason],
    }
