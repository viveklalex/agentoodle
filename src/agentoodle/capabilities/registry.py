"""The universal capability catalog: one place that knows every tool, library, app, model and integration Agentoodle can
use, what it is for, how to get it on each operating system, and what it needs.

Levels (the installation lifecycle):
  base         installed by default (the Docker image / the first "Install base set"); works right after first launch
  on_demand    discovered by intent and installed when a job needs it (the person approves the install)
  integration  an account to connect (email, calendar, CRM...): the person authorizes each connection
  specialist   large software, GPU models, CAD, scientific stacks: isolated environment, explicit approval

Access tells the assistant what it may promise:
  install      free, installable here          api          used through an online API
  credentials  needs the user's account/key    paid         needs a paid subscription
  hardware     needs special hardware (GPU)    (os list)    cannot run on operating systems not listed

Nothing here runs or downloads anything: see ``capabilities.installer`` for that.
"""
from __future__ import annotations

import re
from typing import Any

ALL_OS = ("Windows", "Darwin", "Linux")


def C(id: str, title: str, category: str, capabilities: str, summary: str, *, level: str = "on_demand", kind: str = "app",
      pip: str | None = None, winget: str | None = None, brew: str | None = None, cask: bool = False,
      apt: str | None = None, bins: str | None = None, py: str | None = None, access: str = "install",
      os: tuple[str, ...] = ALL_OS, gpu: str = "no", disk: str = "low", env: str | None = None,
      url: str | None = None, integration: str | None = None, verify: str | None = None) -> dict[str, Any]:
    install: dict[str, Any] = {}
    if pip:
        install["pip"] = pip.split()
    if winget:
        install["winget"] = winget
    if brew:
        install["brew"] = brew
        install["cask"] = cask
    if apt:
        install["apt"] = apt.split()
    environment = env or ("sandbox" if kind == "python" else "isolated" if level == "specialist" else "computer")
    checks = {"bins": bins.split() if bins else [], "py": py.split() if py else []}
    return {
        "id": id, "title": title, "category": category, "kind": kind, "level": level, "summary": summary,
        "capabilities": [c.strip() for c in capabilities.split(",") if c.strip()],
        "install": install, "check": checks, "access": access, "os": list(os),
        "requirements": {"gpu": gpu, "disk": disk},
        "installation": {"strategy": "default" if level == "base" else "on_demand" if level != "integration" else "connect",
                         "environment": environment,
                         "requires_approval": level != "base"},
        "permissions": {"filesystem": "computer" if kind in {"app", "cli"} else "workspace", "network": "restricted"},
        "verification": [v.strip() for v in (verify or ("python_import" if kind == "python" else "executable_available")).split(",")],
        "url": url, "integration": integration,
    }


# ----------------------------------------------------------------------------- Level 1: base (installed by default)
BASE_PY = ("pandas numpy openpyxl xlsxwriter pillow opencv-python-headless pymupdf pypdf duckdb matplotlib "
           "python-docx python-pptx tabulate sympy scipy nbformat nbclient ipykernel faster-whisper pyttsx3 requests "
           "beautifulsoup4 lxml markdown")

BASE: list[dict[str, Any]] = [
    C("pandas", "Pandas + NumPy", "Data", "csv analysis, excel analysis, data analysis, spreadsheet reading, tables, statistics, reconciliation, financial modelling",
      "Read, clean and analyse CSV/Excel/JSON tables.", level="base", kind="python", pip="pandas numpy openpyxl", py="pandas numpy openpyxl"),
    C("xlsx-writer", "Spreadsheet creation (openpyxl, XlsxWriter)", "Office", "create spreadsheet, excel file, xlsx, budget sheet, formulas",
      "Create and modify .xlsx spreadsheets with formulas, formatting and charts.", level="base", kind="python", pip="xlsxwriter openpyxl", py="xlsxwriter openpyxl"),
    C("python-docx", "Document creation (python-docx)", "Office", "create document, word document, docx, report, letter, proposal, resume",
      "Create and edit Word documents: reports, letters, proposals.", level="base", kind="python", pip="python-docx", py="docx"),
    C("python-pptx", "Presentation creation (python-pptx)", "Office", "create presentation, slides, deck, powerpoint, pptx",
      "Build PowerPoint decks with titles, bullets, images and charts.", level="base", kind="python", pip="python-pptx", py="pptx"),
    C("pillow", "Pillow", "Images", "resize image, crop image, rotate image, convert image, thumbnail, image manipulation, watermark",
      "Resize, crop, rotate, convert and annotate images.", level="base", kind="python", pip="pillow", py="PIL"),
    C("opencv", "OpenCV (headless)", "Images", "computer vision, detect faces, edges, video frames, image analysis, video analysis",
      "Basic computer vision on images and video frames.", level="base", kind="python", pip="opencv-python-headless", py="cv2"),
    C("pymupdf", "PyMuPDF", "Documents", "read pdf, pdf text, render pdf, pdf images, pdf pages, document reading",
      "Read and render PDFs: text, images, pages.", level="base", kind="python", pip="pymupdf", py="fitz"),
    C("pypdf", "pypdf", "Documents", "merge pdf, split pdf, rotate pdf, pdf form, pdf operations",
      "Merge, split, rotate and fill PDFs.", level="base", kind="python", pip="pypdf", py="pypdf"),
    C("duckdb", "DuckDB", "Data", "sql analytics, local analytical queries, query csv with sql, parquet",
      "Fast SQL over CSV, Parquet and Excel files on this computer.", level="base", kind="python", pip="duckdb", py="duckdb"),
    C("matplotlib", "Matplotlib", "Data", "chart, graph, plot, data visualization, bar chart, line chart, pie chart",
      "Charts and graphs as PNG/SVG for reports.", level="base", kind="python", pip="matplotlib", py="matplotlib"),
    C("sympy-scipy", "SymPy + SciPy", "Science", "mathematics, calculus, equations, statistics, optimization, mathematical modelling, scientific computation",
      "Symbolic math, equation solving, statistics and scientific computing.", level="base", kind="python", pip="sympy scipy", py="sympy scipy"),
    C("jupyter-run", "Jupyter (notebook execution)", "Data", "jupyter, notebook, ipynb, interactive computation",
      "Create and run .ipynb notebooks headlessly.", level="base", kind="python", pip="nbformat nbclient ipykernel", py="nbformat nbclient"),
    C("faster-whisper", "Whisper (faster-whisper)", "Audio", "speech transcription, transcribe audio, speech to text, subtitles, interview transcription, audio understanding",
      "Local speech-to-text with timestamps and language detection; the 'base' model (~145 MB) downloads on first use and is kept.", level="base", kind="python", pip="faster-whisper", py="faster_whisper"),
    C("tts-native", "Text-to-speech (system voices)", "Audio", "text to speech, speak, read aloud, voice output",
      "Speak or save audio using the operating system's own voices (pyttsx3).", level="base", kind="python", pip="pyttsx3", py="pyttsx3"),
    C("sqlite", "SQLite", "Data", "local database, sqlite, store records", "Local database files (built into Python).",
      level="base", kind="python", py="sqlite3"),
    C("ffmpeg", "FFmpeg", "Audio & video", "convert video, convert audio, extract audio, extract frames, video metadata, trim video, subtitles, compress video, podcast",
      "Convert, cut and inspect audio/video; extract frames and audio.", level="base", kind="cli", winget="Gyan.FFmpeg", brew="ffmpeg", apt="ffmpeg", bins="ffmpeg ffprobe"),
    C("tesseract", "Tesseract OCR", "Images", "ocr, read text from image, scanned pdf, screenshot text",
      "Classic OCR for scans and screenshots (a local vision model is used too).", level="base", kind="cli",
      winget="UB-Mannheim.TesseractOCR", brew="tesseract", apt="tesseract-ocr", bins="tesseract"),
    C("pandoc", "Pandoc", "Documents", "document conversion, markdown to docx, docx to pdf, convert document, html to docx",
      "Convert documents between Markdown, Word, HTML, LaTeX, EPUB...", level="base", kind="cli", winget="JohnMacFarlane.Pandoc", brew="pandoc", apt="pandoc", bins="pandoc"),
    C("7zip", "7-Zip", "Files", "zip, unzip, extract archive, compress files, rar, 7z, tar",
      "Create and extract zip/7z/rar/tar archives.", level="base", kind="cli", winget="7zip.7zip", brew="sevenzip", apt="p7zip-full", bins="7z 7zz 7za"),
    C("git", "Git", "Developer", "git, version control, clone repository, commit", "Version control.", level="base", kind="cli",
      winget="Git.Git", brew="git", apt="git", bins="git"),
    C("chromium", "Chromium + Playwright", "Browser", "browser automation, open website, fill form, web scraping, screenshot website",
      "A real browser agents drive (Playwright MCP; Chrome/Edge on the computer through the desktop helper).", level="base", kind="mcp",
      bins="npx", verify="mcp_server_online"),
    C("desktop-control", "Desktop control (CUA Driver)", "Computer use", "computer control, desktop automation, click, open app, operate desktop application, screenshot desktop",
      "Operate desktop apps on Windows, macOS and Linux (switch on in MCP & tools).", level="base", kind="mcp", verify="mcp_server_online"),
    C("python-runtime", "Python runtime (isolated sandbox)", "Developer", "run python, script, calculation, automation",
      "General-purpose Python with the base libraries, isolated from secrets.", level="base", kind="python", py="json"),
]

# ----------------------------------------------------------------------------- Level 2: on demand (intent-based)
ON_DEMAND: list[dict[str, Any]] = [
    # A. Image intelligence and editing
    C("gimp", "GIMP", "Images", "advanced image editing, photo manipulation, retouch, layers, photo journalism",
      "Full photo editor.", winget="GIMP.GIMP", brew="gimp", cask=True, apt="gimp", bins="gimp gimp-2.10 gimp-console", disk="medium"),
    C("krita", "Krita", "Images", "digital illustration, painting, drawing, comics, advanced image editing",
      "Digital painting and illustration.", winget="KDE.Krita", brew="krita", cask=True, apt="krita", bins="krita", disk="medium"),
    C("inkscape", "Inkscape", "Images", "vector graphics, svg, logo, logo design, icon design, illustration",
      "Vector graphics, logos and SVG editing.", winget="Inkscape.Inkscape", brew="inkscape", cask=True, apt="inkscape", bins="inkscape", disk="medium"),
    C("rembg", "rembg", "Images", "remove background, background removal, cutout, transparent background",
      "Remove image backgrounds locally (downloads a ~170 MB model on first use).", kind="python", pip="rembg[cpu]", py="rembg", disk="medium"),
    C("lama", "LaMa inpainting", "Images", "remove objects from image, inpainting, erase object, clean photo",
      "Remove objects from photos (IOPaint/LaMa).", kind="python", pip="iopaint", py="iopaint", gpu="optional", disk="high", level="specialist"),
    C("realesrgan", "Real-ESRGAN", "Images", "upscale image, super resolution, enhance image, increase resolution",
      "AI image upscaling.", kind="python", pip="realesrgan", py="realesrgan", gpu="optional", disk="high", level="specialist"),
    C("comfyui", "ComfyUI", "Images", "generate images locally, image generation, stable diffusion, text to image, ai art",
      "Local image generation workflows (Stable Diffusion models, several GB).", kind="app", gpu="required", disk="high", level="specialist",
      access="hardware", url="https://github.com/comfyanonymous/ComfyUI"),
    C("florence2", "Florence-2", "Images", "advanced image understanding, image captioning, visual grounding, detailed caption",
      "Microsoft vision model for captions, OCR and grounding.", kind="model", pip="transformers timm einops", gpu="optional", disk="high", level="specialist"),
    C("grounding-dino", "Grounding DINO", "Images", "object detection, detect objects, find objects in image, bounding boxes",
      "Open-vocabulary object detection.", kind="model", pip="transformers torch", gpu="optional", disk="high", level="specialist"),
    C("sam2", "SAM 2", "Images", "image segmentation, video object segmentation, segment object, mask",
      "Segment anything in images and video.", kind="model", pip="sam2", gpu="required", disk="high", level="specialist", access="hardware"),
    C("clip", "CLIP (open_clip)", "Images", "image similarity, image search, find similar images, zero-shot image classification",
      "Image/text embeddings for similarity search.", kind="python", pip="open_clip_torch", py="open_clip", gpu="optional", disk="high"),
    C("blender", "Blender", "3D", "3d modeling, 3d image creation, animation, rendering, interior design, advanced video production, 3d design",
      "3D modelling, animation and rendering.", winget="BlenderFoundation.Blender", brew="blender", cask=True, apt="blender",
      bins="blender", gpu="optional", disk="high", level="specialist", verify="executable_available,version_compatible,sample_render_success"),
    # B. Audio and video
    C("audacity", "Audacity", "Audio & video", "professional audio editing, podcast production, record audio, noise removal",
      "Audio editor.", winget="Audacity.Audacity", brew="audacity", cask=True, apt="audacity", bins="audacity", disk="medium"),
    C("piper", "Piper TTS", "Audio", "voice generation, natural voice, text to speech, narration",
      "Natural-sounding local voices (voice files ~60 MB each).", kind="python", pip="piper-tts", py="piper", disk="medium"),
    C("coqui", "Coqui TTS", "Audio", "voice generation, voice cloning, multilingual speech",
      "Neural text-to-speech with many languages.", kind="python", pip="coqui-tts", py="TTS", gpu="optional", disk="high", level="specialist"),
    C("demucs", "Demucs", "Audio", "audio separation, separate vocals, stem separation, karaoke, remove vocals",
      "Split music into vocals, drums, bass and more.", kind="python", pip="demucs", py="demucs", gpu="optional", disk="high"),
    C("audio-events", "Sound recognition (PANNs)", "Audio", "audio understanding, what sounds are in this recording, sound events, music or speech, background noise, alarm, dog bark, applause, audio classification, audio tagging",
      "Recognise 527 kinds of sounds (speech, music, instruments, animals, alarms, traffic…) over time in a recording; small CPU model (~300 MB with PyTorch CPU).",
      kind="python", pip="panns-inference torch", py="panns_inference", disk="medium"),
    C("librosa", "librosa", "Audio", "audio analysis, tempo, beat detection, spectrogram, pitch",
      "Music and audio analysis.", kind="python", pip="librosa", py="librosa"),
    C("kdenlive", "Kdenlive", "Audio & video", "video editing, educational video creation, video journalism, edit video",
      "Video editor.", winget="KDE.Kdenlive", brew="kdenlive", cask=True, apt="kdenlive", bins="kdenlive", disk="medium"),
    C("pyscenedetect", "PySceneDetect", "Audio & video", "scene detection, split video by scene, shot detection",
      "Find scene cuts in videos.", kind="python", pip="scenedetect[opencv-headless]", py="scenedetect"),
    C("moviepy", "MoviePy", "Audio & video", "edit video with code, cut video, merge videos, add text to video, slideshow video",
      "Scripted video editing.", kind="python", pip="moviepy", py="moviepy"),
    # C. Documents and publishing
    C("libreoffice", "LibreOffice", "Office", "advanced word editing, advanced excel work, complex presentation, document comparison, convert to pdf, financial reporting",
      "Full office suite; also converts documents to PDF headlessly.", winget="TheDocumentFoundation.LibreOffice", brew="libreoffice",
      cask=True, apt="libreoffice", bins="soffice libreoffice", disk="high"),
    C("pptxgenjs", "PptxGenJS", "Office", "complex presentation creation, slides from data, charts in slides",
      "Programmatic PowerPoint (Node.js).", kind="cli", bins="node", verify="npm_package"),
    C("latex", "LaTeX (TeX Live / MiKTeX)", "Documents", "academic documents, latex, scientific paper, thesis, academic publishing, math typesetting",
      "LaTeX typesetting (large).", winget="MiKTeX.MiKTeX", brew="mactex-no-gui", cask=True, apt="texlive-latex-extra", bins="pdflatex xelatex",
      disk="high", level="specialist"),
    C("quarto", "Quarto", "Documents", "academic publishing, technical reports, notebooks to pdf, websites from markdown",
      "Scientific and technical publishing.", winget="Posit.Quarto", brew="quarto", cask=True, bins="quarto", disk="medium"),
    C("scribus", "Scribus", "Documents", "book publishing, desktop publishing, magazine layout, brochure, flyer",
      "Desktop publishing.", winget="Scribus.Scribus", brew="scribus", cask=True, apt="scribus", bins="scribus", disk="medium"),
    C("mkdocs", "MkDocs + Sphinx", "Documents", "technical documentation, documentation site, docs website",
      "Documentation sites from Markdown or reStructuredText.", kind="python", pip="mkdocs mkdocs-material sphinx", py="mkdocs sphinx"),
    C("grobid", "GROBID", "Science", "academic paper extraction, parse scientific pdf, references extraction, citations",
      "Extract structure and references from papers (runs as a Docker service).", kind="service", env="container", disk="high", level="specialist",
      url="https://github.com/kermitt2/grobid"),
    C("docling", "Docling", "Documents", "advanced document extraction, contract analysis, tables from pdf, document layout, legal document",
      "Layout-aware PDF/Office extraction with tables.", kind="python", pip="docling", py="docling", disk="high"),
    C("unstructured", "Unstructured", "Documents", "advanced document extraction, parse emails, parse documents for rag",
      "Partition many document types into clean elements.", kind="python", pip="unstructured", py="unstructured", disk="medium"),
    C("zotero", "Zotero", "Science", "reference management, citations, bibliography, academic research",
      "Reference manager.", winget="DigitalScholar.Zotero", brew="zotero", cask=True, bins="zotero", disk="medium"),
    C("diff-tools", "Document diff (diff-match-patch)", "Documents", "document comparison, compare documents, redline, track changes",
      "Compare two texts or documents and highlight changes.", kind="python", pip="diff-match-patch", py="diff_match_patch"),
    # D. Software development and IT
    C("ruff-pytest", "Python dev tools (Ruff, pytest)", "Developer", "python development, lint python, format python, unit tests, automated testing",
      "Linting, formatting and tests for Python.", kind="python", pip="ruff pytest", py="pytest"),
    C("node", "Node.js + npm", "Developer", "javascript development, node, npm, typescript, react, next.js, vite, express, website",
      "JavaScript runtime and package manager (React, Vite, Next.js, Express come from npm per project).",
      kind="cli", winget="OpenJS.NodeJS.LTS", brew="node", apt="nodejs npm", bins="node npm"),
    C("flutter", "Flutter + Android SDK", "Developer", "mobile application, android app, flutter, ios app",
      "Cross-platform mobile apps (large SDKs).", kind="cli", winget="Google.AndroidStudio", brew="flutter", cask=True, bins="flutter",
      disk="high", level="specialist"),
    C("xcode", "Xcode", "Developer", "ios development, iphone app, swift, macos app",
      "Apple's IDE: install from the Mac App Store.", kind="app", os=("Darwin",), bins="xcodebuild", disk="high", level="specialist"),
    C("postgresql", "PostgreSQL client", "Data", "database development, postgres, sql database, database operations",
      "psql client tools.", kind="cli", winget="PostgreSQL.PostgreSQL.17", brew="libpq", apt="postgresql-client", bins="psql"),
    C("mysql", "MySQL client", "Data", "mysql, database operations, mariadb", "MySQL client tools.", kind="cli",
      winget="Oracle.MySQL", brew="mysql-client", apt="default-mysql-client", bins="mysql"),
    C("dbeaver", "DBeaver", "Data", "database gui, browse database, database development", "Universal database GUI.",
      winget="dbeaver.dbeaver", brew="dbeaver-community", cask=True, bins="dbeaver", disk="medium"),
    C("httpie", "HTTPie", "Developer", "api development, http client, test api, rest api calls, postman",
      "Friendly HTTP client for APIs.", kind="python", pip="httpie", py="httpie"),
    C("semgrep", "Semgrep", "Developer", "code security, static analysis, find vulnerabilities in code, sast",
      "Static analysis for security bugs.", kind="python", pip="semgrep", py="semgrep", os=("Darwin", "Linux")),
    C("trivy", "Trivy", "Developer", "container security, scan docker image, dependency vulnerabilities, sbom",
      "Vulnerability scanner for images and dependencies.", kind="cli", winget="AquaSecurity.Trivy", brew="trivy", bins="trivy"),
    C("gh", "GitHub CLI", "Developer", "git management, github, pull request, issues, ci/cd, github actions",
      "GitHub from the command line (needs your GitHub login).", kind="cli", winget="GitHub.cli", brew="gh", apt="gh", bins="gh", access="credentials"),
    C("docker", "Docker", "Developer", "docker development, containers, docker compose", "Container engine (Docker Desktop on Windows/macOS).",
      kind="cli", winget="Docker.DockerDesktop", brew="docker", cask=True, apt="docker.io", bins="docker", disk="high"),
    C("kubectl-helm", "kubectl + Helm", "Developer", "kubernetes deployment, kubectl, helm chart, k8s",
      "Kubernetes tools.", kind="cli", winget="Kubernetes.kubectl", brew="kubernetes-cli helm", apt="kubectl", bins="kubectl helm"),
    C("opentofu", "OpenTofu", "Developer", "infrastructure automation, terraform, infrastructure as code",
      "Infrastructure as code.", kind="cli", winget="OpenTofu.Tofu", brew="opentofu", bins="tofu"),
    C("ansible", "Ansible", "Developer", "infrastructure automation, configuration management, ansible playbook, system administration",
      "Automation over SSH (control node on macOS/Linux).", kind="python", pip="ansible", py="ansible", os=("Darwin", "Linux")),
    C("nmap", "Nmap", "Security", "cybersecurity testing, network scan, port scan, defensive security, audit network",
      "Network discovery for authorized security checks.", kind="cli", winget="Insecure.Nmap", brew="nmap", apt="nmap", bins="nmap"),
    # E. Data engineering, analytics and AI
    C("polars", "Polars", "Data", "csv analysis, large csv, fast dataframe, excel analysis", "Fast DataFrames.", kind="python", pip="polars", py="polars"),
    C("spark", "Apache Spark (PySpark)", "Data", "large-scale data processing, spark, pyspark, big data, databricks",
      "Distributed processing (needs Java).", kind="python", pip="pyspark", py="pyspark", disk="high", level="specialist"),
    C("airflow", "Apache Airflow", "Data", "data pipelines, workflow orchestration, etl, dag scheduling",
      "Pipeline orchestration (runs as services).", kind="service", env="container", disk="high", level="specialist"),
    C("deltalake", "Delta Lake + Iceberg", "Data", "data lakehouse, delta lake, iceberg tables", "Open table formats.",
      kind="python", pip="deltalake pyiceberg", py="deltalake pyiceberg"),
    C("trino", "Trino", "Data", "sql analytics, federated queries, trino, presto", "Distributed SQL engine (container).",
      kind="service", env="container", disk="high", level="specialist"),
    C("superset", "Apache Superset", "Data", "data visualization, business intelligence, bi dashboard, financial reporting",
      "BI dashboards (container).", kind="service", env="container", disk="high", level="specialist"),
    C("metabase", "Metabase", "Data", "business intelligence, bi dashboard, data visualization, reports", "BI dashboards (container).",
      kind="service", env="container", disk="high", level="specialist"),
    C("statsmodels", "Statsmodels", "Data", "statistical analysis, regression, forecasting, time series, financial forecasting, econometrics",
      "Statistics and time-series models.", kind="python", pip="statsmodels", py="statsmodels"),
    C("sklearn", "scikit-learn + XGBoost", "AI", "machine learning, classification, regression model, clustering, risk analysis",
      "Classic machine learning.", kind="python", pip="scikit-learn xgboost", py="sklearn xgboost"),
    C("pytorch", "PyTorch", "AI", "deep learning, neural network, train model, pytorch", "Deep learning (CPU build; GPU optional).",
      kind="python", pip="torch torchvision", py="torch", gpu="optional", disk="high", level="specialist"),
    C("transformers", "Hugging Face Transformers", "AI", "nlp, sentiment analysis, named entities, text classification, embeddings, translation model",
      "NLP models (downloads models on use).", kind="python", pip="transformers sentencepiece", py="transformers", gpu="optional", disk="high"),
    C("prophet", "Prophet", "Data", "forecasting, sales forecast, seasonality, time series forecast", "Time-series forecasting.",
      kind="python", pip="prophet", py="prophet"),
    C("networkx", "NetworkX", "Data", "graph analysis, network analysis, shortest path, social network", "Graph algorithms.",
      kind="python", pip="networkx", py="networkx"),
    C("qdrant", "Qdrant", "AI", "vector search, semantic search, embeddings database, rag", "Vector database (embedded or container).",
      kind="python", pip="qdrant-client", py="qdrant_client"),
    C("mlflow", "MLflow", "AI", "experiment tracking, model registry, ml experiments", "Track ML experiments.", kind="python", pip="mlflow", py="mlflow", disk="medium"),
    C("great-expectations", "Great Expectations", "Data", "data quality, data validation, data tests", "Data quality checks.",
      kind="python", pip="great_expectations", py="great_expectations", disk="medium"),
    C("ray", "Ray", "AI", "distributed computing, parallel python, scale python", "Distributed Python.", kind="python", pip="ray", py="ray", disk="high"),
    # F/G. Business, finance
    C("erpnext", "ERPNext", "Business", "accounting, invoicing, crm, hr management, inventory management, erp",
      "Open-source ERP (runs as containers).", kind="service", env="container", disk="high", level="specialist"),
    C("odoo", "Odoo", "Business", "accounting, crm, hr management, inventory management, erp, e-commerce",
      "Business apps suite (container).", kind="service", env="container", disk="high", level="specialist"),
    C("openproject", "OpenProject / Plane", "Business", "project management, gantt chart, issue tracking, agile board",
      "Project management servers (container).", kind="service", env="container", disk="high", level="specialist"),
    C("node-red", "Node-RED", "Business", "workflow automation, iot flows, automate integrations",
      "Flow-based automation (Node.js).", kind="cli", bins="node-red", disk="medium"),
    C("bpmn", "BPMN tools (bpmn-python)", "Business", "process modelling, bpmn, business process diagram", "Read/write BPMN process models.",
      kind="python", pip="bpmn-python", py="bpmn_python"),
    C("yfinance", "Market data (yfinance)", "Finance", "investment research, stock prices, financial data, market data",
      "Public market data for research (not advice).", kind="python", pip="yfinance", py="yfinance", access="api"),
    # I. Science and research
    C("rdkit", "RDKit", "Science", "chemistry, molecules, smiles, cheminformatics", "Cheminformatics.", kind="python", pip="rdkit", py="rdkit"),
    C("biopython", "Biopython", "Science", "biology, dna, protein sequences, bioinformatics, fasta", "Bioinformatics.", kind="python", pip="biopython", py="Bio"),
    C("astropy", "Astropy", "Science", "astronomy, celestial coordinates, fits files", "Astronomy.", kind="python", pip="astropy", py="astropy"),
    C("openalex", "OpenAlex + Crossref", "Science", "scientific publications, academic research, citations search, papers search, literature review",
      "Search scholarly works (free APIs).", kind="python", pip="pyalex habanero", py="pyalex habanero", access="api"),
    C("fenics", "FEniCS", "Science", "numerical simulation, finite element, pde solver", "Finite-element simulation (conda/container).",
      kind="service", env="container", disk="high", level="specialist", os=("Darwin", "Linux")),
    C("openmm", "OpenMM", "Science", "molecular simulation, molecular dynamics", "Molecular dynamics.", kind="python", pip="openmm", py="openmm",
      gpu="optional", disk="high", level="specialist"),
    C("openfoam", "OpenFOAM", "Engineering", "fluid simulation, cfd, mechanical simulation, aerodynamics", "CFD (Linux/container; WSL on Windows).",
      kind="service", env="container", disk="high", level="specialist", os=("Linux", "Darwin")),
    C("paraview", "ParaView", "Science", "scientific visualization, visualize simulation, 3d data visualization", "Scientific visualization.",
      winget="Kitware.ParaView", brew="paraview", cask=True, bins="paraview", disk="high", level="specialist"),
    # J. Architecture and engineering
    C("freecad", "FreeCAD", "Engineering", "cad, mechanical cad, 3d model of a mechanical component, product design, parametric part, structural check",
      "Parametric CAD with FEM workbench.", winget="FreeCAD.FreeCAD", brew="freecad", cask=True, apt="freecad", bins="freecad freecadcmd FreeCADCmd",
      disk="high", level="specialist"),
    C("openscad", "OpenSCAD", "Engineering", "parametric modelling, 3d printing model, stl, scripted cad",
      "Code-based 3D CAD (great for agents).", winget="OpenSCAD.OpenSCAD", brew="openscad", cask=True, apt="openscad", bins="openscad"),
    C("kicad", "KiCad", "Engineering", "pcb design, schematic, circuit board, electronics", "Electronics design.",
      winget="KiCad.KiCad", brew="kicad", cask=True, apt="kicad", bins="kicad kicad-cli", disk="high"),
    C("qgis", "QGIS", "Geography", "gis, gis mapping, land-use analysis, urban planning, spatial visualization, maps",
      "Desktop GIS.", winget="OSGeo.QGIS", brew="qgis", cask=True, apt="qgis", bins="qgis", disk="high", level="specialist"),
    C("gdal", "GDAL + Rasterio + GeoPandas", "Geography", "geospatial processing, satellite imagery analysis, remote sensing, shapefile, geojson, raster",
      "Geospatial data processing.", kind="python", pip="rasterio geopandas", py="rasterio geopandas"),
    C("xarray", "xarray", "Science", "climate research, netcdf, multidimensional data, environmental modelling", "N-dimensional labeled arrays.",
      kind="python", pip="xarray netcdf4", py="xarray"),
    C("ros2", "ROS 2", "Engineering", "robotics, robot control, ros", "Robotics framework (container).", kind="service", env="container",
      disk="high", level="specialist"),
    C("opensees", "OpenSees", "Engineering", "structural engineering, structural analysis, earthquake simulation, frame analysis",
      "Structural analysis (openseespy).", kind="python", pip="openseespy", py="openseespy"),
    # K/L/N. Education, media, personal
    C("anki", "Anki (genanki)", "Education", "flashcard creation, anki deck, spaced repetition", "Generate Anki decks.", kind="python", pip="genanki", py="genanki"),
    C("h5p-moodle", "Moodle / H5P", "Education", "course creation, quiz generation, learning platform, lms", "Course content via your LMS (account needed).",
      kind="integration", access="credentials", level="integration"),
    C("feedparser", "RSS / news feeds", "Media", "news monitoring, rss, news feed, headlines, fact-checking", "Read RSS/Atom news feeds.",
      kind="python", pip="feedparser", py="feedparser"),
    C("obsidian", "Obsidian / Joplin notes", "Personal", "personal knowledge management, notes vault, obsidian, joplin",
      "Your notes vault: Obsidian is plain Markdown files (use Computer files); Joplin via its API.", kind="integration", level="integration"),
    C("home-assistant", "Home Assistant", "Personal", "smart home, home automation, lights, thermostat", "Control your smart home (token needed).",
      kind="integration", access="credentials", level="integration"),
]

# ----------------------------------------------------------------------------- Level 3: integrations (connect)
INTEGRATIONS: list[dict[str, Any]] = [
    C(f"conn-{slug}", title, "Connectors", caps, desc, kind="integration", level="integration", access="credentials", integration=hint)
    for slug, title, caps, desc, hint in [
        ("email", "Email (Gmail, Outlook, IMAP)", "email, send email, read inbox, reply to email", "Read and send email.", "Integrations → Google / Microsoft 365"),
        ("calendar", "Calendar", "calendar, schedule meeting, events, scheduling", "Read and create events.", "Integrations → Google / Microsoft 365"),
        ("contacts", "Contacts", "contacts, address book, phone number", "Look up contacts.", "Integrations → Google / Microsoft 365"),
        ("storage", "Cloud storage (Drive, OneDrive, Dropbox)", "cloud storage, google drive, onedrive, dropbox, office document storage", "Files in the cloud.", "MCP & tools → Catalog"),
        ("messaging", "Messaging (Slack, Teams, Telegram, WhatsApp, Discord)", "messaging, slack, teams, telegram, whatsapp, discord, notifications", "Chat and notify.", "Integrations"),
        ("search", "Search engines (Brave, Bing, Tavily, SearXNG)", "search engines, web search api", "Better web search with your key.", "Integrations → Web search"),
        ("maps", "Maps", "maps, directions, travel planning, places, distance", "Places and routes (OpenStreetMap needs no key).", "MCP & tools → Catalog"),
        ("meetings", "Meeting services (Zoom, Meet, Teams)", "meeting services, online teaching, zoom, video call", "Create and join meetings.", "Integrations"),
        ("tasks", "Task management (ClickUp, Todoist, Jira, Linear)", "task management, project management, clickup, jira, todo", "Tasks and projects.", "MCP & tools → Catalog"),
        ("crm", "CRM / ERP (HubSpot, Salesforce, Odoo)", "crm, sales management, erp, marketing automation", "Customers and deals.", "MCP & tools → Catalog"),
        ("shopping", "Shopping and booking", "shopping research, booking, reservations, travel apis, e-commerce", "Search products and bookings (you complete purchases).", "MCP & tools → Catalog"),
        ("jobs", "Job platforms", "job search, job platform", "Job listings.", "built in: job_search"),
    ]
]

CATALOG: list[dict[str, Any]] = [*BASE, *ON_DEMAND, *INTEGRATIONS]
BY_ID = {c["id"]: c for c in CATALOG}
LEVELS = ("base", "on_demand", "integration", "specialist")


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9+.#-]+", text.lower()) if len(w) > 2} - _STOP


_STOP = {"the", "and", "for", "with", "from", "into", "this", "that", "can", "you", "want", "need", "make", "please", "using",
         "use", "some", "how", "what", "file", "files", "all", "about", "help", "check", "its", "our", "your", "them", "then",
         "create", "build", "get", "new", "tool", "tools", "app", "data"}


def _stem(word: str) -> str:
    return word[:6] if len(word) > 6 else word.rstrip("s")


def _stems(text: str) -> set[str]:
    return {_stem(w) for w in _tokens(text)}


def score(entry: dict[str, Any], text: str) -> float:
    """How well an entry matches a request: a capability whose words all appear (in any form: "transcribe" ~
    "transcription") counts most, then the tool's own name, then loose word overlap."""
    low = text.lower()
    said = _stems(text)
    phrase = 0.0
    for cap in entry["capabilities"]:
        need = _stems(cap)
        if need and need <= said:
            phrase += 1.5 + 1.0 * len(need)
    name = entry["title"].lower().split(" (")[0]
    title = 3.0 if (name in low or entry["id"] in low.split()) and len(name) > 2 else 0.0
    overlap = len(said & _stems(" ".join(entry["capabilities"]))) * 0.4
    return phrase + title + overlap


def search(text: str, limit: int = 8, level: str | None = None) -> list[dict[str, Any]]:
    ranked = sorted(((score(c, text), c) for c in CATALOG if level in (None, c["level"])), key=lambda x: -x[0])
    return [c for s, c in ranked if s >= 1.2][:limit]


def resolve(prompt: str, limit: int = 6) -> list[dict[str, Any]]:
    """Capabilities a request needs (strongest matches only), for the planner and the "install when needed" flow."""
    ranked = sorted(((score(c, prompt), c) for c in CATALOG), key=lambda x: -x[0])
    if not ranked or ranked[0][0] < 2.5:
        return []
    top = ranked[0][0]
    return [c for s, c in ranked if s >= max(2.5, top * 0.5)][:limit]
