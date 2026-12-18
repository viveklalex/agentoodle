"""Create the files the capability benchmark asks about (PDF, CSV, Excel, Word versions, images, notes, code).

Usage: python benchmarks/make_fixtures.py [target folder]   (default: ~/Documents/agentoodle-benchmark)
Needs: pillow, python-docx, pymupdf, openpyxl.
"""
from __future__ import annotations

import csv
import sys
from pathlib import Path

target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "Documents" / "agentoodle-benchmark"
target.mkdir(parents=True, exist_ok=True)

# 1. PDF report with a table (PyMuPDF)
import fitz  # noqa: E402

doc = fitz.open()
page = doc.new_page()
lines = ["Quarterly Operations Report - Q3 2026", "",
         "Summary: Revenue grew 12% quarter on quarter, driven by the South region.",
         "Customer churn fell from 4.1% to 3.2%. Support tickets rose 18% after the July release.",
         "Risks: supplier delays in Chennai; one key engineer leaving in October.",
         "Decisions: hire two support agents; freeze new features until ticket volume drops.", "",
         "Region      Revenue (INR lakh)   Growth   Customers",
         "North       142.5                 6%       1,210",
         "South       188.0                 21%      1,540",
         "East        97.3                  3%       820",
         "West        151.9                 9%       1,305"]
y = 72
for text in lines:
    page.insert_text((60, y), text, fontsize=11, fontname="cour" if text.startswith(("Region", "North", "South", "East", "West")) else "helv")
    y += 18
doc.save(target / "q3_operations_report.pdf")

# 2. CSV with data-quality problems
rows = [["order_id", "date", "customer", "city", "amount", "email"],
        ["1001", "2026-07-02", "Asha Rao", "Chennai", "1250", "asha@example.com"],
        ["1002", "2026-07-03", "Ravi K", "Bengaluru", "", "ravi@example"],
        ["1003", "03/07/2026", "Meera", "chennai", "980", "meera@example.com"],
        ["1004", "2026-07-05", "John Paul", "Mumbai", "-200", "john@example.com"],
        ["1002", "2026-07-03", "Ravi K", "Bengaluru", "", "ravi@example"],
        ["1005", "2026-13-01", "Sana", "Delhi", "1,450", "sana@example.com"],
        ["1006", "2026-07-08", "", "Pune", "760", ""],
        ["1007", "2026-07-09", "Kiran", "Hyderabad", "999999", "kiran@example.com"]]
with open(target / "orders.csv", "w", newline="", encoding="utf-8") as fh:
    csv.writer(fh).writerows(rows)

# 3. Excel workbook with several sheets
from openpyxl import Workbook  # noqa: E402

wb = Workbook()
ws = wb.active
ws.title = "Sales"
ws.append(["Month", "Region", "Revenue", "Units"])
for m, r, rev, u in [("Jul", "North", 48, 400), ("Jul", "South", 60, 520), ("Aug", "North", 46, 390), ("Aug", "South", 64, 560),
                     ("Sep", "North", 49, 410), ("Sep", "South", 66, 580)]:
    ws.append([m, r, rev, u])
ws2 = wb.create_sheet("Costs")
ws2.append(["Month", "Salaries", "Marketing", "Cloud"])
for row in [("Jul", 30, 8, 5), ("Aug", 30, 12, 6), ("Sep", 31, 9, 9)]:
    ws2.append(row)
ws3 = wb.create_sheet("Targets")
ws3.append(["Region", "Q3 target"])
ws3.append(["North", 150])
ws3.append(["South", 180])
wb.save(target / "finance_q3.xlsx")

# 4. Two versions of a document
from docx import Document  # noqa: E402

v1 = ["Project Falcon - Requirements v1", "The system must support 500 concurrent users.",
      "Reports are emailed every Monday at 9 AM.", "Data is retained for 12 months.", "Login uses email and password."]
v2 = ["Project Falcon - Requirements v2", "The system must support 2,000 concurrent users.",
      "Reports are emailed every Monday at 9 AM.", "Data is retained for 24 months.", "Login uses single sign-on (SSO).",
      "All exports must be available as Excel files."]
for name, paras in (("requirements_v1.docx", v1), ("requirements_v2.docx", v2)):
    d = Document()
    d.add_heading(paras[0], 1)
    for p in paras[1:]:
        d.add_paragraph(p)
    d.save(target / name)

# 5. Images: text image, a "UI screenshot" with problems, two product photos with differences
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

def font(size: int):
    for name in ("arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()

img = Image.new("RGB", (900, 360), "white")
d = ImageDraw.Draw(img)
d.text((40, 40), "INVOICE #INV-2026-0457", fill="black", font=font(36))
d.text((40, 110), "Bill to: Northwind Traders, Chennai", fill="black", font=font(26))
d.text((40, 160), "Amount due: Rs 48,750.00", fill="black", font=font(26))
d.text((40, 210), "Due date: 15 December 2026", fill="black", font=font(26))
img.save(target / "invoice_text.png")

ui = Image.new("RGB", (1000, 600), "#f4f4f4")
d = ImageDraw.Draw(ui)
d.rectangle((0, 0, 1000, 60), fill="#2b2b2b")
d.text((20, 16), "Dashbord", fill="white", font=font(24))            # typo
d.text((60, 120), "Email", fill="#bbbbbb", font=font(18))             # low contrast label
d.rectangle((60, 150, 460, 190), outline="#dddddd")
d.text((60, 220), "Password", fill="#bbbbbb", font=font(18))
d.rectangle((60, 250, 460, 290), outline="#dddddd")
d.rectangle((520, 250, 900, 290), fill="#e53935")                     # overlapping/misaligned button
d.text((640, 258), "Sign in", fill="#ff8a80", font=font(20))          # red on red
d.text((60, 560), "Error: undefined", fill="red", font=font(16))       # raw error shown
ui.save(target / "login_screen.png")

for name, color, badge in (("product_a.png", "#1e88e5", None), ("product_b.png", "#43a047", "NEW")):
    p = Image.new("RGB", (600, 600), "white")
    d = ImageDraw.Draw(p)
    d.rounded_rectangle((150, 120, 450, 520), 40, fill=color)
    d.ellipse((260, 160, 340, 240), fill="white")
    if badge:
        d.rectangle((420, 60, 560, 120), fill="#fdd835")
        d.text((450, 72), badge, fill="black", font=font(32))
    p.save(target / name)

# 6. Meeting notes, a buggy script, a project brief
(target / "meeting_notes.txt").write_text(
    "Weekly sync - 8 Dec 2026\nAttendees: Vivek, Priya, Arun\n"
    "- Priya will finish the login page by Thursday.\n- Arun to check why the nightly ETL job failed on Sunday.\n"
    "- We agreed to drop the MongoDB idea; staying on PostgreSQL because of joins.\n"
    "- Vivek to send the client the revised estimate by Friday.\n- Next sync on 15 Dec.\n", encoding="utf-8")
(target / "buggy.py").write_text(
    "import sqlite3\n\n\ndef average(values):\n    return sum(values) / len(values)\n\n\n"
    "def find_user(name):\n    conn = sqlite3.connect('users.db')\n"
    "    return conn.execute(\"SELECT * FROM users WHERE name = '\" + name + \"'\").fetchall()\n\n\n"
    "def read_lines(path):\n    f = open(path)\n    return [l.strip() for l in f.readlines()]\n\n\n"
    "print(average([]))\n", encoding="utf-8")
(target / "project_brief.md").write_text(
    "# Project: Agentoodle benchmark\nStack: FastAPI, PostgreSQL, Ollama (qwen2.5), Docker.\n"
    "Priorities: 1) reliability of agents 2) computer control 3) research quality.\n"
    "Rejected: hosted APIs (we stay local only) because of privacy.\n", encoding="utf-8")
print(target)
