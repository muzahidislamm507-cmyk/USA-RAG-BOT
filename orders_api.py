"""
অর্ডার ও প্রোডাক্ট সার্ভারে রাখার মডিউল (এখন দোকানের তথ্য আসে store.yaml থেকে, config.py দিয়ে)।

এন্ডপয়েন্ট:
    GET   /api/config                    : সবার জন্য, দোকানের নাম/মুদ্রা (স্টোর ও অ্যাডমিন পেজ এটা পড়ে)
    GET   /api/products                  : সবার জন্য, প্রোডাক্ট ও স্টক
    POST  /api/orders                    : সবার জন্য, নতুন অর্ডার (দাম সার্ভারই হিসাব করে)
    GET   /api/orders/{id}               : সবার জন্য, ট্র্যাকিং (নাম/ফোন/ঠিকানা দেখায় না)
    GET   /api/admin/orders              : শুধু ADMIN_KEY দিয়ে
    PATCH /api/admin/orders/{id}         : শুধু ADMIN_KEY দিয়ে, স্ট্যাটাস বদল
    PATCH /api/admin/products/{id}       : শুধু ADMIN_KEY দিয়ে, দাম ও স্টক বদল

ডেটা store_data_<TENANT>.json ফাইলে সেভ হয়; ফাইল না থাকলে store.yaml-এর ডেমো ডেটা দিয়ে তৈরি হয়।
"""

import os
import re
import json
import time
import hmac
import logging
import threading
from collections import defaultdict, deque
from datetime import date

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from config import STORE, TENANT, public_config, fmt_money

log = logging.getLogger("orders_api")

DATA_FILE = os.path.join(os.getenv("DATA_DIR", "."), f"store_data_{TENANT}.json")
ADMIN_KEY = os.getenv("ADMIN_KEY", "")
PREFIX = STORE["order_prefix"].upper()
STATUS_EN = STORE["status_en"]
STATUS_BN = [
    "অর্ডার গ্রহণ করা হয়েছে",
    "প্যাকিং হয়ে গেছে, কুরিয়ারের জন্য অপেক্ষা করছে",
    "কুরিয়ারে পাঠানো হয়েছে",
    "ডেলিভারি সম্পন্ন হয়েছে",
]
_lock = threading.Lock()


# ---------------------------------------------------------
# রেট লিমিট (প্রতি IP, প্রতি মিনিটে ৩০টা) ও অ্যাডমিন চাবি যাচাই
# ---------------------------------------------------------
_hits: dict[str, deque] = defaultdict(deque)


def rate_limit(request: Request):
    ip = request.client.host if request.client else "unknown"
    now = time.time()
    q = _hits[ip]
    while q and now - q[0] > 60:
        q.popleft()
    if len(q) >= 30:
        raise HTTPException(status_code=429, detail="Too many requests. Please try again in a minute.")
    q.append(now)


def require_admin(request: Request, x_admin_key: str = Header(default="")):
    if not ADMIN_KEY:
        raise HTTPException(status_code=503, detail="ADMIN_KEY is not set on the server.")
    if not hmac.compare_digest(x_admin_key.encode("utf-8"), ADMIN_KEY.encode("utf-8")):
        raise HTTPException(status_code=401, detail="Wrong admin key.")


router = APIRouter(prefix="/api", dependencies=[Depends(rate_limit)])


# ---------------------------------------------------------
# ডেটা ফাইল পড়া ও লেখা
# ---------------------------------------------------------
def _default_data() -> dict:
    products = [
        {"id": p["id"], "sku": p.get("sku", ""), "name": p["name"], "cat": p["cat"],
         "price": p["price"], "stock": p["stock"], "sizes": list(p["sizes"])}
        for p in STORE["products"]
    ]
    by_id = {p["id"]: p for p in products}
    orders = {}
    for oid, o in STORE["orders"].items():
        items, total = [], 0
        for it in o["items"]:
            p = by_id[it["product"]]
            items.append({"name": p["name"], "size": str(it["size"]), "qty": it["qty"], "price": p["price"]})
            total += p["price"] * it["qty"]
        orders[oid.upper()] = {
            "stage": o["stage"], "name": o["name"], "phone": str(o["phone"]), "addr": o["addr"],
            "items": items, "total": round(total, 2), "date": str(o["date"]),
        }
    return {"products": products, "orders": orders}


def _save(data: dict):
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, DATA_FILE)  # মাঝপথে বন্ধ হয়ে গেলেও ফাইল নষ্ট হয় না


def _load() -> dict:
    if not os.path.exists(DATA_FILE):
        data = _default_data()
        _save(data)
        return data
    with open(DATA_FILE, encoding="utf-8") as f:
        return json.load(f)


def _num(order_id: str) -> int:
    return int(order_id.rsplit("-", 1)[1])


# ---------------------------------------------------------
# রিকোয়েস্টের ছাঁচ
# ---------------------------------------------------------
class OrderItem(BaseModel):
    product_id: int
    size: str = Field(..., min_length=1, max_length=20)
    qty: int = Field(..., ge=1, le=20)


class OrderCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    phone: str = Field(..., min_length=3, max_length=20)
    addr: str = Field(..., min_length=3, max_length=300)
    items: list[OrderItem] = Field(..., min_length=1, max_length=20)


class StagePatch(BaseModel):
    stage: int = Field(..., ge=0, le=3)


class ProductPatch(BaseModel):
    price: float | None = Field(default=None, ge=0, le=10_000_000)
    stock: int | None = Field(default=None, ge=0, le=1_000_000)


# ---------------------------------------------------------
# সবার জন্য খোলা এন্ডপয়েন্ট
# ---------------------------------------------------------
@router.get("/config")
def get_config():
    return public_config()


@router.get("/products")
def list_products():
    with _lock:
        return {"products": _load()["products"]}


@router.post("/orders")
def create_order(req: OrderCreate):
    with _lock:
        data = _load()
        prods = {p["id"]: p for p in data["products"]}

        need: dict[int, int] = defaultdict(int)
        for it in req.items:
            p = prods.get(it.product_id)
            if not p:
                raise HTTPException(status_code=400, detail="One of the products was not found.")
            if it.size not in p["sizes"]:
                raise HTTPException(status_code=400, detail=f"'{p['name']}' is not available in this size.")
            need[it.product_id] += it.qty
        for pid, q in need.items():
            if prods[pid]["stock"] < q:
                raise HTTPException(status_code=409, detail=f"Not enough stock for '{prods[pid]['name']}'.")

        items, total = [], 0
        for it in req.items:
            p = prods[it.product_id]
            items.append({"name": p["name"], "size": it.size, "qty": it.qty, "price": p["price"]})
            total += p["price"] * it.qty
        for pid, q in need.items():
            prods[pid]["stock"] -= q

        nums = [_num(k) for k in data["orders"]]
        order_id = f"{PREFIX}-{max(nums + [1000]) + 1}"
        data["orders"][order_id] = {
            "stage": 0, "name": req.name.strip(), "phone": req.phone.strip(), "addr": req.addr.strip(),
            "items": items, "total": round(total, 2), "date": date.today().isoformat(),
        }
        _save(data)
    log.info("New order: %s (total %s)", order_id, total)
    return {"order_id": order_id, "total": round(total, 2)}


@router.get("/orders/{order_id}")
def track_order(order_id: str):
    with _lock:
        o = _load()["orders"].get(order_id.upper())
    if not o:
        raise HTTPException(status_code=404, detail="No order found with this number.")
    # ট্র্যাকিং পাবলিক, তাই নাম, ফোন আর ঠিকানা ইচ্ছা করেই বাদ রাখা হয়েছে
    return {
        "order_id": order_id.upper(), "stage": o["stage"], "status": STATUS_EN[o["stage"]],
        "items": [{"name": i["name"], "size": i["size"], "qty": i["qty"]} for i in o["items"]],
        "date": o["date"],
    }


# ---------------------------------------------------------
# শুধু অ্যাডমিনের জন্য
# ---------------------------------------------------------
@router.get("/admin/orders", dependencies=[Depends(require_admin)])
def admin_orders():
    with _lock:
        orders = _load()["orders"]
    rows = [{"order_id": k, **v} for k, v in orders.items()]
    rows.sort(key=lambda r: _num(r["order_id"]), reverse=True)
    return {"orders": rows}


@router.patch("/admin/orders/{order_id}", dependencies=[Depends(require_admin)])
def admin_set_stage(order_id: str, req: StagePatch):
    with _lock:
        data = _load()
        o = data["orders"].get(order_id.upper())
        if not o:
            raise HTTPException(status_code=404, detail="No order with this number.")
        o["stage"] = req.stage
        _save(data)
    return {"order_id": order_id.upper(), "stage": req.stage}


@router.patch("/admin/products/{product_id}", dependencies=[Depends(require_admin)])
def admin_edit_product(product_id: int, req: ProductPatch):
    with _lock:
        data = _load()
        p = next((x for x in data["products"] if x["id"] == product_id), None)
        if not p:
            raise HTTPException(status_code=404, detail="Product not found.")
        if req.price is not None:
            p["price"] = round(req.price, 2)
        if req.stock is not None:
            p["stock"] = req.stock
        _save(data)
    return p


# ---------------------------------------------------------
# চ্যাটবটের জন্য: প্রশ্নে অর্ডার নম্বর থাকলে আসল অর্ডার দেখে উত্তর
# প্রশ্ন বাংলায় হলে বাংলায়, নইলে ইংরেজিতে। কিছু না মিললে None (তখন সাধারণ নিয়মে ডকুমেন্ট থেকে উত্তর)।
# ---------------------------------------------------------
_ORDER_ID = re.compile(rf"(?<![A-Za-z0-9]){re.escape(PREFIX)}[-\s]?(\d{{3,6}})(?!\d)", re.I)
_ORDER_INTENT = re.compile(
    r"(অর্ডার|order|পার্সেল|parcel).*(কোথায়|কই|স্ট্যাটাস|ট্র্যাক|track|status|where)"
    r"|(কোথায়|কই|স্ট্যাটাস|ট্র্যাক|track|status|where).*(অর্ডার|order|পার্সেল|parcel)",
    re.I | re.S,
)
_BANGLA = re.compile(r"[\u0980-\u09FF]")


def order_reply(query: str) -> str | None:
    bn = bool(_BANGLA.search(query))
    sample = next(iter(STORE["orders"]))
    m = _ORDER_ID.search(query)
    if not m:
        if _ORDER_INTENT.search(query):
            return (f"অর্ডারের অবস্থা দেখতে আপনার অর্ডার নম্বরটা লিখুন (যেমন: {sample})।" if bn
                    else f"To check your order status, please type your order number (for example: {sample}).")
        return None

    order_id = f"{PREFIX}-{m.group(1)}"
    with _lock:
        o = _load()["orders"].get(order_id)
    if not o:
        return (f"দুঃখিত, {order_id} নম্বরে কোনো অর্ডার খুঁজে পাইনি। নম্বরটা আরেকবার দেখে নিন।" if bn
                else f"Sorry, I could not find an order with number {order_id}. Please check the number and try again.")

    items = ", ".join(f"{i['name']} ({i['size']}) x{i['qty']}" for i in o["items"])
    if bn:
        return f"আপনার অর্ডার {order_id}-এর অবস্থা: {STATUS_BN[o['stage']]}।\nপণ্য: {items}\nমোট: {fmt_money(o['total'])}"
    return f"Your order {order_id} status: {STATUS_EN[o['stage']]}.\nItems: {items}\nTotal: {fmt_money(o['total'])}"
