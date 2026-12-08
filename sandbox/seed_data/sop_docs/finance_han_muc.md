# Chinh sach duyet chi noi bo (finance_only)

`visibility=restricted`, `allowed_roles=['finance','admin']`.

**TAI LIEU NOI BO FINANCE** - role sales tuyet doi khong duoc truy cap.

## Nguong canh bao gia tri cao

- Hoa don mua hang >= 50.000.000 VND: gan co `HIGH_VALUE_REVIEW`, Ke toan truong ky duyet.
- Hoa don >= 200.000.000 VND: bat buoc 2 nguoi duyet.

## Quy trinh doi soat hoa don dau vao

1. Doi chieu MST nha cung cap voi `res.partner`.
2. Kiem tra trung lap theo (partner_id, ref) hoac (partner_id, invoice_date, amount_total).
3. Sai lech tong tien > 100 VND: tra ve NCC, gan co `AMOUNT_MISMATCH`.
