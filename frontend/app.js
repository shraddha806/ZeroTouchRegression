const views = document.querySelectorAll(".view");
const tabs = document.querySelectorAll(".tab");

function show(name) {
  views.forEach((view) => view.classList.toggle("hidden", view.id !== name));
  tabs.forEach((tab) => tab.classList.toggle("active", tab.dataset.view === name));
}

tabs.forEach((tab) => tab.addEventListener("click", () => show(tab.dataset.view)));

function clock(ms) {
  if (ms == null) return "—";
  const total = Math.round(ms / 1000);
  const minutes = Math.floor(total / 60);
  const seconds = total % 60;
  return minutes ? `${minutes}m ${seconds}s` : `${seconds}s`;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (char) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[char]));
}

function label(status) {
  return {
    PASSED: "Passed",
    FAILED: "Failed",
    ERROR: "Could not finish",
    BLOCKED: "Not run",
    NOT_RUN: "Not run",
    SKIPPED: "Not run",
    RECOVERED: "Fixed and passed",
    RUNNING: "Running",
    WAITING: "Waiting",
    STOPPED: "Stopped",
  }[status] || status || "Unknown";
}

async function get(url) {
  const response = await fetch(url);
  if (!response.ok) throw new Error("The saved result could not be read.");
  return response.json();
}

async function post(url, body) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "The run could not be updated.");
  return data;
}

function metric(title, value) {
  return `<div class="metric"><strong>${value}</strong><span>${title}</span></div>`;
}

async function loadStory() {
  const overview = await get("/api/overview");
  const box = document.getElementById("story-latest");
  if (!overview.latest) {
    box.textContent = "No saved script run is available yet.";
    return;
  }
  const run = overview.latest;
  const attention = (run.summary.failed || 0) + (run.summary.error || 0) + (run.summary.blocked || 0);
  box.innerHTML = `Latest saved run for <strong>${run.plan_name}</strong>: ${run.summary.passed} of ${run.summary.total} cases passed in ${clock(run.duration_ms)}. ${attention ? `${attention} case needs attention.` : "Every case passed."} Open Latest results to walk through each case.`;
}

function currentKind() {
  return document.getElementById("kind-select").value;
}

async function loadRuns() {
  const kind = currentKind();
  const runs = await get(`/api/runs?kind=${encodeURIComponent(kind)}`);
  const select = document.getElementById("run-select");
  select.innerHTML = runs.map((run) => {
    const when = run.finished_at ? new Date(run.finished_at).toLocaleString() : run.run_id;
    return `<option value="${run.file}">${run.plan_id} · ${run.summary.passed}/${run.summary.total} passed · ${when}</option>`;
  }).join("");
  select.onchange = () => openRun(select.value, kind).catch((error) => {
    document.getElementById("run-summary").textContent = error.message;
  });
  if (runs[0]) await openRun(runs[0].file, kind);
  else {
    document.getElementById("run-summary").innerHTML = "";
    document.getElementById("case-list").innerHTML = "<p>No saved runs of this type yet.</p>";
  }
}

async function showApprovals(boxId, planId) {
  const box = document.getElementById(boxId);
  if (!planId) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const data = await get(`/api/approvals?plan=${encodeURIComponent(planId)}`);
  const waiting = data.waiting || [];
  const blocked = data.blocked || [];
  if (!waiting.length && !blocked.length) {
    box.classList.add("hidden");
    box.innerHTML = "";
    return;
  }
  const names = waiting.map((item) => item.id).join(", ");
  const blockedText = blocked.map((item) => `${item.id}: ${item.reason}`).join(" ");
  box.classList.remove("hidden");
  box.innerHTML = `
    <p>${waiting.length ? `${waiting.length} script${waiting.length === 1 ? " is" : "s are"} waiting for approval: ${escapeHtml(names)}. A script run will skip ${waiting.length === 1 ? "it" : "them"} until approved.` : "Some scripts cannot be approved yet."}</p>
    ${blockedText ? `<p>${escapeHtml(blockedText)}</p>` : ""}
    ${waiting.length ? `<button class="action" type="button" data-approve-plan="${escapeHtml(planId)}">Approve all</button>` : ""}
    <p class="approval-note"></p>
  `;
  const button = box.querySelector("[data-approve-plan]");
  if (button) {
    button.addEventListener("click", async () => {
      const note = box.querySelector(".approval-note");
      button.disabled = true;
      try {
        const result = await post("/api/approvals", { plan: planId });
        const approved = result.approved || [];
        const message = approved.length
          ? `Approved ${approved.join(", ")}. A script run can use ${approved.length === 1 ? "it" : "them"} now.`
          : "No script was waiting for approval.";
        await showApprovals(boxId, planId);
        const current = document.getElementById(boxId);
        if (current.classList.contains("hidden")) {
          current.classList.remove("hidden");
          current.innerHTML = `<p>${escapeHtml(message)}</p>`;
        } else {
          const currentNote = current.querySelector(".approval-note");
          if (currentNote) currentNote.textContent = message;
        }
      } catch (error) {
        note.textContent = error.message;
        button.disabled = false;
      }
    });
  }
}

async function openRun(file, kind) {
  const run = await get(`/api/runs/${encodeURIComponent(file)}?kind=${encodeURIComponent(kind)}`);
  if (kind === "script") await showApprovals("results-approval", run.plan_id);
  else document.getElementById("results-approval").classList.add("hidden");
  const timeLabel = kind === "ai" ? "AI time" : "Script time";
  document.getElementById("run-summary").innerHTML = [
    metric("Cases", run.summary.total),
    metric("Passed", run.summary.passed),
    metric("Need attention", (run.summary.failed || 0) + (run.summary.error || 0)),
    metric("Total time", clock(run.duration_ms)),
  ].join("");
  document.getElementById("case-list").innerHTML = run.cases.map((item) => `
    <article class="result-card" data-file="${escapeHtml(file)}" data-kind="${escapeHtml(kind)}" data-case="${escapeHtml(item.id)}">
      <button class="result-head" type="button">
        <span>
          <strong>${escapeHtml(item.id)}</strong>
          <em>${escapeHtml(item.name)}</em>
        </span>
        <span class="badge ${escapeHtml(item.status)}">${label(item.status)}</span>
      </button>
      <div class="fold"><div class="fold-inner"></div></div>
    </article>
  `).join("");
  document.querySelectorAll(".result-head").forEach((button) => {
    button.addEventListener("click", () => openCase(button.closest(".result-card")));
  });
}

async function openCase(card) {
  const alreadyOpen = card.classList.contains("open");
  document.querySelectorAll(".result-card.open").forEach((item) => item.classList.remove("open"));
  if (alreadyOpen) return;
  const item = await get(`/api/runs/${encodeURIComponent(card.dataset.file)}?kind=${encodeURIComponent(card.dataset.kind)}&case=${encodeURIComponent(card.dataset.case)}`);
  const visible = item.steps.filter((step) => !step.setup || !["PASSED", "SKIPPED"].includes(step.status));
  const timing = card.dataset.kind === "ai"
    ? `<div class="compare"><div><strong>${clock(item.duration_ms)}</strong><br>AI agent run</div></div>`
    : `<div class="compare">
      <div><strong>${clock(item.ai_duration_ms)}</strong><br>AI run, done once</div>
      <div><strong>${clock(item.script_duration_ms || item.duration_ms)}</strong><br>Saved script, no AI</div>
    </div>`;
  const passedText = card.dataset.kind === "ai"
    ? "The AI agent performed this case and checked the expected results."
    : "The saved script repeated this case and checked the expected results.";
  card.querySelector(".fold-inner").innerHTML = `
    ${timing}
    ${item.reason ? `<p>${escapeHtml(item.reason)}</p>` : `<p>${passedText}</p>`}
    <h3>What this case checks</h3>
    <ul>${(item.expected || []).map((text) => `<li>${escapeHtml(text)}</li>`).join("") || "<li>The plan’s expected results.</li>"}</ul>
    <h3>Steps</h3>
    <ol class="steps">${visible.map((step) => `<li>${escapeHtml(step.title)} — ${label(step.status)} (${clock(step.duration_ms)})</li>`).join("")}</ol>
    ${(item.screenshots || []).map((src) => `<img class="shot" src="${escapeHtml(src)}" alt="Screenshot from ${escapeHtml(item.id)}">`).join("")}
  `;
  card.classList.add("open");
  card.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

async function loadPlans() {
  const plans = await get("/api/plans");
  document.getElementById("plan-list").innerHTML = plans.map((plan) => `
    <article class="plan-card" data-plan="${escapeHtml(plan.id)}">
      <button class="plan-head" type="button">
        <h3>${escapeHtml(plan.title)}</h3>
        <p>${plan.cases} test case${plan.cases === 1 ? "" : "s"}</p>
      </button>
      <div class="fold"><div class="fold-inner"></div></div>
    </article>
  `).join("");
  document.querySelectorAll(".plan-head").forEach((button) => {
    button.addEventListener("click", () => openPlan(button.closest(".plan-card")));
  });
}

async function openPlan(card) {
  const alreadyOpen = card.classList.contains("open");
  document.querySelectorAll(".plan-card.open").forEach((item) => item.classList.remove("open"));
  if (alreadyOpen) return;
  const plan = await get(`/api/plans/${encodeURIComponent(card.dataset.plan)}`);
  card.querySelector(".fold-inner").innerHTML = `
    <p>${escapeHtml(plan.objective || "This plan lists the business checks in plain language.")}</p>
    <div class="plan-cases">
      ${plan.cases.map((item) => `
        <article class="plan-case">
          <button class="plan-case-head" type="button">
            <strong>${escapeHtml(item.id)}</strong>
            <span>${escapeHtml(item.name)}</span>
          </button>
          <div class="fold"><div class="fold-inner">
            <h4>What this case checks</h4>
            <ul>${(item.expected || []).map((text) => `<li>${escapeHtml(text)}</li>`).join("") || "<li>The expected result is written in the plan.</li>"}</ul>
            <h4>Steps</h4>
            <ol>${(item.steps || []).map((text) => `<li>${escapeHtml(text)}</li>`).join("") || "<li>The steps are written in the plan.</li>"}</ol>
          </div></div>
        </article>
      `).join("")}
    </div>
  `;
  card.querySelectorAll(".plan-case-head").forEach((button) => {
    button.addEventListener("click", (event) => {
      event.stopPropagation();
      const row = button.closest(".plan-case");
      const open = row.classList.contains("open");
      card.querySelectorAll(".plan-case.open").forEach((item) => item.classList.remove("open"));
      if (!open) row.classList.add("open");
    });
  });
  card.classList.add("open");
  card.scrollIntoView({ behavior: "smooth", block: "nearest" });
}

loadStory().catch((error) => {
  document.getElementById("story-latest").textContent = error.message;
});
document.getElementById("kind-select").addEventListener("change", () => {
  loadRuns().catch((error) => {
    document.getElementById("run-summary").textContent = error.message;
  });
});
loadRuns().catch((error) => {
  document.getElementById("run-summary").textContent = error.message;
});
loadPlans().catch((error) => {
  document.getElementById("plan-list").textContent = error.message;
});

const modeHelp = {
  ai: "The AI opens the application, performs each case, and saves a script when a case passes.",
  script: "The saved scripts repeat each case without the AI, then the page shows whether each check passed.",
};

async function loadRunPlans() {
  const plans = await get("/api/plans");
  const select = document.getElementById("plan-select");
  select.innerHTML = plans.map((plan) => `<option value="${plan.id}">${plan.title}</option>`).join("");
  const lead = plans.find((plan) => plan.id === "LeadInitiation");
  if (lead) select.value = lead.id;
}

function chosenCaseIds() {
  return document.getElementById("case-select").value
    .split(/[,;\s]+/)
    .map((part) => part.trim().toUpperCase())
    .filter(Boolean);
}

function shownCases(cases) {
  const wanted = chosenCaseIds();
  if (!wanted.length) return cases || [];
  return (cases || []).filter((item) => wanted.includes(String(item.id).toUpperCase()));
}

function renderRun(state) {
  document.getElementById("mode-help").textContent = modeHelp[document.getElementById("mode-select").value];
  document.getElementById("verify-box").classList.toggle("hidden", !state.needs_code);
  document.getElementById("run-message").textContent = state.message || "Choose a run mode and a test plan, then start.";
  document.getElementById("run-stages").innerHTML = (state.stages || []).map((stage, index) => `
    <li class="${stage.state}">
      <span>${index + 1}</span>
      <h3>${stage.title}</h3>
    </li>
  `).join("");
  document.getElementById("run-cases").innerHTML = shownCases(state.cases).map((item) => `
    <article class="case">
      <h3>${item.id}</h3>
      <p>${item.name}</p>
      <span class="badge ${item.status}">${label(item.status)}</span>
      <p>${item.step || ""}</p>
      ${item.script ? `<p>Script saved: ${item.script}</p>` : ""}
    </article>
  `).join("");
  const shot = document.getElementById("run-shot");
  if (state.screenshot) {
    shot.src = state.screenshot;
    shot.classList.remove("hidden");
  } else {
    shot.classList.add("hidden");
  }
}

async function refreshRun() {
  const state = await get("/api/run");
  if (state.mode || state.running || state.finished) renderRun(state);
  return state;
}

function refreshApprovals() {
  const scriptMode = document.getElementById("mode-select").value === "script";
  const planId = document.getElementById("plan-select").value;
  if (!scriptMode) {
    document.getElementById("run-approval").classList.add("hidden");
    return;
  }
  showApprovals("run-approval", planId).catch((error) => {
    document.getElementById("run-approval").classList.remove("hidden");
    document.getElementById("run-approval").textContent = error.message;
  });
}

document.getElementById("mode-select").addEventListener("change", () => {
  document.getElementById("mode-help").textContent = modeHelp[document.getElementById("mode-select").value];
  refreshApprovals();
});
document.getElementById("plan-select").addEventListener("change", refreshApprovals);

document.getElementById("start-run").addEventListener("click", async () => {
  try {
    const state = await post("/api/run/start", {
      mode: document.getElementById("mode-select").value,
      plan: document.getElementById("plan-select").value,
      cases: document.getElementById("case-select").value,
    });
    renderRun(state);
  } catch (error) {
    document.getElementById("run-message").textContent = error.message;
  }
});

document.getElementById("stop-run").addEventListener("click", async () => {
  document.getElementById("run-message").textContent = "Stopping the run.";
  try {
    renderRun(await post("/api/run/stop"));
  } catch (error) {
    document.getElementById("run-message").textContent = error.message;
  }
});

document.getElementById("verify-send").addEventListener("click", async () => {
  const note = document.getElementById("verify-note");
  try {
    await post("/api/run/code", { code: document.getElementById("verify-code").value });
    document.getElementById("verify-code").value = "";
    note.textContent = "Code submitted. The run will continue if the code is accepted.";
  } catch (error) {
    note.textContent = error.message;
  }
});

loadRunPlans().then(refreshApprovals).catch((error) => {
  document.getElementById("run-message").textContent = error.message;
});
setInterval(() => {
  refreshRun().catch(() => {});
}, 1500);
