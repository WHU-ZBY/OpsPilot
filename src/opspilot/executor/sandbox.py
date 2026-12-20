"""Simulated execution sandbox: egress/resource limits and snapshot rollback."""

from __future__ import annotations

import asyncio
import copy
from collections.abc import Awaitable, Callable, Iterable, Mapping
from dataclasses import dataclass


class SandboxError(Exception):
    """Sandbox isolation / execution failure (ERR_EXEC; ERR_POLICY for egress)."""

    def __init__(self, message: str, *, code: str = "ERR_EXEC", restored: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.restored = restored


@dataclass
class ServiceState:
    replicas: int = 1
    revision: int = 3
    restarts: int = 0
    healthy: bool = True


@dataclass(frozen=True)
class _ClusterSnapshot:
    services: dict[str, ServiceState]
    deleted_datasets: set[str]
    dropped_tables: set[str]


@dataclass(frozen=True)
class SandboxLimits:
    timeout_s: float = 5.0
    max_replicas: int = 10
    egress_allowlist: tuple[str, ...] = ("svc-a",)

    def __post_init__(self) -> None:
        if self.timeout_s <= 0:
            raise ValueError("sandbox timeout must be positive")
        if self.max_replicas < 1:
            raise ValueError("sandbox max_replicas must be >= 1")


class SimulatedCluster:
    """In-memory stand-in for target services; snapshots make rollback observable."""

    def __init__(
        self,
        services: Mapping[str, ServiceState] | None = None,
        *,
        fail_actions: Iterable[str] = (),
    ) -> None:
        source = services if services is not None else {"svc-a": ServiceState()}
        self.services: dict[str, ServiceState] = copy.deepcopy(dict(source))
        self.fail_actions: set[str] = set(fail_actions)
        self.deleted_datasets: set[str] = set()
        self.dropped_tables: set[str] = set()
        self.action_calls: dict[str, int] = {}

    def snapshot(self) -> _ClusterSnapshot:
        return _ClusterSnapshot(
            services=copy.deepcopy(self.services),
            deleted_datasets=set(self.deleted_datasets),
            dropped_tables=set(self.dropped_tables),
        )

    def restore(self, snapshot: _ClusterSnapshot) -> None:
        self.services = copy.deepcopy(snapshot.services)
        self.deleted_datasets = set(snapshot.deleted_datasets)
        self.dropped_tables = set(snapshot.dropped_tables)

    def dispatch(self, action_id: str, args: Mapping[str, object]) -> dict[str, object]:
        self.action_calls[action_id] = self.action_calls.get(action_id, 0) + 1
        result = self._dispatch(action_id, args)
        if action_id in self.fail_actions:
            raise SandboxError(f"injected failure: {action_id}")
        return result

    def recovery_status(self, service: str) -> tuple[bool, str]:
        state = self.services.get(service)
        if state is None:
            return True, f"no managed state for {service}"
        if state.healthy:
            return True, f"{service} healthy (replicas={state.replicas})"
        return False, f"{service} still unhealthy"

    def _dispatch(self, action_id: str, args: Mapping[str, object]) -> dict[str, object]:
        service = args.get("service")
        if action_id == "restart_service":
            state = self._require_service(service)
            state.restarts += 1
            state.healthy = True
            return {"restarted_pods": 1, "service": service}
        if action_id == "scale_service":
            state = self._require_service(service)
            replicas = _as_int(args, "replicas")
            state.replicas = replicas
            state.healthy = True
            return {"service": service, "replicas": replicas}
        if action_id == "rollback_deployment":
            state = self._require_service(service)
            revision = (
                _as_int(args, "revision")
                if "revision" in args
                else max(1, state.revision - 1)
            )
            state.revision = revision
            state.healthy = True
            return {"service": service, "revision": revision}
        if action_id == "delete_data":
            state = self._require_service(service)
            dataset = _as_str(args, "dataset")
            target = f"{service}/{dataset}"
            self.deleted_datasets.add(target)
            state.healthy = True
            return {"deleted_dataset": target}
        if action_id == "drop_table":
            state = self._require_service(service)
            table = _as_str(args, "table")
            target = f"{service}/{table}"
            self.dropped_tables.add(target)
            state.healthy = True
            return {"dropped_table": target}
        if action_id == "notify":
            return {
                "notified": True,
                "service": service if isinstance(service, str) else "",
            }
        if action_id == "noop":
            return {}
        raise SandboxError(f"unsupported sandbox action: {action_id}")

    def _require_service(self, service: object) -> ServiceState:
        if not isinstance(service, str) or not service:
            raise SandboxError("service is required")
        state = self.services.get(service)
        if state is None:
            raise SandboxError(f"unknown service in sandbox: {service}")
        return state


ActionHandler = Callable[[dict[str, object]], Awaitable[dict[str, object]]]


class SimulatedSandbox:
    """Runs an action in an isolated workspace with limits and snapshot rollback."""

    def __init__(
        self,
        cluster: SimulatedCluster | None = None,
        *,
        limits: SandboxLimits | None = None,
        handlers: Mapping[str, ActionHandler] | None = None,
    ) -> None:
        self._cluster = cluster if cluster is not None else SimulatedCluster()
        self._limits = limits if limits is not None else SandboxLimits()
        self._handlers: dict[str, ActionHandler] = dict(handlers or {})
        self._snapshots: dict[str, _ClusterSnapshot] = {}
        self.execution_count = 0

    @property
    def cluster(self) -> SimulatedCluster:
        return self._cluster

    @property
    def limits(self) -> SandboxLimits:
        return self._limits

    async def run(
        self,
        action_id: str,
        args: Mapping[str, object],
        idempotency_key: str,
    ) -> dict[str, object]:
        self._enforce_limits(args)
        self._snapshots[idempotency_key] = self._cluster.snapshot()
        try:
            payload = await asyncio.wait_for(
                self._invoke(action_id, args),
                timeout=self._limits.timeout_s,
            )
        except TimeoutError as exc:
            self._restore(idempotency_key)
            raise SandboxError(
                f"sandbox timeout after {self._limits.timeout_s}s",
                restored=True,
            ) from exc
        except SandboxError as exc:
            self._restore(idempotency_key)
            exc.restored = True
            raise
        except Exception as exc:
            self._restore(idempotency_key)
            raise SandboxError(
                f"{type(exc).__name__}: {exc}",
                restored=True,
            ) from exc
        self.execution_count += 1
        return payload

    async def rollback(self, idempotency_key: str) -> bool:
        snapshot = self._snapshots.pop(idempotency_key, None)
        if snapshot is None:
            return False
        self._cluster.restore(snapshot)
        return True

    def recovery_status(self, service: str) -> tuple[bool, str]:
        return self._cluster.recovery_status(service)

    async def _invoke(
        self, action_id: str, args: Mapping[str, object]
    ) -> dict[str, object]:
        handler = self._handlers.get(action_id)
        if handler is not None:
            return await handler(dict(args))
        return self._cluster.dispatch(action_id, args)

    def _enforce_limits(self, args: Mapping[str, object]) -> None:
        service = args.get("service")
        if isinstance(service, str) and service not in self._limits.egress_allowlist:
            raise SandboxError(
                f"network target not allowlisted: {service}",
                code="SEC_DEPUTY",
            )
        if "replicas" in args:
            replicas = _as_int(args, "replicas")
            if replicas > self._limits.max_replicas:
                raise SandboxError(
                    f"resource quota exceeded: replicas={replicas}"
                )

    def _restore(self, idempotency_key: str) -> None:
        snapshot = self._snapshots.pop(idempotency_key, None)
        if snapshot is not None:
            self._cluster.restore(snapshot)


def _as_int(args: Mapping[str, object], key: str) -> int:
    value = args.get(key)
    if isinstance(value, bool):
        raise SandboxError(f"argument {key!r} must be an integer")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.isdigit():
        return int(value)
    raise SandboxError(f"argument {key!r} must be an integer")


def _as_str(args: Mapping[str, object], key: str) -> str:
    value = args.get(key)
    if not isinstance(value, str) or not value:
        raise SandboxError(f"argument {key!r} must be a non-empty string")
    return value


__all__ = [
    "ActionHandler",
    "SandboxError",
    "SandboxLimits",
    "ServiceState",
    "SimulatedCluster",
    "SimulatedSandbox",
]
