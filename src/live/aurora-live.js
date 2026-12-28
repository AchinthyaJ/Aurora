/* Aurora Live minimal progressive-enhancement runtime.
 * Zero dependencies, zero eval, zero virtual DOM, strict CSP compatible.
 * Loaded ONLY on pages containing interactive data-aurora-* attributes.
 */
(function () {
  "use strict";
  var seq = 0;
  var latest = Object.create(null);

  function csrfToken() {
    var m = document.querySelector('meta[name="aurora-csrf"]');
    return m ? (m.getAttribute("content") || "") : "";
  }

  function announce(msg) {
    var box = document.getElementById("aurora-live-status");
    if (!box) {
      box = document.createElement("div");
      box.id = "aurora-live-status";
      box.setAttribute("aria-live", "polite");
      box.setAttribute("role", "status");
      box.style.cssText = "position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)";
      document.body.appendChild(box);
    }
    box.textContent = msg;
  }

  function applySwap(target, mode, html) {
    if (!target) return;
    if (mode === "text") {
      target.textContent = html;
    } else if (mode === "outer") {
      target.outerHTML = html;
    } else if (mode === "append") {
      target.insertAdjacentHTML("beforeend", html);
    } else if (mode === "prepend") {
      target.insertAdjacentHTML("afterbegin", html);
    } else {
      target.innerHTML = html;
    }
  }

  function dispatch(el, body) {
    var action = el.getAttribute("data-aurora-action");
    if (!action || el.getAttribute("aria-busy") === "true") return;
    var confirmMsg = el.getAttribute("data-aurora-confirm");
    if (confirmMsg && !window.confirm(confirmMsg)) return;
    var targetSel = el.getAttribute("data-aurora-target");
    var target = targetSel ? document.querySelector(targetSel) : null;
    var swap = el.getAttribute("data-aurora-swap") || "inner";
    var url = el.getAttribute("data-aurora-url") || "/_aurora/live";
    var mySeq = ++seq;
    var key = targetSel || action;
    latest[key] = mySeq;

    el.setAttribute("aria-busy", "true");
    var headers = {
      "X-Aurora-Action": action,
      "X-Aurora-Seq": String(mySeq),
      "X-Requested-With": "aurora-live"
    };
    var tok = csrfToken();
    if (tok) headers["X-Aurora-CSRF"] = tok;

    fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: headers,
      body: body || null
    })
      .then(function (res) {
        if (!res.ok) throw new Error("HTTP " + res.status);
        return res.text();
      })
      .then(function (html) {
        if (latest[key] !== mySeq) return; /* discard stale out-of-order response */
        applySwap(target, swap, html);
        announce("Updated");
      })
      .catch(function (err) {
        announce("Action failed: " + err.message);
      })
      .finally(function () {
        el.removeAttribute("aria-busy");
      });
  }

  document.addEventListener("click", function (ev) {
    var el = ev.target && ev.target.closest ? ev.target.closest("[data-aurora-action]") : null;
    if (!el || el.tagName === "FORM") return;
    ev.preventDefault();
    dispatch(el, null);
  });

  document.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (!form || !form.hasAttribute || !form.hasAttribute("data-aurora-action")) return;
    ev.preventDefault();
    dispatch(form, new FormData(form));
  });
})();
