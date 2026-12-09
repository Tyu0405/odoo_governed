"""Agent LangGraph so thu chi ca nhan (P4-2).

Agent chay cung host voi odoo_governed, lam MCP client qua streamable-http
bang scoped key cua user dang dang nhap. Moi tool ghi BAT BUOC qua HITL
`interrupt()`; cau tra loi co so lieu phai kem citation [ODOO: ...] va qua
CitationVerifier. LLM cloud chi qua OpenRouter ZDR (provider.zdr=true +
data_collection=deny ep cung), mac dinh local_only = fail-closed.
"""
