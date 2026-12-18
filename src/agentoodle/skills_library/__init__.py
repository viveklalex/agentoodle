"""Agentoodle's default skill library: every install ships with it.

Each skill is a SKILL.md file under library/<area>/<skill>/ with front matter (name, version, domain, description,
capabilities, preferred/fallback tools, approval rules, trigger words) and the sections every skill must have:
When to use · When not to use · Tools and dependencies · Steps · Examples · Failure scenarios and recovery ·
Verification · Permissions and approvals.

specs/*.py hold the skills as data (written for Agentoodle's real tools and rules); build.py renders them to SKILL.md;
load.py reads the SKILL.md files into the skills table on start (new or newer versions only, so the owner's own edits
to custom skills are never overwritten); select.py picks the few skills relevant to an agent's task.
"""
