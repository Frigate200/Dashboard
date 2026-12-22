const state = {
  dashboard: null,
  settings: null,
  overrides: [],
  customRules: [],
};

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
  document.documentElement.setAttribute("data-theme", theme === "light" ? "light" : "dark");
}

// ---------- Navigation ----------

function setupNavigation() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tab = btn.dataset.tab;
      document.querySelectorAll(".nav-tab").forEach((b) => b.classList.toggle("active", b === btn));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tab}`));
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
      document.getElementById(el.dataset.close).classList.add("hidden");
    });
  });
}

// ---------- Dashboard ----------

async function loadDashboard(forceRefresh = false) {
  try {
    const data = await api(`/api/dashboard${forceRefresh ? "?refresh=true" : ""}`);
    state.dashboard = data;
    renderDashboard(data);
  } catch (err) {
    toast(`Ошибка загрузки дашборда: ${err.message}`, "error");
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
      <span>${v.toFixed(1)}%</span>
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
          <button class="btn btn-secondary btn-sm" onclick="removeMute(${m.id})">Снять mute</button>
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

  renderHostsTable(hosts);
  renderTriggersTable(data.triggers || []);
}

function renderHostsTable(hosts) {
  const query = (document.getElementById("hostSearch").value || "").trim().toLowerCase();
  const filtered = query
    ? hosts.filter((h) =>
        (h.name || "").toLowerCase().includes(query) ||
        (h.ip || "").toLowerCase().includes(query)
      )
    : hosts;

  const tbody = document.getElementById("hostsTableBody");
  if (!filtered.length) {
    tbody.innerHTML = `<tr><td colspan="7" class="empty-cell">Хосты не найдены</td></tr>`;
    return;
  }

  const s = state.settings || {};
  tbody.innerHTML = filtered
    .map((h) => {
      const ov = h.override || {};
      const statusBadge =
        h.availability_status === "up"
          ? `<span class="badge ok">UP</span>`
          : h.availability_status === "down"
          ? `<span class="badge down">DOWN</span>`
          : `<span class="badge">UNKNOWN</span>`;
      const extraBadges = [
        h.has_override ? `<span class="badge info">Override</span>` : "",
        h.muted ? `<span class="badge warn">Muted</span>` : "",
      ].join(" ");

      return `<tr>
        <td>${statusBadge}</td>
        <td><strong>${esc(h.name)}</strong> ${extraBadges}</td>
        <td><code>${esc(h.ip || "—")}</code></td>
        <td>${meterHtml(h.cpu_pct, ov.cpu_warn ?? s.cpu_warn ?? 80, ov.cpu_crit ?? s.cpu_crit ?? 95)}</td>
        <td>${meterHtml(h.ram_pct, ov.ram_warn ?? s.ram_warn ?? 85, ov.ram_crit ?? s.ram_crit ?? 95)}</td>
        <td>${meterHtml(h.max_disk_pct, ov.disk_warn ?? s.disk_warn ?? 85, ov.disk_crit ?? s.disk_crit ?? 95)}</td>
        <td>
          <button class="btn btn-secondary btn-sm" onclick="openOverrideModal('${esc(h.hostid)}', '${esc(h.name)}')">Пороги</button>
          <button class="btn btn-secondary btn-sm" onclick="openMuteModal('host', '${esc(h.hostid)}', '${esc(h.name)}')">Mute</button>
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
        <td>${esc(t.host_name)}</td>
        <td>${esc(t.description)}</td>
        <td>${fmtUnix(t.lastchange)}</td>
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
              <button type="button" class="btn btn-secondary btn-sm" onclick="fillChat('${esc(c.chat_id)}', '${esc(c.thread_id || "")}')">Подставить</button>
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
      document.getElementById("overrideModal").classList.add("hidden");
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
      document.getElementById("overrideModal").classList.add("hidden");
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
      document.getElementById("customRuleModal").classList.add("hidden");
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
      document.getElementById("customRuleModal").classList.add("hidden");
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
      document.getElementById("muteModal").classList.add("hidden");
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
    document.getElementById("overrideModal").classList.remove("hidden");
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
  document.getElementById("muteModal").classList.remove("hidden");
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
          <td>
            <button class="btn btn-secondary btn-sm" onclick="openOverrideModal('${esc(o.hostid)}', '${esc(o.host_name || o.hostid)}')">Изменить</button>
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
          <td>
            <button class="btn btn-secondary btn-sm" onclick="openCustomRuleModal(${r.id})">Изменить</button>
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
  document.getElementById("customRuleModal").classList.remove("hidden");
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

// ---------- Init ----------

document.addEventListener("DOMContentLoaded", async () => {
  setupNavigation();
  setupForms();

  document.getElementById("refreshBtn").addEventListener("click", () => loadDashboard(true));
  document.getElementById("refreshHistoryBtn").addEventListener("click", () => loadHistory());
  document.getElementById("globalMuteBtn").addEventListener("click", () => openMuteModal("all"));
  document.getElementById("hostSearch").addEventListener("input", () => {
    if (state.dashboard) renderHostsTable(state.dashboard.hosts || []);
  });

  await loadSettings();
  await loadDashboard();
  setInterval(() => loadDashboard(false), 30000);
});
