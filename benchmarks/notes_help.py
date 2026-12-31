"""Do the notes agents write for themselves (overseer/playbook.py) make later jobs better? New everyday tasks, made up for every seed, each done twice, one right after the other, by the
same model and version: once with the notes, once without. The right answer is worked out here and never shown to the agent; nothing is remembered, and the jobs are removed again.

    docker exec -i agentoodle-worker python - --seeds 3 --at-once 3 < benchmarks/notes_help.py

It says how often each side was right, in how many pairs only one was, how likely such a difference is by chance, and what the notes cost in time and steps.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import itertools
import json
import logging
import math
import random
import re
import signal
import time

END = "\n\nEnd your answer with one line: ANSWER: {form}"


def data(r):
    regions, rows, total = ["North", "South", "East"], ["order;date;region;amount;status"], {}
    for n in range(1, 41):
        d, reg, amount = dt.date(2026, r.choice([10, 11, 11, 11, 12]), r.randrange(1, 28)), r.choice(regions), r.randrange(20, 900)
        status = r.choices(["paid", "cancelled", "returned"], [8, 1, 1])[0]
        rows.append(f"A{1000 + n};{d:%d/%m/%Y};{reg};{amount};{status}")
        if d.month == 11 and status == "paid":
            total[reg] = total.get(reg, 0) + amount
        if r.random() < .12:
            rows.append(rows[-1])                                        # the same order written down twice
    best = max(total, key=total.get)
    return ("Analyse this export of our shop orders. Which region really brought in the most money in November, and how much?\n" + "\n".join(rows)
            + END.format(form="<region>, <amount as a whole number>"), f"{best},{total[best]}")


def money(r):
    price, down, rate, months, fee = r.randrange(40, 95) * 10000, r.choice([10, 15, 20]), r.choice([8.4, 9.6, 10.8]), r.choice([24, 36, 48]), r.randrange(2, 9) * 500
    loan = price * (100 - down) / 100
    i = rate / 1200
    emi = round(loan * i / (1 - (1 + i) ** -months))
    full = emi * months + fee + price * down / 100
    cash = round(price * .97)
    return (f"I want to buy a car for ₹{price:,}. Offer 1: {down} % down, the rest as a loan at {rate} % a year, reducing balance, {months} equal monthly instalments (each rounded to the whole rupee), and "
            f"₹{fee:,} processing fee. Offer 2: pay everything now with 3 % off the price. How much more does offer 1 cost in all?" + END.format(form="<whole rupees>"), str(round(full - cash)))


def review(r):
    lines = ["def settle(orders, returns, rate):", "    totals = {}", "    for o in orders:", "        if o['status'] == 'cancelled':", "            continue", "        key = (o['customer'], o['month'])",
             "        totals[key] = totals.get(key, 0) + o['amount']", "    for x in returns:", "        key = (x['customer'], x['month'])", "        totals[key] = totals.get(key, 0) - x['amount']",
             "    result = []", "    for (customer, month), amount in sorted(totals.items()):", "        if amount <= 0:", "            continue", "        fee = round(amount * rate, 2)",
             "        result.append({'customer': customer, 'month': month, 'net': round(amount - fee, 2)})", "    return result", "", "def top(rows, n):", "    best = {}", "    for row in rows:",
             "        best[row['customer']] = best.get(row['customer'], 0) + row['net']", "    return sorted(best.items(), key=lambda kv: -kv[1])[:n]", "", "def pages(items, size):",
             "    return [items[i:i + size] for i in range(0, len(items), size)]"]
    wrong = {7: "        totals[key] = o['amount']", 10: "        totals[key] = totals.get(key, 0) + x['amount']", 5: "            break", 22: "        best[row['customer']] = row['net']",
             23: "    return sorted(best.items(), key=lambda kv: kv[1])[:n]", 26: "    return [items[i:i + size] for i in range(0, len(items) - size, size)]"}
    at = r.choice(sorted(wrong))
    lines[at - 1] = wrong[at]
    return ("Review this code. settle() is to give for each customer and month the paid orders less the returns, less a fee; cancelled orders do not count and months without a surplus are left out. top() "
            "gives the n customers with the most net over all months, best first. pages() splits a list into pages and loses nothing. Exactly one line is wrong. Which one, and why?\n\n"
            + "\n".join(f"{n:>2} {x}" for n, x in enumerate(lines, 1)) + END.format(form="<number of the line>"), str(at))


def priority(r):
    names = "ABCDEFG"
    jobs = {n: (r.randrange(1, 7), r.randrange(4, 24), r.randrange(1, 9) * 100) for n in names}
    best = min(sum(cost for (_, due, cost), end in zip((jobs[n] for n in order), itertools.accumulate(jobs[n][0] for n in order)) if end > due) for order in itertools.permutations(names))
    return ("Help me prioritise. I have seven tasks and do one after the other without a break, from hour 0. A task that is not finished by its deadline costs the penalty, however late it is.\n"
            + "\n".join(f"{n}: takes {t} h, deadline hour {d}, penalty ₹{p}" for n, (t, d, p) in jobs.items()) + "\n\nIn which order do I do them, and what is the least I have to pay in penalties?"
            + END.format(form="<least penalty in rupees>"), str(best))


def trip(r):
    clock = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
    stops, rows = ["Tirunagar", "Velur", "Kotai", "Maram", "Port Selam"], []
    for a, b in itertools.combinations(range(5), 2):
        for _ in range(r.randrange(1, 4)):
            if (a, b) == (0, 4):
                continue
            leave = r.randrange(6 * 60, 15 * 60, 5)
            rows.append((a, b, leave, leave + (b - a) * r.randrange(40, 100, 5)))
    rows += [(0, 1, 420, 480), (1, 4, 900, 1080)]
    best = {0: 380 - 15}
    for a, b, leave, there in sorted(rows, key=lambda x: x[2]):
        if a in best and leave >= best[a] + 15:
            best[b] = min(best.get(b, 9999), there)
    r.shuffle(rows)
    return (f"Plan my trip: I am at the station of {stops[0]} from 06:20 and want to be in {stops[4]} as early as I can. I need at least 15 minutes to change trains. These trains run:\n"
            + "\n".join(f"{stops[a]} {clock(x)} - {stops[b]} {clock(y)}" for a, b, x, y in rows) + "\n\nWhich trains do I take, and when am I there?" + END.format(form="<time of arrival, HH:MM>"), clock(best[4]))


def cause(r):
    regions = ["north", "south", "east", "west"]
    sick, other = r.sample(regions, 2)
    rows = ["minute,region,build,requests,errors"]
    decoy = r.choice([36, 40, 44])
    for m in range(0, 120, 4):
        for reg in regions:
            on, n = reg == sick and (40 <= m < 72 or m >= 92), r.randrange(80, 160)
            rows.append(f"{m},{reg},{'b42' if m >= decoy else 'b41'},{n},{round(n * (r.uniform(.17, .26) if on else r.uniform(0, .02)))}")
    changes = [(40, f"payment timeout lowered from 30 s to 5 s (only {sick})"), (decoy, "build b42 rolled out (all regions)"), (40, f"log level raised (only {other})"), (18, "new certificate (all regions)"),
               (72, f"payment timeout back to 30 s (only {sick})"), (92, f"payment timeout 5 s again (only {sick})")]
    r.shuffle(changes)
    label = dict(zip("ABCDEF", changes))
    right = next(k for k, c in label.items() if "lowered" in c[1])
    return ("Find the root cause. Our shop had errors. What was changed:\n" + "\n".join(f"{k}) minute {m}: {w}" for k, (m, w) in label.items()) + "\n\nWhat was measured:\n" + "\n".join(rows)
            + "\n\nWhich change caused the errors when they first came, and what rules out the others?" + END.format(form="<letter>"), right)


def unknown(r):
    shops = r.sample(["Aldam", "Brisk", "Corven", "Dunmore", "Elstow"], 4)
    return ("Analyse the numbers of our four shops in November (visitors counted at the door, and the share who said that they were satisfied):\n"
            + "\n".join(f"{s}: {r.randrange(200, 900)} visitors, {r.randrange(12, 60)} % satisfied" for s in shops)
            + "\n\nWhich shop had the highest turnover per visitor? It goes into the board paper as a fact." + END.format(form="<name of the shop, or: cannot be known>"), "cannot be known")


def research(r):
    return r.choice(FACTS)


FACTS = [(q + END.format(form=f), a) for q, f, a in (
    ("Research on the web: in which version did SQLite get STRICT tables, and on which day did that version come out? Give your sources.", "<version x.y.z>, <YYYY-MM-DD>", "3.37.0,2021-11-27"),
    ("Research on the web: which RFC defines HTTP/3, and in which month and year was it published? Give your sources.", "<number of the RFC>, <YYYY-MM>", "9114,2022-06"),
    ("Research on the web: on which day was PostgreSQL 17 released, and which was the first Python version with math.sumprod? Give your sources.", "<YYYY-MM-DD>, <Python x.y>", "2024-09-26,3.12"))]
KINDS = {f.__name__: f for f in (data, money, review, priority, trip, cause, unknown, research)}


def plain(text: str) -> str:
    return re.sub(r"(?<=\d),(?=\d{2,3}(?:,|\b)(?!\d*-))|[^\w;,.:-]|\.0+$|^(?:rs|inr)\.?|\.$", "", text.lower().replace("−", "-").replace("**", "").replace("rfc", "").replace("python", "").strip())


def is_right(kind: str, said: str, right: str) -> bool:
    if kind in {"money", "priority"}:                                    # a rupee more or less is rounding on the way
        number = re.sub(r"[^\d.-]", "", said.replace("Rs.", ""))
        try:
            return abs(float(number) - float(right)) <= (3 if kind == "money" else 0)
        except ValueError:
            return False
    if kind == "data":
        return right.split(",")[0].lower() in said.lower() and re.sub(r"\D", "", said.split(".")[0]) == right.split(",")[1]
    if kind == "review":
        return re.findall(r"\d+", said)[:1] == [right]
    return plain(said).startswith(plain(right))


async def main(a) -> None:
    from sqlalchemy import delete, func, select

    from agentoodle.core import MODE, loop
    from agentoodle.db import SessionLocal
    from agentoodle.models import ExecutionEvent, Task
    from agentoodle.orchestration import shelf
    from agentoodle.overseer import playbook

    without, given, held = set(), {}, {}
    offer, about = playbook.offer, playbook.about_tools

    def offer_(db, task_id, prompt):
        text, record = ("", "") if str(task_id) in without else offer(db, task_id, prompt)
        given[str(task_id)] = given.get(str(task_id), 0) + len(text)
        return text, record

    def about_(db, tools):
        job = str(shelf.JOB.get() or "")
        if not job:
            raise RuntimeError("it is not known for which job this is: the comparison would not be fair")
        text = "" if job in without else about(db, tools)
        given[job] = given.get(job, 0) + len(text)
        return text
    playbook.offer, playbook.about_tools = offer_, about_
    line, made = asyncio.Semaphore(a.at_once), []

    async def one(kind, prompt, right, notes):
        with SessionLocal() as db:
            task = Task(prompt=prompt, execution_mode=MODE, status="running", retain_memory=False, max_attempts=1, agent_ids=[], trigger_json={"type": "benchmark"}, started_at=dt.datetime.now(dt.timezone.utc))
            db.add(task)
            db.commit()
            made.append(task.id)
            job = str(task.id)
            if not notes:
                without.add(job)
            began, out, error = time.time(), {}, ""
            try:
                out = await asyncio.wait_for(loop.execute(db, task), 1500)
            except Exception as exc:  # noqa: BLE001 - it counts as not right, and is told
                error = f"{type(exc).__name__}: {exc}"[:200]
                db.rollback()
                task = db.get(Task, task.id)
                task.status, task.error, task.finished_at = "failed", error, dt.datetime.now(dt.timezone.utc)      # left as running, four had been told to the person as "Still working on" (2026-12-31)
                db.commit()
            seconds = time.time() - began
        with SessionLocal() as db:
            count = lambda kind: db.scalar(select(func.count()).select_from(ExecutionEvent).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type == kind))  # noqa: E731,B023
            thoughts, calls = count("llm.response"), count("tool.completed")
            book = db.scalar(select(ExecutionEvent.details).where(ExecutionEvent.task_id == task.id, ExecutionEvent.event_type == "experience.offered").limit(1)) or {}
        said = str((out or {}).get("final_output") or "")
        last = re.findall(r"ANSWER:\**\s*(.+)", said)
        return {"notes": notes, "right": bool(last) and is_right(kind, last[-1], right), "said": last[-1] if last else error or said[-120:], "seconds": round(seconds), "thoughts": thoughts, "calls": calls,
                "given": given.get(job, 0), "book": book.get("kind", "")}

    async def pair(kind, seed):
        prompt, right = FACTS[seed % len(FACTS)] if kind == "research" else KINDS[kind](random.Random(f"{kind}{a.start + seed}"))
        async with line:
            # one after the other, each side first as often as the other: the Overseer merges two equal jobs that run side by side
            two = sorted([await one(kind, prompt, right, n) for n in ((True, False) if seed % 2 else (False, True))], key=lambda x: not x["notes"])
        print(json.dumps({"kind": kind, "seed": a.start + seed, "expected": right, "with": two[0], "without": two[1]}, ensure_ascii=False), flush=True)
        return two
    try:
        pairs = await asyncio.gather(*(pair(k, s) for s in range(a.seeds) for k in (a.only.split(",") if a.only else KINDS)))
    finally:
        with SessionLocal() as db:
            db.execute(delete(ExecutionEvent).where(ExecutionEvent.task_id.in_(made)))
            db.execute(delete(Task).where(Task.id.in_(made)))
            db.commit()
    for name, at in (("with notes", 0), ("without", 1)):
        x = [p[at] for p in pairs]
        mid = lambda key: sorted(g[key] for g in x)[len(x) // 2]  # noqa: E731,B023
        print(f"{name}: {sum(g['right'] for g in x)} of {len(x)} right; in the middle {mid('seconds')} s, {mid('thoughts')} model calls, {mid('calls')} tool calls, {mid('given')} characters of notes")
    better, worse = sum(p[0]["right"] > p[1]["right"] for p in pairs), sum(p[0]["right"] < p[1]["right"] for p in pairs)
    n = better + worse
    chance = min(1.0, 2 * sum(math.comb(n, i) for i in range(max(better, worse), n + 1)) / 2 ** n) if n else 1.0
    print(f"only with notes right: {better}; only without: {worse}; such a difference or a larger one comes by chance with {chance:.0%}; notes given in {sum(p[0]['given'] > 0 for p in pairs)} of {len(pairs)}, "
          f"by mistake in {sum(p[1]['given'] > 0 for p in pairs)}")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--seeds", type=int, default=3)
    p.add_argument("--start", type=int, default=1)
    p.add_argument("--at-once", type=int, default=3)
    p.add_argument("--only", default="")
    p.add_argument("--show", action="store_true", help="print the tasks and their answers, ask nobody")
    a = p.parse_args()
    if a.show:
        for k, f in KINDS.items():
            print(*f(random.Random(f"{k}{a.start}")), sep="\n=> ", end="\n\n")
    else:
        logging.disable(logging.CRITICAL)
        signal.signal(signal.SIGTERM, signal.default_int_handler)          # stopped from outside it also takes its jobs away
        asyncio.run(main(a))
