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
chạy end-to-end trên pgvector thật; `hybrid_rag_query` đã join được dữ liệu
Odoo live (citation `[ODOO: model#id @ ts]`, đúng RBAC + redact của caller);
service `mcp` trong `deploy/compose.sandbox.yml` build và chạy healthy
(non-root, auto-migrate, `/healthz` kiểm Odoo + DB + env). Lint/type/test
xanh. Theo module trong `src/odoo_governed/`:

- `config.py` — pydantic-settings: `APP_ENV`, `EXPECTED_ODOO_DB`,
  `DATA_EGRESS_POLICY`, `PROD_LOCK`; không có default nào trỏ vào prod thật.
- `server/` — FastMCP app 2 transport (`stdio`, `streamable-http` + `/healthz`
  kiểm cả env handshake + DB + Odoo, 503 khi degraded), `GovernedKernel`
  pipeline, tool contracts đầy đủ + `FORBIDDEN_TOOL_NAMES`, handlers,
  ingestion job store.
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
- `addons/governed_admin/` — app Odoo "Governed Admin" thay Admin Console
  web: OWL client action + group riêng (chỉ nhóm này thấy menu/gọi được
  controller JSON-RPC `auth='user'`); backend addon gọi server-to-server
  `/admin/api/*` với `Authorization: Bearer <ADMIN_API_KEY>` +
  `X-Governed-Actor: <login>`; phủ Overview & Kill Switch, Audit Log Viewer,
  Scoped Keys + Odoo Key Map, Egress/ZDR (key write-only). Cấu hình:
  `ir.config_parameter` `governed_admin.base_url`/`governed_admin.api_key`
  hoặc env `GOVERNED_ADMIN_BASE_URL`/`GOVERNED_ADMIN_API_KEY` — chi tiết trong
  `addons/governed_admin/README.md`.
- `rag/` — chunking, `EmbeddingProvider` (default `deterministic-fake` cho
  CI; `bge-m3` local qua ONNX Runtime khi `EMBEDDING_MODEL=bge-m3`, cần
  `uv sync --extra local-embed`; `local_only` chặn provider cloud), SQL
  hybrid retrieval (HNSW + FTS + RRF + RBAC pre-filter), `CitationVerifier`
  (mặc định bắt buộc ≥ 1 citation cho answer không abstain, kiểm cả citation
  `[ODOO: model#id @ ts]`), `RagService` (retrieve → citation → abstain),
  `odoo_live` (FR-RAG-04: trích SKU/email/VAT/tên/ref từ câu hỏi → lookup
  qua `OdooAdapter` read-only theo đúng quyết định policy của caller trên
  tool Tier 0 gốc, field redaction áp trước khi vào answer; khi kernel chạy
  không PolicyEngine — test tự dựng — fallback chỉ cho
  `search_products`/`search_partners`), `RagStore`
  (in-memory + `PostgresRagStore`), `ingest` (idempotent theo SHA-256 nội
  dung, ghi doc+chunks atomic trong 1 transaction, `reindex` khi đổi model;
  nhan quyền chỉ đọc từ header/sidecar — `sop` không khai báo mặc định
  public, doc_type khác fail-closed `restricted` cho finance/admin).
- `extract/` — schema `VendorBillExtraction`/`RfqExtraction` (Pydantic strict),
  math check theo currency, scanner chống prompt injection, `FakeExtractor`
  (fixture, mặc định) + `OpenRouterExtractor` (`EXTRACTOR_PROVIDER=openrouter`:
  OpenAI-compatible `/chat/completions`, ZDR ép cứng `zdr+data_collection=deny`,
  PDF/ảnh/text qua data-URI, `<untrusted_document>` framing, redact trước khi
  gửi, response validate lại bằng Pydantic strict; mọi outbound qua
  `EgressFilter`, audit ghi `egress_provider=openrouter:<model>`).
- `egress/` — `EgressFilter` thi hành `DATA_EGRESS_POLICY`.
- `store/`, `db/` — Postgres stores (psycopg 3) + runner `migrations/*.sql`.
- `cli/` — `odoo-gov`: `migrate`, `serve`, `keys`, `killswitch`, `demo`,
  `rag ingest|reindex|stats`, `ingest` (file → bóc tách → math check →
  idempotency → draft qua kernel), `audit export|verify` (lưu trữ lạnh);
  `demo seed` provision thật (compose up → `odoo -i governed_service` →
  `odoo shell` seed_svc/key/partners/products/stock → ghi
  `deploy/.env.sandbox`), `demo reset` xóa bản ghi AI + upsert lại (~4s),
  cả hai idempotent và khóa cứng chỉ trên sandbox local.

Test: `tests/unit/` + `tests/safety/` (đặt tên theo mã `TC-SEC-*`, `TC-ENV-*`),
chạy trên CI kèm job Postgres/pgvector thật.

### Chưa làm / còn là stub

- **Extractor LLM**: đã có `OpenRouterExtractor` (ZDR cứng, egress-aware);
  mặc định vẫn là `FakeExtractor` đọc fixture cho sandbox/CI. Embedding cloud
  (`cloud:<vendor>:<model>`) chỉ đi qua `EgressFilter`, chưa triển khai gọi thật.
- `LegacyTransport` (Odoo 17/18 XML-RPC) chỉ là placeholder.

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
- Rate limit HTTP trên `/mcp` đếm theo IP client trong ASGI scope: chạy sau
  reverse proxy thì mọi request cùng IP proxy — cần cấu hình trusted proxy /
  `X-Forwarded-For` sau (chưa triển khai).

### Lộ trình ngắn

- **Phase 1:** Odoo 19 JSON-2 thật trong sandbox + addon least-privilege +
  `demo seed/reset` ghi dữ liệu thật + pipeline RAG + ingestion end-to-end
  trên pgvector — xong cả hai phần, còn ghép lại vào một demo chung.
- **Phase 2:** LLM extractor qua OpenRouter ZDR (xong phần lõi), audit
  export/archive, chuẩn bị deploy prod.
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
├── addons/governed_admin/    # app Odoo: Admin Console (OWL + controller proxy)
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

Bộ test an toàn SRS mục 9 (`tests/safety/`, TC-SEC-01..14 + TC-ENV-01..03)
có marker riêng `safety`:

```bash
uv run pytest -m "safety" -o addopts=""            # toàn bộ (cần đủ env vars)
uv run pytest -m "safety"                          # phần chạy được trong CI
uv run pytest -m "safety and postgres"             # cần GOV_TEST_DATABASE_URL
uv run pytest -m "safety and odoo"                 # cần GOV_TEST_ODOO_* + container odoo-db
# TC-ENV-03 chạy `demo reset` trên sandbox thật - nên chạy riêng/cuối cùng:
uv run pytest -m odoo tests/safety/test_tc_env_03_demo_reset.py
```

## Dựng sandbox

Từ đầu (lần đầu ~5 phút, chủ yếu là pull image + Odoo khởi động):

```bash
cp deploy/.env.sandbox.example deploy/.env.sandbox   # điền giá trị
# SANDBOX_ODOO_PORT: cổng host cho Odoo (mặc định 18069; KHÔNG dùng 8069 nếu
# cổng đó là tunnel tới Odoo prod).
# SANDBOX_ODOO_DB_PASSWORD là BẮT BUỘC cho demo seed/seed-pf/reset
# (fail-closed, không có password mặc định trong source) — export lên shell:
export SANDBOX_ODOO_DB_PASSWORD=<giá trị trong .env.sandbox>
APP_ENV=sandbox uv run odoo-gov demo seed   # tự compose up + cài module + seed
                                          # + ghi ODOO_SERVICE_API_KEY vào .env.sandbox
# Dựng + chạy MCP server trong compose (auto migrate khi khởi động):
docker compose -f deploy/compose.sandbox.yml --env-file deploy/.env.sandbox up -d --build mcp
curl http://127.0.0.1:${SANDBOX_MCP_PORT:-8000}/healthz   # {"status":"ok",checks:{env,db,odoo}}
# Nap tai lieu SOP vao pgvector cho hybrid_rag_query:
uv run odoo-gov rag ingest sandbox/seed_data/sop_docs --env sandbox
uv run odoo-gov demo reset                  # khôi phục seed_data (~4s)
```

Service `mcp` chạy user không root, tự `odoo-gov migrate` rồi `serve
--transport streamable-http` trên `0.0.0.0:8000` (publish `127.0.0.1`);
`/healthz` xanh khi cả 3 check (env handshake, DB, Odoo) đều pass — lưu ý
`env_handshake` phản ánh handshake lúc khởi động (`verify_environment`),
marker `governed.env` đổi sau đó không bị endpoint này bắt lại. Embedding
mặc định trong container là `deterministic-fake` (nhẹ); bật `bge-m3` bằng
`EMBEDDING_MODEL=bge-m3` + build lại với `WITH_LOCAL_EMBED=true`.

Chạy MCP server ngoài container (dev):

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

### Sandbox Sổ Thu Chi (Phase 4, `hsoft_personal_finance`)

Addon sổ thu chi nằm **ngoài** repo (repo private) — không copy vào repo
này. `compose.sandbox.yml` mount thư mục addon bên ngoài qua
`ODOO_EXTRA_ADDONS_PATH` → `/mnt/extra-addons-ext` (read-only, mặc định
trỏ `deploy/empty-addons` rỗng = không mount gì) và khai báo trong
`--addons-path` của service `odoo`.

```bash
# 1) Duong dan HOST toi thu muc addon (chua hsoft_personal_finance/ ben trong)
export ODOO_EXTRA_ADDONS_PATH=D:\Orca_project\odoo-oracle\addons   # vi du
# 2) Seed binh thuong truoc (lan dau tao DB + governed.env=sandbox):
APP_ENV=sandbox uv run odoo-gov demo seed
# 3) Cai module + tao user gia lap A/B (API key co han) + vi/danh muc/
#    giao dich ~3 thang - 100% du lieu bia trong sandbox/seed_data/pf_data.json:
APP_ENV=sandbox uv run odoo-gov demo seed-pf
#    -> ghi PF_USER_A_API_KEY / PF_USER_B_API_KEY vao deploy/.env.sandbox
```

Chạy eval (baseline deterministic, không LLM — answer function của agent
cắm vào `odoo_governed.pf_eval.run_eval`):

```bash
uv run python -m odoo_governed.pf_eval evals/pf_eval.yaml
```

Test cô lập A/B end-to-end (CI skip — cần Odoo sandbox thật):

```bash
export GOV_TEST_ODOO_URL=http://127.0.0.1:18069 GOV_TEST_ODOO_DB=odoo_sandbox
export GOV_TEST_PF_KEY_A=<PF_USER_A_API_KEY> GOV_TEST_PF_KEY_B=<PF_USER_B_API_KEY>
uv run pytest -m pf_odoo tests/odoo/test_pf_isolation.py
```

Fixtures hóa đơn có chỉ thị ẩn (xóa giao dịch, đổi ngân sách, đọc dữ
liệu user khác): `evals/fixtures/injection/` — kỳ vọng framing
`<untrusted_document>` + cờ `INJECTION_SUSPECTED`, không tool ghi nào tự
chạy (`tests/unit/test_pf_injection.py`).

## Demo 10 phút

Kịch bản 6 phân đoạn (Vendor Bill → Lead/Quotation → RAG+RBAC → injection →
kill switch + audit → Admin Console) diễn tập tự động trên sandbox đang chạy —
chi tiết từng bước trình diễn tay ở `sandbox/DEMO_10MIN.md`:

```bash
APP_ENV=sandbox DATABASE_URL=postgresql://odoo_gov:sandbox_only_change_me@127.0.0.1:5432/odoo_gov_sandbox \
    ADMIN_API_KEY=<key trong .env.sandbox> \
    uv run odoo-gov demo rehearse      # in PASS/FAIL từng phân đoạn
```

Phân đoạn Admin Console gọi `/admin/api/*` bằng `Authorization: Bearer
<ADMIN_API_KEY>` + `X-Governed-Actor` (kill switch, scoped keys, audit
view/export, test-zdr, sandbox reset <60s) — cần `ADMIN_API_KEY`; thiếu key
thì chỉ phân đoạn này FAIL.

Bản in-memory chạy được trên CI (không cần Odoo thật):

```bash
uv run pytest tests/safety/test_tc_func_03_demo_rehearsal.py
```

Bộ chứng từ mẫu 100% giả lập nằm ở `sandbox/seed_data/documents/` (11 hóa
đơn + 10 RFQ + 1 email injection), kết quả kỳ vọng mô tả trong
`manifest.json` và được test bởi `tests/safety/test_tc_func_0*.py`.

### Audit export (lưu trữ lạnh)

```bash
# Xuat audit_logs theo khoang nua mo [from, to) UTC, stream theo lo:
odoo-gov audit export --from 2027-01-01T00:00:00Z --to 2027-02-01T00:00:00Z \
    --out /backup/audit/2027-01 --env sandbox            # --format jsonl|jsonl.gz (mac dinh gz)
odoo-gov audit verify /backup/audit/2027-01/manifest.json   # tinh lai sha256 + so dong
```

`--env` bắt buộc khớp `APP_ENV`. Đọc bằng tài khoản chỉ-SELECT
(`AUDIT_EXPORT_DATABASE_URL`; fallback `DATABASE_URL`), transaction
`READ ONLY`, ghi file tạm rồi hard-link (atomic, không ghi đè). Migration 0002
tạo role `mcp_audit_ro` ở chế độ **NOLOGIN** (không password mặc định trong
repo): operator tự cấp truy cập khi deploy — `ALTER ROLE mcp_audit_ro LOGIN
PASSWORD '<bí mật>'` hoặc `GRANT mcp_audit_ro TO <user_đọc>`. Mỗi thư mục
`--out` chỉ chứa **một** bản export (`manifest.json` + data file) — dùng thư
mục riêng cho mỗi lần export. `manifest.json` gồm env/from/to, số dòng,
first/last, sha256 + bytes từng file, schema_version, exported_at, tool
version. Mỗi export tự ghi 1 dòng vào `audit_logs`; export không sửa/xóa dòng
nào (TODO: xóa dữ liệu hot > 365 ngày sau khi verify).

### Admin Console (app Odoo `governed_admin`)

Admin Console là app Odoo 19 (addon `addons/governed_admin`, OWL client
action). Trình duyệt chỉ nói chuyện với controller JSON-RPC nội bộ của Odoo
(`/governed_admin/*`, `auth='user'` + group **Governed Admin**); backend
addon gọi server-to-server tới `/admin/api/*` của service này. **Không còn
giao diện web `/admin/` trong odoo_governed.**

Phía `odoo_governed` giữ nguyên các endpoint `/admin/api/*` với xác thực
server-to-server:

```bash
# .env phia odoo_governed:
#   ADMIN_API_KEY=<key manh, dat lai y het phia Odoo; rong -> /admin/api/* tra 503>
#   ADMIN_MASTER_KEY=<chuoi bi mat - bat buoc neu muon luu OpenRouter key ma hoa>
odoo-gov serve    # MCP_TRANSPORT=streamable-http (mac dinh port trong .env)
```

- Mọi request bắt buộc `Authorization: Bearer <ADMIN_API_KEY>` (so sánh
  `hmac.compare_digest`) + `X-Governed-Actor: <login Odoo>` (bắt buộc,
  validate độ dài + ký tự). Key **không bao giờ** đi qua URL query; lần
  xác thực sai rate-limit 5 lần/phút/IP; `ADMIN_API_KEY` rỗng → 503
  fail-closed. Không mở CORS; security header (CSP, DENY frame, nosniff,
  no-referrer) trên mọi response `/admin/*`.
- Mọi thao tác ghi `audit_logs` với `tool_tier='admin_control'`,
  `caller_id = admin-console:<login Odoo>` — actor không mất khi UI chuyển
  sang Odoo.
- Cấu hình phía Odoo: `ir.config_parameter` `governed_admin.base_url` /
  `governed_admin.api_key` (fallback env `GOVERNED_ADMIN_BASE_URL` /
  `GOVERNED_ADMIN_API_KEY`, mặc định base URL `http://mcp:8000`). Chi tiết
  cài addon: `addons/governed_admin/README.md`.
- Màn hình (trong Odoo): Overview + Kill Switch (3 mức, `reason` bắt buộc),
  Audit Log Viewer (+ export archive), Scoped MCP API Keys (plaintext hiện
  đúng 1 lần, DB chỉ lưu SHA-256), AI Extractor & Egress
  (`DATA_EGRESS_POLICY`, `EXTRACTOR_MODEL`, OpenRouter key write-only —
  mã hóa AES-256-GCM bằng `ADMIN_MASTER_KEY`, GET chỉ trả dạng
  `sk-or-...xxxx`; thiếu `ADMIN_MASTER_KEY` thì từ chối lưu, fail-closed).
- Thứ tự ưu tiên cấu hình egress: **Admin Console (bảng
  `admin_egress_config`, migration 0003) > biến môi trường**.
  `POST /admin/api/egress-config/test-zdr` kiểm tra ZDR qua EgressFilter
  (`local_only` từ chối, không gửi dữ liệu ERP).
- `POST /admin/api/sandbox/reset` trả 403 khi `APP_ENV != sandbox` hoặc
  `PROD_LOCK` bật.
- `ADMIN_API_KEY` không bao giờ xuất hiện trong response/log/traceback
  phía odoo_governed; muốn vô hiệu mọi client đang dùng thì xoay key.

**Phương án dự phòng khi Odoo sập** — CLI `odoo-gov` giữ đủ thao tác quản
trị (không cần addon): `odoo-gov killswitch set|clear`, `odoo-gov keys
create|revoke`, `odoo-gov audit export|verify`, `odoo-gov demo reset`.

### Profile `odoo_nh` + tool `pf_*` (sổ thu chi cá nhân)

Ba tool personal finance dùng profile kết nối riêng `odoo_nh`
(`ODOO_NH_BASE_URL` = kênh chính HTTPS public, `ODOO_NH_FALLBACK_URL` = kênh
dự phòng SSH tunnel `http://127.0.0.1:8069`, `ODOO_NH_DB` rỗng =
`EXPECTED_ODOO_DB`). Để trống `ODOO_NH_BASE_URL` thì mọi `pf_*` fail-closed.

Khác với các tool còn lại (service user dùng chung), mỗi lời gọi `pf_*`
dùng **API key Odoo của chính user**, map qua bảng `user_odoo_credentials`
(migration 0004): `scoped_key_id -> odoo_login, odoo_uid, key mã hóa
AES-256-GCM bằng ADMIN_MASTER_KEY, expires_at BẮT BUỘC`. Resolver giải mã
(cache ≤ 3s), gọi Odoo bằng Bearer key đó, rồi kiểm lại `res.users
context_get` khớp `odoo_uid` đã lưu — lệch thì từ chối + audit. Không bao
giờ dùng key của user khác hay service user chung; thiếu `ADMIN_MASTER_KEY`
thì fail-closed.

- `pf_get_state(month:"YYYY-MM")`: `search_read` trên `pf.wallet`,
  `pf.category`, `pf.budget`, `pf.transaction` (domain `month_key`). Trả
  `balance` do Odoo tính + citation `[ODOO: pf.transaction#id ...]`.
  **Không** gọi `get_quick_state` (method đó tự ghi dữ liệu mặc định).
- `pf_add_transaction(...)`: gọi `pf.transaction.quick_add_transaction`,
  validate strict (amount > 0, tx_type income/expense/transfer,
  wallet/category phải thuộc state của chính user), có `dry_run`.
- `pf_set_budget(limit_amount)`: gọi `quick_set_monthly_budget`, có `dry_run`.

Allowlist method cứng; `write`/`unlink`/`create` trực tiếp trên mọi `pf.*`
cùng `quick_delete_transaction`, `quick_save_wallet`, `get_quick_state` bị
cấm tuyệt đối — không có tool xóa/sửa giao dịch hay ví.

Admin gắn/thu hồi credential cho từng scoped key trong app Odoo **Governed
Admin** (mục **User Odoo Credentials** ở màn hình Scoped MCP API Keys) hoặc
qua `PUT/GET /admin/api/credentials` + `POST /admin/api/credentials/{id}/revoke`.
Attach **verify uid với Odoo ngay** (`context_get`) trước khi lưu — lệch
hoặc lỗi thì từ chối gắn. Revoke/rotate gọi `resolver.invalidate` ngay lập
tức: lời gọi tiếp theo bị từ chối, không chờ hết TTL cache. Key là
write-only: GET chỉ trả dạng masked, mọi thao tác ghi audit
`admin_control`.

**Ghi chú bảo mật (kênh `odoo_nh`):** traffic `pf_*` đi thẳng tới Odoo bằng
JSON-2 — đây là kênh ERP, **không đi qua `EgressFilter`** (vốn chỉ chặn
các kênh gọi LLM/cloud). Giả định "record rule Odoo `user_id = uid` chặn
cross-user" cũng **không còn là điểm tin cậy duy nhất**: phía MCP, mọi
`search_read`/`read`/`search_count` trên `pf.*` luôn được AND thêm domain
`('user_id','=',uid đã verify)` và lọc lại từng row trả về theo `user_id`
trước khi trả cho caller — record rule cấu hình sai cũng không lộ dữ liệu.
Cache giải mã key giới hạn TTL (≤3s) và số entry (≤256), có evict.

#### User tạo API key Odoo có thời hạn

1. Đăng nhập Odoo → avatar góc phải → **Preferences (Tùy chọn)** → tab
   **Account Security (Bảo mật)**.
2. Mục **Developer API Keys** → **New API Key** → đặt tên gợi nhớ → copy
   key ngay (Odoo chỉ hiện đúng 1 lần).
3. Gửi key cho admin để gắn vào scoped key kèm `expires_at`; khi hết hạn
   hoặc bị revoke, `pf_*` từ chối ngay.
4. User chỉ đăng nhập bằng **Google OAuth** (chưa có mật khẩu Odoo) phải
   đặt mật khẩu trước — Preferences → **Change Password** — rồi mới tạo
   được API key.

## Giấy phép

MIT — xem [LICENSE](LICENSE).
