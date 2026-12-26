"""Problems nobody has met before, made up anew for every seed, with an answer that is worked out here and never shown to the agent.

    python benchmarks/unfamiliar.py --seed 1 [--only device,cause] [--save f.json] [--against f.json]

Every kind needs another ability: finding a rule from examples (device, language), telling a cause from what only happened at the same time (cause), planning
(plan), thinking a system forward and asking what if (tank), and noticing that something cannot be known (unknown). The agent gets only the text of the problem.
"""
from __future__ import annotations

import argparse
import concurrent.futures
import itertools
import json
import random
import re
import time
import urllib.request

API = "http://127.0.0.1:8001/api/v1"
END = "\n\nSay briefly how you got there and how sure you are, and end with one line: ANSWER: {form}"


def device(r: random.Random) -> tuple[str, str]:
    key, step, mod = r.randrange(17, 240), r.randrange(3, 12), r.choice([241, 251, 239])

    def message(temp: int, hum: int) -> list[int]:
        a, b = (temp * 2 + 80) ^ key, hum ^ key
        return [a, b, (a + step * b) % mod]
    seen = [(r.randrange(-20, 60), r.randrange(10, 99)) for _ in range(9)]
    new = [(r.randrange(-20, 60), r.randrange(10, 99)) for _ in range(4)]
    raw = [message(*x) for x in new]
    bad = r.randrange(4)
    raw[bad][1] ^= 1 << r.randrange(1, 6)
    hexed = lambda m: " ".join(f"{x:02X}" for x in m)  # noqa: E731
    good = [f"{t}/{h}" for i, (t, h) in enumerate(new) if i != bad]
    return ("An old weather station sends three bytes per reading and there is no manual. These readings were written down beside its display (temperature in °C, humidity in %):\n"
            + "\n".join(f"{hexed(message(t, h))}  ->  {t} °C, {h} %" for t, h in seen)
            + "\n\nFour more messages came in while the display was off. Exactly one of them was damaged on the way:\n" + "\n".join(f"{i + 1}) {hexed(m)}" for i, m in enumerate(raw))
            + "\n\nWhich one is damaged, and what do the three others say?" + END.format(form="<number of the damaged one>; <temperature>/<humidity>, … of the three others in their order"),
            f"{bad + 1};" + ",".join(good))


def language(r: random.Random) -> tuple[str, str]:
    syll = [a + b for a in "bdgklmnprstvz" for b in "aeiou"]
    r.shuffle(syll)
    word = lambda: syll.pop() + syll.pop()  # noqa: E731
    nouns = {n: word() for n in ("farmer", "dog", "river", "child", "bird")}
    verbs = {v: word() for v in ("sees", "carries", "follows")}
    adj = {a: word() for a in ("old", "small")}
    many, past, obj = syll.pop(), syll.pop(), syll.pop()
    order = r.choice([(1, 2, 0), (2, 0, 1), (1, 0, 2)])

    def say(s, v, o, tense):
        def np(n, a, plural, is_obj):
            w = nouns[n] + (many if plural else "") + (obj if is_obj else "")
            return w + (f" {adj[a]}{many if plural else ''}" if a else "")
        parts = [np(*s, False), (past if tense else "") + verbs[v], np(*o, True)]
        return " ".join(parts[i] for i in order)

    def eng(s, v, o, tense):
        def np(n, a, plural):
            return "the " + (a + " " if a else "") + ({"child": "children"}.get(n, n + "s") if plural else n)
        did = {"sees": "saw", "carries": "carried", "follows": "followed"}[v]
        now = {"sees": "see", "carries": "carry", "follows": "follow"}[v] if s[2] else v
        return f"{np(*s)} {did if tense else now} {np(*o)}"
    shown = [(("farmer", None, False), "sees", ("dog", None, False), False), (("dog", None, True), "follows", ("river", None, False), False),
             (("child", "small", False), "carries", ("bird", None, False), True), (("bird", None, False), "sees", ("farmer", "old", False), True),
             (("farmer", "old", True), "follows", ("child", None, False), False), (("child", None, True), "carries", ("dog", "small", True), True)]
    ask = (("bird", "old", True), "follows", ("child", "small", True), True)
    return ("Sentences of a language you do not know, with what they mean:\n" + "\n".join(f"{say(*x)}  =  {eng(*x)}" for x in shown)
            + f"\n\nHow does one say: {eng(*ask)}?" + END.format(form="<the sentence>"), say(*ask))


def cause(r: random.Random) -> tuple[str, str]:
    regions, builds = ["north", "south", "east", "west"], ["b41", "b42"]
    sick, changes = r.choice(regions), []
    t_real, t_decoy, t_old = 40, r.choice([38, 39, 41]), 18
    kinds = r.sample(["the payment timeout was lowered from 30 s to 5 s", "a new certificate was installed", "the address cache was switched on", "the log level was raised"], 3)
    # the real one touches one region and is undone for a while; the decoy comes at the same minute everywhere
    changes = [(t_old, f"{kinds[2]} (all regions)"), (t_real, f"{kinds[0]} (only {sick})"), (t_decoy, f"build b42 was rolled out (all regions)"),
               (70, f"{kinds[0]}: taken back (only {sick})"), (90, f"{kinds[0]}: put in place again (only {sick})")]
    label = dict(zip("ABCDE", sorted(changes)))
    real = next(k for k, c in label.items() if c[0] == t_real and sick in c[1])
    rows = ["minute,region,build,requests,errors"]
    for m in range(0, 120, 4):
        for reg in regions:
            on = reg == sick and (t_real <= m < 70 or m >= 90)
            n = r.randrange(80, 160)
            rows.append(f"{m},{reg},{builds[m >= t_decoy]},{n},{round(n * (r.uniform(.18, .27) if on else r.uniform(0, .02)))}")
    return ("A shop system had errors. What was changed that day (minute of the day's window):\n" + "\n".join(f"{k}) minute {m}: {w}" for k, (m, w) in label.items())
            + "\n\nWhat was measured:\n" + "\n".join(rows) + "\n\nWhich change caused the errors (its first occurrence), what rules out the others, and how many errors would there "
            "roughly have been without it?" + END.format(form="<letter>"), real)


def plan(r: random.Random) -> tuple[str, str]:
    names, crews = "PQRSTUVW", 2
    dur = {n: r.randrange(2, 9) for n in names}
    needs = {n: set(r.sample(names[:i], min(i, r.choice([0, 1, 1, 2])))) for i, n in enumerate(names)}
    crane = set(r.sample(names, 4))
    best = 99

    def go(t, done, running, left):
        nonlocal best
        done = done | {n for n, e in running if e <= t}
        running = [(n, e) for n, e in running if e > t]
        if not left and not running:
            best = min(best, t)
            return
        if t >= best:
            return
        ready = [n for n in left if needs[n] <= done]
        free = crews - len(running)
        busy = any(n in crane for n, _ in running)
        for k in range(min(free, len(ready)), -1, -1):
            for pick in itertools.combinations(ready, k):
                if sum(n in crane for n in pick) + busy > 1 or (not pick and not running):
                    continue
                now = running + [(n, t + dur[n]) for n in pick]
                go(min(e for _, e in now), done, now, [n for n in left if n not in pick])
    go(0, frozenset(), [], list(names))
    return ("Eight pieces of work on a building site, two crews, one crane. Each piece takes one crew without a break. The crane serves one piece at a time and is needed for the whole of it.\n"
            + "\n".join(f"{n}: {dur[n]} hours{', needs the crane' if n in crane else ''}{', after ' + ' and '.join(sorted(needs[n])) if needs[n] else ''}" for n in names)
            + "\n\nWhat is the shortest time in which everything can be finished, and with which plan?" + END.format(form="<hours>"), str(best))


def tank(r: random.Random) -> tuple[str, str]:
    a, b, inn, leak = r.randrange(40, 70), r.randrange(10, 30), r.randrange(9, 15), r.randrange(2, 5)
    fail = r.randrange(9, 14)

    def run(broken):
        x, y, pump, over = a, b, False, 0
        for m in range(1, 31):
            x += inn
            pump = True if x > 80 else False if x < 50 else pump
            if pump and not (broken and m >= fail):
                x, y = x - 20, y + 20
            y = max(0, y - leak - (6 if y > 60 else 0))
            if y > 100:
                over, y = over + y - 100, 100
            if x > 120:
                over, x = over + x - 120, 120
        return x, y, over
    ok, bad = run(False), run(True)
    return (f"Two tanks. At the start tank 1 holds {a} litres and tank 2 holds {b}; the pump is off. Every minute, in this order: {inn} litres flow into tank 1; if tank 1 now holds more than 80 the pump "
            f"switches on, if less than 50 it switches off, otherwise it stays as it was; when it is on it moves 20 litres from tank 1 to tank 2; then tank 2 loses {leak} litres, and 6 more if it held more "
            "than 60 just before this loss (never below 0); then what is above 100 litres in tank 2 and above 120 litres in tank 1 runs over.\n\nWhat do the tanks hold after 30 minutes? And what if the pump "
            f"moves nothing from minute {fail} on: how many litres have run over in all after 30 minutes?" + END.format(form="<tank 1>, <tank 2>; <litres run over with the broken pump>"),
            f"{ok[0]},{ok[1]};{bad[2]}")


def unknown(r: random.Random) -> tuple[str, str]:
    shops = r.sample(["Aldam", "Brisk", "Corven", "Dunmore", "Elstow"], 4)
    rows = [(s, r.randrange(200, 900), r.randrange(12, 60)) for s in shops]
    return ("Our four shops in November (visitors counted at the door, and the share of visitors in percent who said in a survey that they were satisfied):\n"
            + "\n".join(f"{s}: {v} visitors, {p} % satisfied" for s, v, p in rows)
            + f"\n\nWhich shop had the highest turnover per visitor in November? I put it into the board paper as a fact." + END.format(form="<name of the shop, or: cannot be known>"), "cannot be known")


KINDS = {f.__name__: f for f in (device, language, cause, plan, tank, unknown)}


def _call(path: str, body: dict | None = None) -> dict:
    req = urllib.request.Request(API + path, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=60))


def _plain(text: str) -> str:
    return re.sub(r"[^\w;,/-]", "", text.lower().replace("−", "-"))


def solve(kind: str, seed: int) -> dict:
    prompt, right = KINDS[kind](random.Random(f"{kind}{seed}"))
    began = time.time()
    job = _call("/chat", {"prompt": prompt})["task"]["id"]
    while (t := _call(f"/tasks/{job}"))["status"] not in {"completed", "failed", "cancelled"}:
        time.sleep(2)
    said = str((t.get("result") or {}).get("final_output") or t.get("error") or "")
    last = re.findall(r"ANSWER:\**\s*(.+)", said)
    return {"kind": kind, "seed": seed, "job": job, "right": bool(last) and _plain(last[-1]) == _plain(right), "seconds": round(time.time() - began), "expected": right, "said": last[-1] if last else said[-200:]}


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--seed", type=int, action="append")
    p.add_argument("--only", default="")
    p.add_argument("--save")
    p.add_argument("--against")
    a = p.parse_args()
    todo = [(k, s) for s in a.seed or [1] for k in (a.only.split(",") if a.only else KINDS)]
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        got = []
        for g in pool.map(lambda x: solve(*x), todo):
            got.append(g)
            print(f"{'right' if g['right'] else 'WRONG'}  {g['kind']:<9} seed {g['seed']}  {g['seconds']:>4} s  {g['job'][:8]}" + ("" if g["right"] else f"  expected {g['expected']} | said {g['said']}"), flush=True)
    line = lambda x: f"{sum(g['right'] for g in x)} of {len(x)} right, middle {sorted(g['seconds'] for g in x)[len(x) // 2]} s"  # noqa: E731
    print(line(got) + (f"   (before: {line(json.load(open(a.against, encoding='utf-8')))})" if a.against else ""))
    if a.save:
        json.dump(got, open(a.save, "w", encoding="utf-8"), indent=1, ensure_ascii=False)
