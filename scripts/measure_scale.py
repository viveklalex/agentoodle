"""How many agents can one worker process carry? A database of its own (DATABASE_URL must end with /agentoodle_scale), a model with fixed answers.

python scripts/measure_scale.py <agents> <at once> [jobs]"""
import asyncio, json, os, sys, time, uuid, logging

assert os.environ['DATABASE_URL'].endswith('/agentoodle_scale')
logging.disable(logging.CRITICAL)
import psutil
from sqlalchemy import select, func, text
from agentoodle.db import SessionLocal, init_db, engine
import agentoodle.llm.embeddings as E
import agentoodle.overseer.vault.memory_storage as MS
from agentoodle.models import Agent, Task, ExecutionEvent, AgentInstance
from agentoodle.orchestration.engine import orchestrator
from agentoodle.agents.factory import agent_factory
from agentoodle.services.agents import seed_default_agents
from agentoodle.memory.manager import memory_manager
N, P, JOBS, DELAY = int(sys.argv[1]), int(sys.argv[2]), int(sys.argv[3]) if len(sys.argv)>3 else 1, 1.0
import hashlib
def vec(t): h=hashlib.sha256(t.encode()).digest(); return [b/255 for b in h]*24
E.embed_many=lambda ts:[vec(t) for t in ts]; MS.embed=vec
live=peak=calls=0
async def chat(messages, model=None, tools=None, temperature=0.2, response_format=None, **_):
    global live,peak,calls
    live+=1; calls+=1; peak=max(peak,live)
    await asyncio.sleep(DELAY); live-=1
    if response_format:
        return {"content": json.dumps({"parts":[],"verdict":"pass","problems":[],"fix":"","facts":[],"relationships":[],"steps":[],"pairs":[],"lines":[]})}
    if tools and not any(m.get('role')=='tool' for m in messages):
        return {"content":"","tool_calls":[{"function":{"name":"time_now","arguments":{}}}]}
    import re
    own=re.search(r"Your specific responsibility: Report number (\d+)", str([m for m in messages if m['role']=='user'][0]['content']))
    return {"content": f"RESULT-{own.group(1)}" if own else "ALL DONE"}
async def nofacts(*a,**k): return {"content":'{"facts": [], "relationships": []}'}
orchestrator.ollama.chat=chat; memory_manager._extract_async=nofacts
orchestrator.settings.max_parallel_agents=P
import agentoodle.capacity as C
C.snapshot=lambda fresh=False:{"free_mb":9999,"cpu_percent":1,"cores":8,"inference":{},"parallel":P,"limited_by":"test"}
init_db()
def make(j):
    with SessionLocal() as db:
        seed_default_agents(db); db.commit()
        nodes=[{"key":f"w{i}","name":f"Worker {j}-{i}-{uuid.uuid4().hex[:4]}","role":"worker","description":f"Report number {i}","system_prompt":"Work.","lifecycle_type":"ephemeral","parent_key":None,"depends_on":[],"requested_tools":["time_now"],"memory_policy":{}} for i in range(N)]
        nodes.append({**nodes[0],"key":"end","name":f"Reporter {j} {uuid.uuid4().hex[:4]}","role":"reporter","description":"Bring it together","depends_on":[f"w{i}" for i in range(N)]})
        t=Task(prompt="Collect the numbers",execution_mode="dag",agent_ids=[],status="running",plan_json={"agents":nodes},max_attempts=1,trigger_json={"type":"api"}); db.add(t); db.flush()
        ids=agent_factory.materialize(db,t.id,t.plan_json); 
        for n in nodes: n["agent_id"]=str(ids[n["key"]])
        t.agent_ids=[n["agent_id"] for n in nodes]; t.plan_json={"agents":nodes,"agent_id_map":{k:str(v) for k,v in ids.items()}}
        db.commit(); return t.id
late=0.0
async def watch():
    global late
    while True:
        s=time.monotonic(); await asyncio.sleep(0.1); late=max(late,time.monotonic()-s-0.1)
async def run(tid):
    with SessionLocal() as db:
        try: await orchestrator.execute_task(db, db.get(Task,tid)); return None
        except Exception as e: return f"{type(e).__name__}: {str(e)[:300]}"
async def main():
    w=asyncio.create_task(watch()); e=await asyncio.gather(*(run(t) for t in tids)); w.cancel(); return e
from sqlalchemy import event as _ev
out=0; most=0
@_ev.listens_for(engine,'checkout')
def _o(*a):
    global out,most
    out+=1; most=max(most,out)
@_ev.listens_for(engine,'checkin')
def _i(*a):
    global out
    out-=1
import faulthandler; faulthandler.dump_traceback_later(int(os.environ.get('DUMP','60')),exit=False)
me=psutil.Process(); m0=me.memory_info().rss
s=time.monotonic(); tids=[make(j) for j in range(JOBS)]; made=time.monotonic()-s
c0=time.process_time(); s=time.monotonic(); errs=asyncio.run(main()); took=time.monotonic()-s; cpu=time.process_time()-c0
with SessionLocal() as db:
    right=wrong=0; states={}
    for tid in tids:
        t=db.get(Task,tid); outs=(t.result or {}).get("outputs") or []
        by={n["key"]:n for n in t.plan_json["agents"]}
        for o in outs:
            n=o.get("node"); 
            if n and n!="end": right+=o["output"]==f"RESULT-{n[1:]}"; wrong+=o["output"]!=f"RESULT-{n[1:]}"
        for k,v in ((t.result or {}).get("execution") or {}).get("counts",{}).items(): states[k]=states.get(k,0)+(v if isinstance(v,int) else 0)
    faulthandler.cancel_dump_traceback_later(); print(json.dumps({"agents":N,"parallel":P,"jobs":JOBS,"plan_s":round(made,1),"run_s":round(took,1),"ideal_s":round((N/P)*3*DELAY+3,1),"cpu_s":round(cpu,1),"ms_cpu_per_agent":round(1000*cpu/(N*JOBS)),"model_calls":calls,"peak_model":peak,"connections":most,"loop_blocked_s":round(late,2),"mb_more":round((me.memory_info().rss-m0)/1e6),"right":right,"wrong":wrong,"states":states,"errors":[e for e in errs if e]}))
