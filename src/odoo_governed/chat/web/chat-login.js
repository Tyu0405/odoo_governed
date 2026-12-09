/* Dang nhap trang chat - POST scoped key -> cookie ogov_chat + csrf. */
(function () {
  "use strict";
  var form = document.getElementById("login-form");
  var errBox = document.getElementById("login-error");
  var submit = document.getElementById("login-submit");

  function showError(msg) {
    errBox.textContent = msg;
    errBox.hidden = false;
  }

  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    errBox.hidden = true;
    submit.disabled = true;
    var key = document.getElementById("chat-key").value.trim();
    fetch("/chat/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: key }),
      credentials: "same-origin"
    })
      .then(function (r) { return r.json().then(function (j) { return { status: r.status, body: j }; }); })
      .then(function (res) {
        if (res.status === 200 && res.body.ok) {
          window.location.href = "/chat/";
        } else {
          showError((res.body.error && res.body.error.message) || "Dang nhap that bai");
        }
      })
      .catch(function () { showError("Khong ket noi duoc may chu"); })
      .finally(function () { submit.disabled = false; });
  });
})();
