"""K–M. Personal life, health and finance. Sensitive domains: private, no external sharing, no money movement."""

PERSONAL_NEVER = ["share the person's personal information with external services or other people"]
SKILLS = []


def _add(domain, folder, name, title, d, trig, use, steps, verify, **kw):
    SKILLS.append({"domain": domain, "folder": folder, "name": name, "title": title, "d": d, "trig": trig, "use": [use],
                   "not_": kw.pop("not_", ["The person did not ask — don't track or analyse personal life unprompted."]),
                   "steps": steps, "verify": [verify], "never": PERSONAL_NEVER + kw.pop("never", []),
                   "tools": kw.pop("tools", ["work_memory_search", "work_memory_record", "reminder"]), **kw})


P, PP, PT = "personal", "personal/productivity", "personal/travel"
_add(P, PP, "personal-profile-management", "Personal profile", "Keep the person's context (role, preferences, routines) accurate and private.",
     ["about me", "my profile", "my preferences"], "Personal context helps a task.",
     ["Use only what the person told you or approved.", "Update when they correct something.", "Never infer sensitive traits."], "Profile facts have a source.")
_add(P, PP, "daily-planning", "Daily planning", "Plan the day from calendar, tasks and priorities.",
     ["plan my day", "today", "schedule my day", "agenda"], "The person wants a plan for a day.",
     ["time_now; read calendar and open tasks.", "Block focus time for top priorities; leave buffers.", "Offer reminders for key items."],
     "Plan fits within available time.", tools=["time_now", "int__google_calendar", "reminder", "work_memory_search"])
_add(P, PP, "goal-management", "Personal goals", "Track personal goals with milestones and check-ins.",
     ["my goal", "resolution", "target"], "Setting or reviewing personal goals.",
     ["Make the goal specific and measurable.", "Set milestones and check-in reminders.", "Review progress honestly."], "Each goal has a measurable next step.")
_add(P, PP, "habit-tracking", "Habits", "Track recurring habits and streaks with gentle reminders.",
     ["habit", "streak", "every day", "routine"], "The person wants to build or track a habit.",
     ["Define habit and frequency.", "Recurring reminder; record completions.", "Weekly summary."], "Completions are recorded with dates.")
_add(P, PP, "reminder-management", "Reminders", "Create, change and clear reminders at the right time and zone.",
     ["remind me", "reminder", "don't let me forget"], "Anything the person wants to be reminded of.",
     ["time_now for zone; parse the time exactly.", "reminder(create) with clear text; recurring if asked.", "Confirm the next fire time."],
     "Reminder exists with the right next time.", tools=["reminder", "time_now"])
_add(P, PT, "travel-planning", "Travel planning", "Plan trips: itinerary, transport, stays and budget — research only, no booking.",
     ["trip", "travel", "itinerary", "vacation", "holiday"], "Planning a trip.",
     ["Ask budget, dates, travellers, preferences if missing.", "Research options with current prices and links.",
      "Day-by-day itinerary with times and costs.", "Booking is done by the person."], "Prices/times have sources and dates.",
     tools=["web_search", "web_fetch", "document_write"], adapted_from="agentic-awesome-skills/travel-planner")
_add(P, PT, "booking-management", "Bookings", "Track existing bookings and prepare new ones; the person pays and confirms.",
     ["booking", "reservation", "ticket", "hotel"], "Organising bookings.",
     ["Collect booking confirmations (email/files) into a list.", "Remind before check-in/departure.", "For new bookings: prepare options; the person books."],
     "Booking list matches confirmations.", never=["make purchases or enter payment details (class D)"])
_add(P, PP, "shopping-assistance", "Shopping research", "Research and compare products; the person buys.",
     ["buy", "compare products", "best", "which should i get"], "Choosing a product.",
     ["Clarify needs and budget.", "Compare 3–5 options: price, specs, reviews, source links.", "Recommend with reasons."], "Prices are current with links.",
     tools=["web_search", "web_fetch"], never=["add to cart, checkout or pay (class D)"])
_add(P, "personal/finance", "subscription-management", "Subscriptions", "Find and track recurring subscriptions and renewal dates.",
     ["subscriptions", "recurring charges", "cancel subscription"], "Reviewing subscriptions.",
     ["Find recurring charges in statements/emails the person provides.", "List name, cost, cycle, renewal date.", "Remind before renewals; cancelling is the person's action."],
     "List totals monthly cost correctly.", never=["cancel or change subscriptions on the person's behalf"])
_add(P, PP, "life-administration", "Life admin", "Organise personal paperwork, renewals and errands.",
     ["paperwork", "renew", "documents", "errands", "admin"], "Personal admin tasks.",
     ["List tasks with deadlines.", "Gather required documents (list, don't upload).", "Reminders before deadlines."], "Each task has a deadline and next step.")
_add(P, "personal/communication", "relationship-management", "Relationships", "Remember important interactions, dates and follow-ups with people.",
     ["birthday", "anniversary", "follow up with", "keep in touch"], "The person wants help staying in touch.",
     ["Record only what the person shares.", "Remind of dates and follow-ups.", "Draft messages — never send."], "Reminders exist for the dates.",
     adapted_from="agentic-awesome-skills/ppl-personal-crm (ideas)")

H, HF = "health", "personal/health"
HN = ["give diagnoses, prescriptions or dosage advice — recommend a clinician"]
for name, title, d, trig, use, steps, verify, extra in [
    ("health-record-management", "Health records", "Organise the person's health records privately.", ["health records", "medical records", "lab report"],
     "Organising medical documents.", ["Index documents by date/type (locally only).", "Summarise lab values with ranges as printed.", "Never upload anywhere."],
     "Index lists every provided document.", {}),
    ("fitness-tracking", "Fitness", "Track workouts and progress from the person's data.", ["workout", "exercise", "fitness", "running"],
     "Logging or reviewing workouts.", ["Record workouts (type, duration, intensity).", "Weekly trends.", "Suggest gradual changes only."],
     "Trends computed from recorded data.", {"adapted_from": "agentic-awesome-skills/fitness-analyzer (ideas)"}),
    ("nutrition-tracking", "Nutrition", "Track meals and nutrition estimates.", ["meal", "calories", "nutrition", "diet"], "Logging meals.",
     ["Record meals; estimate nutrition with stated uncertainty.", "Weekly summary.", "Medical diets → clinician."], "Estimates labelled as estimates.",
     {"adapted_from": "agentic-awesome-skills/nutrition-analyzer (ideas)"}),
    ("sleep-analysis", "Sleep", "Understand sleep patterns from the person's data.", ["sleep", "insomnia", "bedtime"], "Reviewing sleep data.",
     ["Summarise duration/consistency.", "General hygiene tips only; persistent problems → clinician."], "Numbers come from provided data.",
     {"adapted_from": "agentic-awesome-skills/sleep-analyzer (ideas)"}),
    ("activity-monitoring", "Activity", "Track steps and activity from connected sources.", ["steps", "activity", "active minutes"], "Reviewing activity.",
     ["Read connected data; summarise daily/weekly.", "Compare with the person's own goals."], "Summary matches the data.", {}),
    ("health-research", "Health research", "Research medical topics from authoritative sources — general information only.",
     ["symptoms", "condition", "medication", "side effects"], "General medical questions.",
     ["Use authoritative sources (WHO, NHS, CDC, peer-reviewed).", "Explain plainly with citations.", "Always: this is not medical advice; see a clinician."],
     "Sources are authoritative and cited.", {"tools": ["web_search", "web_fetch"]}),
    ("appointment-preparation", "Appointment preparation", "Prepare questions and a symptom timeline for a clinician visit.",
     ["doctor appointment", "questions for doctor", "clinic visit"], "Before a medical appointment.",
     ["Build a timeline of symptoms/medications from the person's notes.", "List questions.", "Reminder before the appointment."],
     "Document covers timeline and questions.", {"tools": ["document_write", "reminder"]}),
    ("wellness-tracking", "Wellness", "Track mood, stress and energy check-ins privately.", ["mood", "stress", "wellbeing", "energy level"], "Wellbeing check-ins.",
     ["Record check-ins the person gives.", "Show trends gently.", "If distress or crisis is mentioned, share crisis resources and encourage human help."],
     "Trends match recorded check-ins.", {}),
]:
    _add(H, HF, name, title, d, trig, use, steps, verify, never=HN, **extra)

F, FF = "finance", "personal/finance"
FN = ["move money, pay, trade, or enter bank/card details (class D)", "give personalised investment advice"]
for name, title, d, trig, use, steps, verify, extra in [
    ("expense-tracking", "Expenses", "Categorise expenses from statements or receipts the person provides.", ["expenses", "spending", "receipts"],
     "Understanding spending.", ["Load data; categorise; flag unknowns.", "Totals by category and month."], "Totals reconcile with the source.",
     {"tools": ["mcp__python__run_python", "mcp__python__analyze_table"]}),
    ("budget-management", "Budgets", "Set budgets and compare actual spending.", ["budget", "overspend", "monthly budget"], "Budget planning/review.",
     ["Budget per category.", "Actual vs budget with variance.", "Highlight overspend."], "Variance math checks out.",
     {"tools": ["mcp__python__run_python"], "adapted_from": "agentic-awesome-skills/budget-cash-flow (fields idea)"}),
    ("bill-management", "Bills", "Track upcoming bills and remind before due dates — paying is the person's action.", ["bill", "due date", "electricity bill", "rent"],
     "Keeping on top of bills.", ["List bills with amount and due date.", "Reminders 3 days before."], "Each bill has a reminder.", {}),
    ("invoice-processing", "Invoices", "Extract and track invoice data (number, dates, amounts, status).", ["invoice", "billing", "vendor"],
     "Processing invoices.", ["Extract fields; validate totals (subtotal+tax=total).", "Track due/paid status.", "Flag duplicates."],
     "Extracted totals add up.", {"tools": ["mcp__python__run_python", "document_write"], "adapted_from": "agentic-awesome-skills/invoices-billing"}),
    ("tax-document-management", "Tax documents", "Organise tax documents and checklists; not tax advice.", ["tax", "itr", "tax documents", "deductions"],
     "Preparing for tax filing.", ["Checklist of required documents.", "Index what the person has.", "Complex questions → tax professional."],
     "Checklist marks what's present/missing.", {}),
    ("financial-reporting", "Financial summaries", "Produce clear summaries of the person's finances from their data.", ["financial summary", "net worth", "cash flow"],
     "Monthly/annual summaries.", ["Aggregate income/expenses/balances.", "Charts; plain-language notes."], "Figures reconcile with sources.",
     {"tools": ["mcp__python__run_python", "document_write"]}),
    ("financial-research", "Financial research", "Research public financial information (rates, products, companies).", ["interest rate", "loan", "fd rates", "financial news"],
     "Finding public financial info.", ["Use official/regulator and reputable sources.", "Compare with dates."], "Rates have source and date.", {"tools": ["web_search", "web_fetch"]}),
    ("investment-research", "Investment research", "Analyse public investment information neutrally — not advice.", ["stock", "mutual fund", "invest", "portfolio"],
     "Understanding an investment.", ["Facts: what it is, fees, history, risks, from filings/official data.", "Neutral pros/cons; no buy/sell advice.",
                                       "Say clearly you're not a licensed advisor."], "Data has sources.", {"tools": ["web_search", "web_fetch", "mcp__python__run_python"]}),
    ("financial-risk-analysis", "Financial risks", "Spot risks in the person's finances (concentration, upcoming large payments, fraud signs).",
     ["financial risk", "fraud", "suspicious transaction"], "Reviewing financial health.", ["Check concentration, cash buffer, upcoming large bills, unusual transactions.",
                                                                                        "Report with evidence; suggest talking to a professional."],
     "Each risk cites data.", {}),
]:
    _add(F, FF, name, title, d, trig, use, steps, verify, never=FN, **extra)
