"""
FastAPI দিয়ে RAG বটকে একটা ওয়েব API + সাধারণ চ্যাট UI বানানো হলো (#৪)।

চালানোর নিয়ম:
    uvicorn api:app --reload
তারপর ব্রাউজারে যান: http://127.0.0.1:8000

এই ফাইলে যোগ করা হয়েছে:
    - /ask   : মূল প্রশ্ন-উত্তর এন্ডপয়েন্ট
    - /health: সার্ভার বেঁচে আছে কিনা চেক করার এন্ডপয়েন্ট
    - সাধারণ in-memory rate limiting (#৮ — হঠাৎ বিল বেড়ে যাওয়া ঠেকাতে)
    - প্রতিটা রিকোয়েস্টের usage logging (#৮ — কে কতবার জিজ্ঞেস করলো তার ট্র্যাক)
"""

import os
import re
import time
import uuid
import json
import hmac
import threading
from collections import defaultdict, deque
from datetime import datetime
from zoneinfo import ZoneInfo

import faiss
import numpy as np
from fastapi import FastAPI, HTTPException, Request, UploadFile, File, Depends, Header
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.base import BaseHTTPMiddleware
from pydantic import BaseModel, Field

from rag_core import (
    logger, get_or_build_index, answer_query, sanitize_query,
    create_chat_session, RagSession, stream_answer_query,
    Chunk, DOCS_FOLDER, load_document, chunk_file, create_embeddings,
    save_vector_store,
)

app = FastAPI(title="RAG API")

# ---------------------------------------------------------
# #৫ CORS: ফ্রন্টেন্ড আলাদা ডোমেইনে থাকলেও কাজ করবে
# ---------------------------------------------------------
ALLOWED_ORIGINS = os.getenv("CORS_ORIGINS", "*").split(",")
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# #৫ Security Headers: প্রতিটা রেসপন্সে নিরাপত্তা হেডার যোগ
class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        # WIDGET_ORIGINS (e.g. "https://client.com,https://www.client.com") lets those sites show
        # the chat page inside their own pages. Every other page stays protected.
        allowed = [o.strip().rstrip("/") for o in os.getenv("WIDGET_ORIGINS", "").split(",") if o.strip()]
        if allowed and request.url.path == "/":
            response.headers["Content-Security-Policy"] = "frame-ancestors 'self' " + " ".join(allowed)
        else:
            response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

app.add_middleware(SecurityHeadersMiddleware)


# On Render every visitor arrives through a proxy, so rate limits would count everyone as one person.
# Cloudflare (in front of Render) puts the real address in CF-Connecting-IP. Only trusted on Render.
@app.middleware("http")
async def real_client_ip(request: Request, call_next):
    ip = request.headers.get("cf-connecting-ip")
    if ip and os.getenv("RENDER"):
        request.scope["client"] = (ip, 0)
    return await call_next(request)
from orders_api import router as orders_router, order_reply, _ORDER_ID, _EMAIL_IN_TEXT
app.include_router(orders_router)
app.mount("/static", StaticFiles(directory="static"), name="static")

# স্টার্টআপেই ইনডেক্স লোড/বানিয়ে মেমরিতে রাখা হয়, প্রতি রিকোয়েস্টে না
INDEX, CHUNKS = None, None

# #Conversation Memory: প্রতিটা ব্রাউজার সেশনের জন্য আলাদা chat history রাখা হয়।
# ছোট/মাঝারি ডেমোর জন্য এই in-memory dict যথেষ্ট; বড় স্কেলে (একাধিক সার্ভার
# ইনস্ট্যান্স) গেলে Redis-এর মতো শেয়ার্ড স্টোরে সরাতে হবে।
SESSIONS: dict[str, RagSession] = {}
SESSION_TTL = 60 * 30  # ৩০ মিনিট নিষ্ক্রিয় থাকলে সেশন মুছে ফেলা হয়
_session_last_used: dict[str, float] = {}


def _cleanup_expired_sessions():
    now = time.time()
    expired = [sid for sid, t in _session_last_used.items() if now - t > SESSION_TTL]
    for sid in expired:
        SESSIONS.pop(sid, None)
        _session_last_used.pop(sid, None)


@app.on_event("startup")
def startup():
    global INDEX, CHUNKS
    INDEX, CHUNKS = get_or_build_index()
    logger.info("🚀 API স্টার্টআপ সম্পন্ন, ইনডেক্স রেডি।")


# ---------------------------------------------------------
# #৮ সাধারণ Rate Limiting (per-IP, in-memory)
# প্রোডাকশনে বড় স্কেলে slowapi/Redis ব্যবহার করা ভালো, কিন্তু
# ছোট/মাঝারি ডেমোর জন্য এই সাধারণ token-bucket যথেষ্ট।
# ---------------------------------------------------------
RATE_LIMIT = 10          # প্রতি WINDOW সেকেন্ডে সর্বোচ্চ কতবার
RATE_WINDOW = 60
_request_log: dict[str, deque] = defaultdict(deque)


def check_rate_limit(client_ip: str):
    now = time.time()
    q = _request_log[client_ip]
    while q and now - q[0] > RATE_WINDOW:
        q.popleft()
    if len(q) >= RATE_LIMIT:
        raise HTTPException(status_code=429, detail="Too many requests. Please try again in a minute.")
    q.append(now)


class AskRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=1000)
    session_id: str | None = None  # #Conversation Memory: প্রথম রিকোয়েস্টে None, সার্ভার একটা বানিয়ে ফেরত দেয়


@app.get("/")
def serve_ui():
    return FileResponse("static/index.html")


@app.get("/report")
def serve_report():
    return FileResponse("static/report.html")


@app.get("/health")
def health():
    return {"status": "ok", "chunks_loaded": len(CHUNKS) if CHUNKS else 0, "active_sessions": len(SESSIONS)}


def _order_answer(session: RagSession, query: str) -> str | None:
    """Order questions are answered from store data: no Gemini call, and the email is never logged."""
    m = _ORDER_ID.search(query)
    if m:
        session.pending_order = f"ORD-{m.group(1)}"
    elif session.pending_order and _EMAIL_IN_TEXT.search(query):
        query = f"{session.pending_order} {query}"
    return order_reply(query)


def _remember(session: RagSession, question: str, answer: str):
    session.history = (session.history + [(question[:300], answer[:500])])[-6:]


@app.post("/ask")
def ask(req: AskRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    check_rate_limit(client_ip)

    query = sanitize_query(req.query)
    if not query:
        raise HTTPException(status_code=400, detail="Please type a question.")

    _cleanup_expired_sessions()

    # সেশন খুঁজে বের করা বা নতুন বানানো
    session_id = req.session_id
    if not session_id or session_id not in SESSIONS:
        session_id = str(uuid.uuid4())
        SESSIONS[session_id] = create_chat_session()
        logger.info(f"🆕 নতুন সেশন তৈরি হলো: {session_id[:8]}...")
    _session_last_used[session_id] = time.time()

    logger.info(f"📥 {'API'} request (session {session_id[:8]}): {_EMAIL_IN_TEXT.sub('[email]', query)[:80]}")

    try:
        session = SESSIONS[session_id]
        order = _order_answer(session, query)
        if order:
            _remember(session, query, order)
            return {"answer": order, "sources": [], "retrieved": [], "not_found": False, "session_id": session_id}
        result = answer_query(query, INDEX, CHUNKS, session=session)
        _remember(session, query, result.get("answer") or "")
        result["session_id"] = session_id
        if result.get("not_found"):
            _log_unanswered(query)
        return result
    except Exception as e:
        logger.exception(f"/ask এন্ডপয়েন্টে সমস্যা: {e}")
        raise HTTPException(status_code=500, detail="Sorry, something went wrong on the server.")


@app.post("/ask/stream")
def ask_stream(req: AskRequest, request: Request):
    """
    #Streaming Answer: উত্তর একসাথে না দিয়ে ধীরে ধীরে পাঠায়।
    প্রতিটা লাইন একটা JSON object (newline-delimited JSON) —
    {"type": "session", ...} → {"type": "chunk", "text": ...} (বহুবার) → {"type": "done", ...}
    """
    client_ip = request.client.host if request.client else "unknown"
    check_rate_limit(client_ip)

    query = sanitize_query(req.query)
    if not query:
        raise HTTPException(status_code=400, detail="Please type a question.")

    _cleanup_expired_sessions()

    session_id = req.session_id
    if not session_id or session_id not in SESSIONS:
        session_id = str(uuid.uuid4())
        SESSIONS[session_id] = create_chat_session()
        logger.info(f"🆕 নতুন সেশন তৈরি হলো (stream): {session_id[:8]}...")
    _session_last_used[session_id] = time.time()

    logger.info(f"📥 {'Stream'} request (session {session_id[:8]}): {_EMAIL_IN_TEXT.sub('[email]', query)[:80]}")

    def event_generator():
        yield json.dumps({"type": "session", "session_id": session_id}, ensure_ascii=False) + "\n"
        try:
            session = SESSIONS[session_id]
            order = _order_answer(session, query)
            if order:
                _remember(session, query, order)
                for ev in ({"type": "chunk", "text": order}, {"type": "done", "sources": [], "not_found": False}):
                    yield json.dumps(ev, ensure_ascii=False) + "\n"
                return
            answer = ""
            for event in stream_answer_query(query, INDEX, CHUNKS, session=session):
                if event.get("type") == "chunk":
                    answer += event["text"]
                elif event.get("type") == "done":
                    _remember(session, query, answer)
                yield json.dumps(event, ensure_ascii=False) + "\n"
                if event.get("type") == "done" and event.get("not_found"):
                    _log_unanswered(query)
        except Exception as e:
            logger.exception(f"/ask/stream এন্ডপয়েন্টে সমস্যা: {e}")
            yield json.dumps({"type": "error", "text": "Sorry, something went wrong on the server."}, ensure_ascii=False) + "\n"

    return StreamingResponse(event_generator(), media_type="application/x-ndjson")


@app.post("/reset")
def reset_session(req: dict):
    """ইউজার চাইলে সেশন রিসেট করে নতুন কথোপকথন শুরু করতে পারে।"""
    session_id = req.get("session_id")
    if session_id in SESSIONS:
        SESSIONS.pop(session_id, None)
        _session_last_used.pop(session_id, None)
    return {"status": "reset"}


# ---------------------------------------------------------
# #Document Management: ইনডেক্স করা ডকুমেন্টের তালিকা + নতুন ফাইল আপলোড
# (static/index.html আগে থেকেই /documents আর /upload কল করছিল)
# ---------------------------------------------------------
MAX_UPLOAD_BYTES = 50 * 1024 * 1024   # ৫০ MB
ALLOWED_EXTENSIONS = (".txt", ".pdf", ".docx")
_upload_lock = threading.Lock()       # একসাথে দুটো আপলোড ইনডেক্স বদলাতে পারবে না


def _safe_filename(raw_name: str) -> str:
    """পাথ-ট্র্যাভার্সাল ঠেকায়; বাংলা অক্ষর, ইংরেজি অক্ষর, সংখ্যা, স্পেস, '.', '-', '_' রাখে।"""
    name = os.path.basename((raw_name or "").replace("\\", "/"))
    name = re.sub(r"[^\w.\- \u0980-\u09FF]", "_", name).strip(" .")
    return name


@app.get("/documents")
def list_documents():
    counts: dict[str, int] = {}
    for c in (CHUNKS or []):
        counts[c.source] = counts.get(c.source, 0) + 1
    return {"documents": [{"name": n, "chunks": k} for n, k in counts.items()]}


def _add_document_atomically(path: str, filename: str) -> int:
    """
    নতুন ফাইলের চাঙ্ক বানিয়ে ইনডেক্সে যোগ করে, ডিস্কে সেভ করে, তারপর মেমরির INDEX/CHUNKS বদলায়।
    ইনডেক্সের একটা ক্লোনে কাজ করে শেষে রেফারেন্স বদলানো হয় — ফলে চলমান কোনো প্রশ্নের সার্চ
    (FAISS add/search একসাথে thread-safe না) মাঝপথে ভেঙে পড়ে না। CHUNKS আগে, INDEX পরে বদলানো
    হয়, তাই ইনডেক্স কখনোই এমন চাঙ্কের দিকে ইশারা করে না যেটা লিস্টে নেই।
    """
    global INDEX, CHUNKS
    text = load_document(path)
    texts = chunk_file(filename, text)
    if not texts:
        raise ValueError("No readable text found in this file (scanned PDFs have no text).")

    new_chunks = [Chunk(text=t, source=filename) for t in texts]
    embeddings = create_embeddings(texts)

    new_index = faiss.clone_index(INDEX)
    new_index.add(embeddings)
    all_chunks = CHUNKS + new_chunks

    save_vector_store(new_index, all_chunks)   # সেভ ব্যর্থ হলে এখানেই এক্সেপশন, মেমরি অক্ষত থাকে
    CHUNKS = all_chunks
    INDEX = new_index
    return len(new_chunks)


def _remove_document_atomically(filename: str) -> int:
    """
    #Document Delete: একটা ডকুমেন্টের সব চাঙ্ক ইনডেক্স থেকে সরায়।
    FAISS flat ইনডেক্স থেকে সরাসরি মোছা যায় না, তাই বাকি ভেক্টরগুলো (reconstruct করে, নতুন করে
    embed না করে — ফলে API খরচ নেই) দিয়ে নতুন ইনডেক্স বানানো হয়, ডিস্কে সেভ হয়, তারপর মেমরিতে বদলানো হয়।
    সেভ ব্যর্থ হলে এক্সেপশন উঠে যায় আর মেমরির INDEX/CHUNKS অক্ষত থাকে।
    """
    global INDEX, CHUNKS
    if INDEX.ntotal != len(CHUNKS):
        raise RuntimeError(f"ইনডেক্স ({INDEX.ntotal}) আর চাঙ্ক লিস্ট ({len(CHUNKS)}) মিলছে না — মোছা বন্ধ করা হলো।")

    keep = [i for i, c in enumerate(CHUNKS) if c.source != filename]
    removed = len(CHUNKS) - len(keep)

    new_index = faiss.IndexFlatIP(INDEX.d)
    if keep:
        vectors = INDEX.reconstruct_n(0, INDEX.ntotal)
        new_index.add(np.ascontiguousarray(vectors[keep], dtype="float32"))
    new_chunks = [CHUNKS[i] for i in keep]

    save_vector_store(new_index, new_chunks)
    # দুটো বদলের মাঝে মাইক্রোসেকেন্ডের একটা ফাঁক থাকে; ছোট/মাঝারি ডেমোর জন্য এটা গ্রহণযোগ্য
    CHUNKS = new_chunks
    INDEX = new_index
    return removed


# ---------------------------------------------------------
# Admin অথেন্টিকেশন: /upload আর DELETE /documents শুধু ADMIN_KEY জানা লোকের জন্য
# ক্লায়েন্ট হেডার পাঠায়:  X-Admin-Key: <আপনার ADMIN_KEY>
# ADMIN_KEY সেট না থাকলে দুটো এন্ডপয়েন্টই বন্ধ (fail closed), যাতে ভুল করে খোলা না থাকে।
# ---------------------------------------------------------
ADMIN_KEY = os.getenv("ADMIN_KEY", "")


def require_admin(request: Request, x_admin_key: str = Header(default="")):
    client_ip = request.client.host if request.client else "unknown"
    if not ADMIN_KEY:
        logger.error("ADMIN_KEY সেট করা নেই — আপলোড/ডিলিট বন্ধ রাখা হলো।")
        raise HTTPException(status_code=503, detail="ADMIN_KEY is not set on the server, so this action is disabled.")
    if not hmac.compare_digest(x_admin_key.encode("utf-8"), ADMIN_KEY.encode("utf-8")):
        logger.warning(f"🚫 ভুল/খালি admin key ({request.method} {request.url.path}) IP: {client_ip}")
        check_rate_limit(client_ip)  # ভুল চেষ্টা বেশি হলে 429 — key আন্দাজ করা কঠিন করে
        raise HTTPException(status_code=401, detail="Not allowed. Please enter the correct admin key.")


@app.delete("/documents/{filename:path}", dependencies=[Depends(require_admin)])
def delete_document(filename: str, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    check_rate_limit(client_ip)

    with _upload_lock:
        if not any(c.source == filename for c in CHUNKS):
            raise HTTPException(status_code=404, detail=f"No indexed document named '{filename}'.")

        try:
            removed = _remove_document_atomically(filename)
        except Exception as e:
            logger.exception(f"/documents DELETE এন্ডপয়েন্টে সমস্যা ({filename}): {e}")
            raise HTTPException(status_code=500, detail="Could not delete the document.")

        # docs/ ফোল্ডার থেকেও ফাইলটা সরানো হয়, নইলে সার্ভার রিস্টার্টে ইনডেক্স নতুন করে বানালে ফিরে আসত
        docs_root = os.path.realpath(DOCS_FOLDER)
        path = os.path.realpath(os.path.join(DOCS_FOLDER, os.path.basename(filename)))
        if os.path.dirname(path) == docs_root:
            _remove_quietly(path)

    logger.info(f"🗑️ ডকুমেন্ট মোছা হলো: {filename} ({removed}টা চাঙ্ক সরানো, বাকি {len(CHUNKS)}টা)")
    return {"deleted": filename, "chunks_removed": removed, "total_chunks": len(CHUNKS)}


@app.post("/upload", dependencies=[Depends(require_admin)])
def upload_document(request: Request, file: UploadFile = File(...)):
    client_ip = request.client.host if request.client else "unknown"
    check_rate_limit(client_ip)

    filename = _safe_filename(file.filename)
    if not filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(status_code=400, detail="Only .txt, .pdf or .docx files can be uploaded.")

    data = file.file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=f"File is too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB).")
    if not data:
        raise HTTPException(status_code=400, detail="The file is empty.")

    with _upload_lock:
        if any(c.source == filename for c in CHUNKS):
            raise HTTPException(status_code=409, detail=f"'{filename}' is already indexed. Rename the file and try again.")

        os.makedirs(DOCS_FOLDER, exist_ok=True)
        path = os.path.join(DOCS_FOLDER, filename)
        with open(path, "wb") as f:
            f.write(data)

        try:
            n = _add_document_atomically(path, filename)
        except (ValueError, UnicodeDecodeError) as e:
            _remove_quietly(path)
            msg = "Please save the text file as UTF-8 and try again." if isinstance(e, UnicodeDecodeError) else str(e)
            raise HTTPException(status_code=422, detail=msg)
        except Exception as e:
            _remove_quietly(path)
            logger.exception(f"/upload এন্ডপয়েন্টে সমস্যা ({filename}): {e}")
            raise HTTPException(status_code=500, detail="Could not index the document.")

    logger.info(f"📤 আপলোড সম্পন্ন: {filename} ({n}টা চাঙ্ক, মোট {len(CHUNKS)}টা)")
    return {"filename": filename, "chunks_added": n, "total_chunks": len(CHUNKS)}


def _remove_quietly(path: str):
    try:
        os.remove(path)
    except OSError:
        pass


# ---------------------------------------------------------
# #Handoff: বট উত্তর দিতে না পারলে কাস্টমার ফোন নম্বর রেখে যায়, দোকানের লোক পরে যোগাযোগ করে।
# ডেটা handoffs.json ফাইলে জমা হয় (DATA_DIR env দিলে সেই ফোল্ডারে)।
# ---------------------------------------------------------
HANDOFF_FILE = os.path.join(os.getenv("DATA_DIR", "."), "handoffs.json")
_handoff_lock = threading.Lock()
_PHONE_OK = re.compile(r"^[0-9+\-\s()]{6,20}$")
_EMAIL_OK = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class HandoffRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    phone: str = Field(..., min_length=6, max_length=100)
    session_id: str | None = None


def _read_handoffs() -> list:
    if not os.path.exists(HANDOFF_FILE):
        return []
    try:
        with open(HANDOFF_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        logger.exception("handoffs.json পড়তে সমস্যা, খালি তালিকা ধরা হলো")
        return []


@app.post("/handoff")
def create_handoff(req: HandoffRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    check_rate_limit(client_ip)

    # বাংলা সংখ্যা (০১৭১...) লিখলেও চলবে: ইংরেজি সংখ্যায় বদলে নেওয়া হয়
    phone = req.phone.strip().translate(str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789"))
    is_email = bool(_EMAIL_OK.match(phone))
    is_phone = bool(_PHONE_OK.match(phone)) and sum(ch.isdigit() for ch in phone) >= 6
    if not (is_email or is_phone):
        raise HTTPException(status_code=400, detail="That does not look like a valid email or phone number. Please check and try again.")

    with _handoff_lock:
        items = _read_handoffs()
        items.append({
            "id": len(items) + 1,
            "question": sanitize_query(req.question),
            "phone": phone,
            "summary": _summary(SESSIONS[req.session_id].history) if req.session_id in SESSIONS else "",
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "done": False,
        })
        tmp = HANDOFF_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=1)
        os.replace(tmp, HANDOFF_FILE)  # মাঝপথে বন্ধ হলেও ফাইল নষ্ট হয় না
    logger.info(f"📞 নতুন handoff অনুরোধ (#{len(items)})")
    return {"status": "saved"}


@app.get("/admin/handoffs", dependencies=[Depends(require_admin)])
def list_handoffs():
    with _handoff_lock:
        items = _read_handoffs()
    return {"handoffs": list(reversed(items))}


# ---------------------------------------------------------
# #Report: দোকানদারের রিপোর্ট পেজের জন্য
#   - ফোন অনুরোধে "যোগাযোগ হয়েছে" চিহ্ন দেওয়া
#   - বট যে প্রশ্নের উত্তর দিতে পারেনি তার খাতা (unanswered.json) — ফোন নম্বর ছাড়াই
# ---------------------------------------------------------
UNANSWERED_FILE = os.path.join(os.getenv("DATA_DIR", "."), "unanswered.json")
MAX_UNANSWERED = 500          # ফাইল যেন অসীম বড় না হয়, তাই পুরনোগুলো বাদ পড়ে
_unanswered_lock = threading.Lock()


class HandoffPatch(BaseModel):
    done: bool


def _write_json_atomic(path: str, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_unanswered() -> list:
    if not os.path.exists(UNANSWERED_FILE):
        return []
    try:
        with open(UNANSWERED_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        logger.exception("unanswered.json পড়তে সমস্যা, খালি তালিকা ধরা হলো")
        return []


def _log_unanswered(question: str):
    """একই প্রশ্ন আবার এলে নতুন সারি না বানিয়ে গুনতি বাড়ায়। এখানে ব্যর্থ হলে চ্যাট যেন না থামে।"""
    try:
        q = sanitize_query(question)
        key = " ".join(q.lower().split())
        if not key:
            return
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        with _unanswered_lock:
            items = _read_unanswered()
            hit = next((it for it in items if " ".join(it["question"].lower().split()) == key), None)
            if hit:
                hit["count"] += 1
                hit["last"] = now
            else:
                next_id = max([it["id"] for it in items] + [0]) + 1
                items.append({"id": next_id, "question": q, "count": 1, "first": now, "last": now})
                items = items[-MAX_UNANSWERED:]
            _write_json_atomic(UNANSWERED_FILE, items)
    except Exception:
        logger.exception("unanswered খাতায় লিখতে সমস্যা (চ্যাট চলছে)")


@app.patch("/admin/handoffs/{handoff_id}", dependencies=[Depends(require_admin)])
def update_handoff(handoff_id: int, req: HandoffPatch):
    with _handoff_lock:
        items = _read_handoffs()
        item = next((x for x in items if x.get("id") == handoff_id), None)
        if not item:
            raise HTTPException(status_code=404, detail="Request not found.")
        item["done"] = req.done
        _write_json_atomic(HANDOFF_FILE, items)
    return item


@app.get("/admin/unanswered", dependencies=[Depends(require_admin)])
def list_unanswered():
    with _unanswered_lock:
        items = _read_unanswered()
    items.sort(key=lambda x: (x["count"], x["last"]), reverse=True)
    return {"unanswered": items}


@app.delete("/admin/unanswered/{item_id}", dependencies=[Depends(require_admin)])
def delete_unanswered(item_id: int):
    with _unanswered_lock:
        items = _read_unanswered()
        left = [x for x in items if x.get("id") != item_id]
        if len(left) == len(items):
            raise HTTPException(status_code=404, detail="Question not found.")
        _write_json_atomic(UNANSWERED_FILE, left)
    return {"deleted": item_id}


# ---------------------------------------------------------
# কাজ ২: 👍/👎 Feedback System
# ---------------------------------------------------------
FEEDBACK_FILE = os.path.join(os.getenv("DATA_DIR", "."), "feedback.json")
_feedback_lock = threading.Lock()
MAX_FEEDBACK = 2000


class FeedbackRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=1000)
    answer_preview: str = Field("", max_length=500)
    rating: str = Field(..., pattern=r"^(up|down)$")
    comment: str = Field("", max_length=500)
    session_id: str | None = None


def _read_feedback() -> list:
    if not os.path.exists(FEEDBACK_FILE):
        return []
    try:
        with open(FEEDBACK_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        logger.exception("feedback.json পড়তে সমস্যা")
        return []


@app.post("/feedback")
def submit_feedback(req: FeedbackRequest, request: Request):
    client_ip = request.client.host if request.client else "unknown"
    check_rate_limit(client_ip)

    try:
        with _feedback_lock:
            items = _read_feedback()
            next_id = max([it.get("id", 0) for it in items] + [0]) + 1
            items.append({
                "id": next_id,
                "question": sanitize_query(req.question),
                "answer_preview": req.answer_preview[:500],
                "rating": req.rating,
                "comment": req.comment.strip()[:500],
                "session_id": req.session_id,
                "time": time.strftime("%Y-%m-%d %H:%M:%S"),
                "ip": client_ip,
            })
            items = items[-MAX_FEEDBACK:]
            _write_json_atomic(FEEDBACK_FILE, items)
        logger.info(f"{'👍' if req.rating == 'up' else '👎'} Feedback #{next_id}")
        return {"status": "saved", "id": next_id}
    except Exception:
        logger.exception("Feedback সেভ করতে সমস্যা")
        raise HTTPException(status_code=500, detail="Could not save feedback.")


@app.get("/admin/feedback", dependencies=[Depends(require_admin)])
def list_feedback():
    with _feedback_lock:
        items = _read_feedback()
    items.sort(key=lambda x: x.get("time", ""), reverse=True)
    total = len(items)
    up = sum(1 for x in items if x.get("rating") == "up")
    down = total - up
    return {"feedback": items, "total": total, "up": up, "down": down}


# ---------------------------------------------------------
# কাজ ৮: Business Hours Awareness
# ---------------------------------------------------------
# docs/05-faq.txt: Monday-Friday, 9:00 AM-6:00 PM Eastern Time
BIZ_TIMEZONE = ZoneInfo("America/New_York")


def _is_business_hours() -> bool:
    now = datetime.now(BIZ_TIMEZONE)
    return now.weekday() < 5 and 9 <= now.hour < 18


@app.get("/business-hours")
def business_hours():
    is_open = _is_business_hours()
    return {
        "is_open": is_open,
        "message": ("Support team hours: open now (Mon-Fri, 9 AM-6 PM ET)." if is_open else
                    "Support team is offline (Mon-Fri, 9 AM-6 PM ET). The assistant can still help."),
    }


# ---------------------------------------------------------
# কাজ ১০: Conversation Summary for Handoff
# ---------------------------------------------------------
@app.get("/conversation-summary/{session_id}", dependencies=[Depends(require_admin)])
def get_conversation_summary(session_id: str):
    session = SESSIONS.get(session_id)
    history = session.history if session else []
    return {"summary": _summary(history), "turns": len(history)}


def _summary(history: list) -> str:
    return "\n".join(f"Customer: {q}\nBot: {a}" for q, a in history[-3:])


# ---------------------------------------------------------
# কাজ ৬: Smart Analytics Dashboard — অতিরিক্ত stats endpoint
# ---------------------------------------------------------
@app.get("/admin/stats", dependencies=[Depends(require_admin)])
def admin_stats():
    """দোকানদারের জন্য সব গুরুত্বপূর্ণ সংখ্যা একসাথে।"""
    with _feedback_lock:
        fb = _read_feedback()
    with _unanswered_lock:
        unans = _read_unanswered()
    with _handoff_lock:
        hands = _read_handoffs()

    fb_up = sum(1 for x in fb if x.get("rating") == "up")
    fb_down = len(fb) - fb_up
    pending_handoffs = sum(1 for x in hands if not x.get("done"))

    # আজকের feedback/handoff count
    today = time.strftime("%Y-%m-%d")
    today_fb = sum(1 for x in fb if x.get("time", "").startswith(today))
    today_handoffs = sum(1 for x in hands if x.get("time", "").startswith(today))

    return {
        "feedback": {"total": len(fb), "up": fb_up, "down": fb_down, "today": today_fb,
                      "satisfaction_pct": round(fb_up * 100 / len(fb)) if fb else 0},
        "unanswered": {"total": len(unans), "top_5": sorted(unans, key=lambda x: x.get("count", 0), reverse=True)[:5]},
        "handoffs": {"total": len(hands), "pending": pending_handoffs, "today": today_handoffs},
        "active_sessions": len(SESSIONS),
        "chunks_loaded": len(CHUNKS) if CHUNKS else 0,
        "business_hours": _is_business_hours(),
    }
