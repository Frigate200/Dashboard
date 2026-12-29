const state = {
  dashboard: null,
  settings: null,
  overrides: [],
  customRules: [],
  activeHostDetail: null,
  activeHostHours: 24,
  hostFilter: "all",
  hostView: localStorage.getItem("hostView") === "table" ? "table" : "cards",
  chartSeq: 0,
  chartRegistry: {},
  cmdItems: [],
  cmdIndex: 0,
  yucca: null,
  yuccaFilter: "all",
  yuccaIncFilter: "all",
  docker: null,
  dockerFilter: "all",
  dockerHostFilter: "all",
  dockerSort: { key: "default", dir: "desc" },
  activeDocker: null,
  activeDockerHours: 24,
  sites: [],
  activeSiteHistoryId: null,
  activeSiteHistoryHours: 24,
};

function withViewTransition(fn) {
  if (typeof document.startViewTransition === "function") {
    document.startViewTransition(fn);
  } else {
    fn();
  }
}

const SEV_NAMES = {
  0: "Не классифицировано",
  1: "Информация",
  2: "Предупреждение",
  3: "Средняя",
  4: "Высокая",
  5: "Чрезвычайная",
};

function esc(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function toast(message, type = "ok") {
  const container = document.getElementById("toastContainer");
  const el = document.createElement("div");
  el.className = `toast ${type}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4000);
}

async function api(url, options = {}) {
  const resp = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  let data = null;
  try {
    data = await resp.json();
  } catch {
    data = null;
  }
  if (!resp.ok) {
    const detail = (data && (data.detail || data.error)) || `HTTP ${resp.status}`;
    throw new Error(detail);
  }
  return data;
}

function fmtDate(iso) {
  if (!iso) return "—";
  try {
    return new Date(iso).toLocaleString("ru-RU");
  } catch {
    return iso;
  }
}

function fmtUnix(ts) {
  if (!ts) return "—";
  return new Date(Number(ts) * 1000).toLocaleString("ru-RU");
}

function applyTheme(theme) {
  const normalized = theme === "light" ? "light" : "dark";
  document.documentElement.setAttribute("data-theme", normalized);
  const sel = document.getElementById("panel_theme");
  if (sel) sel.value = normalized;
}

async function toggleThemeQuick() {
  const current = document.documentElement.getAttribute("data-theme") === "light" ? "light" : "dark";
  const next = current === "dark" ? "light" : "dark";
  applyTheme(next);
  if (state.settings) state.settings.theme = next;
  try {
    await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify({ theme: next }),
    });
  } catch {
    // Keep visual toggle even if offline/preview
  }
}

function openDialog(id) {
  const dlg = document.getElementById(id);
  if (!dlg) return;
  if (typeof dlg.showModal === "function") {
    if (!dlg.open) dlg.showModal();
  } else {
    dlg.setAttribute("open", "");
  }
}

function closeDialog(id) {
  const dlg = document.getElementById(id);
  if (!dlg) return;
  if (typeof dlg.close === "function") {
    if (dlg.open) dlg.close();
  } else {
    dlg.removeAttribute("open");
  }
}

function setupDialogLightDismissFallback() {
  if ("closedBy" in HTMLDialogElement.prototype) return;
  const outside = (e, dialog) => {
    const r = dialog.getBoundingClientRect();
    return e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom;
  };
  for (const dialog of document.querySelectorAll('dialog[closedby="any"]')) {
    let pressedOutside = false;
    dialog.addEventListener("pointerdown", (e) => {
      pressedOutside = outside(e, dialog);
    });
    dialog.addEventListener("pointerup", (e) => {
      if (pressedOutside && outside(e, dialog) && dialog.open) dialog.close();
    });
  }
}

function setupDelegatedActions() {
  const handleAction = (el, e) => {
    const action = el.dataset.action;
    if (action === "open-host") {
      openHostDetail(el.dataset.hostid);
    } else if (action === "open-container") {
      openDockerDetail(el.dataset.hostid, el.dataset.name || "");
    } else if (action === "site-check") {
      e.stopPropagation();
      checkSiteNow(Number(el.dataset.siteId));
    } else if (action === "site-edit") {
      e.stopPropagation();
      openSiteModal(Number(el.dataset.siteId));
    } else if (action === "site-history") {
      openSiteHistory(Number(el.dataset.siteId));
    } else if (action === "open-override") {
      e.stopPropagation();
      openOverrideModal(el.dataset.hostid, el.dataset.name || "");
    } else if (action === "open-mute-host") {
      e.stopPropagation();
      openMuteModal("host", el.dataset.hostid, el.dataset.name || "");
    } else if (action === "remove-mute") {
      removeMute(Number(el.dataset.muteId));
    } else if (action === "fill-chat") {
      fillChat(el.dataset.chatId || "", el.dataset.threadId || "");
    } else if (action === "edit-rule") {
      openCustomRuleModal(Number(el.dataset.ruleId));
    } else if (action === "toggle-disk") {
      toggleDiskChart(el.dataset.rowId, el);
    } else if (action === "yucca-history") {
      openYuccaHistory(el.dataset.camId);
    } else if (action === "yucca-rename") {
      openYuccaRename(el.dataset.camId, el.dataset.name || "", el.dataset.slug || "");
    } else if (action === "yucca-ack") {
      ackYuccaIncident(Number(el.dataset.incId));
    }
  };

  document.addEventListener("click", (e) => {
    const actionEl = e.target.closest("[data-action]");
    if (!actionEl) return;
    // Ignore clicks on inner action buttons inside clickable host cards/rows
    handleAction(actionEl, e);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const target = e.target;
    if (!(target instanceof HTMLElement)) return;
    if (!target.matches("[data-action][tabindex='0']")) return;
    if (target.tagName === "BUTTON" || target.tagName === "A") return;
    e.preventDefault();
    handleAction(target, e);
  });
}

// ---------- Navigation ----------

function setupNavigation() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      withViewTransition(() => {
        document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b === btn));
        const titleEl = document.getElementById("pageTitle");
        if (titleEl) titleEl.textContent = btn.querySelector("span")?.textContent || "";
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
      });
      if (tab === "containers") {
        loadDockerContainers(false);
      }
      if (tab === "sites") {
        loadSites();
      }
      if (tab === "yucca") {
        loadYucca(false);
      }
      if (tab === "settings") {
        loadSettings();
        loadOverrides();
        loadCustomRules();
        loadHistory();
      }
    });
  });

  document.querySelectorAll(".subnav-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const sub = btn.dataset.subtab;
      document.querySelectorAll(".subnav-btn").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".subtab-panel").forEach((p) => p.classList.toggle("active", p.id === `subtab-${sub}`));
      if (sub === "history") loadHistory();
      if (sub === "rules") {
        loadOverrides();
        loadCustomRules();
      }
    });
  });

  document.querySelectorAll(".toggle-secret").forEach((btn) => {
    btn.addEventListener("click", () => {
      const input = document.getElementById(btn.dataset.target);
      const isHidden = input.type === "password";
      input.type = isHidden ? "text" : "password";
      btn.textContent = isHidden ? "Скрыть" : "Показать";
    });
  });

  document.querySelectorAll("[data-close]").forEach((el) => {
    el.addEventListener("click", () => {
      closeDialog(el.dataset.close);
    });
  });

  document.querySelectorAll("#hostFilterPills .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.hostFilter = btn.dataset.filter || "all";
      document.querySelectorAll("#hostFilterPills .filter-pill").forEach((b) => {
        const isActive = b === btn;
        b.classList.toggle("active", isActive);
        b.setAttribute("aria-pressed", String(isActive));
      });
      if (state.dashboard) renderHostsTable(state.dashboard.hosts || []);
    });
  });

  setupDialogLightDismissFallback();
  setupDelegatedActions();
  setupChartTooltips();
  setupCommandPalette();
}

// ---------- Dashboard ----------

async function loadDashboard(forceRefresh = false) {
  const refreshBtn = document.getElementById("refreshBtn");
  if (forceRefresh && refreshBtn) refreshBtn.classList.add("spinning");
  try {
    const data = await api(`/api/dashboard${forceRefresh ? "?refresh=true" : ""}`);
    state.dashboard = data;
    renderDashboard(data);
  } catch (err) {
    toast(`Ошибка загрузки дашборда: ${err.message}`, "error");
  } finally {
    if (forceRefresh && refreshBtn) refreshBtn.classList.remove("spinning");
  }
}

function meterHtml(value, warn = 80, crit = 95) {
  if (value === null || value === undefined) return `<span class="muted">—</span>`;
  const v = Number(value);
  let cls = "";
  if (v >= crit) cls = "crit";
  else if (v >= warn) cls = "warn";
  const w = Math.max(0, Math.min(100, v));
  return `
    <div class="meter">
      <div class="meter-bar"><div class="meter-fill ${cls}" style="width:${w}%"></div></div>
      <span class="meter-val">${v.toFixed(1)}%</span>
    </div>`;
}

function renderDashboard(data) {
  const dot = document.getElementById("engineDot");
  dot.className = `brand-dot ${data.engine_status || ""}`;

  document.getElementById("lastUpdateText").textContent = data.updated_at
    ? `Обновлено: ${fmtDate(data.updated_at)}`
    : "Ожидание данных";

  document.getElementById("setupBanner").classList.toggle("hidden", !!data.configured);
  const errBanner = document.getElementById("errorBanner");
  if (data.error || data.group_warning) {
    errBanner.textContent = data.error || data.group_warning;
    errBanner.classList.remove("hidden");
  } else {
    errBanner.classList.add("hidden");
  }

  const mutesBanner = document.getElementById("mutesBanner");
  if (data.mutes && data.mutes.length > 0) {
    mutesBanner.classList.remove("hidden");
    mutesBanner.innerHTML = data.mutes
      .map((m) => {
        const who = m.scope === "all" ? "ВСЕ алерты" : `Хост: ${esc(m.host_name || m.hostid)}`;
        const until = m.muted_until ? `до ${fmtDate(m.muted_until)}` : "до ручного снятия";
        const reason = m.reason ? ` (${esc(m.reason)})` : "";
        return `<div class="mute-item">
          <span><strong>Mute активен:</strong> ${who} — ${until}${reason}</span>
          <button type="button" class="btn btn-secondary btn-sm" data-action="remove-mute" data-mute-id="${m.id}">Снять mute</button>
        </div>`;
      })
      .join("");
  } else {
    mutesBanner.classList.add("hidden");
  }

  const hosts = data.hosts || [];
  const upCount = hosts.filter((h) => h.availability_status === "up").length;
  const downCount = hosts.filter((h) => h.availability_status === "down").length;
  document.getElementById("kpiTotalHosts").textContent = hosts.length;
  document.getElementById("kpiUpHosts").textContent = upCount;
  document.getElementById("kpiDownHosts").textContent = downCount;
  document.getElementById("kpiTriggers").textContent = (data.triggers || []).length;
  document.getElementById("kpiAlerts").textContent = (data.active_alerts || []).length;

  const availMeta = document.getElementById("kpiAvailabilityPct");
  if (availMeta) {
    if (!hosts.length) {
      availMeta.textContent = "Нет хостов";
    } else if (downCount === 0 && upCount === hosts.length) {
      availMeta.textContent = "100% доступность — все хосты онлайн";
    } else {
      const pct = Math.round((upCount / hosts.length) * 100);
      availMeta.textContent = `${pct}% доступность · ${downCount} офлайн`;
    }
  }

  renderStatusHero(data, hosts, state.settings || {});
  renderSpotlight(hosts, state.settings || {});
  renderOverview(data.overview || []);
  renderHostsTable(hosts);
  renderTriggersTable(data.triggers || []);
}

function renderStatusHero(data, hosts, s) {
  const hero = document.getElementById("statusHero");
  const title = document.getElementById("heroTitle");
  const strip = document.getElementById("healthStrip");
  if (!hero || !title || !strip) return;

  const downHosts = hosts.filter((h) => h.availability_status === "down");
  const warnHosts = hosts.filter((h) => h.availability_status !== "down" && hostMatchesFilter(h, s, "alert"));
  const activeAlerts = (data.active_alerts || []).length;

  hero.classList.remove("status-ok", "status-warn", "status-crit");
  if (!hosts.length) {
    hero.classList.add("status-warn");
    title.textContent = data.configured ? "Ожидание данных от Zabbix…" : "Zabbix не настроен";
  } else if (downHosts.length > 0) {
    hero.classList.add("status-crit");
    title.textContent = `Недоступно хостов: ${downHosts.length}`;
  } else if (warnHosts.length > 0 || activeAlerts > 0) {
    hero.classList.add("status-warn");
    title.textContent = warnHosts.length > 0
      ? `Повышенная нагрузка на ${warnHosts.length} хост.`
      : `Активных алертов: ${activeAlerts}`;
  } else {
    hero.classList.add("status-ok");
    title.textContent = "Все системы работают штатно";
  }

  strip.innerHTML = hosts
    .map((h) => {
      const isDown = h.availability_status === "down";
      const isWarn = !isDown && hostMatchesFilter(h, s, "alert");
      const cls = isDown ? "seg-down" : isWarn ? "seg-warn" : "seg-up";
      const tip = `${h.name}: ${isDown ? "DOWN" : isWarn ? "Повышенная нагрузка" : "UP"}`;
      return `<button type="button" class="health-seg ${cls}" data-action="open-host" data-hostid="${esc(h.hostid)}" title="${esc(tip)}" aria-label="${esc(tip)}"></button>`;
    })
    .join("");

  const issuesBtn = document.getElementById("heroIssuesBtn");
  if (issuesBtn) {
    const isFiltered = state.hostFilter === "alert";
    issuesBtn.textContent = isFiltered ? "Показать все" : "Только проблемы";
  }
}

function renderSpotlight(hosts, s) {
  const el = document.getElementById("spotlightGrid");
  if (!el) return;
  if (!hosts.length) {
    el.innerHTML = "";
    return;
  }

  const rowHtml = (hostid, name, val, cls) =>
    `<button type="button" class="spotlight-row" data-action="open-host" data-hostid="${esc(hostid)}">
      <span class="spotlight-name">${esc(name)}</span>
      <span class="spotlight-val ${cls}">${esc(val)}</span>
    </button>`;

  const topCpu = [...hosts]
    .filter((h) => h.cpu_pct !== null && h.cpu_pct !== undefined)
    .sort((a, b) => b.cpu_pct - a.cpu_pct)
    .slice(0, 3);
  const topRam = [...hosts]
    .filter((h) => h.ram_pct !== null && h.ram_pct !== undefined)
    .sort((a, b) => b.ram_pct - a.ram_pct)
    .slice(0, 3);

  const allDisks = [];
  for (const h of hosts) {
    for (const d of (h.disks || [])) {
      if (d.used_pct !== null && d.used_pct !== undefined) {
        allDisks.push({ hostid: h.hostid, host: h.name, mount: d.mount, pct: d.used_pct, free: d.free_bytes });
      }
    }
  }
  const topDisks = allDisks.sort((a, b) => b.pct - a.pct).slice(0, 3);

  const sevCls = (v, w, c) => (v >= c ? "text-crit" : v >= w ? "text-warn" : "text-ok");

  el.innerHTML = `
    <div class="spotlight-card">
      <div class="spotlight-head"><span>Топ CPU</span><span>сейчас</span></div>
      <div class="spotlight-list">
        ${topCpu.length ? topCpu.map((h) => rowHtml(h.hostid, h.name, `${h.cpu_pct.toFixed(1)}%`, sevCls(h.cpu_pct, s.cpu_warn ?? 80, s.cpu_crit ?? 95))).join("") : `<span class="muted">—</span>`}
      </div>
    </div>
    <div class="spotlight-card">
      <div class="spotlight-head"><span>Топ RAM</span><span>сейчас</span></div>
      <div class="spotlight-list">
        ${topRam.length ? topRam.map((h) => rowHtml(h.hostid, h.name, `${h.ram_pct.toFixed(1)}%`, sevCls(h.ram_pct, s.ram_warn ?? 85, s.ram_crit ?? 95))).join("") : `<span class="muted">—</span>`}
      </div>
    </div>
    <div class="spotlight-card">
      <div class="spotlight-head"><span>Самые заполненные диски</span><span>% / своб.</span></div>
      <div class="spotlight-list">
        ${topDisks.length ? topDisks.map((d) => {
          const freeTxt = d.free !== null && d.free !== undefined ? ` · ${fmtBytes(d.free)}` : "";
          return rowHtml(d.hostid, `${d.host} (${d.mount})`, `${d.pct.toFixed(1)}%${freeTxt}`, sevCls(d.pct, s.disk_warn ?? 85, s.disk_crit ?? 95));
        }).join("") : `<span class="muted">—</span>`}
      </div>
    </div>`;
}

function renderOverview(items) {
  const grid = document.getElementById("overviewGrid");
  if (!grid) return;
  const cpu = items.filter((p) => p.cpu !== null && p.cpu !== undefined).map((p) => ({ t: p.t, v: p.cpu }));
  const ram = items.filter((p) => p.ram !== null && p.ram !== undefined).map((p) => ({ t: p.t, v: p.ram }));
  grid.innerHTML =
    chartCardHtml("Средняя загрузка CPU по всем хостам", cpu, "%", "#3b82f6", true) +
    chartCardHtml("Среднее использование RAM по всем хостам", ram, "%", "#10b981", true);
}

function osIconSvg(osType) {
  if (osType === "windows") {
    return `<span class="os-icon os-windows" title="Windows"><svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor"><path d="M2 5.5l8-1.1v7.1H2V5.5zm9-1.2L22 2.8v8.7H11V4.3zM2 12.5h8v7.1l-8-1.1v-6zm9 0h11v8.7l-11-1.5v-7.2z"/></svg></span>`;
  }
  if (osType === "router") {
    return `<span class="os-icon os-router" title="Маршрутизатор / MikroTik"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="14" width="20" height="7" rx="2"/><path d="M6 17.5h.01M10 17.5h.01M12 14V8M8 5a5.5 5.5 0 0 1 8 0M5 2.5a9.5 9.5 0 0 1 14 0"/></svg></span>`;
  }
  if (osType === "linux") {
    return `<span class="os-icon os-linux" title="Linux"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg></span>`;
  }
  return `<span class="os-icon" title="Сервер"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="7" rx="2"/><rect x="2" y="14" width="20" height="7" rx="2"/><line x1="6" y1="6.5" x2="6.01" y2="6.5"/><line x1="6" y1="17.5" x2="6.01" y2="17.5"/></svg></span>`;
}

function getTopHostIssue(h, s) {
  const ov = h.override || {};
  if (h.availability_status === "down") {
    return { text: "Агент недоступен", cls: "crit" };
  }
  const issues = [];
  const cpuW = ov.cpu_warn ?? s.cpu_warn ?? 80;
  const cpuC = ov.cpu_crit ?? s.cpu_crit ?? 95;
  const ramW = ov.ram_warn ?? s.ram_warn ?? 85;
  const ramC = ov.ram_crit ?? s.ram_crit ?? 95;
  const diskW = ov.disk_warn ?? s.disk_warn ?? 85;
  const diskC = ov.disk_crit ?? s.disk_crit ?? 95;

  if (h.cpu_pct !== null && h.cpu_pct >= cpuW) {
    issues.push({ score: h.cpu_pct + (h.cpu_pct >= cpuC ? 20 : 0), text: `CPU ${h.cpu_pct.toFixed(0)}%`, cls: h.cpu_pct >= cpuC ? "crit" : "warn" });
  }
  if (h.ram_pct !== null && h.ram_pct >= ramW) {
    issues.push({ score: h.ram_pct + (h.ram_pct >= ramC ? 20 : 0), text: `RAM ${h.ram_pct.toFixed(0)}%`, cls: h.ram_pct >= ramC ? "crit" : "warn" });
  }
  for (const d of (h.disks || [])) {
    if (d.used_pct !== null && d.used_pct >= diskW) {
      issues.push({ score: d.used_pct + (d.used_pct >= diskC ? 20 : 0), text: `${d.mount} ${d.used_pct.toFixed(0)}%`, cls: d.used_pct >= diskC ? "crit" : "warn" });
    }
  }
  if (!issues.length) return null;
  issues.sort((a, b) => b.score - a.score);
  return issues[0];
}

function hostMatchesFilter(h, s, forcedFilter = null) {
  const f = forcedFilter || state.hostFilter || "all";
  if (f === "all") return true;
  if (f === "up") return h.availability_status === "up";
  if (f === "down") return h.availability_status === "down";
  if (f === "alert") {
    if (h.availability_status === "down") return true;
    const ov = h.override || {};
    const cpuW = ov.cpu_warn ?? s.cpu_warn ?? 80;
    const ramW = ov.ram_warn ?? s.ram_warn ?? 85;
    const diskW = ov.disk_warn ?? s.disk_warn ?? 85;
    return (
      (h.cpu_pct !== null && h.cpu_pct !== undefined && h.cpu_pct >= cpuW) ||
      (h.ram_pct !== null && h.ram_pct !== undefined && h.ram_pct >= ramW) ||
      (h.max_disk_pct !== null && h.max_disk_pct !== undefined && h.max_disk_pct >= diskW)
    );
  }
  return true;
}

function ringGauge(value, warn, crit, label) {
  if (value === null || value === undefined) {
    return `<div class="ring ring-empty"><svg viewBox="0 0 64 64"><circle class="ring-bg" cx="32" cy="32" r="26"/></svg><span class="ring-val">—</span><span class="ring-label">${label}</span></div>`;
  }
  const v = Math.max(0, Math.min(100, Number(value)));
  const cls = v >= crit ? "crit" : v >= warn ? "warn" : "ok";
  const C = 2 * Math.PI * 26;
  const dash = (v / 100) * C;
  return `<div class="ring ring-${cls}">
    <svg viewBox="0 0 64 64">
      <circle class="ring-bg" cx="32" cy="32" r="26"/>
      <circle class="ring-fg" cx="32" cy="32" r="26" stroke-dasharray="${dash.toFixed(1)} ${C.toFixed(1)}" transform="rotate(-90 32 32)"/>
    </svg>
    <span class="ring-val">${Math.round(v)}<small>%</small></span>
    <span class="ring-label">${label}</span>
  </div>`;
}

function sparkSvg(cpu, ram) {
  const line = (arr, color) => {
    if (!arr || arr.length < 2) return "";
    const w = 160, h = 34;
    const pts = arr.map((v, i) => `${((i / (arr.length - 1)) * w).toFixed(1)},${(h - 2 - (Math.max(0, Math.min(100, v)) / 100) * (h - 4)).toFixed(1)}`).join(" ");
    return `<polyline points="${pts}" fill="none" stroke="${color}" stroke-width="1.6" stroke-linejoin="round" stroke-linecap="round" vector-effect="non-scaling-stroke"/>`;
  };
  const body = line(ram, "#10b981") + line(cpu, "#3b82f6");
  if (!body) return `<div class="spark-empty">История копится…</div>`;
  return `<svg class="spark" viewBox="0 0 160 34" preserveAspectRatio="none">${body}</svg>`;
}

function hostCardHtml(h, s) {
  const ov = h.override || {};
  const st = h.availability_status;
  const badge = st === "up" ? `<span class="badge ok">UP</span>` : st === "down" ? `<span class="badge down">DOWN</span>` : `<span class="badge">UNKNOWN</span>`;
  const topIssue = getTopHostIssue(h, s);
  const uptimeText = h.uptime_sec ? `up ${fmtUptime(h.uptime_sec)}` : "";
  const y = h.yucca;
  let yuccaPill = "";
  if (y && y.total > 0) {
    if (y.offline > 0) {
      const names = (y.offline_names || []).slice(0, 2).join(", ");
      const more = y.offline > 2 ? ` +${y.offline - 2}` : "";
      yuccaPill = `<span class="yucca-pill down">Камеры ${y.online}/${y.total}${names ? ` · ${esc(names)}${more}` : ""}</span>`;
    } else if (y.stale > 0) {
      yuccaPill = `<span class="yucca-pill warn">Камеры ${y.online}/${y.total} (stale: ${y.stale})</span>`;
    } else {
      yuccaPill = `<span class="yucca-pill ok">Камеры ${y.online}/${y.total}</span>`;
    }
  }
  const extra = [
    yuccaPill,
    topIssue ? `<span class="issue-pill ${topIssue.cls}">${esc(topIssue.text)}</span>` : "",
    h.has_override ? `<span class="badge info">Override</span>` : "",
    h.muted ? `<span class="badge warn">Muted</span>` : "",
  ].filter(Boolean).join(" ");
  return `<div class="host-card host-${st}" role="button" tabindex="0" data-action="open-host" data-hostid="${esc(h.hostid)}">
    <div class="host-card-head">
      <div class="host-card-id-row">
        ${osIconSvg(h.os_type)}
        <div class="host-card-title">
          <strong>${esc(h.name)}</strong>
          <div class="host-card-meta">
            <code>${esc(h.ip || "—")}</code>
            ${uptimeText ? `<span class="uptime-chip">${esc(uptimeText)}</span>` : ""}
          </div>
        </div>
      </div>
      ${badge}
    </div>
    <div class="host-card-badges">${extra}</div>
    <div class="rings">
      ${ringGauge(h.cpu_pct, ov.cpu_warn ?? s.cpu_warn ?? 80, ov.cpu_crit ?? s.cpu_crit ?? 95, "CPU")}
      ${ringGauge(h.ram_pct, ov.ram_warn ?? s.ram_warn ?? 85, ov.ram_crit ?? s.ram_crit ?? 95, "RAM")}
      ${ringGauge(h.max_disk_pct, ov.disk_warn ?? s.disk_warn ?? 85, ov.disk_crit ?? s.disk_crit ?? 95, "Диск")}
    </div>
    <div class="spark-wrap">${sparkSvg(h.spark_cpu, h.spark_ram)}<div class="spark-legend"><span class="dot-cpu"></span>CPU <span class="dot-ram"></span>RAM</div></div>
    <div class="host-card-actions">
      <button type="button" class="btn btn-secondary btn-sm" data-action="open-override" data-hostid="${esc(h.hostid)}" data-name="${esc(h.name)}">Пороги</button>
      <button type="button" class="btn btn-secondary btn-sm" data-action="open-mute-host" data-hostid="${esc(h.hostid)}" data-name="${esc(h.name)}">Mute</button>
    </div>
  </div>`;
}

function renderHostsTable(hosts) {
  const query = (document.getElementById("hostSearch").value || "").trim().toLowerCase();
  const s = state.settings || {};

  const filtered = hosts.filter((h) => {
    if (!hostMatchesFilter(h, s)) return false;
    if (!query) return true;
    return (
      (h.name || "").toLowerCase().includes(query) ||
      (h.ip || "").toLowerCase().includes(query)
    );
  });

  const tbody = document.getElementById("hostsTableBody");
  const grid = document.getElementById("hostsGrid");
  const tableWrap = document.getElementById("hostsTableWrap");
  const isCards = state.hostView === "cards";
  grid.classList.toggle("hidden", !isCards);
  tableWrap.classList.toggle("hidden", isCards);
  document.querySelectorAll("#hostViewToggle .view-btn").forEach((b) => {
    const isActive = b.dataset.view === state.hostView;
    b.classList.toggle("active", isActive);
    b.setAttribute("aria-pressed", String(isActive));
  });

  if (isCards) {
    grid.innerHTML = filtered.length
      ? filtered.map((h) => hostCardHtml(h, s)).join("")
      : `<div class="empty-cell" style="grid-column:1/-1">Хосты не найдены</div>`;
    return;
  }

  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Хосты не найдены</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((h) => {
      const ov = h.override || {};
      const statusBadge =
        h.availability_status === "up"
          ? `<span class="badge ok">UP</span>`
          : h.availability_status === "down"
          ? `<span class="badge down">DOWN</span>`
          : `<span class="badge">UNKNOWN</span>`;
      const y = h.yucca;
      const yBadge = (y && y.total > 0)
        ? (y.offline > 0
            ? `<span class="yucca-pill down">Камеры ${y.online}/${y.total}</span>`
            : y.stale > 0
            ? `<span class="yucca-pill warn">Камеры ${y.online}/${y.total}</span>`
            : `<span class="yucca-pill ok">Камеры ${y.online}/${y.total}</span>`)
        : "";
      const extraBadges = [
        yBadge,
        h.has_override ? `<span class="badge info">Override</span>` : "",
        h.muted ? `<span class="badge warn">Muted</span>` : "",
      ].filter(Boolean).join(" ");

      return `<tr class="host-row-clickable" tabindex="0" data-action="open-host" data-hostid="${esc(h.hostid)}">
        <td>${statusBadge}</td>
        <td>
          <span class="host-name-cell">
            <strong>${esc(h.name)}</strong>
            ${extraBadges}
            <span class="row-chevron" aria-hidden="true">›</span>
          </span>
        </td>
        <td><code>${esc(h.ip || "—")}</code></td>
        <td>${meterHtml(h.cpu_pct, ov.cpu_warn ?? s.cpu_warn ?? 80, ov.cpu_crit ?? s.cpu_crit ?? 95)}</td>
        <td>${meterHtml(h.ram_pct, ov.ram_warn ?? s.ram_warn ?? 85, ov.ram_crit ?? s.ram_crit ?? 95)}</td>
        <td>${meterHtml(h.max_disk_pct, ov.disk_warn ?? s.disk_warn ?? 85, ov.disk_crit ?? s.disk_crit ?? 95)}</td>
        <td class="col-actions">
          <span class="row-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-action="open-override" data-hostid="${esc(h.hostid)}" data-name="${esc(h.name)}">Пороги</button>
            <button type="button" class="btn btn-secondary btn-sm" data-action="open-mute-host" data-hostid="${esc(h.hostid)}" data-name="${esc(h.name)}">Mute</button>
          </span>
        </td>
      </tr>`;
    })
    .join("");
}

function renderTriggersTable(triggers) {
  const tbody = document.getElementById("triggersTableBody");
  if (!triggers.length) {
    tbody.innerHTML = `<tr><td colspan="4" class="empty-cell">Активных триггеров нет</td></tr>`;
    return;
  }
  tbody.innerHTML = triggers
    .map((t) => {
      const prio = Number(t.priority || 0);
      const cls = prio >= 4 ? "crit" : prio >= 2 ? "warn" : "info";
      return `<tr>
        <td><span class="badge ${cls}">${esc(SEV_NAMES[prio] || prio)}</span></td>
        <td><strong>${esc(t.host_name)}</strong></td>
        <td>${esc(t.description)}</td>
        <td class="muted">${fmtUnix(t.lastchange)}</td>
      </tr>`;
    })
    .join("");
}

// ---------- Settings ----------

async function loadSettings() {
  try {
    const s = await api("/api/settings");
    state.settings = s;
    applyTheme(s.theme);

    // Zabbix
    document.getElementById("zbx_url").value = s.zabbix_url || "";
    document.getElementById("zbx_token").value = s.zabbix_api_token || "";
    document.getElementById("zbx_auth_mode").value = s.zabbix_auth_mode || "bearer";
    document.getElementById("zbx_host_group").value = s.zabbix_host_group || "";
    document.getElementById("zbx_cache_ttl").value = s.cache_ttl_seconds ?? 30;
    document.getElementById("zbx_verify_ssl").checked = !!s.verify_ssl;
    const zBadge = document.getElementById("zabbixTokenBadge");
    zBadge.textContent = s.has_zabbix_token ? "Токен сохранён" : "Токен не задан";
    zBadge.className = `badge ${s.has_zabbix_token ? "ok" : "warn"}`;

    // Telegram
    document.getElementById("tg_enabled").checked = !!s.telegram_enabled;
    document.getElementById("tg_token").value = s.telegram_bot_token || "";
    document.getElementById("tg_chat_id").value = s.telegram_chat_id || "";
    document.getElementById("tg_thread_id").value = s.telegram_thread_id || "";
    document.getElementById("tg_proxy").value = s.telegram_proxy || "";
    document.getElementById("tg_send_recovery").checked = !!s.telegram_send_recovery;
    const tBadge = document.getElementById("telegramTokenBadge");
    tBadge.textContent = s.has_telegram_token ? "Токен сохранён" : "Токен не задан";
    tBadge.className = `badge ${s.has_telegram_token ? "ok" : "warn"}`;

    // Rules
    document.getElementById("rule_cpu_warn").value = s.cpu_warn ?? 80;
    document.getElementById("rule_cpu_crit").value = s.cpu_crit ?? 95;
    document.getElementById("rule_ram_warn").value = s.ram_warn ?? 85;
    document.getElementById("rule_ram_crit").value = s.ram_crit ?? 95;
    document.getElementById("rule_disk_warn").value = s.disk_warn ?? 85;
    document.getElementById("rule_disk_crit").value = s.disk_crit ?? 95;
    document.getElementById("rule_host_down").checked = !!s.host_down_enabled;
    document.getElementById("rule_triggers_enabled").checked = !!s.trigger_alerts_enabled;
    document.getElementById("rule_trigger_min_sev").value = String(s.trigger_min_severity ?? 3);
    document.getElementById("rule_for_minutes").value = s.for_minutes ?? 2;
    document.getElementById("rule_cooldown_minutes").value = s.cooldown_minutes ?? 30;
    document.getElementById("rule_quiet_enabled").checked = !!s.quiet_hours_enabled;
    document.getElementById("rule_quiet_start").value = s.quiet_hours_start || "02:00";
    document.getElementById("rule_quiet_end").value = s.quiet_hours_end || "06:00";
    document.getElementById("rule_quiet_mode").value = s.quiet_hours_mode || "critical_only";

    // Panel
    document.getElementById("panel_poll_interval").value = s.poll_interval_seconds ?? 60;
    document.getElementById("panel_theme").value = s.theme || "dark";
    document.getElementById("panel_units").value = s.units || "binary";
    const trackerUrlEl = document.getElementById("panel_tracker_base_url");
    if (trackerUrlEl) trackerUrlEl.value = s.tracker_base_url || "https://stats.it-kre.site";
  } catch (err) {
    toast(`Ошибка загрузки настроек: ${err.message}`, "error");
  }
}

async function saveSettingsPatch(patch, okMsg = "Настройки сохранены") {
  try {
    const res = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify(patch),
    });
    state.settings = res.settings;
    applyTheme(res.settings.theme);
    await loadSettings();
    toast(okMsg, "ok");
  } catch (err) {
    toast(`Ошибка сохранения: ${err.message}`, "error");
  }
}

function setupForms() {
  document.getElementById("zabbixForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await saveSettingsPatch({
      zabbix_url: document.getElementById("zbx_url").value,
      zabbix_api_token: document.getElementById("zbx_token").value,
      zabbix_auth_mode: document.getElementById("zbx_auth_mode").value,
      zabbix_host_group: document.getElementById("zbx_host_group").value,
      cache_ttl_seconds: Number(document.getElementById("zbx_cache_ttl").value),
      verify_ssl: document.getElementById("zbx_verify_ssl").checked,
    }, "Настройки Zabbix сохранены");
  });

  document.getElementById("testZabbixBtn").addEventListener("click", async () => {
    const box = document.getElementById("testZabbixResult");
    box.className = "result-box";
    box.textContent = "Проверка подключения...";
    box.classList.remove("hidden");
    try {
      const res = await api("/api/settings/test-zabbix", {
        method: "POST",
        body: JSON.stringify({
          zabbix_url: document.getElementById("zbx_url").value,
          zabbix_api_token: document.getElementById("zbx_token").value,
          zabbix_auth_mode: document.getElementById("zbx_auth_mode").value,
          zabbix_host_group: document.getElementById("zbx_host_group").value,
          verify_ssl: document.getElementById("zbx_verify_ssl").checked,
        }),
      });
      box.classList.add("ok");
      box.innerHTML = `✅ Подключение успешно! Версия Zabbix: <strong>${esc(res.version)}</strong>, доступных хостов: <strong>${res.host_count}</strong>${res.warning ? `<br>⚠️ ${esc(res.warning)}` : ""}`;
    } catch (err) {
      box.classList.add("error");
      box.textContent = `❌ Ошибка: ${err.message}`;
    }
  });

  document.getElementById("telegramForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await saveSettingsPatch({
      telegram_enabled: document.getElementById("tg_enabled").checked,
      telegram_bot_token: document.getElementById("tg_token").value,
      telegram_chat_id: document.getElementById("tg_chat_id").value,
      telegram_thread_id: document.getElementById("tg_thread_id").value,
      telegram_proxy: document.getElementById("tg_proxy").value,
      telegram_send_recovery: document.getElementById("tg_send_recovery").checked,
    }, "Настройки Telegram сохранены");
  });

  document.getElementById("testTelegramBtn").addEventListener("click", async () => {
    const box = document.getElementById("testTelegramResult");
    box.className = "result-box";
    box.textContent = "Отправка тестового сообщения...";
    box.classList.remove("hidden");
    try {
      await api("/api/settings/test-telegram", {
        method: "POST",
        body: JSON.stringify({
          telegram_bot_token: document.getElementById("tg_token").value,
          telegram_chat_id: document.getElementById("tg_chat_id").value,
          telegram_thread_id: document.getElementById("tg_thread_id").value,
          telegram_proxy: document.getElementById("tg_proxy").value,
        }),
      });
      box.classList.add("ok");
      box.textContent = "✅ Тестовое сообщение успешно отправлено!";
    } catch (err) {
      box.classList.add("error");
      box.textContent = `❌ Ошибка: ${err.message}`;
    }
  });

  document.getElementById("telegramInfoBtn").addEventListener("click", async () => {
    const box = document.getElementById("telegramChatsBox");
    box.className = "result-box";
    box.textContent = "Запрос информации о боте...";
    box.classList.remove("hidden");
    try {
      const res = await api("/api/settings/telegram-info", {
        method: "POST",
        body: JSON.stringify({
          telegram_bot_token: document.getElementById("tg_token").value,
          telegram_proxy: document.getElementById("tg_proxy").value,
        }),
      });
      const bot = res.bot || {};
      const chats = res.chats || [];
      let html = `<div>Бот: <strong>${esc(bot.first_name || "")}</strong> (@${esc(bot.username || "")})</div>`;
      if (chats.length) {
        html += `<div style="margin-top:8px"><strong>Найденные чаты:</strong></div>`;
        html += chats
          .map(
            (c) => `<div class="chat-item">
              <span>${esc(c.title)} <small class="muted">(${esc(c.type)})</small> — <code>${esc(c.chat_id)}</code>${c.thread_id ? ` / thread: <code>${esc(c.thread_id)}</code>` : ""}</span>
              <button type="button" class="btn btn-secondary btn-sm" data-action="fill-chat" data-chat-id="${esc(c.chat_id)}" data-thread-id="${esc(c.thread_id || "")}">Подставить</button>
            </div>`
          )
          .join("");
      } else {
        html += `<div class="muted" style="margin-top:6px">Недавних сообщений не найдено. Напишите боту /start или добавьте его в группу и повторите.</div>`;
      }
      box.classList.add("ok");
      box.innerHTML = html;
    } catch (err) {
      box.classList.add("error");
      box.textContent = `❌ Ошибка: ${err.message}`;
    }
  });

  document.getElementById("rulesForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await saveSettingsPatch({
      cpu_warn: Number(document.getElementById("rule_cpu_warn").value),
      cpu_crit: Number(document.getElementById("rule_cpu_crit").value),
      ram_warn: Number(document.getElementById("rule_ram_warn").value),
      ram_crit: Number(document.getElementById("rule_ram_crit").value),
      disk_warn: Number(document.getElementById("rule_disk_warn").value),
      disk_crit: Number(document.getElementById("rule_disk_crit").value),
      host_down_enabled: document.getElementById("rule_host_down").checked,
      trigger_alerts_enabled: document.getElementById("rule_triggers_enabled").checked,
      trigger_min_severity: Number(document.getElementById("rule_trigger_min_sev").value),
      for_minutes: Number(document.getElementById("rule_for_minutes").value),
      cooldown_minutes: Number(document.getElementById("rule_cooldown_minutes").value),
      quiet_hours_enabled: document.getElementById("rule_quiet_enabled").checked,
      quiet_hours_start: document.getElementById("rule_quiet_start").value,
      quiet_hours_end: document.getElementById("rule_quiet_end").value,
      quiet_hours_mode: document.getElementById("rule_quiet_mode").value,
    }, "Правила алертов сохранены");
  });

  document.getElementById("panelForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    await saveSettingsPatch({
      poll_interval_seconds: Number(document.getElementById("panel_poll_interval").value),
      theme: document.getElementById("panel_theme").value,
      units: document.getElementById("panel_units").value,
      tracker_base_url: (document.getElementById("panel_tracker_base_url")?.value || "").trim().replace(/\/+$/, ""),
    }, "Настройки панели сохранены");
  });

  document.getElementById("exportConfigBtn").addEventListener("click", async () => {
    try {
      const cfg = await api("/api/settings/export?include_secrets=false");
      const blob = new Blob([JSON.stringify(cfg, null, 2)], { type: "application/json" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `zabbix-dashboard-config-${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
      toast("Конфиг экспортирован (без токенов)", "ok");
    } catch (err) {
      toast(`Ошибка экспорта: ${err.message}`, "error");
    }
  });

  document.getElementById("importConfigFile").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const text = await file.text();
      const parsed = JSON.parse(text);
      await api("/api/settings/import", {
        method: "POST",
        body: JSON.stringify(parsed),
      });
      await loadSettings();
      await loadOverrides();
      toast("Конфигурация импортирована", "ok");
    } catch (err) {
      toast(`Ошибка импорта: ${err.message}`, "error");
    } finally {
      e.target.value = "";
    }
  });

  document.getElementById("overrideForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const hostid = document.getElementById("ov_hostid").value;
    const hostDownRaw = document.getElementById("ov_host_down").value;
    const payload = {
      host_name: document.getElementById("ov_host_name").value,
      alerts_disabled: document.getElementById("ov_alerts_disabled").checked,
      cpu_warn: document.getElementById("ov_cpu_warn").value || null,
      cpu_crit: document.getElementById("ov_cpu_crit").value || null,
      ram_warn: document.getElementById("ov_ram_warn").value || null,
      ram_crit: document.getElementById("ov_ram_crit").value || null,
      disk_warn: document.getElementById("ov_disk_warn").value || null,
      disk_crit: document.getElementById("ov_disk_crit").value || null,
      host_down_enabled: hostDownRaw === "" ? null : hostDownRaw === "true",
      trigger_min_severity: document.getElementById("ov_trigger_min_sev").value || null,
      note: document.getElementById("ov_note").value,
    };
    try {
      await api(`/api/hosts/${encodeURIComponent(hostid)}/alert-override`, {
        method: "PUT",
        body: JSON.stringify(payload),
      });
      closeDialog("overrideModal");
      toast("Переопределение сохранено", "ok");
      loadOverrides();
      loadDashboard();
    } catch (err) {
      toast(`Ошибка: ${err.message}`, "error");
    }
  });

  document.getElementById("deleteOverrideBtn").addEventListener("click", async () => {
    const hostid = document.getElementById("ov_hostid").value;
    try {
      await api(`/api/hosts/${encodeURIComponent(hostid)}/alert-override`, { method: "DELETE" });
      closeDialog("overrideModal");
      toast("Переопределение удалено", "ok");
      loadOverrides();
      loadDashboard();
    } catch (err) {
      toast(`Ошибка: ${err.message}`, "error");
    }
  });

  document.getElementById("addRuleBtn").addEventListener("click", () => openCustomRuleModal(null));
  document.getElementById("cr_metric").addEventListener("change", toggleRuleMountField);

  document.getElementById("customRuleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = document.getElementById("cr_id").value;
    const hostSelect = document.getElementById("cr_hostid");
    const hostid = hostSelect.value;
    const host_name = hostid ? (hostSelect.options[hostSelect.selectedIndex]?.dataset?.name || "") : "";
    const payload = {
      name: document.getElementById("cr_name").value.trim(),
      enabled: document.getElementById("cr_enabled").checked,
      hostid,
      host_name,
      metric: document.getElementById("cr_metric").value,
      mount_point: document.getElementById("cr_mount").value.trim(),
      operator: document.getElementById("cr_operator").value,
      threshold: Number(document.getElementById("cr_threshold").value),
      severity: document.getElementById("cr_severity").value,
      message_template: document.getElementById("cr_message").value.trim(),
    };
    try {
      if (id) {
        await api(`/api/alerts/rules/${encodeURIComponent(id)}`, {
          method: "PUT",
          body: JSON.stringify(payload),
        });
        toast("Правило обновлено", "ok");
      } else {
        await api("/api/alerts/rules", {
          method: "POST",
          body: JSON.stringify(payload),
        });
        toast("Правило создано", "ok");
      }
      closeDialog("customRuleModal");
      loadCustomRules();
    } catch (err) {
      toast(`Ошибка: ${err.message}`, "error");
    }
  });

  document.getElementById("deleteCustomRuleBtn").addEventListener("click", async () => {
    const id = document.getElementById("cr_id").value;
    if (!id) return;
    try {
      await api(`/api/alerts/rules/${encodeURIComponent(id)}`, { method: "DELETE" });
      closeDialog("customRuleModal");
      toast("Правило удалено", "ok");
      loadCustomRules();
    } catch (err) {
      toast(`Ошибка: ${err.message}`, "error");
    }
  });

  document.getElementById("muteForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const scope = document.getElementById("mute_scope").value;
    const durationRaw = Number(document.getElementById("mute_duration").value);
    try {
      await api("/api/alerts/mute", {
        method: "POST",
        body: JSON.stringify({
          scope,
          hostid: scope === "host" ? document.getElementById("mute_hostid").value : null,
          host_name: document.getElementById("mute_host_name").value,
          duration_hours: durationRaw > 0 ? durationRaw : null,
          reason: document.getElementById("mute_reason").value,
        }),
      });
      closeDialog("muteModal");
      toast("Mute активирован", "ok");
      loadDashboard();
    } catch (err) {
      toast(`Ошибка: ${err.message}`, "error");
    }
  });
}

window.fillChat = function (chatId, threadId) {
  document.getElementById("tg_chat_id").value = chatId;
  if (threadId) document.getElementById("tg_thread_id").value = threadId;
  toast("Chat ID подставлен. Не забудьте нажать «Сохранить».", "ok");
};

window.openOverrideModal = async function (hostid, hostName) {
  try {
    const ov = await api(`/api/hosts/${encodeURIComponent(hostid)}/alert-override`);
    document.getElementById("ovHostTitle").textContent = hostName || hostid;
    document.getElementById("ov_hostid").value = hostid;
    document.getElementById("ov_host_name").value = hostName || ov.host_name || "";
    document.getElementById("ov_alerts_disabled").checked = !!ov.alerts_disabled;
    document.getElementById("ov_cpu_warn").value = ov.cpu_warn ?? "";
    document.getElementById("ov_cpu_crit").value = ov.cpu_crit ?? "";
    document.getElementById("ov_ram_warn").value = ov.ram_warn ?? "";
    document.getElementById("ov_ram_crit").value = ov.ram_crit ?? "";
    document.getElementById("ov_disk_warn").value = ov.disk_warn ?? "";
    document.getElementById("ov_disk_crit").value = ov.disk_crit ?? "";
    document.getElementById("ov_host_down").value =
      ov.host_down_enabled === null || ov.host_down_enabled === undefined ? "" : String(ov.host_down_enabled);
    document.getElementById("ov_trigger_min_sev").value =
      ov.trigger_min_severity === null || ov.trigger_min_severity === undefined ? "" : String(ov.trigger_min_severity);
    document.getElementById("ov_note").value = ov.note || "";
    document.getElementById("deleteOverrideBtn").classList.toggle("hidden", !ov.exists);
    openDialog("overrideModal");
  } catch (err) {
    toast(`Ошибка загрузки переопределения: ${err.message}`, "error");
  }
};

window.openMuteModal = function (scope, hostid = "", hostName = "") {
  document.getElementById("mute_scope").value = scope;
  document.getElementById("mute_hostid").value = hostid;
  document.getElementById("mute_host_name").value = hostName;
  document.getElementById("mute_reason").value = "";
  document.getElementById("muteModalTitle").textContent =
    scope === "all" ? "Заглушить ВСЕ алерты" : `Заглушить хост: ${hostName || hostid}`;
  openDialog("muteModal");
};

window.removeMute = async function (muteId) {
  try {
    await api(`/api/alerts/mute/${muteId}`, { method: "DELETE" });
    toast("Mute снят", "ok");
    loadDashboard();
  } catch (err) {
    toast(`Ошибка: ${err.message}`, "error");
  }
};

async function loadOverrides() {
  try {
    const res = await api("/api/alerts/overrides");
    const items = res.overrides || [];
    const tbody = document.getElementById("overridesTableBody");
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Переопределения не заданы</td></tr>`;
      return;
    }
    const fmtPair = (w, c) => `${w ?? "—"} / ${c ?? "—"}`;
    tbody.innerHTML = items
      .map(
        (o) => `<tr>
          <td><strong>${esc(o.host_name || o.hostid)}</strong></td>
          <td>${o.alerts_disabled ? `<span class="badge warn">Откл.</span>` : `<span class="badge ok">Вкл.</span>`}</td>
          <td>${fmtPair(o.cpu_warn, o.cpu_crit)}</td>
          <td>${fmtPair(o.ram_warn, o.ram_crit)}</td>
          <td>${fmtPair(o.disk_warn, o.disk_crit)}</td>
          <td>${esc(o.note || "—")}</td>
          <td class="col-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-action="open-override" data-hostid="${esc(o.hostid)}" data-name="${esc(o.host_name || o.hostid)}">Изменить</button>
          </td>
        </tr>`
      )
      .join("");
  } catch (err) {
    toast(`Ошибка загрузки переопределений: ${err.message}`, "error");
  }
}

async function loadCustomRules() {
  try {
    const res = await api("/api/alerts/rules");
    const items = res.rules || [];
    state.customRules = items;
    const tbody = document.getElementById("customRulesTableBody");
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Своих правил пока нет</td></tr>`;
      return;
    }
    const gbUnit = state.settings?.units === "decimal" ? "GB" : "GiB";
    const fmtCond = (r) => {
      const m = r.mount_point ? ` ${esc(r.mount_point)}` : "";
      if (r.metric === "disk_free_gb") return `Диск${m}: свободно ${esc(r.operator)} ${r.threshold} ${gbUnit}`;
      if (r.metric === "disk_used_pct") return `Диск${m}: занято ${esc(r.operator)} ${r.threshold}%`;
      if (r.metric === "cpu_pct") return `CPU ${esc(r.operator)} ${r.threshold}%`;
      return `RAM ${esc(r.operator)} ${r.threshold}%`;
    };
    tbody.innerHTML = items
      .map(
        (r) => `<tr>
          <td>${r.enabled ? `<span class="badge ok">Вкл.</span>` : `<span class="badge">Выкл.</span>`}</td>
          <td><strong>${esc(r.name)}</strong></td>
          <td>${esc(r.host_name || r.hostid || "Все хосты")}</td>
          <td><code>${fmtCond(r)}</code></td>
          <td><span class="badge ${r.severity === "critical" ? "crit" : "warn"}">${esc(r.severity)}</span></td>
          <td class="muted">${esc(r.message_template || "—")}</td>
          <td class="col-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-action="edit-rule" data-rule-id="${r.id}">Изменить</button>
          </td>
        </tr>`
      )
      .join("");
  } catch (err) {
    toast(`Ошибка загрузки правил: ${err.message}`, "error");
  }
}

function toggleRuleMountField() {
  const metric = document.getElementById("cr_metric").value;
  const show = metric === "disk_free_gb" || metric === "disk_used_pct";
  document.getElementById("crMountField").classList.toggle("hidden", !show);
}

window.openCustomRuleModal = function (ruleId = null) {
  const hostSelect = document.getElementById("cr_hostid");
  const hosts = (state.dashboard && state.dashboard.hosts) || [];
  hostSelect.innerHTML =
    `<option value="">Все хосты</option>` +
    hosts.map((h) => `<option value="${esc(h.hostid)}" data-name="${esc(h.name)}">${esc(h.name)}${h.ip ? ` (${esc(h.ip)})` : ""}</option>`).join("");

  const rule = ruleId ? state.customRules.find((r) => r.id === ruleId) : null;
  document.getElementById("customRuleModalTitle").textContent = rule ? "Редактировать правило" : "Новое правило алерта";
  document.getElementById("cr_id").value = rule ? String(rule.id) : "";
  document.getElementById("cr_name").value = rule ? rule.name : "";
  document.getElementById("cr_enabled").checked = rule ? !!rule.enabled : true;
  document.getElementById("cr_metric").value = rule ? rule.metric : "disk_free_gb";
  document.getElementById("cr_mount").value = rule ? (rule.mount_point || "") : "";
  document.getElementById("cr_operator").value = rule ? rule.operator : "<";
  document.getElementById("cr_threshold").value = rule ? rule.threshold : "";
  document.getElementById("cr_severity").value = rule ? rule.severity : "warning";
  document.getElementById("cr_message").value = rule ? (rule.message_template || "") : "";

  if (rule && rule.hostid && !hosts.some((h) => String(h.hostid) === String(rule.hostid))) {
    const opt = document.createElement("option");
    opt.value = rule.hostid;
    opt.dataset.name = rule.host_name || rule.hostid;
    opt.textContent = rule.host_name || rule.hostid;
    hostSelect.appendChild(opt);
  }
  hostSelect.value = rule ? (rule.hostid || "") : "";
  document.getElementById("deleteCustomRuleBtn").classList.toggle("hidden", !rule);
  toggleRuleMountField();
  openDialog("customRuleModal");
};

async function loadHistory() {
  try {
    const res = await api("/api/alerts/history?limit=100");
    const items = res.items || [];
    const tbody = document.getElementById("historyTableBody");
    if (!items.length) {
      tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Записей пока нет</td></tr>`;
      return;
    }
    tbody.innerHTML = items
      .map((item) => {
        const typeCls = item.event_type === "RECOVERY" ? "recovery" : item.event_type === "TEST" ? "info" : item.severity;
        const delCls = item.delivery_status === "sent" ? "sent" : item.delivery_status === "failed" ? "failed" : "warn";
        return `<tr>
          <td style="white-space:nowrap">${fmtDate(item.created_at)}</td>
          <td><span class="badge ${typeCls}">${esc(item.event_type)}</span></td>
          <td>${esc(item.host_name || item.hostid)}</td>
          <td>${esc(item.metric_or_trigger)}</td>
          <td><code>${esc(item.value)}</code> / <code>${esc(item.threshold)}</code></td>
          <td><span class="badge ${delCls}">${esc(item.delivery_status)}</span></td>
          <td class="muted">${esc(item.error_message || "")}</td>
        </tr>`;
      })
      .join("");
  } catch (err) {
    toast(`Ошибка загрузки журнала: ${err.message}`, "error");
  }
}

// ---------- Host Detail Modal & Charts ----------

function fmtBytes(bytes) {
  if (bytes === null || bytes === undefined || isNaN(bytes)) return "—";
  const base = state.settings?.units === "decimal" ? 1000 : 1024;
  const labels = base === 1000 ? ["B", "KB", "MB", "GB", "TB"] : ["B", "KiB", "MiB", "GiB", "TiB"];
  let v = Number(bytes);
  let idx = 0;
  while (v >= base && idx < labels.length - 1) {
    v /= base;
    idx++;
  }
  return `${v.toFixed(idx === 0 ? 0 : 1)} ${labels[idx]}`;
}

function fmtBytesPerSec(val) {
  if (val === null || val === undefined || isNaN(val)) return "—";
  return `${fmtBytes(val)}/s`;
}

function fmtBps(bps) {
  if (bps === null || bps === undefined || isNaN(bps)) return "—";
  const v = Number(bps);
  if (v >= 1e9) return `${(v / 1e9).toFixed(2)} Gbps`;
  if (v >= 1e6) return `${(v / 1e6).toFixed(2)} Mbps`;
  if (v >= 1e3) return `${(v / 1e3).toFixed(1)} Kbps`;
  return `${v.toFixed(0)} bps`;
}

function fmtUptime(sec) {
  if (!sec || sec < 0) return "—";
  const d = Math.floor(sec / 86400);
  const h = Math.floor((sec % 86400) / 3600);
  const m = Math.floor((sec % 3600) / 60);
  if (d > 0) return `${d}д ${h}ч ${m}м`;
  if (h > 0) return `${h}ч ${m}м`;
  return `${m}м`;
}

function buildLineChartSvg(points, unit, color, forceMax100 = false, chartId = "", thresholds = null) {
  if (!points || points.length < 2) {
    return `<div class="chart-empty">Недостаточно данных за выбранный период</div>`;
  }
  const gradId = `grad-chart-${++state.chartSeq}`;
  const vals = points.map((p) => Number(p.v));
  const minVal = Math.min(...vals);
  const maxValRaw = Math.max(...vals);
  const yMin = forceMax100 ? 0 : Math.min(0, minVal);
  const yMax = forceMax100 ? 100 : (maxValRaw === yMin ? yMin + 1 : maxValRaw * 1.15);

  const w = 420;
  const h = 148;
  const padL = 42;
  const padR = 12;
  const padT = 12;
  const padB = 24;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;

  const tMin = points[0].t;
  const tMax = points[points.length - 1].t || (tMin + 1);
  const tSpan = Math.max(1, tMax - tMin);

  const xOf = (t) => padL + ((t - tMin) / tSpan) * plotW;
  const yOf = (v) => padT + plotH - ((v - yMin) / (yMax - yMin)) * plotH;

  const linePoints = points.map((p) => `${xOf(p.t).toFixed(1)},${yOf(p.v).toFixed(1)}`).join(" ");
  const areaPath = `M ${xOf(points[0].t).toFixed(1)},${(padT + plotH).toFixed(1)} ` +
    points.map((p) => `L ${xOf(p.t).toFixed(1)},${yOf(p.v).toFixed(1)}`).join(" ") +
    ` L ${xOf(points[points.length - 1].t).toFixed(1)},${(padT + plotH).toFixed(1)} Z`;

  const last = points[points.length - 1];
  const lx = xOf(last.t).toFixed(1);
  const ly = yOf(last.v).toFixed(1);

  const midY = padT + plotH / 2;
  const midVal = (yMin + yMax) / 2;
  const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });
  const fmtAxis = (val) => (yMax <= 10 ? val.toFixed(1) : val.toFixed(0));

  let thresholdLines = "";
  if (thresholds) {
    if (thresholds.warn !== undefined && thresholds.warn > yMin && thresholds.warn < yMax) {
      const wy = yOf(thresholds.warn).toFixed(1);
      thresholdLines += `<line x1="${padL}" y1="${wy}" x2="${w - padR}" y2="${wy}" stroke="#f59e0b" stroke-opacity="0.55" stroke-dasharray="4 4" stroke-width="1"/>`;
    }
    if (thresholds.crit !== undefined && thresholds.crit > yMin && thresholds.crit <= yMax) {
      const cy = yOf(thresholds.crit).toFixed(1);
      thresholdLines += `<line x1="${padL}" y1="${cy}" x2="${w - padR}" y2="${cy}" stroke="#f43f5e" stroke-opacity="0.6" stroke-dasharray="4 4" stroke-width="1"/>`;
    }
  }

  if (chartId) {
    state.chartRegistry[chartId] = { type: "single", points, unit, color, padL, padR, w };
  }

  return `
    <div class="chart-svg-wrap" ${chartId ? `data-chart-id="${chartId}"` : ""}>
      <svg class="chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="xMidYMid meet">
        <defs>
          <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
            <stop offset="0%" stop-color="${color}" stop-opacity="0.32"/>
            <stop offset="100%" stop-color="${color}" stop-opacity="0.0"/>
          </linearGradient>
        </defs>
        <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" stroke="var(--border)" stroke-dasharray="3 3" stroke-width="1"/>
        <line x1="${padL}" y1="${midY}" x2="${w - padR}" y2="${midY}" stroke="var(--border)" stroke-dasharray="3 3" stroke-width="1"/>
        <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" stroke="var(--border-strong)" stroke-width="1"/>
        ${thresholdLines}
        <path d="${areaPath}" fill="url(#${gradId})"/>
        <polyline points="${linePoints}" fill="none" stroke="${color}" stroke-width="2.2" stroke-linejoin="round" stroke-linecap="round"/>
        <circle cx="${lx}" cy="${ly}" r="6" fill="${color}" fill-opacity="0.22"/>
        <circle cx="${lx}" cy="${ly}" r="3.2" fill="${color}" stroke="var(--bg-elevated)" stroke-width="1.5"/>
        <text x="${padL - 6}" y="${padT + 4}" text-anchor="end" font-size="10.5" fill="var(--text-muted)">${fmtAxis(yMax)}${unit}</text>
        <text x="${padL - 6}" y="${midY + 3.5}" text-anchor="end" font-size="10.5" fill="var(--text-muted)">${fmtAxis(midVal)}${unit}</text>
        <text x="${padL - 6}" y="${padT + plotH + 3}" text-anchor="end" font-size="10.5" fill="var(--text-muted)">${fmtAxis(yMin)}${unit}</text>
        <text x="${padL}" y="${h - 6}" text-anchor="start" font-size="10.5" fill="var(--text-muted)">${fmtTime(tMin)}</text>
        <text x="${padL + plotW / 2}" y="${h - 6}" text-anchor="middle" font-size="10.5" fill="var(--text-muted)">${fmtTime(Math.round((tMin + tMax) / 2))}</text>
        <text x="${w - padR}" y="${h - 6}" text-anchor="end" font-size="10.5" fill="var(--text-muted)">${fmtTime(tMax)}</text>
      </svg>
      <div class="chart-crosshair"></div>
      <div class="chart-tooltip"></div>
    </div>`;
}

function chartCardHtml(title, points, unit, color, forceMax100 = false, thresholds = null) {
  let statsHtml = "нет данных";
  let currentBadge = "";
  const chartId = `c-${++state.chartSeq}`;
  if (points && points.length) {
    const vals = points.map((p) => Number(p.v));
    const min = Math.min(...vals);
    const max = Math.max(...vals);
    const avg = vals.reduce((a, b) => a + b, 0) / vals.length;
    const latest = vals[vals.length - 1];
    statsHtml = `min ${min.toFixed(1)} · avg ${avg.toFixed(1)} · max ${max.toFixed(1)}${unit}`;
    currentBadge = `<span class="chart-current" style="color:${color}">${latest.toFixed(1)}${unit}</span>`;
  }
  return `
    <div class="chart-card">
      <div class="chart-header">
        <span class="chart-title-wrap">
          <span class="chart-title">${esc(title)}</span>
          ${currentBadge}
        </span>
        <span class="chart-stats">${esc(statsHtml)}</span>
      </div>
      ${buildLineChartSvg(points, unit, color, forceMax100, chartId, thresholds)}
    </div>`;
}

function setupChartTooltips() {
  document.addEventListener("mousemove", (e) => {
    const wrap = e.target.closest?.(".chart-svg-wrap[data-chart-id]");
    if (!wrap) return;
    const meta = state.chartRegistry[wrap.dataset.chartId];
    if (!meta || meta.type !== "single" || !meta.points?.length) return;

    const rect = wrap.getBoundingClientRect();
    const relX = Math.max(0, Math.min(rect.width, e.clientX - rect.left));
    const plotLeft = (meta.padL / meta.w) * rect.width;
    const plotRight = rect.width - (meta.padR / meta.w) * rect.width;
    const frac = Math.max(0, Math.min(1, (relX - plotLeft) / Math.max(1, plotRight - plotLeft)));
    const idx = Math.round(frac * (meta.points.length - 1));
    const pt = meta.points[idx];
    if (!pt) return;

    const xPct = ((plotLeft + frac * (plotRight - plotLeft)) / Math.max(1, rect.width)) * 100;
    const line = wrap.querySelector(".chart-crosshair");
    const tip = wrap.querySelector(".chart-tooltip");
    if (line) {
      line.style.left = `${xPct}%`;
      line.classList.add("visible");
    }
    if (tip) {
      const ts = new Date(pt.t * 1000).toLocaleString("ru-RU", {
        day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit",
      });
      tip.innerHTML = `<span class="muted">${esc(ts)}</span> · <strong style="color:${meta.color}">${Number(pt.v).toFixed(1)}${esc(meta.unit)}</strong>`;
      tip.style.left = `${Math.max(16, Math.min(84, xPct))}%`;
      tip.classList.add("visible");
    }
  });

  document.addEventListener("mouseleave", (e) => {
    const wrap = e.target?.closest?.(".chart-svg-wrap[data-chart-id]");
    if (!wrap) return;
    wrap.querySelector(".chart-crosshair")?.classList.remove("visible");
    wrap.querySelector(".chart-tooltip")?.classList.remove("visible");
  }, true);
}

// ---------- Command Palette (Ctrl+K / Cmd+K) ----------

function getCommandEntries(query) {
  const q = (query || "").trim().toLowerCase();
  const entries = [];

  // Quick actions
  const actions = [
    { group: "Действия", label: "Обновить данные дашборда", sub: "Refresh", run: () => loadDashboard(true) },
    { group: "Действия", label: "Переключить тему (Тёмная / Светлая)", sub: "Theme", run: () => toggleThemeQuick() },
    { group: "Действия", label: "Заглушить все алерты (Mute)", sub: "Mute", run: () => openMuteModal("all") },
    { group: "Действия", label: "Показать только проблемные хосты", sub: "Filter", run: () => toggleIssuesFilter() },
    { group: "Навигация", label: "Дашборд", sub: "Вкладка", run: () => document.querySelector('.nav-tab[data-tab="dashboard"]')?.click() },
    { group: "Навигация", label: "Настройки → Zabbix", sub: "Раздел", run: () => goToSettingsSubtab("zabbix") },
    { group: "Навигация", label: "Настройки → Telegram", sub: "Раздел", run: () => goToSettingsSubtab("telegram") },
    { group: "Навигация", label: "Настройки → Правила и пороги", sub: "Раздел", run: () => goToSettingsSubtab("rules") },
    { group: "Навигация", label: "Настройки → Панель и конфиг", sub: "Раздел", run: () => goToSettingsSubtab("panel") },
    { group: "Навигация", label: "Настройки → Журнал алертов", sub: "Раздел", run: () => goToSettingsSubtab("history") },
  ];

  const hosts = (state.dashboard && state.dashboard.hosts) || [];
  for (const h of hosts) {
    entries.push({
      group: "Хосты",
      label: h.name,
      sub: `${h.ip || "—"} · ${h.availability_status === "down" ? "DOWN" : "UP"}`,
      run: () => openHostDetail(h.hostid),
    });
  }
  entries.push(...actions);

  if (!q) return entries.slice(0, 14);
  return entries.filter((item) => item.label.toLowerCase().includes(q) || item.sub.toLowerCase().includes(q)).slice(0, 16);
}

function goToSettingsSubtab(sub) {
  document.querySelector('.nav-tab[data-tab="settings"]')?.click();
  document.querySelector(`.subnav-btn[data-subtab="${sub}"]`)?.click();
}

function toggleIssuesFilter() {
  document.querySelector('.nav-tab[data-tab="dashboard"]')?.click();
  const next = state.hostFilter === "alert" ? "all" : "alert";
  state.hostFilter = next;
  document.querySelectorAll("#hostFilterPills .filter-pill").forEach((b) => {
    const active = b.dataset.filter === next;
    b.classList.toggle("active", active);
    b.setAttribute("aria-pressed", String(active));
  });
  if (state.dashboard) {
    renderStatusHero(state.dashboard, state.dashboard.hosts || [], state.settings || {});
    renderHostsTable(state.dashboard.hosts || []);
  }
}

function renderCommandResults() {
  const input = document.getElementById("cmdSearchInput");
  const listEl = document.getElementById("cmdResults");
  if (!input || !listEl) return;

  const items = getCommandEntries(input.value);
  state.cmdItems = items;
  if (state.cmdIndex >= items.length) state.cmdIndex = 0;

  if (!items.length) {
    listEl.innerHTML = `<div class="cmd-empty">Ничего не найдено</div>`;
    return;
  }

  let html = "";
  let lastGroup = "";
  items.forEach((item, idx) => {
    if (item.group !== lastGroup) {
      html += `<div class="cmd-group-label">${esc(item.group)}</div>`;
      lastGroup = item.group;
    }
    html += `<button type="button" class="cmd-item${idx === state.cmdIndex ? " selected" : ""}" data-cmd-idx="${idx}" role="option" aria-selected="${idx === state.cmdIndex}">
      <span>${esc(item.label)}</span>
      <span class="cmd-item-sub">${esc(item.sub)}</span>
    </button>`;
  });
  listEl.innerHTML = html;
}

function setupCommandPalette() {
  const input = document.getElementById("cmdSearchInput");
  const listEl = document.getElementById("cmdResults");
  const openBtn = document.getElementById("cmdPaletteBtn");

  const open = () => {
    state.cmdIndex = 0;
    if (input) input.value = "";
    renderCommandResults();
    openDialog("commandPalette");
    setTimeout(() => input?.focus(), 20);
  };

  openBtn?.addEventListener("click", open);
  document.getElementById("heroIssuesBtn")?.addEventListener("click", toggleIssuesFilter);

  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
      e.preventDefault();
      const dlg = document.getElementById("commandPalette");
      if (dlg?.open) closeDialog("commandPalette");
      else open();
    }
  });

  input?.addEventListener("input", () => {
    state.cmdIndex = 0;
    renderCommandResults();
  });

  input?.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown") {
      e.preventDefault();
      state.cmdIndex = Math.min(state.cmdItems.length - 1, state.cmdIndex + 1);
      renderCommandResults();
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      state.cmdIndex = Math.max(0, state.cmdIndex - 1);
      renderCommandResults();
    } else if (e.key === "Enter") {
      e.preventDefault();
      const chosen = state.cmdItems[state.cmdIndex];
      if (chosen) {
        closeDialog("commandPalette");
        chosen.run();
      }
    }
  });

  listEl?.addEventListener("click", (e) => {
    const btn = e.target.closest("[data-cmd-idx]");
    if (!btn) return;
    const chosen = state.cmdItems[Number(btn.dataset.cmdIdx)];
    if (chosen) {
      closeDialog("commandPalette");
      chosen.run();
    }
  });
}

function buildDualLineChartSvg(inPts, outPts, fmtVal) {
  const all = [...(inPts || []), ...(outPts || [])];
  if (all.length < 2) {
    return `<div class="chart-empty">Недостаточно данных за выбранный период</div>`;
  }
  const tMin = Math.min(...all.map((p) => p.t));
  const tMax = Math.max(...all.map((p) => p.t));
  const tSpan = Math.max(1, tMax - tMin);
  const yMaxRaw = Math.max(...all.map((p) => Number(p.v)));
  const yMax = yMaxRaw > 0 ? yMaxRaw * 1.15 : 1;

  const w = 420;
  const h = 148;
  const padL = 54;
  const padR = 12;
  const padT = 12;
  const padB = 24;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const xOf = (t) => padL + ((t - tMin) / tSpan) * plotW;
  const yOf = (v) => padT + plotH - (Number(v) / yMax) * plotH;

  const poly = (pts, color) => {
    if (!pts || pts.length < 2) return "";
    const lp = pts.map((p) => `${xOf(p.t).toFixed(1)},${yOf(p.v).toFixed(1)}`).join(" ");
    return `<polyline points="${lp}" fill="none" stroke="${color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>`;
  };
  const midY = padT + plotH / 2;
  const fmtTime = (ts) => new Date(ts * 1000).toLocaleTimeString("ru-RU", { hour: "2-digit", minute: "2-digit" });

  return `
    <svg class="chart-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="xMidYMid meet">
      <line x1="${padL}" y1="${padT}" x2="${w - padR}" y2="${padT}" stroke="var(--border)" stroke-dasharray="3 3" stroke-width="1"/>
      <line x1="${padL}" y1="${midY}" x2="${w - padR}" y2="${midY}" stroke="var(--border)" stroke-dasharray="3 3" stroke-width="1"/>
      <line x1="${padL}" y1="${padT + plotH}" x2="${w - padR}" y2="${padT + plotH}" stroke="var(--border-strong)" stroke-width="1"/>
      ${poly(inPts, "#06b6d4")}
      ${poly(outPts, "#8b5cf6")}
      <text x="${padL - 6}" y="${padT + 4}" text-anchor="end" font-size="9.5" fill="var(--text-muted)">${esc(fmtVal(yMax))}</text>
      <text x="${padL - 6}" y="${midY + 3.5}" text-anchor="end" font-size="9.5" fill="var(--text-muted)">${esc(fmtVal(yMax / 2))}</text>
      <text x="${padL - 6}" y="${padT + plotH + 3}" text-anchor="end" font-size="9.5" fill="var(--text-muted)">0</text>
      <text x="${padL}" y="${h - 6}" text-anchor="start" font-size="10.5" fill="var(--text-muted)">${fmtTime(tMin)}</text>
      <text x="${w - padR}" y="${h - 6}" text-anchor="end" font-size="10.5" fill="var(--text-muted)">${fmtTime(tMax)}</text>
    </svg>`;
}

function networkChartCardHtml(ifc) {
  const inLast = ifc.in_points?.length ? fmtBps(ifc.in_points[ifc.in_points.length - 1].v) : "—";
  const outLast = ifc.out_points?.length ? fmtBps(ifc.out_points[ifc.out_points.length - 1].v) : "—";
  return `
    <div class="chart-card">
      <div class="chart-header">
        <span class="chart-title-wrap">
          <span class="chart-title">Сеть: ${esc(ifc.name)}</span>
        </span>
        <span class="chart-stats">
          <span style="color:#06b6d4">↓ ${esc(inLast)}</span> · <span style="color:#8b5cf6">↑ ${esc(outLast)}</span>
        </span>
      </div>
      ${buildDualLineChartSvg(ifc.in_points, ifc.out_points, fmtBps)}
    </div>`;
}

function fmtForecast(fc) {
  if (!fc) return `<span class="muted">—</span>`;
  if (fc.status === "full") return `<span class="badge crit">Заполнен</span>`;
  if (fc.status === "growing" && fc.eta_hours !== null) {
    const h = Number(fc.eta_hours);
    const label = h < 48 ? `~${Math.round(h)} ч до 100%` : `~${(h / 24).toFixed(1)} д до 100%`;
    const cls = h < 24 ? "crit" : h < 72 ? "warn" : "info";
    return `<span class="badge ${cls}" title="+${fc.rate_pct_h}%/ч">${label}</span>`;
  }
  if (fc.status === "freeing") return `<span class="badge ok">Освобождается</span>`;
  return `<span class="badge">Стабильно</span>`;
}

window.openHostDetail = async function (hostid, hours = null) {
  if (hours !== null) state.activeHostHours = hours;
  state.activeHostDetail = hostid;

  openDialog("hostDetailModal");
  document.getElementById("hdBody").innerHTML = `<div class="empty-cell">Загрузка показателей...</div>`;

  document.querySelectorAll("#hdRangeGroup button").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.hours) === state.activeHostHours);
  });

  try {
    const d = await api(`/api/hosts/${encodeURIComponent(hostid)}/details?hours=${state.activeHostHours}`);
    renderHostDetail(d);
  } catch (err) {
    document.getElementById("hdTitle").textContent = "Ошибка";
    document.getElementById("hdBody").innerHTML = `<div class="alert-banner error">${esc(err.message)}</div>`;
  }
};

function loadKpiInner(sum) {
  const has = (v) => v !== null && v !== undefined;
  if (has(sum.load_1) || has(sum.load_5) || has(sum.load_15)) {
    const chip = (label, v) => `<div class="load-chip"><span class="load-chip-val">${has(v) ? Number(v).toFixed(2) : "—"}</span><span class="load-chip-label">${label}</span></div>`;
    return `<div class="hd-kpi-label">Load Average</div>
      <div class="load-chips">${chip("1 мин", sum.load_1)}${chip("5 мин", sum.load_5)}${chip("15 мин", sum.load_15)}</div>`;
  }
  if (has(sum.cpu_queue)) {
    return `<div class="hd-kpi-label">Очередь CPU</div>
      <div class="hd-kpi-value">${Number(sum.cpu_queue).toFixed(1)}</div>
      <div class="hd-kpi-sub">Processor Queue Length (Windows)</div>`;
  }
  return `<div class="hd-kpi-label">Load Average</div>
    <div class="hd-kpi-value muted">—</div>
    <div class="hd-kpi-sub">Windows не отдаёт load average — нет такого item в шаблоне</div>`;
}

function renderHostDetail(d) {
  const s = state.settings || {};
  const ov = d.override || {};
  const sum = d.summary || {};

  document.getElementById("hdTitle").textContent = d.name || d.hostid;
  const statusBadge =
    d.availability_status === "up"
      ? `<span class="badge ok">UP</span>`
      : d.availability_status === "down"
      ? `<span class="badge down">DOWN</span>`
      : `<span class="badge">UNKNOWN</span>`;
  const groups = (d.groups || []).map((g) => `<span class="badge">${esc(g)}</span>`).join(" ");
  document.getElementById("hdSubtitle").innerHTML =
    `${statusBadge} <code>${esc(d.ip || "—")}</code> ${groups} ${d.muted ? `<span class="badge warn">Muted</span>` : ""}`;

  document.getElementById("hdOverrideBtn").onclick = () => openOverrideModal(d.hostid, d.name);
  document.getElementById("hdMuteBtn").onclick = () => openMuteModal("host", d.hostid, d.name);

  const ramSub = sum.ram_total_bytes
    ? `${fmtBytes(sum.ram_used_bytes)} / ${fmtBytes(sum.ram_total_bytes)}`
    : "—";
  const loadSub = (sum.load_1 !== null || sum.load_5 !== null || sum.load_15 !== null)
    ? `${sum.load_1 ?? "—"} / ${sum.load_5 ?? "—"} / ${sum.load_15 ?? "—"}`
    : "—";

  const swapSub = sum.swap_total_bytes
    ? `${fmtBytes(sum.swap_used_bytes)} / ${fmtBytes(sum.swap_total_bytes)}`
    : "";
  const swapCardHtml = (sum.swap_pct !== null && sum.swap_pct !== undefined)
    ? `<div class="hd-kpi">
        <div class="hd-kpi-label">Swap / Pagefile</div>
        <div class="hd-kpi-value">${sum.swap_pct.toFixed(1)}%</div>
        <div class="hd-kpi-sub">${esc(swapSub)}</div>
      </div>`
    : "";
  const rebootBannerHtml = (sum.uptime_sec !== null && sum.uptime_sec !== undefined && sum.uptime_sec > 0 && sum.uptime_sec < 86400)
    ? `<div class="alert-banner warning">⚠️ Хост перезагружался недавно — Uptime всего <strong>${esc(fmtUptime(sum.uptime_sec))}</strong></div>`
    : "";

  const kpisHtml = `
    ${rebootBannerHtml}
    <div class="hd-kpi-grid">
      <div class="hd-kpi">
        <div class="hd-kpi-label">CPU</div>
        <div class="hd-kpi-value">${sum.cpu_pct !== null && sum.cpu_pct !== undefined ? `${sum.cpu_pct.toFixed(1)}%` : "—"}</div>
      </div>
      <div class="hd-kpi">
        <div class="hd-kpi-label">RAM</div>
        <div class="hd-kpi-value">${sum.ram_pct !== null && sum.ram_pct !== undefined ? `${sum.ram_pct.toFixed(1)}%` : "—"}</div>
        <div class="hd-kpi-sub">${esc(ramSub)}</div>
      </div>
      ${swapCardHtml}
      <div class="hd-kpi">
        ${loadKpiInner(sum)}
      </div>
      <div class="hd-kpi">
        <div class="hd-kpi-label">Uptime</div>
        <div class="hd-kpi-value" style="font-size:18px">${esc(fmtUptime(sum.uptime_sec))}</div>
        <div class="hd-kpi-sub">${sum.agent_version ? `Agent ${esc(sum.agent_version)}` : ""}</div>
      </div>
    </div>`;

  const diskColors = ["#8b5cf6", "#06b6d4", "#ec4899", "#f97316", "#14b8a6", "#6366f1"];
  const diskIoDevices = Array.isArray(d.charts?.disk_io_by_device) ? d.charts.disk_io_by_device : [];
  const diskIoChartsHtml = diskIoDevices
    .filter((entry) => entry.points && entry.points.length)
    .map((entry, idx) =>
      chartCardHtml(`Диск ${entry.device} (%)`, entry.points, "%", diskColors[idx % diskColors.length], true)
    )
    .join("");
  const diskSpaceColors = ["#f43f5e", "#f59e0b", "#06b6d4", "#10b981", "#8b5cf6", "#3b82f6"];
  const netIfaces = Array.isArray(d.charts?.network_by_iface) ? d.charts.network_by_iface : [];
  const netChartsHtml = netIfaces.map((ifc) => networkChartCardHtml(ifc)).join("");
  const cpuThr = { warn: ov.cpu_warn ?? s.cpu_warn ?? 80, crit: ov.cpu_crit ?? s.cpu_crit ?? 95 };
  const ramThr = { warn: ov.ram_warn ?? s.ram_warn ?? 85, crit: ov.ram_crit ?? s.ram_crit ?? 95 };
  const chartsHtml = `
    <div class="hd-charts-grid">
      ${chartCardHtml("CPU (%)", d.charts?.cpu, "%", "#3b82f6", true, cpuThr)}
      ${chartCardHtml("RAM (%)", d.charts?.ram, "%", "#10b981", true, ramThr)}
      ${d.charts?.load?.length ? chartCardHtml("Load Avg (1m)", d.charts.load, "", "#f59e0b", false) : ""}
      ${diskIoChartsHtml}
      ${netChartsHtml}
    </div>`;

  const diskSpaceByMount = {};
  for (const entry of (Array.isArray(d.charts?.disk_space_by_mount) ? d.charts.disk_space_by_mount : [])) {
    diskSpaceByMount[entry.mount] = entry.points || [];
  }

  const diskWarn = ov.disk_warn ?? s.disk_warn ?? 85;
  const diskCrit = ov.disk_crit ?? s.disk_crit ?? 95;
  const disks = d.disks || [];
  const disksHtml = disks.length
    ? `<div class="table-wrap"><table class="data-table">
        <thead><tr><th>Точка монтирования</th><th>Занято</th><th>Использовано</th><th>Свободно</th><th>Всего</th><th>Прогноз</th></tr></thead>
        <tbody>
          ${disks.map((dk, idx) => {
            const pts = diskSpaceByMount[dk.mount] || [];
            const hasPts = pts.length > 0;
            const color = diskSpaceColors[idx % diskSpaceColors.length];
            const rowId = `disk-chart-row-${idx}`;
            const mainRow = `<tr class="${hasPts ? "disk-row-clickable" : ""}" ${hasPts ? `tabindex="0" data-action="toggle-disk" data-row-id="${rowId}" title="Нажмите, чтобы показать/скрыть график заполненности"` : ""}>
              <td>
                <span class="host-name-cell">
                  <code>${esc(dk.mount)}</code>
                  ${hasPts ? `<span class="disk-chevron" aria-hidden="true">›</span>` : ""}
                </span>
              </td>
              <td>${meterHtml(dk.used_pct, diskWarn, diskCrit)}</td>
              <td>${fmtBytes(dk.used_bytes)}</td>
              <td><strong>${fmtBytes(dk.free_bytes)}</strong></td>
              <td>${fmtBytes(dk.total_bytes)}</td>
              <td>${fmtForecast(dk.forecast)}</td>
            </tr>`;
            const chartRow = hasPts
              ? `<tr id="${rowId}" class="disk-chart-row hidden">
                  <td colspan="6">${chartCardHtml(`Заполненность ${dk.mount} (%)`, pts, "%", color, true, { warn: diskWarn, crit: diskCrit })}</td>
                </tr>`
              : "";
            return mainRow + chartRow;
          }).join("")}
        </tbody>
      </table></div>`
    : `<div class="muted">Диски не найдены</div>`;

  const fmtDiskRate = (bps, iops, unit) => {
    if (bps !== null && bps !== undefined) return fmtBytesPerSec(bps);
    if (iops !== null && iops !== undefined) return `${Number(iops).toFixed(iops >= 10 ? 1 : 2)} ${unit}`;
    return "—";
  };
  const fmtAwait = (r, w) => {
    if ((r === null || r === undefined) && (w === null || w === undefined)) return "—";
    const rv = r !== null && r !== undefined ? `${Number(r).toFixed(2)}` : "—";
    const wv = w !== null && w !== undefined ? `${Number(w).toFixed(2)}` : "—";
    return `${rv} / ${wv} ms`;
  };
  const diskIo = d.disk_io || [];
  const diskIoHtml = diskIo.length
    ? `<div class="hd-section">
        <h4>Нагрузка на диски (Disk I/O, ${diskIo.length})</h4>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Устройство / диск</th><th>Загрузка</th><th>Чтение</th><th>Запись</th><th>Задержка R/W</th><th>Очередь</th></tr></thead>
          <tbody>
            ${diskIo.map((dio) => `<tr>
              <td><code>${esc(dio.device)}</code></td>
              <td>${meterHtml(dio.util_pct, 75, 90)}</td>
              <td>${fmtDiskRate(dio.read_bps, dio.read_iops, "r/s")}</td>
              <td>${fmtDiskRate(dio.write_bps, dio.write_iops, "w/s")}</td>
              <td><code>${fmtAwait(dio.read_await_ms, dio.write_await_ms)}</code></td>
              <td>${dio.queue !== null && dio.queue !== undefined ? esc(dio.queue) : "—"}</td>
            </tr>`).join("")}
          </tbody>
        </table></div>
      </div>`
    : "";

  const triggers = d.triggers || [];
  const triggersHtml = triggers.length
    ? `<div class="table-wrap"><table class="data-table">
        <thead><tr><th>Важность</th><th>Проблема</th><th>С момента</th></tr></thead>
        <tbody>
          ${triggers.map((t) => {
            const prio = Number(t.priority || 0);
            const cls = prio >= 4 ? "crit" : prio >= 2 ? "warn" : "info";
            return `<tr>
              <td><span class="badge ${cls}">${esc(SEV_NAMES[prio] || prio)}</span></td>
              <td>${esc(t.description)}</td>
              <td class="muted">${fmtUnix(t.lastchange)}</td>
            </tr>`;
          }).join("")}
        </tbody>
      </table></div>`
    : `<div class="muted">Активных триггеров нет</div>`;

  const ifaces = d.interfaces || [];
  const ifacesHtml = ifaces.length
    ? `<div class="hd-section">
        <h4>Сетевые интерфейсы</h4>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Интерфейс</th><th>Входящий</th><th>Исходящий</th></tr></thead>
          <tbody>
            ${ifaces.map((ifc) => `<tr>
              <td><code>${esc(ifc.name)}</code></td>
              <td>${fmtBps(ifc.in_bps)}</td>
              <td>${fmtBps(ifc.out_bps)}</td>
            </tr>`).join("")}
          </tbody>
        </table></div>
      </div>`
    : "";

  const sysInfoLines = [];
  if (sum.os) sysInfoLines.push(`<div><strong>ОС:</strong> ${esc(sum.os)}</div>`);
  if (sum.uname) sysInfoLines.push(`<div><strong>Ядро / uname:</strong> <code>${esc(sum.uname)}</code></div>`);
  if (d.error) sysInfoLines.push(`<div class="text-crit"><strong>Ошибка агента:</strong> ${esc(d.error)}</div>`);
  const sysInfoHtml = sysInfoLines.length
    ? `<div class="hd-section"><h4>Системная информация</h4><div class="sys-info-list">${sysInfoLines.join("")}</div></div>`
    : "";

  const secondaryGrid = (ifacesHtml || sysInfoHtml)
    ? (ifacesHtml && sysInfoHtml ? `<div class="hd-two-col">${ifacesHtml}${sysInfoHtml}</div>` : `${ifacesHtml}${sysInfoHtml}`)
    : "";

  const metrics = d.metrics || [];
  const metricsHtml = metrics.length
    ? `<div class="hd-section">
        <h4>Прочие показатели</h4>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Метрика</th><th>Ключ</th><th>Значение</th></tr></thead>
          <tbody>
            ${metrics.map((m) => `<tr>
              <td>${esc(m.name)}</td>
              <td><code>${esc(m.key)}</code></td>
              <td><strong>${esc(m.value)} ${esc(m.units)}</strong></td>
            </tr>`).join("")}
          </tbody>
        </table></div>
      </div>`
    : "";

  const services = d.services || [];
  const servicesHtml = services.length
    ? `<div class="hd-section">
        <h4>Службы (${services.length})</h4>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Статус</th><th>Служба</th><th>Ключ</th></tr></thead>
          <tbody>
            ${services.map((svc) => `<tr>
              <td><span class="badge ${svc.running ? "ok" : "down"}">${esc(svc.state_label)}</span></td>
              <td>${esc(svc.name)}</td>
              <td><code>${esc(svc.key)}</code></td>
            </tr>`).join("")}
          </tbody>
        </table></div>
      </div>`
    : "";

  const recentEvents = d.recent_events || [];
  const eventsHtml = recentEvents.length
    ? `<div class="hd-section">
        <h4>История проблем и событий (${recentEvents.length})</h4>
        <div class="table-wrap"><table class="data-table">
          <thead><tr><th>Время</th><th>Статус</th><th>Важность</th><th>Событие</th></tr></thead>
          <tbody>
            ${recentEvents.map((ev) => {
              const prio = Number(ev.severity || 0);
              const sCls = prio >= 4 ? "crit" : prio >= 2 ? "warn" : "info";
              const stCls = ev.status === "PROBLEM" ? "down" : "ok";
              return `<tr>
                <td class="muted" style="white-space:nowrap">${fmtUnix(ev.clock)}</td>
                <td><span class="badge ${stCls}">${esc(ev.status)}</span></td>
                <td><span class="badge ${sCls}">${esc(SEV_NAMES[prio] || prio)}</span></td>
                <td>${esc(ev.name)}</td>
              </tr>`;
            }).join("")}
          </tbody>
        </table></div>
      </div>`
    : "";

  let yuccaSectionHtml = "";
  if (d.yucca && d.yucca.counts && d.yucca.counts.total > 0) {
    const yc = d.yucca.counts;
    const yg = d.yucca.globals || {};
    const cams = d.yucca.cameras || [];
    const offlineCams = cams.filter((c) => c.status === "OFFLINE");
    const onlineCount = yc.online;
    const totalCount = yc.total;
    const allOk = offlineCams.length === 0;

    const licText = yg.license_expires_iso
      ? `Лицензия до ${new Date(yg.license_expires_iso).toLocaleDateString("ru-RU")} (${Math.max(0, Math.round(yg.license_days_left ?? 0))} дн.)`
      : "";
    const offlineHtml = offlineCams.length === 1
      ? `<div class="text-crit" style="margin-top:6px;font-size:13px">Не в сети: <strong>${esc(offlineCams[0].cam_name || `cam-${offlineCams[0].cam_id}`)}</strong></div>`
      : offlineCams.length > 1
      ? `<div class="text-crit" style="margin-top:6px;font-size:13px">Не в сети: <strong>${offlineCams.map((c) => esc(c.cam_name || `cam-${c.cam_id}`)).join(", ")}</strong></div>`
      : "";

    yuccaSectionHtml = `<div class="hd-section">
      <div class="yucca-inline-head" style="margin-bottom:0">
        <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
          <h4 style="margin:0">Камеры</h4>
          <span class="yucca-pill ${allOk ? "ok" : "down"}">${onlineCount} из ${totalCount} в сети</span>
        </div>
        <span class="muted" style="font-size:12px">${esc(licText)}</span>
      </div>
      ${offlineHtml}
    </div>`;
  }

  document.getElementById("hdBody").innerHTML = `
    ${kpisHtml}
    ${yuccaSectionHtml}
    ${chartsHtml}
    <div class="hd-section">
      <h4>Все диски и файловые системы (${disks.length})</h4>
      ${disksHtml}
    </div>
    ${diskIoHtml}
    <div class="hd-section">
      <h4>Активные триггеры (${triggers.length})</h4>
      ${triggersHtml}
    </div>
    ${servicesHtml}
    ${eventsHtml}
    ${secondaryGrid}
    ${metricsHtml}
  `;
}

window.toggleDiskChart = function (rowId, trEl) {
  const row = document.getElementById(rowId);
  if (!row) return;
  const isHidden = row.classList.toggle("hidden");
  if (trEl) trEl.classList.toggle("expanded", !isHidden);
};

// ---------- Yucca Video Monitoring ----------

async function loadYucca(forceRefresh = false) {
  try {
    const data = forceRefresh
      ? await api("/api/yucca/refresh", { method: "POST" })
      : await api("/api/yucca/status");
    state.yucca = data;
    renderYucca(data);
  } catch (err) {
    toast(`Ошибка загрузки Yucca: ${err.message}`, "error");
  }
}

function fmtDurationRu(startedIso, resolvedIso = null) {
  if (!startedIso) return "—";
  const st = new Date(startedIso).getTime();
  const en = resolvedIso ? new Date(resolvedIso).getTime() : Date.now();
  const sec = Math.max(0, Math.floor((en - st) / 1000));
  if (sec < 60) return `${sec} сек`;
  const min = Math.floor(sec / 60);
  if (min < 60) return `${min} мин`;
  const hrs = Math.floor(min / 60);
  return `${hrs} ч ${min % 60} мин`;
}

function renderYucca(data) {
  const counts = data.counts || {};
  const g = data.globals || {};
  const sync = data.sync || {};

  const navBadge = document.getElementById("yuccaNavBadge");
  if (navBadge) {
    const prob = Number(counts.problem || 0);
    navBadge.textContent = String(prob);
    navBadge.classList.toggle("hidden", prob <= 0);
  }

  document.getElementById("yuccaHostLabel").textContent = data.host || "Dubr-Serv-Video";
  document.getElementById("yuccaOnlineCount").textContent = counts.online ?? 0;
  document.getElementById("yuccaTotalCount").textContent = counts.total ?? 0;
  document.getElementById("yuccaProblemCount").textContent = counts.problem ?? 0;
  document.getElementById("yuccaProblemSub").textContent =
    `Офлайн: ${counts.offline ?? 0} · STALE: ${counts.stale ?? 0} (клик — фильтр)`;

  const syncBanner = document.getElementById("yuccaSyncBanner");
  if (sync.ok === false) {
    syncBanner.textContent = `Ошибка синхронизации с Zabbix API: ${sync.error || "нет связи"}. Ложное падение камер не фиксируется.`;
    syncBanner.classList.remove("hidden");
  } else {
    syncBanner.classList.add("hidden");
  }
  document.getElementById("yuccaSyncMeta").textContent = sync.last_ok_at
    ? `Обновлено: ${fmtDate(sync.last_ok_at)}`
    : "Ожидание синхронизации…";

  const licEl = document.getElementById("yuccaLicenseStatus");
  const licMeta = document.getElementById("yuccaLicenseMeta");
  if (g.license_expired === true) {
    licEl.textContent = "Истекла";
    licEl.className = "kpi-value text-crit";
  } else if (g.license_expired === false) {
    licEl.textContent = "Активна";
    licEl.className = "kpi-value text-ok";
  } else {
    licEl.textContent = "—";
    licEl.className = "kpi-value muted";
  }
  if (g.license_expires_iso) {
    const dtStr = new Date(g.license_expires_iso).toLocaleDateString("ru-RU");
    const days = g.license_days_left !== null && g.license_days_left !== undefined
      ? ` (${Math.max(0, Math.round(g.license_days_left))} дн.)`
      : "";
    licMeta.textContent = `до ${dtStr}${days}`;
  } else {
    licMeta.textContent = "—";
  }

  document.getElementById("yuccaFailoverVal").textContent = g.failover_total ?? "—";
  document.getElementById("yuccaSmtpVal").textContent = g.smtp_failed ?? "—";
  document.getElementById("yuccaCountersMeta").textContent =
    `Δ failover: +${g.failover_delta ?? 0} · Δ smtp: +${g.smtp_delta ?? 0}`;

  renderYuccaCamerasTable(data.cameras || []);
  renderYuccaIncidentsTable(data.incidents || []);
}

function renderYuccaCamerasTable(cameras) {
  const q = (document.getElementById("yuccaSearch")?.value || "").trim().toLowerCase();
  const f = state.yuccaFilter || "all";
  const filtered = cameras.filter((c) => {
    if (f === "PROBLEM") {
      if (c.status !== "OFFLINE" && c.status !== "STALE") return false;
    } else if (f !== "all" && c.status !== f) {
      return false;
    }
    if (!q) return true;
    return (
      (c.cam_name || "").toLowerCase().includes(q) ||
      String(c.cam_id || "").toLowerCase().includes(q) ||
      (c.cam_slug || "").toLowerCase().includes(q)
    );
  });

  const tbody = document.getElementById("yuccaCamerasBody");
  if (!tbody) return;
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Камеры не найдены</td></tr>`;
    return;
  }

  tbody.innerHTML = filtered
    .map((c) => {
      const stCls = c.status === "ONLINE" ? "ok" : c.status === "OFFLINE" ? "down" : "warn";
      const arch = c.archive_hours !== null && c.archive_hours !== undefined
        ? `${Number(c.archive_hours).toFixed(1)}`
        : "—";
      const checked = c.last_clock ? fmtUnix(c.last_clock) : "—";
      return `<tr>
        <td><strong>${esc(c.cam_name || `cam-${c.cam_id}`)}</strong></td>
        <td><code>${esc(c.cam_id)}</code></td>
        <td>${c.cam_slug ? `<code>${esc(c.cam_slug)}</code>` : `<span class="muted">—</span>`}</td>
        <td><span class="badge ${stCls}">${esc(c.status)}</span></td>
        <td>${arch}</td>
        <td class="muted">${checked}</td>
        <td class="col-actions">
          <span class="row-actions">
            <button type="button" class="btn btn-secondary btn-sm" data-action="yucca-history" data-cam-id="${esc(c.cam_id)}">История</button>
            <button type="button" class="btn btn-secondary btn-sm" data-action="yucca-rename" data-cam-id="${esc(c.cam_id)}" data-name="${esc(c.cam_name || "")}" data-slug="${esc(c.cam_slug || "")}">Имя</button>
          </span>
        </td>
      </tr>`;
    })
    .join("");
}

function renderYuccaIncidentsTable(incidents) {
  const f = state.yuccaIncFilter || "all";
  const filtered = f === "all" ? incidents : incidents.filter((i) => i.status === f);
  const tbody = document.getElementById("yuccaIncidentsBody");
  if (!tbody) return;
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Инцидентов нет</td></tr>`;
    return;
  }
  tbody.innerHTML = filtered
    .map((inc) => {
      const stCls = inc.status === "OPEN" ? "down" : inc.status === "ACK" ? "warn" : "ok";
      return `<tr>
        <td><span class="badge ${stCls}">${esc(inc.status)}</span></td>
        <td><code>${esc(inc.event_type)}</code></td>
        <td><strong>${esc(inc.cam_name || `cam-${inc.cam_id}`)}</strong> <span class="muted">(ID: ${esc(inc.cam_id)})</span></td>
        <td>${esc(inc.reason)}</td>
        <td class="muted">${fmtDate(inc.started_at)}</td>
        <td>${fmtDurationRu(inc.started_at, inc.resolved_at)}</td>
        <td class="col-actions">
          ${inc.status === "OPEN"
            ? `<button type="button" class="btn btn-secondary btn-sm" data-action="yucca-ack" data-inc-id="${inc.id}">ACK</button>`
            : `<span class="muted">—</span>`}
        </td>
      </tr>`;
    })
    .join("");
}

async function ackYuccaIncident(incId) {
  try {
    await api(`/api/yucca/incidents/${incId}/ack`, { method: "POST" });
    toast("Инцидент подтверждён (ACK)", "ok");
    loadYucca(false);
  } catch (err) {
    toast(`Ошибка ACK: ${err.message}`, "error");
  }
}

function openYuccaRename(camId, name, slug) {
  document.getElementById("yr_cam_id").value = camId;
  document.getElementById("yr_name").value = name && !name.startsWith("cam-") ? name : "";
  document.getElementById("yr_slug").value = slug || "";
  openDialog("yuccaRenameModal");
}

async function openYuccaHistory(camId) {
  document.getElementById("yhTitle").textContent = `История камеры #${camId}`;
  document.getElementById("yhSubtitle").textContent = "";
  document.getElementById("yhBody").innerHTML = `<div class="empty-cell">Загрузка истории…</div>`;
  openDialog("yuccaHistoryModal");
  try {
    const d = await api(`/api/yucca/cameras/${encodeURIComponent(camId)}/history?hours=24`);
    const cam = d.camera || {};
    document.getElementById("yhTitle").textContent = cam.cam_name || `cam-${camId}`;
    document.getElementById("yhSubtitle").innerHTML = `ID: <code>${esc(camId)}</code>${cam.cam_slug ? ` · slug: <code>${esc(cam.cam_slug)}</code>` : ""}`;
    document.getElementById("yhBody").innerHTML = `
      <div class="hd-charts-grid">
        ${chartCardHtml("Running (0/1)", d.running, "", "#10b981", false)}
        ${d.archive?.length ? chartCardHtml("Глубина архива (ч)", d.archive, " ч", "#3b82f6", false) : `<div class="chart-card"><div class="chart-header"><span class="chart-title">Глубина архива (ч)</span></div><div class="chart-empty">Метрика archive_depth не поступает для этой камеры</div></div>`}
      </div>`;
  } catch (err) {
    document.getElementById("yhBody").innerHTML = `<div class="alert-banner error">${esc(err.message)}</div>`;
  }
}

function setupYuccaControls() {
  document.getElementById("yuccaRefreshBtn")?.addEventListener("click", () => loadYucca(true));
  document.getElementById("yuccaSearch")?.addEventListener("input", () => {
    if (state.yucca) renderYuccaCamerasTable(state.yucca.cameras || []);
  });
  document.getElementById("yuccaProblemCard")?.addEventListener("click", () => {
    state.yuccaFilter = state.yuccaFilter === "PROBLEM" ? "all" : "PROBLEM";
    document.querySelectorAll("#yuccaFilterPills .filter-pill").forEach((b) => {
      const act = b.dataset.yfilter === state.yuccaFilter;
      b.classList.toggle("active", act);
      b.setAttribute("aria-pressed", String(act));
    });
    if (state.yucca) renderYuccaCamerasTable(state.yucca.cameras || []);
  });

  document.querySelectorAll("#yuccaFilterPills .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.yuccaFilter = btn.dataset.yfilter || "all";
      document.querySelectorAll("#yuccaFilterPills .filter-pill").forEach((b) => {
        const act = b === btn;
        b.classList.toggle("active", act);
        b.setAttribute("aria-pressed", String(act));
      });
      if (state.yucca) renderYuccaCamerasTable(state.yucca.cameras || []);
    });
  });

  document.querySelectorAll("#yuccaIncFilter .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.yuccaIncFilter = btn.dataset.ifilter || "all";
      document.querySelectorAll("#yuccaIncFilter .filter-pill").forEach((b) => {
        const act = b === btn;
        b.classList.toggle("active", act);
        b.setAttribute("aria-pressed", String(act));
      });
      if (state.yucca) renderYuccaIncidentsTable(state.yucca.incidents || []);
    });
  });

  document.getElementById("yuccaImportFile")?.addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    try {
      const parsed = JSON.parse(await file.text());
      const res = await api("/api/yucca/directory/import", {
        method: "POST",
        body: JSON.stringify(parsed),
      });
      toast(`Импортировано имён камер: ${res.imported}`, "ok");
      loadYucca(false);
    } catch (err) {
      toast(`Ошибка импорта имён: ${err.message}`, "error");
    } finally {
      e.target.value = "";
    }
  });

  document.getElementById("yuccaRenameForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const camId = document.getElementById("yr_cam_id").value;
    const name = document.getElementById("yr_name").value.trim();
    const slug = document.getElementById("yr_slug").value.trim();
    try {
      await api(`/api/yucca/directory/${encodeURIComponent(camId)}`, {
        method: "PUT",
        body: JSON.stringify({ name, slug }),
      });
      closeDialog("yuccaRenameModal");
      toast("Имя камеры сохранено", "ok");
      loadYucca(false);
    } catch (err) {
      toast(`Ошибка сохранения: ${err.message}`, "error");
    }
  });
}

// ---------- Docker Containers ----------

function fmtBytesCompact(bytes) {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return "—";
  const b = Number(bytes);
  if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(2)} GiB`;
  if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MiB`;
  if (b >= 1024) return `${(b / 1024).toFixed(0)} KiB`;
  return `${Math.round(b)} B`;
}

function fmtRateBytes(bps) {
  if (bps === null || bps === undefined || Number.isNaN(bps)) return "—";
  const b = Number(bps);
  if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(2)} MB/s`;
  if (b >= 1024) return `${(b / 1024).toFixed(1)} KB/s`;
  return `${Math.round(b)} B/s`;
}

function fmtDockerUptime(sec) {
  if (sec === null || sec === undefined || sec < 0) return "—";
  const s = Math.floor(sec);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}д ${h}ч`;
  if (h > 0) return `${h}ч ${m}м`;
  return `${Math.max(1, m)}м`;
}

function getDockerBadge(c) {
  if (c.oom_killed) return { cls: "dc-badge-down", label: "OOM killed" };
  if (c.dead) return { cls: "dc-badge-down", label: "dead" };
  if (c.restarting) return { cls: "dc-badge-warn", label: "restarting" };
  if (!c.running) {
    return {
      cls: "dc-badge-down",
      label: c.exit_code !== null && c.exit_code !== undefined ? `${c.status} (${c.exit_code})` : c.status,
    };
  }
  if (c.paused) return { cls: "dc-badge-warn", label: "paused" };
  return { cls: "dc-badge-ok", label: c.status || "running" };
}

async function loadDockerContainers(forceRefresh = false) {
  const sort = state.dockerSort || { key: "default", dir: "desc" };
  if (sort.key && sort.key !== "default") {
    const mul = sort.dir === "asc" ? 1 : -1;
    list = [...list].sort((a, b) => {
      if (sort.key === "name") return a.name.localeCompare(b.name) * mul;
      const valOf = (x) => {
        if (sort.key === "cpu") return x.cpu_pct ?? -1;
        if (sort.key === "ram") return x.memory_bytes ?? -1;
        if (sort.key === "net") return (x.net_rx_bps ?? 0) + (x.net_tx_bps ?? 0);
        if (sort.key === "uptime") return x.uptime_sec ?? -1;
        if (sort.key === "restarts") return x.restart_count ?? 0;
        return 0;
      };
      return (valOf(a) - valOf(b)) * mul;
    });
  }
  document.querySelectorAll(".dc-sort").forEach((th) => {
    const active = th.dataset.dcSort === sort.key;
    th.classList.toggle("is-sorted", active);
    th.dataset.sortDir = active ? sort.dir : "";
  });

  const tbody = document.getElementById("dockerTableBody");
  if (!state.docker && tbody) {
    tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">Загрузка контейнеров…</td></tr>';
  }
  try {
    const data = await api(`/api/docker/containers?refresh=${forceRefresh ? "true" : "false"}`);
    state.docker = data;
    renderDockerContainers();
    if (forceRefresh) toast("Список контейнеров обновлён", "ok");
  } catch (err) {
    if (tbody) {
      tbody.innerHTML = `<tr><td colspan="8" class="empty-cell">Ошибка загрузки: ${esc(err.message)}</td></tr>`;
    }
    toast(`Ошибка Docker: ${err.message}`, "error");
  }
}

function renderDockerContainers() {
  const data = state.docker;
  if (!data) return;
  const s = data.summary || {};
  const setText = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = String(v ?? 0); };
  setText("dcTotal", s.total || 0);
  setText("dcRunning", s.running || 0);
  setText("dcStopped", s.stopped || 0);
  setText("dcRestarts", (s.restarting || 0) + (s.oom_killed || 0));

  const navBadge = document.getElementById("dockerNavBadge");
  if (navBadge) {
    const bad = (s.stopped || 0) + (s.oom_killed || 0);
    if (bad > 0) {
      navBadge.textContent = String(bad);
      navBadge.classList.remove("hidden");
    } else {
      navBadge.classList.add("hidden");
    }
  }

  const hosts = data.hosts || [];
  const metaWrap = document.getElementById("dockerHostsMeta");
  if (metaWrap) {
    if (hosts.length) {
      metaWrap.classList.remove("hidden");
      metaWrap.innerHTML = hosts.map((h) => {
        const parts = [];
        if (h.server_version) parts.push(`Docker ${esc(h.server_version)}`);
        if (h.os) parts.push(esc(h.os));
        if (h.driver) parts.push(esc(h.driver));
        if (h.containers_size !== null && h.containers_size !== undefined) parts.push(`Контейнеры: <strong>${fmtBytesCompact(h.containers_size)}</strong>`);
        if (h.volumes_size !== null && h.volumes_size !== undefined) parts.push(`Volumes: <strong>${fmtBytesCompact(h.volumes_size)}</strong>`);
        if (h.images_size) parts.push(`Образы: <strong>${fmtBytesCompact(h.images_size)}</strong>`);
        return `<div class="docker-host-pill">
          <button type="button" class="link-btn" data-action="open-host" data-hostid="${esc(h.hostid)}"><strong>${esc(h.name)}</strong></button>
          <span class="docker-host-sep">·</span>
          <span>${parts.join(' <span class="docker-host-sep">·</span> ')}</span>
        </div>`;
      }).join("");
    } else {
      metaWrap.classList.add("hidden");
    }
  }

  const hostSelect = document.getElementById("dockerHostFilter");
  if (hostSelect) {
    if (hosts.length > 1) {
      hostSelect.classList.remove("hidden");
      const current = state.dockerHostFilter;
      hostSelect.innerHTML =
        '<option value="all">Все хосты</option>' +
        hosts.map((h) => `<option value="${esc(h.hostid)}"${current === h.hostid ? " selected" : ""}>${esc(h.name)}</option>`).join("");
    } else {
      hostSelect.classList.add("hidden");
      state.dockerHostFilter = "all";
    }
  }

  const query = (document.getElementById("dockerSearch")?.value || "").trim().toLowerCase();
  const filter = state.dockerFilter || "all";
  const hostFilter = state.dockerHostFilter || "all";

  let list = (data.containers || []).filter((c) => {
    if (hostFilter !== "all" && String(c.hostid) !== String(hostFilter)) return false;
    if (filter === "running" && (!c.running || c.paused || c.restarting)) return false;
    if (filter === "stopped" && c.running) return false;
    if (filter === "restarts" && !c.restarting && !(c.restart_count > 0) && !c.oom_killed) return false;
    if (query) {
      const hay = `${c.name} ${c.image} ${c.host_name} ${c.status}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }
    return true;
  });

  const sort = state.dockerSort || { key: "default", dir: "desc" };
  if (sort.key && sort.key !== "default") {
    const mul = sort.dir === "asc" ? 1 : -1;
    list = [...list].sort((a, b) => {
      if (sort.key === "name") return a.name.localeCompare(b.name) * mul;
      const valOf = (x) => {
        if (sort.key === "cpu") return x.cpu_pct ?? -1;
        if (sort.key === "ram") return x.memory_bytes ?? -1;
        if (sort.key === "net") return (x.net_rx_bps ?? 0) + (x.net_tx_bps ?? 0);
        if (sort.key === "uptime") return x.uptime_sec ?? -1;
        if (sort.key === "restarts") return x.restart_count ?? 0;
        return 0;
      };
      return (valOf(a) - valOf(b)) * mul;
    });
  }
  document.querySelectorAll(".dc-sort").forEach((th) => {
    const active = th.dataset.dcSort === sort.key;
    th.classList.toggle("is-sorted", active);
    th.dataset.sortDir = active ? sort.dir : "";
  });

  const tbody = document.getElementById("dockerTableBody");
  if (!tbody) return;
  if (!list.length) {
    tbody.innerHTML = '<tr><td colspan="8" class="empty-cell">Контейнеры не найдены</td></tr>';
    return;
  }

  tbody.innerHTML = list.map((c) => {
    const badge = getDockerBadge(c);
    const cpuText = c.cpu_pct !== null && c.cpu_pct !== undefined && c.running ? `${c.cpu_pct.toFixed(2)}%` : "—";
    const memText = c.memory_bytes !== null && c.memory_bytes !== undefined && c.running ? fmtBytesCompact(c.memory_bytes) : "—";
    const netText = c.running && (c.net_rx_bps !== null || c.net_tx_bps !== null)
      ? `<span class="dc-net-in">↓ ${fmtRateBytes(c.net_rx_bps)}</span><br><span class="dc-net-out">↑ ${fmtRateBytes(c.net_tx_bps)}</span>`
      : "—";
    const uptimeText = c.running
      ? fmtDockerUptime(c.uptime_sec)
      : (c.finished_at ? `стоп ${fmtUnix(c.finished_at)}` : "—");
    const restartsText = c.restart_count > 0
      ? `<span class="dc-restart-warn">${c.restart_count}</span>`
      : "0";

    return `<tr class="dc-row-click" tabindex="0" data-action="open-container" data-hostid="${esc(c.hostid)}" data-name="${esc(c.name)}">
      <td>
        <div class="dc-name">${esc(c.name)}</div>
        <div class="dc-image">${esc(c.image || "—")}</div>
      </td>
      <td>
        <button type="button" class="link-btn" data-action="open-host" data-hostid="${esc(c.hostid)}">${esc(c.host_name)}</button>
      </td>
      <td><span class="dc-badge ${badge.cls}">${esc(badge.label)}</span></td>
      <td class="mono">${esc(cpuText)}</td>
      <td class="mono">${esc(memText)}</td>
      <td class="mono dc-net-cell">${netText}</td>
      <td class="mono muted">${esc(uptimeText)}</td>
      <td class="mono">${restartsText}</td>
    </tr>`;
  }).join("");
}

async function openDockerDetail(hostid, name, hours = null) {
  if (!hostid || !name) return;
  if (hours !== null) state.activeDockerHours = hours;
  state.activeDocker = { hostid: String(hostid), name: String(name) };

  document.querySelectorAll("#ddRangeGroup button").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.hours) === state.activeDockerHours);
  });

  const titleEl = document.getElementById("ddTitle");
  const metaEl = document.getElementById("ddMeta");
  const bodyEl = document.getElementById("ddBody");
  if (titleEl) titleEl.textContent = name;
  if (metaEl) metaEl.innerHTML = "";
  if (bodyEl) bodyEl.innerHTML = '<div class="empty-cell">Загрузка показателей контейнера…</div>';
  openDialog("dockerDetailModal");

  try {
    const data = await api(
      `/api/docker/containers/${encodeURIComponent(hostid)}/${encodeURIComponent(name)}/details?hours=${state.activeDockerHours}`
    );
    renderDockerDetail(data);
  } catch (err) {
    if (bodyEl) bodyEl.innerHTML = `<div class="empty-cell">Ошибка: ${esc(err.message)}</div>`;
  }
}

function renderDockerDetail(data) {
  const c = data.container || {};
  const ch = data.charts || {};
  const badge = getDockerBadge(c);
  const metaEl = document.getElementById("ddMeta");
  if (metaEl) {
    metaEl.innerHTML = `
      <span class="dc-badge ${badge.cls}">${esc(badge.label)}</span>
      <span class="meta-chip">${esc(c.host_name || "")}</span>
      ${c.image ? `<span class="meta-chip">${esc(c.image)}</span>` : ""}
    `;
  }

  const cpuChart = buildLineChartSvg(ch.cpu || [], "%", "#60a5fa", false);
  const ramChart = buildLineChartSvg(ch.ram_mb || [], " MiB", "#34d399", false);
  const netChart = buildDualLineChartSvg(ch.net_rx || [], ch.net_tx || [], (v) => fmtRateBytes(v));

  const bodyEl = document.getElementById("ddBody");
  if (!bodyEl) return;

  const kv = [
    ["Образ", c.image || "—"],
    ["PID", c.pid ?? "—"],
    ["Рестарты", c.restart_count ?? 0],
    ["Exit code", c.exit_code ?? "—"],
    ["vCPU (online)", c.online_cpus ?? "—"],
    ["CPU user / kernel", c.cpu_user_rate !== null || c.cpu_kernel_rate !== null ? `${c.cpu_user_rate ?? "—"}s / ${c.cpu_kernel_rate ?? "—"}s` : "—"],
    ["Throttling", c.throttled_periods !== null ? `${c.throttled_periods} периодов (${c.throttled_time ?? 0}s)` : "—"],
    ["Пик RAM", c.mem_max_bytes ? fmtBytesCompact(c.mem_max_bytes) : "—"],
    ["Пакеты RX / TX", c.net_rx_pps !== null || c.net_tx_pps !== null ? `${c.net_rx_pps ?? 0} / ${c.net_tx_pps ?? 0} pps` : "—"],
    ["Ошибки RX / TX", c.net_rx_errors !== null || c.net_tx_errors !== null ? `${c.net_rx_errors ?? 0} / ${c.net_tx_errors ?? 0}` : "—"],
    ["Создан", c.created_at ? fmtUnix(c.created_at) : "—"],
    ["Запущен", c.started_at ? fmtUnix(c.started_at) : "—"],
    ["Остановлен", c.finished_at ? fmtUnix(c.finished_at) : "—"],
  ];

  bodyEl.innerHTML = `
    ${c.error ? `<div class="alert-banner error">${esc(c.error)}</div>` : ""}
    <div class="hd-kpi-grid">
      <div class="hd-kpi">
        <span class="hd-kpi-label">CPU</span>
        <strong class="hd-kpi-val">${c.cpu_pct !== null && c.running ? `${c.cpu_pct.toFixed(2)}%` : "—"}</strong>
        <span class="hd-kpi-sub">${c.online_cpus ? `${c.online_cpus} vCPU` : "—"}</span>
      </div>
      <div class="hd-kpi">
        <span class="hd-kpi-label">RAM</span>
        <strong class="hd-kpi-val">${c.memory_bytes !== null && c.running ? fmtBytesCompact(c.memory_bytes) : "—"}</strong>
        <span class="hd-kpi-sub">${c.mem_max_bytes ? `пик ${fmtBytesCompact(c.mem_max_bytes)}` : "текущее"}</span>
      </div>
      <div class="hd-kpi">
        <span class="hd-kpi-label">СЕТЬ ↓ / ↑</span>
        <strong class="hd-kpi-val dc-kpi-net">${c.running ? fmtRateBytes(c.net_rx_bps) : "—"}</strong>
        <span class="hd-kpi-sub">${c.running ? `↑ ${fmtRateBytes(c.net_tx_bps)}` : "остановлен"}</span>
      </div>
      <div class="hd-kpi">
        <span class="hd-kpi-label">UPTIME</span>
        <strong class="hd-kpi-val">${c.running ? fmtDockerUptime(c.uptime_sec) : "—"}</strong>
        <span class="hd-kpi-sub">PID ${c.pid ?? "—"} · рестартов: ${c.restart_count ?? 0}</span>
      </div>
    </div>

    <div class="hd-charts-grid">
      <div class="hd-chart-card">
        <div class="hd-chart-head"><span>CPU (%)</span></div>
        ${cpuChart}
      </div>
      <div class="hd-chart-card">
        <div class="hd-chart-head"><span>RAM (MiB)</span></div>
        ${ramChart}
      </div>
      <div class="hd-chart-card hd-chart-wide">
        <div class="hd-chart-head"><span>Сеть (RX ↓ зелёный · TX ↑ синий)</span></div>
        ${netChart}
      </div>
    </div>

    <div class="card">
      <div class="card-header"><h3 class="card-title">Подробности контейнера</h3></div>
      <div class="dc-kv-grid">
        ${kv.map(([k, v]) => `<div class="dc-kv"><span class="dc-kv-k">${esc(k)}</span><span class="dc-kv-v mono">${esc(v)}</span></div>`).join("")}
      </div>
    </div>
  `;
}

function setupDockerControls() {
  document.querySelectorAll("#dockerFilterGroup .filter-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.dockerFilter = btn.dataset.dcFilter || "all";
      document.querySelectorAll("#dockerFilterGroup .filter-pill").forEach((b) => {
        const active = b === btn;
        b.classList.toggle("active", active);
        b.setAttribute("aria-pressed", active ? "true" : "false");
      });
      renderDockerContainers();
    });
  });
  document.getElementById("dockerHostFilter")?.addEventListener("change", (e) => {
    state.dockerHostFilter = e.target.value || "all";
    renderDockerContainers();
  });
  document.getElementById("dockerSearch")?.addEventListener("input", () => renderDockerContainers());
  document.getElementById("dockerRefreshBtn")?.addEventListener("click", () => loadDockerContainers(true));
  document.querySelectorAll(".dc-sort").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.dcSort;
      if (state.dockerSort.key === key) {
        state.dockerSort.dir = state.dockerSort.dir === "desc" ? "asc" : "desc";
      } else {
        state.dockerSort = { key, dir: key === "name" ? "asc" : "desc" };
      }
      renderDockerContainers();
    });
  });
  document.querySelectorAll("#ddRangeGroup button").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (state.activeDocker) {
        openDockerDetail(state.activeDocker.hostid, state.activeDocker.name, Number(btn.dataset.hours));
      }
    });
  });
  document.getElementById("ddOpenHostBtn")?.addEventListener("click", () => {
    if (state.activeDocker) {
      closeDialog("dockerDetailModal");
      openHostDetail(state.activeDocker.hostid);
    }
  });
}

// ---------- Websites / HTTP Monitoring ----------

async function loadSites() {
  try {
    const data = await api("/api/sites");
    state.sites = data.sites || [];
    const s = data.summary || {};
    const setText = (id, v) => { const el = document.getElementById(id); if (el) el.textContent = String(v ?? 0); };
    setText("siteTotal", s.total || 0);
    setText("siteUp", s.up || 0);
    setText("siteDown", s.down || 0);
    setText("siteSslWarn", s.ssl_warn || 0);

    const badge = document.getElementById("sitesNavBadge");
    if (badge) {
      if ((s.down || 0) > 0) {
        badge.textContent = String(s.down);
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
      }
    }
    renderSitesTable();
  } catch (err) {
    toast(`Ошибка загрузки сайтов: ${err.message}`, "error");
  }
}

function renderSitesTable() {
  const tbody = document.getElementById("sitesTableBody");
  if (!tbody) return;
  const q = (document.getElementById("siteSearch")?.value || "").trim().toLowerCase();
  const list = (state.sites || []).filter((s) => {
    if (!q) return true;
    return `${s.name} ${s.url} ${s.last_error || ""}`.toLowerCase().includes(q);
  });
  if (!list.length) {
    tbody.innerHTML = '<tr><td colspan="7" class="empty-cell">Сайты не найдены — нажмите «+ Добавить сайт»</td></tr>';
    return;
  }
  tbody.innerHTML = list.map((s) => {
    let badgeCls = "dc-badge-warn";
    let statusLbl = "—";
    if (!s.enabled) {
      badgeCls = "dc-badge-muted";
      statusLbl = "пауза";
    } else if (s.last_status === "up") {
      badgeCls = "dc-badge-ok";
      statusLbl = "UP";
    } else if (s.last_status === "down") {
      badgeCls = "dc-badge-down";
      statusLbl = "DOWN";
    }

    let sslHtml = "—";
    if (s.last_ssl_days !== null && s.last_ssl_days !== undefined) {
      const warnDays = Number(s.ssl_warn_days || 14);
      const cls = s.last_ssl_days <= 3 ? "dc-badge-down" : (s.last_ssl_days <= warnDays ? "dc-badge-warn" : "dc-badge-ok");
      sslHtml = `<span class="dc-badge ${cls}">${s.last_ssl_days} дн.</span>`;
    }

    const latHtml = s.last_latency_ms !== null && s.last_latency_ms !== undefined ? `${Math.round(s.last_latency_ms)} ms` : "—";
    const checkedText = s.last_checked_at ? fmtDate(s.last_checked_at) : "—";
    const errLine = s.last_error ? `<div class="site-err">${esc(s.last_error)}</div>` : "";

    return `<tr class="dc-row-click" tabindex="0" data-action="site-history" data-site-id="${s.id}">
      <td>
        <div class="dc-name">${esc(s.name)}</div>
        <div class="dc-image">${esc(s.url)}</div>
        ${errLine}
      </td>
      <td><span class="dc-badge ${badgeCls}">${esc(statusLbl)}</span></td>
      <td class="mono">${s.last_code ?? "—"}</td>
      <td class="mono">${esc(latHtml)}</td>
      <td>${sslHtml}</td>
      <td class="mono muted">${esc(checkedText)}</td>
      <td class="col-actions">
        <span class="row-actions">
          <button type="button" class="btn btn-secondary btn-sm" data-action="site-check" data-site-id="${s.id}">Проверить</button>
          <button type="button" class="btn btn-secondary btn-sm" data-action="site-edit" data-site-id="${s.id}">Изм.</button>
        </span>
      </td>
    </tr>`;
  }).join("");
}

function openSiteModal(siteId = null) {
  const s = siteId ? (state.sites || []).find((x) => Number(x.id) === Number(siteId)) : null;
  document.getElementById("siteModalTitle").textContent = s ? "Редактировать сайт" : "Добавить сайт";
  document.getElementById("site_id").value = s ? String(s.id) : "";
  document.getElementById("site_name").value = s ? s.name : "";
  document.getElementById("site_url").value = s ? s.url : "";
  document.getElementById("site_expected_status").value = s ? s.expected_status : 200;
  document.getElementById("site_timeout_sec").value = s ? s.timeout_sec : 10;
  document.getElementById("site_interval_sec").value = s ? s.check_interval_sec : 60;
  document.getElementById("site_ssl_warn_days").value = s ? s.ssl_warn_days : 14;
  document.getElementById("site_verify_ssl").checked = s ? !!s.verify_ssl : true;
  document.getElementById("site_enabled").checked = s ? !!s.enabled : true;
  document.getElementById("deleteSiteBtn").classList.toggle("hidden", !s);
  openDialog("siteModal");
}

async function checkSiteNow(siteId) {
  try {
    await api(`/api/sites/${siteId}/check`, { method: "POST" });
    toast("Проверка выполнена", "ok");
    await loadSites();
  } catch (err) {
    toast(`Ошибка проверки: ${err.message}`, "error");
  }
}

async function openSiteHistory(siteId, hours = null) {
  if (!siteId) return;
  if (hours !== null) state.activeSiteHistoryHours = hours;
  state.activeSiteHistoryId = Number(siteId);
  document.querySelectorAll("#shRangeGroup button").forEach((btn) => {
    btn.classList.toggle("active", Number(btn.dataset.hours) === state.activeSiteHistoryHours);
  });
  const bodyEl = document.getElementById("shBody");
  if (bodyEl) bodyEl.innerHTML = '<div class="empty-cell">Загрузка истории…</div>';
  openDialog("siteHistoryModal");

  try {
    const [data, an] = await Promise.all([
      api(`/api/sites/${siteId}/history?hours=${state.activeSiteHistoryHours}`),
      api(`/api/sites/${siteId}/analytics?days=7`),
    ]);
    const s = data.site || {};
    document.getElementById("shTitle").textContent = s.name || "Сайт";
    document.getElementById("shMeta").innerHTML = `
      <span class="meta-chip">${esc(s.url || "")}</span>
      ${data.uptime_pct !== null ? `<span class="meta-chip">Uptime: <strong>${data.uptime_pct}%</strong> (${data.checks} пров.)</span>` : ""}
    `;
    const chart = buildLineChartSvg(data.points || [], " ms", "#60a5fa", false);
    const trackerOrigin = ((state.settings && state.settings.tracker_base_url) || "https://stats.it-kre.site").replace(/\/+$/, "");
    const snippet = `<script defer src="${trackerOrigin}/t.js" data-site="${s.id}"></script>`;
    const pagesHtml = (an.top_pages || []).length
      ? an.top_pages.map((p) => `<div class="dc-kv"><span class="dc-kv-k mono">${esc(p.path)}</span><span class="dc-kv-v mono">${p.count}</span></div>`).join("")
      : '<div class="muted" style="font-size:12.5px">Пока нет данных — вставьте скрипт ниже на сайт</div>';
    const refsHtml = (an.top_referrers || []).length
      ? an.top_referrers.map((r) => `<div class="dc-kv"><span class="dc-kv-k mono">${esc(r.referrer)}</span><span class="dc-kv-v mono">${r.count}</span></div>`).join("")
      : '<div class="muted" style="font-size:12.5px">Прямые заходы / пока нет данных</div>';
    const dev = an.devices || { desktop: 0, mobile: 0 };
    const devSum = Math.max(1, (dev.desktop || 0) + (dev.mobile || 0));
    const deskPct = Math.round(((dev.desktop || 0) / devSum) * 100);
    const mobPct = (dev.desktop || 0) + (dev.mobile || 0) ? 100 - deskPct : 0;

    const daily = an.daily_series || [];
    const maxDay = Math.max(1, ...daily.map((d) => d.views || 0));
    const dailyBars = daily.map((d) => {
      const hV = Math.round(((d.views || 0) / maxDay) * 100);
      const hU = Math.round(((d.visitors || 0) / maxDay) * 100);
      const lbl = (d.day || "").slice(5);
      return `<div class="sa-bar-col" title="${esc(d.day)}: просмотры ${d.views}, уник. ${d.visitors}">
        <div class="sa-bar-wrap">
          <div class="sa-bar sa-bar-views" style="height:${Math.max(d.views ? 6 : 0, hV)}%"></div>
          <div class="sa-bar sa-bar-uniq" style="height:${Math.max(d.visitors ? 6 : 0, hU)}%"></div>
        </div>
        <span class="sa-bar-lbl">${esc(lbl)}</span>
      </div>`;
    }).join("");

    const hourly = an.hourly_today || [];
    const maxHr = Math.max(1, ...hourly.map((h) => h.views || 0));
    const hourlyBars = hourly.map((h) => {
      const ht = Math.round(((h.views || 0) / maxHr) * 100);
      return `<div class="sa-bar-col sa-bar-col-sm" title="${esc(h.hour)}:00 — ${h.views} просмотров">
        <div class="sa-bar-wrap sa-bar-wrap-sm">
          <div class="sa-bar sa-bar-uniq" style="height:${Math.max(h.views ? 8 : 0, ht)}%"></div>
        </div>
        <span class="sa-bar-lbl">${Number(h.hour) % 3 === 0 ? esc(h.hour) : ""}</span>
      </div>`;
    }).join("");

    bodyEl.innerHTML = `
      <div class="hd-kpi-grid">
        <div class="hd-kpi">
          <span class="hd-kpi-label">Онлайн (5 мин)</span>
          <strong class="hd-kpi-val">${an.online_5m ?? 0}</strong>
          <span class="hd-kpi-sub">активных</span>
        </div>
        <div class="hd-kpi">
          <span class="hd-kpi-label">Сегодня</span>
          <strong class="hd-kpi-val">${an.visitors_today ?? 0}</strong>
          <span class="hd-kpi-sub">просмотров: ${an.views_today ?? 0}</span>
        </div>
        <div class="hd-kpi">
          <span class="hd-kpi-label">За 7 дней</span>
          <strong class="hd-kpi-val">${an.visitors_total ?? 0}</strong>
          <span class="hd-kpi-sub">просмотров: ${an.views_total ?? 0}</span>
        </div>
        <div class="hd-kpi">
          <span class="hd-kpi-label">Устройства</span>
          <strong class="hd-kpi-val" style="font-size:18px">ПК ${deskPct}% / Моб ${mobPct}%</strong>
          <span class="hd-kpi-sub">${dev.desktop ?? 0} / ${dev.mobile ?? 0} просмотров</span>
        </div>
      </div>

      <div class="hd-charts-grid">
        <div class="hd-chart-card">
          <div class="hd-chart-head"><span>Посещения по дням (7д)</span><span class="muted" style="font-size:11px">синий — просмотры · зелёный — уник.</span></div>
          <div class="sa-bars">${dailyBars}</div>
        </div>
        <div class="hd-chart-card">
          <div class="hd-chart-head"><span>Активность по часам (сегодня)</span></div>
          <div class="sa-bars">${hourlyBars}</div>
        </div>
      </div>

      <div class="hd-chart-card" style="margin-top:12px">
        <div class="hd-chart-head"><span>Время отклика (ms)</span></div>
        ${chart}
      </div>

      <div class="hd-charts-grid" style="margin-top:12px">
        <div class="card" style="padding:12px 14px">
          <div class="card-title" style="font-size:13px;margin-bottom:8px">Популярные страницы (7д)</div>
          ${pagesHtml}
        </div>
        <div class="card" style="padding:12px 14px">
          <div class="card-title" style="font-size:13px;margin-bottom:8px">Источники переходов (7д)</div>
          ${refsHtml}
        </div>
      </div>

      <div class="card" style="padding:12px 14px;margin-top:12px">
        <div class="card-title" style="font-size:13px;margin-bottom:6px">Код счётчика посещаемости (вставьте перед &lt;/head&gt;)</div>
        <code class="site-snippet" id="siteSnippetCode">${esc(snippet)}</code>
      </div>
    `;
  } catch (err) {
    if (bodyEl) bodyEl.innerHTML = `<div class="empty-cell">Ошибка: ${esc(err.message)}</div>`;
  }
}

function setupSiteControls() {
  document.getElementById("addSiteBtn")?.addEventListener("click", () => openSiteModal(null));
  document.getElementById("siteSearch")?.addEventListener("input", () => renderSitesTable());
  document.getElementById("sitesCheckAllBtn")?.addEventListener("click", async () => {
    try {
      await api("/api/sites/check-all", { method: "POST" });
      toast("Все сайты проверены", "ok");
      await loadSites();
    } catch (err) {
      toast(`Ошибка: ${err.message}`, "error");
    }
  });
  document.getElementById("siteForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = document.getElementById("site_id").value;
    const payload = {
      name: document.getElementById("site_name").value.trim(),
      url: document.getElementById("site_url").value.trim(),
      expected_status: Number(document.getElementById("site_expected_status").value || 200),
      timeout_sec: Number(document.getElementById("site_timeout_sec").value || 10),
      check_interval_sec: Number(document.getElementById("site_interval_sec").value || 60),
      ssl_warn_days: Number(document.getElementById("site_ssl_warn_days").value || 14),
      verify_ssl: document.getElementById("site_verify_ssl").checked,
      enabled: document.getElementById("site_enabled").checked,
    };
    try {
      if (id) {
        await api(`/api/sites/${id}`, { method: "PUT", body: JSON.stringify(payload) });
        toast("Сайт обновлён", "ok");
      } else {
        await api("/api/sites", { method: "POST", body: JSON.stringify(payload) });
        toast("Сайт добавлен и проверен", "ok");
      }
      closeDialog("siteModal");
      await loadSites();
    } catch (err) {
      toast(`Ошибка сохранения: ${err.message}`, "error");
    }
  });
  document.getElementById("deleteSiteBtn")?.addEventListener("click", async () => {
    const id = document.getElementById("site_id").value;
    if (!id || !confirm("Удалить сайт из мониторинга?")) return;
    try {
      await api(`/api/sites/${id}`, { method: "DELETE" });
      closeDialog("siteModal");
      toast("Сайт удалён", "ok");
      await loadSites();
    } catch (err) {
      toast(`Ошибка удаления: ${err.message}`, "error");
    }
  });
  document.querySelectorAll("#shRangeGroup button").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (state.activeSiteHistoryId) {
        openSiteHistory(state.activeSiteHistoryId, Number(btn.dataset.hours));
      }
    });
  });
}

// ---------- Init ----------

document.addEventListener("DOMContentLoaded", async () => {
  setupNavigation();
  setupForms();
  setupYuccaControls();
  setupDockerControls();
  setupSiteControls();

  document.querySelectorAll("#hdRangeGroup button").forEach((btn) => {
    btn.addEventListener("click", () => {
      if (state.activeHostDetail) {
        openHostDetail(state.activeHostDetail, Number(btn.dataset.hours));
      }
    });
  });

  document.querySelectorAll("#hostViewToggle .view-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.hostView = btn.dataset.view === "table" ? "table" : "cards";
      localStorage.setItem("hostView", state.hostView);
      withViewTransition(() => {
        if (state.dashboard) renderHostsTable(state.dashboard.hosts || []);
      });
    });
  });

  document.getElementById("themeToggleBtn").addEventListener("click", toggleThemeQuick);
  document.getElementById("refreshBtn").addEventListener("click", () => loadDashboard(true));
  document.getElementById("refreshHistoryBtn").addEventListener("click", () => loadHistory());
  document.getElementById("globalMuteBtn").addEventListener("click", () => openMuteModal("all"));
  document.getElementById("hostSearch").addEventListener("input", () => {
    if (state.dashboard) renderHostsTable(state.dashboard.hosts || []);
  });

  await loadSettings();
  await loadDashboard();
  setInterval(() => {
    loadDashboard(false);
    const activeTab = document.querySelector(".tab-panel.active")?.id;
    if (activeTab === "tab-containers") {
      loadDockerContainers(false);
    } else if (activeTab === "tab-sites") {
      loadSites();
    }
  }, 30000);
});
