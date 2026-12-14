#!/usr/bin/env python3
"""Offline protocol fixture with no model calls, quality judgments, or fabricated usage."""
import json
import sys

request = json.load(sys.stdin)
properties = request["output_schema"].get("properties", {})
if "retention_days" in properties:
    output = {"retention_days": 14}
else:
    output = {"summary": "Offline fixture received the review input; no actual AI review was performed", "findings": []}
print(json.dumps({"output": output, "provider": "local-fixture", "model": None, "usage": None, "cost_usd": None}, ensure_ascii=False))
