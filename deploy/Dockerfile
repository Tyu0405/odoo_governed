# Image cho Governed MCP server (sandbox & prod compose dung chung).
FROM python:3.12-slim

WORKDIR /app

# uv de cai dependencies da pin
RUN pip install --no-cache-dir uv

COPY pyproject.toml uv.lock README.md ./
COPY src ./src
COPY policies ./policies
COPY migrations ./migrations
COPY sandbox ./sandbox

RUN uv sync --frozen --no-dev

ENV PYTHONUNBUFFERED=1

# MCP_TRANSPORT quyet dinh stdio hay streamable-http
CMD ["uv", "run", "--no-dev", "odoo-gov", "serve", "--transport", "streamable-http"]
