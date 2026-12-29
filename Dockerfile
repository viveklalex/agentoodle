FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# Node.js 22 (official build; Debian's is too old for current MCP servers) for npx-launched MCP servers, with the two
# default servers and Playwright's Chromium preinstalled so agents don't wait for downloads and work offline.
COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-bookworm-slim /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -s ../lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx \
    && npm install -g @playwright/mcp@latest @modelcontextprotocol/server-filesystem \
    && cd "$(npm root -g)/@playwright/mcp" && npx -y playwright install --with-deps chromium \
    && npm cache clean --force && rm -rf /var/lib/apt/lists/*

# Base tools (Level 1 of the capability catalog): media, OCR, document conversion, archives, version control, voices.
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg tesseract-ocr pandoc p7zip-full git sqlite3 espeak-ng \
    && rm -rf /var/lib/apt/lists/*

# The isolated Python sandbox with the base libraries (documents, spreadsheets, slides, images, PDFs, charts, math,
# notebooks, speech). Built BEFORE the app code so code changes do not reinstall it. Keep this list equal to
# agentoodle.capabilities.registry.BASE_PY (a test checks it). On-demand libraries are added at run time.
ARG BASE_PY="pandas numpy openpyxl xlsxwriter pillow opencv-python-headless pymupdf pypdf duckdb matplotlib plotly python-docx python-pptx tabulate sympy scipy nbformat nbclient ipykernel faster-whisper pyttsx3 requests beautifulsoup4 lxml markdown"
RUN python -m venv /app/.python-sandbox \
    && /app/.python-sandbox/bin/python -m pip install --disable-pip-version-check --quiet $BASE_PY \
    && python -c "import sys; print(' '.join(sorted(sys.argv[1].split())), end='')" "$BASE_PY" > /app/.python-sandbox/.agentoodle-packages

# Model caches (Whisper, Hugging Face) live in the sandbox volume, so models download once.
ENV HF_HOME=/app/.python-sandbox/.cache/huggingface \
    XDG_CACHE_HOME=/app/.python-sandbox/.cache

COPY pyproject.toml README.md LICENSE ./
# Dependencies first, from pyproject.toml only (with an empty package stub): this layer is cached and only re-runs
# when dependencies change. A code change then reinstalls just Agentoodle itself, without downloading anything.
RUN mkdir -p src/agentoodle && touch src/agentoodle/__init__.py \
    && pip install --default-timeout=120 --retries 10 ".[mcp,pdf]" \
    && rm -rf src build *.egg-info  # a stale build/ would shadow newer-looking stub files
COPY src ./src
RUN pip install --no-deps --no-build-isolation --force-reinstall --no-cache-dir . \
    || pip install --no-deps --force-reinstall --no-cache-dir --default-timeout=120 --retries 10 .

RUN mkdir -p /app/workspace /app/data
VOLUME ["/app/workspace"]
EXPOSE 8000
CMD ["uvicorn", "agentoodle.main:app", "--host", "0.0.0.0", "--port", "8000", "--timeout-graceful-shutdown", "2"]
