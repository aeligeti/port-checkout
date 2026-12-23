const THEME_KEY = "theme";
const darkMedia = window.matchMedia ? window.matchMedia("(prefers-color-scheme: dark)") : null;
function currentTheme() {
  try {
    const saved = localStorage.getItem(THEME_KEY);
    if (saved === "dark" || saved === "light") return saved;
  } catch (e) {}
  return darkMedia && darkMedia.matches ? "dark" : "light";
}
function applyTheme(theme) {
  const isDark = theme === "dark";
  document.documentElement.dataset.theme = isDark ? "dark" : "light";
  const btn = document.getElementById("theme-toggle");
  if (btn) {
    btn.setAttribute("aria-pressed", String(isDark));
    btn.textContent = isDark ? "Light mode" : "Dark mode";
    btn.title = isDark ? "Switch to light mode" : "Switch to dark mode";
  }
}
applyTheme(currentTheme());
document.getElementById("theme-toggle")?.addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  try { localStorage.setItem(THEME_KEY, next); } catch (e) {}
  applyTheme(next);
});
darkMedia?.addEventListener?.("change", () => {
  try { if (localStorage.getItem(THEME_KEY)) return; } catch (e) {}
  applyTheme(currentTheme());
});

async function request(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: { Accept: "application/json", "Content-Type": "application/json", ...(options.headers || {}) },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const extra = body.log ? `\n${body.log}` : "";
    throw new Error((body.error || response.statusText) + extra);
  }
  return body;
}

function escapeHtml(value) {
  const div = document.createElement("div");
  div.textContent = value ?? "";
  return div.innerHTML;
}

function portHref(port) {
  const proto = window.location.protocol === "https:" ? "https:" : "http:";
  const host = window.location.hostname || "127.0.0.1";
  return `${proto}//${host}:${port}/`;
}

function formatTime(iso) {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function setHint(text, isError = false) {
  const hint = document.getElementById("hint");
  if (!hint) return;
  hint.textContent = text;
  hint.classList.toggle("hint-error", isError);
}

let lastData = null;

function renderRows(data) {
  if (!data) return;
  const q = (document.getElementById("filter")?.value || "").trim().toLowerCase();
  const used = data.rows.filter((row) => {
    if (!(row.bound || row.name || row.enrolled || row.leased)) return false;
    if (!q) return true;
    return (
      String(row.port).includes(q) ||
      (row.name || "").toLowerCase().includes(q) ||
      (row.project || "").toLowerCase().includes(q) ||
      (row.note || "").toLowerCase().includes(q)
    );
  });
  document.getElementById("rows").innerHTML = used.map((row) => {
    const status = row.alive
      ? '<span class="badge badge-active">running</span>'
      : row.bound && row.name
        ? `<span class="badge badge-active">active${row.unit ? " (systemd)" : ""}</span>`
        : row.leased
          ? '<span class="badge badge-active">leased</span>'
          : row.enrolled
            ? '<span class="badge badge-muted">enrolled</span>'
            : row.bound
              ? '<span class="badge badge-warn">bound, unknown</span>'
              : '<span class="badge badge-muted">reserved</span>';
    const href = row.bound ? portHref(row.port) : null;
    const link = href
      ? `<a href="${escapeHtml(href)}" target="_blank" rel="noreferrer">${row.port}</a>`
      : String(row.port);
    const actions = [];
    if (row.stoppable && row.name) {
      actions.push(`<button class="ghost" data-action="stop" data-name="${escapeHtml(row.name)}">Stop</button>`);
    } else if (row.launchable && row.name && !row.bound) {
      actions.push(`<button class="launch" data-action="start" data-name="${escapeHtml(row.name)}">Launch</button>`);
    }
    const isDirectory = row.name === "port-checkout" || row.name === "port-directory" || row.kind === "directory";
    if (row.leased && row.name && !isDirectory) {
      actions.push(`<button class="ghost" data-action="release" data-name="${escapeHtml(row.name)}">Release</button>`);
    }
    const whenRaw = row.checked_out_at || "";
    const whenDisplay = formatTime(whenRaw);
    return `<tr class="used">
      <td class="num">${link}</td>
      <td>${status}</td>
      <td>${escapeHtml(row.name || "—")}${row.note ? `<div class="muted">${escapeHtml(row.note)}</div>` : ""}</td>
      <td>${escapeHtml(row.project || "—")}</td>
      <td class="num">${row.pid || "—"}</td>
      <td class="num" title="${escapeHtml(whenRaw)}">${escapeHtml(whenDisplay)}</td>
      <td class="actions">${actions.join("")}</td>
    </tr>`;
  }).join("") || (q ? '<tr><td colspan="7">No matching ports or apps.</td></tr>' : '<tr><td colspan="7">Nothing enrolled yet. Run <code>port-checkout enroll</code>.</td></tr>');
}

async function load() {
  const data = await request("/api/directory");
  lastData = data;
  const activeCount = data.rows.filter((row) => row.alive || (row.bound && row.name)).length;
  document.getElementById("summary").innerHTML = [
    ["Enrolled", data.enrolled ?? data.rows.filter((row) => row.enrolled).length],
    ["Active", activeCount],
    ["Bound", data.bound],
    ["Pool free", data.rows.filter((row) => row.free && row.port >= data.range[0] && row.port <= data.range[1]).length],
  ].map(([label, value]) => `<article><strong>${escapeHtml(String(value))}</strong><span>${label}</span></article>`).join("");

  renderRows(data);
}

document.getElementById("filter")?.addEventListener("input", () => renderRows(lastData));

document.getElementById("refresh").addEventListener("click", () => load().catch((err) => {
  setHint(err.message, true);
}));
document.getElementById("rows").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const name = button.dataset.name;
  const action = button.dataset.action;
  button.disabled = true;
  try {
    if (action === "start") {
      const result = await request("/api/start", { method: "POST", body: JSON.stringify({ name }) });
      setHint(`${result.name} launched → ${result.url}`);
    } else if (action === "stop") {
      const result = await request("/api/stop", { method: "POST", body: JSON.stringify({ name }) });
      setHint(`stopped ${result.name}`);
    } else if (action === "release") {
      await request("/api/release", { method: "POST", body: JSON.stringify({ name }) });
      setHint(`released ${name}`);
    }
    await load();
  } catch (err) {
    setHint(err.message, true);
    button.disabled = false;
  }
});
document.getElementById("checkout").addEventListener("click", async () => {
  const btn = document.getElementById("checkout");
  const nameInput = document.getElementById("name");
  const preferInput = document.getElementById("prefer");
  const name = nameInput.value.trim();
  const preferRaw = preferInput.value;
  if (!name) {
    setHint("Give the new app a stable name.", true);
    return;
  }
  const body = { name };
  if (preferRaw) body.prefer = Number(preferRaw);
  btn.disabled = true;
  try {
    const result = await request("/api/checkout", { method: "POST", body: JSON.stringify(body) });
    setHint(`${result.name} → ${result.url}  (start the app with this port; lease expires in ${result.ttl || 300}s if unbound)`);
    nameInput.value = "";
    preferInput.value = "";
    await load();
  } catch (err) {
    setHint(err.message, true);
  } finally {
    btn.disabled = false;
  }
});

load().catch((err) => {
  setHint(err.message, true);
});
setInterval(() => load().catch(() => {}), 5000);
