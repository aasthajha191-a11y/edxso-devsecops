(() => {
  "use strict";

  const cfg = window.__APP_CONFIG__;
  if (!cfg || !cfg.API_BASE_URL) {
    throw new Error("Missing runtime API_BASE_URL configuration (config.js).");
  }
  const API_BASE = cfg.API_BASE_URL.replace(/\/+$/, "");

  // Keep JWT strictly in memory/sessionStorage (never localStorage) to reduce persistence blast radius.
  const TOKEN_KEY = "edxso_session_token";
  let token = sessionStorage.getItem(TOKEN_KEY) || "";
  let pollTimer = null;

  const $ = (id) => document.getElementById(id);

  function showBanner(message, kind = "ok") {
    const el = $("status-banner");
    el.textContent = message;
    el.className = `banner ${kind}`;
    el.classList.remove("hidden");
  }

  function clearBanner() {
    $("status-banner").classList.add("hidden");
  }

  function genIdempotencyKey() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") {
      return `web-${window.crypto.randomUUID()}`;
    }
    return `web-${Date.now()}-${Math.floor(Math.random() * 1e9)}`;
  }

  async function apiFetch(path, options = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, options.headers || {});
    if (token) {
      headers.Authorization = `Bearer ${token}`;
    }
    const resp = await fetch(`${API_BASE}${path}`, Object.assign({}, options, { headers }));
    const reqId = resp.headers.get("X-Request-ID") || "-";
    let body = null;
    try {
      body = await resp.json();
    } catch (_err) {
      body = null;
    }
    if (!resp.ok) {
      const msg = (body && body.detail) ? String(body.detail) : `HTTP ${resp.status}`;
      const err = new Error(`${msg} (request_id: ${reqId})`);
      err.status = resp.status;
      throw err;
    }
    return { data: body, requestId: reqId };
  }

  function setAuthenticatedView(authenticated, user = null) {
    $("auth-section").classList.toggle("hidden", authenticated);
    $("studio-section").classList.toggle("hidden", !authenticated);
    $("user-controls").classList.toggle("hidden", !authenticated);
    if (authenticated && user) {
      $("user-label").textContent = `${user.username} (${user.role})`;
    }
    if (!authenticated && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function safeTextCell(textValue) {
    const td = document.createElement("td");
    td.textContent = textValue == null ? "-" : String(textValue);
    return td;
  }

  function codeCell(textValue, truncateLen = 0) {
    const td = document.createElement("td");
    const code = document.createElement("code");
    const raw = textValue == null ? "-" : String(textValue);
    code.textContent = truncateLen && raw.length > truncateLen ? `${raw.slice(0, truncateLen)}…` : raw;
    code.title = raw;
    td.appendChild(code);
    return td;
  }

  async function refreshAll() {
    if (!token) return;
    try {
      const [meRes, jobsRes, ledgerRes] = await Promise.all([
        apiFetch("/me"),
        apiFetch("/jobs?limit=25"),
        apiFetch("/credits/ledger?limit=25"),
      ]);
      const me = meRes.data;
      setAuthenticatedView(true, me);
      $("metric-balance").textContent = String(me.credit_balance);
      $("metric-reserved").textContent = String(me.reserved_credits);
      $("metric-available").textContent = String(me.available_credits);

      const jobsTbody = $("jobs-tbody");
      jobsTbody.replaceChildren();
      const jobs = jobsRes.data || [];
      if (jobs.length === 0) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 7;
        td.className = "muted center";
        td.textContent = "No jobs yet.";
        tr.appendChild(td);
        jobsTbody.appendChild(tr);
      } else {
        for (const job of jobs) {
          const tr = document.createElement("tr");
          tr.appendChild(codeCell(job.id, 8));
          tr.appendChild(safeTextCell(job.prompt.length > 52 ? `${job.prompt.slice(0, 52)}…` : job.prompt));

          const statusTd = document.createElement("td");
          const pill = document.createElement("span");
          pill.className = `pill ${job.status}`;
          pill.textContent = job.status;
          statusTd.appendChild(pill);
          tr.appendChild(statusTd);

          tr.appendChild(safeTextCell(`${job.credit_cost} / ${job.billed ? "YES" : "NO"}`));
          tr.appendChild(safeTextCell(job.retry_count));
          tr.appendChild(codeCell(job.request_id, 10));

          const actionTd = document.createElement("td");
          if (job.status === "QUEUED") {
            const btn = document.createElement("button");
            btn.className = "btn btn-secondary btn-sm";
            btn.type = "button";
            btn.textContent = "Cancel";
            btn.addEventListener("click", () => handleJobAction(`/jobs/${job.id}/cancel`, "Job cancelled (0 credits charged)."));
            actionTd.appendChild(btn);
          } else if (job.status === "FAILED" && !job.billed) {
            const btn = document.createElement("button");
            btn.className = "btn btn-secondary btn-sm";
            btn.type = "button";
            btn.textContent = "Retry";
            btn.addEventListener("click", () => handleJobAction(`/jobs/${job.id}/retry`, "Job re-queued safely."));
            actionTd.appendChild(btn);
          } else {
            actionTd.textContent = "-";
          }
          tr.appendChild(actionTd);
          jobsTbody.appendChild(tr);
        }
      }

      const ledgerTbody = $("ledger-tbody");
      ledgerTbody.replaceChildren();
      const entries = ledgerRes.data || [];
      if (entries.length === 0) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 6;
        td.className = "muted center";
        td.textContent = "No ledger entries yet.";
        tr.appendChild(td);
        ledgerTbody.appendChild(tr);
      } else {
        for (const e of entries) {
          const tr = document.createElement("tr");
          tr.appendChild(safeTextCell(new Date(e.created_at).toLocaleString()));
          tr.appendChild(safeTextCell(e.entry_type));
          tr.appendChild(safeTextCell(e.delta > 0 ? `+${e.delta}` : String(e.delta)));
          tr.appendChild(safeTextCell(e.balance_after));
          tr.appendChild(safeTextCell(e.reason));
          tr.appendChild(codeCell(e.job_id || "-", 8));
          ledgerTbody.appendChild(tr);
        }
      }
    } catch (err) {
      if (err.status === 401) {
        sessionStorage.removeItem(TOKEN_KEY);
        token = "";
        setAuthenticatedView(false);
      }
      showBanner(err.message, "error");
    }
  }

  async function handleJobAction(path, successMsg) {
    try {
      await apiFetch(path, { method: "POST" });
      showBanner(successMsg, "ok");
      await refreshAll();
    } catch (err) {
      showBanner(err.message, "error");
    }
  }

  function startPolling() {
    if (pollTimer) clearInterval(pollTimer);
    pollTimer = setInterval(refreshAll, 5000);
  }

  // Event wiring
  $("tab-login").addEventListener("click", () => {
    $("tab-login").classList.add("active");
    $("tab-register").classList.remove("active");
    $("login-form").classList.remove("hidden");
    $("register-form").classList.add("hidden");
    clearBanner();
  });

  $("tab-register").addEventListener("click", () => {
    $("tab-register").classList.add("active");
    $("tab-login").classList.remove("active");
    $("register-form").classList.remove("hidden");
    $("login-form").classList.add("hidden");
    clearBanner();
  });

  $("login-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    clearBanner();
    try {
      const res = await apiFetch("/auth/login", {
        method: "POST",
        body: JSON.stringify({
          email: $("login-email").value.trim(),
          password: $("login-password").value,
        }),
      });
      token = res.data.access_token;
      sessionStorage.setItem(TOKEN_KEY, token);
      showBanner(`Signed in as ${res.data.user.username} (request_id: ${res.requestId})`, "ok");
      await refreshAll();
      startPolling();
    } catch (err) {
      showBanner(err.message, "error");
    }
  });

  $("register-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    clearBanner();
    try {
      const res = await apiFetch("/auth/register", {
        method: "POST",
        body: JSON.stringify({
          email: $("reg-email").value.trim(),
          username: $("reg-username").value.trim(),
          password: $("reg-password").value,
        }),
      });
      token = res.data.access_token;
      sessionStorage.setItem(TOKEN_KEY, token);
      showBanner(`Account created (${res.data.user.credit_balance} synthetic credits granted).`, "ok");
      await refreshAll();
      startPolling();
    } catch (err) {
      showBanner(err.message, "error");
    }
  });

  $("generate-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    clearBanner();
    const idemInput = $("job-idem").value.trim();
    const idemKey = idemInput || genIdempotencyKey();
    try {
      const res = await apiFetch("/generate", {
        method: "POST",
        headers: { "Idempotency-Key": idemKey },
        body: JSON.stringify({
          prompt: $("job-prompt").value.trim(),
          aspect_ratio: $("job-ratio").value,
          duration_seconds: Number($("job-duration").value),
          idempotency_key: idemKey,
        }),
      });
      const dedup = res.data.deduplicated ? " (deduplicated replay — no new job created)" : "";
      showBanner(`Job ${res.data.id} status: ${res.data.status}${dedup} [request_id: ${res.requestId}]`, "ok");
      $("job-idem").value = "";
      await refreshAll();
    } catch (err) {
      showBanner(err.message, "error");
    }
  });

  $("refresh-btn").addEventListener("click", refreshAll);

  $("logout-btn").addEventListener("click", () => {
    sessionStorage.removeItem(TOKEN_KEY);
    token = "";
    setAuthenticatedView(false);
    showBanner("Signed out.", "ok");
  });

  // Boot
  if (token) {
    refreshAll().then(startPolling);
  }
})();
