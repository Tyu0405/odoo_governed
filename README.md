# odoo_governed

**Governed MCP Server** — lớp trung gian duy nhất giữa AI Agent và ERP Odoo 19,
để Agent có thể đọc dữ liệu và tạo chứng từ **ở chế độ nháp (draft)** một cách
có kiểm soát, có audit và luôn cần con người duyệt trước khi hạch toán.

## Dự án là gì

Server này cung cấp 3 năng lực chính:

- **Document-to-Draft:** hóa đơn đầu vào → Vendor Bill nháp; email/file RFQ →
  Lead hoặc Quotation nháp trong Odoo. Pipeline có bóc tách có cấu trúc, kiểm
  tra toán học (tổng dòng/subtotal/tổng cộng), đối chiếu đối tác/SKU và gắn cờ
  khi cần triage — **chỉ tạo nháp, không bao giờ post/confirm**.
- **Hybrid RAG có trích dẫn:** truy vấn tài liệu nội bộ (SOP, chính sách, hợp
  đồng) bằng pgvector (vector HNSW + full-text search + RRF), bắt buộc trả về
  citation tới nguồn, và áp **RBAC Security Trimming ngay tầng SQL** — chunk
  vượt quyền không bao giờ rời khỏi database.
- **Lớp MCP có guardrail:** pipeline mỗi lời gọi tool đi qua
  auth → kill switch → policy → rate limit → tool → audit. Audit Log append-only
  (partition theo tháng, tự động redact secret) và Kill Switch 3 mức
  (per-tool / global read-only / full shutdown) fail-closed.

## Nguyên tắc an toàn chính

- **Không có tool nguy hiểm:** `post`, `confirm`, `unlink`, `payment`, gửi
  email, `execute_kw` generic... bị cấm tuyệt đối ở cả tầng allowlist lẫn
  registry — không có cách nào gọi được.
- **Fail-closed:** mọi lỗi ở policy store, kill switch store hay config đều chặn
  request thay vì cho qua.
- **Tách `prod`/`sandbox` tuyệt đối:** startup handshake đối chiếu `APP_ENV`,
  `EXPECTED_ODOO_DB` và marker `governed.env` trên Odoo; lệch một điều kiện là
  `ENV_MISMATCH_FATAL` và thoát. `demo seed`/`demo reset` bị khóa cứng ngoài
  sandbox (`APP_ENV=sandbox` + `PROD_LOCK` tắt + Odoo báo `sandbox`).
- **Egress có kiểm soát:** `DATA_EGRESS_POLICY=local_only` chặn mọi outbound
  tới domain LLM/embedding cloud; `cloud_zdr` chỉ cho endpoint đã khai báo.

## Hiện trạng (Phase 1)

MCP server nói chuyện được với **Odoo 19 thật** trong sandbox Docker qua
JSON-2 API bằng service user ít quyền `svc_odoo_governed`; RAG + ingestion
chạy end-to-end trên pgvector thật. Lint/type/test xanh. Theo module trong
`src/odoo_governed/`:

- `config.py` — pydantic-settings: `APP_ENV`, `EXPECTED_ODOO_DB`,
  `DATA_EGRESS_POLICY`, `PROD_LOCK`; không có default nào trỏ vào prod thật.
- `server/` — FastMCP app 2 transport (`stdio`, `streamable-http` + `/healthz`),
  `GovernedKernel` pipeline, tool contracts đầy đủ + `FORBIDDEN_TOOL_NAMES`,
  handlers, ingestion job store.
- `auth/` — Scoped API Key (lưu SHA-256, không plaintext), `CallerContext`,
  admin key riêng.
- `policy/` — engine đọc `policies/policy.yaml` (role × tool × env, field
  redaction), rate limit 2 tier, kill switch 3 mức.
- `audit/` — audit logger append-only + redactor che secret trước khi ghi.
- `adapters/odoo/` — `Json2Transport` chạy JSON-2 thật (`POST
  /json/2/<model>/<method>`, body kwargs phẳng + `ids`/`context`, bearer API
  key + `X-Odoo-Database`, retry chỉ cho đọc idempotent), `OdooAdapter` đối
  chiếu thật vendor (vat→email→name), contact (email→phone→name), product
  (SKU→name), verify tồn kho; allowlist cứng model/method/field, `env_guard`
  startup handshake đọc marker `governed.env` thật.
- `addons/governed_service/` — addon Odoo nhỏ mount vào sandbox: nhóm
  `group_governed_service` (không imply nhóm chức năng), `ir.model.access.csv`
  theo SRS 7.1, `ir.rule` ép draft-only/`ai-draft`/no-unlink/create-only,
  tag `crm.tag` `ai-draft`, user `svc_odoo_governed`, test
  `--test-tags governed_service`
  (10 test pass trên Odoo 19).
- `rag/` — chunking, `EmbeddingProvider` (default `deterministic-fake` cho
  CI; `bge-m3` local qua ONNX Runtime khi `EMBEDDING_MODEL=bge-m3`, cần
  `uv sync --extra local-embed`; `local_only` chặn provider cloud), SQL
  hybrid retrieval (HNSW + FTS + RRF + RBAC pre-filter), `CitationVerifier`
  (mặc định bắt buộc ≥ 1 citation cho answer không abstain), `RagService`
  (retrieve → citation → abstain), `RagStore`
  (in-memory + `PostgresRagStore`), `ingest` (idempotent theo SHA-256 nội
  dung, ghi doc+chunks atomic trong 1 transaction, `reindex` khi đổi model;
  nhan quyền chỉ đọc từ header/sidecar — `sop` không khai báo mặc định
  public, doc_type khác fail-closed `restricted` cho finance/admin).
- `extract/` — schema `VendorBillExtraction`/`RfqExtraction` (Pydantic strict),
  math check theo currency, scanner chống prompt injection.
- `egress/` — `EgressFilter` thi hành `DATA_EGRESS_POLICY`.
- `store/`, `db/` — Postgres stores (psycopg 3) + runner `migrations/*.sql`.
- `cli/` — `odoo-gov`: `migrate`, `serve`, `keys`, `killswitch`, `demo`,
  `rag ingest|reindex|stats`, `ingest` (file → bóc tách → math check →
  idempotency → draft qua kernel);
  `demo seed` provision thật (compose up → `odoo -i governed_service` →
  `odoo shell` seed_svc/key/partners/products/stock → ghi
  `deploy/.env.sandbox`), `demo reset` xóa bản ghi AI + upsert lại (~4s),
  cả hai idempotent và khóa cứng chỉ trên sandbox local.

Test: `tests/unit/` + `tests/safety/` (đặt tên theo mã `TC-SEC-*`, `TC-ENV-*`),
chạy trên CI kèm job Postgres/pgvector thật.

### Chưa làm / còn là stub

- `hybrid_rag_query` đã nối retriever + `CitationVerifier` (answer kèm
  `[DOC: ...]` hoặc abstain `INSUFFICIENT_EVIDENCE`; RBAC lọc ngay tầng SQL),
  còn `include_odoo_live` (join dữ liệu Odoo live) là stub → trả warning.
- **Extractor LLM thật chưa chọn**: hiện chỉ có `FakeExtractor` đọc fixture;
  `extract_and_create_draft_*` dùng được trong demo với file JSON theo schema;
  embedding cloud (`cloud:<vendor>:<model>`) chỉ đi qua `EgressFilter`, chưa
  triển khai gọi thật.
- `LegacyTransport` (Odoo 17/18 XML-RPC) chỉ là placeholder.
- Service `mcp` trong compose sandbox chưa build/verify (đã chạy server trên
  host trỏ vào Odoo container).

### Ghi chú bảo mật (đã kiểm chứng trên Odoo 19)

- `svc_odoo_governed` KHÔNG thuộc nhóm Billing/Sales: `action_post`,
  `action_confirm`, `unlink`, write partner/config/user đều bị Odoo chặn
  (AccessError → server map `POLICY_VIOLATION`). Caveat cũ "record rule không
  chặn chuyển trạng thái" không còn đúng trên Odoo 19 vì svc thiếu group
  pháp lý — lớp chặn chính vẫn là tool/method allowlist của server.
- `crm.lead` do svc tạo bắt buộc có tag `ai-draft` (record rule); lead không
  tag không sửa/xóa được bởi svc.
- `ir.attachment`/`mail.message`: svc chỉ create (message chỉ khi
  `partner_ids` rỗng = không gửi email).

### Lộ trình ngắn

- **Phase 1:** Odoo 19 JSON-2 thật trong sandbox + addon least-privilege +
  `demo seed/reset` ghi dữ liệu thật + pipeline RAG + ingestion end-to-end
  trên pgvector — xong cả hai phần, còn ghép lại vào một demo chung.
- **Phase 2:** chọn & tích hợp LLM extractor (tôn trọng `DATA_EGRESS_POLICY`),
  audit export/archive, chuẩn bị deploy prod.
- **Phase 3+:** hardening cho production, mở rộng transport cho phiên bản Odoo
  cũ nếu cần.

## Cấu trúc thư mục

```text
├── src/odoo_governed/
│   ├── config.py          # pydantic-settings
│   ├── server/            # FastMCP app, kernel pipeline, contracts, handlers, jobs
│   ├── auth/              # Scoped API Key (SHA-256), CallerContext
│   ├── policy/            # RBAC policy.yaml, rate limit, kill switch 3 mức
│   ├── audit/             # append-only audit logger + secret redactor
│   ├── adapters/odoo/     # Odoo 19 JSON-2 client, allowlist, env handshake
│   ├── rag/               # chunk, EmbeddingProvider, hybrid retrieval, citations
│   ├── extract/           # schema bóc tách, math check, anti-injection
│   ├── egress/            # DATA_EGRESS_POLICY
│   ├── store/, db/        # Postgres stores + migrations
│   └── cli/               # odoo-gov CLI
├── migrations/            # SQL thuần (psycopg 3)
├── policies/policy.yaml   # ma trận role × tool × env
├── addons/governed_service/  # addon Odoo: nhóm/ACL/record rule svc ít quyền
├── deploy/                # Dockerfile, compose.sandbox.yml, compose.prod.yml,
│                          # .env.sandbox.example, .env.prod.example
├── sandbox/seed_data/     # dữ liệu giả lập 100% (partners, products, SOP, chứng từ mẫu)
├── sandbox/scripts/       # odoo_seed.py / odoo_reset.py / seed_lib.py (chạy trong odoo shell)
└── tests/                 # unit/ + safety/ (TC-SEC-*, TC-ENV-*)
```

## Chạy test & lint

```bash
uv sync
uv run ruff check
uv run ruff format --check
uv run mypy
uv run pytest              # bỏ qua test cần Postgres/Odoo thật
uv run pytest -m postgres  # cần GOV_TEST_DATABASE_URL trỏ tới pgvector/pgvector:pg16
uv run pytest -m odoo      # cần GOV_TEST_ODOO_URL/DB/KEY trỏ tới Odoo sandbox
```

## Dựng sandbox

```bash
cp deploy/.env.sandbox.example deploy/.env.sandbox   # điền giá trị
# SANDBOX_ODOO_PORT: cổng host cho Odoo (mặc định 18069; KHÔNG dùng 8069 nếu
# cổng đó là tunnel tới Odoo prod).
APP_ENV=sandbox uv run odoo-gov demo seed   # tự compose up + cài module + seed
uv run odoo-gov migrate
uv run odoo-gov demo reset                  # khôi phục seed_data (~4s)
```

Chạy MCP server:

```bash
uv run odoo-gov serve --transport stdio             # Claude Desktop / Cursor
uv run odoo-gov serve --transport streamable-http   # automation / remote client
```

### Embedding local bge-m3 (SRS D1)

`EMBEDDING_MODEL=bge-m3` chạy 100% trong process qua ONNX Runtime — không
gửi dữ liệu ra ngoài. **Ngoại lệ egress duy nhất:** lần chạy đầu tiên (chưa
cache) tải weight ~2.3GB từ huggingface.co — chỉ tải model, không gửi dữ
liệu người dùng; sau khi cache thì egress = 0. Môi trường offline/airgap:

```bash
# Tai truoc tren may co mang roi copy cache sang
hf download BAAI/bge-m3 onnx/model.onnx onnx/model.onnx_data tokenizer.json
# hoac tro EMBEDDING_CACHE_DIR / HF_HOME toi thu muc cache da seed san
```

Nếu egress policy nghiêm ngặt tuyệt đối (kể cả tải model), dùng
`EMBEDDING_MODEL=deterministic-fake` hoặc seed cache trước rồi chạy offline.

`demo seed` / `demo reset` bị khóa cứng: chỉ chạy khi `APP_ENV=sandbox`,
`governed.env=sandbox` trên Odoo và không có `PROD_LOCK`.

## Giấy phép

MIT — xem [LICENSE](LICENSE).
