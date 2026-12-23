"""P. Social intelligence and Q. World intelligence (public information only)."""
from agentoodle.skills_library.specs import WEB

SKILLS = []
PUBLIC = ["profile or monitor private individuals", "post, comment or message on social platforms without approval"]


def _add(domain, folder, name, title, d, trig, use, steps, **kw):
    SKILLS.append({"domain": domain, "folder": folder, "name": name, "title": title, "d": d, "trig": trig, "use": [use],
                   "not_": kw.pop("not_", ["Private people or private groups — public information only."]),
                   "steps": steps, "verify": kw.pop("verify", ["Each claim cites a public source with date."]),
                   "tools": kw.pop("tools", WEB), "never": PUBLIC + kw.pop("never", []), **kw})


S = ("social", "intelligence/social-listening")
for name, title, d, trig, use, steps in [
    ("social-listening", "Social listening", "Monitor public conversations about a topic or brand.", ["social media", "what people say", "mentions"],
     "Understanding public conversation.", ["Search public posts/forums for the topic and period.", "Group themes; quote representative public posts with links."]),
    ("reddit-intelligence", "Reddit research", "Research public Reddit discussions for opinions and experiences.", ["reddit", "subreddit"],
     "Finding real-user experiences.", ["site:reddit.com searches; read top threads.", "Summarise consensus and disagreements with links."]),
    ("linkedin-intelligence", "Public professional information", "Research companies and public professional info (company pages, public posts).",
     ["linkedin", "company page", "hiring"], "Company or industry info from public professional sources.",
     ["Public company pages and posts only; no scraping behind login.", "Summarise with links."]),
    ("community-monitoring", "Community monitoring", "Monitor public communities (forums, Discord announcements, GitHub discussions).",
     ["community", "forum", "discussions"], "Tracking a community.", ["Define sources; periodic check; summarise new threads."]),
    ("sentiment-analysis", "Sentiment analysis", "Measure positive/negative sentiment in public text with evidence.", ["sentiment", "opinion", "positive or negative"],
     "Gauging opinion.", ["Collect a sample (state size).", "Classify; report shares with examples; state limits."]),
    ("reputation-monitoring", "Reputation monitoring", "Track public mentions and reviews of a brand or product.", ["reputation", "reviews", "brand"],
     "Watching a brand's reputation.", ["Collect reviews/mentions; trend over time; flag spikes."]),
    ("discussion-analysis", "Discussion analysis", "Extract insights, questions and pain points from public discussions.", ["pain points", "insights", "discussion"],
     "Learning from community discussions.", ["Read threads; list pain points/requests with counts and links."]),
    ("trend-monitoring", "Conversation trends", "Detect emerging topics in public conversations.", ["trending", "viral", "emerging topic"],
     "Spotting new conversations.", ["Compare topic volume across periods; report rising topics with examples."]),
    ("network-analysis", "Public network analysis", "Analyse public relationships between organisations/accounts.", ["network", "who follows", "connections"],
     "Mapping public relationships.", ["Collect documented public links; build a graph; describe clusters."]),
]:
    _add(*S, name, title, d, trig, use, steps)

W = ("world", "intelligence/world-monitoring")
for name, title, d, trig, use, steps in [
    ("global-news-intelligence", "Global news", "Monitor and summarise major world events.", ["world news", "global events", "headlines"], "Staying informed.",
     ["Reputable outlets; group by story; date each."]),
    ("geopolitical-analysis", "Geopolitics", "Explain geopolitical developments neutrally with sources.", ["geopolitics", "conflict", "election", "sanctions"],
     "Understanding international developments.", ["Facts with dates; multiple perspectives; avoid speculation."]),
    ("economic-monitoring", "Economic indicators", "Track inflation, rates, GDP, jobs, markets.", ["inflation", "gdp", "interest rates", "economy", "market"],
     "Economic questions.", ["Official sources (central banks, statistics offices).", "Latest value, previous, change, date."]),
    ("weather-intelligence", "Weather", "Current weather and forecasts for a place.", ["weather", "forecast", "rain", "temperature"], "Weather questions.",
     ["Get the location (ask if unknown; never guess from private data).", "Use a weather service (e.g. open-meteo via web (fetch)).", "Report with units and time."]),
    ("climate-intelligence", "Climate", "Track climate science and policy developments.", ["climate", "emissions", "global warming"], "Climate topics.",
     ["IPCC/official/peer-reviewed sources; dates."]),
    ("disaster-monitoring", "Disasters", "Monitor earthquakes, storms, floods and alerts.", ["earthquake", "cyclone", "flood", "disaster", "alert"],
     "Disaster information.", ["Official sources (USGS, IMD, GDACS); location, severity, time; safety guidance links."]),
    ("public-health-monitoring", "Public health", "Track outbreaks and public health advisories.", ["outbreak", "public health", "pandemic", "advisory"],
     "Public health information.", ["WHO/CDC/national health sources; dated summaries."]),
    ("scientific-discovery", "Science", "Track notable scientific developments.", ["discovery", "study", "research paper", "science news"],
     "Science news.", ["Prefer the paper/preprint; note peer-review status."]),
    ("technology-intelligence", "Technology", "Monitor emerging technologies and releases.", ["new technology", "ai news", "release", "launch"],
     "Tech developments.", ["Official announcements, release notes; dates and versions."]),
    ("regulatory-monitoring", "Regulation and policy", "Track policy and regulation changes.", ["regulation", "law", "policy change", "compliance"],
     "Regulatory changes.", ["Official gazettes/regulators; effective dates; plain summary; not legal advice."]),
    ("supply-chain-intelligence", "Supply chains", "Monitor supply-chain disruptions.", ["supply chain", "shipping", "shortage"], "Supply-chain questions.",
     ["Reputable trade/news sources; impact and timeline."]),
    ("energy-intelligence", "Energy", "Monitor energy markets and prices.", ["oil price", "energy market", "energy price", "electricity price", "fuel price"], "Energy questions.",
     ["Official/market sources; latest price with date."]),
    ("geospatial-analysis", "Geospatial analysis", "Work with places, maps, distances and geographic data.", ["map", "distance", "location", "coordinates", "route"],
     "Geographic questions.", ["Geocode public places; compute distances/areas with Python; cite map sources."]),
    ("environmental-monitoring", "Environment", "Track air quality and environmental indicators.", ["air quality", "aqi", "pollution"], "Environmental data.",
     ["Official monitors (CPCB, EPA, OpenAQ); value, time, station."]),
]:
    _add(*W, name, title, d, trig, use, steps, not_=["Personal location tracking — never."], never=[])
