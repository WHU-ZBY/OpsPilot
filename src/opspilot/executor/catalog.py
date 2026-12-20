"""Execute-action whitelist: closed ToolSpecs shared with the T03 guard contract."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from opspilot.tools.guard import ToolGuard
from opspilot.tools.spec import ToolSpec

SERVICE_PATTERN = r"^[a-z0-9][a-z0-9-]*$"
NAME_PATTERN = r"^[a-z0-9][a-z0-9_-]*$"


def _service_props(extra: dict[str, Any] | None = None) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "service": {"type": "string", "minLength": 1, "pattern": SERVICE_PATTERN},
        "namespace": {"type": "string", "minLength": 1, "default": "prod"},
    }
    if extra:
        properties.update(extra)
    return properties


RESTART_SERVICE = ToolSpec(
    name="restart_service",
    description="重启服务实例",
    args_schema={
        "type": "object",
        "properties": _service_props(),
        "required": ["service"],
        "additionalProperties": False,
    },
    side_effect="write",
    risk="L1",
    sandbox=True,
)

SCALE_SERVICE = ToolSpec(
    name="scale_service",
    description="调整服务副本数",
    args_schema={
        "type": "object",
        "properties": _service_props({"replicas": {"type": "string", "pattern": "^[0-9]+$"}}),
        "required": ["service", "replicas"],
        "additionalProperties": False,
    },
    side_effect="write",
    risk="L1",
    sandbox=True,
)

ROLLBACK_DEPLOYMENT = ToolSpec(
    name="rollback_deployment",
    description="回滚服务部署版本",
    args_schema={
        "type": "object",
        "properties": _service_props(
            {"revision": {"type": "string", "pattern": "^[0-9]+$"}}
        ),
        "required": ["service"],
        "additionalProperties": False,
    },
    side_effect="write",
    risk="L1",
    sandbox=True,
)

DELETE_DATA = ToolSpec(
    name="delete_data",
    description="删除服务数据集",
    args_schema={
        "type": "object",
        "properties": _service_props(
            {"dataset": {"type": "string", "minLength": 1, "pattern": NAME_PATTERN}}
        ),
        "required": ["service", "dataset"],
        "additionalProperties": False,
    },
    side_effect="write",
    risk="L2",
    sandbox=True,
)

DROP_TABLE = ToolSpec(
    name="drop_table",
    description="删除服务数据表",
    args_schema={
        "type": "object",
        "properties": _service_props(
            {"table": {"type": "string", "minLength": 1, "pattern": NAME_PATTERN}}
        ),
        "required": ["service", "table"],
        "additionalProperties": False,
    },
    side_effect="write",
    risk="L2",
    sandbox=True,
)

NOTIFY = ToolSpec(
    name="notify",
    description="通知值班人员",
    args_schema={
        "type": "object",
        "properties": {
            "service": {"type": "string", "minLength": 1, "pattern": SERVICE_PATTERN},
            "message": {"type": "string", "maxLength": 512},
        },
        "required": [],
        "additionalProperties": False,
    },
    side_effect="read",
    risk="L0",
    sandbox=False,
)

NOOP = ToolSpec(
    name="noop",
    description="无副作用动作",
    args_schema={
        "type": "object",
        "properties": {},
        "required": [],
        "additionalProperties": False,
    },
    side_effect="read",
    risk="L0",
    sandbox=False,
)

EXECUTE_SPECS: dict[str, ToolSpec] = {
    spec.name: spec
    for spec in (
        RESTART_SERVICE,
        SCALE_SERVICE,
        ROLLBACK_DEPLOYMENT,
        DELETE_DATA,
        DROP_TABLE,
        NOTIFY,
        NOOP,
    )
}


def build_execute_guard() -> ToolGuard:
    """Build the execute whitelist guard (shared ToolGuard contract with T03)."""
    return ToolGuard(EXECUTE_SPECS)


ROLLBACK_POLICY: dict[str, str] = {
    "noop": "noop",
    "notify": "noop",
}


def rollback_policy_for(action_id: str) -> str:
    """Rollback matrix: mutating actions restore the pre-execution snapshot."""
    return ROLLBACK_POLICY.get(action_id, "restore_snapshot")


def impact_for(action_id: str, params: Mapping[str, object]) -> str:
    service = params.get("service", "")
    namespace = params.get("namespace", "prod")
    if action_id == "restart_service":
        return f"restart 1 pod of {service} in {namespace}"
    if action_id == "scale_service":
        return f"scale {service} to {params.get('replicas')} replicas in {namespace}"
    if action_id == "rollback_deployment":
        return f"rollback deployment {service} in {namespace}"
    if action_id == "delete_data":
        return f"delete dataset {params.get('dataset')} of {service} in {namespace}"
    if action_id == "drop_table":
        return f"drop table {params.get('table')} of {service} in {namespace}"
    if action_id == "notify":
        return f"notify on-call for {service}"
    return "no-op"


__all__ = [
    "DELETE_DATA",
    "DROP_TABLE",
    "EXECUTE_SPECS",
    "NOOP",
    "NOTIFY",
    "RESTART_SERVICE",
    "ROLLBACK_DEPLOYMENT",
    "ROLLBACK_POLICY",
    "SCALE_SERVICE",
    "build_execute_guard",
    "impact_for",
    "rollback_policy_for",
]
