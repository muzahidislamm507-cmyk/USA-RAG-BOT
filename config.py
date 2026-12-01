"""
config.py - দোকানের সব তথ্য (নাম, দাম, পলিসি, অর্ডার) আসে tenants/<নাম>/store.yaml থেকে।

কোন দোকান চলবে সেটা ঠিক হয় TENANT নামের environment variable দিয়ে।
TENANT না দিলে "urbanwear" চলবে।
    PowerShell-এ টেস্ট:   $env:TENANT="pureglow"; python docgen.py
"""
import os
import re
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parent
TENANT = os.getenv("TENANT", "urbanwear").strip().lower()

# TENANT-এর নামে ../ জাতীয় কিছু ঢুকিয়ে অন্য ফোল্ডার পড়া আটকানো
if not re.fullmatch(r"[a-z0-9_-]+", TENANT):
    raise RuntimeError(f"TENANT নামটা ঠিক নেই: {TENANT!r} (শুধু ছোট হাতের ইংরেজি অক্ষর, সংখ্যা, - আর _ চলবে)")

STORE_FILE = BASE_DIR / "tenants" / TENANT / "store.yaml"

# ডেটা (অর্ডার, ইনডেক্স, feedback, log) যে ফোল্ডারে থাকবে। Render-এ DATA_DIR=/app/data দিন (persistent disk)।
DATA_DIR = os.getenv("DATA_DIR", ".")
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except OSError:
    pass


def data_file(stem: str, ext: str) -> str:
    """প্রতিটা ডেটা ফাইলের নামে দোকানের নাম বসায়, যেমন chunks_pureglow.pkl। এতে দুই দোকানের ফাইল কখনো এক হয় না।"""
    return os.path.join(DATA_DIR, f"{stem}_{TENANT}.{ext}")

_REQUIRED = ["brand", "currency", "order_prefix", "status_en", "policy", "guide", "products", "orders"]


def _load() -> dict:
    if not STORE_FILE.exists():
        raise RuntimeError(f"{STORE_FILE} ফাইলটা পাওয়া যায়নি। TENANT={TENANT!r} ঠিক আছে তো?")
    with open(STORE_FILE, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}

    missing = [k for k in _REQUIRED if k not in data]
    if missing:
        raise RuntimeError(f"{STORE_FILE.name}-এ এই অংশগুলো নেই: {', '.join(missing)}")
    if len(data["status_en"]) != 4:
        raise RuntimeError("status_en-এ ঠিক ৪টা লেখা থাকতে হবে (Placed, Packed, Shipped, Delivered)")

    ids = [p["id"] for p in data["products"]]
    if len(ids) != len(set(ids)):
        raise RuntimeError("দুটো প্রোডাক্টের id একই হয়ে গেছে")
    known = set(ids)
    for oid, o in data["orders"].items():
        for it in o["items"]:
            if it["product"] not in known:
                raise RuntimeError(f"অর্ডার {oid}-এ এমন প্রোডাক্ট আছে যেটা তালিকায় নেই: {it['product']}")
    return data


STORE = _load()
BRAND = STORE["brand"]["name"]
CURRENCY = STORE["currency"]
SYMBOL = CURRENCY["symbol"]
DECIMALS = int(CURRENCY.get("decimals", 2))


def fmt_money(n) -> str:
    """$1,234.50 ধরনের লেখা বানায়।"""
    return f"{SYMBOL}{float(n or 0):,.{DECIMALS}f}"


def public_config() -> dict:
    """ব্রাউজারে পাঠানোর মতো নিরাপদ তথ্য (গোপন কিছু নেই)।"""
    return {
        "tenant": TENANT,
        "brand": BRAND,
        "tagline": STORE["brand"].get("tagline", ""),
        "support_email": STORE["brand"].get("support_email", ""),
        "currency_symbol": SYMBOL,
        "currency_decimals": DECIMALS,
        "order_prefix": STORE["order_prefix"].upper(),
        "sample_order": next(iter(STORE["orders"])),
    }
