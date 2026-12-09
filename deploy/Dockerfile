# Image cho Governed MCP server (sandbox & prod compose dung chung).
# Multi-stage: builder cai dependencies bang uv -> runtime image toi gian,
# khong co pip/uv/compiler. Base image pin theo patch version.

FROM python:3.12.15-slim-trixie AS builder

ENV UV_CACHE_DIR=/tmp/uv-cache
WORKDIR /app

# uv pin version - doc dependencies tu uv.lock (--frozen).
RUN pip install --no-cache-dir "uv==0.13.1"

COPY pyproject.toml uv.lock README.md ./
COPY src ./src

# Embedding mac dinh trong container la provider nhe (deterministic-fake).
# WITH_LOCAL_EMBED=true -> cai them onnxruntime/tokenizers/huggingface-hub
# de EMBEDDING_MODEL=bge-m3 chay duoc (image nang hon ~300MB).
ARG WITH_LOCAL_EMBED=false
RUN if [ "$WITH_LOCAL_EMBED" = "true" ]; then \
      uv sync --frozen --no-dev --extra local-embed; \
    else \
      uv sync --frozen --no-dev; \
    fi


FROM python:3.12.15-slim-trixie

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# uv sync cai project editable (pth tro vao /app/src) -> can src trong runtime.
COPY --from=builder /app/.venv /app/.venv
COPY src ./src
COPY policies ./policies
COPY migrations ./migrations
COPY sandbox ./sandbox
COPY deploy/entrypoint.mcp.sh /app/entrypoint.mcp.sh

# User khong root + thu muc cache HF cho bge-m3 (/data gan volume RW vi
# container chay read_only filesystem).
RUN groupadd --system app && useradd --system --gid app --uid 10001 --home-dir /app app \
    && mkdir -p /data/hf \
    && chown -R app:app /app /data \
    && chmod +x /app/entrypoint.mcp.sh
USER app

# Entrypoint: `odoo-gov migrate` (khi co DATABASE_URL) roi `odoo-gov serve`
ENTRYPOINT ["/app/entrypoint.mcp.sh"]
