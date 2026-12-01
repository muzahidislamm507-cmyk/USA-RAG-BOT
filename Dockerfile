# ---------- Stage 1: Builder ----------
FROM python:3.12-slim AS builder
WORKDIR /build
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc g++ && \
    rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# ---------- Stage 2: Runtime ----------
FROM python:3.12-slim AS runtime
LABEL maintainer="muzahid"
RUN groupadd -r appuser && useradd -r -g appuser -d /app -s /sbin/nologin appuser
WORKDIR /app
COPY --from=builder /install /usr/local

COPY api.py rag_core.py chunker.py orders_api.py config.py docgen.py eval.py ./
COPY tenants/ ./tenants/
COPY static/ ./static/
COPY docs/ ./docs/

# কোন দোকান চলবে: Render-এ TENANT environment variable দিন (urbanwear বা pureglow)
ENV TENANT=urbanwear
# অর্ডার, ইনডেক্স, feedback ইত্যাদি এই ফোল্ডারে থাকে (Render-এর persistent disk এখানেই বসে)
ENV DATA_DIR=/app/data
RUN mkdir -p /app/data && chown -R appuser:appuser /app
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=10s --start-period=40s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/health')" || exit 1
ENV PORT=8000
# প্রতিবার চালুর সময় এই দোকানের store.yaml থেকে docs/ বানানো হয়, তাই ভুল দোকানের docs থাকার উপায় নেই
CMD python docgen.py && uvicorn api:app --host 0.0.0.0 --port ${PORT}
