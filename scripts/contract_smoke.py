"""Contract smoke: validate core REST responses against the app's OpenAPI schema."""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "src"))

import httpx

from opspilot.api import create_app
from opspilot.demo import build_mock_graph


class SchemaError(ValueError):
    pass


def _resolve_ref(ref: str, root: Mapping[str, Any]) -> Mapping[str, Any]:
    if not ref.startswith("#/"):
        raise SchemaError(f"unsupported $ref: {ref}")
    node: Any = root
    for part in ref[2:].split("/"):
        key = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(node, Mapping) or key not in node:
            raise SchemaError(f"unresolvable $ref: {ref}")
        node = node[key]
    if not isinstance(node, Mapping):
        raise SchemaError(f"$ref does not point to object: {ref}")
    return node


def validate_schema(
    instance: Any,
    schema: Mapping[str, Any],
    root: Mapping[str, Any],
    path: str = "$",
) -> list[str]:
    if "$ref" in schema:
        return validate_schema(instance, _resolve_ref(str(schema["$ref"]), root), root, path)
    errors: list[str] = []
    for combinator in ("allOf",):
        if combinator in schema and isinstance(schema[combinator], list):
            for sub in schema[combinator]:
                errors.extend(validate_schema(instance, sub, root, path))
    if "anyOf" in schema and isinstance(schema["anyOf"], list):
        options = [sub for sub in schema["anyOf"] if isinstance(sub, Mapping)]
        if not any(not validate_schema(instance, sub, root, path) for sub in options):
            errors.append(f"{path}: does not match anyOf")
        return errors
    if "oneOf" in schema and isinstance(schema["oneOf"], list):
        options = [sub for sub in schema["oneOf"] if isinstance(sub, Mapping)]
        if not any(not validate_schema(instance, sub, root, path) for sub in options):
            errors.append(f"{path}: does not match oneOf")
        return errors
    expected_type = schema.get("type")
    if isinstance(expected_type, list):
        if instance is None and "null" in expected_type:
            return errors
        expected_type = next((item for item in expected_type if item != "null"), None)
    if expected_type == "null" and instance is not None:
        errors.append(f"{path}: expected null")
    elif expected_type == "string" and not isinstance(instance, str):
        errors.append(f"{path}: expected string, got {type(instance).__name__}")
    elif expected_type == "integer" and (isinstance(instance, bool) or not isinstance(instance, int)):
        errors.append(f"{path}: expected integer, got {type(instance).__name__}")
    elif expected_type == "number" and (
        isinstance(instance, bool) or not isinstance(instance, int | float)
    ):
        errors.append(f"{path}: expected number, got {type(instance).__name__}")
    elif expected_type == "boolean" and not isinstance(instance, bool):
        errors.append(f"{path}: expected boolean")
    elif expected_type == "object":
        if not isinstance(instance, Mapping):
            errors.append(f"{path}: expected object, got {type(instance).__name__}")
        else:
            required = schema.get("required") or []
            for key in required:
                if key not in instance:
                    errors.append(f"{path}: missing required field {key!r}")
            properties = schema.get("properties") or {}
            if isinstance(properties, Mapping):
                for key, sub in properties.items():
                    if key in instance and isinstance(sub, Mapping):
                        errors.extend(
                            validate_schema(instance[key], sub, root, f"{path}.{key}")
                        )
            additional = schema.get("additionalProperties")
            if additional is False and isinstance(properties, Mapping):
                extra = set(instance) - set(properties)
                if extra:
                    errors.append(f"{path}: unexpected fields {sorted(extra)}")
    elif expected_type == "array":
        if not isinstance(instance, list):
            errors.append(f"{path}: expected array, got {type(instance).__name__}")
        else:
            items = schema.get("items")
            if isinstance(items, Mapping):
                for index, item in enumerate(instance):
                    errors.extend(validate_schema(item, items, root, f"{path}[{index}]"))
    if "enum" in schema and instance not in schema["enum"]:
        errors.append(f"{path}: value {instance!r} not in enum")
    return errors


async def check_contracts() -> list[dict[str, Any]]:
    runtime = build_mock_graph()
    app = create_app(runtime.graph)
    results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://contract.local"
    ) as client:
        openapi_res = await client.get("/openapi.json")
        openapi = openapi_res.json()
        login = await client.post(
            "/api/v1/auth/login", json={"username": "admin", "password": "admin"}
        )
        if login.status_code != 200:
            raise RuntimeError(f"login failed: {login.status_code} {login.text}")
        auth = {"Authorization": f"Bearer {login.json()['token']}"}
        cases: list[tuple[str, str, Mapping[str, str]]] = [
            ("GET", "/api/v1/health", {}),
            ("GET", "/api/v1/me", auth),
            ("GET", "/api/v1/alerts?limit=5", auth),
            ("GET", "/api/v1/incidents?limit=5", auth),
            ("GET", "/api/v1/approvals", auth),
            ("GET", "/api/v1/stats", auth),
            ("GET", "/api/v1/audit", auth),
            ("GET", "/api/v1/eval-runs", auth),
        ]
        paths = openapi.get("paths") or {}
        schemas = (openapi.get("components") or {}).get("schemas") or {}
        root = {"components": {"schemas": schemas}}
        for method, url, headers in cases:
            path_key = url.split("?", 1)[0]
            response = await client.request(method, url, headers=headers)
            errors: list[str] = []
            if response.status_code != 200:
                errors.append(f"HTTP {response.status_code}")
            else:
                operation = (paths.get(path_key) or {}).get(method.lower()) or {}
                responses = operation.get("responses") or {}
                ok_schema = None
                for code, entry in responses.items():
                    if str(code).startswith("2") and isinstance(entry, Mapping):
                        content = entry.get("content") or {}
                        json_content = content.get("application/json") or {}
                        ok_schema = json_content.get("schema")
                        break
                if not isinstance(ok_schema, Mapping):
                    errors.append("no 2xx JSON schema in OpenAPI")
                else:
                    body = response.json()
                    errors.extend(validate_schema(body, ok_schema, root))
            results.append(
                {"method": method, "url": url, "status": response.status_code, "errors": errors}
            )
    return results


def main() -> int:
    results = asyncio.run(check_contracts())
    failed = False
    for item in results:
        if item["errors"]:
            failed = True
            print(f"FAIL {item['method']} {item['url']} -> {item['status']}: {item['errors']}")
        else:
            print(f"PASS {item['method']} {item['url']} -> {item['status']}")
    print(
        json.dumps(
            {"cases": len(results), "failed": sum(1 for r in results if r["errors"])}
        )
    )
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
