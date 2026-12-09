# Image cho Governed MCP server (sandbox & prod compose dung chung).
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    UV_CACHE_DIR=/tmp/uv-cache \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

# uv de cai dependencies da pin
RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY policies ./policies
COPY migrations ./migrations
COPY sandbox ./sandbox
COPY deploy/entrypoint.mcp.sh /app/entrypoint.mcp.sh

# Embedding mac dinh trong container la provider nhe (deterministic-fake).
# WITH_LOCAL_EMBED=true -> cai them onnxruntime/tokenizers/huggingface-hub
# de EMBEDDING_MODEL=bge-m3 chay duoc (image nang hon ~300MB).
ARG WITH_LOCAL_EMBED=false
RUN if [ "$WITH_LOCAL_EMBED" = "true" ]; then \
      uv sync --frozen --no-dev --extra local-embed; \
    else \
      uv sync --frozen --no-dev; \
    fi \
    && chmod +x /app/entrypoint.mcp.sh

# User khong root + thu muc cache HF cho bge-m3
RUN groupadd --system app && useradd --system --gid app --uid 10001 --home-dir /app app \
    && mkdir -p /data/hf \
    && chown -R app:app /app /data
USER app

# Entrypoint: `odoo-gov migrate` (khi co DATABASE_URL) roi `odoo-gov serve`
ENTRYPOINT ["/app/entrypoint.mcp.sh"]
