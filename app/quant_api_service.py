"""只读量化产物 API 服务（WP-E）。

本模块只做三件事：
1. 从 db/ 新子目录读取 §3 定义的量化 JSON 产物；
2. date 缺省时取该目录下最新的 <YYYY-MM-DD>.json；
3. 产物缺失 / 解析失败时返回 200 + status:"missing"/"invalid_json"，不抛错。

硬约束：
- 不 import numpy / scipy，也不 import scripts 下任何量化模块；
- 可用性探测只用 importlib.util.find_spec，绝不真正 import；
- 对未知字段做容错透传（并行同事的产物样例后续会对齐，前端同样容错渲染）。
"""

from __future__ import annotations

import importlib.util
import json
import re
import tomllib
from datetime import datetime
from pathlib import Path

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# db 子目录 -> 路由使用的 product key（契约 §3）。
PRODUCT_DIRS: dict[str, str] = {
    "decision_shadow": "decision_shadow",
    "long_horizon": "long_horizon_judgments",
    "quant_metrics": "quant_metrics",
    "style_exposure": "style_exposure",
    "manager_ability": "manager_ability",
    "holdings_pit": "holdings_pit",
    "signal_stats": "signal_stats",
    "ablation": "ablation",
}

FUND_CODE_RE = re.compile(r"^\d{6}$")


class QuantApiService:
    def __init__(self, home: Path):
        self.home = Path(home)
        self.db_dir = self.home / "db"

    # ------------------------------------------------------------------ 基础读取

    def _product_dir(self, key: str) -> Path:
        return self.db_dir / PRODUCT_DIRS[key]

    def _latest_date(self, key: str) -> str | None:
        directory = self._product_dir(key)
        if not directory.is_dir():
            return None
        dates: list[str] = []
        for entry in directory.iterdir():
            if entry.suffix.lower() != ".json" or not entry.is_file():
                continue
            stem = entry.stem
            if DATE_RE.fullmatch(stem):
                dates.append(stem)
        if not dates:
            return None
        return sorted(dates)[-1]

    def load_product(self, key: str, date: str | None = None) -> dict:
        """读取单个量化产物；任何异常都降级为可返回的 status 字典。"""
        requested = (date or "").strip() or None
        if requested is not None and not DATE_RE.fullmatch(requested):
            raise ValueError(f"date must be YYYY-MM-DD, got {requested!r}")
        resolved = requested or self._latest_date(key)
        if resolved is None:
            return {
                "status": "missing",
                "product": key,
                "requested_date": requested,
                "report_date": None,
            }
        path = self._product_dir(key) / f"{resolved}.json"
        if not path.is_file():
            return {
                "status": "missing",
                "product": key,
                "requested_date": requested,
                "report_date": resolved,
            }
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            return {
                "status": "invalid_json",
                "product": key,
                "requested_date": requested,
                "report_date": resolved,
                "reason": str(exc),
            }
        if not isinstance(payload, dict):
            return {
                "status": "invalid_json",
                "product": key,
                "requested_date": requested,
                "report_date": resolved,
                "reason": "payload root is not a JSON object",
            }
        payload.setdefault("status", payload.get("status") or "ok")
        payload.setdefault("report_date", resolved)
        payload["requested_date"] = requested
        return payload

    # ------------------------------------------------------------------ 单产物路由

    def shadow(self, date: str | None = None) -> dict:
        return self.load_product("decision_shadow", date)

    def signal_stats(self, date: str | None = None) -> dict:
        return self.load_product("signal_stats", date)

    def ablation(self, date: str | None = None) -> dict:
        return self.load_product("ablation", date)

    def long_horizon(self, date: str | None = None) -> dict:
        return self.load_product("long_horizon", date)

    # ------------------------------------------------------------------ 基金聚合（R1/R5/R6/R7）

    @staticmethod
    def _extract_fund_entry(payload: dict, fund_code: str) -> dict | None:
        """从产物中容错提取某只基金的条目。

        兼容形状：
        - {"funds": {"<code>": {...}}}（WP-C 真实形状：funds 本身就是按 code 键的对象）
        - {"funds": [{"fund_code": ...}, ...]}
        - {"by_fund": {"<code>": {...}}} / {"items": [...]}
        找不到返回 None。
        """
        if not isinstance(payload, dict):
            return None
        funds = payload.get("funds")
        if isinstance(funds, dict) and fund_code in funds:
            value = funds[fund_code]
            if isinstance(value, dict):
                return value
        if isinstance(funds, list):
            for item in funds:
                if isinstance(item, dict) and str(item.get("fund_code", "")) == fund_code:
                    return item
        by_fund = payload.get("by_fund")
        if isinstance(by_fund, dict) and fund_code in by_fund:
            value = by_fund[fund_code]
            if isinstance(value, dict):
                return value
        items = payload.get("items")
        if isinstance(items, list):
            for item in items:
                if isinstance(item, dict) and str(item.get("fund_code", "")) == fund_code:
                    return item
        return None

    def fund_detail(self, fund_code: str, date: str | None = None) -> dict:
        code = str(fund_code or "").strip()
        if not FUND_CODE_RE.fullmatch(code):
            raise ValueError(f"fund code must be 6 digits, got {code!r}")
        result: dict = {
            "status": "ok",
            "fund_code": code,
            "requested_date": (date or "").strip() or None,
            "reports": {},
        }
        sub_keys = {
            "risk_profile": "quant_metrics",       # R1
            "style_exposure": "style_exposure",    # R5
            "manager_ability": "manager_ability",  # R6
            "holdings_pit": "holdings_pit",        # R7
        }
        any_data = False
        for slot, product_key in sub_keys.items():
            product = self.load_product(product_key, date)
            entry = self._extract_fund_entry(product, code)
            block: dict = {
                "status": product.get("status", "missing"),
                "report_date": product.get("report_date"),
            }
            if entry is not None:
                block["data"] = entry
                any_data = True
            elif product.get("status") == "ok":
                block["status"] = "missing"
                block["reason"] = f"fund {code} not found in {product_key}"
            result["reports"][slot] = block
        if not any_data:
            result["status"] = "missing"
        return result

    # ------------------------------------------------------------------ 状态页

    def _decision_rules_mode(self) -> str:
        """读取 config/simulation.toml 的 [decision_rules].mode；缺失视为 legacy。"""
        path = self.home / "config" / "simulation.toml"
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return "legacy"
        try:
            data = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return "legacy"
        mode = (data.get("decision_rules") or {}).get("mode")
        return str(mode).strip() or "legacy"

    @staticmethod
    def _probe(module_name: str) -> bool:
        # 只探测是否可导入，绝不真正 import（避免热路径变慢）。
        try:
            return importlib.util.find_spec(module_name) is not None
        except (ImportError, ValueError):
            return False

    def status(self) -> dict:
        products: dict[str, dict] = {}
        for key in PRODUCT_DIRS:
            latest = self._latest_date(key)
            entry: dict = {"latest_date": latest, "status": "missing"}
            if latest is not None:
                payload = self.load_product(key, latest)
                entry["status"] = payload.get("status", "ok")
            products[key] = entry
        return {
            "status": "ok",
            "decision_rules": {"mode": self._decision_rules_mode()},
            "products": products,
            "quant_runtime": {
                "numpy_available": self._probe("numpy"),
                "scipy_available": self._probe("scipy"),
            },
            "checked_at": datetime.now().isoformat(timespec="seconds"),
        }
