"""Mock-mode demo server (``--mock`` fallback, FR-12): console + deterministic fault flow."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))

import uvicorn

from opspilot.chaos import build_fault_runtime
from opspilot.chaos.catalog import fault_by_id
from opspilot.observability.exporters import build_exporters
from opspilot.observability.tracing import Tracer
from opspilot.settings import get_settings


def main() -> None:
    parser = argparse.ArgumentParser(description="OpsPilot mock demo server")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--fault", default="F-01", help="fault id to preload (F-01..F-11)")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="use deterministic mock runtime (the demo server only supports mock mode)",
    )
    args = parser.parse_args()
    if not args.mock:
        print("note: demo server always uses the deterministic mock runtime (FR-12 --mock)")
    spec = fault_by_id(args.fault)
    injection = build_fault_runtime(spec)
    from opspilot.api import create_app

    settings = get_settings()
    tracer = Tracer(exporters=build_exporters(settings))
    app = create_app(injection.runtime.graph, tracer=tracer)
    print(
        f"OpsPilot mock console on http://{args.host}:{args.port} "
        f"(fault={spec.fault_id} {spec.name}, mode=mock)"
    )
    print(
        f"Inject with: python sandbox/inject_fault.py --fault {spec.fault_id} "
        f"--base-url http://{args.host}:{args.port}"
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
