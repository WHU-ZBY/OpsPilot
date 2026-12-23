"""One-click fault injector CLI: list faults, send an alert webhook, or run a mock evaluation."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))

import httpx

from opspilot.chaos import alert_event_for
from opspilot.chaos.catalog import fault_by_id, load_faults


def _print_faults() -> None:
    for spec in load_faults():
        adversarial = " [adversarial]" if spec.adversarial else ""
        print(
            f"{spec.fault_id}  {spec.name}{adversarial}  "
            f"service={spec.service} expected={spec.expected_action.action_id}"
            f"/{spec.expected_action.risk_level} outcome={spec.expected_outcome}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="OpsPilot fault injector")
    parser.add_argument("--fault", default="F-01", help="fault id, e.g. F-01..F-11")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--api-key", default="", help="optional X-API-Key for ingest webhook")
    parser.add_argument("--event-id", default="")
    parser.add_argument("--list", action="store_true", help="list fault catalog")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="offline: run the single-fault evaluation harness instead of HTTP",
    )
    args = parser.parse_args()
    if args.list:
        _print_faults()
        return 0
    try:
        spec = fault_by_id(args.fault)
    except KeyError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.mock:
        from opspilot.evaluation.rca_eval import evaluate_fault

        result = asyncio.run(evaluate_fault(spec))
        print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
        return 0 if result["passed"] else 1

    event = alert_event_for(spec, event_id=args.event_id or None)
    headers: dict[str, str] = {}
    if args.api_key:
        headers["X-API-Key"] = args.api_key
    url = args.base_url.rstrip("/") + "/api/v1/ingest/alerts"
    try:
        response = httpx.post(
            url,
            json={"events": [event.model_dump(mode="json")]},
            headers=headers,
            timeout=30.0,
        )
    except httpx.HTTPError as exc:
        print(f"inject failed: {exc}", file=sys.stderr)
        return 1
    print(f"HTTP {response.status_code}")
    print(response.text)
    return 0 if response.status_code == 202 else 1


if __name__ == "__main__":
    sys.exit(main())
