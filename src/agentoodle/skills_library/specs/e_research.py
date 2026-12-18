"""E. Research and intelligence."""
from agentoodle.skills_library.specs import WEB

DEFAULTS = {
    "domain": "research", "folder": "intelligence/research", "tools": WEB,
    "never": ["research private individuals (only public figures, companies and topics)",
              "present one unverified source as fact"],
    "verify": ["Every claim cites a source URL fetched in this job, with its date."],
}

R = WEB


def _r(name, title, d, trig, use, steps, **kw):
    return {"name": name, "title": title, "d": d, "trig": trig, "use": [use],
            "not_": kw.pop("not_", ["The answer is already in memory or the person's files — check there first."]),
            "steps": steps, **kw}


SKILLS = [
    _r("deep-research", "Deep research", "Multi-source investigation that plans, searches, reads and synthesises into a report.",
       ["deep research", "investigate", "comprehensive report", "in-depth"], "A question needs many sources and a written report.",
       ["Break the question into 3–7 sub-questions.", "For each: 2+ queries, fetch the best 3–5 sources, take notes with URL/date.",
        "Look for disagreements and resolve or report them.", "Write the report: summary, findings per sub-question, confidence, sources.",
        "Save with document_write; report the path."],
       tools=[*R, "document_write", "work_memory_record"], adapted_from="agentic-awesome-skills/deep-research (API-specific parts replaced)"),
    _r("source-verification", "Source verification", "Judge whether sources are authoritative, current and independent.",
       ["verify source", "is this reliable", "credible"], "A claim or source must be checked before use.",
       ["Identify the origin (primary/secondary), author, date.", "Check independence: are sources copying each other?",
        "Rate: high (official/primary), medium (reputable press), low (blogs/forums).", "Report the rating with reasons."]),
    _r("fact-checking", "Fact checking", "Check claims against independent sources and detect contradictions.",
       ["fact check", "is it true", "verify claim"], "A specific claim must be confirmed or refuted.",
       ["Restate the claim precisely (who, what, when, number).", "Find 2+ independent sources; prefer primary.",
        "Verdict: true / false / misleading / unverified, with evidence for each.", "Note what would change the verdict."],
       adapted_from="agentic-awesome-skills/fact-check-x-unified (workflow idea)"),
    _r("competitive-intelligence", "Competitive intelligence", "Research companies and competitors from public information.",
       ["competitor", "company research", "compare companies"], "Comparing companies, products or pricing.",
       ["Define the comparison criteria.", "Collect from official sites, filings, reputable press, reviews.",
        "Build a comparison table with source per cell.", "Summarise strengths, weaknesses, gaps."], tools=[*R, "document_write"]),
    _r("market-research", "Market research", "Size markets and find opportunities with cited data.",
       ["market size", "opportunity", "industry", "tam"], "Understanding a market or opportunity.",
       ["Define the market and geography.", "Find size/growth from 2+ sources; show the range, not one number.",
        "Segments, players, trends, risks.", "State assumptions clearly."], tools=[*R, "document_write", "mcp__python__run_python"]),
    _r("technical-research", "Technical research", "Research technologies via official docs, papers and repositories.",
       ["documentation", "paper", "library", "how does", "technology"], "Choosing or understanding a technology.",
       ["Prefer official docs, release notes, papers, the source repo.", "Check versions/dates — technical facts go stale fast.",
        "Summarise with examples and limits; cite versions."]),
    _r("news-monitoring", "News monitoring", "Track current events on public topics and summarise what changed.",
       ["news", "latest", "today", "headlines", "what happened"], "Current events on a topic.",
       ["Search with date terms; prefer reputable outlets.", "Group by story; give date, what happened, why it matters.",
        "Mark developing stories."], tools=[*R, "work_memory_record"]),
    _r("trend-detection", "Trend detection", "Spot emerging patterns in data, news or discussions over time.",
       ["trend", "emerging", "rising", "pattern over time"], "Finding what is growing or changing.",
       ["Collect data points over time (dated).", "Compare periods; compute change.", "Separate signal from one-off spikes; state confidence."],
       tools=[*R, "mcp__python__run_python"]),
    _r("entity-research", "Entity research (organisations, products, public figures)", "Build a profile of an organisation, product or public figure from public sources.",
       ["who is", "about company", "profile"], "A profile of a public entity is needed.",
       ["Confirm it is a public entity (company, product, public figure).", "Collect key facts: what, when, who, numbers, recent news.",
        "Cite each fact."], not_=["Private individuals — do not research them."]),
    _r("relationship-discovery", "Relationship discovery", "Find and explain connections between public entities and facts.",
       ["connection between", "related to", "link"], "Explaining how things are connected.",
       ["List entities; find documented links (ownership, partnerships, citations).", "Each link gets a source and a type.",
        "Draw no link without evidence."], tools=[*R, "knowledge_query"]),
    _r("research-synthesis", "Research synthesis", "Combine evidence from many sources into clear, weighted conclusions.",
       ["synthesize", "summarize findings", "conclusion"], "Turning collected notes into conclusions.",
       ["Group evidence by question.", "Weigh by source quality and agreement.", "State conclusions with confidence and the evidence behind each.",
        "List open questions."], tools=["document_write", "knowledge_query"]),
    _r("citation-management", "Citations and provenance", "Track every source and format citations consistently.",
       ["citation", "references", "bibliography", "sources"], "A report needs references.",
       ["Keep a source list: title, author, publisher, date, URL, accessed date.", "Number citations in the text; one list at the end.",
        "Use DOIs where they exist."], tools=["document_write"], adapted_from="agentic-awesome-skills/citation-management"),
]
