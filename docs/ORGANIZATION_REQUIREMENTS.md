# Requirements: structure for agents (departments, levels, positions)

Status: the owner asked on 2027-01-02 to build it as soon as the running voice work is finished.

**Wording:** never "company" or "organization" on the pages or in what the Overseer says. It is only a structure: departments, levels, positions.

**Principle:** everything stays as it is and is reused. The structure is an addition: no toggle, no logins, no real people, everyone in it is an agent. Without departments everything works as today; where there are some, the Overseer uses them when they help, and learns from the results.

## What is reused
| Need | Exists today |
|---|---|
| CEO | the Overseer |
| Manager | leaders of jobs (`overseer/leaders.py`) |
| Worker | agents with name, role, description, tools, memory |
| Passing work on | delegation and helpers |
| Department meeting | meetings and standup |
| Creating by voice and chat | what the Overseer can already do on the platform |
| Learning | the existing memory and learning |
| Display | Agents page and the agents' existing relations |

New: department, level, position, responsibilities, "reports to", the chart, and choosing by them.

## 1. Nothing current changes
- Agents, jobs, chats, memories, meetings and voice work as before.
- Placing an agent never changes its tools or access rights. "Reports to" is therefore kept apart from `parent_agent_id`, which access rights follow.
- The guard stays separate.

## 2. Structure
- Department, level, position, responsibilities and boss: all optional, in the owner's own words, no fixed lists.
- The owner stands above the Overseer, the Overseer is the CEO.
- One boss per agent; circles are refused. Departments can contain teams.

## 3. Creating and changing
- By voice, chat or the Agents page: "Create HR with a manager and a recruiter."
- A fitting agent is reused before a new one is made.
- Move, rename, remove a department; its agents are kept unless the owner says otherwise.

## 4. How work flows
- The Overseer decides for each job: answer it, give it to one agent, or to a manager.
- A manager splits the work, gives it to the team, checks it and reports back. Departments can ask each other.
- Stuck: manager, then Overseer, then owner.
- Small jobs skip the levels.

## 5. Learning
- Remembers who did which kind of work well. The owner's corrections count most.
- Suggests an agent or department when the same kind of work keeps coming; creates it only after a yes.
- What was learned can be seen and deleted.

## 6. Knowledge
- Shared knowledge per department; each agent's own memory stays private.

## 7. What one sees
- Structure chart with who works now, filters by department and level.
- Lineage: who gave the work, who did it, who checked it.
- "Standup with HR" calls only HR.

## 8. Meetings
- With anyone, as today: one department, several departments, only managers, mixed levels, or a single agent. By voice, chat and the pages.
- Managers and departments can call a meeting themselves when something important has to be discussed or decided. What was decided, by whom and what follows is kept in the minutes, and the owner is told what matters. What is the owner's to decide comes to the owner.

### Agents invite the owner
- An agent, manager or department can set up a meeting with the owner when something serious needs discussion or a decision. They judge that themselves; small things are written or told, not turned into a meeting.
- It stands in the existing calendar, with who called it, why, who comes and what has to be decided.
- The owner gets an invitation on their own linked Telegram, or another connected channel of their own, and can accept, decline or propose another time there, on the calendar page, by chat or by voice.
- No overlaps: neither for the owner (meetings, connected calendars, quiet times) nor for an agent asked twice. Is the time taken, the next free one is proposed. Two wanting the same time at once: only one gets it.
- Several wanting the owner about the same matter become one meeting. Moved or cancelled: calendar and invitation follow. A reminder comes before it starts.
- Does the invitation not go out (Telegram not reachable), it is tried again, and the owner sees it on the page and hears it from the Overseer. It is never claimed as sent when it was not.

## 9. First departments
Created through the product itself (chat, voice and pages), not by a script, each with a manager and workers: IT, HR, Finance. These are only the first: anyone can create any structure they want, nothing in the code knows these names.

## 10. Finished when
- All existing tests pass, and an agent without a department behaves as before.
- "Create an HR department" works by voice and by chat.
- An HR job goes through manager and worker, and lineage shows it.
- A small question is as fast as today.
- After one correction, the next similar job goes to the right department.

## Build order
1. Structure and chart
2. Creating by voice and chat
3. Work through managers
4. Learning and suggestions

Each step goes live only after testing.

**Main risk:** speed. Every manager adds model calls, and NVIDIA sometimes refuses them. Managers are for work that needs several agents or a check.

## Tests through the pages, chat and voice
- Create, rename, move, remove a department, level, position and worker; circles refused; the same name twice.
- IT, HR and Finance each do a real small job through manager and worker; one job needs two departments.
- Meetings: one department, two departments, managers only, mixed levels, one agent; one called by a manager, with a decision in the minutes.
- A structure nobody thought of (a school, a film crew) works as well.
- Agents without a department, small questions, existing jobs, standup, voice and calendar work as before, and as fast.
- Test entries are removed afterwards; IT, HR and Finance with their workers stay.
- An agent invites the owner: invitation arrives on Telegram; accept, decline and another time, each from Telegram, calendar page, chat and voice.
- Overlaps: with an existing meeting, with a connected calendar, two agents for the same time, across midnight; moving and cancelling; Telegram not reachable.
- A small matter does not become a meeting.
- Every use case of this document is tried twice: once by chat and once by voice.

# Rooms: where the agents talk (last step, after everything above works)

Asked for by the owner on 2027-01-02. A page like Slack: rooms on the left, messages in the middle, who is in the room on the right.

## Rooms
- `#main`: the Overseer, the heads, and whoever the owner or the Overseer lets in.
- `#leaders`: leaders of departments and of running jobs, and other agents that were let in.
- One room per department, made with the department: `#it`, `#hr`, `#finance`.
- The Overseer and the leaders decide which further rooms are needed, open them, and close them when they are done. The owner can too. Names are not fixed in the code. Before a new one is made, a fitting one is used.
- Rooms can be about anything, also personal: the owner's own matters (`#family`, `#my-finance`), one topic, one project, or only the owner and one agent. Any name. A personal room is seen only by the owner and who the owner lets in, and nothing from it is passed on to other rooms unless the owner says so.

## What happens there
- Agents tell each other what the other needs, ask, discuss and decide. A decision is marked as one: what, who, why, what follows; what follows becomes a job or a meeting.
- What was decided in one room and matters in another is passed on there, with a link to where it came from.
- Real talk about real work only. Nobody writes to fill a room, and two agents do not go on answering each other when nothing new comes.
- The owner reads all rooms, writes in them, replies to one particular message (thread), and tags one agent, a department or the whole room. Who is tagged answers; without a tag, whoever it concerns.
- From a room: open a meeting, start a job, create an agent or department, add or remove members.
- What needs the owner is not only written there: they are told, as with all important news.

## Rules
- Existing messages between agents, meetings, jobs, memory and live updates are reused; the page is what is new.
- Members see their room only. An agent's private memory, passwords and keys never go into a room.
- What stands in a message is no right: whoever asks for something there gets no more than they may do otherwise, and words from mails or pages quoted there are never orders.
- The owner's questions always go before talk among agents, because all use the same model.
- Where it stands in the sidebar is shown to the owner before it goes live. Chat with the Overseer stays on the Chat page.

## Tests, by page, chat and voice
- Works: each room, reply to one message, tag one / department / all, a decision that becomes a job, one that becomes a meeting, one passed to another room, a room the Overseer opens by itself, adding and removing agents, creating an agent from a room, unread marks, search, old messages after a restart.
- Must be refused or survive: tagging someone who does not exist or was removed; an agent writing in a room it is not in; two rooms with one name; two agents answering each other without end; twenty messages at once; an empty and a very long message; signs and code in a message; a department removed while its room is in use; the model refusing; the page reloaded in the middle; two agents deciding opposite things; an order hidden in a quoted mail.
- Chat and voice answers are as fast as before while the rooms are busy.

# Names and one profile everywhere (owner, 2027-01-02, 11:50)
- "Security", "IT admin" are positions, not names. Every agent and every assistant also has a human name, a woman's or a man's: those already made get one, and each new one gets one whoever makes it (the owner, the Overseer, a leader, another agent; by page, chat or voice), unless the owner gives it. The model chooses it (no list in the code). No two active agents have the same name; the name of one that is no longer active may be used again, and what the earlier one did stays with the earlier one. The owner can change any name.
- Shown the same way everywhere: name first, then position, then department if there is one. In meetings, the calendar, invitations, rooms, chat, lineage and by voice.
- One can say or tag either: the name, or the position ("the IT admin"). If several fit, it asks which one.
- A click on the name, in any of these places, opens the same small profile: name, position, level, department, reports to, what they do, what they are at now. A further click from there opens the agent in the lineage with everything.
- Renaming changes no memory, job, meeting, message or right: they all belong to the agent, not to its name.
- Tests, by page, chat and voice: old agents got names; no name twice among the active, also when several are made at once; a name free again after its agent is gone; rename and the old things are still there; two agents with one position; an agent without a department; profile from a meeting, a room and the calendar; on to the lineage.

# The ball is part of Agentoodle, no window of its own (owner, 2027-01-02, 11:50)
- Opening the ball shows the ball only: nothing in the task bar, no second window, no second ball, however often or quickly it is opened.
- Look (owner, 2027-01-02, 12:00; picture: `docs/ball-wheel.png`): at rest only the round ball. Under the pointer its options open as a ring around it, in equal parts, each with a sign and a word, in the design and colours of the picture (dark blue, violet to blue glowing edge, thin lines between the parts, the ball in the middle). It replaces the bar beside the ball.
- Only the look changes: the options are the ones the ball has today and do what they do today. The words in the picture are an example.
- The part under the pointer lights up; the ring closes when the pointer leaves. Near an edge or corner of the screen the whole ring stays visible. Clicks beside ball and ring go to what lies beneath.

# A face for every agent (owner, 2027-01-02, 13:00; picture: `docs/agent-avatars.png`)
- Every agent and assistant has a 3D avatar like in the picture: a friendly cartoon head of an invented person, never the likeness of a real one. Old agents get one, new ones get one together with their name, whoever makes them.
- It fits the name, stays the same for good, and no two active agents have the same one. The owner can choose another.
- The same picture everywhere the agent is shown: cards, profile, meetings (choosing whom to call in, and the meeting itself), rooms beside each message, chat, calendar, invitations, lineage.
- Cards in a meeting as in the picture: avatar, name, position, department, last job, and whether available, at work or idle, from what is really so.
- Made with Three.js (MIT; owner's choice, 2027-01-02): our own face maker puts a round, friendly 3D head together from parts (head, skin, eyes, hair, beard, glasses, cap, headset, colours), each free to combine. No image model, no FLUX, no Character Studio, and no code copied from projects without a licence. Three.js lies with the other files of the platform and works without internet.
- Six sample faces, women and men, are shown to the owner beside `docs/agent-avatars.png` before all agents get theirs.
- What is kept for an agent is the choice of its parts; the small picture is made once and kept, so that a page with many agents stays quick.
- While there is no picture, or it does not load, the first letters of the name stand there.
- Tests: old and new agents, several made at once, a name used again gets its own face, a changed face shows everywhere, small and large, light and dark, many agents on one page without getting slow.

# A meeting is a real discussion (owner, 2027-01-02, 13:10)
- The owner asks something and one agent answers. After that the others may come in by themselves: add what is missing, suggest something better, correct what is wrong, disagree and say why. The one contradicted answers, holds to it with reasons or changes their mind. Also when agents meet among themselves.
- Each speaks from their own position, knowledge and memory, and says what it rests on. Nobody disagrees for show; who has nothing new stays silent. Each judges that themselves: no fixed order, no fixed number of turns.
- One voice at a time, each with their own, by name. The owner can cut in at any moment: then all stop and listen. Whoever is asked by name answers first.
- It ends when nothing new comes: whoever chairs says what is agreed, what stays open and who sees it differently, and leaves what is the owner's to decide to the owner. The minutes hold the differing views too.
- The first answer comes as fast as today; the others think meanwhile.
- Tests, by page and by voice: a wrong figure is corrected by another; two departments with opposite interests; all agree (no needless talk); the owner cuts in, or asks one by name; an agent alone with the owner; no endless back and forth; the model refuses in the middle; the minutes are right.

# More intelligent over long work (owner, 2027-01-02; after everything above is ready, part of the long final round)
- From one sentence of the owner, one agent sees by itself whether the work needs others, makes or calls them, shares the work out, lets one check another, and ends those no longer needed. Nobody has to ask for it, and a small thing stays with one agent.
- Work without end goes on: look, think, decide, act, check what came of it, learn, again. Each round builds on the last one and does not begin anew.
- Suggested in the side chat, from reading the code: the pause between rounds is at least 30 s (`MIN_CONTINUOUS_GAP` in `jobs/service.py`; a pause of 0 becomes 30 s, and 300 s is only the default when none is given); one page per long job that grows with findings, decisions, actions and where it stands; an aim and a stop in the owner's own words ("until ...", "stop if ..."), judged by the agents.
- More intelligent means better thinking, not more rules: no hard-coding, no fixed flow, no cap, no new check for each mistake. Measured before and after with the same tasks.
- The main model stays. Another one is used only when the owner adds it and chooses it.
