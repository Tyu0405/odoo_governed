/* Trang chat so thu chi - goi /chat/api/* voi CSRF + cookie session.
   Khong CDN, khong framework - HTML thuan render bang textContent (an toan). */
(function () {
  "use strict";

  var state = {
    csrf: "",
    thread: "default",
    pending: null,
    receipt: null /* {filename, content_base64} */,
    sending: false
  };

  var scroll = document.getElementById("chat-scroll");
  var form = document.getElementById("chat-form");
  var text = document.getElementById("chat-text");
  var sendBtn = document.getElementById("chat-send");
  var card = document.getElementById("confirm-card");
  var cardTool = document.getElementById("confirm-tool");
  var cardPreview = document.getElementById("confirm-preview");
  var cardExp = document.getElementById("confirm-exp");
  var picker = document.getElementById("thread-picker");
  var receiptNote = document.getElementById("receipt-note");
  var fileInput = document.getElementById("receipt-file");

  function api(path, opts) {
    opts = opts || {};
    opts.headers = Object.assign(
      { "Content-Type": "application/json" },
      opts.headers || {}
    );
    if (opts.method && opts.method !== "GET") {
      opts.headers["x-ogov-chat-csrf"] = state.csrf;
    }
    opts.credentials = "same-origin";
    return fetch(path, opts).then(function (r) {
      if (r.status === 401) {
        window.location.href = "/chat/login";
        throw new Error("unauthenticated");
      }
      return r.json().then(function (j) { return { status: r.status, body: j }; });
    });
  }

  function scrollBottom() { scroll.scrollTop = scroll.scrollHeight; }

  function bubble(role, content) {
    var el = document.createElement("div");
    el.className = "bubble bubble-" + role;
    el.textContent = content;
    scroll.appendChild(el);
    scrollBottom();
    return el;
  }

  function systemNote(content) {
    var el = document.createElement("div");
    el.className = "note";
    el.textContent = content;
    scroll.appendChild(el);
    scrollBottom();
  }

  function showPending(p) {
    state.pending = p;
    if (!p) { card.hidden = true; return; }
    cardTool.textContent = p.tool || "?";
    cardExp.textContent = p.expires_at ? "hết hạn " + p.expires_at : "";
    cardPreview.textContent = JSON.stringify(p.preview, null, 2);
    card.hidden = false;
  }

  function renderResult(data) {
    if (data.kind === "confirm") {
      if (data.text) systemNote(data.text);
      showPending(data.pending);
      return;
    }
    showPending(null);
    if (data.text) bubble("assistant", data.text);
    if (data.abstained) systemNote("(Agent abstain: thiếu nguồn citation)");
  }

  function loadHistory() {
    api("/chat/api/history?thread=" + encodeURIComponent(state.thread))
      .then(function (res) {
        if (!res.body.ok) return;
        scroll.innerHTML = "";
        var msgs = res.body.data.messages || [];
        msgs.forEach(function (m) {
          if (m.role === "human" || m.role === "user") bubble("user", m.content);
          else if (m.role === "ai" || m.role === "assistant") bubble("assistant", m.content);
        });
        showPending(res.body.data.pending || null);
      })
      .catch(function () {});
  }

  function loadThreads() {
    api("/chat/api/threads")
      .then(function (res) {
        if (!res.body.ok) return;
        var list = res.body.data.threads || [];
        picker.innerHTML = "";
        var seen = false;
        list.forEach(function (t) {
          var opt = document.createElement("option");
          opt.value = t.slug;
          opt.textContent = t.slug;
          picker.appendChild(opt);
          if (t.slug === state.thread) seen = true;
        });
        if (!seen) {
          var opt = document.createElement("option");
          opt.value = state.thread;
          opt.textContent = state.thread;
          picker.appendChild(opt);
        }
        picker.value = state.thread;
      })
      .catch(function () {});
  }

  picker.addEventListener("change", function () {
    state.thread = picker.value || "default";
    loadHistory();
  });

  document.getElementById("new-thread").addEventListener("click", function () {
    var slug = "t" + Date.now().toString(36);
    state.thread = slug;
    loadThreads();
    scroll.innerHTML = "";
    showPending(null);
  });

  fileInput.addEventListener("change", function () {
    var f = fileInput.files && fileInput.files[0];
    if (!f) { state.receipt = null; receiptNote.hidden = true; return; }
    var reader = new FileReader();
    reader.onload = function () {
      var dataUrl = String(reader.result || "");
      var b64 = dataUrl.slice(dataUrl.indexOf(",") + 1);
      state.receipt = { filename: f.name || "receipt", content_base64: b64 };
      receiptNote.textContent = "Đính kèm: " + (f.name || "receipt") + " (bấm ✕ để bỏ)";
      receiptNote.hidden = false;
    };
    reader.readAsDataURL(f);
  });
  receiptNote.addEventListener("click", function () {
    state.receipt = null;
    fileInput.value = "";
    receiptNote.hidden = true;
  });

  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    if (state.sending) return;
    var msg = text.value.trim();
    if (!msg && !state.receipt) return;
    bubble("user", msg || ("[Hóa đơn: " + state.receipt.filename + "]"));
    text.value = "";
    state.sending = true;
    sendBtn.disabled = true;
    var payload = { message: msg, thread: state.thread };
    if (state.receipt) payload.receipt = state.receipt;
    api("/chat/api/message", { method: "POST", body: JSON.stringify(payload) })
      .then(function (res) {
        if (res.body.ok) renderResult(res.body.data);
        else systemNote("Lỗi: " + ((res.body.error && res.body.error.message) || "unknown"));
      })
      .catch(function () { systemNote("Lỗi kết nối máy chủ"); })
      .finally(function () {
        state.sending = false;
        sendBtn.disabled = false;
        if (state.receipt) { state.receipt = null; fileInput.value = ""; receiptNote.hidden = true; }
      });
  });

  function sendConfirm(decision) {
    var cid = (state.pending && state.pending.confirm_id) || "";
    api("/chat/api/confirm", {
      method: "POST",
      body: JSON.stringify({
        decision: decision,
        confirm_id: cid,
        thread: state.thread
      })
    })
      .then(function (res) {
        if (res.body.ok) renderResult(res.body.data);
        else systemNote("Lỗi: " + ((res.body.error && res.body.error.message) || "unknown"));
      })
      .catch(function () { systemNote("Lỗi kết nối máy chủ"); });
  }
  document.getElementById("confirm-yes").addEventListener("click", function () {
    sendConfirm("approve"); showPending(null);
  });
  document.getElementById("confirm-no").addEventListener("click", function () {
    sendConfirm("reject"); showPending(null);
  });

  document.getElementById("logout-btn").addEventListener("click", function () {
    api("/chat/api/logout", { method: "POST", body: "{}" })
      .finally(function () { window.location.href = "/chat/login"; });
  });

  /* Boot: lay csrf tu session, roi load thread + history. */
  api("/chat/api/session")
    .then(function (res) {
      if (!res.body.ok) return;
      state.csrf = res.body.csrf;
      document.getElementById("caller-id").textContent = res.body.caller_id || "";
      loadThreads();
      loadHistory();
    })
    .catch(function () {});
})();
