"""Pick a 150-question test set: 100 from the 1000 suite and 50 from the 500 suite.

Coverage first: every category of both suites; within a category, different question templates, scenario folders,
difficulties and (500 suite) capabilities; harder questions are preferred. Near-duplicates are skipped within and
across both suites. Deterministic: the same files always give the same selection.

    python benchmarks/select_150.py                          -> benchmarks/selected_150.json
    python benchmarks/select_150.py --n1000 50 --n500 20     -> benchmarks/selected_70.json
    python benchmarks/run_1000.py --ids-file benchmarks/selected_150.json             (the 100)
    python benchmarks/run_1000.py --suite 500 --ids-file benchmarks/selected_150.json (the 50)
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DOCS = Path.home() / "Documents"
RANK = {"expert": 0, "advanced": 1, "intermediate": 2, "basic": 3, "beginner": 3}
STOP = set("a an the and or of for to in on with from by is it this that your my me i you be as at into using use".split())


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP and len(w) > 2}


def template(text: str) -> str:
    """The question's pattern: its opening words ("analyse the problem and identify its root cause")."""
    return " ".join(re.findall(r"[a-z]+", text.lower())[:6])


def too_similar(q: dict, chosen: list[dict], limit: float = 0.55) -> bool:
    a = words(q["question"])
    for c in chosen:
        b = words(c["question"])
        if a and b and len(a & b) / len(a | b) >= limit:
            return True
    return False


def pick(questions: list[dict], per_cat: dict[str, int], folder_of, chosen_all: list[dict]) -> list[dict]:
    by_cat: dict[str, list[dict]] = defaultdict(list)
    for q in questions:
        by_cat[q["category"]].append(q)
    out: list[dict] = []
    for cat, items in by_cat.items():
        items = sorted(items, key=lambda q: (RANK.get(str(q.get("difficulty")).lower(), 2), q["id"]))
        got: list[dict] = []
        seen_t, seen_f, seen_d, seen_c = set(), set(), set(), set()
        while len(got) < per_cat.get(cat, 0):
            best, best_score = None, None
            for q in items:
                if q in got or too_similar(q, got + chosen_all + out):
                    continue
                caps = set(q.get("capabilities") or [])
                score = (
                    (template(q["question"]) not in seen_t) * 4
                    + (folder_of(q) not in seen_f) * 3
                    + len(caps - seen_c)
                    + (q.get("difficulty") not in seen_d) * 1
                )
                if best_score is None or score > best_score:
                    best, best_score = q, score
            if best is None:
                break
            got.append(best)
            seen_t.add(template(best["question"]))
            seen_f.add(folder_of(best))
            seen_d.add(best.get("difficulty"))
            seen_c |= set(best.get("capabilities") or [])
        out += got
    return out


def spread(cats: list[str], total: int) -> dict[str, int]:
    base, extra = divmod(total, len(cats))
    return {c: base + (1 if i < extra else 0) for i, c in enumerate(cats)}


def main() -> None:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--n1000", type=int, default=100)
    ap.add_argument("--n500", type=int, default=50)
    args = ap.parse_args()
    b1000 = json.loads((ROOT / "ai_agent_capability_benchmark_1000.json").read_text(encoding="utf-8"))
    b500 = json.loads((ROOT / "ai_agent_full_capability_benchmark_500.json").read_text(encoding="utf-8"))
    m1000 = json.loads((DOCS / "agentoodle-benchmark-1000" / "manifest.json").read_text(encoding="utf-8"))["questions"]

    cats1000 = list(dict.fromkeys(q["category"] for q in b1000["questions"]))
    first = pick(b1000["questions"], spread(cats1000, args.n1000), lambda q: (m1000.get(q["id"]) or {}).get("folder"), [])

    cats500 = list(dict.fromkeys(q["category"] for q in b500["questions"]))
    second = pick(b500["questions"], spread(cats500, args.n500), lambda q: q.get("folder"), first)

    def row(q, suite):
        return {"id": q["id"], "suite": suite, "category": q["category"], "difficulty": q.get("difficulty"),
                "question": q["question"]}

    result = {
        "description": f"{len(first) + len(second)}-question test set: {len(first)} from the 1000 suite (every category) + {len(second)} from the 500 suite "
                       "(every category); different templates, folders, difficulties and capabilities; no near-duplicates.",
        "suite_1000_ids": [q["id"] for q in first],
        "suite_500_ids": [q["id"] for q in second],
        "questions": [row(q, "1000") for q in first] + [row(q, "500") for q in second],
    }
    out = ROOT / "benchmarks" / f"selected_{len(first) + len(second)}.json"
    out.write_text(json.dumps(result, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"{len(first)} + {len(second)} = {len(first) + len(second)} questions -> {out}")
    for name, qs, cats in (("1000", first, cats1000), ("500", second, cats500)):
        missing = [c for c in cats if not any(q["category"] == c for q in qs)]
        print(f"suite {name}: {len({q['category'] for q in qs})}/{len(cats)} categories; missing: {missing or 'none'}")


if __name__ == "__main__":
    main()
