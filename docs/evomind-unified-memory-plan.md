# EvoMind: one memory for everything

Plan of 31 December 2026. Nothing in it is built yet. State words in the tables describe the audit of that day:
**have** = exists and is filled, **part** = exists but scattered, nearly empty or not used, **new** = does not exist.

## 1. The result

Today what is known sits in EvoMind, the private vault, the world graph (`cog_*`), the Overseer's own tables, `platform_settings`
and the memory documents. Afterwards there is **one memory, EvoMind**:

- one form for every memory,
- one way in (`remember`) and one way out (`recall`),
- one graph that connects everything,
- one lifecycle every memory goes through,
- one place in the UI.

Personal, Work and World are three **views** of it. Relational, Prospective, Reflective and Collective are four more views across
all three. No view has a store of its own.

### Rules that hold for every step

1. **No hard-coding.** The memories listed in part 3 are rows in a catalogue the owner can change, not branches in code. The model
   decides where something belongs. It may use several labels, and it may propose a new sub-memory.
2. **Nothing is lost.** Originals stay. No text is cut; a long one is listed with a way to open it.
3. **Private stays private.** Personal content remains encrypted in the vault database. EvoMind is the only door to it.
4. **An agent never inherits another agent's private memory.**
5. **No new engine where one exists.** An old engine is moved or merged, and the old one is then removed.
6. **Each step goes live only when it answers at least as well as before** (part 9).

## 2. The form of a memory

`evomind_assertions` already has scope, confidence, evidence, version, status, both times (true from/to, learned at), agent, job and
kind. These are added:

| Field | Values | Why |
|---|---|---|
| `domain` | personal, work, world | Which view shows it |
| `memory` | a row of the catalogue, e.g. `work.failures` | Its sub-memory; more than one is allowed |
| `cognitive_type` | episodic, semantic, procedural, prospective, reflective | What kind of knowledge it is |
| `origin` | known, experienced, told, inferred | See below |
| `told_by` | owner, a person, an agent, a source | Who it came from |
| `owner_agent` / `visibility` | private, shared with named agents, common | Collective memory |
| `last_used`, `helped`, `hurt` | time and counts | Ranking and decay |

**Origin is never mixed.** The four are different kinds of information:

| Origin | Example | How it is treated |
|---|---|---|
| known | "Is interested in AI" | A fact, with the evidence that made it one |
| experienced | "Discussed an autonomous AI platform on 30 December" | An event; never changes, only gets old |
| told | "A colleague said the release moves to March" | Always shown with who said it |
| inferred | "May be planning to launch an AI product" | A guess with a probability; never stated as fact, never acted on alone |

An inference becomes known only when the owner confirms it or independent evidence proves it. The guess stays linked to the fact.

New tables: `evomind_catalogue` (the sub-memories), `evomind_lifecycle` (each change of state, when, by whom and why).
The event log (`cog_episodes`) and the world graph (`cog_entities`, `cog_facts`) become EvoMind's own tables: they are taken over where
they are, not copied, because they hold some 125,000 events and 95,000 things.

## 3. Every memory and its sub-memories

### A. Personal memory

| Memory | Sub-memories | Filled from | Engine | State |
|---|---|---|---|---|
| Identity | Profile, background, personality, skills | Profile page, chats, résumé | Owner model | part |
| Preferences | Likes, dislikes, communication preferences | Own words, corrections, approvals | Owner model | part |
| Knowledge | Learned notes, vault facts, topics | Vault, `owner_learned`, `memory.md` | Topic organiser | part |
| People | Relationships, contacts, interaction history | Messages, mail, chats | Entity engine | part |
| Behaviour | Habits, routines, recurring patterns | Repeated jobs, app use | Habits | part |
| Episodic | Experiences, conversations, events | Chats, jobs, calendar | Event log | part |
| Diary | Daily experiences, reflections, important moments | `together` diary, the day's events | Together | part |
| Goals | Short-term, long-term, abandoned goals | Own words, then confirmed | Goals | part (0 goals) |
| Emotional context | Preferences, reactions, recurring frustrations | Only the owner's own words | Owner model | new |
| Predictions | Potential future needs and situations | Routines, goals, calendar | Forecasts | part |
| Permissions | Privacy, consent, access policies | Access page, vault consents | Policy | have |
| Temporal | Past, present and changing circumstances | True-from/true-to of every fact | Lifecycle | part |

Emotional context holds what was said ("this keeps annoying me"), never a diagnosis or a label. It is off until the owner turns it on.

### B. Work memory

| Memory | Sub-memories | Filled from | Engine | State |
|---|---|---|---|---|
| Experience | Tasks, projects, completed work | Every finished job | Work graph | have |
| Knowledge | Technical knowledge, domain knowledge | Findings, documents | Consolidation | part |
| Playbooks | Strategies, best practices | `overseer/playbook.py` | Learning | have |
| Procedures | Step-by-step workflows | `overseer_procedures`, `known_steps` | Learning | part |
| Skills | Compiled skills, learned capabilities | Trusted procedures, skill library | Learning | part |
| Decisions | Decisions, rationale, alternatives | Chats, jobs, Overseer decisions | Extraction | part |
| Failures | Errors, failed approaches, lessons | Failed calls and what then worked | Learning | part |
| Rules | If-then conditions, operational rules | Lessons that held repeatedly | Rules | part (0 rules) |
| Habits | Recurring successful behaviours | Steps that succeed again and again | Learning | new |
| Relationships | Colleagues, teams, organizations | Messages, documents | Entity engine | part |
| Performance | Results, quality, execution metrics | Outcomes, time, tokens | Assurance | part |
| Projects | Project history, dependencies, milestones | Repositories, jobs, goals | Entity engine | part |
| Contradictions | Conflicting knowledge and decisions | Every write | Lifecycle | part (0 stored) |
| Self-reflection | Agent performance, mistakes, feedback | Reviews, corrections | Reflection | part |

**Failure memory** is one record with these parts, written when a job that met an error is over:

1. what was attempted,
2. the error, in its own words,
3. why it failed,
4. what eventually worked, or "nothing yet",
5. under which conditions that holds (program, version, site, system),
6. how often it held since.

It is given to an agent **before** it tries the same thing, together with the matching procedure.

### C. World memory

| Memory | Sub-memories | Filled from | Engine | State |
|---|---|---|---|---|
| Digital assets | Files, documents, code, repositories | Folder watcher | Perception | have (sync stuck) |
| Conversations | Coding chats, discussions, messages | Coding agents, chat apps | Histories | have |
| Connected applications | Email, calendar, GitHub, browser | Connected apps | App watcher | part |
| People and organizations | Public information, relationships, company profiles | News, research, mail | Entity engine | part |
| News | Technology, politics, economics, science | RSS, GDELT, Bluesky | World study | have |
| Markets | Financial markets, industry trends | Quotes, news | World study | have |
| Events | Upcoming and historical events | Calendar, news | Event log | part |
| Research | Investigations, studies, findings | Investigations, jobs | Explorer | have |
| Hypotheses | Unverified claims and assumptions | The thinking round | Reasoning | part (1,554 open, 8 settled) |
| Opportunities | Jobs, business ideas, relevant opportunities | News and mail against goals | Matching | new |
| Threats | Risks, disruptions, security events | News, sensors, own health | Matching | part |
| Suggestions | Potential actions and recommendations | Everything above | Next for you | part (598 unseen) |
| Environment | Relevant location, weather, device and activity context | Whereabouts, computer, weather | Sensors | part |

**Change memory** belongs to World and is written by every source: what it was, what it is now, when, and what it touches. Examples: new
commits, a person changes jobs, a product is announced, a market moves, a project changes direction, an event is cancelled.

## 4. The four memories across all three

### 4.1 Relational memory

One graph. Person → Company → Project → Conversation → Decision → Outcome is a path in it.

- **One node per real thing.** The three entity lists (EvoMind, world graph, vault) are matched by name, alias and meaning. In doubt the
  model decides; a merge can be undone.
- **Links carry evidence and time**, so "worked there until March" stays true.
- **Private nodes** stay in the vault. The common graph knows only that something private is connected, and only for those allowed to see it.

### 4.2 Prospective memory

What has not happened yet: follow up with someone, finish a project, prepare for an interview, look whether an opportunity has appeared,
revisit a decision, carry out a pending task.

- Read out of conversations and events, not only typed as reminders.
- Each has: what, for whom, from which sentence, due when **or upon what**, what counts as done.
- Replaces four separate lists: goals, commitments, plans, reminders. Their screens and times keep working.
- A finished one becomes an event; a dropped one stays as abandoned, with the reason.

### 4.3 Reflective memory

How the agents themselves do: previous reasoning outcomes, incorrect assumptions, failed executions, user corrections, successful
strategies, confidence calibration, improvements over time.

- Every prediction and hypothesis gets a date and a check, and is settled on that date.
- "80 % sure" is compared with how often that was right; the agent is told its own record.
- A correction by the owner weighs more than any automatic check.

### 4.4 Collective memory

| Memory | Purpose | Built from | State |
|---|---|---|---|
| Shared knowledge | Information available to authorized agents | `remember_shared` | have |
| Agent experiences | Experiences specific to each agent | Agent-private memories | have |
| Collaboration history | Previous interactions between agents | Agent questions and answers | part |
| Delegation history | Which agent performed which task | Sub-jobs, helper runs | part |
| Collective decisions | Decisions made through collaboration | Jobs with several agents | new |
| Agent reputation | Reliability based on observed outcomes | `overseer_agent_trust`, outcomes | part |
| Shared procedures | Workflows reusable across agents | Playbooks, procedures | have |
| Knowledge contributions | Information contributed by individual agents | `agent_id` of each memory | part |

Every memory keeps its source and its owner. Private is the default. Something becomes common only when it is proven or its owner agent
shares it, and it can be taken back. `evomind/access.py` remains the single check, for reading and for changing.

## 5. The lifecycle: one engine

```text
observed → extracted → classified → evaluated → candidate → validated → active
                                                                          ↓
                                              archived / expired ← updated / superseded
Beside it: rejected · disputed · quarantined · pending confirmation · deleted
```

| Part | What it does | Built from |
|---|---|---|
| Deduplication | One memory with all the evidence instead of several | New, on `recall.py` |
| Consolidation | Merges related memories, joins events into facts | `evomind/consolidate.py`, `cognition/consolidation.py` |
| Contradiction resolution | Better proven and newer wins; if unclear, one question to the owner | `evomind/contradictions.py` |
| Temporal management | Closes what is over, keeps it as history | `wem.py`, vault freshness |
| Confidence calibration | Evidence raises or lowers confidence | `ple.py`, vault scoring |
| Memory decay | Older and unused ranks lower; **never deletes** | Vault fading |
| Forgetting | Deletes by the owner's word or by retention, with every copy | `access.forget`, `purge_expired` |
| Recovery | Brings back what was archived or changed | Versions already kept |
| Provenance tracking | From every memory back to the original | `evomind_evidence` |
| Quality evaluation | Samples memories and checks them against the original | `assurance.py`, vault quality |

Text from outside (web, mail, files) can never confirm itself and never becomes a rule. A suspicious one goes to quarantine.

**Why validation is stuck now:** a lesson needs an outside check that hardly ever comes. New: whenever a job used a lesson, its outcome
counts for or against that lesson.

## 6. From source to memory

Sources: conversations, documents, file system, browser, communication, calendar, development, connected apps, external information,
environment, other agents (A2A, MCP), and the owner's own input. Each works event-driven, scheduled, on request or continuously.

1. **Collect**, if the owner's switch for that source is on.
2. **Keep the original** as an event, without passwords and keys.
3. **Understand:** the model finds memories, things, links, dates and intentions. Many small entries are read in one call.
4. **Label:** domain, sub-memories, type, origin.
5. **Evaluate:** reject, keep only as an event, or candidate.
6. **Validate and link:** against what is known.

Each source shows when it last delivered. One that falls silent raises an alarm. A failing source never stops the others.

## 7. Getting it out again

For each piece of work, one package is put together (it replaces today's `at_hand`, `context.py`, `cognition/context.py` and the vault slice):

1. **Understand the need:** which people, things, times and kinds of memory matter.
2. **Search in three ways at once:** by meaning, by exact words, by names and dates. Merged by rank.
3. **Walk the graph** from the hits: what is strongly connected to several of them comes up, even if it shares no word with the question.
4. **Check:** permission first, then still true, then contradictions.
5. **Rank for this task:** relevance, links, proof, age, and whether it helped before.
6. **Hand over:** the best ones whole; all others by title with a way to open them. The agent can go on searching as long as it likes.
7. **Learn:** what the agent really used is counted.

```json
{"task": "", "personal": [], "work": [], "world": [], "episodic": [], "procedural": [], "prospective": [], "reflective": [],
 "collective": [], "failures": [], "decisions": [], "contradictions": [], "confidence": {}, "provenance": [], "more": []}
```

The graph walk and any re-ranking stay only if the measurement in part 9 shows better answers.

## 8. What moves where

| Today | Afterwards | Old one |
|---|---|---|
| Profile and `owner_learned` in `platform_settings` | Personal: Identity, Preferences | Removed after the check |
| `memory.md`, `notes.md` | A readable page made from Personal memory; editing it changes the memories | Kept as backup |
| Unencrypted `owner_fact:` copies in EvoMind | Vault, read through EvoMind | Deleted after the check |
| Vault people, relations, predictions, consents | Same database, EvoMind's form | Converted |
| `overseer_procedures`, `known_steps`, `cog_skills` | Work: Procedures, Skills | Merged |
| `evomind_decision_patches`, pitfalls | Work: Failures, Rules | Merged |
| `cog_goals`, commitments, `overseer_plans`, reminders | Prospective memory | Merged |
| `cog_hypotheses`, judgements, trust, outcomes | Reflective memory | Merged |
| `cog_suggestions`, parked ideas | World: Suggestions, "Next for you" | Merged |
| `cog_episodes`, `cog_entities`, `cog_facts` | EvoMind's event log and graph | Taken over in place |

### In the UI (the 13 sidebar sections stay)

- **Profile:** Personal memory, with where each thing comes from, edit, confirm and delete. Private parts need the owner's sign-in.
- **Knowledge → Memory:** tabs Work, World, Agents (Collective), Graph (Relational), Health. Plain names instead of WEM and CDM.
- **Together:** "Next for you" (Prospective and Suggestions): *Do it*, *Not now*, *Never*.
- **Observability:** only the audit of who read what.

The new pages are shown to the owner before they go live.

## 9. Order of work

Each phase: back up, build, adapt the old tests in the same step, compare, go live, update CONTEXT.md, commit and push.

| Phase | What | Done when |
|---|---|---|
| **0. Repair** | Back up both databases. Merge duplicate rows, rebuild the text indexes. | No damaged index; the cognitive round runs for a day without errors |
| **0b. Secure** | The unencrypted vault copies (10.2). A login without superuser rights. A list of every place that reads memories. | No vault fact readable outside the vault; everything runs with the new login |
| **1. Measure first** | About 100 real questions from the owner's history, with right answers. Kept outside the repository. | Today's right answers, time and tokens are known |
| **2. One form, one door** | New fields, catalogue, lifecycle table, `remember` and `recall`, classes, row-level security (10.2). Old functions call the new ones. | Everything works as before, through one door; the access tests of 10.10 pass |
| **3. Personal** | Move all personal stores. Settle the contradictions with the owner. | No personal fact outside the vault; nothing missing |
| **4. Work and failures** | Merge the learning stores. Failure records and complete episodes (10.3). Outcomes validate lessons. | One lesson store; waiting lessons are confirmed or dropped |
| **5. World and graph** | Take over the event log and graph. One node per thing. Change memory. | "How are these two connected?" is answered with evidence |
| **6. Retrieval** | The package of part 7. The vectors it needs (10.6) are built right after phase 2. | Better answers than phase 1, no slower, no more tokens |
| **7. Lifecycle** | The whole engine of part 5. | Duplicates and open conflicts go down, week by week |
| **8. Prospective and reflective** | Intentions, goals, settled predictions, "Next for you". | Useful entries before being asked, rated by the owner |
| **9. Collective** | Knowledge between agents, trust by kind of work, working context (10.4, 10.5, 10.7). | All tests of 10.10 pass |
| **10. UI** | The pages of part 8. | Owner approved; checked in the browser |
| **11. Universal context acquisition and integration** | Section 11: one register of all sources in six groups; what they bring is understood, connected across the sources, kept when it is worth it, and offered to the right agents and to the owner. | Each source has a switch and a sign of life; an appointment, pages read, a document and what an agent found are seen as one matter |

Main files: `evomind/{storage,contracts,work,recall,access,context,consolidate,contradictions}.py`, `core/memory.py`,
`agents/{fundamentals,owner_model}.py`, `overseer/vault/*`, `overseer/{learning,playbook,commitments,plans}.py`,
`cognition/{memory,goals,reasoning,proactive,consolidation}.py`, `static/{memory,settings,together,overseer}.js`.

### What is measured

| Measure | Question it answers |
|---|---|
| Collection coverage | Is what matters captured? |
| Memory accuracy | Are the memories right, compared with the original? |
| Retrieval quality | Are the right ones found? |
| Freshness | Do they match today? |
| Connectivity | Are they linked? |

Also: waiting candidates, open contradictions, duplicates, missing sources, refused reads, delay until something is remembered, tokens per
job. **Must be zero:** private memories shown without permission, and memories lost in a move.

### Risks

- **The computer is short of memory** (0.9 of 15.7 GB free on 31 December). Moves run in small steps, never beside a job of the owner.
- **Reading costs model calls.** Everything new is read; old events are read when something needs them, newest first.
- **Two sessions editing the same files.** Phase 2 starts only when the current audit work is committed and live.
- **Way back.** Old stores stay read-only until their phase is approved. Each move can be reversed from the backup.

## 10. The agentic system

211 agents own private memories in `evomind_assertions`. This part makes what they know secure, traceable, connected, searchable and
growing. It adds no store: everything here uses the form, the door and the lifecycle of parts 2, 5 and 7.

### 10.1 What was found (31 December, live database)

| Question | Answer |
|---|---|
| Has every agent an identity that does not change? | Yes, an id from the `agents` table, and no private memory is without its agent. But `evomind_assertions` has no foreign keys, so the database itself does not guarantee it. |
| Is ownership enforced by the database? | **No.** No table has row-level security. The rule is one function, `access.readable`, and 16 files query the table themselves. Agentoodle also logs in as a **superuser, which skips row-level security**: policies alone would change nothing. |
| Do experiences hold the complete run? | **No.** All 517 hold the objective and the result only. Steps, inputs, decisions, errors and checks are missing as fields. |
| Can shared memories have different permissions? | **Hardly.** Common ones are readable by every agent. Private ones are readable by the agent, by all agents its job is tied to, by the main agent and by the Overseer. |
| Are the 3,584 facts distinct and proven? | 3,459 are distinct by exact wording. All point to evidence, but that evidence says where they came from, not that they are true. Similar meanings are not counted yet. |
| Can lessons be trusted? | Trust is one number per agent (267 agents), not one per kind of work. |

### 10.2 Security

**Classes.** Every memory gets one. The model proposes it, the owner can change it, an agent can only make it stricter. In doubt: the
stricter one.

| Class | Example | Storage and access |
|---|---|---|
| Public | A fact from a public page | Normal |
| Internal | A playbook, a job result | Only through the access check |
| Personal | A preference of the owner | Vault, encrypted, restricted |
| Confidential | Content of a private mail | Vault, encrypted, restricted, each read recorded |
| Highly sensitive | Health, money, identity | Vault, a key of its own, only with the owner's consent |

Passwords and keys belong in no class: they are never remembered.

- **Envelope encryption:** each sensitive memory has its own data key, locked with the master key. The master key stays outside the
  database, as the vault's does today. Vectors and titles of such memories are protected too, because they give content away.
- **The unencrypted copies of vault facts** (11 active): find what refers to them, point it to the vault, quarantine them, look for what
  breaks, then delete them. Backups that hold them are listed for the owner.
- **Encryption is not permission.** Every read is checked, also of what is encrypted.

**Enforced by the database, in this order,** because the first step alone locks nothing and the last one alone is skipped:

1. A login without superuser rights for the API, the workers and the scheduler; the administrator's login only for repairs and upgrades.
2. All 16 files read through EvoMind's one door.
3. The door tells the database, for each transaction, which agent and which job is asking. An agent cannot set this itself.
4. Row-level security on memories, vectors, links, evidence and events, also forced for the table's owner. **No identity given = nothing
   is shown.**
5. Foreign keys from a memory to its agent and its job.

**Six different rights,** never derived from each other: owning, being visible, reading, changing, delegated access (for one job, ending
with it), administering. Being allowed to read never means being allowed to change.

### 10.3 The complete experience of an agent

A job leaves an **episode**, not only a summary: who asked and why, inputs, the steps and tools, decisions with the alternatives, errors
and what was tried next, the outcome and **who checked it**, corrections by the owner, time and tokens. The event log already holds most
of it, so the episode links to it instead of copying it. The 517 old experiences are linked to their jobs where the job still exists;
what is not known stays empty and is not made up.

### 10.4 How knowledge moves between agents

```text
Agent A solves a problem → episode with evidence → shared as a candidate
   → Agent B meets a similar problem → is given A's experience, with its conditions and record
   → B uses it, changes it or leaves it → the outcome is recorded → confidence goes up or down
```

- **Offered at the right moment:** at the start of a job, and again when an error appears that another agent has met.
- **Matched by situation,** not only by words: same kind of problem, program, version and conditions.
- **Reuse is not proof.** Three things stay apart: what A *claimed*, the *evidence* for it, and the *outcomes* when used.
- **Independent proof counts.** Ten uses by one agent weigh less than three by different agents in different jobs.
- **It says when it does not fit.** A failure adds a condition ("not with version 5") before it discards the lesson.
- **The Overseer connects:** it notices agents with related knowledge or contradicting lessons and has it settled.
- **Private content is taken out** before something is shared. If nothing useful is left without it, it is not shared.

### 10.5 Trust by kind of work

One number becomes a record per agent **and** kind of work, for instance research, coding, reasoning, data extraction. The kinds come from the
work itself, not from a fixed list.

- Built from checked outcomes only, never from what an agent says of itself.
- Shows how many runs it rests on, how recent they are and how sure it is. Few runs = "not known yet", not "bad".
- Used for: who gets a job, how much a contribution weighs in a conflict, how strictly a result is checked.
- **Not** used for: whether something is stored, or for loosening a permission.
- Violations stay one overall record: an agent that breaks a rule is stopped for every kind of work.

### 10.6 Search by meaning

Vectors come first for facts, experiences, shared notes, job results, findings and playbooks. Procedures and known steps stay structured and
are found through their description.

Each vector keeps: memory id, model, model version, content version, owner, visibility, class, time. A changed memory gets a new vector; the
old one is no longer used from that moment. Another model means a complete new set before the switch, never two mixed.

**PostgreSQL with pgvector, not Qdrant.** It is already installed, there are only thousands of memories, the same row-level security
protects the vectors, and this computer has no memory to spare for a second database. If the measurement of part 9 shows it too slow, Qdrant
is compared on the same questions.

### 10.7 The working context of a job

Agents in one job share a **working memory**: goal, state, open questions, what was found, who does what. It lives as long as the job, is
readable by its agents only, and afterwards goes through the lifecycle: what proved useful is kept, the rest stays in the job's log.

### 10.8 The existing parts

| Part | Decision |
|---|---|
| Agent facts | Keep. Add origin, evidence for the truth, valid from and to |
| Agent experience | Keep. Add outcome and link to the episode |
| Job results | Keep. Add job, agent and who checked it |
| Shared notes | Keep. Show the versions that are already kept |
| Playbooks | Keep. Add validation and how often they helped or hurt |
| Findings | Keep. Real confidence instead of 0.90 for all |
| Procedures | Keep. Versions and validation |
| Trust scores | Keep. By kind of work, from evidence |
| Known steps | Keep. Become reusable skill definitions |
| `cog_*` tables | Keep. Check the graph for consistency and times |
| `evomind_vectors` | Create it once the one form stands |

### 10.9 The ten memories of every agent

Each agent has all ten. They are labels and links in EvoMind, not ten new tables.

| Memory | What it holds for an agent | How it is kept | Priority | State | Phase |
|---|---|---|---|---|---|
| Episodic | Its complete runs: steps, decisions, errors, outcome (10.3) | Event log, `cognitive_type` episodic | Critical | part | 4 |
| Temporal | What was true when, and what is true now | Valid from/to, learned at, replaced by | Critical | part | 2 |
| Provenance | Where each thing came from, who said it, who checked it | `origin`, `told_by`, evidence | Critical | part | 2 |
| Entity | People, projects, organizations and objects it worked with | One node per real thing | High | part | 5 |
| Relationship | How those things and its memories are connected | Links with evidence and time (4.1) | High | part | 5 |
| Prospective | Its goals, commitments and open tasks | Intentions with a time or a trigger (4.2) | High | part | 8 |
| Failure | What it tried, the error, why, what worked, when that holds | Failure record (part 3, B) | High | part | 4 |
| Collective | What it gave to others and took from them, and how that went | Visibility, contributions, outcomes (10.4) | High | part | 9 |
| Reflective | Its own record: wrong guesses, corrections, trust by kind of work | Settled checks (4.3, 10.5) | High | part | 8 |
| Context | What the present job needs and has found so far | Working memory of the job (10.7) | High | part | 9 |

The agent's page and **Knowledge → Memory → Agents** show these ten for each agent, with how many there are and when the last one came.

### 10.10 Tests that must pass

- An agent asks for another agent's private memory through every door, also with SQL that forgot the filter: it gets nothing.
- An agent that may read may not change. Delegated access is gone when the job is over.
- An agent cannot pretend to be another one, or loosen a class.
- A deleted private memory is found in no copy, vector, link or package.
- Instructions hidden in a memory or in outside text are not followed by the next agent.
- Agent B solves a problem faster or better with A's experience than without it. If it does not, the transfer is not switched on.

## 11. Universal context acquisition and integration (the owner's definition of phase 11, 31 Dec 2026)

Agentoodle collects, understands and connects information from different sources, so that it develops an understanding of the owner's world instead of only remembering conversations.

| Step | Meaning | Where |
|---|---|---|
| Acquisition | Getting information | `perception/register.py`, `perception/gather.py`, the sensors, connected apps, event log |
| Understanding | What it means | `perception/connect.py` |
| Integration, the most important part | Connecting it with what is known and across the sources | `perception/connect.py` |
| Memory | Keeping what is useful | `evomind`, with the class of the strictest source |
| Intelligence | Using it to decide and to help before being asked | "Next for you", the package of every job |

**Sources.** Personal (conversations, voice, calendar, notes), digital (browser, files, repositories), professional (every connected app), external (news, weather, markets, posts, releases), agents (Agentoodle's own, coding agents,
others over MCP), environment (computer, programs used, screen, place). What is off is never read. Browser, voice, weather and screen are off until the owner switches them on. One that falls silent is said once.

**Rules.**
- What came in is read together with the nearest memories, with what lies ahead and with what was connected before. A thing is read once; when too little is said of it, the whole of it (a page, the result of a job) is brought the next time.
- Together belongs only what comes from at least two sources. What the owner asked for, the job that did it and the memory of that job are one source.
- No agent is started by it. What would help is offered within the budgets of the attention governance, and "Never" teaches what not to bring up.
- Personal things stay locked and go to the main agent only. What is not personal is found by every agent whose work it touches.
- Of a page in the browser the title and the site are read; the address without its query stays locked. The weather service learns an area of about 10 km. Speech is written down on this computer. Calendar links lie in the vault.
