"use strict";

(function () {
  var form = document.getElementById("login-form");
  var errorBox = document.getElementById("login-error");
  var submit = document.getElementById("login-submit");

  function showError(msg) {
    errorBox.textContent = msg;
    errorBox.hidden = false;
  }

  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    errorBox.hidden = true;
    submit.disabled = true;
    var key = document.getElementById("admin-key").value;

    fetch("/admin/api/login", {
      method: "POST",
      credentials: "same-origin",
      headers: { "content-type": "application/json" },
      body: JSON.stringify({ api_key: key }),
    })
      .then(function (resp) {
        if (resp.status === 429) {
          showError("Too many attempts. Try again in a minute.");
          return null;
        }
        if (resp.status === 401 || resp.status === 403) {
          showError("Invalid admin key.");
          return null;
        }
        if (!resp.ok) {
          showError("Sign-in failed (" + resp.status + ").");
          return null;
        }
        window.location.assign("/admin/");
        return resp;
      })
      .catch(function () {
        showError("Network error. Check that the service is reachable.");
      })
      .finally(function () {
        submit.disabled = false;
      });
  });
})();
