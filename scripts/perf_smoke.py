"""In-process perf smoke: concurrent read endpoints, P95 latency and error rate."""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import statistics
import sys
import time
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))

import httpx

from opspilot.api import create_app
from opspilot.demo import build_mock_graph

ENDPOINTS = (
    "/api/v1/alerts?limit=20",
    "/api/v1/incidents?limit=20",
    "/api/v1/approvals",
    "/api/v1/stats",
    "/api/v1/audit",
    "/metrics",
)


async def run_load(
    *,
    base_url: str | None,
    requests: int,
    concurrency: int,
) -> dict[str, object]:
    if base_url is None:
        app = create_app(build_mock_graph().graph)
        transport: httpx.AsyncBaseTransport = httpx.ASGITransport(app=app)
        client_base = "http://perf.local"
    else:
        transport = httpx.AsyncHTTPTransport()
        client_base = base_url.rstrip("/")
    async with httpx.AsyncClient(
        transport=transport, base_url=client_base, timeout=10.0
    ) as client:
        login = await client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "admin"}
        )
        if login.status_code != 200:
            raise RuntimeError(f"login failed: {login.status_code}")
        headers = {"Authorization": f"Bearer {login.json()['token']}"}
        latencies: list[float] = []
        errors = 0
        status_counts: dict[str, int] = {}

        async def worker(index: int) -> None:
            nonlocal errors
            endpoint = ENDPOINTS[index % len(ENDPOINTS)]
            started = time.perf_counter()
            try:
                response = await client.get(endpoint, headers=headers)
                elapsed = (time.perf_counter() - started) * 1000.0
                latencies.append(elapsed)
                status_counts[str(response.status_code)] = (
                    status_counts.get(str(response.status_code), 0) + 1
                )
                if response.status_code >= 400:
                    errors += 1
            except Exception:
                errors += 1

        started_all = time.perf_counter()
        next_index = 0

        async def runner() -> None:
            nonlocal next_index
            while next_index < requests:
                index = next_index
                next_index += 1
                await worker(index)

        await asyncio.gather(*(runner() for _ in range(max(1, concurrency))))
        total_s = time.perf_counter() - started_all

    def percentile(values: list[float], pct: float) -> float:
        if not values:
            return 0.0
        ordered = sorted(values)
        rank = max(0, math.ceil(pct * len(ordered)) - 1)
        return round(ordered[min(rank, len(ordered) - 1)], 3)

    successful = len(latencies)
    return {
        "requests": requests,
        "concurrency": concurrency,
        "completed": successful,
        "errors": errors,
        "error_rate": round(errors / requests, 4) if requests else 0.0,
        "status_counts": status_counts,
        "throughput_rps": round(successful / total_s, 1) if total_s > 0 else 0.0,
        "p50_ms": percentile(latencies, 0.50),
        "p95_ms": percentile(latencies, 0.95),
        "p99_ms": percentile(latencies, 0.99),
        "mean_ms": round(statistics.mean(latencies), 3) if latencies else 0.0,
        "total_s": round(total_s, 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="")
    parser.add_argument("--requests", type=int, default=200)
    parser.add_argument("--concurrency", type=int, default=20)
    parser.add_argument("--max-p95-ms", type=float, default=500.0)
    parser.add_argument("--max-error-rate", type=float, default=0.0)
    args = parser.parse_args()
    summary = asyncio.run(
        run_load(
            base_url=args.base_url or None,
            requests=args.requests,
            concurrency=args.concurrency,
        )
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    failed = (
        float(summary["p95_ms"] if isinstance(summary["p95_ms"], float) else 0.0)
        > args.max_p95_ms
        or float(summary["error_rate"] if isinstance(summary["error_rate"], float) else 0.0)
        > args.max_error_rate
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
