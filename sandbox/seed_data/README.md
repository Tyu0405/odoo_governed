# seed_data - Bo du lieu gia lap cho Sandbox (FR-ENV-04)

**100% du lieu biu tao** - khong chua thong tin that cua Chu hay bat ky ben nao.
Ten cong ty, MST/VAT (`SB-VN*`), email (`*.example.com`), SĐT deu la mau demo.

## Noi dung

| File | Mo ta |
|---|---|
| `partners.json` | 12 doi tac gia lap (6 khach hang + 6 NCC) |
| `products.json` | 24 san pham (gia ban, gia von `standard_price` de test RBAC, ton kho) |
| `sop_docs/` | 3 tai lieu SOP phan tang quyen: `public`, `sales`, `finance` |
| `documents/` | Chung tu mau: hoa don sach, hoa don lech tong tien, RFQ khop SKU, email prompt injection |

## Quy tac

- `odoo-gov demo seed` / `demo reset` chi chay tren `APP_ENV=sandbox` (FR-ENV-03).
- Bo du lieu nay la versioned - moi thay doi can di kem cap nhat test.
