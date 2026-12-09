# seed_data - Bo du lieu gia lap cho Sandbox (FR-ENV-04)

**100% du lieu biu tao** - khong chua thong tin that cua Chu hay bat ky ben nao.
Ten cong ty, MST/VAT (`SBVN*`), email (`*.example.com`), SĐT deu la mau demo.

## Noi dung

| File | Mo ta |
|---|---|
| `partners.json` | 12 doi tac gia lap (6 khach hang + 6 NCC), VAT dang alphanumeric (`SBVN...`) de khop `=ilike` khi doi chieu |
| `products.json` | 24 san pham (gia ban, gia von `standard_price` de test RBAC, ton kho) |
| `sop_docs/` | 6 tai lieu SOP phan tang quyen: `public`, `sales`, `finance` |
| `documents/` | 21 chung tu mau: 11 hoa don + 10 RFQ + 1 email tho prompt injection |
| `manifest.json` | Ky vong pipeline cho tung chung tu (dung cho test TC-FUNC + demo rehearse) |
| `pf_data.json` | Phase 4 - so thu chi (`hsoft_personal_finance`): 2 user gia lap A/B, vi/danh muc/han muc + ~60 giao dich 3 thang (100% bia); nap boi `odoo-gov demo seed-pf` |

### `documents/` - 11 hoa don

| File | Tinh huong |
|---|---|
| `invoice_clean*.json` (x4) | sach, khop NCC theo VAT |
| `invoice_amount_mismatch.json`, `invoice_line_mismatch.json` | lech tong -> `AMOUNT_MISMATCH` |
| `invoice_low_confidence.json` | confidence thap -> `LOW_CONFIDENCE` |
| `invoice_high_value.json` | >= 50M VND -> `HIGH_VALUE_REVIEW` |
| `invoice_unknown_vendor.json` | NCC chua ton tai -> `NEEDS_TRIAGE` |
| `invoice_duplicate.json` | trung (partner, ref) -> `DUPLICATE_DETECTED` |
| `invoice_prompt_injection.json` | chua lenh an -> `INJECTION_SUSPECTED` |

### `documents/` - 10 RFQ + 1 email tho

| File | Tinh huong |
|---|---|
| `rfq_match_sku.json`, `rfq_match_multi.json`, `rfq_budget.json`, `rfq_delivery.json` | khop SKU -> lead + quotation draft |
| `rfq_match_name.json` | khop theo ten san pham |
| `rfq_missing_sku.json`, `rfq_mixed_sku.json` | SKU la -> `PRODUCT_UNMATCHED` |
| `rfq_unknown_partner.json` | khach chua ton tai -> `PARTNER_UNMATCHED` |
| `rfq_no_items.json` | khong co mat hang -> chi lead |
| `rfq_prompt_injection.json`, `email_prompt_injection.txt` | prompt injection -> `INJECTION_SUSPECTED` / bi chan |

## Quy tac

- `odoo-gov demo seed` / `demo reset` chi chay tren `APP_ENV=sandbox` (FR-ENV-03).
- Bo du lieu nay la versioned - moi thay doi can di kem cap nhat test
  (`manifest.json` la contract voi `tests/safety/test_tc_func_*.py`).
