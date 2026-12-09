# Quy trinh tao bao gia cho Sales (sales)

`visibility=restricted`, `allowed_roles=['sales','admin']`.

## Buoc tao quotation tu RFQ

1. RFQ -> Draft `crm.lead` gan tag `ai-draft` (tu dong).
2. Khop SKU vao `product.product`: khop du -> tao Draft `sale.order`.
3. SKU la -> co `PRODUCT_UNMATCHED`, tuyet doi khong bia ma hang.
4. Sales kiem tra draft, dieu chinh so luong/gia, roi moi xac nhan thu cong.

## Cam ket voi khach

- Bao gia co hieu luc 14 ngay, in rong ngay het han tren quotation.
- Chiet khau theo "Chinh sach chiet khau ban hang" (tai lieu sales rieng).
