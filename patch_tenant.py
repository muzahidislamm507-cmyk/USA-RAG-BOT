"""
দুই দোকানের ডেটা মিশে যাওয়া আটকানোর এককালীন স্ক্রিপ্ট (rag_core.py আর api.py বদলায়)।

চালানোর নিয়ম (এই ফোল্ডারে config.py আগে থেকেই থাকতে হবে):
    python patch_tenant.py
পুরোনো ফাইলের কপি .bak নামে থাকবে। আবার চালালে কিছু বদলাবে না।

যা বদলায়:
  1. ইনডেক্স/চাঙ্ক/লগ ফাইলের নামে দোকানের নাম যোগ (vector_store_pureglow.index ...)
  2. ইনডেক্সের সাথে ডকুমেন্টের "ফিঙ্গারপ্রিন্ট" রাখা: docs বা দোকান বদলালে ইনডেক্স নিজে নতুন করে বানায়
  3. handoffs / feedback / unanswered ফাইলের নামেও দোকানের নাম যোগ
  4. ডকুমেন্ট মুছলে ফিঙ্গারপ্রিন্ট আপডেট
"""
import re
import shutil
import sys

NEW_FUNCS = '''# ---------------------------------------------------------
# #Tenant Safety: ইনডেক্স ঠিক এই দোকানের এই ডকুমেন্টগুলো থেকেই বানানো কিনা যাচাই
# ---------------------------------------------------------
_DOC_PATTERNS = ("*.txt", "*.pdf", "*.docx")


def docs_fingerprint(folder: str = DOCS_FOLDER) -> str:
    """দোকানের নাম + এমবেডিং মডেল + চাঙ্ক সেটিং + chunker.py + docs ফোল্ডারের সব ফাইলের হিসাব (hash)।"""
    h = hashlib.sha256()
    h.update(f"{TENANT}|{EMBEDDING_MODEL}|{CHUNK_SIZE}|{CHUNK_OVERLAP}".encode("utf-8"))
    try:
        h.update(Path(__file__).with_name("chunker.py").read_bytes())
    except OSError:
        pass
    paths = []
    for pat in _DOC_PATTERNS:
        paths += glob.glob(os.path.join(folder, pat))
    for fp in sorted(set(paths)):
        h.update(os.path.basename(fp).encode("utf-8"))
        with open(fp, "rb") as f:
            h.update(f.read())
    return h.hexdigest()


def write_index_meta():
    """ইনডেক্স সেভ করার পর ফিঙ্গারপ্রিন্ট লিখে রাখে।"""
    try:
        tmp = META_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"tenant": TENANT, "fingerprint": docs_fingerprint()}, f)
        os.replace(tmp, META_PATH)
    except Exception:
        logger.exception("index meta লিখতে সমস্যা (পরের স্টার্টে ইনডেক্স নতুন করে বানানো হতে পারে)")


def _index_is_fresh(index, chunks) -> bool:
    try:
        if index.ntotal != len(chunks):
            logger.warning("ইনডেক্স আর চাঙ্ক লিস্টের সংখ্যা মিলছে না, নতুন করে বানানো হবে।")
            return False
        with open(META_PATH, encoding="utf-8") as f:
            meta = json.load(f)
    except Exception:
        logger.warning("index meta পাওয়া যায়নি, নিরাপদ থাকতে ইনডেক্স নতুন করে বানানো হবে।")
        return False
    if meta.get("tenant") != TENANT:
        logger.warning("ইনডেক্সটা অন্য দোকানের, নতুন করে বানানো হবে।")
        return False
    if meta.get("fingerprint") != docs_fingerprint():
        logger.warning("docs/ ফোল্ডার বদলে গেছে, ইনডেক্স নতুন করে বানানো হবে।")
        return False
    return True


def get_or_build_index():
    """সেভ করা ইনডেক্স ঠিক আছে কিনা দেখে লোড করে; ঠিক না থাকলে docs/ ফোল্ডার থেকে নতুন করে বানায়।"""
    index, chunks = load_vector_store()
    if index is not None and not _index_is_fresh(index, chunks):
        index, chunks = None, None
    if index is None:
        logger.info("📄 docs/ ফোল্ডার থেকে নতুন করে ইনডেক্স বানানো হচ্ছে...")
        index, chunks = build_index_from_folder()
        save_vector_store(index, chunks)
    return index, chunks
'''


def read(f):
    try:
        return open(f, encoding="utf-8").read()
    except FileNotFoundError:
        sys.exit(f"{f} পাওয়া যায়নি। এই স্ক্রিপ্ট api.py-এর ফোল্ডারে রেখে চালান।")


def write(f, s):
    shutil.copyfile(f, f + ".bak")
    open(f, "w", encoding="utf-8", newline="").write(s)


def rep(s, old, new, label):
    if s.count(old) != 1:
        sys.exit(f"'{label}' অংশটা ঠিক একবার পাওয়া যায়নি, তাই কিছু বদলানো হয়নি। আমাকে জানান।")
    return s.replace(old, new, 1)


# ---------------- rag_core.py ----------------
r = read("rag_core.py")
if "docs_fingerprint" in r:
    print("rag_core.py: আগেই বদলানো আছে")
else:
    r = rep(r, "import pickle\n", "import pickle\nimport json\nimport hashlib\n", "import pickle")
    r = rep(r, "from chunker import chunk_document\n",
            "from chunker import chunk_document\nfrom config import TENANT, data_file\n", "chunker import")
    r = rep(r, 'logging.FileHandler("rag_pipeline.log", encoding="utf-8")',
            'logging.FileHandler(data_file("rag_pipeline", "log"), encoding="utf-8")', "log file")
    r = rep(r, 'INDEX_PATH = "vector_store.index"', 'INDEX_PATH = data_file("vector_store", "index")', "INDEX_PATH")
    r = rep(r, 'CHUNKS_PATH = "chunks.pkl"',
            'CHUNKS_PATH = data_file("chunks", "pkl")\nMETA_PATH = data_file("index_meta", "json")', "CHUNKS_PATH")
    r = rep(r, 'logger.info(f"💾 ইনডেক্স সেভ হলো: {index_path} ({len(chunks)}টা চাঙ্ক)")',
            'logger.info(f"💾 ইনডেক্স সেভ হলো: {index_path} ({len(chunks)}টা চাঙ্ক)")\n        write_index_meta()',
            "save logger")
    new, n = re.subn(r"def get_or_build_index\(\):.*\Z", lambda m: NEW_FUNCS, r, count=1, flags=re.S)
    if n != 1:
        sys.exit("rag_core.py-তে get_or_build_index পাওয়া যায়নি। আমাকে জানান।")
    write("rag_core.py", new)
    print("rag_core.py: বদলানো হয়েছে")

# ---------------- api.py ----------------
a = read("api.py")
if "write_index_meta" in a:
    print("api.py: আগেই বদলানো আছে")
else:
    a = rep(a, "    save_vector_store,\n)\n",
            "    save_vector_store, write_index_meta,\n)\nfrom config import data_file\n", "rag_core import")
    for stem, var in (("handoffs", "HANDOFF_FILE"), ("unanswered", "UNANSWERED_FILE"), ("feedback", "FEEDBACK_FILE")):
        a = rep(a, f'{var} = os.path.join(os.getenv("DATA_DIR", "."), "{stem}.json")',
                f'{var} = data_file("{stem}", "json")', var)
    a = rep(a, '            _remove_quietly(path)\n\n    logger.info(f"🗑️',
            '            _remove_quietly(path)\n        write_index_meta()\n\n    logger.info(f"🗑️', "delete block")
    write("api.py", a)
    print("api.py: বদলানো হয়েছে")
print("শেষ।")
