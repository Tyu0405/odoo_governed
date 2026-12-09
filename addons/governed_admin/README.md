# governed_admin — Governed Admin Console trong Odoo

Admin Console của `odoo_governed` chạy như một app Odoo 19 (OWl client action).
Trình duyệt chỉ gọi controller JSON-RPC nội bộ (`/governed_admin/*`,
`auth='user'`, bắt buộc group **Governed Admin**); backend addon gọi
server-to-server tới `/admin/api/*` của `odoo_governed` với
`Authorization: Bearer <ADMIN_API_KEY>` + `X-Governed-Actor: <login Odoo>`.

## Cấu hình

URL + key đặt qua `ir.config_parameter` hoặc biến môi trường của Odoo
(biến môi trường được khuyến nghị cho key — `ir.config_parameter` đọc được
bởi internal user):

| Mục đích | ir.config_parameter | Biến môi trường | Mặc định |
|---|---|---|---|
| Base URL odoo_governed | `governed_admin.base_url` | `GOVERNED_ADMIN_BASE_URL` | `http://mcp:8000` |
| ADMIN_API_KEY | `governed_admin.api_key` | `GOVERNED_ADMIN_API_KEY` | _(trống → fail-closed)_ |

`ADMIN_API_KEY` không bao giờ xuống trình duyệt hay vào log. Mọi thao tác ghi
được odoo_governed audit kèm actor = login của user Odoo đang thao tác.

## Cài trên sandbox (compose)

`deploy/compose.sandbox.yml` đã mount `addons/` của repo vào
`/mnt/extra-addons`. Sau khi stack chạy:

```sh
# cài addon vào DB odoo_sandbox
docker compose -f deploy/compose.sandbox.yml exec odoo \
    odoo -i governed_admin -d odoo_sandbox --stop-after-init \
    --addons-path=/mnt/extra-addons,/mnt/extra-addons-ext

# đặt base_url trỏ service mcp trong network sandbox
docker compose -f deploy/compose.sandbox.yml exec odoo \
    odoo shell -d odoo_sandbox --no-http <<'EOF'
env["ir.config_parameter"].sudo().set_param("governed_admin.base_url", "http://mcp:8000")
env.cr.commit()
EOF
```

Đặt `GOVERNED_ADMIN_API_KEY` trong environment của service `odoo` (ví dụ qua
`.env.sandbox` + `environment:` trong compose override local — **không commit
key thật**).

Mở Odoo (`http://127.0.0.1:18069`), đăng nhập `admin`, mở app **Governed
Admin** trên app switcher. Group `Governed Admin` chỉ tự gán cho admin khi cài;
user khác phải được cấp tay qua Settings → Users.

## Chạy test addon (trên sandbox)

```sh
docker compose -f deploy/compose.sandbox.yml exec odoo \
    odoo -u governed_admin -d odoo_sandbox --test-tags governed_admin \
    --stop-after-init --addons-path=/mnt/extra-addons,/mnt/extra-addons-ext
```

Test mock sẵn `requests` ra odoo_governed — không cần service `mcp` thật.
Repo pytest không collect file này (`testpaths=["tests"]`); nếu chạy
`pytest addons/` trên máy không có Odoo thì module skip với lý do
`importorskip("odoo")`.
