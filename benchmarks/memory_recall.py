"""Does the memory find what it once wrote down, when it is asked for in other words, among thousands of other entries?

30 facts are written once, each with a question that uses other words; the rest are look-alikes: the same kinds of facts about other people, places and things.
Everything is made up, in a database of its own that is thrown away afterwards; meaning is compared by the real embedding model of this computer.

    docker exec -i -w /app agentoodle-worker python - 3000 < benchmarks/memory_recall.py
"""
import json
import logging
import os
import random
import subprocess
import sys
import time

N = int(sys.argv[1]) if len(sys.argv) > 1 else 1000
LIVE = os.environ["DATABASE_URL"]
# the embedding model as it is set up on the live platform
TARGET = json.loads(subprocess.run([sys.executable, "-c", "import json; from agentoodle.llm import registry; t = registry.role_target('embedding'); print(json.dumps(vars(t) if t else None))"], capture_output=True, text=True).stdout.splitlines()[-1])
os.environ["DATABASE_URL"] = LIVE.rsplit("/", 1)[0] + "/agentoodle_recall"
logging.disable(logging.WARNING)
from sqlalchemy import create_engine, text  # noqa: E402


def database(make: bool) -> None:
    with create_engine(LIVE, isolation_level="AUTOCOMMIT").connect() as c:
        c.execute(text("DROP DATABASE IF EXISTS agentoodle_recall WITH (FORCE)"))
        if make:
            c.execute(text("CREATE DATABASE agentoodle_recall"))


FACTS = [
    ("Dentist", "Dr. Oduya at Lindenhof 4 looks after the teeth of the family; ring before nine.", "who do I call about a toothache?"),
    ("Wifi in the cabin", "The router stands behind the stove; restart it when nothing loads.", "internet is down at the holiday house, what helps?"),
    ("Invoice rule", "Bills above 400 euros are split into two parts for the accountant Marlow.", "how should a large bill be handed to bookkeeping?"),
    ("Coffee order", "Prefers a flat white with oat milk, never sugar.", "what do they like to drink in the morning?"),
    ("Deployment window", "Project Heron goes live only on Tuesdays after 18:00, because the night shift watches it.", "when may Heron be released?"),
    ("Car", "The grey estate needs its inspection in March; the garage is Tillmann & Sons.", "where is the vehicle checked and in which month?"),
    ("Allergy", "The youngest cannot eat hazelnuts; a tiny piece made her face swell.", "is there any food a child must avoid?"),
    ("Newsletter tone", "Write it short and dry, no exclamation marks, sign with first name only.", "in which style should the monthly mailing be written?"),
    ("Backup", "The nightly copy of the photo archive runs on the small server in the cellar at 02:30.", "where do the pictures get saved a second time?"),
    ("Gym", "Membership at Ironworks ends on 30 June; cancel six weeks before.", "until when do I have to end the fitness contract?"),
    ("Supplier", "Kestrel Paper delivers late in August every year; order in July.", "why should envelopes be bought early in summer?"),
    ("Presentation", "The board wants numbers on the first slide and no more than seven slides.", "how long may the talk for the directors be?"),
    ("Plants", "The fern in the hall gets water every fourth day, the cactus once a month.", "how often must the green things at home be watered?"),
    ("Language", "Reports for the Lisbon office are written in Portuguese, all others in English.", "which tongue for documents going to Portugal?"),
    ("Hotel", "In Vienna always the Alder House, a quiet room to the yard.", "where to stay on a trip to the Austrian capital?"),
    ("Test data", "Never use the customer table for trials; there is a made-up one named sandbox_people.", "with which records can I try out a query safely?"),
    ("Birthday", "Aunt Ingrid turns seventy on 14 May and wishes for a trip on the river.", "what could we give the old relative this spring?"),
    ("Printer", "The one on the second floor jams with thick paper; use the tray at the side.", "the machine for printing keeps getting stuck, any trick?"),
    ("Payment", "Rent leaves the joint account on the third working day.", "from where and when is the flat paid?"),
    ("Meeting habit", "No appointments before ten and none on Friday afternoon.", "at which times should nothing be put in the calendar?"),
    ("Search result", "The cheapest ferry to Bastia was with Corsair Line, 84 euros with a bicycle.", "what did the boat to Corsica cost?"),
    ("Bug", "The export broke because the decimal comma was read as a separator; fixed by quoting.", "why was the csv file wrong back then?"),
    ("Contract", "The agreement with Norrland Timber renews by itself unless stopped before October.", "which deal goes on automatically?"),
    ("Music", "While working only instrumental pieces, singing distracts.", "what should play in the background at the desk?"),
    ("Passport", "It runs out in November 2028 and lies in the blue folder.", "where is the travel document and how long is it valid?"),
    ("Colour", "The company blue is #14406B, the older one is no longer allowed.", "which shade belongs in the logo?"),
    ("School", "The boy is picked up at 15:20 at the east gate, on Wednesdays an hour earlier.", "when does my son finish on Wednesday?"),
    ("Medicine", "The drops for the dog are given with food, five in the evening.", "how does the pet get its treatment?"),
    ("Password habit", "Keys are kept in the safe program, never in notes or chats.", "where do secrets belong?"),
    ("Recipe", "The lentil soup for guests wants cumin and a splash of vinegar at the end.", "how do I season the dish for visitors?"),
]
WHO = "Bruno Clara Dmitri Elif Farid Greta Hugo Iris Jonas Kaya Lars Mina Nils Olga Pavel Rosa Sven Tara Umar Vera".split()
ALIKE = [
    ("Dentist of {w}", "{w} goes to the practice at {n} Mill Street, appointments on {d}."), ("Invoice {n}", "The bill of {w} over {n} euros was paid on {d}."),
    ("Trip of {w}", "{w} took the train to {c} for {n} euros and stayed three nights."), ("Meeting with {w}", "We agreed with {w} to look at the {t} again on {d}."),
    ("Printer in room {n}", "{w} ordered new toner for it on {d}."), ("Report on the {t}", "{w} finished version {n} of the report on the {t}."),
    ("Car of {w}", "The van of {w} passed its inspection, mileage {n}."), ("Bug {n} in the {t}", "{w} found that the {t} stopped after {n} rows; closed on {d}."),
    ("Taste of {w}", "{w} drinks tea and dislikes the {t}."), ("Delivery {n}", "The {t} for {w} arrives on {d} from {c}."),
]
CITY, THING, DAY = "Oslo Turin Ghent Porto Cracow Lyon Bergen Malaga".split(), "export|newsletter|contract|backup|plant order|music system|school form|soup recipe|logo|calendar".split("|"), "Monday Tuesday Wednesday Thursday Friday".split()

database(True)
try:
    from agentoodle.db import SessionLocal, init_db
    from agentoodle.memory.work_graph import record_work, search_work
    from agentoodle.models import Agent
    from agentoodle.services.agents import seed_default_agents

    from agentoodle.llm import registry

    if TARGET:
        there = registry.role_target
        registry.role_target = lambda role: registry.Target(**TARGET) if role == "embedding" else there(role)
    init_db()
    rnd = random.Random(7)
    with SessionLocal() as db:
        seed_default_agents(db)
        db.commit()
        agent = db.query(Agent).first()
        lines = [(t, s, None) for t, s, _ in FACTS]
        while len(lines) < N + len(FACTS):
            t, s = rnd.choice(ALIKE)
            v = {"w": rnd.choice(WHO), "n": rnd.randint(12, 9900), "d": rnd.choice(DAY), "c": rnd.choice(CITY), "t": rnd.choice(THING)}
            lines.append((t.format(**v), s.format(**v), None))
        rnd.shuffle(lines)
        for t, s, _ in lines:
            record_work(db, agent, None, t, s, kind="note")
        db.commit()
        began = time.perf_counter()
        search_work(db, "warming up", agent=agent)
        first = time.perf_counter() - began
        made = -1
        for _ in range(200):                               # the vectors are made in the background, as after every job
            before, made = made, db.execute(text("select count(*) from memory_vectors")).scalar() or 0
            if made == before:                            # the same words twice share one
                break
            search_work(db, "warming up", agent=agent)
            db.commit()
            time.sleep(0.5)
        told, took, missed = [], [], []
        for title, _, question in FACTS:
            began = time.perf_counter()
            got = [r["title"] for r in search_work(db, question, agent=agent)]
            took.append((time.perf_counter() - began) * 1000)
            place = got.index(title) + 1 if title in got else 0
            told.append(place)
            if place != 1:
                missed.append({title: place})
        by_name = [("Kestrel", "Supplier"), ("sandbox_people", "Test data"), ("14406B", "Colour"), ("Heron", "Deployment window"), ("Oduya", "Dentist"), ("anything about Corsair Line?", "Search result"),
                   ("Norrland Timber papers", "Contract"), ("what was with Ironworks", "Gym"), ("Marlow", "Invoice rule")]
        named = sum(title in [r["title"] for r in search_work(db, q, agent=agent)] for q, title in by_name)
        took.sort()
        print(json.dumps({"entries": len(lines), "vectors": db.execute(text("select count(*) from memory_vectors")).scalar(), "asked": len(FACTS), "found_first": sum(p == 1 for p in told), "found_among_eight": sum(p > 0 for p in told),
                          "names_found": f"{named} of {len(by_name)}", "ms_median": round(took[len(took) // 2]), "ms_most": round(took[-1]), "first_search_s": round(first, 1), "not_first": missed}))
finally:
    database(False)
