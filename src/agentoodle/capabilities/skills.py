"""Playbooks for the base capabilities. The planner adds a skill to an agent when the decision model chose its
capability for the job (not for every agent that has run_python), and they are listed on MCP & tools → Skills."""
from __future__ import annotations

from typing import Any

OUT = "Save results under the workspace folder 'outputs/' (or the folder the person named, with the files tool) and give the full path."

CAPABILITY_SKILLS: list[dict[str, Any]] = [
    {"name": "create-documents", "title": "Create Word documents", "capabilities": ["python-docx", "pandoc", "libreoffice"],
     "description": "Reports, letters, proposals and resumes as .docx (python-docx), PDF via LibreOffice/Pandoc.",
     "instructions": "Write the content first (headings, paragraphs, bullet lists, tables), then build the file with run_python "
                     "and python-docx: Document(), add_heading, add_paragraph(style='List Bullet'), add_table with a header row. "
                     "Keep fonts default, use real headings so a table of contents works. For PDF, convert with "
                     "'soffice --headless --convert-to pdf' or pandoc when installed. " + OUT},
    {"name": "create-spreadsheets", "title": "Create spreadsheets", "capabilities": ["xlsx-writer", "pandas"],
     "description": "Budgets, trackers and reports as .xlsx with formulas, formats and charts.",
     "instructions": "Build .xlsx with XlsxWriter (or openpyxl to edit an existing file). Put inputs in their own cells and use "
                     "real formulas (=SUM, =AVERAGE) instead of hard-coded results; bold the header row, freeze it, set column "
                     "widths and number formats (currency, %, dates). Add a chart only when it helps. Re-open the file with "
                     "openpyxl to verify it loads. " + OUT},
    {"name": "create-presentations", "title": "Create presentations", "capabilities": ["python-pptx", "pptxgenjs"],
     "description": "Slide decks (.pptx) with titles, bullets, images and charts.",
     "instructions": "Outline first: one idea per slide, a title slide, 5-12 content slides, a closing slide. Build with "
                     "python-pptx: Presentation(), title+content layouts, at most 5 bullets of under 12 words each; put charts "
                     "(matplotlib PNG) and images on their own slides. " + OUT},
    {"name": "images-basic", "title": "Image editing", "capabilities": ["pillow", "opencv", "rembg", "realesrgan", "inkscape", "gimp"],
     "description": "Resize, crop, rotate, convert, watermark; background removal and upscaling when installed.",
     "instructions": "Use Pillow in run_python: Image.open, thumbnail/resize (keep aspect ratio), crop, rotate(expand=True), "
                     "convert('RGB') before saving JPEG, save with a new name so the original is never overwritten. For background "
                     "removal use rembg, for upscaling Real-ESRGAN (install them with capability_install first). Report the output "
                     "size and path. " + OUT},
    {"name": "charts", "title": "Charts and graphs", "capabilities": ["matplotlib"],
     "description": "Clear charts from data (matplotlib).",
     "instructions": "Pick the chart from the data's job: bars for comparison, lines for change over time, a single number for "
                     "one headline. One axis only; label axes with units; title says what the reader should see; no 3D, no "
                     "rainbow colours. Save PNG at dpi=150. " + OUT},
    {"name": "pdf-work", "title": "PDF work", "capabilities": ["pymupdf", "pypdf", "tesseract"],
     "description": "Read, merge, split, rotate PDFs; OCR scanned pages.",
     "instructions": "Read text with PyMuPDF (fitz): page.get_text(). If a page has no text it is scanned: render it "
                     "(page.get_pixmap(dpi=200)) and OCR with tesseract. Merge/split/rotate with pypdf. Quote page numbers "
                     "for facts you extract. " + OUT},
    {"name": "audio-video", "title": "Audio and video", "capabilities": ["ffmpeg", "faster-whisper", "audio-events", "tts-native", "demucs", "librosa", "pyscenedetect", "moviepy"],
     "description": "Understand recordings (speech, language, speakers' words with timestamps, loudness, silences, sounds), convert media, extract audio/frames, subtitles, text-to-speech.",
     "instructions": "Understand audio in layers, cheapest first: (1) facts — 'ffprobe -v error -show_format -show_streams' for "
                     "duration, codec, channels, sample rate; (2) sound level and gaps — ffmpeg filters "
                     "'-af ebur128' (loudness, LUFS), '-af silencedetect=noise=-35dB:d=1' (silences) and '-af astats' "
                     "(peaks, clipping); (3) speech — faster-whisper WhisperModel('base', device='cpu', compute_type='int8'): "
                     "transcribe(path, vad_filter=True) gives segments with start/end times and info.language with its "
                     "probability; use 'small' only when accuracy matters more than speed; (4) non-speech sounds — "
                     "capability_search 'sound recognition' then install audio-events (PANNs) and tag the clip per few "
                     "seconds. Then answer: what is in the recording, who/what is heard when, the main points of any speech, "
                     "quality problems. Convert/cut with ffmpeg (never overwrite the input; -y only on new names). Write .srt "
                     "subtitles from the segments when asked. Speak text with pyttsx3 (save_to_file for an audio file). " + OUT},
    {"name": "math-and-science", "title": "Math and science", "capabilities": ["sympy-scipy", "statsmodels", "prophet", "opensees", "openscad", "freecad"],
     "description": "Exact math with SymPy, numerics with SciPy, statistics and engineering checks.",
     "instructions": "Do the calculation in run_python, never in your head: SymPy for algebra/calculus (show the exact result "
                     "and a decimal), SciPy/NumPy for numerics, statsmodels for statistics. State units and assumptions. For "
                     "parts and structures, model parametrically (OpenSCAD/FreeCAD) and check strength with simple beam/stress "
                     "formulas or OpenSees, and say clearly that it is not a certified engineering assessment."},
    {"name": "archives-and-conversion", "title": "Archives and conversions", "capabilities": ["7zip", "pandoc"],
     "description": "Zip/unzip and convert documents between formats.",
     "instructions": "Extract archives with 7z into a new folder named after the archive ('7z x file.zip -oFOLDER'); list "
                     "contents first ('7z l'). Convert documents with pandoc (md, docx, html, epub). " + OUT},
]

BY_CAPABILITY: dict[str, list[dict[str, Any]]] = {}
for _skill in CAPABILITY_SKILLS:
    for _cap in _skill["capabilities"]:
        BY_CAPABILITY.setdefault(_cap, []).append(_skill)


def skills_for(capability_ids: list[str]) -> list[dict[str, Any]]:
    seen, out = set(), []
    for cap in capability_ids:
        for skill in BY_CAPABILITY.get(cap, []):
            if skill["name"] not in seen:
                seen.add(skill["name"])
                out.append(skill)
    return out
