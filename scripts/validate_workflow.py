#!/usr/bin/env python3
"""Static checks for langflow/workflow.json (run in CI and before every commit).

Checks: valid JSON, edges point at real nodes/fields, every prompt variable is wired,
there is exactly one input and one output, and no secrets are committed.
If Langflow is installed, the flow is also loaded into Langflow's graph engine.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

FLOW = Path(__file__).resolve().parent.parent / "langflow" / "workflow.json"
errors: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        errors.append(msg)


raw = FLOW.read_text(encoding="utf-8")
flow = json.loads(raw)
nodes = {n["id"]: n for n in flow["data"]["nodes"]}
edges = flow["data"]["edges"]
types = [n["data"]["type"] for n in nodes.values()]

print(f"Validating {FLOW.name}: {len(nodes)} nodes, {len(edges)} edges")
check(types.count("ChatInput") == 1, "exactly one Chat Input")
check(types.count("ChatOutput") == 1, "exactly one Chat Output")
check("Knowledge" in types and types.count("Knowledge") == 2, "two Knowledge nodes (ingest + retrieve)")

for e in edges:
    s, t = nodes.get(e["source"]), nodes.get(e["target"])
    ok = s is not None and t is not None
    if ok:
        field = e["data"]["targetHandle"]["fieldName"]
        out = e["data"]["sourceHandle"]["name"]
        ok = field in t["data"]["node"]["template"] and any(
            o["name"] == out for o in s["data"]["node"]["outputs"]
        )
    check(ok, f"edge {e['source']}.{e['data']['sourceHandle']['name']} -> {e['target']}.{e['data']['targetHandle']['fieldName']}")

prompt = next(n for n in nodes.values() if n["data"]["type"] == "Prompt Template")
variables = set(re.findall(r"(?<!\{)\{(\w+)\}(?!\})", prompt["data"]["node"]["template"]["template"]["value"]))
wired = {e["data"]["targetHandle"]["fieldName"] for e in edges if e["target"] == prompt["id"]}
check(variables == {"context", "question"}, f"prompt variables are exactly context+question (found {sorted(variables)})")
check(variables <= wired, "every prompt variable is connected")

check(not re.search(r"sk-[A-Za-z0-9]{20,}|AIza[0-9A-Za-z_\-]{30,}|gsk_[A-Za-z0-9]{20,}", raw), "no API keys in the file")
for n in nodes.values():
    tpl = n["data"]["node"]["template"]
    if "api_key" in tpl:
        check(not tpl["api_key"].get("value"), f"{n['id']}: api_key field is empty")

try:  # optional: engine-level load
    from lfx.graph import Graph
    g = Graph.from_payload(flow["data"], flow_id="validate", flow_name=flow["name"])
    check(len(g.vertices) == len(nodes), f"Langflow graph engine loaded all {len(g.vertices)} vertices")
except ImportError:
    print("  skip Langflow not installed; engine load check skipped")
except Exception as exc:  # noqa: BLE001
    check(False, f"Langflow graph engine could not load the flow: {exc!r}")

print("\nRESULT:", "FAILED" if errors else "all checks passed")
sys.exit(1 if errors else 0)
