/** @odoo-module */

import { Component, onMounted, onWillUnmount, useState } from "@odoo/owl";
import { rpc } from "@web/core/network/rpc";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";

const REASON_SUGGESTIONS = [
    "Demo Kill Switch drill",
    "Investigating invoice OCR mismatch",
    "Emergency maintenance",
];
const CALLER_ROLES = ["finance", "sales", "auditor", "admin"];
const AUDIT_ROLES = ["admin", "finance", "sales", "auditor"];
const EXTRACTOR_MODELS = [
    "anthropic/claude-sonnet-4",
    "openai/gpt-4.1-mini",
    "google/gemini-2.5-flash",
];
const RANGE_S = { "24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400 };

function iso(d) {
    return d.toISOString().replace(/\.\d{3}Z$/, "+00:00");
}

export class GovernedAdminConsole extends Component {
    static template = "governed_admin.Console";
    static props = { "*": true };

    setup() {
        this.notification = useService("notification");
        this.state = useState({
            screen: "overview",
            // top bar
            env: "",
            expectedDb: "",
            prodLock: false,
            adminKeyFp: "",
            checks: {},
            killSwitch: { flags: [], active: [] },
            // overview
            overviewLoading: true,
            overviewErr: "",
            stats: {},
            series: [],
            recentBlocked: [],
            tools: [],
            // audit
            audit: {
                rows: [],
                total: 0,
                counts: {},
                loading: false,
                err: "",
                decision: "",
                q: "",
                role: "",
                tool: "",
                range: "24h",
                customFrom: "",
                customTo: "",
                offset: 0,
                limit: 200,
            },
            drawer: null,
            exporting: false,
            // keys + credentials
            keys: [],
            keysLoading: false,
            keysErr: "",
            keysTab: "active",
            keysQ: "",
            creds: [],
            attach: {
                scoped_key_id: "",
                odoo_login: "",
                odoo_uid: "",
                odoo_api_key: "",
                expires_at: "",
                busy: false,
            },
            revokeKeyId: "",
            revokeCredId: "",
            createKey: { callerId: "", role: "finance", expiry: "90", customDate: "" },
            newKey: null,
            keyAck: false,
            // egress
            egress: null,
            egressLoading: false,
            egressErr: "",
            egressForm: { policy: "", model: "", newKey: "" },
            savingEgress: false,
            zdr: null,
            zdrLoading: false,
            policies: {},
            // modals
            ksModal: null,
            resetModal: false,
            resetRunning: false,
            savingKey: false,
        });
        this.roles = CALLER_ROLES;
        this.auditRoles = AUDIT_ROLES;
        this.models = EXTRACTOR_MODELS;
        this.suggestions = REASON_SUGGESTIONS;
        this._escHandler = (ev) => this.onEsc(ev);
        onMounted(() => {
            window.addEventListener("keydown", this._escHandler);
            this.loadOverview();
        });
        onWillUnmount(() => window.removeEventListener("keydown", this._escHandler));
    }

    call(route, params = {}) {
        return rpc(`/governed_admin/${route}`, params);
    }

    // Getters de template truy cap gon (khong can state.)
    get stats() {
        return this.state.stats;
    }
    get killSwitch() {
        return this.state.killSwitch;
    }
    get audit() {
        return this.state.audit;
    }
    get keysTab() {
        return this.state.keysTab;
    }
    get keysErr() {
        return this.state.keysErr;
    }
    get attach() {
        return this.state.attach;
    }
    get egressForm() {
        return this.state.egressForm;
    }
    get zdrLoading() {
        return this.state.zdrLoading;
    }
    get savingEgress() {
        return this.state.savingEgress;
    }
    get createKey() {
        return this.state.createKey;
    }
    get savingKey() {
        return this.state.savingKey;
    }
    get userName() {
        return user.name || "";
    }

    notifyOk(msg) {
        this.notification.add(msg, { type: "success" });
    }

    notifyErr(e) {
        const msg =
            (e && e.data && e.data.message) || (e && e.message) || String(e);
        this.notification.add(msg, { type: "danger", sticky: true });
        return msg;
    }

    onEsc(ev) {
        if (ev.key !== "Escape") {
            return;
        }
        if (this.state.ksModal) {
            this.state.ksModal = null;
        } else if (this.state.drawer) {
            this.state.drawer = null;
        } else if (this.state.resetModal) {
            this.state.resetModal = false;
        }
    }

    // ---------- shared display helpers ----------

    envLabel() {
        if (this.state.env === "sandbox") {
            return "SANDBOX";
        }
        if (this.state.env === "prod") {
            return "PRODUCTION";
        }
        return (this.state.env || "UNKNOWN").toUpperCase();
    }

    envPillClass() {
        return this.state.env === "prod" ? "oga-pill--neg" : "oga-pill--warn";
    }

    gateLabel() {
        const active = this.state.killSwitch.active || [];
        if (active.includes("FULL_SHUTDOWN")) {
            return "FULL SHUTDOWN ACTIVE";
        }
        if (active.includes("GLOBAL_READ_ONLY")) {
            return "GLOBAL_READ_ONLY";
        }
        if (active.some((f) => f.startsWith("TOOL_DISABLE"))) {
            return "TOOL_DISABLE";
        }
        return "Gate: Normal (Tier 0 + Tier 1)";
    }

    gateClass() {
        const active = this.state.killSwitch.active || [];
        if (active.includes("FULL_SHUTDOWN")) {
            return "oga-pill--neg";
        }
        if (active.length) {
            return "oga-pill--warn";
        }
        return "oga-pill--pos";
    }

    flagState(key) {
        const f = (this.state.killSwitch.flags || []).find((x) => x.flag_key === key);
        return f || { is_enabled: false };
    }

    flagEnabled(key) {
        return !!this.flagState(key).is_enabled;
    }

    fmtTs(v) {
        if (!v) {
            return "—";
        }
        const d = new Date(v);
        if (isNaN(d)) {
            return v;
        }
        const p = (n) => String(n).padStart(2, "0");
        return `${d.getUTCFullYear()}-${p(d.getUTCMonth() + 1)}-${p(d.getUTCDate())} ` +
            `${p(d.getUTCHours())}:${p(d.getUTCMinutes())}:${p(d.getUTCSeconds())}`;
    }

    fmtRel(v) {
        const d = new Date(v);
        if (isNaN(d)) {
            return "";
        }
        const s = Math.max(0, (Date.now() - d.getTime()) / 1000);
        if (s < 90) {
            return `${Math.round(s)}s ago`;
        }
        if (s < 5400) {
            return `${Math.round(s / 60)}m ago`;
        }
        if (s < 129600) {
            return `${Math.round(s / 3600)}h ago`;
        }
        return `${Math.round(s / 86400)}d ago`;
    }

    fmtDate(v) {
        if (!v) {
            return "Never";
        }
        return String(v).slice(0, 10);
    }

    copyText(text) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text);
            this.notifyOk("Da copy.");
        }
    }

    // ---------- navigation ----------

    go(screen) {
        this.state.screen = screen;
        if (screen === "overview") {
            this.loadOverview();
        } else if (screen === "audit") {
            this.loadAudit();
        } else if (screen === "keys") {
            this.loadKeys();
        } else if (screen === "egress") {
            this.loadEgress();
        }
    }

    // ---------- Overview & Kill Switch ----------

    async loadOverview() {
        const st = this.state;
        st.overviewLoading = true;
        st.overviewErr = "";
        try {
            const d = await this.call("overview");
            st.env = d.env || "";
            st.expectedDb = d.expected_odoo_db || "";
            st.prodLock = !!d.prod_lock;
            st.adminKeyFp = d.admin_key_fp || "";
            st.checks = d.checks || {};
            st.killSwitch = d.kill_switch || { flags: [], active: [] };
            st.stats = d.stats_24h || {};
            st.series = d.hourly_series || [];
            st.recentBlocked = d.recent_blocked || [];
            st.tools = d.tools || [];
        } catch (e) {
            st.overviewErr = this.notifyErr(e);
        } finally {
            st.overviewLoading = false;
        }
    }

    headline() {
        const s = this.state.stats;
        return (
            `${s.total || 0} MCP calls in 24h — ${s.allow || 0} allowed, ` +
            `${s.deny || 0} policy denied, ${s.kill_switch_blocked || 0} blocked by kill switch.`
        );
    }

    toolsByTier(tier) {
        return (this.state.tools || []).filter((t) => t.tier === tier);
    }

    disabledCount(tier) {
        return this.toolsByTier(tier).filter((t) => t.disabled).length;
    }

    chartMax() {
        let m = 1;
        for (const b of this.state.series || []) {
            m = Math.max(m, (b.allow || 0) + (b.blocked || 0));
        }
        return m;
    }

    chartBar(b) {
        const max = this.chartMax();
        const total = (b.allow || 0) + (b.blocked || 0);
        const h = Math.max(total ? 2 : 0, Math.round((total / max) * 100));
        const bh = total ? Math.round(((b.blocked || 0) / max) * 100) : 0;
        const d = new Date(b.hour);
        const hh = isNaN(d) ? "" : String(d.getUTCHours()).padStart(2, "0");
        return { h, bh, label: `${hh}:00`, total };
    }

    openKs(flagKey, enable, title) {
        this.state.ksModal = { flagKey, enable, title, reason: "", busy: false };
    }

    confirmKs() {
        const m = this.state.ksModal;
        return m && m.reason.trim().length >= 5 && !m.busy;
    }

    async doKs() {
        const m = this.state.ksModal;
        if (!this.confirmKs()) {
            return;
        }
        m.busy = true;
        try {
            const r = await this.call("killswitch", {
                flag_key: m.flagKey,
                is_enabled: m.enable,
                reason: m.reason.trim(),
            });
            this.notifyOk(
                `${m.flagKey} ${m.enable ? "enabled" : "disabled"} — applied in ${r.applied_in_ms || "?"}ms.`
            );
            this.state.ksModal = null;
            await this.loadOverview();
        } catch (e) {
            m.busy = false;
            this.notifyErr(e);
        }
    }

    canReset() {
        return this.state.env === "sandbox" && !this.state.prodLock;
    }

    async doReset() {
        const st = this.state;
        st.resetRunning = true;
        try {
            const r = await this.call("sandbox_reset");
            this.notifyOk(r.message || "Demo sandbox da reset.");
            st.resetModal = false;
            await this.loadOverview();
        } catch (e) {
            this.notifyErr(e);
        } finally {
            st.resetRunning = false;
        }
    }

    // ---------- Audit Log ----------

    auditFromTo() {
        const a = this.state.audit;
        if (a.range === "custom") {
            return {
                from: a.customFrom ? new Date(a.customFrom).toISOString() : "",
                to: a.customTo ? new Date(a.customTo).toISOString() : "",
            };
        }
        const now = new Date();
        return {
            from: iso(new Date(now.getTime() - RANGE_S[a.range] * 1000)),
            to: iso(now),
        };
    }

    async loadAudit() {
        const a = this.state.audit;
        a.loading = true;
        a.err = "";
        try {
            const { from, to } = this.auditFromTo();
            const d = await this.call("audit_logs", {
                ts_from: from,
                ts_to: to,
                decision: a.decision,
                tool_name: a.tool,
                caller_role: a.role,
                q: a.q,
                limit: a.limit,
                offset: a.offset,
            });
            a.rows = d.rows || [];
            a.total = d.total || 0;
            a.counts = d.counts || {};
        } catch (e) {
            a.err = this.notifyErr(e);
        } finally {
            a.loading = false;
        }
    }

    auditCount(tab) {
        const c = this.state.audit.counts || {};
        if (tab === "") {
            return this.state.audit.total;
        }
        return c[tab] || 0;
    }

    setAuditTab(tab) {
        this.state.audit.decision = tab;
        this.state.audit.offset = 0;
        this.loadAudit();
    }

    resetAuditFilters() {
        const a = this.state.audit;
        Object.assign(a, { q: "", role: "", tool: "", range: "24h", offset: 0 });
        this.loadAudit();
    }

    hasAuditFilters() {
        const a = this.state.audit;
        return !!(a.q || a.role || a.tool || a.range !== "24h");
    }

    openDrawer(row) {
        this.state.drawer = row;
    }

    jumpToAudit(row) {
        this.go("audit");
        this.state.drawer = row;
    }

    auditOutcome(row) {
        if (row.odoo_model && row.odoo_record_id) {
            return `${row.odoo_model}#${row.odoo_record_id} (draft)`;
        }
        return row.error_code || row.deny_reason || "—";
    }

    decisionClass(dec) {
        if (dec === "ALLOW") {
            return "oga-pill--pos";
        }
        if (dec === "DENY") {
            return "oga-pill--neg";
        }
        return "oga-pill--warn";
    }

    async exportAudit() {
        const st = this.state;
        st.exporting = true;
        try {
            const { from, to } = this.auditFromTo();
            const r = await this.call("audit_export", { ts_from: from, ts_to: to });
            const bin = atob(r.data_b64);
            const bytes = new Uint8Array(bin.length);
            for (let i = 0; i < bin.length; i++) {
                bytes[i] = bin.charCodeAt(i);
            }
            const url = URL.createObjectURL(
                new Blob([bytes], { type: "application/gzip" })
            );
            const a = document.createElement("a");
            a.href = url;
            a.download = r.filename || "audit_export.jsonl.gz";
            a.click();
            URL.revokeObjectURL(url);
            const n = r.manifest && r.manifest.row_count;
            this.notifyOk(`Export xong${n != null ? ` — ${n} rows` : ""}.`);
        } catch (e) {
            this.notifyErr(e);
        } finally {
            st.exporting = false;
        }
    }

    // ---------- Scoped API Keys ----------

    async loadKeys() {
        const st = this.state;
        st.keysLoading = true;
        st.keysErr = "";
        try {
            const d = await this.call("keys_list");
            st.keys = d.keys || [];
            try {
                const p = await this.call("policy");
                st.policies = p.roles || {};
            } catch (_e) {
                st.policies = {};
            }
            await this.loadCreds();
        } catch (e) {
            st.keysErr = this.notifyErr(e);
        } finally {
            st.keysLoading = false;
        }
    }

    keyStatus(k) {
        if (!k.is_active) {
            return "Revoked";
        }
        if (k.is_expired) {
            return "Expired";
        }
        return "Active";
    }

    filteredKeys() {
        const st = this.state;
        const q = (st.keysQ || "").toLowerCase();
        return (st.keys || []).filter((k) => {
            const status = this.keyStatus(k);
            if (st.keysTab === "active" && status !== "Active") {
                return false;
            }
            if (st.keysTab === "revoked" && status === "Active") {
                return false;
            }
            if (q && !k.caller_id.toLowerCase().includes(q) && !k.caller_role.includes(q)) {
                return false;
            }
            return true;
        });
    }

    rolePreview() {
        const role = this.state.createKey.role;
        const p = (this.state.policies || {})[role];
        if (!p) {
            return "";
        }
        if (typeof p === "string") {
            return p;
        }
        const allow = p.allow || [];
        const deny = p.deny || [];
        let txt =
            `Allowed: ${allow.includes("*") ? "all tools" : `${allow.length} tools`} · ` +
            `Denied: ${deny.length ? deny.join(", ") : "none"}`;
        const fr = p.field_redactions || {};
        const frTxt = Object.entries(fr)
            .map(([tool, fields]) => `${tool}: ${(fields || []).join("/")} hidden`)
            .join("; ");
        if (frTxt) {
            txt += ` · Field redaction: ${frTxt}`;
        }
        return txt;
    }

    expiryIso() {
        const k = this.state.createKey;
        if (k.expiry === "custom") {
            return k.customDate ? new Date(k.customDate).toISOString() : "";
        }
        const days = parseInt(k.expiry, 10);
        return new Date(Date.now() + days * 86400 * 1000).toISOString();
    }

    async doCreateKey() {
        const st = this.state;
        st.savingKey = true;
        try {
            const r = await this.call("keys_create", {
                caller_id: st.createKey.callerId,
                caller_role: st.createKey.role,
                expires_at: this.expiryIso(),
            });
            st.newKey = r;
            st.keyAck = false;
            await this.loadKeys();
        } catch (e) {
            this.notifyErr(e);
        } finally {
            st.savingKey = false;
        }
    }

    closeCreateKey() {
        // Xoa sach plaintext khoi state trinh duyet (one-time reveal).
        this.state.newKey = null;
        this.state.keyAck = false;
        this.state.createKey = { callerId: "", role: "finance", expiry: "90", customDate: "" };
    }

    async doRevokeKey() {
        const st = this.state;
        try {
            await this.call("keys_revoke", {
                key_id: st.revokeKeyId,
                reason: "Revoked from Governed Admin console",
            });
            this.notifyOk("Key da thu hoi.");
            st.revokeKeyId = "";
            await this.loadKeys();
        } catch (e) {
            this.notifyErr(e);
        }
    }

    // ---------- Odoo Key Map (user_odoo_credentials) ----------

    async loadCreds() {
        try {
            const d = await this.call("credentials_list");
            this.state.creds = d.credentials || [];
        } catch (_e) {
            this.state.creds = [];
        }
    }

    activeKeys() {
        return (this.state.keys || []).filter((k) => k.is_active && !k.is_expired);
    }

    attachReady() {
        const a = this.state.attach;
        return (
            a.scoped_key_id &&
            a.odoo_login.trim() &&
            parseInt(a.odoo_uid, 10) > 0 &&
            a.odoo_api_key.trim() &&
            a.expires_at
        );
    }

    async doAttachCred() {
        const a = this.state.attach;
        if (!this.attachReady()) {
            return;
        }
        a.busy = true;
        try {
            await this.call("credentials_attach", {
                scoped_key_id: a.scoped_key_id,
                odoo_login: a.odoo_login.trim(),
                odoo_uid: parseInt(a.odoo_uid, 10),
                odoo_api_key: a.odoo_api_key,
                expires_at: new Date(a.expires_at).toISOString(),
            });
            this.notifyOk("Odoo credential da gan (ma hoa, chi masked).");
            a.odoo_api_key = "";
            a.expires_at = "";
            await this.loadCreds();
        } catch (e) {
            this.notifyErr(e);
        } finally {
            a.busy = false;
        }
    }

    async doRevokeCred() {
        const st = this.state;
        try {
            await this.call("credentials_revoke", {
                scoped_key_id: st.revokeCredId,
                reason: "Revoked from Governed Admin console",
            });
            this.notifyOk("Odoo credential da thu hoi.");
            st.revokeCredId = "";
            await this.loadCreds();
        } catch (e) {
            this.notifyErr(e);
        }
    }

    // ---------- Egress ----------

    async loadEgress() {
        const st = this.state;
        st.egressLoading = true;
        st.egressErr = "";
        try {
            const d = await this.call("egress_get");
            st.egress = d;
            st.egressForm.policy = d.data_egress_policy || "local_only";
            st.egressForm.model = d.extractor_model || EXTRACTOR_MODELS[0];
        } catch (e) {
            st.egressErr = this.notifyErr(e);
        } finally {
            st.egressLoading = false;
        }
    }

    modelOptions() {
        const cur = this.state.egress && this.state.egress.extractor_model;
        const list = [...EXTRACTOR_MODELS];
        if (cur && !list.includes(cur)) {
            list.unshift(cur);
        }
        return list;
    }

    async saveEgress() {
        const st = this.state;
        st.savingEgress = true;
        try {
            const d = await this.call("egress_put", {
                data_egress_policy: st.egressForm.policy,
                extractor_model: st.egressForm.model,
                openrouter_api_key: st.egressForm.newKey,
            });
            st.egress = d;
            st.egressForm.newKey = ""; // xoa key khoi state ngay sau khi luu
            this.notifyOk("Egress config da luu.");
            await this.loadOverview();
        } catch (e) {
            this.notifyErr(e);
        } finally {
            st.savingEgress = false;
        }
    }

    async testZdr() {
        const st = this.state;
        st.zdrLoading = true;
        st.zdr = null;
        try {
            st.zdr = await this.call("egress_test_zdr");
        } catch (e) {
            st.zdr = { ok: false, error: this.notifyErr(e) };
        } finally {
            st.zdrLoading = false;
        }
    }
}

registry.category("actions").add("governed_admin.console", GovernedAdminConsole);
