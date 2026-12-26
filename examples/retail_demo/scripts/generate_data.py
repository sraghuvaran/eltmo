"""Generate the raw CSV seeds for the retail demo project.

Deterministic (fixed random seed), so every run produces the same data.
Usage: python scripts/generate_data.py [--scale 1.0]
"""
from __future__ import annotations

import argparse
import csv
import random
from datetime import date, datetime, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "seeds"
START = date(2025, 1, 1)
END = date(2026, 11, 30)
DAYS = (END - START).days + 1

FIRST = ["Ava", "Liam", "Maya", "Noah", "Zoe", "Ethan", "Iris", "Omar", "Lena", "Kai", "Nina", "Theo", "Ruby",
         "Felix", "Sara", "Hugo", "Leah", "Jonah", "Mila", "Arjun", "Priya", "Diego", "Yuki", "Chen", "Amara", "Tomas"]
LAST = ["Garcia", "Kim", "Patel", "Smith", "Nguyen", "Okafor", "Rossi", "Muller", "Silva", "Cohen", "Haddad",
        "Larsen", "Tanaka", "Novak", "Ibrahim", "Walsh", "Moreau", "Santos", "Khan", "Berg"]
CITIES = [("Austin", "TX", "US"), ("Denver", "CO", "US"), ("Seattle", "WA", "US"), ("Chicago", "IL", "US"),
          ("Boston", "MA", "US"), ("Portland", "OR", "US"), ("Toronto", "ON", "CA"), ("Vancouver", "BC", "CA"),
          ("Atlanta", "GA", "US"), ("Phoenix", "AZ", "US"), ("Minneapolis", "MN", "US"), ("Miami", "FL", "US")]
CATEGORIES = [
    (1, "Tents", "Camping"), (2, "Sleeping Bags", "Camping"), (3, "Backpacks", "Hiking"), (4, "Footwear", "Hiking"),
    (5, "Jackets", "Apparel"), (6, "Base Layers", "Apparel"), (7, "Climbing Gear", "Climbing"),
    (8, "Cookware", "Camping"), (9, "Navigation", "Accessories"), (10, "Water & Filtration", "Accessories"),
    (11, "Bikes", "Cycling"), (12, "Bike Parts", "Cycling"),
]
ADJ = ["Alpine", "Ridge", "Summit", "Trail", "Canyon", "Glacier", "Cedar", "Basin", "Granite", "Juniper", "Mesa"]
CHANNELS = ["web", "mobile_app", "store", "marketplace"]
MKT_CHANNELS = ["paid_search", "paid_social", "email", "affiliate", "display", "organic"]


def d(x: date) -> str:
    return x.isoformat()


def ts(x: datetime) -> str:
    return x.strftime("%Y-%m-%d %H:%M:%S")


def write(name: str, header: list[str], rows: list[list]) -> None:
    with open(OUT / f"{name}.csv", "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    print(f"{name}: {len(rows)} rows")


def seasonal_day(r: random.Random) -> date:
    """Pick a day, weighted towards growth over time and the Nov-Dec peak."""
    while True:
        day = START + timedelta(days=r.randrange(DAYS))
        weight = 0.6 + 0.4 * ((day - START).days / DAYS) + (0.5 if day.month in (11, 12) else 0)
        if r.random() < weight / 1.5:
            return day


def main(scale: float) -> None:
    r = random.Random(42)
    OUT.mkdir(exist_ok=True)
    n_customers = int(2000 * scale)
    n_orders = int(6000 * scale)

    write("raw_product_categories", ["category_id", "category_name", "department"], [list(c) for c in CATEGORIES])

    suppliers = []
    for i in range(1, 16):
        city = r.choice(CITIES)
        suppliers.append([i, f"{r.choice(ADJ)} {r.choice(['Outdoor', 'Supply', 'Works', 'Textiles', 'Manufacturing'])}",
                          city[2], r.choice([7, 10, 14, 21, 30]), round(r.uniform(0.85, 0.99), 2)])
    write("raw_suppliers", ["supplier_id", "supplier_name", "country", "promised_lead_days", "quality_score"], suppliers)

    products = []
    for i in range(1, 121):
        cat = r.choice(CATEGORIES)
        price = round(r.choice([19, 29, 39, 49, 79, 99, 129, 179, 249, 349, 499, 899]) + 0.99, 2)
        products.append([i, f"{r.choice(ADJ)} {cat[1].rstrip('s')} {r.choice(['Pro', 'Lite', 'X', '2', 'Classic', 'Trek'])}",
                         cat[0], r.randint(1, 15), price, round(price * r.uniform(0.38, 0.62), 2),
                         d(START - timedelta(days=r.randint(0, 600))), r.random() > 0.06])
    write("raw_products", ["product_id", "product_name", "category_id", "supplier_id", "list_price", "unit_cost",
                           "launched_on", "is_active"], products)

    stores = [[i, f"{c[0]} Flagship" if i <= 4 else f"{c[0]} Outlet", c[0], c[1], c[2],
               d(date(2019 + i % 5, 1 + i % 12, 1)), r.choice([4000, 6500, 9000, 12000])]
              for i, c in enumerate(CITIES[:8], start=1)]
    write("raw_stores", ["store_id", "store_name", "city", "region", "country", "opened_on", "square_feet"], stores)

    employees = []
    for i in range(1, 81):
        hired = START - timedelta(days=r.randint(30, 1500))
        left = hired + timedelta(days=r.randint(200, 1400)) if r.random() < 0.2 else None
        employees.append([i, r.choice(FIRST), r.choice(LAST), r.randint(1, 8),
                          r.choice(["associate", "associate", "associate", "lead", "manager"]), d(hired),
                          d(left) if left and left < END else ""])
    write("raw_employees", ["employee_id", "first_name", "last_name", "store_id", "role", "hired_on", "left_on"], employees)

    customers, addresses = [], []
    addr_id = 0
    for i in range(1, n_customers + 1):
        signup = seasonal_day(r)
        fn, ln = r.choice(FIRST), r.choice(LAST)
        customers.append([i, fn, ln, f"{fn}.{ln}{i}@example.com".upper() if r.random() < 0.1 else f"{fn}.{ln}{i}@example.com".lower(),
                          d(signup), r.choice(MKT_CHANNELS), r.random() < 0.55,
                          d(date(r.randint(1955, 2004), r.randint(1, 12), r.randint(1, 28)))])
        for k in range(1 if r.random() < 0.8 else 2):
            addr_id += 1
            city = r.choice(CITIES)
            addresses.append([addr_id, i, f"{r.randint(10, 9999)} {r.choice(ADJ)} St", city[0], city[1], city[2],
                              f"{r.randint(10000, 99999)}", ts(datetime.combine(signup, datetime.min.time()) + timedelta(days=k * 200))])
    write("raw_customers", ["id", "first_name", "last_name", "email", "signup_date", "acquisition_channel",
                            "marketing_opt_in", "birth_date"], customers)
    write("raw_customer_addresses", ["address_id", "customer_id", "street", "city", "region", "country", "postal_code",
                                     "valid_from"], addresses)

    promotions = []
    for i in range(1, 25):
        s = START + timedelta(days=r.randrange(DAYS - 30))
        promotions.append([i, f"PROMO{i:02d}", r.choice(["percent", "fixed"]), r.choice([10, 15, 20, 25]), d(s),
                           d(s + timedelta(days=r.choice([7, 14, 30])))])
    write("raw_promotions", ["promotion_id", "promo_code", "discount_type", "discount_value", "starts_on", "ends_on"], promotions)

    campaigns, spend = [], []
    for i in range(1, 41):
        s = START + timedelta(days=r.randrange(DAYS - 45))
        e = s + timedelta(days=r.choice([14, 21, 30, 45]))
        ch = r.choice(MKT_CHANNELS[:-1])
        campaigns.append([i, f"{r.choice(['Spring', 'Summer', 'Fall', 'Holiday', 'Trail', 'Peak'])} {ch.replace('_', ' ').title()} {i}",
                          ch, d(s), d(e), r.choice([5000, 10000, 20000, 40000])])
        day = s
        while day <= e:
            impressions = r.randint(2000, 40000)
            clicks = int(impressions * r.uniform(0.005, 0.04))
            spend.append([len(spend) + 1, i, d(day), impressions, clicks, round(clicks * r.uniform(0.4, 2.5), 2)])
            day += timedelta(days=1)
    write("raw_marketing_campaigns", ["campaign_id", "campaign_name", "channel", "starts_on", "ends_on", "budget"], campaigns)
    write("raw_ad_spend", ["spend_id", "campaign_id", "spend_date", "impressions", "clicks", "cost"], spend)

    orders, items, payments, shipments, returns_, sessions, reviews = [], [], [], [], [], [], []
    item_id = pay_id = ship_id = ret_id = sess_id = rev_id = 0
    for oid in range(1, n_orders + 1):
        cust = customers[r.randrange(len(customers))]
        signup = date.fromisoformat(cust[4])
        day = seasonal_day(r)
        if day < signup:
            day = signup + timedelta(days=r.randint(0, 30))
            if day > END:
                day = END
        placed = datetime.combine(day, datetime.min.time()) + timedelta(minutes=r.randint(360, 1380))
        channel = r.choices(CHANNELS, weights=[50, 25, 20, 5])[0]
        store = r.randint(1, 8) if channel == "store" else ""
        promo = ""
        active = [p for p in promotions if p[4] <= d(day) <= p[5]]
        if active and r.random() < 0.4:
            promo = r.choice(active)[0]
        status = r.choices(["completed", "shipped", "cancelled", "returned", "placed"], weights=[70, 8, 6, 8, 3])[0]
        if day > END - timedelta(days=5) and status == "completed":
            status = "placed"
        n_items = r.choices([1, 2, 3, 4, 5], weights=[45, 28, 15, 8, 4])[0]
        total = 0.0
        for _ in range(n_items):
            item_id += 1
            p = products[r.randrange(len(products))]
            qty = r.choices([1, 2, 3], weights=[80, 15, 5])[0]
            disc = round(p[4] * qty * (0.15 if promo else 0) * r.random(), 2)
            items.append([item_id, oid, p[0], qty, p[4], disc])
            total += p[4] * qty - disc
        tax = round(total * 0.07, 2)
        ship_fee = 0 if total > 75 or channel == "store" else 7.95
        orders.append([oid, cust[0], ts(placed), status, channel, store, promo, round(ship_fee, 2), tax])
        if status != "cancelled":
            remaining = round(total + tax + ship_fee, 2)
            methods = ["credit_card"] if r.random() < 0.85 else ["gift_card", "credit_card"]
            for m in methods:
                pay_id += 1
                amount = remaining if m == methods[-1] else round(min(25, remaining), 2)
                remaining = round(remaining - amount, 2)
                payments.append([pay_id, oid, r.choice(["credit_card", "paypal", "apple_pay"]) if m == "credit_card" else m,
                                 int(round(amount * 100)), ts(placed + timedelta(minutes=1)), "success"])
            if r.random() < 0.02:
                pay_id += 1
                payments.append([pay_id, oid, "credit_card", int(round(total * 100)), ts(placed), "failed"])
        if channel != "store" and status in ("completed", "shipped", "returned"):
            ship_id += 1
            shipped = placed + timedelta(hours=r.randint(4, 72))
            delivered = shipped + timedelta(days=r.choice([1, 2, 2, 3, 3, 4, 5, 7, 10])) if status != "shipped" else None
            shipments.append([ship_id, oid, r.choice(["UPS", "FedEx", "USPS", "DHL"]), ts(shipped),
                              ts(delivered) if delivered else "", r.choice(["standard", "standard", "express"])])
        if status == "returned":
            ret_item = items[-1]
            ret_id += 1
            returns_.append([ret_id, oid, ret_item[2], ret_item[3], d(day + timedelta(days=r.randint(5, 30))),
                             r.choice(["wrong_size", "damaged", "not_as_described", "changed_mind", "late_delivery"]),
                             round(ret_item[4] * ret_item[3] - ret_item[5], 2)])
        if channel in ("web", "mobile_app"):
            for k in range(r.randint(1, 3)):
                sess_id += 1
                start = placed - timedelta(minutes=r.randint(5, 600) * (k + 1))
                sessions.append([sess_id, cust[0], ts(start), r.randint(1, 40),
                                 r.choice(MKT_CHANNELS), r.choice(["desktop", "mobile", "tablet"]),
                                 r.random() < 0.5, k == 0, oid if k == 0 else ""])
        if status == "completed" and r.random() < 0.18:
            rev_id += 1
            p_id = items[-1][2]
            rating = r.choices([1, 2, 3, 4, 5], weights=[5, 7, 15, 33, 40])[0]
            reviews.append([rev_id, oid, p_id, cust[0], rating, d(day + timedelta(days=r.randint(3, 40)))])
    # anonymous sessions that never converted
    for _ in range(int(9000 * scale)):
        sess_id += 1
        start = datetime.combine(seasonal_day(r), datetime.min.time()) + timedelta(minutes=r.randint(0, 1439))
        sessions.append([sess_id, r.choice(customers)[0] if r.random() < 0.3 else "", ts(start), r.randint(1, 15),
                         r.choice(MKT_CHANNELS), r.choice(["desktop", "mobile", "tablet"]), r.random() < 0.25,
                         False, ""])

    write("raw_orders", ["id", "customer_id", "ordered_at", "status", "channel", "store_id", "promotion_id",
                         "shipping_fee", "tax_amount"], orders)
    write("raw_order_items", ["id", "order_id", "product_id", "quantity", "unit_price", "discount_amount"], items)
    write("raw_payments", ["id", "order_id", "payment_method", "amount_cents", "created_at", "status"], payments)
    write("raw_shipments", ["shipment_id", "order_id", "carrier", "shipped_at", "delivered_at", "service_level"], shipments)
    write("raw_returns", ["return_id", "order_id", "product_id", "quantity", "returned_on", "reason", "refund_amount"], returns_)
    write("raw_web_sessions", ["session_id", "customer_id", "started_at", "page_views", "utm_source", "device",
                               "added_to_cart", "reached_checkout", "order_id"], sessions)
    write("raw_product_reviews", ["review_id", "order_id", "product_id", "customer_id", "rating", "reviewed_on"], reviews)

    tickets = []
    for i in range(1, int(1500 * scale) + 1):
        o = orders[r.randrange(len(orders))]
        opened = datetime.fromisoformat(o[2]) + timedelta(days=r.randint(1, 20), minutes=r.randint(0, 600))
        if opened.date() > END:
            continue
        resolved = opened + timedelta(hours=r.choice([1, 3, 6, 12, 24, 30, 48, 72, 120])) if r.random() < 0.93 else None
        tickets.append([i, o[1], o[0], ts(opened), ts(resolved) if resolved else "",
                        r.choice(["shipping", "returns", "product_question", "billing", "account"]),
                        r.choice(["email", "chat", "phone"]), r.choice(["low", "normal", "normal", "high"]),
                        r.choice([1, 2, 3, 4, 5, 5, 4]) if resolved and r.random() < 0.6 else ""])
    write("raw_support_tickets", ["ticket_id", "customer_id", "order_id", "opened_at", "resolved_at", "topic",
                                  "contact_channel", "priority", "csat_score"], tickets)

    inventory = []
    week = START
    while week <= END:
        for p in products[:60]:
            for s in (1, 2, 3, 4):
                inventory.append([d(week), p[0], s, max(0, int(r.gauss(40, 25))), r.choice([10, 15, 20])])
        week += timedelta(days=7)
    write("raw_inventory_snapshots", ["snapshot_date", "product_id", "store_id", "units_on_hand", "reorder_point"], inventory)

    po = []
    for i in range(1, 401):
        p = products[r.randrange(len(products))]
        ordered = START + timedelta(days=r.randrange(DAYS - 40))
        received = ordered + timedelta(days=r.randint(5, 40)) if r.random() < 0.95 else None
        po.append([i, p[3], p[0], r.choice([50, 100, 200, 400]), p[5], d(ordered), d(received) if received else ""])
    write("raw_purchase_orders", ["purchase_order_id", "supplier_id", "product_id", "quantity", "unit_cost",
                                  "ordered_on", "received_on"], po)

    rates = []
    day = START
    while day <= END:
        rates.append([d(day), "CAD", round(0.72 + 0.03 * r.random(), 4)])
        rates.append([d(day), "USD", 1.0])
        day += timedelta(days=1)
    write("raw_exchange_rates", ["rate_date", "currency", "usd_rate"], rates)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--scale", type=float, default=1.0)
    main(ap.parse_args().scale)
