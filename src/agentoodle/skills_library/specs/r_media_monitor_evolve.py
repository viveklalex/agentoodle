"""R. Media and creative, S. Monitoring and autonomy, T. Self-improvement and skill management."""
from agentoodle.skills_library.specs import PY

SKILLS = []


def _add(domain, folder, name, title, d, trig, use, steps, verify, **kw):
    SKILLS.append({"domain": domain, "folder": folder, "name": name, "title": title, "d": d, "trig": trig, "use": [use],
                   "not_": kw.pop("not_", ["A simpler skill already covers it."]), "steps": steps, "verify": [verify], **kw})


M = ("media", "media")
for name, title, d, trig, use, steps, verify, extra in [
    ("image-generation", "Image generation", "Generate images with an installed local image model.", ["generate image", "draw", "picture of", "illustration"],
     "The person wants a new image.", ["Check an image capability is installed (capability_search 'image generation'); offer install if not.",
                                       "Write a clear prompt; generate; save to outputs."], "Image file exists.",
     {"tools": ["capability_search", "capability_install", f"{PY}run_python"], "never": ["generate images of real people in false or sexual situations"],
      "adapted_from": "agentic-awesome-skills/image-generator (cloud API replaced by local capability)"}),
    ("image-understanding", "Understanding images", "Describe, read (OCR) and analyse images with the local vision model.", ["image", "photo", "screenshot", "ocr", "what's in"],
     "An image must be understood.", ["Open the image with read_media_file / computer files view.", "Describe/OCR; answer the question."], "Answer refers to visible content.",
     {"tools": ["mcp__filesystem__read_media_file", "mcp__computer_files__files"]}),
    ("video-understanding", "Understanding video", "Analyse video via sampled frames and the audio transcript.", ["video", "clip", "youtube"], "A video must be understood.",
     ["Extract frames (ffmpeg) every N seconds; describe; transcribe audio.", "Summarise with timestamps."], "Timestamps match frames.", {"tools": [f"{PY}run_python", "mcp__terminal__run_command"]}),
    ("video-generation", "Video generation", "Make simple videos (slideshows, captions) locally with ffmpeg/moviepy.", ["make video", "slideshow", "video from images"],
     "A video output is needed.", ["Plan scenes; render with ffmpeg/moviepy; check duration."], "Video plays and has expected length.", {"tools": [f"{PY}run_python"]}),
    ("audio-processing", "Audio processing", "Convert, trim, clean and analyse audio.", ["audio", "mp3", "wav", "trim audio", "noise"], "Audio work.",
     ["Inspect format/duration; process with ffmpeg/pydub; save new file."], "Output plays with expected duration.", {"tools": [f"{PY}run_python"]}),
    ("speech-to-text", "Transcription", "Transcribe speech locally (Whisper) with timestamps.", ["transcribe", "speech to text", "meeting recording"],
     "Audio needs text.", ["Check the transcription capability; transcribe; mark unclear parts."], "Transcript has timestamps.",
     {"tools": ["capability_search", f"{PY}run_python"], "adapted_from": "agentic-awesome-skills/audio-transcriber"}),
    ("text-to-speech", "Text to speech", "Generate speech audio locally.", ["read aloud", "text to speech", "voice over"], "Audio from text.",
     ["Check a TTS capability; synthesise; save."], "Audio file exists.", {"tools": ["capability_search", f"{PY}run_python"],
                                                                          "never": ["imitate a real person's voice"]}),
    ("presentation-creation", "Presentations", "Create editable PPTX decks with a clear story and clean layouts.", ["presentation", "slide", "pptx", "deck", "powerpoint"],
     "A deck is needed.", ["Story outline: one message per slide.", "Build with python-pptx / document_write; consistent layout.", "Check text fits."],
     "Deck opens; slide count matches the outline.", {"tools": ["document_write", f"{PY}run_python"], "adapted_from": "agentic-awesome-skills/pptx-deck-creation"}),
    ("visual-design", "Visual design", "Design simple visual assets (posters, charts, diagrams) with good hierarchy.", ["design", "poster", "diagram", "infographic"],
     "Visual assets needed.", ["Purpose and audience; layout; generate (matplotlib/SVG/HTML); review legibility."], "Output is legible at target size.",
     {"tools": [f"{PY}run_python", "document_write"]}),
    ("content-writing", "Content writing", "Write clear content for the audience and purpose.", ["write", "blog", "article", "post", "copy"], "Writing is needed.",
     ["Audience, purpose, length, tone.", "Outline → draft → tighten.", "Facts from sources only."], "Meets requested length/tone.", {"tools": ["document_write"]}),
    ("translation", "Translation", "Translate faithfully, keeping meaning, tone and formatting.", ["translate", "in hindi", "in english", "language"],
     "Text must change language.", ["Detect source language; translate; keep names/numbers; note ambiguous phrases."], "Numbers and names unchanged.",
     {"adapted_from": "agentic-awesome-skills/text-translator"}),
    ("media-library-management", "Media library", "Organise photos, videos and audio by date, event and tags.", ["photos", "organize pictures", "media library"],
     "Tidying media.", ["Index by metadata; propose folder structure; move with approval and an undo log."], "Index matches files.",
     {"tools": ["mcp__computer_files__files", f"{PY}run_python"], "approve": ["moving the person's media"]}),
]:
    _add(*M, name, title, d, trig, use, steps, verify, **extra)

S = ("monitoring", "monitoring")
ST = ["reminder", "notify", "work_memory_record", "work_memory_search"]
for name, title, d, trig, use, steps in [
    ("event-monitoring", "Watching for events", "Watch a source for specific events and act/notify.", ["when", "watch for", "if happens"], "Reacting to events.",
     ["Define event and source; schedule checks; notify on match."]),
    ("scheduled-execution", "Scheduled tasks", "Run tasks on a schedule reliably.", ["every day at", "schedule", "daily", "weekly", "cron"], "Recurring work.",
     ["Create the schedule with exact time/zone; confirm next run.", "Each run: read state, do work, record result."]),
    ("condition-monitoring", "Condition monitoring", "Watch for a condition (threshold) and alert.", ["if above", "below", "threshold", "when it reaches"],
     "Threshold alerts.", ["Baseline; schedule; compare; alert once per crossing."]),
    ("change-detection", "Change detection", "Detect what changed between two states.", ["what changed", "diff", "changes"], "Comparing versions/states.",
     ["Capture both states; diff; report additions/removals/changes."]),
    ("anomaly-detection", "Anomaly detection", "Find unusual values or activity in data/logs.", ["anomaly", "unusual", "spike", "outlier"], "Spotting the unusual.",
     ["Baseline statistics; flag beyond thresholds; explain each."]),
    ("automated-reporting", "Recurring reports", "Produce reports on a schedule.", ["weekly report", "daily summary", "recurring report"], "Regular reporting.",
     ["Template; schedule; each run gathers fresh data and saves/notifies."]),
    ("proactive-notifications", "Proactive alerts", "Alert the person only when it truly matters.", ["alert me", "proactive"], "Important changes.",
     ["Set relevance rules; avoid repeats; one clear message with action."]),
    ("workflow-retries", "Retrying failed workflows", "Retry failed runs with backoff and stop conditions.", ["retry", "failed job", "rerun"], "A run failed.",
     ["Classify error; retry transient ones with backoff (max 3); escalate permanent ones."]),
    ("automation-health", "Automation health", "Check that schedules and agents are running correctly.", ["automation status", "schedules running", "health"],
     "Reviewing automations.", ["List schedules/jobs; last run, success rate; flag stuck/failing."]),
    ("resource-monitoring", "Resource usage", "Monitor CPU, memory, disk and model usage of agents.", ["resource usage", "memory usage", "gpu", "disk"],
     "Performance/resource questions.", ["Measure; compare to limits; recommend."]),
]:
    _add(*S, name, title, d, trig, use, steps, "Schedules/alerts exist and the first check ran.", tools=ST,
         approve=["creating recurring schedules"], not_=["One-off checks — just check now."])

E = ("evolution", "evolution")
ET = ["capability_search", "capability_install", "work_memory_search", "work_memory_record"]
for name, title, d, trig, use, steps, verify, extra in [
    ("skill-discovery", "Discovering skills", "Find skills/tools that would let you do a task you can't do well yet.", ["new skill", "can you learn", "find a tool"],
     "A task needs a capability you lack.", ["Search the skill library and capability catalog; then public sources (Skills page → Discover).",
                                              "Shortlist with what each does and its risks."], "Shortlist cites sources.", {}),
    ("skill-installation", "Installing skills", "Install approved skills/capabilities after review.", ["install skill", "add capability"], "The person approved a skill.",
     ["Read the full skill text; reject ones that run downloaded code or grant authority.", "Install; grant to the right agent; test."],
     "Skill listed and granted.", {"approve": ["every install"], "adapted_from": "agentic-awesome-skills/skill-installer"}),
    ("skill-evaluation", "Evaluating skills", "Test whether a skill actually improves results.", ["evaluate skill", "does it work", "test skill"],
     "Judging a skill.", ["Pick 3–5 test tasks; run with and without the skill; compare."], "Comparison recorded.", {}),
    ("skill-composition", "Combining skills", "Combine several skills for a complex task.", ["combine", "multiple skills"], "Tasks spanning areas.",
     ["Pick the skills; order their steps; resolve conflicts (stricter safety rule wins)."], "Each skill's verification is met.", {}),
    ("skill-generation", "Writing new skills", "Write a new SKILL.md in Agentoodle's format from successful work.", ["create skill", "write skill", "make this a skill"],
     "A repeatable procedure worked and should be reused.", ["Write all required sections from real evidence.", "The person approves; import via Skills page."],
     "Skill has every required section.", {"approve": ["adding the skill"]}),
    ("skill-versioning", "Skill versions", "Keep skill versions and change notes.", ["skill version", "update skill"], "Changing a skill.",
     ["Bump version; note what changed and why; keep the old version recoverable."], "Version and note recorded.", {}),
    ("performance-evaluation", "Evaluating performance", "Measure task success, time and quality.", ["performance", "how well", "success rate"],
     "Reviewing how agents perform.", ["Collect outcomes; compute success rate, time, retries; compare periods."], "Metrics from records.", {}),
    ("failure-analysis", "Learning from failures", "Find root causes of failed tasks and record lessons.", ["why failed", "post mortem", "lessons"],
     "After failures.", ["Timeline; first wrong step; root cause; one fix; record it."], "Lesson recorded.", {}),
    ("strategy-optimization", "Improving strategies", "Improve how tasks are approached based on evidence.", ["improve", "better way", "optimize approach"],
     "Repeated tasks could be done better.", ["Compare approaches by outcomes; adopt the better one; record it."], "Change backed by comparison.", {}),
    ("capability-gap-analysis", "Capability gaps", "Identify what the platform can't do yet and what would fix it.", ["can't do", "missing capability", "gap"],
     "Tasks fail for lack of capability.", ["List failed/declined tasks; group by missing capability; propose installs/skills."], "Each gap maps to evidence.", {}),
]:
    _add(*E, name, title, d, trig, use, steps, verify, tools=ET + extra.pop("tools", []),
         never=["install anything or grant permissions without the person's approval"], **extra)
