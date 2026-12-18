"""Compile OWNER_CONSTITUTION.md into deploy/opa/data.json for the OPA sidecar.

    python -m agentoodle.overseer.opa_bundle [out_dir]

An unsigned / tampered constitution contributes nothing: the data then comes from the code floor only (every
catalogue action known, class C needs approval, safe default paths). The Guardian rewrites this file itself
whenever the constitution changes (see guardian.main)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from agentoodle.overseer import constitution
from agentoodle.overseer.policy import CATALOGUE, classify


def compile_data() -> dict:
    con = constitution.load()
    pol = con["policy"] if con["ok"] else {}
    approval = sorted(a for a in CATALOGUE if classify(a, pol, {})[0] == "C")
    paths = sorted(set((pol.get("allowed_read_paths") or ["/app/workspace"]) + (pol.get("allowed_write_paths") or ["/app/workspace/outputs"])))
    return {"overseer_config": {  # its own root: data.overseer holds the policy package itself
            "known_actions": sorted(CATALOGUE), "approval_required": approval, "allowed_paths": paths,
                         "prohibited": sorted(a for a, v in CATALOGUE.items() if v[0] == "D"),
                         "constitution_ok": con["ok"], "constitution_version": con["version_hash"]}}


def write(out_dir: Path) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / "data.json"
    data = json.dumps(compile_data(), indent=1)
    if not target.exists() or target.read_text(encoding="utf-8") != data:
        tmp = target.with_suffix(".tmp")
        tmp.write_text(data, encoding="utf-8")
        tmp.replace(target)
    return target


def main() -> None:
    print(f"wrote {write(Path(sys.argv[1]) if len(sys.argv) > 1 else Path('deploy/opa'))}")


if __name__ == "__main__":
    main()
