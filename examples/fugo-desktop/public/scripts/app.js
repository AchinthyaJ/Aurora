/* Aurora Fusion — Fugo Desktop Showcase frontend controller.
 * Zero frameworks, zero eval, zero external network requests.
 * All native calls pass through Aurora Fusion's strictly allowlisted IPC bridge.
 */
(function () {
  "use strict";

  var webview = window.chrome && window.chrome.webview;
  var transport = webview ? location.origin : "aurora://app";
  var DEMO_INSTANCES = [
    {
      id: "alpine",
      name: "Aurora Alpine",
      cta: "OPEN ALPINE",
      edition: "Preview",
      version: "v2.1 Demo",
      summary: "Stylized golden-hour showcase profile configured with Aurora Fusion custom URI asset loading and zero open TCP ports."
    },
    {
      id: "fabric",
      name: "Fabric Lab",
      cta: "OPEN FABRIC LAB",
      edition: "Sandbox",
      version: "v1.4 Demo",
      summary: "Sample modular profile demonstrating instant instance switching and persistent preference storage."
    },
    {
      id: "fugo-dev",
      name: "fugo-dev",
      cta: "OPEN FUGO DEV",
      edition: "Internal",
      version: "main (mock)",
      summary: "Developer preview preset illustrating strict CSP delivery, borderless rounded corners, and native window state events."
    },
    {
      id: "classic",
      name: "Classic 1.20.4",
      cta: "OPEN CLASSIC",
      edition: "Archive",
      version: "Mock Entry",
      summary: "Placeholder archive entry for visual comparison with the original launcher layout. No game files are bundled or launched."
    }
  ];

  var DEMO_MODS = [
    { name: "Atmosphere Shaders (Demo)", meta: "Visual preset • v0.8", status: "Enabled" },
    { name: "Crisp Typography Pack (Demo)", meta: "UI enhancement • v1.2", status: "Enabled" },
    { name: "Low-Power Frame Cap (Demo)", meta: "Performance • v2.0", status: "Optional" },
    { name: "Waypoint Overlay (Demo)", meta: "Utility • v0.5", status: "Disabled" }
  ];

  var DEMO_SERVERS = [
    { name: "Local Preview Sandbox", meta: "Offline mock • 0 players", status: "Ready" },
    { name: "Creative Showcase Realm", meta: "Static sample entry", status: "Offline" },
    { name: "Community Playtest (Demo)", meta: "No network request sent", status: "Offline" }
  ];

  var state = {
    profileName: "DeathDragon13",
    selectedInstance: "alpine",
    accent: "emerald",
    vignette: "balanced",
    greetingMode: "auto",
    reduceMotion: false
  };

  function fusionCall(capability, extra) {
    var h = webview || window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.aurora;
    if (!h) return false;
    var payload = { capability: capability };
    if (extra) {
      Object.keys(extra).forEach(function (k) { payload[k] = extra[k]; });
    }
    h.postMessage(payload);
    return true;
  }

  function currentInstance() {
    for (var i = 0; i < DEMO_INSTANCES.length; i++) {
      if (DEMO_INSTANCES[i].id === state.selectedInstance) return DEMO_INSTANCES[i];
    }
    return DEMO_INSTANCES[0];
  }

  function greetingPrefix() {
    if (state.greetingMode === "evening") return "GOOD EVENING,";
    if (state.greetingMode === "welcome") return "WELCOME BACK,";
    var hr = new Date().getHours();
    if (hr < 12) return "GOOD MORNING,";
    if (hr < 18) return "GOOD AFTERNOON,";
    return "GOOD EVENING,";
  }

  function applyState() {
    document.body.setAttribute("data-accent", state.accent);
    document.body.setAttribute("data-vignette", state.vignette);
    document.body.classList.toggle("reduce-motion", !!state.reduceMotion);

    var safeName = (state.profileName || "Pilot").slice(0, 28);
    document.getElementById("profile-name").textContent = safeName;
    document.getElementById("profile-avatar").textContent = safeName.charAt(0).toUpperCase();
    document.getElementById("greeting-prefix").textContent = greetingPrefix();
    document.getElementById("greeting-name").textContent = safeName.toUpperCase();
    document.getElementById("input-profile").value = safeName;

    var inst = currentInstance();
    document.getElementById("cta-label").textContent = inst.cta;

    var motBtn = document.getElementById("toggle-motion");
    motBtn.setAttribute("aria-checked", state.reduceMotion ? "true" : "false");
    motBtn.textContent = state.reduceMotion ? "On" : "Off";

    document.querySelectorAll("#accent-swatches .swatch").forEach(function (el) {
      el.classList.toggle("active", el.getAttribute("data-accent") === state.accent);
    });
    document.querySelectorAll("#vignette-swatches .swatch").forEach(function (el) {
      el.classList.toggle("active", el.getAttribute("data-vignette") === state.vignette);
    });
    document.querySelectorAll("#greeting-swatches .swatch").forEach(function (el) {
      el.classList.toggle("active", el.getAttribute("data-greeting") === state.greetingMode);
    });

    renderInstances();
  }

  function persistSettings() {
    var status = document.getElementById("save-status");
    if (!fusionCall("settings.save", { data: state })) {
      status.textContent = "Preview mode: settings active for this session.";
    }
  }

  function renderInstances() {
    var strip = document.getElementById("instance-strip");
    strip.textContent = "";
    DEMO_INSTANCES.forEach(function (inst) {
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "instance-tab" + (inst.id === state.selectedInstance ? " active" : "");
      btn.setAttribute("role", "tab");
      btn.setAttribute("aria-selected", inst.id === state.selectedInstance ? "true" : "false");
      btn.textContent = inst.name;
      btn.addEventListener("click", function () {
        state.selectedInstance = inst.id;
        applyState();
        persistSettings();
      });
      strip.appendChild(btn);
    });

    var grid = document.getElementById("instances-grid");
    grid.textContent = "";
    DEMO_INSTANCES.forEach(function (inst) {
      var card = document.createElement("button");
      card.type = "button";
      card.className = "inst-card" + (inst.id === state.selectedInstance ? " active" : "");

      var n = document.createElement("div");
      n.className = "inst-card-name";
      n.textContent = inst.name;
      var m = document.createElement("div");
      m.className = "inst-card-meta";
      m.textContent = inst.edition + " • " + inst.version;
      var d = document.createElement("div");
      d.className = "inst-card-desc";
      d.textContent = inst.summary;

      card.appendChild(n);
      card.appendChild(m);
      card.appendChild(d);
      card.addEventListener("click", function () {
        state.selectedInstance = inst.id;
        applyState();
        persistSettings();
      });
      grid.appendChild(card);
    });
  }

  function renderStaticLists() {
    var modsEl = document.getElementById("mods-list");
    DEMO_MODS.forEach(function (item) {
      modsEl.appendChild(makeRow(item.name, item.meta, item.status));
    });
    var srvEl = document.getElementById("servers-list");
    DEMO_SERVERS.forEach(function (item) {
      srvEl.appendChild(makeRow(item.name, item.meta, item.status));
    });
  }

  function makeRow(title, sub, badge) {
    var row = document.createElement("div");
    row.className = "list-row";
    var left = document.createElement("div");
    var t = document.createElement("div");
    t.className = "row-title";
    t.textContent = title;
    var s = document.createElement("div");
    s.className = "row-sub";
    s.textContent = sub;
    left.appendChild(t);
    left.appendChild(s);
    var chip = document.createElement("span");
    chip.className = "chip";
    chip.textContent = badge;
    row.appendChild(left);
    row.appendChild(chip);
    return row;
  }

  function navigate(page) {
    document.querySelectorAll(".nav-item").forEach(function (b) {
      var active = b.getAttribute("data-page") === page;
      b.classList.toggle("active", active);
      if (active) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    document.querySelectorAll(".stage .view").forEach(function (v) {
      var show = v.id === "view-" + page;
      if (show) {
        v.hidden = false;
        if (!state.reduceMotion) {
          v.classList.add("entering");
          requestAnimationFrame(function () {
            v.classList.remove("entering");
          });
        }
      } else {
        v.hidden = true;
      }
    });
  }

  function openInstanceModal() {
    var inst = currentInstance();
    document.getElementById("modal-edition").textContent = inst.edition;
    document.getElementById("modal-title").textContent = inst.name;
    document.getElementById("modal-summary").textContent = inst.summary;
    var specs = document.getElementById("modal-specs");
    specs.textContent = "";
    [
      ["Version", inst.version],
      ["Transport", transport + " (0 ports)"],
      ["Renderer", webview ? "WebView2" : "WebKit2GTK 4.1"],
      ["Shell Exec", "Blocked"]
    ].forEach(function (pair) {
      var box = document.createElement("div");
      box.className = "spec-box";
      var k = document.createElement("div");
      k.className = "spec-key";
      k.textContent = pair[0];
      var v = document.createElement("div");
      v.className = "spec-val";
      v.textContent = pair[1];
      box.appendChild(k);
      box.appendChild(v);
      specs.appendChild(box);
    });
    document.getElementById("instance-modal").hidden = false;
  }

  function closeInstanceModal() {
    document.getElementById("instance-modal").hidden = true;
  }

  /* Wire native window events */
  window.addEventListener("aurora:window-state", function (ev) {
    var d = ev.detail || {};
    var shell = document.getElementById("window-shell");
    shell.classList.toggle("maximized", !!d.maximized);
    shell.classList.toggle("fullscreen", !!d.fullscreen);
    var wc = document.getElementById("win-controls");
    wc.classList.toggle("hidden", !!d.decorationFallback);
  });

  window.addEventListener("aurora:app-info", function (ev) {
    var d = ev.detail || {};
    var box = document.getElementById("runtime-meta");
    box.textContent =
      "Runtime: " + (d.framework || "Aurora Fusion") +
      (webview ? " • WebView2 " + (d.webview2 || "?") : " • WebKitGTK " + (d.webkit || "?") +
      " • GTK " + (d.gtk || "?")) +
      " • Borderless: " + (d.borderless ? "active" : "native fallback") +
      " • Transport: " + transport + " (zero open TCP ports)";
  });

  window.addEventListener("aurora:settings", function (ev) {
    var d = (ev.detail && ev.detail.data) || {};
    if (typeof d.profileName === "string" && d.profileName.length >= 1 && d.profileName.length <= 28) {
      state.profileName = d.profileName;
    }
    if (typeof d.selectedInstance === "string") state.selectedInstance = d.selectedInstance;
    if (typeof d.accent === "string") state.accent = d.accent;
    if (typeof d.vignette === "string") state.vignette = d.vignette;
    if (typeof d.greetingMode === "string") state.greetingMode = d.greetingMode;
    if (typeof d.reduceMotion === "boolean") state.reduceMotion = d.reduceMotion;
    if (ev.detail && ev.detail.recovered) {
      document.getElementById("save-status").textContent = "Recovered default preferences after invalid settings file.";
    }
    applyState();
  });

  window.addEventListener("aurora:settings-saved", function (ev) {
    var ok = ev.detail && ev.detail.ok;
    var el = document.getElementById("save-status");
    el.textContent = ok ? "Preferences saved atomically." : "Failed to save preferences.";
  });

  /* Wire UI controls */
  document.querySelectorAll(".nav-item").forEach(function (btn) {
    btn.addEventListener("click", function () {
      navigate(btn.getAttribute("data-page"));
    });
  });

  document.getElementById("profile-btn").addEventListener("click", function () { navigate("settings"); });
  document.getElementById("primary-cta").addEventListener("click", openInstanceModal);
  document.getElementById("modal-close").addEventListener("click", closeInstanceModal);
  document.getElementById("modal-done").addEventListener("click", closeInstanceModal);
  document.getElementById("instance-modal").addEventListener("click", function (ev) {
    if (ev.target.id === "instance-modal") closeInstanceModal();
  });

  document.getElementById("win-min").addEventListener("click", function () { fusionCall("window.minimize"); });
  document.getElementById("win-max").addEventListener("click", function () { fusionCall("window.toggle_maximize"); });
  document.getElementById("win-close").addEventListener("click", function () { fusionCall("window.close"); });
  document.getElementById("toggle-fullscreen").addEventListener("click", function () { fusionCall("window.toggle_fullscreen"); });

  /* Draggable custom titlebar (never intercepts buttons, inputs, or nav controls) */
  document.querySelector(".topbar").addEventListener("mousedown", function (ev) {
    if (ev.button !== 0) return;
    if (ev.target.closest("button, a, input, select, textarea, .nav-pill, .profile-pill, .win-controls")) return;
    fusionCall("window.begin_drag");
  });

  document.querySelectorAll("#accent-swatches .swatch").forEach(function (b) {
    b.addEventListener("click", function () { state.accent = b.getAttribute("data-accent"); applyState(); persistSettings(); });
  });
  document.querySelectorAll("#vignette-swatches .swatch").forEach(function (b) {
    b.addEventListener("click", function () { state.vignette = b.getAttribute("data-vignette"); applyState(); persistSettings(); });
  });
  document.querySelectorAll("#greeting-swatches .swatch").forEach(function (b) {
    b.addEventListener("click", function () { state.greetingMode = b.getAttribute("data-greeting"); applyState(); persistSettings(); });
  });
  document.getElementById("save-profile-btn").addEventListener("click", function () {
    var val = document.getElementById("input-profile").value.trim().slice(0, 28);
    if (val) {
      state.profileName = val;
      applyState();
      persistSettings();
    }
  });
  document.getElementById("toggle-motion").addEventListener("click", function () {
    state.reduceMotion = !state.reduceMotion;
    applyState();
    persistSettings();
  });

  window.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape") closeInstanceModal();
  });

  renderStaticLists();
  applyState();
  fusionCall("settings.load");
  fusionCall("app.get_info");
  /* Report interactive frame on next animation frame */
  requestAnimationFrame(function () {
    fusionCall("app.ready");
  });
})();
