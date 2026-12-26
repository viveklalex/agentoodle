"""A long list of entries of one kind, told as a table: the names of the fields once, and what is the same in all entries once. Nothing is left out.
The 300 programs of a computer took 36,000 tokens, and most of them were the same eight field names said 300 times (2026-12-26)."""
from __future__ import annotations

import json
from typing import Any

FEW = 5


def told(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: told(v) for k, v in value.items()}
    if not isinstance(value, list):
        return value
    if len(value) < FEW or not all(isinstance(v, dict) and v for v in value) or any(v.keys() != value[0].keys() for v in value):
        return [told(v) for v in value]
    said = {k: {json.dumps(v[k], sort_keys=True, default=str) for v in value} for k in value[0]}
    same, each = [k for k in said if len(said[k]) == 1], [k for k in said if len(said[k]) > 1]
    if not each:
        return [told(v) for v in value]
    return {**({f"the same in all {len(value)}": {k: told(value[0][k]) for k in same}} if same else {}), "columns": each, "rows": [[told(v[k]) for k in each] for v in value]}
