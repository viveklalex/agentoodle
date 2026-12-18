"""N. Knowledge management and O. Business productivity."""

SKILLS = []


def _add(domain, folder, name, title, d, trig, use, steps, verify, **kw):
    SKILLS.append({"domain": domain, "folder": folder, "name": name, "title": title, "d": d, "trig": trig, "use": [use],
                   "not_": kw.pop("not_", ["A quick answer is enough — don't build structure nobody asked for."]),
                   "steps": steps, "verify": [verify], **kw})


K = ("knowledge", "knowledge")
KT = ["knowledge_query", "knowledge_catalog", "work_memory_search", "work_memory_record"]
for name, title, d, trig, use, steps, verify in [
    ("knowledge-ingestion", "Ingesting knowledge", "Bring files and information into the searchable knowledge base.", ["ingest", "add to knowledge", "index documents"],
     "New documents should become searchable.", ["Check type and size; extract text.", "Add with title, source, date, tags.", "Test a search for it."], "A search finds the new item."),
    ("knowledge-extraction", "Extracting knowledge", "Pull entities, facts and relations out of documents.", ["extract facts", "entities", "key points"],
     "Turning documents into facts.", ["Read; extract facts with location (page/section).", "Deduplicate against existing knowledge."], "Facts cite location."),
    ("document-classification", "Classifying documents", "Sort documents into categories with a clear scheme.", ["classify", "categorize documents", "sort documents"],
     "Many documents need categories.", ["Agree the scheme.", "Classify with confidence; list low-confidence ones for review."], "Low-confidence items are flagged."),
    ("semantic-search", "Searching by meaning", "Find information by meaning, not exact words.", ["search knowledge", "find related", "similar"],
     "Finding relevant knowledge.", ["Query with the intent and synonyms.", "Read top results; cite them."], "Answers cite retrieved items."),
    ("information-linking", "Linking information", "Connect related notes, documents and facts.", ["link", "related notes", "connect"],
     "Building connections across knowledge.", ["Find related items; add links with reason."], "Links have reasons."),
    ("knowledge-summarization", "Summarising knowledge", "Summarise a body of knowledge at the right level.", ["summarize", "overview", "brief"],
     "A topic needs an overview.", ["Gather; group; summarise with citations; note gaps."], "Summary cites items."),
    ("knowledge-versioning", "Versioning knowledge", "Track how facts and documents change over time.", ["version", "changes", "what changed"],
     "Facts or documents change.", ["Keep old versions; record what changed and when."], "Old and new versions both retrievable."),
    ("knowledge-gap-detection", "Finding knowledge gaps", "Identify missing information for a goal.", ["gaps", "what's missing", "unknown"],
     "Before relying on knowledge for a decision.", ["List questions the goal needs answered; mark answered/unanswered."], "Each gap is a specific question."),
    ("knowledge-maintenance", "Maintaining knowledge", "Update or retire stale information.", ["stale", "update knowledge", "outdated"],
     "Periodic upkeep.", ["Find old/conflicting items; re-verify or mark outdated."], "Updated items carry new dates."),
]:
    _add(*K, name, title, d, trig, use, steps, verify, tools=KT)

B = ("business", "business")
for name, title, d, trig, use, steps, verify, extra in [
    ("project-management", "Project management", "Plan and track projects: scope, milestones, owners, risks.", ["project", "milestone", "timeline", "gantt"],
     "Running a project.", ["Scope and milestones.", "Tasks with owners/dates.", "Weekly status: done, next, risks."], "Every milestone has an owner and date.", {}),
    ("task-management", "Task management", "Capture, organise and complete tasks.", ["todo", "task list", "tasks"], "Managing to-dos.",
     ["Capture tasks with due dates.", "Prioritise; remind; mark done."], "Task list reflects current state.", {"tools": ["reminder", "app_record_upsert", "app_record_list"]}),
    ("workflow-automation", "Workflow automation", "Automate repeatable business processes with triggers, steps and checks.", ["automate", "workflow", "every time"],
     "A process repeats.", ["Map the manual steps.", "Automate with schedules/agents; add verification and failure alerts.", "Approval before enabling."],
     "A dry run produced the right output.", {"approve": ["enabling automations"], "adapted_from": "agentic-awesome-skills/workflow-automation"}),
    ("crm-management", "CRM", "Manage customer records and interactions in the connected CRM.", ["crm", "customer", "lead", "deal"], "Customer data tasks.",
     ["Read records; update with approval; log interactions."], "CRM shows the update.", {"approve": ["bulk updates", "deleting records"]}),
    ("sales-intelligence", "Sales intelligence", "Research public information about prospects (companies) for sales.", ["prospect", "sales lead", "sales pipeline", "account research"],
     "Preparing for sales conversations.", ["Company facts, news, needs from public sources.", "Talking points."], "Facts cited.", {"tools": ["web_search", "web_fetch"]}),
    ("marketing-automation", "Marketing workflows", "Plan and draft campaigns; publishing needs approval.", ["marketing", "campaign", "newsletter"],
     "Marketing work.", ["Audience, message, channel, schedule.", "Draft content; publish only with approval."], "Drafts ready; nothing published without approval.",
     {"approve": ["publishing or sending campaigns"]}),
    ("content-management", "Content management", "Organise, version and publish content.", ["content", "cms", "blog post"], "Managing content.",
     ["Inventory content; drafts with status; publish with approval."], "Status list is accurate.", {"approve": ["publishing"]}),
    ("report-generation", "Business reports", "Produce clear reports with data, charts and conclusions.", ["report", "weekly report", "summary report"],
     "A report is needed.", ["Gather data with sources.", "Analyse; chart; conclusions and recommendations.", "Save with document_write."],
     "Numbers trace to data.", {"tools": ["document_write", "mcp__python__run_python"]}),
    ("business-analysis", "Business analysis", "Analyse operations: KPIs, processes, root causes.", ["kpi", "business analysis", "metrics"], "Understanding performance.",
     ["Define KPIs; compute; compare periods; find drivers."], "KPIs computed from data.", {"tools": ["mcp__python__run_python"], "adapted_from": "agentic-awesome-skills/business-analyst"}),
    ("process-optimization", "Process optimisation", "Find waste and bottlenecks and propose improvements.", ["optimize process", "bottleneck", "efficiency"],
     "Improving a workflow.", ["Map the process with times.", "Find bottlenecks; propose changes with expected gains."], "Gains are estimated from measured times.", {}),
]:
    _add(*B, name, title, d, trig, use, steps, verify, **extra)
