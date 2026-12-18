"""Generate the SAMPLE retail dataset used to demo the knowledge/query engine (fictional, deterministic)."""
import csv, json, random
from datetime import date, timedelta
from pathlib import Path
from openpyxl import Workbook

out = Path(__file__).parent
rng = random.Random(42)
regions = {"North": ["Delhi", "Chandigarh", "Jaipur"], "South": ["Bengaluru", "Chennai", "Hyderabad"],
           "West": ["Mumbai", "Pune", "Ahmedabad"], "East": ["Kolkata", "Bhubaneswar", "Patna"]}
segments = ["Enterprise", "SMB", "Consumer"]
products = [
    {"product_id": f"P{i:03d}", "product_name": n, "category": c, "unit_price": p, "supplier": {"name": s, "country": k}}
    for i, (n, c, p, s, k) in enumerate([
        ("Laptop Pro 14", "Computers", 1250.0, "Nimbus Tech", "Taiwan"), ("Laptop Air 13", "Computers", 980.0, "Nimbus Tech", "Taiwan"),
        ("4K Monitor 27", "Displays", 420.0, "Vista Panels", "Korea"), ("Office Monitor 24", "Displays", 180.0, "Vista Panels", "Korea"),
        ("Wireless Mouse", "Accessories", 25.0, "Clickworks", "China"), ("Mech Keyboard", "Accessories", 95.0, "Clickworks", "China"),
        ("USB-C Dock", "Accessories", 160.0, "PortHub", "Germany"), ("Noise-Cancel Headset", "Audio", 210.0, "SoundForge", "Japan"),
        ("Conference Speaker", "Audio", 330.0, "SoundForge", "Japan"), ("Tablet 11", "Computers", 640.0, "Nimbus Tech", "Taiwan"),
    ], start=1)]
customers = []
for i in range(1, 61):
    region = rng.choice(list(regions))
    customers.append({"customer_id": f"C{i:03d}", "customer_name": f"Customer {i:03d}", "segment": rng.choice(segments),
                      "region": region, "city": rng.choice(regions[region]), "signup_date": (date(2023, 1, 1) + timedelta(days=rng.randint(0, 540))).isoformat()})
with (out / "sales_orders.csv").open("w", newline="") as fh:
    w = csv.writer(fh)
    w.writerow(["order_id", "order_date", "customer_id", "product_id", "quantity", "unit_price", "discount_pct", "revenue", "status"])
    for i in range(1, 801):
        d = date(2024, 1, 1) + timedelta(days=rng.randint(0, 364))
        p = rng.choice(products); c = rng.choice(customers)
        q = rng.randint(1, 8 if p["unit_price"] < 300 else 3)
        disc = rng.choice([0, 0, 5, 10, 15])
        status = rng.choices(["completed", "returned", "cancelled"], [0.9, 0.06, 0.04])[0]
        w.writerow([f"O{i:05d}", d.isoformat(), c["customer_id"], p["product_id"], q, p["unit_price"], disc,
                    round(q * p["unit_price"] * (1 - disc / 100), 2), status])
wb = Workbook(); ws = wb.active; ws.title = "customers"
ws.append(list(customers[0])); [ws.append(list(c.values())) for c in customers]
t = wb.create_sheet("sales_targets"); t.append(["region", "quarter", "target_revenue"])
for r in regions:
    for qtr in ("Q1", "Q2", "Q3", "Q4"):
        t.append([r, qtr, rng.choice([60000, 70000, 80000, 90000])])
wb.save(out / "customers.xlsx")
(out / "products.json").write_text(json.dumps({"generated": "sample", "products": products}, indent=2))
(out / "returns_policy.md").write_text("""# Returns and Discount Policy (sample)

## Returns
Customers may return any product within 30 days of the order date. Returned orders are marked `returned`
and their revenue is excluded from sales reporting. Laptops and tablets must be returned with original packaging.

## Discounts
Standard discounts are 5%, 10% or 15%. Discounts above 15% require approval from the regional sales manager.
Enterprise customers receive priority support and may negotiate volume discounts on orders of 5 or more units.

## Regional targets
Each region has a quarterly revenue target in the sales_targets sheet. Regions below 80% of target are reviewed
at the monthly business review.
""")
print("sample written to", out)
