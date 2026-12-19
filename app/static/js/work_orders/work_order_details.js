(function () {
  "use strict";

  let coreChargeDefaultEnabled = true;
  let currentSalesTaxRate = 0;
  let currentCustomerTaxable = false;
  let currentPricing = null;
  // null = no manual override (supply is computed from labor * pct).
  // number = user-typed dollar value that takes precedence over the computed value.
  let shopSupplyManualOverride = null;
  // Скидка на весь WO, как её ввёл пользователь: тип ("amount" — доллары,
  // "percent" — процент) и значение. 0 = скидки нет.
  let discountType = "amount";
  let discountValue = 0;
  const APP_TIMEZONE = document.body?.dataset?.appTimezone || "UTC";

  function $(id) { return document.getElementById(id); }

  function readJsonScript(id, fallback) {
    const el = $(id);
    if (!el) return fallback;
    try { return JSON.parse(el.textContent || "null") ?? fallback; }
    catch { return fallback; }
  }

  function toNum(v) {
    if (v === null || v === undefined) return null;
    const s = String(v).trim();
    if (!s) return null;
    const n = Number(s);
    return Number.isFinite(n) ? n : null;
  }

  function parseMoneyText(v) {
    if (v === null || v === undefined) return 0;
    const s = String(v).replace(/[^0-9.-]/g, "").trim();
    const n = Number(s);
    return Number.isFinite(n) ? n : 0;
  }

  function money(n) { return Number.isFinite(n) ? n.toFixed(2) : ""; }
  function round2(n) { return Math.round(n * 100) / 100; }
  function escapeText(s) {
    return String(s)
      .replaceAll("&", "&")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  function toast(msg, type) {
    if (!type) {
      var m = String(msg || '');
      if (/success|saved\.|added\.|unpaid\./i.test(m)) type = 'success';
      else if (/error|fail|network/i.test(m)) type = 'error';
      else if (/please|required|cannot|invalid/i.test(m)) type = 'warning';
      else type = 'info';
    }
    appAlert(msg, type);
  }

  // Неблокирующий тост о предупреждении vPIC (расшифровка получена, но VIN
  // возможно содержит опечатку — NHTSA может предложить исправленный).
  function vinWarningToast(warning, suggestedVin) {
    if (typeof Swal === "undefined") return;
    var noAnim = { popup: "", backdrop: "" };
    Swal.fire({
      toast: true,
      position: "bottom-end",
      icon: "warning",
      title: "VIN decoded with a warning",
      text: suggestedVin ? "NHTSA suggested VIN: " + suggestedVin : String(warning || ""),
      showConfirmButton: false,
      timer: 6000,
      timerProgressBar: true,
      showClass: noAnim,
      hideClass: noAnim,
    });
  }

  function formatDateLabel(value) {
    if (!value) return "-";
    const raw = String(value).trim();
    const dateOnly = raw.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    if (dateOnly) {
      return `${dateOnly[2]}/${dateOnly[3]}/${dateOnly[1]}`;
    }
    const dt = new Date(raw);
    if (Number.isNaN(dt.getTime())) return "-";
    return new Intl.DateTimeFormat("en-US", {
      timeZone: APP_TIMEZONE,
      month: "2-digit",
      day: "2-digit",
      year: "numeric",
    }).format(dt);
  }

  // ---------------- pricing ----------------
  function matchRule(cost, rules) {
    if (!Number.isFinite(cost) || !Array.isArray(rules)) return null;
    // Шкалы задаются в центах (… – 5.00, 5.01 – …), а average cost хранится
    // точнее: 5.004 лежит между ступенями. Если точное значение не попало ни
    // в одну ступень, берём ступень по cost, округлённому до цента — иначе
    // цена осталась бы пустой. Сервер делает так же (match_pricing_rule), и
    // округление то же, что у серверного round2 — round(cost + 1e-12, 2):
    // половина цента — вверх (1.005 → 1.01).
    const candidates = [cost, Number((cost + 1e-12).toFixed(2))];
    for (const c of candidates) {
      for (const r of rules) {
        const from = toNum(r.from);
        const to = (r.to === null || r.to === undefined) ? null : toNum(r.to);
        const vp = toNum(r.value_percent);
        if (from === null || vp === null) continue;
        if (c < from) continue;
        if (to === null) return { value_percent: vp };
        if (c <= to) return { value_percent: vp };
      }
    }
    return null;
  }

  // Фиксированная Selling price запчасти: галочка + цена > 0 (галочка с
  // пустой ценой — «не заполнено», а не «$0»). То же определение на сервере
  // (fixed_selling_price) и в сервис-темплейтах.
  function hasFixedSellingPrice(part) {
    if (!part || !part.has_selling_price) return false;
    const price = toNum(part.selling_price);
    return Number.isFinite(price) && price > 0;
  }

  function calcPriceFromRule(cost, mode, valuePercent) {
    if (!Number.isFinite(cost) || cost <= 0) return null;
    if (!Number.isFinite(valuePercent)) return null;
    const vp = valuePercent / 100;

    if (mode === "markup") return round2(cost * (1 + vp));

    const denom = 1 - vp; // margin
    if (denom <= 0) return round2(cost);
    return round2(cost / denom);
  }

  function normalizeAssignedMechanics(raw) {
    if (!Array.isArray(raw)) return [];

    const out = [];
    const seen = new Set();
    raw.forEach((item) => {
      if (!item || typeof item !== "object") return;
      const userId = String(item.user_id || item.id || "").trim();
      if (!userId || seen.has(userId)) return;
      const percent = toNum(item.percent);
      out.push({
        user_id: userId,
        name: String(item.name || "").trim(),
        role: String(item.role || "").trim(),
        percent: Number.isFinite(percent) ? round2(percent) : 0,
      });
      seen.add(userId);
    });

    if (out.length === 1 && (!Number.isFinite(out[0].percent) || out[0].percent <= 0)) {
      out[0].percent = 100;
    }

    return out;
  }

  function getLaborAssignments(blockEl) {
    const input = blockEl?.querySelector(".labor-assignments-json");
    if (!input) return [];
    try {
      return normalizeAssignedMechanics(JSON.parse(input.value || "[]"));
    } catch {
      return [];
    }
  }

  // Сводка времени по строкам (wo_time_logs) — заполняется в applyTrackedTime.
  let woTimeSummaryMap = {};
  // Право на правку фактических часов (work_orders.edit_time_logs) —
  // проставляется в init из woPermissionsData.
  let canEditTimeLogs = false;

  function fmtTrackedShort(seconds) {
    const s = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(s / 3600);
    const m = Math.round((s % 3600) / 60);
    return h > 0 ? `${h}h ${m}m` : `${m}m`;
  }

  function updateLaborAssignSummary(blockEl) {
    const summaryEl = blockEl?.querySelector(".laborAssignSummary");
    if (!summaryEl) return;

    const escText = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
    ));
    const assignBtn = blockEl.querySelector(".laborAssignBtn");
    const laborId = String(blockEl.dataset.laborId || "");
    const bucket = laborId ? woTimeSummaryMap[laborId] : null;
    const runningUsers = (bucket && bucket.running_users) || [];

    // Есть фактическое время — механики и их доли определяются временем
    // (один — 100%, несколько — пропорционально), ручной Assign не нужен.
    if (bucket && (bucket.total_seconds > 0 || runningUsers.length)) {
      const users = bucket.users || {};
      const totalSeconds = Object.keys(users)
        .reduce((sum, uid) => sum + (Number(users[uid].seconds) || 0), 0);
      const perUser = Object.keys(users)
        .sort((a, b) => (users[b].seconds || 0) - (users[a].seconds || 0))
        .map((uid) => {
          const u = users[uid];
          const pct = totalSeconds > 0 ? Math.round(((u.seconds || 0) * 100) / totalSeconds) : 0;
          return `${escText(u.user_name || "—")} ${fmtTrackedShort(u.seconds)} (${pct}%)`;
        })
        .join(", ");
      const runningNames = runningUsers.map((u) => u.user_name || "—").join(", ");
      const editHoursBtn = (canEditTimeLogs && (bucket.completed_seconds > 0 || runningUsers.length))
        ? ` <button type="button" class="btn btn-link btn-sm p-0 align-baseline laborTimeEditBtn" title="Edit mechanic hours"><i class="bi bi-pencil-square"></i></button>`
        : "";
      summaryEl.innerHTML =
        `Mechanics: <strong>${fmtTrackedShort(bucket.total_seconds)}</strong>` +
        (perUser ? ` — ${perUser}` : "") +
        (runningNames ? ` <span class="text-danger">&#9679; ${escText(runningNames)} working</span>` : "") +
        editHoursBtn;
      if (assignBtn) assignBtn.style.display = "none";
      return;
    }

    // Времени нет — ручное назначение через модалку Assign.
    if (assignBtn) assignBtn.style.display = "";
    const assignments = getLaborAssignments(blockEl);
    if (!assignments.length) {
      summaryEl.textContent = "Mechanics: —";
      return;
    }

    const names = assignments
      .map((a) => {
        const name = String(a.name || "").trim() || "Mechanic";
        const pct = Number.isFinite(toNum(a.percent)) ? `${round2(toNum(a.percent))}%` : "0%";
        return `${name} (${pct})`;
      })
      .join(", ");
    summaryEl.textContent = `Mechanics: ${names}`;
  }

  function setLaborAssignments(blockEl, assignments) {
    const input = blockEl?.querySelector(".labor-assignments-json");
    if (!input) return;
    const normalized = normalizeAssignedMechanics(assignments);
    input.value = JSON.stringify(normalized);
    updateLaborAssignSummary(blockEl);
  }

  // ---------------- labor ----------------
  function getHourlyRate(rates, code) {
    if (!Array.isArray(rates) || !code) return null;
    const found = rates.find(x => String(x.code) === String(code));
    if (!found) return null;
    return toNum(found.hourly_rate);
  }

  function getCustomerDefaultLaborRate(customers, customerId) {
    if (!Array.isArray(customers) || !customerId) return "";
    const found = customers.find(x => String(x.id || "") === String(customerId));
    if (!found) return "";
    return String(found.default_labor_rate || "").trim();
  }

  function getCustomerTaxable(customers, customerId) {
    if (!Array.isArray(customers) || !customerId) return false;
    const found = customers.find(x => String(x.id || "") === String(customerId));
    if (!found) return false;
    return !!found.taxable;
  }

  function findCustomerById(customers, customerId) {
    if (!Array.isArray(customers) || !customerId) return null;
    return customers.find(x => String(x.id || "") === String(customerId)) || null;
  }

  function renderCustomerInfoBlock(customers, customerId) {
    const block = document.getElementById("customerInfoBlock");
    if (!block) return;
    const customer = findCustomerById(customers, customerId);
    if (!customer) {
      block.style.display = "none";
      return;
    }
    const setText = (id, value) => {
      const el = document.getElementById(id);
      if (!el) return;
      const text = String(value || "").trim();
      el.textContent = text || "-";
    };
    setText("customerInfoCompany", customer.company_name);
    setText("customerInfoName", customer.contact_name);
    setText("customerInfoAddress", customer.address);

    const phoneEl = document.getElementById("customerInfoPhone");
    if (phoneEl) {
      const phone = String(customer.phone || "").trim();
      if (phone) {
        phoneEl.innerHTML = "";
        const a = document.createElement("a");
        a.href = "tel:" + phone.replace(/[^\d+]/g, "");
        a.textContent = phone;
        phoneEl.appendChild(a);
      } else {
        phoneEl.textContent = "-";
      }
    }
    const emailEl = document.getElementById("customerInfoEmail");
    if (emailEl) {
      const email = String(customer.email || "").trim();
      if (email) {
        emailEl.innerHTML = "";
        const a = document.createElement("a");
        a.href = "mailto:" + email;
        a.textContent = email;
        emailEl.appendChild(a);
      } else {
        emailEl.textContent = "-";
      }
    }
    const linkEl = document.getElementById("customerInfoOpenLink");
    if (linkEl) {
      linkEl.href = "/customers/" + encodeURIComponent(String(customer.id));
    }
    block.style.display = "";
  }

  function normalizeRateKey(v) {
    const key = String(v || "")
      .trim()
      .toLowerCase()
      .replace(/[_\-\s]+/g, "");
    if (key === "standart") return "standard";
    return key;
  }

  function selectRateIfExists(selectEl, rateCode) {
    if (!selectEl || !rateCode) return false;
    const targetKey = normalizeRateKey(rateCode);
    const options = Array.from(selectEl.options || []);

    for (const opt of options) {
      if (!String(opt.value || "").trim()) continue;

      const optionCodeKey = normalizeRateKey(opt.value);
      const optionName = String(opt.textContent || "").split("(")[0].trim();
      const optionNameKey = normalizeRateKey(optionName);

      if (optionCodeKey === targetKey || optionNameKey === targetKey) {
        selectEl.value = String(opt.value);
        return true;
      }
    }

    return false;
  }

  function applyDefaultLaborRateToAll(blocksContainer, rateCode, onlyIfEmpty) {
    if (!blocksContainer || !rateCode) return;
    const selects = Array.from(blocksContainer.querySelectorAll(".wo-labor .labor-rate"));
    selects.forEach((sel) => {
      const current = String(sel.value || "").trim();
      if (onlyIfEmpty && current) return;
      selectRateIfExists(sel, rateCode);
    });
  }

  function applyDefaultLaborRateToBlock(blockEl, rateCode, onlyIfEmpty) {
    if (!blockEl || !rateCode) return;
    const sel = blockEl.querySelector(".labor-rate");
    if (!sel) return;
    const current = String(sel.value || "").trim();
    if (onlyIfEmpty && current) return;
    selectRateIfExists(sel, rateCode);
  }

  function calcLaborTotal(blockEl, laborRates) {
    const hours = toNum(blockEl.querySelector(".labor-hours")?.value);
    const code = String(blockEl.querySelector(".labor-rate")?.value || "").trim();
    if (hours === null || !code) return null;

    const hr = getHourlyRate(laborRates, code);
    if (hr === null) return null;

    return round2(hours * hr);
  }

  function setLaborTotalInput(blockEl, value) {
    const input = blockEl.querySelector(".labor-total-input");
    if (!input) return;
    const active = document.activeElement;
    const isEditing = active && active.classList?.contains("labor-total-input") && blockEl.contains(active);
    if (isEditing) return;
    input.value = Number.isFinite(value) ? money(value) : "";
  }

  function getLaborRateValue(blockEl, laborRates) {
    const code = String(blockEl.querySelector(".labor-rate")?.value || "").trim();
    if (!code) return null;
    return getHourlyRate(laborRates, code);
  }

  function syncLaborTotalFromHours(blockEl, laborRates) {
    const total = calcLaborTotal(blockEl, laborRates);
    setLaborTotalInput(blockEl, total);
  }

  function syncHoursFromLaborTotal(blockEl, laborRates) {
    const input = blockEl.querySelector(".labor-total-input");
    const hoursInput = blockEl.querySelector(".labor-hours");
    if (!input || !hoursInput) return;

    const total = toNum(input.value);
    const rate = getLaborRateValue(blockEl, laborRates);

    if (total === null || rate === null || rate <= 0) {
      if (total === null) {
        hoursInput.value = "";
      }
      return;
    }

    const hours = round2(total / rate);
    hoursInput.value = Number.isFinite(hours) ? String(hours) : "";
  }

  // ---------------- parts rows ----------------
  function makePartsRow(laborIndex, rowIndex) {
    const tr = document.createElement("tr");
    tr.className = "parts-row";
    tr.dataset.index = String(rowIndex);

    tr.innerHTML = `
      <td class="p-1 align-middle">
        <div class="p-1">
        <input class="form-control form-control-sm part-number" name="labors[${laborIndex}][parts][${rowIndex}][part_number]" maxlength="64" autocomplete="off" style="width: 92%;">
        <input type="hidden" class="part-id" name="labors[${laborIndex}][parts][${rowIndex}][part_id]" value="">
        <input type="hidden" class="part-one-time" name="labors[${laborIndex}][parts][${rowIndex}][one_time_part]" value="0">
        <input type="hidden" class="part-core-charge" name="labors[${laborIndex}][parts][${rowIndex}][core_charge]" value="0">
        <input type="hidden" class="part-misc-charge" name="labors[${laborIndex}][parts][${rowIndex}][misc_charge]" value="0">
        <input type="hidden" class="part-misc-charge-description" name="labors[${laborIndex}][parts][${rowIndex}][misc_charge_description]" value="">
        </div>
      </td>
      <td class="p-1 align-middle"><div class="p-1"><input class="form-control form-control-sm part-description" name="labors[${laborIndex}][parts][${rowIndex}][description]" maxlength="200" autocomplete="off" style="width: 96%;"></div></td>
      <td class="p-1 align-middle">
        <div class="p-1">
          <input class="form-control form-control-sm part-qty" name="labors[${laborIndex}][parts][${rowIndex}][qty]" inputmode="numeric" style="width: 86%;">
          <input type="hidden" class="part-unit" name="labors[${laborIndex}][parts][${rowIndex}][unit]" value="">
          <div class="small text-muted mt-1 part-unit-label" hidden></div>
        </div>
      </td>
      <td class="p-1 align-middle">
        <div class="p-1">
          <input class="form-control form-control-sm part-cost" name="labors[${laborIndex}][parts][${rowIndex}][cost]" inputmode="decimal" readonly tabindex="-1" style="width: 88%;">
          <div class="small text-muted mt-1 part-charges-meta"></div>
        </div>
      </td>
      <td class="p-1 align-middle"><div class="p-1"><input class="form-control form-control-sm part-price" name="labors[${laborIndex}][parts][${rowIndex}][price]" value="" inputmode="decimal" style="width: 88%;"></div></td>
      <td class="part-line-total p-1 align-middle">
        <div class="d-flex align-items-center gap-2 p-1">
          <div class="part-line-total-value"><span class="text-muted">—</span></div>
          <div class="form-check form-switch part-core-toggle-wrapper" style="display: none; margin: 0;">
            <input class="form-check-input part-core-toggle" type="checkbox">
            <label class="form-check-label small text-muted" style="margin-bottom: 0;">Core</label>
          </div>
        </div>
      </td>
      <td class="text-center p-1 align-middle">
        <div class="p-1">
          <button type="button" class="btn btn-sm btn-outline-danger delete-part-row" title="Delete this part">×</button>
        </div>
      </td>
    `;
    return tr;
  }

  function rowHasAnyInput(tr) {
    const pn = tr.querySelector(".part-number")?.value || "";
    const ds = tr.querySelector(".part-description")?.value || "";
    const q = tr.querySelector(".part-qty")?.value || "";
    const c = tr.querySelector(".part-cost")?.value || "";
    const p = tr.querySelector(".part-price")?.value || "";
    const core = toNum(tr.querySelector(".part-core-charge")?.value);
    const misc = toNum(tr.querySelector(".part-misc-charge")?.value);
    const miscDesc = tr.querySelector(".part-misc-charge-description")?.value || "";
    const hasCharges = (Number.isFinite(core) && core > 0) || (Number.isFinite(misc) && misc > 0);
    return !!(String(pn).trim() || String(ds).trim() || String(q).trim() || String(c).trim() || String(p).trim() || hasCharges || String(miscDesc).trim());
  }

  function editorHasUserContent(blocksContainer) {
    if (!blocksContainer) return false;
    const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
    for (const blockEl of blocks) {
      const desc = blockEl.querySelector(".labor-description")?.value || "";
      const hours = blockEl.querySelector(".labor-hours")?.value || "";
      if (String(desc).trim() || String(hours).trim()) return true;
      const rows = Array.from(blockEl.querySelectorAll("tr.parts-row"));
      if (rows.some((tr) => rowHasAnyInput(tr))) return true;
    }
    return false;
  }

  function isOneTimePartRow(tr) {
    const input = tr.querySelector(".part-one-time");
    const raw = String(input?.value || "").trim().toLowerCase();
    return raw === "1" || raw === "true" || raw === "yes" || raw === "on";
  }

  function setOneTimePartRow(tr, enabled) {
    const input = tr.querySelector(".part-one-time");
    if (!input) return;
    input.value = enabled ? "1" : "0";
  }

  // Единица измерения строки — ключ каталога (each/gallon/quart…) в скрытом
  // поле; подпись у количества показываем только для не-штучных единиц,
  // each — просто число. Ручные (one-time) строки — всегда each.
  function setRowUnit(tr, unitKey, unitShort) {
    const key = String(unitKey || "").trim().toLowerCase() || "each";
    const input = tr.querySelector(".part-unit");
    if (input) input.value = key;
    const label = tr.querySelector(".part-unit-label");
    if (label) {
      const text = key === "each" ? "" : String(unitShort || key).trim();
      label.textContent = text;
      label.hidden = !text;
    }
  }

  function updatePartCostEditableState(tr) {
    const cost = tr.querySelector(".part-cost");
    if (!cost) return;
    const editable = isOneTimePartRow(tr);
    cost.readOnly = !editable;
    if (editable) {
      cost.removeAttribute("tabindex");
    } else {
      cost.setAttribute("tabindex", "-1");
    }
  }

  function getRowMiscItems(tr) {
    const raw = String(tr.querySelector(".part-misc-charge-description")?.value || "").trim();
    if (!raw) return [];

    try {
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      return parsed
        .map((x) => ({
          description: String(x?.description || "").trim(),
          quantity: Number(x?.quantity || 1),
          price: toNum(x?.price),
          manual: x?.manual === true,
        }))
        .filter((x) => x.description);
    } catch {
      return raw
        .split("|")
        .map((x) => ({ description: String(x || "").trim(), quantity: 1, price: null, manual: false }))
        .filter((x) => x.description);
    }
  }

  function isCoreChargeEnabled(tr) {
    const toggle = tr.querySelector(".part-core-toggle");
    if (!toggle) return true;
    return !!toggle.checked;
  }

  function getRowCharges(tr) {
    const coreRaw = toNum(tr.querySelector(".part-core-charge")?.value);
    const miscRaw = toNum(tr.querySelector(".part-misc-charge")?.value);

    const coreCharge = (isCoreChargeEnabled(tr) && Number.isFinite(coreRaw) && coreRaw > 0)
      ? round2(coreRaw)
      : 0;
    const miscCharge = Number.isFinite(miscRaw) && miscRaw > 0 ? round2(miscRaw) : 0;
    return { coreCharge, miscCharge };
  }

  function setRowChargesMeta(tr) {
    const metaEl = tr.querySelector(".part-charges-meta");
    if (metaEl) metaEl.textContent = "";
  }

  function syncCoreChargeFromToggle(tr) {
    const toggle = tr.querySelector(".part-core-toggle");
    const coreInput = tr.querySelector(".part-core-charge");
    if (!toggle || !coreInput) return;

    const current = toNum(coreInput.value);
    const base = toNum(tr.dataset.coreChargeBase);

    if (toggle.checked) {
      const restored = Number.isFinite(base) ? base : (Number.isFinite(current) ? current : 0);
      coreInput.value = String(restored || 0);
      if (!Number.isFinite(base) && restored > 0) tr.dataset.coreChargeBase = String(restored);
    } else {
      if (Number.isFinite(current) && current > 0) tr.dataset.coreChargeBase = String(current);
      coreInput.value = "0";
    }
  }

  function clearRowCalc(tr) {
    const lineCell = tr.querySelector(".part-line-total");
    if (lineCell) {
      const valueEl = lineCell.querySelector(".part-line-total-value");
      if (valueEl) valueEl.innerHTML = `<span class="text-muted">—</span>`;
      const toggleWrapper = lineCell.querySelector(".part-core-toggle-wrapper");
      if (toggleWrapper) toggleWrapper.style.display = "none";
    }
    setRowChargesMeta(tr);
  }

  function calcRowLineTotal(tr, pricing) {
    const qty = toNum(tr.querySelector(".part-qty")?.value);
    const cost = toNum(tr.querySelector(".part-cost")?.value);
    const priceInput = tr.querySelector(".part-price");
    const lineCell = tr.querySelector(".part-line-total");
    const { coreCharge, miscCharge } = getRowCharges(tr);
    setRowChargesMeta(tr);

    let price = toNum(priceInput?.value);

    if (price === null && Number.isFinite(cost) && cost >= 0 && !tr.dataset.priceAutofilled && !tr.dataset.priceManuallyEdited) {
      if (pricing && Array.isArray(pricing.rules) && pricing.rules.length > 0) {
        const rule = matchRule(cost, pricing.rules);
        if (rule) {
          const autoPrice = calcPriceFromRule(cost, pricing.mode, rule.value_percent);
          if (autoPrice !== null && priceInput) {
            priceInput.value = money(autoPrice);
            tr.dataset.priceAutofilled = "1";
            price = autoPrice;
          }
        }
      }
    }

    if (qty === null || qty <= 0 || price === null || price < 0) {
      clearRowCalc(tr);
      return null;
    }

    const unitTotal = round2(price + coreCharge);
    const lt = round2(unitTotal * qty);
    if (lineCell) {
      const valueEl = lineCell.querySelector(".part-line-total-value");
      if (valueEl) {
        const coreLine = coreCharge > 0 ? round2(coreCharge * qty) : 0;
        const coreMeta = coreLine > 0 ? `<div class="small text-muted">+ $${money(coreLine)} core charge</div>` : "";
        valueEl.innerHTML = `<strong>$${money(lt)}</strong>${coreMeta}`;
      }
      const toggleWrapper = lineCell.querySelector(".part-core-toggle-wrapper");
      const baseCoreCharge = toNum(tr.dataset.coreChargeBase);
      if (toggleWrapper) {
        if (Number.isFinite(baseCoreCharge) && baseCoreCharge > 0) {
          toggleWrapper.style.display = "flex";
        } else {
          toggleWrapper.style.display = "none";
        }
      }
    }
    return lt;
  }

  function ensureTrailingEmptyRow(blockEl) {
    const tbody = blockEl.querySelector(".partsTbody");
    if (!tbody) return;

    const rows = Array.from(tbody.querySelectorAll("tr.parts-row"));
    if (rows.length === 0) {
      tbody.appendChild(makePartsRow(Number(blockEl.dataset.laborIndex), 0));
      return;
    }

    const last = rows[rows.length - 1];
    if (rowHasAnyInput(last)) {
      tbody.appendChild(makePartsRow(Number(blockEl.dataset.laborIndex), rows.length));
    }
  }

  function calcPartsTotal(blockEl, pricing) {
    const tbody = blockEl.querySelector(".partsTbody");
    if (!tbody) {
      return {
        partsTotal: null,
        coreTotal: 0,
        miscTotal: 0,
      };
    }

    let partsBaseTotal = 0;
    let coreTotal = 0;
    let miscTotal = 0;
    const miscBreakdownMap = new Map();
    const rows = Array.from(tbody.querySelectorAll("tr.parts-row"));
    const rowQtyByIndex = new Map();

    for (const tr of rows) {
      if (!rowHasAnyInput(tr)) {
        clearRowCalc(tr);
        continue;
      }
      const qty = toNum(tr.querySelector(".part-qty")?.value);
      calcRowLineTotal(tr, pricing);

      const rowIndex = Number(tr.dataset.index);
      if (Number.isFinite(rowIndex) && Number.isFinite(qty) && qty > 0) {
        rowQtyByIndex.set(rowIndex, round2(qty));
      }

      const rowPrice = toNum(tr.querySelector(".part-price")?.value);
      if (qty !== null && qty > 0 && Number.isFinite(rowPrice) && rowPrice >= 0) {
        partsBaseTotal += round2(rowPrice * qty);
      }

      const { coreCharge, miscCharge } = getRowCharges(tr);
      if (qty !== null && qty > 0) {
        coreTotal += round2(coreCharge * qty);
        miscTotal += round2(miscCharge * qty);
      }
    }

    // Misc charges are edited in a dedicated table and persisted in the first row JSON.
    // Rebuild totals from that JSON so misc remains correct regardless of where part rows move.
    const firstRow = rows[0] || null;
    const firstRowItems = firstRow ? getMiscItemsArray(firstRow) : [];
    if (firstRowItems.length > 0) {
      for (const rawItem of firstRowItems) {
        const unitPrice = toNum(rawItem?.price);
        if (!Number.isFinite(unitPrice) || unitPrice <= 0) continue;

        const description = String(rawItem?.description || "").trim() || "Misc charge";
        const itemQuantity = Number(rawItem?.quantity || 1);
        const isManual = rawItem?.manual === true;
        const partIndex = Number(rawItem?.partIndex);

        let effectiveQty = 0;
        if (isManual) {
          effectiveQty = Number.isFinite(itemQuantity) ? itemQuantity : 0;
        } else if (Number.isFinite(partIndex) && rowQtyByIndex.has(partIndex)) {
          // For auto items linked to part rows, quantity in JSON is already synchronized by qty handlers.
          effectiveQty = Number.isFinite(itemQuantity) ? itemQuantity : 0;
        } else {
          // Legacy/unknown format: use stored quantity if present.
          effectiveQty = Number.isFinite(itemQuantity) ? itemQuantity : 0;
        }

        if (!Number.isFinite(effectiveQty) || effectiveQty <= 0) continue;

        const roundedUnitPrice = round2(unitPrice);
        const key = `${description}__${roundedUnitPrice}`;
        const prev = miscBreakdownMap.get(key) || {
          description,
          unitPrice: roundedUnitPrice,
          count: 0,
          amount: 0,
        };
        prev.count = round2(prev.count + effectiveQty);
        prev.amount = round2(prev.amount + (roundedUnitPrice * effectiveQty));
        miscBreakdownMap.set(key, prev);
      }
    } else {
      // Backward compatibility: older rows may still store misc JSON in each part row.
      for (const tr of rows) {
        const qty = toNum(tr.querySelector(".part-qty")?.value);
        const miscItems = getRowMiscItems(tr);
        for (const item of miscItems) {
          const unitPrice = toNum(item.price);
          if (!Number.isFinite(unitPrice) || unitPrice <= 0) continue;

          const description = String(item.description || "").trim() || "Misc charge";
          const itemQuantity = Number(item.quantity || 1);
          const effectiveQty = item.manual === true
            ? itemQuantity
            : (Number.isFinite(qty) && qty > 0 ? qty : 0);
          if (!Number.isFinite(effectiveQty) || effectiveQty <= 0) continue;

          const roundedUnitPrice = round2(unitPrice);
          const key = `${description}__${roundedUnitPrice}`;
          const prev = miscBreakdownMap.get(key) || {
            description,
            unitPrice: roundedUnitPrice,
            count: 0,
            amount: 0,
          };
          prev.count = round2(prev.count + effectiveQty);
          prev.amount = round2(prev.amount + (roundedUnitPrice * effectiveQty));
          miscBreakdownMap.set(key, prev);
        }
      }
    }

    partsBaseTotal = round2(partsBaseTotal);
    coreTotal = round2(coreTotal);
    
    // Calculate misc total from breakdown (includes both automatic and manual charges)
    let miscTotalFromBreakdown = 0;
    for (const row of miscBreakdownMap.values()) {
      if (Number.isFinite(row.amount)) {
        miscTotalFromBreakdown += row.amount;
      }
    }
    miscTotal = round2(miscTotalFromBreakdown);

    // Calculate taxable portion of misc separately (for sales tax base)
    let miscTaxableTotal = 0;
    for (const rawItem of (firstRow ? getMiscItemsArray(firstRow) : [])) {
      if (rawItem?.taxable === false) continue;
      const unitPrice = toNum(rawItem?.price);
      if (!Number.isFinite(unitPrice) || unitPrice <= 0) continue;
      const itemQty = Number(rawItem?.quantity || 1);
      if (!Number.isFinite(itemQty) || itemQty <= 0) continue;
      miscTaxableTotal += round2(unitPrice * itemQty);
    }
    miscTaxableTotal = round2(miscTaxableTotal);

    return {
      partsTotal: partsBaseTotal > 0 ? partsBaseTotal : null,
      coreTotal,
      miscTotal,
      miscTaxableTotal,
      miscBreakdown: Array.from(miscBreakdownMap.values())
        .map((row) => ({
          description: String(row.description || "").trim() || "Misc charge",
          unitPrice: Number.isFinite(row.unitPrice) ? round2(row.unitPrice) : 0,
          count: Number.isFinite(row.count) ? round2(row.count) : 0,
          amount: Number.isFinite(row.amount) ? round2(row.amount) : 0,
        }))
        .sort((a, b) => {
          const byDescription = a.description.localeCompare(b.description);
          if (byDescription !== 0) return byDescription;
          return a.unitPrice - b.unitPrice;
        }),
    };
  }

  // ---------------- totals per block + grand ----------------
  function setBlockTotalsUI(blockEl, laborTotal, partsTotal, coreTotal, miscTotal, shopSupplyTotal, miscBreakdown) {
    const laborEl = blockEl.querySelector(".laborTotalDisplay");
    const partsEl = blockEl.querySelector(".partsTotalDisplay");
    const coreWrap = blockEl.querySelector(".coreTotalWrap");
    const coreEl = blockEl.querySelector(".coreTotalDisplay");
    const miscWrap = blockEl.querySelector(".miscTotalWrap");
    const miscEl = blockEl.querySelector(".miscTotalDisplay");
    const supplyWrap = blockEl.querySelector(".shopSupplyTotalWrap");
    const supplyEl = blockEl.querySelector(".shopSupplyTotalDisplay");
    const blockElTotal = blockEl.querySelector(".laborFullTotalDisplay");

    if (laborEl) laborEl.textContent = Number.isFinite(laborTotal) ? `$${money(laborTotal)}` : "—";
    setLaborTotalInput(blockEl, Number.isFinite(laborTotal) ? laborTotal : null);
    if (partsEl) partsEl.textContent = Number.isFinite(partsTotal) ? `$${money(partsTotal)}` : "—";
    const hasCore = Number.isFinite(coreTotal) && coreTotal > 0;
    const hasMisc = Number.isFinite(miscTotal) && miscTotal > 0;
    if (coreWrap) coreWrap.style.display = hasCore ? "" : "none";
    if (miscWrap) miscWrap.style.display = hasMisc ? "" : "none";
    if (supplyWrap) supplyWrap.style.display = "none";
    if (coreEl) coreEl.textContent = hasCore ? `$${money(coreTotal)}` : "—";
    if (miscEl) miscEl.textContent = hasMisc ? `$${money(miscTotal)}` : "—";
    if (supplyEl) supplyEl.textContent = "—";

    const laborBlockTotal =
      (Number.isFinite(laborTotal) ? laborTotal : 0)
      + (Number.isFinite(partsTotal) ? partsTotal : 0)
      + (Number.isFinite(coreTotal) ? coreTotal : 0)
      + (Number.isFinite(miscTotal) ? miscTotal : 0);
    if (blockElTotal) {
      blockElTotal.textContent = (Number.isFinite(laborTotal) || Number.isFinite(partsTotal) || Number.isFinite(coreTotal) || Number.isFinite(miscTotal))
        ? `$${money(round2(laborBlockTotal))}`
        : "—";
    }
  }

  function recalcBlock(blockEl, pricing, laborRates, shopSupplyPct) {
    ensureTrailingEmptyRow(blockEl);
    const laborTotal = calcLaborTotal(blockEl, laborRates);
    const partsTotals = calcPartsTotal(blockEl, pricing);
    const partsTotal = partsTotals.partsTotal;
    const coreTotal = partsTotals.coreTotal;
    const miscTotal = partsTotals.miscTotal;
    const miscTaxableTotal = partsTotals.miscTaxableTotal || 0;
    const miscBreakdown = partsTotals.miscBreakdown;
    const supplyTotal = 0;
    setBlockTotalsUI(blockEl, laborTotal, partsTotal, coreTotal, miscTotal, supplyTotal, miscBreakdown);
    const labor = Number.isFinite(laborTotal) ? laborTotal : 0;
    const parts = Number.isFinite(partsTotal) ? partsTotal : 0;
    const core = Number.isFinite(coreTotal) ? coreTotal : 0;
    const misc = Number.isFinite(miscTotal) ? miscTotal : 0;
    const supply = Number.isFinite(supplyTotal) ? supplyTotal : 0;
    return {
      labor,
      parts,
      core,
      misc,
      miscTaxable: round2(miscTaxableTotal),
      supply,
      total: round2(labor + parts + core + misc),
    };
  }

  // Скидка WO в долларах — зеркало сервера (services/totals.py:
  // resolve_discount + discount_taxable_share). sums: laborTotal (с shop
  // supply), partsTotal (с корами и misc), coreTotal, taxableBase (запчасти +
  // облагаемый misc). База скидки — всё, кроме коров и налога; taxableShare
  // — доля скидки, на которую уменьшается налоговая база.
  function computeWoDiscount(kind, value, sums) {
    // Как round2 сервера (round(n + 1e-12, 2)): половина цента — вверх.
    const r2 = (n) => Math.round(((Number(n) || 0) + 1e-12) * 100) / 100;
    const s = sums || {};
    const base = Math.max(0, r2(r2(s.laborTotal) + r2(s.partsTotal) - r2(s.coreTotal)));
    const isPercent = String(kind || "").toLowerCase() === "percent";
    let v = Number(value);
    if (!Number.isFinite(v) || v <= 0) v = 0;
    if (isPercent) v = Math.min(v, 100);
    v = r2(v);
    let total = 0;
    if (v > 0 && base > 0) total = isPercent ? r2(base * v / 100) : Math.min(v, base);
    total = r2(total);
    const taxableBase = Math.min(r2(s.taxableBase), base);
    let taxableShare = 0;
    if (total > 0 && base > 0 && taxableBase > 0) {
      taxableShare = Math.min(r2(total * (taxableBase / base)), taxableBase);
    }
    return { type: (v > 0 && isPercent) ? "percent" : "amount", value: v, total, taxableShare };
  }

  function setDiscountState(kind, value) {
    const v = toNum(value);
    discountType = String(kind || "").toLowerCase() === "percent" ? "percent" : "amount";
    discountValue = (Number.isFinite(v) && v > 0)
      ? round2(discountType === "percent" ? Math.min(v, 100) : v)
      : 0;
  }

  // Чип скидки в Order Totals: сумма скидки и подпись. Без права на скидку
  // полей ввода нет (шаблон их не рисует) — чип виден, только если скидка есть.
  function renderDiscountUi(total) {
    const chip = $("discountChip");
    if (!chip) return;
    const amount = (Number.isFinite(total) && total > 0) ? round2(total) : 0;
    const totalEl = $("discountGrandTotalDisplay");
    if (totalEl) {
      totalEl.textContent = amount > 0 ? `−$${money(amount)}` : "—";
      totalEl.classList.toggle("wo-discount-amount", amount > 0);
    }
    const labelEl = $("discountLabel");
    if (labelEl) {
      labelEl.textContent = (amount > 0 && discountType === "percent")
        ? `Discount (${String(round2(discountValue))}%)`
        : "Discount";
    }
    if (!$("discountValueInput")) chip.classList.toggle("d-none", amount <= 0);
  }

  function recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct) {
    const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
    let laborGrand = 0;
    let partsGrand = 0;
    let coreGrand = 0;
    let miscGrand = 0;
    let miscTaxableGrand = 0;
    let supplyGrand = 0;
    let grand = 0;
    for (const b of blocks) {
      const totals = recalcBlock(b, pricing, laborRates, shopSupplyPct);
      laborGrand += totals.labor;
      partsGrand += totals.parts;
      coreGrand += totals.core;
      miscGrand += totals.misc;
      miscTaxableGrand += totals.miscTaxable || 0;
      grand += totals.total;
    }
    laborGrand = round2(laborGrand);
    partsGrand = round2(partsGrand);
    coreGrand = round2(coreGrand);
    miscGrand = round2(miscGrand);
    miscTaxableGrand = round2(miscTaxableGrand);
    const supplyGrandCalculated = (Number.isFinite(shopSupplyPct) && shopSupplyPct > 0)
      ? round2(laborGrand * (shopSupplyPct / 100))
      : 0;
    const hasOverride = Number.isFinite(shopSupplyManualOverride) && shopSupplyManualOverride >= 0;
    supplyGrand = hasOverride ? round2(shopSupplyManualOverride) : supplyGrandCalculated;
    const partsGrandTotal = round2(partsGrand + coreGrand + miscGrand);
    const laborGrandTotal = round2(laborGrand + supplyGrand);
    // Скидка — до налога: налог берётся с облагаемой части минус её доля скидки.
    const discount = computeWoDiscount(discountType, discountValue, {
      laborTotal: laborGrandTotal,
      partsTotal: partsGrandTotal,
      coreTotal: coreGrand,
      taxableBase: partsGrand + miscTaxableGrand,
    });
    const salesTaxGrand = (currentCustomerTaxable && Number.isFinite(currentSalesTaxRate) && currentSalesTaxRate > 0)
      ? round2(round2(partsGrand + miscTaxableGrand - discount.taxableShare) * currentSalesTaxRate)
      : 0;
    grand = round2(grand + supplyGrand - discount.total + salesTaxGrand);
    supplyGrand = round2(supplyGrand);
    grand = round2(grand);

    const laborGrandEl = $("laborGrandTotalDisplay");
    if (laborGrandEl) laborGrandEl.textContent = blocks.length ? `$${money(laborGrandTotal)}` : "—";
    const laborGrandBaseEl = $("laborGrandBaseDisplay");
    if (laborGrandBaseEl) laborGrandBaseEl.textContent = blocks.length ? `$${money(laborGrand)}` : "—";

    const partsGrandEl = $("partsGrandTotalDisplay");
    if (partsGrandEl) partsGrandEl.textContent = blocks.length ? `$${money(partsGrandTotal)}` : "—";
    const partsGrandBaseEl = $("partsGrandBaseDisplay");
    if (partsGrandBaseEl) partsGrandBaseEl.textContent = blocks.length ? `$${money(partsGrand)}` : "—";

    const salesTaxRateEl = $("salesTaxRateLabel");
    if (salesTaxRateEl) salesTaxRateEl.textContent = `${(round2((currentSalesTaxRate || 0) * 10000) / 100).toFixed(2)}%`;
    const salesTaxEl = $("salesTaxGrandTotalDisplay");
    if (salesTaxEl) salesTaxEl.textContent = blocks.length ? `$${money(salesTaxGrand)}` : "—";

    const coreGrandWrap = $("coreGrandTotalWrap");
    const coreGrandEl = $("coreGrandTotalDisplay");
    const hasCoreGrand = coreGrand > 0;
    if (coreGrandWrap) coreGrandWrap.style.display = hasCoreGrand ? "" : "none";
    if (coreGrandEl) coreGrandEl.textContent = hasCoreGrand ? `$${money(coreGrand)}` : "—";

    const miscGrandWrap = $("miscGrandTotalWrap");
    const miscGrandEl = $("miscGrandTotalDisplay");
    const hasMiscGrand = miscGrand > 0;
    if (miscGrandWrap) miscGrandWrap.style.display = hasMiscGrand ? "" : "none";
    if (miscGrandEl) miscGrandEl.textContent = hasMiscGrand ? `$${money(miscGrand)}` : "—";

    const supplyGrandWrap = $("shopSupplyGrandTotalWrap");
    const supplyGrandEl = $("shopSupplyGrandTotalDisplay");
    const supplyGrandInput = $("shopSupplyGrandTotalInput");
    const supplyResetBtn = $("shopSupplyResetBtn");
    if (supplyGrandWrap) supplyGrandWrap.style.display = "";
    if (supplyGrandEl) supplyGrandEl.textContent = supplyGrand > 0 ? `$${money(round2(supplyGrand))}` : "—";
    if (supplyGrandInput && document.activeElement !== supplyGrandInput) {
      supplyGrandInput.value = money(round2(supplyGrand));
    }
    if (supplyResetBtn) supplyResetBtn.style.display = hasOverride ? "" : "none";

    renderDiscountUi(blocks.length ? discount.total : 0);

    const grandEl = $("grandTotalDisplay");
    if (grandEl) grandEl.textContent = blocks.length ? `$${money(grand)}` : "—";

    const cnt = $("laborCount");
    if (cnt) cnt.textContent = String(blocks.length);

    blocks.forEach((b) => {
      const btn = b.querySelector(".removeLaborBtn");
      if (!btn) return;
      btn.disabled = blocks.length <= 1;
    });
  }

  // ---------------- totals serialization (FRONT -> BACK) ----------------
  function serializeTotals(blocksContainer) {
    const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
    const outBlocks = [];

    let laborBaseSum = 0;
    let partsBaseSum = 0;
    let coreSum = 0;
    let miscSum = 0;
    let supplySum = 0;
    let grandSum = 0;

    blocks.forEach((bEl) => {
      const laborText = bEl.querySelector(".laborTotalDisplay")?.textContent || "0";
      const partsText = bEl.querySelector(".partsTotalDisplay")?.textContent || "0";
      const blockText = bEl.querySelector(".laborFullTotalDisplay")?.textContent || "0";
      const coreText = bEl.querySelector(".coreTotalDisplay")?.textContent || "0";
      const miscText = bEl.querySelector(".miscTotalDisplay")?.textContent || "0";

      const laborBase = round2(parseMoneyText(laborText));
      const partsBase = round2(parseMoneyText(partsText));
      const coreTotal = round2(parseMoneyText(coreText));
      const miscTotal = round2(parseMoneyText(miscText));
      const supplyTotal = 0;
      const blockTotal = round2(parseMoneyText(blockText));
      const laborTotal = round2(laborBase + supplyTotal);
      const partsTotal = round2(partsBase + coreTotal + miscTotal);

      laborBaseSum += laborBase;
      partsBaseSum += partsBase;
      coreSum += coreTotal;
      miscSum += miscTotal;
      supplySum += supplyTotal;
      grandSum += blockTotal;

      outBlocks.push({
        labor: laborBase,
        labor_total: laborTotal,
        parts: partsBase,
        parts_total: partsTotal,
        core_total: coreTotal,
        misc_total: miscTotal,
        cost_total: partsBase,
        shop_supply_total: supplyTotal,
        labor_full_total: blockTotal,
      });
    });

    const supplyGrandInput = $("shopSupplyGrandTotalInput");
    const supplyGrandText = supplyGrandInput
      ? String(supplyGrandInput.value || "0")
      : ($("shopSupplyGrandTotalDisplay")?.textContent || "0");
    supplySum = round2(parseMoneyText(supplyGrandText));

    // Compute misc taxable total by scanning all blocks' misc items
    let miscTaxableSum = 0;
    blocks.forEach((bEl) => {
      const tbody = bEl.querySelector(".partsTbody");
      if (!tbody) return;
      const firstRow = tbody.querySelector("tr.parts-row");
      if (!firstRow) return;
      const items = getMiscItemsArray(firstRow);
      for (const item of items) {
        if (item?.taxable === false) continue;
        const unitPrice = toNum(item?.price);
        const itemQty = Number(item?.quantity || 1);
        if (Number.isFinite(unitPrice) && unitPrice > 0 && Number.isFinite(itemQty) && itemQty > 0) {
          miscTaxableSum += round2(unitPrice * itemQty);
        }
      }
    });
    miscTaxableSum = round2(miscTaxableSum);

    // grand_total берём из UI, но если там "—" / пусто — пересчитаем из блоков
    const grandText = $("grandTotalDisplay")?.textContent || "";
    const grandUi = round2(parseMoneyText(grandText));
    const grandFinal = grandUi > 0 ? grandUi : round2(grandSum + supplySum);

    const laborTotalSum = round2(laborBaseSum + supplySum);
    const partsTotalSum = round2(partsBaseSum + coreSum + miscSum);
    // Скидку сервер пересчитывает сам из типа и значения (и принимает её
    // только у пользователя с правом на скидку) — сумма здесь для итога формы.
    const discount = computeWoDiscount(discountType, discountValue, {
      laborTotal: laborTotalSum,
      partsTotal: partsTotalSum,
      coreTotal: coreSum,
      taxableBase: partsBaseSum + miscTaxableSum,
    });
    const salesTaxSum = (currentCustomerTaxable && Number.isFinite(currentSalesTaxRate) && currentSalesTaxRate > 0)
      ? round2(round2(partsBaseSum + miscTaxableSum - discount.taxableShare) * currentSalesTaxRate)
      : 0;

    return {
      labor: round2(laborBaseSum),
      labor_total: laborTotalSum,
      parts: round2(partsBaseSum),
      parts_total: partsTotalSum,
      core_total: round2(coreSum),
      misc_total: round2(miscSum),
      misc_taxable_total: miscTaxableSum,
      cost_total: round2(partsBaseSum),
      shop_supply_total: round2(supplySum),
      parts_taxable_total: round2(partsBaseSum + miscTaxableSum),
      sales_tax_rate: Number.isFinite(currentSalesTaxRate) ? Number(currentSalesTaxRate.toFixed(6)) : 0,
      sales_tax_total: salesTaxSum,
      is_taxable: !!currentCustomerTaxable,
      discount_type: discount.type,
      discount_value: discount.value,
      discount_total: discount.total,
      // Со скидкой итог может быть нулевым («—» в UI нулю не равен) — считаем явно.
      grand_total: discount.total > 0
        ? round2(laborTotalSum + partsTotalSum - discount.total + salesTaxSum)
        : round2(grandFinal > 0 ? grandFinal : (laborTotalSum + partsTotalSum + salesTaxSum)),
      labors: outBlocks,
    };
  }

  function applyTotalsSnapshotToUi(blocksContainer, totals, shopSupplyPct) {
    if (!totals || typeof totals !== "object" || !blocksContainer) return;

    const blockTotals = Array.isArray(totals.labors) ? totals.labors : [];
    const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));

    blocks.forEach((bEl, idx) => {
      const bt = blockTotals[idx] || {};
      const laborStored = toNum(bt.labor_total);
      const partsStored = toNum(bt.parts_total);
      const labor = toNum(bt.labor);
      const parts = toNum(bt.parts);
      const core = toNum(bt.core_total);
      const misc = toNum(bt.misc_total);
      const supply = toNum(bt.shop_supply_total);

      const laborBase = Number.isFinite(labor)
        ? labor
        : (Number.isFinite(laborStored) ? round2(laborStored - (Number.isFinite(supply) ? supply : 0)) : null);
      const partsBase = Number.isFinite(parts)
        ? parts
        : (Number.isFinite(partsStored)
          ? round2(partsStored - (Number.isFinite(core) ? core : 0) - (Number.isFinite(misc) ? misc : 0))
          : null);

      if (laborBase === null && partsBase === null && core === null && misc === null) return;
      setBlockTotalsUI(
        bEl,
        Number.isFinite(laborBase) ? round2(laborBase) : null,
        Number.isFinite(partsBase) ? round2(partsBase) : null,
        Number.isFinite(core) ? round2(core) : 0,
        Number.isFinite(misc) ? round2(misc) : 0,
        0,
        [],
      );
    });

    const laborGrandStored = toNum(totals.labor_total);
    const partsGrandStored = toNum(totals.parts_total);
    const laborGrandBaseStored = toNum(totals.labor);
    const partsGrandBaseStored = toNum(totals.parts);
    const coreGrand = toNum(totals.core_total);
    const miscGrand = toNum(totals.misc_total);
    const salesTaxGrand = toNum(totals.sales_tax_total);
    const salesTaxRate = toNum(totals.sales_tax_rate);
    const grand = toNum(totals.grand_total);
    const supplyGrandStored = toNum(totals.shop_supply_total);
    const supplyGrandCalculated = (
      Number.isFinite(laborGrandBaseStored) && Number.isFinite(shopSupplyPct) && shopSupplyPct > 0
    )
      ? round2(laborGrandBaseStored * (shopSupplyPct / 100))
      : 0;
    const supplyGrand = (Number.isFinite(supplyGrandStored) && supplyGrandStored > 0)
      ? round2(supplyGrandStored)
      : supplyGrandCalculated;
    // Detect manual override: stored value > 0 AND diverges from what the percentage would produce.
    // Stored 0 is treated as "no override" so that older WOs (which always saved 0)
    // continue to display the calculated value and remain editable.
    if (Number.isFinite(supplyGrandStored)
        && supplyGrandStored > 0
        && Math.abs(round2(supplyGrandStored) - supplyGrandCalculated) > 0.005) {
      shopSupplyManualOverride = round2(supplyGrandStored);
    } else {
      shopSupplyManualOverride = null;
    }

    const laborGrandBase = Number.isFinite(laborGrandBaseStored)
      ? round2(laborGrandBaseStored)
      : (Number.isFinite(laborGrandStored) ? round2(laborGrandStored - supplyGrand) : null);

    const partsGrandBase = Number.isFinite(partsGrandBaseStored)
      ? round2(partsGrandBaseStored)
      : (Number.isFinite(partsGrandStored)
        ? round2(partsGrandStored - (Number.isFinite(coreGrand) ? coreGrand : 0) - (Number.isFinite(miscGrand) ? miscGrand : 0))
        : null);

    const laborGrandTotal = Number.isFinite(laborGrandBase) ? round2(laborGrandBase + supplyGrand) : null;
    const partsGrandTotal = (Number.isFinite(partsGrandBase) || Number.isFinite(coreGrand) || Number.isFinite(miscGrand))
      ? round2((Number.isFinite(partsGrandBase) ? partsGrandBase : 0) + (Number.isFinite(coreGrand) ? coreGrand : 0) + (Number.isFinite(miscGrand) ? miscGrand : 0))
      : null;
    const discountStored = toNum(totals.discount_total);
    const discountGrand = (Number.isFinite(discountStored) && discountStored > 0) ? round2(discountStored) : 0;
    const calculatedGrand = (Number.isFinite(laborGrandTotal) && Number.isFinite(partsGrandTotal))
      ? round2(laborGrandTotal + partsGrandTotal - discountGrand + (Number.isFinite(salesTaxGrand) ? salesTaxGrand : 0))
      : null;

    const laborGrandEl = $("laborGrandTotalDisplay");
    if (laborGrandEl && Number.isFinite(laborGrandTotal)) laborGrandEl.textContent = `$${money(round2(laborGrandTotal))}`;
    const laborGrandBaseEl = $("laborGrandBaseDisplay");
    if (laborGrandBaseEl && Number.isFinite(laborGrandBase)) laborGrandBaseEl.textContent = `$${money(round2(laborGrandBase))}`;

    const partsGrandEl = $("partsGrandTotalDisplay");
    if (partsGrandEl && Number.isFinite(partsGrandTotal)) partsGrandEl.textContent = `$${money(round2(partsGrandTotal))}`;
    const partsGrandBaseEl = $("partsGrandBaseDisplay");
    if (partsGrandBaseEl && Number.isFinite(partsGrandBase)) partsGrandBaseEl.textContent = `$${money(round2(partsGrandBase))}`;

    const salesTaxRateEl = $("salesTaxRateLabel");
    const finalRate = Number.isFinite(salesTaxRate) ? salesTaxRate : (Number.isFinite(currentSalesTaxRate) ? currentSalesTaxRate : 0);
    if (salesTaxRateEl) salesTaxRateEl.textContent = `${(round2(finalRate * 10000) / 100).toFixed(2)}%`;
    const salesTaxEl = $("salesTaxGrandTotalDisplay");
    if (salesTaxEl) {
      const finalTax = Number.isFinite(salesTaxGrand) ? salesTaxGrand : 0;
      salesTaxEl.textContent = `$${money(round2(finalTax))}`;
    }

    const coreGrandWrap = $("coreGrandTotalWrap");
    const coreGrandEl = $("coreGrandTotalDisplay");
    const hasCoreGrand = Number.isFinite(coreGrand) && coreGrand > 0;
    if (coreGrandWrap) coreGrandWrap.style.display = hasCoreGrand ? "" : "none";
    if (coreGrandEl) coreGrandEl.textContent = hasCoreGrand ? `$${money(round2(coreGrand))}` : "—";

    const miscGrandWrap = $("miscGrandTotalWrap");
    const miscGrandEl = $("miscGrandTotalDisplay");
    const hasMiscGrand = Number.isFinite(miscGrand) && miscGrand > 0;
    if (miscGrandWrap) miscGrandWrap.style.display = hasMiscGrand ? "" : "none";
    if (miscGrandEl) miscGrandEl.textContent = hasMiscGrand ? `$${money(round2(miscGrand))}` : "—";

    const supplyGrandWrap = $("shopSupplyGrandTotalWrap");
    const supplyGrandEl = $("shopSupplyGrandTotalDisplay");
    const supplyGrandInput = $("shopSupplyGrandTotalInput");
    const supplyResetBtn = $("shopSupplyResetBtn");
    const hasOverride = Number.isFinite(shopSupplyManualOverride) && shopSupplyManualOverride >= 0;
    if (supplyGrandWrap) supplyGrandWrap.style.display = "";
    if (supplyGrandEl) supplyGrandEl.textContent = (Number.isFinite(supplyGrand) && supplyGrand > 0) ? `$${money(round2(supplyGrand))}` : "—";
    if (supplyGrandInput && document.activeElement !== supplyGrandInput) {
      supplyGrandInput.value = money(round2(Number.isFinite(supplyGrand) ? supplyGrand : 0));
    }
    if (supplyResetBtn) supplyResetBtn.style.display = hasOverride ? "" : "none";

    renderDiscountUi(discountGrand);

    const grandEl = $("grandTotalDisplay");
    if (grandEl) {
      if (Number.isFinite(calculatedGrand)) {
        grandEl.textContent = `$${money(calculatedGrand)}`;
      } else if (Number.isFinite(grand)) {
        grandEl.textContent = `$${money(round2(grand))}`;
      }
    }
  }

  function upsertHiddenJsonInput(formEl, name, obj) {
    if (!formEl) return;
    let input = formEl.querySelector(`input[name="${CSS.escape(name)}"]`);
    if (!input) {
      input = document.createElement("input");
      input.type = "hidden";
      input.name = name;
      formEl.appendChild(input);
    }
    input.value = JSON.stringify(obj || {});
  }

  // ---------------- backend search dropdown ----------------
  function debounce(fn, ms) {
    let t = null;
    return function (...args) {
      if (t) clearTimeout(t);
      t = setTimeout(() => fn.apply(this, args), ms);
    };
  }

  async function fetchVinDetails(vin) {
    try {
      const url = `/work_orders/api/vin?vin=${encodeURIComponent(vin)}`;
      console.log("[VIN] Fetching details for:", vin);
      const res = await fetch(url, { headers: { "Accept": "application/json" } });
      if (!res.ok) {
        console.error("[VIN] Response not OK:", res.status);
        // Show error message to user
        if (res.status === 401 || res.status === 403) {
          toast("Error: Not authorized to lookup VIN");
        } else if (res.status >= 500) {
          toast("Server error while looking up VIN");
        }
        return null;
      }
      const data = await res.json();
      console.log("[VIN] Received data:", data);
      
      // Check if API returned an error
      if (data && !data.ok) {
        console.warn("[VIN] API returned error:", data.error);
        if (data.error === "vin_length") {
          // Don't show error - validation happens on input
        } else if (data.error === "vin_invalid_chars") {
          toast(data.message || "VIN cannot contain I, O, or Q characters");
        } else if (data.error === "vin_lookup_failed") {
          toast(data.message || "Failed to lookup VIN. Please try again later.");
        } else if (data.error === "vin_no_results") {
          toast(data.message || "No information found for this VIN number.");
        } else if (data.error === "vin_invalid") {
          toast(data.message || "Invalid VIN number");
        }
        return null;
      }
      
      return data && data.ok ? data : null;
    } catch (err) {
      console.error("[VIN] Error fetching VIN details:", err);
      toast("Network error while looking up VIN. Please check your connection.");
      return null;
    }
  }

  function ensureDropdown() {
    let dd = document.getElementById("partsSearchDropdown");
    if (dd) return dd;

    dd = document.createElement("div");
    dd.id = "partsSearchDropdown";
    dd.className = "parts-dd";
    dd.style.position = "absolute";
    dd.style.zIndex = "2000";
    dd.style.maxHeight = "280px";
    dd.style.overflow = "auto";
    dd.style.display = "none";
    dd.style.minWidth = "320px";
    document.body.appendChild(dd);
    return dd;
  }

  function placeDropdownNearInput(dd, inputEl) {
    const r = inputEl.getBoundingClientRect();
    dd.style.left = `${window.scrollX + r.left}px`;
    dd.style.top = `${window.scrollY + r.bottom + 4}px`;
    dd.style.minWidth = `${Math.max(320, r.width)}px`;
  }

  function hideDropdown(dd) {
    dd.style.display = "none";
    dd.innerHTML = "";
    dd._items = [];
    dd._targetInput = null;
    dd._targetRow = null;
    dd._targetBlock = null;
  }

  function escapeHtml(s) {
    return String(s)
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#039;");
  }

  // ── "Scheduled" card: calendar appointments linked to this work order ──
  // [{start_time, end_time, status, mechanics: [{name}], presets: [{name}], note}]
  // Times are the shop's wall clock without a zone, exactly as the calendar
  // stores them, so they are parsed as local time like on the calendar page.
  // Nothing to show (no block in the template / empty list) — the card hides.
  function renderLinkedAppointments(items) {
    const block = document.getElementById("woScheduledBlock");
    const list = document.getElementById("woScheduledList");
    if (!block || !list) return;
    const rows = (Array.isArray(items) ? items : []).filter((a) => a && a.start_time);
    if (!rows.length) { block.style.display = "none"; return; }
    const pad2 = (v) => String(v).padStart(2, "0");
    const fmtTime = (d) => `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
    const names = (arr) => (Array.isArray(arr) ? arr : [])
      .map((x) => String((x && x.name) || "").trim())
      .filter(Boolean);
    list.innerHTML = rows.map((a) => {
      const st = new Date(a.start_time);
      const en = a.end_time ? new Date(a.end_time) : null;
      let when = "—";
      if (Number.isFinite(st.getTime())) {
        when = st.toLocaleDateString(undefined, { weekday: "short", month: "short", day: "numeric", year: "numeric" }) +
          " · " + fmtTime(st) + (en && Number.isFinite(en.getTime()) ? "–" + fmtTime(en) : "");
      }
      const status = String(a.status || "").replace(/_/g, " ");
      const crew = names(a.mechanics);
      const presets = names(a.presets);
      const note = String(a.note || "").trim();
      return (
        '<div class="d-flex flex-wrap align-items-center gap-2 py-1">' +
          '<span class="fw-semibold">' + escapeHtml(when) + "</span>" +
          (status ? '<span class="badge text-bg-light border text-capitalize">' + escapeHtml(status) + "</span>" : "") +
          (crew.length
            ? '<span><i class="bi bi-people me-1 text-muted"></i>' + escapeHtml(crew.join(", ")) + "</span>"
            : '<span class="text-muted">No mechanic assigned</span>') +
          (presets.length ? '<span><i class="bi bi-lightning-charge me-1 text-muted"></i>' + escapeHtml(presets.join(", ")) + "</span>" : "") +
          (note ? '<span class="text-muted fst-italic">' + escapeHtml(note) + "</span>" : "") +
        "</div>"
      );
    }).join("");
    block.style.display = "";
  }

  function renderDropdown(dd, items) {
    const list = Array.isArray(items) ? items : [];
    const oneTimeItem = { __one_time_part: true };
    const displayItems = [oneTimeItem];
    // Взаимозаменяемые парты идут отдельными строками сразу под своим результатом.
    list.forEach((it) => {
      displayItems.push(it);
      (Array.isArray(it.alternates) ? it.alternates : []).forEach((alt) => {
        displayItems.push(Object.assign({}, alt, { __alt_for: it.part_number || "" }));
      });
    });
    dd._items = displayItems;

    dd.innerHTML = displayItems.map((it, idx) => {
      if (it.__one_time_part) {
        return `
          <div class="parts-dd-item parts-dd-item-onetime" data-idx="${idx}">
            <div class="parts-dd-title">+ One-time part</div>
            <div class="parts-dd-meta">Manual line (no inventory link, no part_id)</div>
          </div>
        `;
      }

      const title = `${it.part_number || ""} — ${it.description || ""}`.trim();
      const coreCost = (it.core_has_charge && Number.isFinite(toNum(it.core_cost))) ? toNum(it.core_cost) : 0;
      const miscCost = (it.misc_has_charge && Array.isArray(it.misc_charges))
        ? round2(it.misc_charges.reduce((sum, ch) => sum + (toNum(ch?.price) || 0), 0))
        : 0;
      const chargesText = (coreCost > 0 || miscCost > 0)
        ? ` • Charges: core $${money(coreCost)}${miscCost > 0 ? `, misc $${money(miscCost)}` : ""}`
        : "";
      const trackingText = it.do_not_track_inventory ? " • Not tracked" : "";
      const altText = it.__alt_for ? `⇄ Cross ref for ${it.__alt_for} • ` : "";
      const unitText = (it.unit && it.unit !== "each" && it.unit_short) ? ` ${it.unit_short}` : "";
      const meta = `${altText}Stock: ${it.in_stock ?? 0}${unitText} • Avg cost: $${money(toNum(it.average_cost) ?? 0)}${trackingText}${chargesText}`;
      return `
        <div class="parts-dd-item${it.__alt_for ? " parts-dd-item-alt" : ""}" data-idx="${idx}">
          <div class="parts-dd-title">${escapeHtml(title)}</div>
          <div class="parts-dd-meta">${escapeHtml(meta)}</div>
        </div>
      `;
    }).join("");

    if (list.length === 0) {
      dd.innerHTML += `<div class="parts-dd-empty">No inventory matches</div>`;
    }
  }

  async function fetchParts(q) {
    const url = `/work_orders/api/parts/search?q=${encodeURIComponent(q)}&limit=30`;
    const res = await fetch(url, { headers: { "Accept": "application/json" } });
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data.items) ? data.items : [];
  }

  function fillRowFromPart(tr, part) {
    const pn = tr.querySelector(".part-number");
    const partIdInput = tr.querySelector(".part-id");
    const ds = tr.querySelector(".part-description");
    const cost = tr.querySelector(".part-cost");
    const coreInput = tr.querySelector(".part-core-charge");
    const miscInput = tr.querySelector(".part-misc-charge");
    const miscDescriptionInput = tr.querySelector(".part-misc-charge-description");

    setOneTimePartRow(tr, false);
    updatePartCostEditableState(tr);
    setRowUnit(tr, part?.unit, part?.unit_short);

    if (pn) pn.value = part.part_number || "";
    if (partIdInput) partIdInput.value = String(part?.id || "").trim();
    if (ds) {
      const d = (part.description || "").trim();
      const ref = (part.reference || "").trim();
      ds.value = ref && ref !== d ? `${d} (${ref})` : d;
    }
    if (cost) cost.value = (part.average_cost != null) ? String(part.average_cost) : "";

    // If part has a fixed selling price, set it immediately and prevent markup auto-fill.
    // BUT: if pricing has override_part_selling_price flag, ignore selling price entirely
    // and let the auto-markup compute from cost using the configured scale.
    const priceInput = tr.querySelector(".part-price");
    const overridePartPrice = !!(currentPricing && currentPricing.override_part_selling_price);
    if (!overridePartPrice && hasFixedSellingPrice(part)) {
      if (priceInput) priceInput.value = String(round2(toNum(part.selling_price)));
      tr.dataset.priceManuallyEdited = "1";
      delete tr.dataset.priceAutofilled;
    } else {
      if (priceInput) priceInput.value = "";
      delete tr.dataset.priceManuallyEdited;
      delete tr.dataset.priceAutofilled;
    }

    const coreCharge = (part?.core_has_charge && Number.isFinite(toNum(part?.core_cost)))
      ? Math.max(0, round2(toNum(part.core_cost)))
      : 0;
    const miscCharge = (part?.misc_has_charge && Array.isArray(part?.misc_charges))
      ? Math.max(0, round2(part.misc_charges.reduce((sum, ch) => sum + (toNum(ch?.price) || 0), 0)))
      : 0;
    const miscItems = (Array.isArray(part?.misc_charges) ? part.misc_charges : [])
      .map((ch) => ({
        description: String(ch?.description || "").trim(),
        price: Number.isFinite(toNum(ch?.price)) ? round2(toNum(ch?.price)) : null,
        taxable: ch?.taxable !== false,
      }))
      .filter((x) => x.description);

    tr.dataset.coreChargeBase = String(coreCharge);
    if (coreInput) coreInput.value = isCoreChargeEnabled(tr) ? String(coreCharge) : "0";
    if (miscInput) miscInput.value = String(miscCharge);
    if (miscDescriptionInput) {
      // Always store misc charges in the FIRST row of this block
      // This keeps all automatic charges in one place for easier management
      const blockEl = tr.closest(".wo-labor");
      const tbody = blockEl.querySelector(".partsTbody");
      const firstRow = tbody.querySelector("tr.parts-row");
      const firstMiscInput = firstRow.querySelector(".part-misc-charge-description");
      
      if (firstMiscInput) {
        // Get existing items from first row, preserve manual charges AND items from other rows
        const existingItems = getMiscItemsArray(firstRow);
        
        // Get this row's index for tracking
        const rows = Array.from(tbody.querySelectorAll("tr.parts-row"));
        const rowIndex = rows.indexOf(tr);
        
        // Keep manual items + items from OTHER rows
        const itemsToKeep = existingItems.filter(item => 
          item.manual === true || item.partIndex !== rowIndex
        );
        
        // Add new auto items with quantity multiplied by this row's qty
        const rowQty = Number(tr.querySelector(".part-qty")?.value || 1) || 1;
        const autoItemsForThisRow = miscItems.map(item => ({
          ...item,
          quantity: (Number(item.quantity || 1)) * rowQty,
          partIndex: rowIndex  // Track which part this is from
        }));
        
        const allItems = [...itemsToKeep, ...autoItemsForThisRow];
        firstMiscInput.value = JSON.stringify(allItems);
        
        // Update baseline - store items with un-multiplied quantity (baseline = quantity: 1)
        // This allows us to recalculate properly when part qty changes later
        let baseline = [];
        try {
          const existing = JSON.parse(firstRow.dataset.autoMiscItemsBaseline || "[]");
          baseline = existing.filter(item => item.partIndex !== rowIndex);  // Remove old items for this row
        } catch (err) {
          // Ignore parse errors
        }
        
        // Store baseline with quantity = 1 for each item (not multiplied by rowQty)
        const baselineItemsForThisRow = miscItems.map(item => ({
          description: item.description,
          price: item.price,
          quantity: 1,  // BASELINE: always 1, will be multiplied by actual part qty
          partIndex: rowIndex,
          manual: false
        }));
        
        const newBaseline = baseline.concat(baselineItemsForThisRow);
        firstRow.dataset.autoMiscItemsBaseline = JSON.stringify(newBaseline);
      }
      
      // Clear misc charges from other rows
      if (tr !== firstRow) {
        miscDescriptionInput.value = "";
        delete tr.dataset.autoMiscItemsBaseline;
      }
    }
    setRowChargesMeta(tr);
    syncCoreChargeFromToggle(tr);
    
    // Show toggle only if there's a core charge
    const lineCell = tr.querySelector(".part-line-total");
    if (lineCell) {
      const toggleWrapper = lineCell.querySelector(".part-core-toggle-wrapper");
      if (toggleWrapper && Number.isFinite(coreCharge) && coreCharge > 0) {
        toggleWrapper.style.display = "flex";
      } else if (toggleWrapper) {
        toggleWrapper.style.display = "none";
      }
    }

    // Only clear price if no fixed selling price was set above
    if (!hasFixedSellingPrice(part)) {
      const price = tr.querySelector(".part-price");
      if (price) price.value = "";
      delete tr.dataset.priceAutofilled;
      delete tr.dataset.priceManuallyEdited;
    }
  }

  function fillRowAsOneTimePart(tr, searchText) {
    const pn = tr.querySelector(".part-number");
    const partIdInput = tr.querySelector(".part-id");
    const cost = tr.querySelector(".part-cost");
    const coreInput = tr.querySelector(".part-core-charge");
    const miscInput = tr.querySelector(".part-misc-charge");
    const miscDescriptionInput = tr.querySelector(".part-misc-charge-description");
    const toggle = tr.querySelector(".part-core-toggle");

    if (partIdInput) partIdInput.value = "";
    setOneTimePartRow(tr, true);
    updatePartCostEditableState(tr);
    setRowUnit(tr, "each");

    const typed = String(searchText || "").trim();
    if (pn && !String(pn.value || "").trim() && typed) {
      pn.value = typed;
    }

    if (cost) cost.value = "";
    if (coreInput) coreInput.value = "0";
    if (miscInput) miscInput.value = "0";
    if (miscDescriptionInput) miscDescriptionInput.value = "";
    if (toggle) toggle.checked = coreChargeDefaultEnabled;
    delete tr.dataset.autoMiscItemsBaseline;
    delete tr.dataset.coreChargeBase;
    delete tr.dataset.priceAutofilled;
    delete tr.dataset.priceManuallyEdited;

    setRowChargesMeta(tr);
    syncCoreChargeFromToggle(tr);

    const lineCell = tr.querySelector(".part-line-total");
    if (lineCell) {
      const toggleWrapper = lineCell.querySelector(".part-core-toggle-wrapper");
      if (toggleWrapper) toggleWrapper.style.display = "none";
    }
  }

  const debouncedSearch = debounce(async function (dd, inputEl, tr, blockEl) {
    const q = String(inputEl.value || "").trim();
    if (q.length < 3) { hideDropdown(dd); return; }

    placeDropdownNearInput(dd, inputEl);
    dd.style.display = "block";
    dd.innerHTML = `<div style="padding:10px; color:#6c757d;">Searching…</div>`;

    const items = await fetchParts(q);
    dd._targetInput = inputEl;
    dd._targetRow = tr;
    dd._targetBlock = blockEl;
    renderDropdown(dd, items);
  }, 150);

  // ---------------- blocks add/remove ----------------
  function renumberBlock(blockEl, idx) {
    blockEl.dataset.laborIndex = String(idx);
    blockEl.querySelector(".labor-number").textContent = String(idx + 1);

    blockEl.querySelector(".labor-description").name = `labors[${idx}][labor_description]`;
    blockEl.querySelector(".labor-hours").name = `labors[${idx}][labor_hours]`;
    blockEl.querySelector(".labor-rate").name = `labors[${idx}][labor_rate_code]`;    const laborTotalInput = blockEl.querySelector(".labor-total-input");
    if (laborTotalInput) laborTotalInput.name = `labors[${idx}][labor_total_ui]`;
    const laborAssignmentsInput = blockEl.querySelector(".labor-assignments-json");
    if (laborAssignmentsInput) laborAssignmentsInput.name = `labors[${idx}][assigned_mechanics_json]`;
    const laborIssueInput = blockEl.querySelector(".labor-issue-description");
    if (laborIssueInput) laborIssueInput.name = `labors[${idx}][issue_description]`;

    // Renumber labor attachment collapse and parent_id
    const attCollapse = blockEl.querySelector(".labor-att-collapse");
    const attToggle = blockEl.querySelector(".labor-att-toggle");
    if (attCollapse) {
      const collapseId = "laborAttCollapse" + idx;
      attCollapse.id = collapseId;
      if (attToggle) {
        attToggle.setAttribute("data-bs-target", "#" + collapseId);
        attToggle.setAttribute("aria-controls", collapseId);
      }
    }
    const attBlock = blockEl.querySelector(".labor-att-block");
    if (attBlock) {
      attBlock.dataset.parentId = String(idx);
      if (attBlock._attBlock) {
        attBlock._attBlock.parentId = String(idx);
      }
    }

    const tbody = blockEl.querySelector(".partsTbody");
    const rows = Array.from(tbody.querySelectorAll("tr.parts-row"));
    rows.forEach((tr, rIdx) => {
      tr.dataset.index = String(rIdx);
      tr.querySelector(".part-number").name = `labors[${idx}][parts][${rIdx}][part_number]`;
      tr.querySelector(".part-id").name = `labors[${idx}][parts][${rIdx}][part_id]`;
      tr.querySelector(".part-one-time").name = `labors[${idx}][parts][${rIdx}][one_time_part]`;
      tr.querySelector(".part-core-charge").name = `labors[${idx}][parts][${rIdx}][core_charge]`;
      tr.querySelector(".part-misc-charge").name = `labors[${idx}][parts][${rIdx}][misc_charge]`;
      tr.querySelector(".part-misc-charge-description").name = `labors[${idx}][parts][${rIdx}][misc_charge_description]`;
      tr.querySelector(".part-description").name = `labors[${idx}][parts][${rIdx}][description]`;
      tr.querySelector(".part-qty").name = `labors[${idx}][parts][${rIdx}][qty]`;
      const unitInput = tr.querySelector(".part-unit");
      if (unitInput) unitInput.name = `labors[${idx}][parts][${rIdx}][unit]`;
      tr.querySelector(".part-cost").name = `labors[${idx}][parts][${rIdx}][cost]`;
      tr.querySelector(".part-price").name = `labors[${idx}][parts][${rIdx}][price]`;
    });
  }

  function cloneBlock(blocksContainer) {
    const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
    const last = blocks[blocks.length - 1];
    const clone = last.cloneNode(true);

    clone.querySelectorAll("input").forEach(i => {
      i.value = "";
    });
    clone.querySelectorAll(".labor-assignments-json").forEach(i => {
      i.value = "[]";
    });
    clone.querySelectorAll(".labor-issue-description").forEach(i => {
      i.value = "";
    });
    delete clone.dataset.issueDescription;
    delete clone.dataset.laborId;
    // Копия — новая строка: свой client_key получит при сериализации,
    // флаг ручных часов исходной строки ей не принадлежит.
    delete clone.dataset.clientKey;
    delete clone.dataset.hoursEdited;
    clone.querySelectorAll(".laborAssignSummary").forEach(el => {
      el.textContent = "Mechanics: —";
    });
    clone.querySelectorAll(".laborAuthBadge").forEach(el => {
      el.innerHTML = "";
      el.removeAttribute("title");
    });
    clone.querySelectorAll(".part-core-charge, .part-misc-charge").forEach(i => {
      i.value = "0";
    });
    clone.querySelectorAll(".part-misc-charge-description").forEach(i => {
      i.value = "";
    });
    clone.querySelectorAll("tr.parts-row").forEach(tr => {
      setOneTimePartRow(tr, false);
      updatePartCostEditableState(tr);
      delete tr.dataset.autoMiscItemsBaseline;
      delete tr.dataset.coreChargeBase;
      const toggle = tr.querySelector(".part-core-toggle");
      if (toggle) toggle.checked = coreChargeDefaultEnabled;
      const toggleWrapper = tr.querySelector(".part-core-toggle-wrapper");
      if (toggleWrapper) toggleWrapper.style.display = "none";
    });
    clone.querySelectorAll(".part-line-total-value").forEach(td => td.innerHTML = `<span class="text-muted">—</span>`);
    clone.querySelectorAll(".laborTotalDisplay, .partsTotalDisplay, .laborFullTotalDisplay").forEach(el => el.textContent = "—");

    // Clear misc charges table
    const miscTbody = clone.querySelector(".miscChargesTbody");
    if (miscTbody) miscTbody.innerHTML = "";
    const miscWrap = clone.querySelector(".miscChargesEditWrap");
    if (miscWrap) miscWrap.style.display = "none";

    // Reset labor attachments collapse for new block
    const attCollapse = clone.querySelector(".labor-att-collapse");
    const attToggle = clone.querySelector(".labor-att-toggle");
    if (attCollapse) {
      attCollapse.classList.remove("show");
      attCollapse.id = "";  // will be set by renumberBlock
    }
    if (attToggle) {
      attToggle.setAttribute("aria-expanded", "false");
      attToggle.removeAttribute("data-bs-target");
      attToggle.removeAttribute("aria-controls");
    }
    // Clear cloned gallery
    const attGallery = clone.querySelector(".att-gallery");
    if (attGallery) attGallery.innerHTML = "";
    const attCountBadge = clone.querySelector(".labor-att-toggle .att-count");
    if (attCountBadge) { attCountBadge.textContent = "0"; attCountBadge.style.display = "none"; }

    const tbody = clone.querySelector(".partsTbody");
    tbody.innerHTML = "";
    tbody.appendChild(makePartsRow(blocks.length, 0));

    blocksContainer.appendChild(clone);
    return clone;
  }

  // Номер последней ручной правки часов: флаг блока (data-hours-edited)
  // хранит номер своей правки — после Save видно, правили ли часы ещё раз,
  // пока Save был в полёте (см. hoursFlagSaved).
  let hoursEditSeq = 0;

  function wireBlockEvents(blocksContainer, pricing, laborRates, shopSupplyPct) {
    let isLaborSyncing = false;
    blocksContainer.addEventListener("input", function (e) {
      const t = e.target;
      if (!t) return;

      if (t.classList?.contains("part-number") || t.classList?.contains("part-description")) {
        const tr = t.closest("tr.parts-row");
        if (tr) {
          const partIdInput = tr.querySelector(".part-id");
          const coreInput = tr.querySelector(".part-core-charge");
          const miscInput = tr.querySelector(".part-misc-charge");
          const miscDescriptionInput = tr.querySelector(".part-misc-charge-description");
          const toggle = tr.querySelector(".part-core-toggle");
          if (partIdInput) partIdInput.value = "";
          if (coreInput) coreInput.value = "0";
          if (miscInput) miscInput.value = "0";
          if (miscDescriptionInput) miscDescriptionInput.value = "";
          if (toggle) toggle.checked = coreChargeDefaultEnabled;
          delete tr.dataset.autoMiscItemsBaseline;
          delete tr.dataset.coreChargeBase;
          setRowChargesMeta(tr);
          syncCoreChargeFromToggle(tr);
          delete tr.dataset.priceAutofilled;
          delete tr.dataset.priceManuallyEdited;
          updatePartCostEditableState(tr);
          
          // Hide toggle when core is cleared
          const lineCell = tr.querySelector(".part-line-total");
          if (lineCell) {
            const toggleWrapper = lineCell.querySelector(".part-core-toggle-wrapper");
            if (toggleWrapper) toggleWrapper.style.display = "none";
          }
        }
      }

      if (t.classList?.contains("part-core-toggle")) {
        const tr = t.closest("tr.parts-row");
        if (tr) syncCoreChargeFromToggle(tr);
      }

      if (t.classList?.contains("part-price")) {
        const tr = t.closest("tr.parts-row");
        if (tr) {
          const rawPrice = String(t.value || "").trim();
          if (!rawPrice) {
            delete tr.dataset.priceManuallyEdited;
            delete tr.dataset.priceAutofilled;
          } else {
            tr.dataset.priceManuallyEdited = "1";
            delete tr.dataset.priceAutofilled;
          }
        }
      }

      if (t.classList?.contains("part-cost")) {
        const tr = t.closest("tr.parts-row");
        if (tr) {
          const manualPrice = tr.dataset.priceManuallyEdited === "1";
          if (!manualPrice) {
            const priceInput = tr.querySelector(".part-price");
            if (priceInput) priceInput.value = "";
            delete tr.dataset.priceAutofilled;
          }
        }
      }

      if (!isLaborSyncing && t.classList?.contains("labor-total-input")) {
        const blockEl = t.closest(".wo-labor");
        if (blockEl) {
          // Ручная правка суммы меняет и часы — сервер не должен
          // перетирать их трекнутым временем.
          if (e.isTrusted) blockEl.dataset.hoursEdited = String(++hoursEditSeq);
          isLaborSyncing = true;
          syncHoursFromLaborTotal(blockEl, laborRates);
          isLaborSyncing = false;
        }
      }

      if (!isLaborSyncing && (t.classList?.contains("labor-hours") || t.classList?.contains("labor-rate"))) {
        const blockEl = t.closest(".wo-labor");
        if (blockEl) {
          if (e.isTrusted && t.classList.contains("labor-hours")) blockEl.dataset.hoursEdited = String(++hoursEditSeq);
          isLaborSyncing = true;
          syncLaborTotalFromHours(blockEl, laborRates);
          isLaborSyncing = false;
        }
      }

      // When quantity changes, adjust automatic misc charges quantity
      if (t.classList?.contains("part-qty")) {
        const tr = t.closest("tr.parts-row");
        if (tr) {
          const blockEl = tr.closest(".wo-labor");
          const tbody = blockEl.querySelector(".partsTbody");
          const rows = Array.from(tbody.querySelectorAll("tr.parts-row"));
          const rowIndex = rows.indexOf(tr);
          const newQty = Number(tr.querySelector(".part-qty")?.value || 1) || 1;
          
          // Get first row (where all charges are stored)
          const firstRow = rows[0];
          const firstMiscInput = firstRow.querySelector(".part-misc-charge-description");
          const baselineStr = firstRow.dataset.autoMiscItemsBaseline;
          
          if (firstMiscInput && baselineStr && rowIndex >= 0) {
            try {
              const baseline = JSON.parse(baselineStr);
              const items = JSON.parse(firstMiscInput.value || "[]");
              
              // Recalculate items for this row based on baseline
              const baselineForThisRow = baseline.filter(item => item.partIndex === rowIndex);
              if (baselineForThisRow.length > 0) {
                // Multiply baseline items by new quantity
                const adjusted = baselineForThisRow.map(item => ({
                  description: item.description,
                  price: item.price,
                  quantity: (Number(item.quantity || 1)) * newQty,
                  partIndex: item.partIndex,
                  manual: false
                }));
                
                // Remove old items for this row and keep all other items (manual + other rows)
                const otherItems = items.filter(item => 
                  item.manual === true || item.partIndex !== rowIndex
                );
                const allItems = [...otherItems, ...adjusted];
                firstMiscInput.value = JSON.stringify(allItems);
                
                // Mark that we need to re-render the misc charges table
                blockEl.dataset.shouldReRenderMiscTable = "true";
              }
            } catch (err) {
              // JSON parse error, ignore
            }
          }
        }
      }

      const blockEl = t.closest(".wo-labor");
      if (!blockEl) return;
      
      recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
      
      // Re-render misc charges table if qty was changed (to show updated quantities)
      if (blockEl.dataset.shouldReRenderMiscTable === "true") {
        renderMiscChargesTable(blockEl);
        delete blockEl.dataset.shouldReRenderMiscTable;
      }
    });

    blocksContainer.addEventListener("blur", function (e) {
      const t = e.target;
      if (!t || !t.classList?.contains("labor-total-input")) return;
      const blockEl = t.closest(".wo-labor");
      if (!blockEl) return;
      const total = toNum(t.value);
      t.value = Number.isFinite(total) ? money(total) : "";
    }, true);

    blocksContainer.addEventListener("click", function (e) {
      const btn = e.target.closest(".removeLaborBtn");
      if (!btn) return;

      const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
      if (blocks.length <= 1) return;

      const blockEl = btn.closest(".wo-labor");
      if (!blockEl) return;

      blockEl.remove();
      Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((b, idx) => renumberBlock(b, idx));
      recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
    });
  }

  // ---------------- preset logic ----------------
  let cachedPresetsList = null;
  let presetTargetBlock = null;

  async function loadPresetsList() {
    if (cachedPresetsList) return cachedPresetsList;
    try {
      const res = await fetch("/work_orders/api/presets", { headers: { "Accept": "application/json" } });
      if (!res.ok) return [];
      cachedPresetsList = await res.json();
    } catch { cachedPresetsList = []; }
    return cachedPresetsList;
  }

  function bindPresetSearch(selectEl, hiddenInput, modalEl) {
    if (!selectEl || !hasSelect2()) {
      // Fallback (no jQuery/Select2): keep it minimal
      hiddenInput.value = "";
      return;
    }
    const $select = window.jQuery(selectEl);
    const applyBtn = document.getElementById("presetApplyBtn");
    if (applyBtn) applyBtn.disabled = true;
    hiddenInput.value = "";

    if ($select.data("select2")) {
      $select.off(".woPresetSelect2");
      $select.select2("destroy");
    }
    selectEl.innerHTML = '<option value=""></option>';

    loadPresetsList().then(function (items) {
      (items || []).forEach(function (p) {
        const opt = document.createElement("option");
        opt.value = p.id;
        opt.textContent = p.name;
        selectEl.appendChild(opt);
      });

      $select.select2({
        width: "100%",
        placeholder: "Search preset...",
        allowClear: true,
        minimumResultsForSearch: 0,
        dropdownParent: modalEl ? window.jQuery(modalEl) : window.jQuery(document.body),
        dropdownCssClass: "ss-work-order-select2-dropdown",
        selectionCssClass: "ss-work-order-select2-selection",
      });

      $select.val("").trigger("change.select2");

      $select.on("select2:select.woPresetSelect2", function (e) {
        const id = e.params && e.params.data ? e.params.data.id : "";
        hiddenInput.value = id || "";
        if (applyBtn) applyBtn.disabled = !id;
      });
      $select.on("select2:clear.woPresetSelect2", function () {
        hiddenInput.value = "";
        if (applyBtn) applyBtn.disabled = true;
      });
    });
  }

  async function applyPresetToBlock(presetId, blockEl, blocksContainer, pricing, laborRates, shopSupplyPct) {
    let data;
    try {
      const res = await fetch(`/work_orders/api/presets/${encodeURIComponent(presetId)}`, { headers: { "Accept": "application/json" } });
      if (!res.ok) { toast("Failed to load preset", "error"); return; }
      data = await res.json();
      if (data.error) { toast("Preset not found", "error"); return; }
    } catch { toast("Network error", "error"); return; }

    console.log("[applyPresetToBlock] API response:", JSON.stringify(data, null, 2));
    console.log("[applyPresetToBlock] blockEl disabled?", blockEl.closest("fieldset")?.disabled);

    // Fill labor description
    const descInput = blockEl.querySelector(".labor-description");
    if (descInput && data.description) descInput.value = data.description;
    if (descInput && !descInput.value && data.name) descInput.value = data.name;
    console.log("[applyPresetToBlock] descInput:", descInput?.value, "| disabled?", descInput?.disabled);

    // Fill labor hours
    const hoursInput = blockEl.querySelector(".labor-hours");
    if (hoursInput && data.labor_hours != null) hoursInput.value = String(data.labor_hours);
    console.log("[applyPresetToBlock] hoursInput:", hoursInput?.value, "| data.labor_hours:", data.labor_hours);

    // Fill labor rate (use selectRateIfExists for robust matching)
    const rateSelect = blockEl.querySelector(".labor-rate");
    if (rateSelect && data.labor_rate_code) {
      const matched = selectRateIfExists(rateSelect, data.labor_rate_code);
      console.log("[applyPresetToBlock] selectRateIfExists matched?", matched, "| code:", data.labor_rate_code, "| select value after:", rateSelect.value);
      if (!matched) {
        // Fallback: direct assignment
        rateSelect.value = data.labor_rate_code;
        console.log("[applyPresetToBlock] fallback direct assign, select value:", rateSelect.value);
      }
    } else {
      console.log("[applyPresetToBlock] skipped rate: rateSelect?", !!rateSelect, "| labor_rate_code:", data.labor_rate_code);
    }

    // Add preset parts
    if (Array.isArray(data.parts) && data.parts.length > 0) {
      const tbody = blockEl.querySelector(".partsTbody");
      const laborIdx = parseInt(blockEl.dataset.laborIndex || "0", 10);

      // Find first empty row or use existing empty
      let existingRows = Array.from(tbody.querySelectorAll("tr.parts-row"));
      let startRowIdx = existingRows.length;

      // Check if last row is empty — use it for first preset part
      const lastRow = existingRows[existingRows.length - 1];
      let firstEmptyRow = null;
      if (lastRow && !rowHasAnyInput(lastRow)) {
        firstEmptyRow = lastRow;
        startRowIdx = existingRows.length - 1;
      }

      data.parts.forEach(function (p, pIdx) {
        let tr;
        if (pIdx === 0 && firstEmptyRow) {
          tr = firstEmptyRow;
        } else {
          tr = makePartsRow(laborIdx, startRowIdx + pIdx);
          tbody.appendChild(tr);
        }

        const pn = tr.querySelector(".part-number");
        const pid = tr.querySelector(".part-id");
        const desc = tr.querySelector(".part-description");
        const qty = tr.querySelector(".part-qty");
        const cost = tr.querySelector(".part-cost");
        const price = tr.querySelector(".part-price");

        if (pn) pn.value = String(p.part_number || "");
        if (pid) pid.value = String(p.part_id || "");
        if (desc) desc.value = String(p.description || "");
        if (qty) qty.value = String(p.qty || 1);
        setRowUnit(tr, p.unit, p.unit_short);
        if (cost) cost.value = (p.cost != null) ? String(p.cost) : "";

        // If the customer overrides part selling price, ignore the price stored
        // in the preset and let the markup auto-fill recompute it from cost.
        const overridePartPrice = !!(currentPricing && currentPricing.override_part_selling_price);
        const effectivePresetPrice = overridePartPrice ? null : p.price;
        if (price) price.value = (effectivePresetPrice != null) ? String(effectivePresetPrice) : "";

        if (effectivePresetPrice != null) {
          tr.dataset.priceManuallyEdited = "1";
          delete tr.dataset.priceAutofilled;
        } else {
          delete tr.dataset.priceManuallyEdited;
          delete tr.dataset.priceAutofilled;
        }

        setOneTimePartRow(tr, !p.part_id);
        updatePartCostEditableState(tr);

        // ── core charge ──
        const coreCharge = (p.core_has_charge && Number.isFinite(toNum(p.core_cost)))
          ? Math.max(0, round2(toNum(p.core_cost)))
          : 0;
        const coreInput = tr.querySelector(".part-core-charge");
        tr.dataset.coreChargeBase = String(coreCharge);
        if (coreInput) coreInput.value = isCoreChargeEnabled(tr) ? String(coreCharge) : "0";

        const lineCell = tr.querySelector(".part-line-total");
        if (lineCell) {
          const toggleWrapper = lineCell.querySelector(".part-core-toggle-wrapper");
          if (toggleWrapper) {
            toggleWrapper.style.display = (Number.isFinite(coreCharge) && coreCharge > 0) ? "flex" : "none";
          }
        }
        syncCoreChargeFromToggle(tr);

        // ── misc charges ──
        const miscCharge = (p.misc_has_charge && Array.isArray(p.misc_charges))
          ? Math.max(0, round2(p.misc_charges.reduce((sum, ch) => sum + (toNum(ch?.price) || 0), 0)))
          : 0;
        const miscInput = tr.querySelector(".part-misc-charge");
        if (miscInput) miscInput.value = String(miscCharge);

        const miscItems = (Array.isArray(p.misc_charges) ? p.misc_charges : [])
          .map((ch) => ({
            description: String(ch?.description || "").trim(),
            price: Number.isFinite(toNum(ch?.price)) ? round2(toNum(ch.price)) : null,
            taxable: ch?.taxable !== false,
          }))
          .filter((x) => x.description);

        if (miscItems.length > 0) {
          const firstRow = tbody.querySelector("tr.parts-row");
          const firstMiscInput = firstRow ? firstRow.querySelector(".part-misc-charge-description") : null;
          if (firstMiscInput) {
            const rows = Array.from(tbody.querySelectorAll("tr.parts-row"));
            const rowIndex = rows.indexOf(tr);
            const existingItems = getMiscItemsArray(firstRow);
            const itemsToKeep = existingItems.filter(item =>
              item.manual === true || item.partIndex !== rowIndex
            );
            const rowQty = Number(qty?.value || 1) || 1;
            const autoItemsForThisRow = miscItems.map(item => ({
              ...item,
              quantity: rowQty,
              partIndex: rowIndex,
            }));
            firstMiscInput.value = JSON.stringify([...itemsToKeep, ...autoItemsForThisRow]);

            let baseline = [];
            try {
              baseline = JSON.parse(firstRow.dataset.autoMiscItemsBaseline || "[]")
                .filter(item => item.partIndex !== rowIndex);
            } catch {}
            const baselineItems = miscItems.map(item => ({
              description: item.description,
              price: item.price,
              quantity: 1,
              partIndex: rowIndex,
              manual: false,
            }));
            firstRow.dataset.autoMiscItemsBaseline = JSON.stringify([...baseline, ...baselineItems]);
          }
          const miscDescriptionInput = tr.querySelector(".part-misc-charge-description");
          if (miscDescriptionInput && tr !== tbody.querySelector("tr.parts-row")) {
            miscDescriptionInput.value = "";
            delete tr.dataset.autoMiscItemsBaseline;
          }
        }

        setRowChargesMeta(tr);
      });

      // Add empty row at end
      const allRows = Array.from(tbody.querySelectorAll("tr.parts-row"));
      tbody.appendChild(makePartsRow(laborIdx, allRows.length));

      // Renumber
      renumberBlock(blockEl, laborIdx);

      // Render misc charges table so rows are visible
      renderMiscChargesTable(blockEl);
    }

    recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
    toast("Preset applied", "success");
  }

  // ---------------- customer/unit ----------------
  function hasSelect2() {
    return !!(window.jQuery && window.jQuery.fn && typeof window.jQuery.fn.select2 === "function");
  }

  function getSelectPlaceholder(selectEl, fallback) {
    if (!selectEl) return fallback || "-- Select --";
    const customPlaceholder = String(selectEl.dataset.selectPlaceholder || "").trim();
    if (customPlaceholder) return customPlaceholder;
    const firstOption = selectEl.options && selectEl.options.length > 0
      ? String(selectEl.options[0].textContent || "").trim()
      : "";
    return firstOption || fallback || "-- Select --";
  }

  function rebuildEnhancedSelect(selectEl) {
    if (!selectEl || !hasSelect2()) return;

    const $select = window.jQuery(selectEl);
    const currentValue = String(selectEl.value || "");
    const placeholder = getSelectPlaceholder(selectEl);
    const isDisabled = !!selectEl.disabled;

    if ($select.data("select2")) {
      $select.off(".woSelect2");
      $select.select2("destroy");
    }

    $select.select2({
      width: "100%",
      placeholder,
      minimumResultsForSearch: 0,
      dropdownCssClass: "ss-work-order-select2-dropdown",
      selectionCssClass: "ss-work-order-select2-selection",
    });

    $select.val(currentValue);
    $select.prop("disabled", isDisabled);
    $select.trigger("change.select2");

    $select.on("select2:open.woSelect2", function () {
      const searchField = document.querySelector(".select2-container--open .select2-search__field");
      if (searchField) {
        searchField.setAttribute("placeholder", "Search...");
      }
    });

    $select.on("select2:select.woSelect2 select2:clear.woSelect2", function () {
      selectEl.dispatchEvent(new Event("change", { bubbles: true }));
    });
  }

  function syncEnhancedSelect(selectEl) {
    if (!selectEl || !hasSelect2()) return;
    const $select = window.jQuery(selectEl);
    if (!$select.data("select2")) {
      rebuildEnhancedSelect(selectEl);
      return;
    }

    $select.prop("disabled", !!selectEl.disabled);
    $select.trigger("change.select2");
  }

  function setSelectDisabled(selectEl, disabled) {
    if (!selectEl) return;
    selectEl.disabled = !!disabled;
    syncEnhancedSelect(selectEl);
  }

  function setSelectValue(selectEl, value) {
    if (!selectEl) return;
    selectEl.value = String(value || "");
    syncEnhancedSelect(selectEl);
  }

  function setSelectOptions(selectEl, items, placeholder) {
    if (!selectEl) return;
    selectEl.dataset.selectPlaceholder = placeholder || "-- Select --";
    selectEl.innerHTML = "";

    const ph = document.createElement("option");
    ph.value = "";
    ph.textContent = placeholder || "-- Select --";
    selectEl.appendChild(ph);

    (items || []).forEach(it => {
      const opt = document.createElement("option");
      opt.value = String(it.id || "");
      opt.textContent = String(it.label || "");
      selectEl.appendChild(opt);
    });

    rebuildEnhancedSelect(selectEl);
  }

  async function fetchUnits(customerId) {
    const url = `/work_orders/api/units?customer_id=${encodeURIComponent(customerId)}`;
    const res = await fetch(url, { headers: { "Accept": "application/json" } });
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data.items) ? data.items : [];
  }

  async function fetchUnitDetails(unitId) {
    const url = `/work_orders/api/unit?id=${encodeURIComponent(unitId)}`;
    const res = await fetch(url, { headers: { "Accept": "application/json" } });
    if (!res.ok) return null;
    const data = await res.json();
    return data.ok && data.item ? data.item : null;
  }

  // ---------------- restore initial data ----------------
  function ensureBlocksCount(blocksContainer, desiredCount) {
    const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
    while (blocks.length < desiredCount) {
      cloneBlock(blocksContainer);
      blocks.push(blocksContainer.querySelectorAll(".wo-labor")[blocks.length]);
    }
    Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((b, idx) => renumberBlock(b, idx));
  }

  function applyInitialDataToUi(blocksContainer, initialBlocks) {
    if (!Array.isArray(initialBlocks) || initialBlocks.length === 0) return;

    ensureBlocksCount(blocksContainer, initialBlocks.length);
    const blockEls = Array.from(blocksContainer.querySelectorAll(".wo-labor"));

    initialBlocks.forEach((b, bIdx) => {
      const el = blockEls[bIdx];
      if (!el) return;

      const ld = el.querySelector(".labor-description");
      const lh = el.querySelector(".labor-hours");
      const lr = el.querySelector(".labor-rate");

      const laborDesc = (b?.labor?.description ?? b?.labor_description ?? "");
      const laborHours = (b?.labor?.hours ?? b?.labor_hours ?? "");
      const laborRate = (b?.labor?.rate_code ?? b?.labor_rate_code ?? "");

      el.dataset.laborId = String(b?.labor_id ?? "");

      if (ld) ld.value = String(laborDesc ?? "");
      if (lh) lh.value = String(laborHours ?? "");
      if (lr) lr.value = String(laborRate ?? "");

      const assignments = normalizeAssignedMechanics(
        b?.labor?.assigned_mechanics ?? b?.assigned_mechanics ?? []
      );
      setLaborAssignments(el, assignments);

      const issueDesc = String(b?.labor?.issue_description ?? b?.issue_description ?? "").trim();
      el.dataset.issueDescription = issueDesc;
      const issueInput = el.querySelector(".labor-issue-description");
      if (issueInput) issueInput.value = issueDesc;

      const tbody = el.querySelector(".partsTbody");
      if (!tbody) return;

      tbody.innerHTML = "";

      const parts = Array.isArray(b?.parts) ? b.parts : [];
      if (parts.length === 0) {
        tbody.appendChild(makePartsRow(bIdx, 0));
        return;
      }

      parts.forEach((p, rIdx) => {
        const tr = makePartsRow(bIdx, rIdx);
        tr.querySelector(".part-number").value = String(p?.part_number ?? "");
        tr.querySelector(".part-id").value = String(p?.part_id ?? "");
        setOneTimePartRow(tr, !!p?.one_time_part);
        tr.querySelector(".part-description").value = String(p?.description ?? "");
        tr.querySelector(".part-qty").value = String(p?.qty ?? "");
        setRowUnit(tr, p?.unit, p?.unit_short);
        tr.querySelector(".part-cost").value = String(p?.cost ?? "");
        updatePartCostEditableState(tr);
        tr.querySelector(".part-price").value = String(p?.price ?? "");
        const coreValue = toNum(p?.core_charge ?? p?.core_cost ?? 0) || 0;
        const coreBaseValue = toNum(p?.core_charge_base);
        const effectiveCoreBase = (Number.isFinite(coreBaseValue) && coreBaseValue > 0)
          ? coreBaseValue
          : coreValue;
        tr.querySelector(".part-core-charge").value = String(coreValue);
        tr.querySelector(".part-misc-charge").value = String(p?.misc_charge ?? 0);
        tr.querySelector(".part-misc-charge-description").value = String(p?.misc_charge_description ?? "");
        tr.dataset.coreChargeBase = String(Number.isFinite(effectiveCoreBase) ? effectiveCoreBase : 0);
        const toggle = tr.querySelector(".part-core-toggle");
        if (toggle) toggle.checked = coreValue > 0;
        syncCoreChargeFromToggle(tr);
        setRowChargesMeta(tr);
        
        // Show toggle only if there's a core charge
        const lineCell = tr.querySelector(".part-line-total");
        if (lineCell) {
          const toggleWrapper = lineCell.querySelector(".part-core-toggle-wrapper");
          if (toggleWrapper && Number.isFinite(effectiveCoreBase) && effectiveCoreBase > 0) {
            toggleWrapper.style.display = "flex";
          } else if (toggleWrapper) {
            toggleWrapper.style.display = "none";
          }
        }
        
        if (String(p?.price ?? "").trim()) tr.dataset.priceAutofilled = "1";
        tbody.appendChild(tr);
      });

      tbody.appendChild(makePartsRow(bIdx, parts.length));
    });

    Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((b, idx) => renumberBlock(b, idx));
    Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((b) => updateLaborAssignSummary(b));
  }

  // ---------------- serialize current UI -> blocks[] ----------------
  function serializeBlocks(blocksContainer) {
    const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
    const out = [];

    blocks.forEach((bEl) => {
      const labor_id = String(bEl.dataset.laborId || "");
      // Новая строка (ещё без labor_id) несёт постоянный client_key.
      if (!labor_id && !bEl.dataset.clientKey) bEl.dataset.clientKey = newClientKey();
      const client_key = labor_id ? "" : String(bEl.dataset.clientKey || "");
      const labor_description = String(bEl.querySelector(".labor-description")?.value || "").trim();
      const labor_hours = String(bEl.querySelector(".labor-hours")?.value || "").trim();
      const labor_rate_code = String(bEl.querySelector(".labor-rate")?.value || "").trim();
      const labor_full_total = round2(parseMoneyText(bEl.querySelector(".laborFullTotalDisplay")?.textContent || "0"));
      const assigned_mechanics = getLaborAssignments(bEl);

      const parts = [];
      const rows = Array.from(bEl.querySelectorAll("tbody.partsTbody tr.parts-row"));
      rows.forEach((tr) => {
        const part_number = String(tr.querySelector(".part-number")?.value || "").trim();
        const part_id = String(tr.querySelector(".part-id")?.value || "").trim();
        const one_time_part = isOneTimePartRow(tr);
        const description = String(tr.querySelector(".part-description")?.value || "").trim();
        const qty = String(tr.querySelector(".part-qty")?.value || "").trim();
        const unit = String(tr.querySelector(".part-unit")?.value || "").trim();
        const cost = String(tr.querySelector(".part-cost")?.value || "").trim();
        const price = String(tr.querySelector(".part-price")?.value || "").trim();
        const coreCharge = String(tr.querySelector(".part-core-charge")?.value || "").trim();
        const miscCharge = String(tr.querySelector(".part-misc-charge")?.value || "").trim();
        const miscChargeDescription = String(tr.querySelector(".part-misc-charge-description")?.value || "").trim();

        const qtyNum = toNum(qty);
        const costNum = toNum(cost);
        const priceNum = toNum(price);
        const coreNum = toNum(coreCharge);
        const miscNum = toNum(miscCharge);
        const hasManualFields = !!(part_number || part_id || description || miscChargeDescription);
        const hasPositiveValues = (
          (Number.isFinite(qtyNum) && qtyNum > 0)
          || (Number.isFinite(costNum) && costNum > 0)
          || (Number.isFinite(priceNum) && priceNum > 0)
          || (Number.isFinite(coreNum) && coreNum > 0)
          || (Number.isFinite(miscNum) && miscNum > 0)
        );
        if (!hasManualFields && !hasPositiveValues) return;

        parts.push({
          part_id,
          one_time_part,
          part_number,
          description,
          unit,
          qty: qty === "" ? 0 : Number(qty),
          cost: cost === "" ? 0 : Number(cost),
          price: price === "" ? 0 : Number(price),
          core_charge: coreCharge === "" ? 0 : Number(coreCharge),
          misc_charge: miscCharge === "" ? 0 : Number(miscCharge),
          misc_charge_description: miscChargeDescription,
        });
      });

      out.push({
        labor_id,
        ...(client_key ? { client_key } : {}),
        labor_description,
        labor_hours: labor_hours === "" ? 0 : Number(labor_hours),
        // Менеджер сам правил часы этого блока: сервер зафиксирует их как
        // ручные; без флага часы tracked-строк авторитетны из базы.
        hours_edited: !!bEl.dataset.hoursEdited,
        labor_rate_code,
        labor_full_total,
        assigned_mechanics,
        issue_description: String(bEl.dataset.issueDescription || bEl.querySelector(".labor-issue-description")?.value || ""),
        parts,
      });
    });

    return out;
  }

  // ---------------- API ----------------
  // Ошибка запроса: message — человекочитаемый текст для toast (сервер кладёт
  // его в message, машинный код — в error); code/status/data — обработчикам
  // (например, 409 concurrent_update).
  function apiRequestError(res, data, fallback) {
    const err = new Error(String((data && (data.message || data.error)) || fallback));
    err.status = res ? res.status : 0;
    err.code = String((data && data.error) || "");
    err.data = (data && typeof data === "object") ? data : {};
    return err;
  }

  async function apiPostJson(url, body) {
    let res;
    try {
      res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify(body || {}),
      });
    } catch {
      // Запрос не дошёл / ответ потерян (сеть).
      throw apiRequestError(null, { error: "network", message: "Network error — check the connection." }, "");
    }

    let data = null;
    try { data = await res.json(); } catch { data = null; }

    if (!res.ok) {
      throw apiRequestError(res, data, `Request failed (${res.status})`);
    }

    // Many of our endpoints return HTTP 200 with {ok:false, error:"..."} on
    // application-level failures. Treat that as an error so callers don't
    // silently report success while nothing was persisted.
    if (data && typeof data === "object" && data.ok === false) {
      throw apiRequestError(res, data, "Request failed.");
    }

    return data;
  }

  // Ключ новой строки работы (client_key): ставится один раз и живёт на
  // блоке до получения labor_id. Повтор Save после потерянного ответа сервер
  // узнаёт по нему и не создаёт вторую такую же работу.
  function newClientKey() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    } catch { /* небезопасный контекст — ниже запасной вариант */ }
    return "ck-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 12) +
      Math.random().toString(36).slice(2, 12);
  }

  // ---------------- Save: итог и база слияния (чистые функции) ----------------
  // Без DOM — их поведение проверяет node-модель в tests/test_wo_details_js.py.

  // Что делать странице после успешного Save:
  //   "stay"   — форму меняли, пока Save был в полёте: эти правки на странице,
  //              но не сохранены, перезагрузка стёрла бы их — остаёмся в правке;
  //   "reload" — сервер слил чужие правки (форма их не показывает) или
  //              вызывающий перечитывает страницу (Save as Estimate / Convert):
  //              итог Save показываем уже после перезагрузки;
  //   "done"   — итог показываем на месте.
  function afterSaveAction(opts) {
    const o = opts || {};
    if (o.editedDuringSave) return "stay";
    if (o.merged || o.reloadAfter) return "reload";
    return "done";
  }

  // Итогу Save нужно окно со списком, а не тост: есть заметки слияния,
  // предупреждения или несохранённые правки.
  function summaryNeedsDialog(info) {
    const has = (arr) => Array.isArray(arr) && arr.some((x) => String(x == null ? "" : x).trim() !== "");
    return !!info && (has(info.notes) || has(info.warnings) || !!info.pending);
  }

  // Итог Save, сохранённый перед перезагрузкой (sessionStorage), или null:
  // его нет, он битый или старше 10 минут (вкладку вернули к этому WO много
  // позже — старый итог только запутал бы).
  function parseStashedSummary(raw, nowMs) {
    const ttlMs = 10 * 60 * 1000;
    if (typeof raw !== "string" || !raw) return null;
    let info = null;
    try { info = JSON.parse(raw); } catch { return null; }
    if (!info || typeof info !== "object" || Array.isArray(info)) return null;
    const at = Number(info.at);
    if (Number.isFinite(at) && at > 0 && Number(nowMs) - at > ttlMs) return null;
    return info;
  }

  // Окно итога закрыли сами (OK, Esc, крестик, клик мимо) — итог больше не
  // нужен. Окно, вытесненное другим SweetAlert (результат без dismiss), итог
  // не «прочитало»: он покажется при следующей загрузке страницы.
  function summaryWasAcknowledged(result) {
    if (!result || typeof result !== "object") return true;
    return !!(result.isConfirmed || result.isDenied || result.dismiss);
  }

  // Страница ушла из paid (Unpaid / удалили последний платёж), а базы для
  // слияния у неё нет (view_id пуст: сервер не записал вьюху оплаченного WO).
  // Save с такой страницы ничего не удалял бы (консервативное слияние) —
  // её надо перечитать: рендер открытого WO даст свою load-вьюху.
  // canSave — человек вообще может сохранить WO с этой страницы.
  function leftPaidWithoutBase(prevStatus, newStatus, viewId, canSave) {
    return !!canSave && String(prevStatus || "") === "paid" && String(newStatus || "") !== "paid" && !viewId;
  }

  // view_id из ответа записи в обход Save (Describe issue, правка часов):
  // сервер вывел из нашей вьюхи новую, уже с этой записью. Пустой — вывести
  // не смог (вьюха не нашлась), остаётся прежняя.
  function nextEditViewId(currentId, responseViewId) {
    return (typeof responseViewId === "string" && responseViewId) ? responseViewId : String(currentId || "");
  }

  // Флаг ручных часов блока хранит номер правки. После Save его снимаем,
  // только если часы не правили ещё раз, пока Save был в полёте.
  function hoursFlagSaved(flagAtSend, flagNow) {
    return String(flagAtSend || "") === String(flagNow || "");
  }

  // Открыт диалог SweetAlert (не тост): итог Save, подтверждение… Live-опрос
  // в это время ничего не решает — перезагрузка или тост закрыли бы его.
  function swalDialogOpen(swal) {
    if (!swal || typeof swal.isVisible !== "function" || !swal.isVisible()) return false;
    const popup = typeof swal.getPopup === "function" ? swal.getPopup() : null;
    return !(popup && popup.classList && popup.classList.contains("swal2-toast"));
  }

  // ---------------- UI state ----------------
  function setEditingMode(isEditing, els) {
    const { editor, customerSel, unitSel, addUnitBtn, addLaborBtn, recognizeWoBtn } = els;

    if (!editor) return;

    if (isEditing) {
      editor.style.pointerEvents = "";
      editor.style.opacity = "";
      // При редактировании разрешаем менять customer/unit
      setSelectDisabled(customerSel, false);
      setSelectDisabled(unitSel, false);
      if (addUnitBtn) addUnitBtn.disabled = false;
      if (addLaborBtn) addLaborBtn.disabled = false;
      if (recognizeWoBtn) recognizeWoBtn.disabled = false;
      document.querySelectorAll(".removeLaborBtn").forEach(b => { b.disabled = false; });
    } else {
      editor.style.pointerEvents = "none";
      editor.style.opacity = "0.75";
      setSelectDisabled(customerSel, true);
      setSelectDisabled(unitSel, true);
      if (addUnitBtn) addUnitBtn.disabled = true;
      if (addLaborBtn) addLaborBtn.disabled = true;
      if (recognizeWoBtn) recognizeWoBtn.disabled = true;
      document.querySelectorAll(".removeLaborBtn").forEach(b => { b.disabled = true; });
    }

    // WO attachments block is outside the fieldset — toggle readonly separately
    const woAttBlock = document.getElementById("woAttachmentsBlock");
    if (woAttBlock) {
      if (isEditing) {
        woAttBlock.classList.remove("att-readonly");
      } else {
        woAttBlock.classList.add("att-readonly");
      }
    }
  }

  function setButtonsState(mode, els) {
    // mode: "creating" | "created_locked_open" | "editing_open" | "paid"
    const { createBtn, editBtn, saveBtn, paidBtn, unpaidBtn, emailBtn, downloadPdfBtn, deleteBtn } = els;

    const show = (el, v) => { if (el) el.style.display = v ? "" : "none"; };
    const enable = (el, v) => { if (el) el.disabled = !v; };

    // Keep the create-WO split-button group in sync with the create button visibility.
    const createGroup = document.getElementById("createWorkOrderGroup");
    const createDropdownToggle = document.getElementById("createWorkOrderDropdownToggle");
    const showCreateGroup = (v) => {
      if (createGroup) createGroup.style.display = v ? "" : "none";
      if (createDropdownToggle) createDropdownToggle.disabled = !v;
    };

    // Same for the save split-button group.
    const saveGroup = document.getElementById("saveWorkOrderGroup");
    const saveDropdownToggle = document.getElementById("saveWorkOrderDropdownToggle");
    const showSaveGroup = (v) => {
      if (saveGroup) saveGroup.style.display = v ? "" : "none";
      if (saveDropdownToggle) saveDropdownToggle.disabled = !v;
    };

    if (mode === "creating") {
      showCreateGroup(true);
      showSaveGroup(false);
      show(createBtn, true); enable(createBtn, false);
      if (createBtn) createBtn.textContent = "Creating…";
      show(editBtn, false);
      show(saveBtn, false);
      show(paidBtn, false);
      show(unpaidBtn, false);
      show(emailBtn, false);
      show(downloadPdfBtn, false);
      show(deleteBtn, false);
      return;
    }

    if (mode === "created_locked_open") {
      showCreateGroup(false);
      showSaveGroup(false);
      show(createBtn, false);
      show(editBtn, true); enable(editBtn, true);
      show(saveBtn, false);
      show(paidBtn, true); enable(paidBtn, true);
      show(unpaidBtn, false);
      show(emailBtn, true); enable(emailBtn, true);
      show(downloadPdfBtn, true); enable(downloadPdfBtn, true);
      show(deleteBtn, true); enable(deleteBtn, true);
      return;
    }

    if (mode === "editing_open") {
      showCreateGroup(false);
      showSaveGroup(true);
      show(createBtn, false);
      show(editBtn, false);
      show(saveBtn, true); enable(saveBtn, true);
      show(paidBtn, true); enable(paidBtn, false); // пока редактируем — paid запрещаем
      show(unpaidBtn, false);
      show(emailBtn, true); enable(emailBtn, true);
      show(downloadPdfBtn, true); enable(downloadPdfBtn, true);
      show(deleteBtn, true); enable(deleteBtn, true);
      return;
    }

    if (mode === "paid") {
      showCreateGroup(false);
      showSaveGroup(false);
      show(createBtn, false);
      show(editBtn, false);
      show(saveBtn, false);
      show(paidBtn, false);
      show(unpaidBtn, true); enable(unpaidBtn, true);
      show(emailBtn, true); enable(emailBtn, true);
      show(downloadPdfBtn, true); enable(downloadPdfBtn, true);
      show(deleteBtn, true); enable(deleteBtn, true);
      return;
    }
  }

  // -------- manual misc charges --------
  function getMiscItemsArray(tr) {
    const raw = String(tr.querySelector(".part-misc-charge-description")?.value || "").trim();
    if (!raw) return [];
    try {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed)) return parsed;
    } catch { }
    return [];
  }

  function saveMiscItemsArray(tr, items) {
    const input = tr.querySelector(".part-misc-charge-description");
    if (!input) return;
    input.value = JSON.stringify(items || []);
  }

  function addMiscChargeToRow(tr, description, quantity, price, taxable) {
    const desc = String(description || "").trim();
    const qty = Number(quantity || 1);
    const prc = toNum(price);
    if (!desc || !Number.isFinite(qty) || qty <= 0 || !Number.isFinite(prc) || prc < 0) {
      toast("Description, Quantity > 0, and valid price are required.");
      return false;
    }

    const items = getMiscItemsArray(tr);
    items.push({
      description: desc,
      quantity: qty,
      price: round2(prc),
      manual: true,
      taxable: taxable !== false,
    });
    saveMiscItemsArray(tr, items);
    return true;
  }

  function renderMiscChargesTable(blockEl) {
    const wrapEl = blockEl.querySelector(".miscChargesEditWrap");
    const tbody = blockEl.querySelector(".miscChargesTbody");
    if (!wrapEl || !tbody) return;

    const partsTable = blockEl.querySelector("table tbody.partsTbody");
    if (!partsTable) return;
    
    // Get misc items from first row (where all charges are stored)
    const firstRow = partsTable.querySelector("tr.parts-row");
    if (!firstRow) return;
    
    const miscItems = getMiscItemsArray(firstRow);
    
    if (miscItems.length === 0) {
      wrapEl.style.display = "none";
      tbody.innerHTML = "";
      return;
    }

    wrapEl.style.display = "";
    tbody.innerHTML = "";

    miscItems.forEach((item, idx) => {
      const qty = Number(item.quantity || 1);
      const price = Number(item.price || 0);
      const total = round2(qty * price);
      const isManual = item.manual === true;
      const isTaxable = item.taxable !== false;
      
      const row = document.createElement("tr");
      row.dataset.miscIndex = String(idx);
      row.innerHTML = `
        <td>
          <input type="text" class="form-control form-control-sm misc-desc-input" value="${escapeText(item.description)}" placeholder="Description">
        </td>
        <td>
          <input type="number" class="form-control form-control-sm misc-qty-input" value="${qty}" step="1" min="0" max="999999" placeholder="Qty">
        </td>
        <td>
          <input type="number" class="form-control form-control-sm misc-price-input" value="${price}" step="0.01" min="0" max="999999" placeholder="Price">
        </td>
        <td class="text-center align-middle">
          <input type="checkbox" class="form-check-input misc-taxable-input" ${isTaxable ? "checked" : ""} title="Taxable">
        </td>
        <td class="misc-total-display align-middle" style="font-weight: 500;">$${money(total)}</td>
        <td>
          <button type="button" class="btn btn-sm btn-outline-danger misc-delete-btn" title="Delete">&times;</button>
        </td>
      `;
      tbody.appendChild(row);
    });
  }

  function updateMiscChargeInRow(tr, index, newDesc, newQty, newPrice) {
    const blockEl = tr.closest(".wo-labor");
    if (!blockEl) return false;
    
    const desc = String(newDesc || "").trim();
    const qty = Number(newQty || 0);
    const price = toNum(newPrice);
    
    // Allow qty>=0 and valid price>=0
    if (!desc || !Number.isFinite(qty) || qty < 0 || !Number.isFinite(price) || price < 0) {
      return false;
    }
    
    // Update in first row (where all charges are stored)
    const tbody = blockEl.querySelector(".partsTbody");
    const firstRow = tbody.querySelector("tr.parts-row");
    if (!firstRow) return false;
    
    const items = getMiscItemsArray(firstRow);
    if (index < 0 || index >= items.length) return false;
    
    items[index].description = desc;
    items[index].quantity = qty;
    items[index].price = round2(price);
    saveMiscItemsArray(firstRow, items);
    return true;
  }

  function removeMiscChargeFromRow(tr, index) {
    const blockEl = tr.closest(".wo-labor");
    if (!blockEl) return false;
    
    // Remove from first row (where all charges are stored)
    const tbody = blockEl.querySelector(".partsTbody");
    const firstRow = tbody.querySelector("tr.parts-row");
    if (!firstRow) return false;
    
    const items = getMiscItemsArray(firstRow);
    if (index < 0 || index >= items.length) return false;
    
    items.splice(index, 1);
    saveMiscItemsArray(firstRow, items);
    return true;
  }

  // ---------------- init ----------------
  function initWorkOrderDetailsPage() {
    const customersData = readJsonScript("customersData", []);
    const laborRates = readJsonScript("laborRatesData", []);
    const mechanicsData = readJsonScript("mechanicsData", []);
    renderLinkedAppointments(readJsonScript("linkedAppointmentsData", []));
    let pricing = readJsonScript("partsPricingRulesData", null);
    currentPricing = pricing;
    const shopSupplyData = readJsonScript("shopSupplyData", { percentage: 0 });
    const salesTaxData = readJsonScript("salesTaxData", { rate: 0, zip_code: "" });
    const coreChargeData = readJsonScript("coreChargeDefaultData", { enabled: true });
    const totalsSnapshot = readJsonScript("workOrderInitialTotalsData", {});
    canEditTimeLogs = !!readJsonScript("woPermissionsData", {}).edit_time_logs;

    // ── Несколько человек правят один WO ──
    // Save сливается на сервере трёхсторонне: base — edit view, с которой
    // страница начала правку (view_id из рендера, дальше — из ответа каждого
    // Save), current — WO в базе, mine — форма. Чужие работы/запчасти,
    // которых форма не видела, не удаляются. labors_rev — известная странице
    // ревизия строк: live-опрос перечитывает страницу, только когда ревизия
    // ушла вперёд не нашими действиями.
    const mergeInfo = readJsonScript("workOrderCreatedData", {}) || {};
    let editViewId = String(mergeInfo.view_id || "");
    let knownLaborsRev = Number(mergeInfo.labors_rev) || 0;
    // Наши записи в полёте (Save, Describe issue, правка часов): live-опрос в
    // это время ревизию не сравнивает — иначе принял бы свой Save за чужой.
    let ownWritesInFlight = 0;
    // Страница уже перезагружается (Save слил чужие правки) — кнопки не трогаем.
    let pageReloading = false;
    function learnLaborsRev(rev) {
      const n = Number(rev);
      if (Number.isFinite(n) && n > knownLaborsRev) knownLaborsRev = n;
    }
    // Запись в обход Save (Describe issue, правка часов) вернула вьюху,
    // выведенную сервером из нашей: следующий Save сливает уже от неё —
    // иначе своя же запись выглядела бы чужой правкой.
    function adoptEditViewId(id) {
      editViewId = nextEditViewId(editViewId, id);
    }
    // Сохранить WO с этой страницы можно с work_orders.edit или .create.
    const woPagePerms = readJsonScript("woPermissionsData", {}) || {};
    const canSaveWo = !!(woPagePerms.edit || woPagePerms.create);

    const shopSupplyPct = toNum(shopSupplyData?.percentage ?? shopSupplyData) || 0;
    currentSalesTaxRate = Math.max(0, toNum(salesTaxData?.rate) || 0);
    coreChargeDefaultEnabled = !!coreChargeData?.enabled;

    // Show a red banner when the auto-pulled tax rate is a state-only estimate
    // (API-Ninjas free tier doesn't expose county/city/special rates).
    // Only show when the customer is taxable AND there is no custom override
    // on this location (source !== "custom").
    const salesTaxStateOnlyWarning = $("salesTaxStateOnlyWarning");
    const salesTaxIsStateOnlyEstimate = !!salesTaxData?.is_state_only_estimate;
    function updateSalesTaxStateOnlyWarning() {
      if (!salesTaxStateOnlyWarning) return;
      const shouldShow = salesTaxIsStateOnlyEstimate && currentCustomerTaxable;
      salesTaxStateOnlyWarning.style.display = shouldShow ? "" : "none";
    }

    const blocksContainer = $("laborsContainer");
    if (!blocksContainer) return;
    const woPageRootMarker = blocksContainer;

    function isWorkOrderPageAlive() {
      return !!(woPageRootMarker && document.body && document.body.contains(woPageRootMarker));
    }

    blocksContainer.querySelectorAll("tr.parts-row").forEach((tr) => {
      const toggle = tr.querySelector(".part-core-toggle");
      if (toggle) toggle.checked = coreChargeDefaultEnabled;
      updatePartCostEditableState(tr);
      syncCoreChargeFromToggle(tr);
    });

    const customerSel = $("customerSelect");
    const unitSel = $("unitSelect");
    const editor = $("workOrderEditor");
    const hint = $("selectHint");

    const customerHidden = $("selectedCustomerHidden");
    const unitHidden = $("selectedUnitHidden");
    const createUnitCustomerHidden = $("createUnitCustomerHidden");

    const woForm = $("workOrderForm");

    const createBtn = $("createWorkOrderBtn");
    const editBtn = $("editWorkOrderBtn");
    const saveBtn = $("saveWorkOrderBtn");
    const paidBtn = $("paidWorkOrderBtn");
    const unpaidBtn = $("unpaidWorkOrderBtn");
    const emailBtn = $("emailWorkOrderBtn");
    const downloadPdfBtn = $("downloadPdfBtn");
    const deleteBtn = $("deleteWorkOrderBtn");

    const addLaborBtn = $("addLaborBtn");
    const recognizeWoBtn = $("recognizeWoBtn");
    const recognizeWoFileInput = $("recognizeWoFileInput");
    const addUnitBtn = $("addUnitBtn");

    const unitVinInput = $("unitVinInput");
    const unitMakeInput = $("unitMakeInput");
    const unitModelInput = $("unitModelInput");
    const unitYearInput = $("unitYearInput");
    const unitTypeInput = $("unitTypeInput");
    const vinLoadingSpinner = $("vinLoadingSpinner");
    const unitMileageInput = $("unitMileageInput");
    const unitMileageHidden = $("unitMileageHidden");
    let mileageConfirmed = false;
    const workOrderDateInput = $("workOrderDateInput");
    const paymentDateInput = $("paymentDateInput");
    const workOrderDatesBlock = $("workOrderDatesBlock");
    const woMetaCreated = $("woMetaCreated");
    const woMetaPaymentsBody = $("woMetaPaymentsBody");

    const assignMechanicsModal = $("assignMechanicsModal");
    const assignMechanicsTbody = $("assignMechanicsTbody");
    const assignMechanicsEmpty = $("assignMechanicsEmpty");
    const assignMechanicsError = $("assignMechanicsError");
    const assignMechanicsSaveBtn = $("assignMechanicsSaveBtn");

    const els = {
      editor, customerSel, unitSel, addUnitBtn, addLaborBtn, recognizeWoBtn,
      createBtn, editBtn, saveBtn, paidBtn, unpaidBtn, emailBtn, downloadPdfBtn, deleteBtn
    };

    rebuildEnhancedSelect(customerSel);
    rebuildEnhancedSelect(unitSel);

    // Lazy-load full customers list if needed
    (function () {
      var apiUrl = customerSel && customerSel.getAttribute("data-customers-api");
      if (!apiUrl) return; // customers already fully rendered
      var selectedVal = customerSel.value || "";
      var loadingHint = document.getElementById("customerSelectLoading");

      fetch(apiUrl, { method: "GET", headers: { "Accept": "application/json" } })
        .then(function (res) { return res.json(); })
        .then(function (data) {
          if (loadingHint) loadingHint.remove();
          if (!data || !data.ok || !data.customers) return;

          // Update customersData for JS lookups
          var scriptEl = document.getElementById("customersData");
          if (scriptEl) scriptEl.textContent = JSON.stringify(data.customers);
          // Also update the live reference
          customersData.length = 0;
          data.customers.forEach(function (c) { customersData.push(c); });

          // Rebuild dropdown options
          var existingIds = new Set();
          for (var i = 0; i < customerSel.options.length; i++) {
            if (customerSel.options[i].value) existingIds.add(customerSel.options[i].value);
          }
          data.customers.forEach(function (c) {
            if (!existingIds.has(c.id)) {
              var opt = document.createElement("option");
              opt.value = c.id;
              opt.textContent = c.label;
              customerSel.appendChild(opt);
            }
          });

          // Restore value and rebuild Select2
          customerSel.value = selectedVal;
          rebuildEnhancedSelect(customerSel);
          // Refresh customer info block in case the preselected customer
          // was only loaded with a label until now.
          try { renderCustomerInfoBlock(customersData, selectedVal); } catch {}
        })
        .catch(function () {
          if (loadingHint) loadingHint.textContent = "Failed to load customers";
        });
    })();

    let targetAssignBlock = null;

    async function loadWorkOrderTimeline() {
      if (!isCreated || !workOrderId || !workOrderDatesBlock || !woMetaPaymentsBody) return;

      try {
        const res = await fetch(`/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/payments`, {
          method: "GET",
          headers: { "Accept": "application/json" }
        });
        const data = await res.json();
        if (!res.ok || !data || !data.ok) {
          throw new Error((data && (data.error || data.message)) || "Failed to load timeline");
        }

        customerEmail = String(data.customer_email || "").trim();
        customerContacts = Array.isArray(data.customer_contacts) ? data.customer_contacts : [];
        workOrderDatesBlock.style.display = "";
        if (woMetaCreated) {
          woMetaCreated.textContent = data.created_at_label || formatDateLabel(data.created_at);
        }

        const payments = Array.isArray(data.payments) ? data.payments : [];

        // Update payment status label
        var payLabel = document.getElementById("woPaymentStatusLabel");
        if (payLabel) {
          if (!payments.length) payLabel.textContent = "Payments";
          else if (data.status === "paid") payLabel.textContent = "Paid";
          else payLabel.textContent = "Partially Paid";
        }

        if (!payments.length) {
          woMetaPaymentsBody.innerHTML = `<tr><td colspan="5" class="text-center text-muted small py-3">No payments yet.</td></tr>`;
          return;
        }

        woMetaPaymentsBody.innerHTML = payments.map((p) => {
          const pid = String(p.id || "");
          const amount = Number(p.amount || 0);
          const method = String(p.payment_method || "cash");
          const notes = String(p.notes || "");
          const dateLabel = p.payment_date_label || formatDateLabel(p.payment_date || p.created_at);
          return `
            <tr>
              <td>${escapeText(dateLabel)}</td>
              <td class="text-end fw-semibold">$${Number.isFinite(amount) ? amount.toFixed(2) : "0.00"}</td>
              <td>${escapeText(method)}</td>
              <td>${notes ? escapeText(notes) : "-"}</td>
              <td class="text-end">
                <button type="button" class="btn btn-sm btn-outline-secondary js-open-att-modal me-1" data-entity-type="work_order_payment" data-entity-id="${escapeText(pid)}" data-bs-toggle="modal" data-bs-target="#attachmentsModal" title="Attachments"><i class="bi bi-paperclip me-1"></i>Attachments</button>
                <button type="button" class="btn btn-sm btn-outline-secondary js-email-wo-payment-inline me-1" data-payment-id="${escapeText(pid)}">&#9993; Receipt</button>
                <button type="button" class="btn btn-sm btn-outline-danger js-delete-wo-payment-inline" data-payment-id="${escapeText(pid)}">Delete</button>
              </td>
            </tr>
          `;
        }).join("");

        // Re-init sorting for refreshed payments table
        var payTbl = woMetaPaymentsBody.closest("table");
        if (payTbl && window.TableSort) window.TableSort.refresh(payTbl);
      } catch (err) {
        workOrderDatesBlock.style.display = "";
        woMetaPaymentsBody.innerHTML = `<tr><td colspan="5" class="text-danger">Failed to load payment data.</td></tr>`;
      }
    }

    function setAssignError(message) {
      if (!assignMechanicsError) return;
      const text = String(message || "").trim();
      assignMechanicsError.textContent = text;
      assignMechanicsError.style.display = text ? "" : "none";
    }

    function renderAssignMechanicsRows(blockEl) {
      if (!assignMechanicsTbody) return;
      const assigned = getLaborAssignments(blockEl);
      const assignedMap = new Map(assigned.map((a) => [String(a.user_id), a]));

      assignMechanicsTbody.innerHTML = "";

      if (!Array.isArray(mechanicsData) || mechanicsData.length === 0) {
        if (assignMechanicsEmpty) assignMechanicsEmpty.style.display = "";
        if (assignMechanicsSaveBtn) assignMechanicsSaveBtn.disabled = true;
        return;
      }

      if (assignMechanicsEmpty) assignMechanicsEmpty.style.display = "none";
      if (assignMechanicsSaveBtn) assignMechanicsSaveBtn.disabled = false;

      mechanicsData.forEach((m) => {
        const id = String(m?.id || "").trim();
        if (!id) return;

        const existing = assignedMap.get(id);
        const isChecked = !!existing;
        const percent = isChecked
          ? (Number.isFinite(toNum(existing.percent)) ? round2(toNum(existing.percent)) : "")
          : "";

        const tr = document.createElement("tr");
        tr.innerHTML = `
          <td>
            <input type="checkbox" class="form-check-input mechanic-check" data-id="${escapeText(id)}" ${isChecked ? "checked" : ""}>
          </td>
          <td>${escapeText(String(m?.name || ""))}</td>
          <td>${escapeText(String(m?.role || ""))}</td>
          <td>
            <input type="number" class="form-control form-control-sm mechanic-percent" min="0" max="100" step="0.01" value="${escapeText(String(percent))}" ${isChecked ? "" : "disabled"}>
          </td>
        `;
        assignMechanicsTbody.appendChild(tr);
      });

      updateAssignPercentInputs(false);
    }

    function updateAssignPercentInputs(autoDistribute) {
      if (!assignMechanicsTbody) return;

      const rows = Array.from(assignMechanicsTbody.querySelectorAll("tr"));
      const selectedRows = rows.filter((tr) => tr.querySelector(".mechanic-check")?.checked);

      rows.forEach((tr) => {
        const check = tr.querySelector(".mechanic-check");
        const percentInput = tr.querySelector(".mechanic-percent");
        if (!check || !percentInput) return;

        if (!check.checked) {
          percentInput.disabled = true;
          percentInput.value = "";
          return;
        }

        if (selectedRows.length <= 1) {
          percentInput.disabled = true;
          percentInput.value = "";
        } else {
          percentInput.disabled = false;
        }
      });

      if (!autoDistribute || selectedRows.length <= 1) return;

      const totalHundredths = 10000;
      const count = selectedRows.length;
      const base = Math.floor(totalHundredths / count);
      let remainder = totalHundredths - (base * count);

      selectedRows.forEach((tr) => {
        const percentInput = tr.querySelector(".mechanic-percent");
        if (!percentInput) return;
        let valueHundredths = base;
        if (remainder > 0) {
          valueHundredths += 1;
          remainder -= 1;
        }
        percentInput.value = String((valueHundredths / 100).toFixed(2));
      });
    }

    assignMechanicsTbody?.addEventListener("change", function (e) {
      const check = e.target?.closest(".mechanic-check");
      if (!check) return;
      updateAssignPercentInputs(true);
      setAssignError("");
    });

    assignMechanicsTbody?.addEventListener("input", function () {
      setAssignError("");
    });

    let lastVinLookup = "";
    const debouncedVinLookup = debounce(async function () {
      if (!unitVinInput) return;
      const vin = String(unitVinInput.value || "").trim().toUpperCase();
      
      // Update input to uppercase
      if (unitVinInput.value !== vin) {
        unitVinInput.value = vin;
      }
      
      if (vin.length !== 17) {
        console.log("[VIN] Invalid length:", vin.length);
        if (vinLoadingSpinner) vinLoadingSpinner.style.display = "none";
        return;
      }
      
      if (vin === lastVinLookup) {
        console.log("[VIN] Already looked up:", vin);
        return;
      }
      
      lastVinLookup = vin;
      console.log("[VIN] Starting lookup for:", vin);

      // Show loading spinner
      if (vinLoadingSpinner) vinLoadingSpinner.style.display = "block";

      // Visual feedback через CSS-классы (цвета в work_order_details.css,
      // тёмные варианты в theme_dark.css)
      if (unitVinInput) unitVinInput.classList.add("vin-checking");

      const data = await fetchVinDetails(vin);

      // Hide loading spinner
      if (vinLoadingSpinner) vinLoadingSpinner.style.display = "none";

      if (unitVinInput) unitVinInput.classList.remove("vin-checking");

      if (!data) {
        console.warn("[VIN] No data received for:", vin);
        // Show error state
        if (unitVinInput) {
          unitVinInput.classList.add("vin-invalid");
          setTimeout(() => {
            if (unitVinInput) unitVinInput.classList.remove("vin-invalid");
          }, 2000);
        }
        return;
      }

      console.log("[VIN] Autofilling fields with data:", data);
      
      if (unitMakeInput && data.make) {
        unitMakeInput.value = data.make;
        console.log("[VIN] Set Make:", data.make);
      }
      if (unitModelInput && data.model) {
        unitModelInput.value = data.model;
        console.log("[VIN] Set Model:", data.model);
      }
      if (unitYearInput && data.year) {
        unitYearInput.value = data.year;
        console.log("[VIN] Set Year:", data.year);
      }
      if (unitTypeInput && data.type) {
        unitTypeInput.value = data.type;
        console.log("[VIN] Set Type:", data.type);
      }

      if (data.warning) {
        console.warn("[VIN] Decoded with warning:", data.warning, "suggested:", data.suggested_vin);
        vinWarningToast(data.warning, data.suggested_vin);
      }

      // Flash success
      if (unitVinInput) {
        unitVinInput.classList.add("vin-valid");
        setTimeout(() => {
          if (unitVinInput) unitVinInput.classList.remove("vin-valid");
        }, 1500);
      }
    }, 500);

    function setEditorEnabled(enabled) {
      if (editor) {
        editor.disabled = !enabled;
        editor.style.display = enabled ? "" : "none";
      }
      if (hint) hint.style.display = enabled ? "none" : "";
    }

    function refreshEditorGate() {
      // For an already-created WO the editor is always enabled — we don't
      // want the mileage gate to hide it while the value is still being
      // fetched asynchronously.
      if (isCreated) {
        setEditorEnabled(true);
        return;
      }
      const customerId = customerHidden ? String(customerHidden.value || "").trim() : "";
      const unitId = unitHidden ? String(unitHidden.value || "").trim() : "";
      const mv = unitMileageInput ? String(unitMileageInput.value || "").trim() : "";
      const ok = !!customerId && !!unitId && !!mv;
      // Уже заполненные работы/запчасти не прячем: при смене клиента редактор
      // остаётся на экране со всеми данными, скрываем его только пока пустой.
      const keepVisible = ok || editorHasUserContent(blocksContainer);
      setEditorEnabled(keepVisible);
      if (!ok && keepVisible && hint) hint.style.display = "";
      // Keep the Create WO button disabled until everything is set.
      // (Once the WO is created, applyStateFromStatus hides the create button
      // entirely, so we only gate it while still in the pre-create flow.)
      if (!isCreated && createBtn) {
        createBtn.disabled = !ok;
        createBtn.classList.toggle("disabled", !ok);
        createBtn.title = ok ? "" : "Select customer, unit and enter mileage to create the work order.";
      }
      if (hint) {
        if (!customerId) {
          hint.textContent = "Select a customer to continue.";
        } else if (!unitId) {
          hint.textContent = "Select a unit to continue.";
        } else if (!mv) {
          hint.textContent = "Enter the current mileage to continue.";
        }
      }
    }

    function submitCreate(status) {
      if (!woForm) return;

      // ✅ Mileage is REQUIRED before creating WO
      if (unitMileageInput) {
        const mv = String(unitMileageInput.value || "").trim();
        if (!mv) {
          unitMileageInput.focus();
          toast("Please enter the current mileage before creating the work order.");
          return;
        }
      }

      // ✅ перед отправкой формы на create кладём totals_json
      const totals = serializeTotals(blocksContainer);
      upsertHiddenJsonInput(woForm, "totals_json", totals);

      // ✅ optional create status: "in_progress" | "estimate" (смета — без списания склада)
      const rawStatus = String(status || "").toLowerCase();
      const desiredStatus = (rawStatus === "in_progress" || rawStatus === "estimate") ? rawStatus : "";
      let statusInput = woForm.querySelector('input[name="create_status"]');
      if (!statusInput) {
        statusInput = document.createElement("input");
        statusInput.type = "hidden";
        statusInput.name = "create_status";
        woForm.appendChild(statusInput);
      }
      statusInput.value = desiredStatus;

      // ✅ Sync mileage to hidden field before submit
      if (unitMileageInput && unitMileageHidden) {
        unitMileageHidden.value = String(unitMileageInput.value || "").trim();
      }

      if (typeof woForm.requestSubmit === "function") woForm.requestSubmit();
      else woForm.submit();

      setButtonsState("creating", els);
    }

    // create still uses normal form POST
    createBtn?.addEventListener("click", () => submitCreate());
    document.getElementById("createInProgressWorkOrderBtn")?.addEventListener("click", () => submitCreate("in_progress"));
    document.getElementById("createEstimateBtn")?.addEventListener("click", () => submitCreate("estimate"));

    // ---------- Annual Vehicle Inspection ----------
    // Модалка и вся логика — общий модуль static/js/annual_inspection.js
    // (разметка: components/annual_inspection.html). Здесь только префилл
    // из выбранных на странице клиента/юнита.
    async function openAnnualInspectionModal() {
      const customerId = String(customerSel?.value || "").trim();
      const unitId = String(unitSel?.value || "").trim();
      if (!customerId || !unitId) {
        toast("Select a customer and unit first.");
        return;
      }
      if (!window.AnnualInspection) return;

      const customer = findCustomerById(customersData, customerId);
      const unitDetails = await fetchUnitDetails(unitId);

      window.AnnualInspection.open({
        customer_id: customerId,
        unit_id: unitId,
        work_order_id: isCreated && workOrderId ? String(workOrderId) : "",
        carrier: (customer && (customer.company_name || customer.label)) || "",
        address: (customer && customer.address) || "",
        vin: (unitDetails && unitDetails.vin) || "",
        unit_number: (unitDetails && unitDetails.unit_number) || "",
      });
    }

    document.getElementById("createAnnualInspectionBtn")?.addEventListener("click", openAnnualInspectionModal);
    document.getElementById("saveAnnualInspectionMenuBtn")?.addEventListener("click", openAnnualInspectionModal);

    unitVinInput?.addEventListener("input", debouncedVinLookup);
    unitVinInput?.addEventListener("blur", debouncedVinLookup);

    // ---------- restore initial saved data FIRST ----------
    const initialBlocks = readJsonScript("workOrderInitialData", []);
    applyInitialDataToUi(blocksContainer, initialBlocks);

    // wire + totals
    wireBlockEvents(blocksContainer, pricing, laborRates, shopSupplyPct);
    Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((b, idx) => renumberBlock(b, idx));
    recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);

    // ---------- customer authorization badges ----------
    const initialAuthorizations = readJsonScript("workOrderAuthorizationsData", []);
    function _badgeMarkup(status) {
      const s = String(status || "").toLowerCase();
      if (s === "approved") return '<span class="badge bg-success">\u2713 Authorized</span>';
      if (s === "declined") return '<span class="badge bg-danger">\u2715 Declined</span>';
      return "";
    }
    function applyAuthorizationBadges() {
      // Latest record per labor index, plus latest WO-level record.
      const perLabor = new Map(); // idx -> latest record
      let woLatest = null;
      (initialAuthorizations || []).forEach(rec => {
        if (!rec || rec.status === "pending") return;
        const t = rec.responded_at ? Date.parse(rec.responded_at) || 0 : 0;
        if (rec.scope === "labor" && Number.isInteger(rec.labor_index)) {
          const cur = perLabor.get(rec.labor_index);
          if (!cur || t >= (cur._t || 0)) perLabor.set(rec.labor_index, { ...rec, _t: t });
        } else if (rec.scope === "work_order") {
          if (!woLatest || t >= (woLatest._t || 0)) woLatest = { ...rec, _t: t };
        }
      });

      const woBadge = document.getElementById("woAuthBadge");
      if (woBadge) woBadge.innerHTML = woLatest ? _badgeMarkup(woLatest.status) : "";

      Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((blockEl, idx) => {
        const span = blockEl.querySelector(".laborAuthBadge");
        if (!span) return;
        const rec = perLabor.get(idx);
        span.innerHTML = rec ? _badgeMarkup(rec.status) : "";
        if (rec && rec.response_comment) {
          span.title = "Customer comment: " + rec.response_comment;
        } else {
          span.removeAttribute("title");
        }
      });
    }
    applyAuthorizationBadges();

    // ---------- tracked mechanic time (read-only, из wo_time_logs) ----------
    // Время и назначение — одно поле: сводка Mechanics в updateLaborAssignSummary.
    function applyTrackedTime() {
      woTimeSummaryMap = readJsonScript("woTimeSummary", {}) || {};
      const keys = Object.keys(woTimeSummaryMap);
      const seenIds = new Set();
      Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((blockEl) => {
        const laborId = String(blockEl.dataset.laborId || "");
        if (laborId) seenIds.add(laborId);
        updateLaborAssignSummary(blockEl);
      });
      if (!keys.length) return;
      // Логи строк, удалённых из WO: показываем суммарно, чтобы время не «терялось».
      const orphanSeconds = keys
        .filter((k) => !seenIds.has(k))
        .reduce((sum, k) => sum + (Number(woTimeSummaryMap[k]?.total_seconds) || 0), 0);
      if (orphanSeconds > 0) {
        const note = document.createElement("div");
        note.className = "text-muted small mt-2";
        note.textContent = `Tracked on removed labor lines: ${fmtTrackedShort(orphanSeconds)}`;
        blocksContainer.insertAdjacentElement("afterend", note);
      }
    }
    applyTrackedTime();

    // Render misc charges tables for all blocks
    Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach(blockEl => {
      renderMiscChargesTable(blockEl);
    });

    // -------- misc charges table event handlers --------
    blocksContainer.addEventListener("input", function (e) {
      const target = e.target;
      if (target.classList.contains("misc-desc-input") || 
          target.classList.contains("misc-qty-input") || 
          target.classList.contains("misc-price-input")) {
        const row = target.closest("tr");
        if (!row) return;
        const index = Number(row.dataset.miscIndex);
        const blockEl = target.closest(".wo-labor");
        if (!blockEl) return;
        
        const partsTable = blockEl.querySelector("table tbody.partsTbody");
        if (!partsTable) return;
        const firstRow = partsTable.querySelector("tr.parts-row");
        if (!firstRow) return;
        
        const descInput = row.querySelector(".misc-desc-input");
        const qtyInput = row.querySelector(".misc-qty-input");
        const priceInput = row.querySelector(".misc-price-input");
        const totalDisplay = row.querySelector(".misc-total-display");
        
        if (descInput && qtyInput && priceInput) {
          const newDesc = descInput.value;
          const newQty = qtyInput.value;
          const newPrice = priceInput.value;
          
          // Update total display immediately
          const qty = Number(newQty || 0);
          const price = toNum(newPrice);
          if (Number.isFinite(qty) && Number.isFinite(price)) {
            const total = round2(qty * price);
            if (totalDisplay) totalDisplay.textContent = `$${money(total)}`;
          }
          
          // Update data without re-rendering table (just update the hidden field)
          const items = getMiscItemsArray(firstRow);
          if (index >= 0 && index < items.length) {
            const desc = String(newDesc || "").trim();
            const finalQty = Number(newQty || 0);
            const finalPrice = toNum(newPrice);
            
            if (desc && Number.isFinite(finalQty) && finalQty >= 0 && Number.isFinite(finalPrice) && finalPrice >= 0) {
              items[index].description = desc;
              items[index].quantity = finalQty;
              items[index].price = round2(finalPrice);
              saveMiscItemsArray(firstRow, items);
              
              // Recalculate totals
              recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
            }
          }
        }
      }
    });

    // taxable checkbox toggle in misc charges table
    blocksContainer.addEventListener("change", function (e) {
      const target = e.target;
      if (target.classList.contains("misc-taxable-input")) {
        const row = target.closest("tr");
        if (!row) return;
        const index = Number(row.dataset.miscIndex);
        const blockEl = target.closest(".wo-labor");
        if (!blockEl) return;
        const partsTable = blockEl.querySelector("table tbody.partsTbody");
        if (!partsTable) return;
        const firstRow = partsTable.querySelector("tr.parts-row");
        if (!firstRow) return;
        const items = getMiscItemsArray(firstRow);
        if (index >= 0 && index < items.length) {
          items[index].taxable = target.checked;
          saveMiscItemsArray(firstRow, items);
          recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
        }
      }
    });

    blocksContainer.addEventListener("click", function (e) {
      // -------- delete part row --------
      const deletePartBtn = e.target.closest(".delete-part-row");
      if (deletePartBtn) {
        e.preventDefault();
        const row = deletePartBtn.closest("tr.parts-row");
        if (row) {
          const blockEl = row.closest(".wo-labor");
          
          // Remove only auto misc charges for THIS part row (keep manual charges and charges from other parts)
          if (blockEl) {
            const tbody = blockEl.querySelector(".partsTbody");
            const rows = Array.from(tbody.querySelectorAll("tr.parts-row"));
            const rowIndex = rows.indexOf(row);
            
            const firstRow = rows[0];
            if (firstRow && rowIndex >= 0) {
              const miscInput = firstRow.querySelector(".part-misc-charge-description");
              if (miscInput) {
                const items = getMiscItemsArray(firstRow);
                // Keep only: manual items + items from OTHER parts (not this row)
                const filteredItems = items.filter(item => 
                  item.manual === true || item.partIndex !== rowIndex
                );
                saveMiscItemsArray(firstRow, filteredItems);
              }
              
              // Also update baseline (remove auto items for this row)
              try {
                const baseline = JSON.parse(firstRow.dataset.autoMiscItemsBaseline || "[]");
                const filteredBaseline = baseline.filter(item => item.partIndex !== rowIndex);
                firstRow.dataset.autoMiscItemsBaseline = JSON.stringify(filteredBaseline);
              } catch (err) {
                // Ignore parsing errors
              }
              
              // Render the misc charges table (will show remaining charges)
              renderMiscChargesTable(blockEl);
            }
          }
          
          row.remove();
          recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
        }
        return;
      }

      // -------- delete misc charge --------
      const btn = e.target.closest(".misc-delete-btn");
      if (!btn) return;
      
      e.preventDefault();
      const row = btn.closest("tr");
      if (!row) return;
      const index = Number(row.dataset.miscIndex);
      const blockEl = btn.closest(".wo-labor");
      if (!blockEl) return;
      
      const partsTable = blockEl.querySelector("table tbody.partsTbody");
      if (!partsTable) return;
      const firstRow = partsTable.querySelector("tr.parts-row");
      if (!firstRow) return;
      
      if (removeMiscChargeFromRow(firstRow, index)) {
        recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
        renderMiscChargesTable(blockEl);
      }
    });

    // -------- misc charge modal --------
    const miscChargeModal = $("addMiscChargeModal");
    const miscChargeDescInput = $("miscChargeDescInput");
    const miscChargeQtyInput = $("miscChargeQtyInput");
    const miscChargePriceInput = $("miscChargePriceInput");
    const miscChargeTaxableInput = $("miscChargeTaxableInput");
    const miscChargeAddBtn = $("miscChargeAddBtn");
    let targetMiscBlock = null;

    function setupMiscChargeButton(blockDiv) {
      const btn = blockDiv.querySelector("#addMiscChargePartBtn");
      if (!btn) return;
      btn.addEventListener("click", function (e) {
        e.preventDefault();
        targetMiscBlock = blockDiv;
        if (miscChargeDescInput) miscChargeDescInput.value = "";
        if (miscChargeQtyInput) miscChargeQtyInput.value = "1";
        if (miscChargePriceInput) miscChargePriceInput.value = "";
        if (miscChargeTaxableInput) miscChargeTaxableInput.checked = true;

        if (miscChargeModal && window.bootstrap && window.bootstrap.Modal) {
          const modal = window.bootstrap.Modal.getOrCreateInstance(miscChargeModal);
          modal.show();
        }
      });
    }

    Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((block) => {
      setupMiscChargeButton(block);
    });


    miscChargeAddBtn?.addEventListener("click", function () {
      if (!targetMiscBlock) return;

      const partsTable = targetMiscBlock.querySelector("table tbody");
      if (!partsTable) return;
      const tr = partsTable.querySelector("tr.parts-row");
      if (!tr) return;

      const desc = miscChargeDescInput?.value || "";
      const qty = miscChargeQtyInput?.value || "1";
      const price = miscChargePriceInput?.value || "";
      const taxable = miscChargeTaxableInput ? miscChargeTaxableInput.checked : true;

      if (addMiscChargeToRow(tr, desc, qty, price, taxable)) {
        recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
        
        const blockEl = targetMiscBlock;
        renderMiscChargesTable(blockEl);

        if (miscChargeModal && window.bootstrap && window.bootstrap.Modal) {
          const modal = window.bootstrap.Modal.getInstance(miscChargeModal);
          if (modal) modal.hide();
        }

        toast("Misc charge added.");
        targetMiscBlock = null;
      }
    });

    // initial enable state (before create)
    setEditorEnabled(!!(unitSel && String(unitSel.value || "").trim()));
    // Also gate the Create button right away.
    setTimeout(() => { try { refreshEditorGate(); } catch {} }, 0);

    // customer/unit change (только пока НЕ создано)
    customerSel?.addEventListener("change", async function () {
      const customerId = String(customerSel.value || "").trim();
      currentCustomerTaxable = getCustomerTaxable(customersData, customerId);
      const woTaxableToggleEl = $("woTaxableToggle");
      if (woTaxableToggleEl) woTaxableToggleEl.checked = !!currentCustomerTaxable;
      updateSalesTaxStateOnlyWarning();
      if (customerHidden) customerHidden.value = customerId;
      if (createUnitCustomerHidden) createUnitCustomerHidden.value = customerId;
      if (addUnitBtn) addUnitBtn.disabled = !customerId;
      renderCustomerInfoBlock(customersData, customerId);

      const defaultRateCode = getCustomerDefaultLaborRate(customersData, customerId);
      applyDefaultLaborRateToAll(blocksContainer, defaultRateCode, false);

      // Refetch pricing scale for this customer (per-customer scale + override flag).
      try {
        const url = customerId
          ? `/work_orders/api/parts_pricing?customer_id=${encodeURIComponent(customerId)}`
          : `/work_orders/api/parts_pricing`;
        const res = await fetch(url, { headers: { "Accept": "application/json" } });
        if (res.ok) {
          const data = await res.json();
          pricing = data?.pricing || null;
          currentPricing = pricing;
          // If override is on, clear any previously auto-filled prices so they
          // get recomputed from the new scale (preserve user-edited prices).
          const overridePartPrice = !!(currentPricing && currentPricing.override_part_selling_price);
          if (overridePartPrice) {
            blocksContainer.querySelectorAll("tr.parts-row").forEach((tr) => {
              if (tr.dataset.priceManuallyEdited === "1") return;
              const priceInput = tr.querySelector(".part-price");
              if (priceInput) priceInput.value = "";
              delete tr.dataset.priceAutofilled;
            });
          }
        }
      } catch {}

      recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);

      if (unitHidden) unitHidden.value = "";
      if (unitSel) {
        setSelectDisabled(unitSel, !customerId);
        setSelectOptions(unitSel, [], customerId ? "Loading…" : "-- Select unit --");
        setSelectValue(unitSel, "");
      }
      
      // Clear mileage when customer changes
      if (unitMileageInput) { unitMileageInput.value = ""; unitMileageInput.style.color = ""; unitMileageInput.placeholder = "0"; }
      if (unitMileageHidden) unitMileageHidden.value = "";
      mileageConfirmed = false;

      refreshEditorGate();

      if (!customerId || !unitSel) return;
      const units = await fetchUnits(customerId);
      setSelectOptions(unitSel, units, "-- Select unit --");
      setSelectDisabled(unitSel, false);

      if (Array.isArray(units) && units.length === 0) {
        const createUnitModalEl = $("createUnitModal");
        if (createUnitModalEl && window.bootstrap && window.bootstrap.Modal) {
          const modal = window.bootstrap.Modal.getOrCreateInstance(createUnitModalEl);
          modal.show();
        }
      }
    });

    unitSel?.addEventListener("change", async function () {
      const unitId = String(unitSel.value || "").trim();
      if (unitHidden) unitHidden.value = unitId;
      
      // Clear mileage if no unit selected
      if (!unitId) {
        if (unitMileageInput) { unitMileageInput.value = ""; unitMileageInput.style.color = ""; }
        if (unitMileageHidden) unitMileageHidden.value = "";
        mileageConfirmed = false;
        refreshEditorGate();
        return;
      }
      
      // Fetch and display current mileage as a placeholder hint so the
      // user can start typing into an empty input without having to
      // delete the previous value first.
      const unitDetails = await fetchUnitDetails(unitId);
      if (unitDetails) {
        const prevMileage = unitDetails.mileage ? String(unitDetails.mileage) : "";
        if (unitMileageInput) {
          unitMileageInput.value = "";
          unitMileageInput.style.color = "";
          unitMileageInput.placeholder = prevMileage
            ? "Previous: " + prevMileage
            : "0";
        }
        if (unitMileageHidden) unitMileageHidden.value = "";
        mileageConfirmed = false; // user must enter the current mileage
      }
      refreshEditorGate();
    });

    // Update hidden mileage field when user changes the mileage input
    unitMileageInput?.addEventListener("input", function () {
      mileageConfirmed = true;
      unitMileageInput.style.color = "";
      const mileageValue = String(unitMileageInput.value || "").trim();
      if (unitMileageHidden) unitMileageHidden.value = mileageValue;
      refreshEditorGate();
    });

    // dropdown
    const dd = ensureDropdown();

    blocksContainer.addEventListener("click", function (e) {
      const assignBtn = e.target.closest(".laborAssignBtn");
      if (!assignBtn) return;

      const blockEl = assignBtn.closest(".wo-labor");
      if (!blockEl) return;

      targetAssignBlock = blockEl;
      renderAssignMechanicsRows(blockEl);
      setAssignError("");

      if (assignMechanicsModal && window.bootstrap && window.bootstrap.Modal) {
        const modal = window.bootstrap.Modal.getOrCreateInstance(assignMechanicsModal);
        modal.show();
      }
    });

    // ── Add Preset ──
    const addPresetModalEl = $("addPresetModal");
    const presetSelectedId = $("presetSelectedId");
    const presetSelectEl = $("presetSelect");
    const presetApplyBtn = $("presetApplyBtn");

    blocksContainer.addEventListener("click", function (e) {
      const presetBtn = e.target.closest(".laborAddPresetBtn");
      if (!presetBtn) return;
      e.preventDefault();

      const blockEl = presetBtn.closest(".wo-labor");
      if (!blockEl) return;

      presetTargetBlock = blockEl;
      bindPresetSearch(presetSelectEl, presetSelectedId, addPresetModalEl);

      if (addPresetModalEl && window.bootstrap && window.bootstrap.Modal) {
        const modal = window.bootstrap.Modal.getOrCreateInstance(addPresetModalEl);
        // Auto-open Select2 dropdown (focuses its search input) once shown
        const onShown = function () {
          addPresetModalEl.removeEventListener("shown.bs.modal", onShown);
          if (presetSelectEl && hasSelect2()) {
            try { window.jQuery(presetSelectEl).select2("open"); } catch {}
          }
        };
        addPresetModalEl.addEventListener("shown.bs.modal", onShown);
        modal.show();
      }
    });

    presetApplyBtn?.addEventListener("click", function () {
      const pid = presetSelectedId?.value;
      if (!pid || !presetTargetBlock) return;

      applyPresetToBlock(pid, presetTargetBlock, blocksContainer, pricing, laborRates, shopSupplyPct);

      if (addPresetModalEl && window.bootstrap && window.bootstrap.Modal) {
        const modal = window.bootstrap.Modal.getInstance(addPresetModalEl);
        if (modal) modal.hide();
      }
    });

    // ── Transfer WO на другого клиента ──
    const transferWoModalEl = $("transferWoModal");
    const transferCustomerSelect = $("transferCustomerSelect");
    const transferWoSubmitBtn = $("transferWoSubmitBtn");

    function populateTransferCustomers() {
      if (!transferCustomerSelect || !customerSel) return;
      const currentId = String(customerSel.value || "");
      transferCustomerSelect.innerHTML = '<option value=""></option>';
      Array.from(customerSel.options).forEach((opt) => {
        if (!opt.value || opt.value === currentId) return;
        const clone = document.createElement("option");
        clone.value = opt.value;
        clone.textContent = opt.textContent;
        transferCustomerSelect.appendChild(clone);
      });
    }

    transferWoModalEl?.addEventListener("show.bs.modal", function () {
      populateTransferCustomers();
      if (transferWoSubmitBtn) transferWoSubmitBtn.disabled = true;
      if (hasSelect2()) {
        const $sel = window.jQuery(transferCustomerSelect);
        try { $sel.select2("destroy"); } catch {}
        $sel.select2({
          placeholder: "Search customer...",
          allowClear: true,
          width: "100%",
          dropdownParent: window.jQuery(transferWoModalEl),
        });
        $sel.off(".woTransfer").on("change.woTransfer", function () {
          if (transferWoSubmitBtn) transferWoSubmitBtn.disabled = !transferCustomerSelect.value;
        });
      } else {
        transferCustomerSelect?.addEventListener("change", function () {
          if (transferWoSubmitBtn) transferWoSubmitBtn.disabled = !transferCustomerSelect.value;
        });
      }
    });

    transferWoSubmitBtn?.addEventListener("click", async function () {
      const targetId = String(transferCustomerSelect?.value || "").trim();
      if (!targetId || !workOrderId) return;

      const targetLabel = transferCustomerSelect.selectedOptions?.[0]?.textContent || "the selected customer";
      const transferMsg = `Transfer this work order (and its unit) to ${targetLabel.trim()}? Labor rates and part prices will be recalculated for the new customer.`;
      const confirmed = window.appConfirm
        ? await window.appConfirm(transferMsg)
        : window.confirm(transferMsg);
      if (!confirmed) return;

      transferWoSubmitBtn.disabled = true;
      try {
        const res = await fetch(`/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/transfer`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify({ customer_id: targetId }),
        });
        const data = await res.json();
        if (!res.ok || !data || !data.ok) {
          throw new Error((data && data.error) || "Transfer failed");
        }
        toast("Work order transferred", "success");
        window.location.reload();
      } catch (err) {
        toast(err.message || "Transfer failed", "error");
        transferWoSubmitBtn.disabled = false;
      }
    });

    // ── Правка фактических часов механиков (work_orders.edit_time_logs) ──
    const woTimeLogsModalEl = $("woTimeLogsModal");
    const woTimeLogsBody = $("woTimeLogsBody");
    const woTimeLogsSaveBtn = $("woTimeLogsSaveBtn");
    const woTimeLogsLaborLabel = $("woTimeLogsLaborLabel");
    let timeLogsLaborId = "";
    // Сессию удалили: часы/назначения WO пересчитаны на сервере. Вне режима
    // правки показываем их перезагрузкой после закрытия окна (в режиме
    // правки — нет: перезагрузка стёрла бы несохранённые правки формы;
    // Save сольёт свежие часы сам).
    let timeLogsChanged = false;
    woTimeLogsModalEl?.addEventListener("hidden.bs.modal", function () {
      if (!timeLogsChanged) return;
      timeLogsChanged = false;
      if (!isEditingNow()) liveReload();
    });

    function fmtSessionStart(iso) {
      if (!iso) return "-";
      const d = new Date(iso);
      if (Number.isNaN(d.getTime())) return "-";
      return new Intl.DateTimeFormat("en-US", {
        timeZone: APP_TIMEZONE,
        month: "2-digit", day: "2-digit", year: "numeric",
        hour: "2-digit", minute: "2-digit",
      }).format(d);
    }

    function renderTimeLogRows(sessions) {
      if (!woTimeLogsBody) return;
      const escText = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => (
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
      ));
      if (!sessions.length) {
        woTimeLogsBody.innerHTML = `<tr><td colspan="4" class="text-center text-muted small py-3">No time sessions on this labor line yet.</td></tr>`;
        return;
      }
      woTimeLogsBody.innerHTML = sessions.map((s) => {
        if (s.running) {
          return `<tr>
            <td>${escText(s.user_name || "—")}</td>
            <td class="small">${escText(fmtSessionStart(s.started_at))}</td>
            <td colspan="2"><span class="badge text-bg-danger">Running</span>
              <span class="text-muted small ms-1">stop the timer to edit</span></td>
          </tr>`;
        }
        const secs = Math.max(0, Number(s.seconds) || 0);
        const h = Math.floor(secs / 3600);
        const m = Math.round((secs % 3600) / 60);
        return `<tr data-log-id="${escText(s.id)}" data-orig-seconds="${secs}">
          <td>${escText(s.user_name || "—")}${s.edited ? ' <span class="badge text-bg-warning ms-1" title="Duration was edited manually">edited</span>' : ""}</td>
          <td class="small">${escText(fmtSessionStart(s.started_at))}</td>
          <td>
            <div class="d-flex align-items-center gap-1">
              <input type="number" class="form-control form-control-sm text-end wo-time-log-hours" min="0" step="1" value="${h}" style="width:70px;"> <span class="small text-muted">h</span>
              <input type="number" class="form-control form-control-sm text-end wo-time-log-minutes" min="0" max="59" step="1" value="${m}" style="width:70px;"> <span class="small text-muted">m</span>
            </div>
          </td>
          <td class="text-end">
            <button type="button" class="btn btn-sm btn-outline-danger woTimeLogDeleteBtn" title="Delete this session">&times;</button>
          </td>
        </tr>`;
      }).join("");
    }

    async function loadTimeLogs() {
      if (!workOrderId || !timeLogsLaborId) return;
      const res = await fetch(
        `/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/time_logs?labor_id=${encodeURIComponent(timeLogsLaborId)}`,
        { headers: { "Accept": "application/json" } }
      );
      const data = await res.json();
      if (!res.ok || !data || !data.ok) {
        throw new Error((data && data.error) || "Failed to load time sessions");
      }
      renderTimeLogRows(data.sessions || []);
    }

    blocksContainer.addEventListener("click", async function (e) {
      const btn = e.target.closest(".laborTimeEditBtn");
      if (!btn) return;
      e.preventDefault();

      const blockEl = btn.closest(".wo-labor");
      timeLogsLaborId = String(blockEl?.dataset.laborId || "");
      if (!timeLogsLaborId || !woTimeLogsModalEl) return;

      if (woTimeLogsLaborLabel) {
        const desc = String(blockEl.querySelector(".labor-description")?.value || "").trim();
        woTimeLogsLaborLabel.textContent = desc ? `— ${desc}` : "";
      }

      try {
        await loadTimeLogs();
      } catch (err) {
        toast(err.message || "Failed to load time sessions", "error");
        return;
      }
      if (window.bootstrap && window.bootstrap.Modal) {
        window.bootstrap.Modal.getOrCreateInstance(woTimeLogsModalEl).show();
      }
    });

    woTimeLogsBody?.addEventListener("click", async function (e) {
      const delBtn = e.target.closest(".woTimeLogDeleteBtn");
      if (!delBtn) return;
      const tr = delBtn.closest("tr");
      const logId = String(tr?.dataset.logId || "");
      if (!logId) return;

      const confirmed = window.appConfirm
        ? await window.appConfirm("Delete this time session? The mechanic's tracked hours will decrease.")
        : window.confirm("Delete this time session? The mechanic's tracked hours will decrease.");
      if (!confirmed) return;

      delBtn.disabled = true;
      ownWritesInFlight += 1;
      try {
        // view_id — база страницы: сервер выводит из неё новую вьюху со
        // свежими часами строки (иначе Save принял бы их за чужую правку).
        const res = await fetch(`/work_orders/api/time_logs/${encodeURIComponent(logId)}/delete`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify({ view_id: editViewId }),
        });
        const data = await res.json();
        if (!res.ok || !data || !data.ok) {
          throw new Error((data && (data.message || data.error)) || "Failed to delete session");
        }
        // Пересчёт часов этим удалением — наша правка, не чужая.
        learnLaborsRev(data.labors_rev);
        adoptEditViewId(data.view_id);
        timeLogsChanged = true;
        await loadTimeLogs();
        toast("Session deleted", "success");
      } catch (err) {
        toast(err.message || "Failed to delete session", "error");
        delBtn.disabled = false;
      } finally {
        ownWritesInFlight = Math.max(0, ownWritesInFlight - 1);
      }
    });

    woTimeLogsSaveBtn?.addEventListener("click", async function () {
      if (!woTimeLogsBody) return;
      const changes = [];
      Array.from(woTimeLogsBody.querySelectorAll("tr[data-log-id]")).forEach((tr) => {
        const h = Math.max(0, parseInt(tr.querySelector(".wo-time-log-hours")?.value || "0", 10) || 0);
        const m = Math.max(0, parseInt(tr.querySelector(".wo-time-log-minutes")?.value || "0", 10) || 0);
        const seconds = h * 3600 + m * 60;
        const orig = parseInt(tr.dataset.origSeconds || "0", 10) || 0;
        // Сохранённая длительность держит и секунды исходной сессии —
        // сравниваем в минутах, чтобы не слать «правки» от одного округления.
        if (Math.round(seconds / 60) === Math.round(orig / 60)) return;
        changes.push({ id: String(tr.dataset.logId || ""), seconds });
      });

      if (!changes.length) {
        toast("Nothing changed", "info");
        return;
      }
      if (changes.some((c) => c.seconds <= 0)) {
        toast("Duration must be greater than 0 — use the delete button to remove a session.", "warning");
        return;
      }

      woTimeLogsSaveBtn.disabled = true;
      ownWritesInFlight += 1;
      try {
        for (const change of changes) {
          // view_id — текущая база страницы (после предыдущей правки цикла —
          // уже выведенная из неё): цепочка вьюх идёт за каждой записью.
          const res = await fetch(`/work_orders/api/time_logs/${encodeURIComponent(change.id)}/update`, {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: JSON.stringify({ seconds: change.seconds, view_id: editViewId }),
          });
          const data = await res.json();
          if (!res.ok || !data || !data.ok) {
            throw new Error((data && (data.message || data.error)) || "Failed to update session");
          }
          // Пересчёт часов этой правкой — наша правка, не чужая.
          learnLaborsRev(data.labors_rev);
          adoptEditViewId(data.view_id);
          timeLogsChanged = true;
        }
        if (isEditingNow()) {
          // Режим правки: перезагрузка стёрла бы несохранённые правки формы.
          // Свежие часы tracked-строк сервер сольёт при Save сам.
          timeLogsChanged = false;
          if (window.bootstrap && window.bootstrap.Modal && woTimeLogsModalEl) {
            window.bootstrap.Modal.getOrCreateInstance(woTimeLogsModalEl).hide();
          }
          woTimeLogsSaveBtn.disabled = false;
          toast("Hours updated. Save the work order to see the recalculated labor hours.", "success");
          return;
        }
        toast("Hours updated", "success");
        // Производные поля WO (часы, назначения, totals) пересчитаны на
        // сервере — перезагружаем страницу, чтобы показать свежие данные.
        timeLogsChanged = false;
        window.location.reload();
      } catch (err) {
        toast(err.message || "Failed to update hours", "error");
        woTimeLogsSaveBtn.disabled = false;
      } finally {
        ownWritesInFlight = Math.max(0, ownWritesInFlight - 1);
      }
    });

    assignMechanicsSaveBtn?.addEventListener("click", function () {
      if (!targetAssignBlock || !assignMechanicsTbody) return;

      const rows = Array.from(assignMechanicsTbody.querySelectorAll("tr"));
      const selected = [];
      rows.forEach((tr) => {
        const check = tr.querySelector(".mechanic-check");
        if (!check || !check.checked) return;

        const id = String(check.dataset.id || "").trim();
        if (!id) return;

        const mechanic = Array.isArray(mechanicsData)
          ? mechanicsData.find((m) => String(m?.id || "") === id)
          : null;
        if (!mechanic) return;

        const percentInput = tr.querySelector(".mechanic-percent");
        const percent = toNum(percentInput?.value);
        selected.push({
          user_id: id,
          name: String(mechanic?.name || "").trim(),
          role: String(mechanic?.role || "").trim(),
          percent: Number.isFinite(percent) ? round2(percent) : 0,
        });
      });

      if (selected.length > 1) {
        const hasZero = selected.some((x) => !Number.isFinite(x.percent) || x.percent <= 0);
        if (hasZero) {
          setAssignError("For multiple mechanics, each percent must be greater than 0.");
          return;
        }
        const sum = round2(selected.reduce((acc, x) => acc + x.percent, 0));
        if (Math.abs(sum - 100) > 0.01) {
          setAssignError("For multiple mechanics, total percent must equal 100.");
          return;
        }
      }

      if (selected.length === 1 && (!Number.isFinite(selected[0].percent) || selected[0].percent <= 0)) {
        selected[0].percent = 100;
      }

      setLaborAssignments(targetAssignBlock, selected);

      if (assignMechanicsModal && window.bootstrap && window.bootstrap.Modal) {
        const modal = window.bootstrap.Modal.getInstance(assignMechanicsModal);
        if (modal) modal.hide();
      }
    });

    dd.addEventListener("mousedown", function (e) {
      const itemEl = e.target.closest(".parts-dd-item");
      if (!itemEl) return;
      e.preventDefault();

      const idx = Number(itemEl.dataset.idx);
      const it = dd._items?.[idx];
      const tr = dd._targetRow;
      const blockEl = dd._targetBlock;
      if (!it || !tr || !blockEl) return;

      if (it.__one_time_part) {
        fillRowAsOneTimePart(tr, dd._targetInput?.value || "");
      } else {
        fillRowFromPart(tr, it);
      }
      hideDropdown(dd);
      recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
      renderMiscChargesTable(blockEl);
    });

    document.addEventListener("click", function (e) {
      if (!isWorkOrderPageAlive()) return;
      if (dd.style.display === "none") return;
      if (e.target.closest("#partsSearchDropdown")) return;
      hideDropdown(dd);
    });

    document.addEventListener("scroll", function () {
      if (!isWorkOrderPageAlive()) return;
      if (dd.style.display !== "none") hideDropdown(dd);
    }, { passive: true });

    function triggerPartsSearch(target) {
      if (!(target instanceof HTMLInputElement)) return;
      if (!(target.classList.contains("part-number") || target.classList.contains("part-description"))) return;

      const tr = target.closest("tr.parts-row");
      const blockEl = target.closest(".wo-labor");
      if (!tr || !blockEl) return;

      if (isOneTimePartRow(tr)) {
        hideDropdown(dd);
        return;
      }

      debouncedSearch(dd, target, tr, blockEl);
    }

    // bind search on inputs (part-number / part-description)
    blocksContainer.addEventListener("focusin", function (e) {
      const target = e.target;
      triggerPartsSearch(target);
    }, { passive: true });

    blocksContainer.addEventListener("input", function (e) {
      const target = e.target;
      triggerPartsSearch(target);
    });

    addLaborBtn?.addEventListener("click", function () {
      const cloned = cloneBlock(blocksContainer);
      setupMiscChargeButton(cloned);
      Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((b, idx) => renumberBlock(b, idx));

      const customerId = String(customerSel?.value || "").trim();
      const defaultRateCode = getCustomerDefaultLaborRate(customersData, customerId);
      applyDefaultLaborRateToBlock(cloned, defaultRateCode, true);

      recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);

      // Re-init attachments for the new labor block
      if (typeof window.AttachmentsInit === "function") {
        window.AttachmentsInit();
      }
    });

    // Mirror "+ Add Labor" button at the bottom of the labor list
    const addLaborBottomBtn = $("addLaborBottomBtn");
    addLaborBottomBtn?.addEventListener("click", function () {
      const cloned = cloneBlock(blocksContainer);
      setupMiscChargeButton(cloned);
      Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((b, idx) => renumberBlock(b, idx));

      const customerId = String(customerSel?.value || "").trim();
      const defaultRateCode = getCustomerDefaultLaborRate(customersData, customerId);
      applyDefaultLaborRateToBlock(cloned, defaultRateCode, true);

      recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);

      if (typeof window.AttachmentsInit === "function") {
        window.AttachmentsInit();
      }

      // Scroll the new labor block into view so the user sees what was added.
      try {
        cloned?.scrollIntoView({ behavior: "smooth", block: "center" });
      } catch {}
    });

    // ---------- Recognize handwritten Work Order via AI ----------
    function setRecognizeWoLoading(isLoading) {
      if (!recognizeWoBtn) return;
      const lbl = recognizeWoBtn.querySelector(".recognize-wo-label");
      const sp = recognizeWoBtn.querySelector(".recognize-wo-spinner");
      if (lbl) lbl.style.display = isLoading ? "none" : "";
      if (sp) sp.style.display = isLoading ? "" : "none";
      recognizeWoBtn.disabled = isLoading;
    }

    // Holds the raw parser response so the Apply handler can read it back.
    let recognizedWoData = null;
    // Holds the original handwritten WO file (PDF/image) so we can attach it
    // to the work order automatically once it's created.
    let lastRecognizedWoFile = null;
    const PENDING_RECOGNIZED_KEY = "pendingRecognizedWoUpload";

    function escapeHtml(s) {
      return String(s == null ? "" : s)
        .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
    }

    function renderRecognizeWoReview(parsedLabors, previewUrls) {
      const body = $("recognizeWoReviewBody");
      const empty = $("recognizeWoEmpty");
      const previewBox = $("recognizeWoPreview");
      if (!body) return;
      body.innerHTML = "";

      // Render the original page(s) on the left.
      if (previewBox) {
        if (Array.isArray(previewUrls) && previewUrls.length) {
          previewBox.innerHTML = previewUrls.map(u =>
            `<img src="${escapeHtml(u)}" alt="page" class="img-fluid mb-2 rounded border bg-white" />`
          ).join("");
        } else {
          previewBox.innerHTML = `<div class="text-muted small">No preview.</div>`;
        }
      }

      if (!Array.isArray(parsedLabors) || parsedLabors.length === 0) {
        if (empty) empty.style.display = "";
        return;
      }
      if (empty) empty.style.display = "none";

      parsedLabors.forEach((labor, lIdx) => {
        const card = document.createElement("div");
        card.className = "card mb-3";
        card.dataset.laborIndex = String(lIdx);

        const desc = labor?.labor_description || "";
        const hours = (labor?.labor_hours ?? 0);

        let partsHtml = "";
        const parts = Array.isArray(labor?.parts) ? labor.parts : [];
        if (parts.length === 0) {
          partsHtml = `<div class="text-muted small">No parts recognized for this labor.</div>`;
        } else {
          partsHtml = parts.map((p, pIdx) => {
            const cands = Array.isArray(p.candidates) ? p.candidates : [];
            const top = cands[0] || null;
            // Initial state: AI top suggestion preselected (if any), otherwise
            // we show the written PN + description as a manual entry.
            const initialPicked = top
              ? {
                  part_id: top.part_id,
                  part_number: top.part_number,
                  description: top.description,
                  cost: top.average_cost || 0,
                  price: top.has_selling_price ? (top.selling_price || 0) : 0,
                  core_charge: top.core_has_charge ? (top.core_cost || 0) : 0,
                  reason: top.reason || "",
                  score: top.score || 0,
                  is_manual: false,
                  __full_part: {
                    id: top.part_id,
                    part_number: top.part_number,
                    description: top.description,
                    average_cost: top.average_cost || 0,
                    has_selling_price: !!top.has_selling_price,
                    selling_price: top.selling_price || 0,
                    in_stock: top.in_stock || 0,
                    do_not_track_inventory: !!top.do_not_track_inventory,
                    core_has_charge: !!top.core_has_charge,
                    core_cost: top.core_cost || 0,
                    misc_has_charge: !!top.misc_has_charge,
                    misc_charges: Array.isArray(top.misc_charges) ? top.misc_charges : [],
                    unit: top.unit || "each",
                    unit_short: top.unit_short || "",
                  },
                }
              : {
                  part_id: "",
                  part_number: p.written_part_number || "",
                  description: p.written_description || "",
                  cost: 0, price: 0, core_charge: 0,
                  reason: "manual", score: 0, is_manual: true,
                };

            const writtenInfo = `
              <div class="small text-muted">Written: <code>${escapeHtml(p.written_part_number || "—")}</code> ·
                ${escapeHtml(p.written_description || "—")}</div>
            `;

            const pickedHtml = renderPickedPartHtml(initialPicked);

            const suggestionsHtml = cands.length
              ? cands.map(c => {
                  const stockNote = c.do_not_track_inventory ? "" : ` · stock: ${c.in_stock}`;
                  const priceNote = c.has_selling_price ? ` · $${(c.selling_price || 0).toFixed(2)}` : "";
                  return `
                    <button type="button" class="list-group-item list-group-item-action recognize-wo-suggestion-btn"
                            data-cand='${escapeHtml(JSON.stringify(c))}'>
                      <span class="badge bg-secondary me-2">${c.score}</span>
                      <code>${escapeHtml(c.part_number)}</code> — ${escapeHtml(c.description)}${priceNote}${stockNote}
                      <span class="text-muted small ms-1">${escapeHtml(c.reason || "")}</span>
                    </button>`;
                }).join("")
              : `<div class="list-group-item text-muted small">No AI suggestions.</div>`;

            return `
              <div class="border rounded p-2 mb-2 recognize-wo-part-row" data-part-index="${pIdx}">
                ${writtenInfo}
                <div class="d-flex align-items-center gap-2 mt-1">
                  <input type="number" class="form-control form-control-sm recognize-wo-qty"
                         style="max-width:80px;" value="${escapeHtml(p.qty || 1)}" min="1" step="1" title="Qty">
                  <div class="recognize-wo-picked-box flex-grow-1">${pickedHtml}</div>
                  <button type="button" class="btn btn-sm btn-outline-danger recognize-wo-skip-btn" title="Skip this part">×</button>
                </div>
                <div class="mt-2 recognize-wo-search-wrap" style="position:relative;">
                  <input type="text" class="form-control form-control-sm recognize-wo-search"
                         placeholder="Search catalog by PN or description (min 3 chars)…">
                  <div class="list-group recognize-wo-search-results"
                       style="position:absolute; z-index:1080; width:100%; max-height:240px; overflow:auto; display:none;"></div>
                </div>
                <details class="mt-2">
                  <summary class="small text-muted">AI suggestions (${cands.length})</summary>
                  <div class="list-group list-group-flush mt-1">${suggestionsHtml}</div>
                </details>
              </div>
            `;
          }).join("");
        }

        card.innerHTML = `
          <div class="card-body">
            <div class="row g-2 mb-3">
              <div class="col-md-9">
                <label class="form-label small fw-semibold mb-1">Labor ${lIdx + 1} — Description</label>
                <input type="text" class="form-control form-control-sm recognize-wo-labor-desc" value="${escapeHtml(desc)}">
              </div>
              <div class="col-md-3">
                <label class="form-label small fw-semibold mb-1">Hours</label>
                <input type="number" class="form-control form-control-sm recognize-wo-labor-hours" value="${escapeHtml(hours)}" step="0.25" min="0">
              </div>
            </div>
            ${partsHtml}
          </div>
        `;
        body.appendChild(card);
      });

      attachRecognizeWoHandlers(body);
    }

    function renderPickedPartHtml(picked) {
      if (!picked || (!picked.part_number && !picked.description)) {
        return `<span class="text-muted small">— Skipped —</span>`;
      }
      const tag = picked.is_manual
        ? `<span class="badge bg-warning text-dark me-1">manual</span>`
        : `<span class="badge bg-success me-1">DB</span>`;
      const priceNote = picked.price ? ` · $${Number(picked.price).toFixed(2)}` : "";
      return `
        ${tag}
        <code>${escapeHtml(picked.part_number || "—")}</code>
        — ${escapeHtml(picked.description || "—")}${priceNote}
      `;
    }

    function attachRecognizeWoHandlers(body) {
      // Click an AI suggestion -> apply to the picked box.
      body.querySelectorAll(".recognize-wo-suggestion-btn").forEach(btn => {
        btn.addEventListener("click", () => {
          let c = null;
          try { c = JSON.parse(btn.dataset.cand || "null"); } catch {}
          if (!c) return;
          const row = btn.closest(".recognize-wo-part-row");
          applyPickToRow(row, {
            part_id: c.part_id,
            part_number: c.part_number,
            description: c.description,
            cost: c.average_cost || 0,
            price: c.has_selling_price ? (c.selling_price || 0) : 0,
            core_charge: c.core_has_charge ? (c.core_cost || 0) : 0,
            reason: c.reason || "",
            score: c.score || 0,
            is_manual: false,
            // Full DB part info — used by applyReviewedLaborsToUi to replay
            // fillRowFromPart so core/misc charges fill into the WO row.
            __full_part: {
              id: c.part_id,
              part_number: c.part_number,
              description: c.description,
              average_cost: c.average_cost || 0,
              has_selling_price: !!c.has_selling_price,
              selling_price: c.selling_price || 0,
              in_stock: c.in_stock || 0,
              do_not_track_inventory: !!c.do_not_track_inventory,
              core_has_charge: !!c.core_has_charge,
              core_cost: c.core_cost || 0,
              misc_has_charge: !!c.misc_has_charge,
              misc_charges: Array.isArray(c.misc_charges) ? c.misc_charges : [],
              unit: c.unit || "each",
              unit_short: c.unit_short || "",
            },
          });
        });
      });

      // Skip button.
      body.querySelectorAll(".recognize-wo-skip-btn").forEach(btn => {
        btn.addEventListener("click", () => {
          const row = btn.closest(".recognize-wo-part-row");
          applyPickToRow(row, null);
        });
      });

      // Live catalog search per row.
      body.querySelectorAll(".recognize-wo-search").forEach(input => {
        const wrap = input.closest(".recognize-wo-search-wrap");
        const resultsBox = wrap.querySelector(".recognize-wo-search-results");
        let timer = null;
        let lastQuery = "";

        const hide = () => { resultsBox.style.display = "none"; resultsBox.innerHTML = ""; };

        input.addEventListener("input", () => {
          const q = input.value.trim();
          if (q === lastQuery) return;
          lastQuery = q;
          if (timer) clearTimeout(timer);
          if (q.length < 3) { hide(); return; }
          timer = setTimeout(async () => {
            try {
              const r = await fetch(`/work_orders/api/parts/search?q=${encodeURIComponent(q)}&limit=25`);
              const d = await r.json();
              const items = (d && d.items) || [];
              if (!items.length) {
                resultsBox.innerHTML = `<div class="list-group-item text-muted small">No matches.</div>`;
                resultsBox.style.display = "";
                return;
              }
              resultsBox.innerHTML = items.map(it => {
                const stockNote = it.do_not_track_inventory ? "" : ` · stock: ${it.in_stock || 0}`;
                const priceNote = it.has_selling_price ? ` · $${(it.selling_price || 0).toFixed(2)}` : "";
                return `<button type="button" class="list-group-item list-group-item-action recognize-wo-search-item"
                          data-item='${escapeHtml(JSON.stringify(it))}'>
                          <code>${escapeHtml(it.part_number || "")}</code> — ${escapeHtml(it.description || "")}${priceNote}${stockNote}
                        </button>`;
              }).join("");
              resultsBox.style.display = "";
              resultsBox.querySelectorAll(".recognize-wo-search-item").forEach(btn => {
                btn.addEventListener("click", () => {
                  let it = null;
                  try { it = JSON.parse(btn.dataset.item || "null"); } catch {}
                  if (!it) return;
                  const row = btn.closest(".recognize-wo-part-row");
                  applyPickToRow(row, {
                    part_id: it.id || it._id || "",
                    part_number: it.part_number || "",
                    description: it.description || "",
                    cost: Number(it.average_cost) || 0,
                    price: it.has_selling_price ? (Number(it.selling_price) || 0) : 0,
                    core_charge: it.core_has_charge ? (Number(it.core_cost) || 0) : 0,
                    reason: "search pick",
                    score: 100,
                    is_manual: false,
                    __full_part: {
                      id: it.id || it._id || "",
                      part_number: it.part_number || "",
                      description: it.description || "",
                      average_cost: Number(it.average_cost) || 0,
                      has_selling_price: !!it.has_selling_price,
                      selling_price: Number(it.selling_price) || 0,
                      in_stock: Number(it.in_stock) || 0,
                      do_not_track_inventory: !!it.do_not_track_inventory,
                      core_has_charge: !!it.core_has_charge,
                      core_cost: Number(it.core_cost) || 0,
                      misc_has_charge: !!it.misc_has_charge,
                      misc_charges: Array.isArray(it.misc_charges) ? it.misc_charges : [],
                      unit: it.unit || "each",
                      unit_short: it.unit_short || "",
                    },
                  });
                  input.value = "";
                  lastQuery = "";
                  hide();
                });
              });
            } catch {
              hide();
            }
          }, 250);
        });

        input.addEventListener("blur", () => setTimeout(hide, 200));
      });
    }

    function applyPickToRow(row, picked) {
      if (!row) return;
      const pickedJson = picked ? JSON.stringify(picked) : "";
      row.dataset.picked = pickedJson;
      const box = row.querySelector(".recognize-wo-picked-box");
      if (box) {
        if (picked === null) {
          box.innerHTML = `<span class="text-muted small">— Skipped —</span>`;
        } else {
          box.innerHTML = renderPickedPartHtml(picked);
        }
      }
    }

    // After rendering, store the initial picked state on each row.dataset.
    function seedInitialPicks(body) {
      body.querySelectorAll(".recognize-wo-part-row").forEach((row) => {
        const lIdx = Number(row.closest(".card[data-labor-index]")?.dataset.laborIndex);
        const pIdx = Number(row.dataset.partIndex);
        const sourcePart = recognizedWoData?.labors?.[lIdx]?.parts?.[pIdx] || {};
        const cands = Array.isArray(sourcePart.candidates) ? sourcePart.candidates : [];
        const top = cands[0] || null;
        const picked = top
          ? {
              part_id: top.part_id,
              part_number: top.part_number,
              description: top.description,
              cost: top.average_cost || 0,
              price: top.has_selling_price ? (top.selling_price || 0) : 0,
              core_charge: top.core_has_charge ? (top.core_cost || 0) : 0,
              reason: top.reason || "",
              score: top.score || 0,
              is_manual: false,
              __full_part: {
                id: top.part_id,
                part_number: top.part_number,
                description: top.description,
                average_cost: top.average_cost || 0,
                has_selling_price: !!top.has_selling_price,
                selling_price: top.selling_price || 0,
                in_stock: top.in_stock || 0,
                do_not_track_inventory: !!top.do_not_track_inventory,
                core_has_charge: !!top.core_has_charge,
                core_cost: top.core_cost || 0,
                misc_has_charge: !!top.misc_has_charge,
                misc_charges: Array.isArray(top.misc_charges) ? top.misc_charges : [],
                unit: top.unit || "each",
                unit_short: top.unit_short || "",
              },
            }
          : {
              part_id: "",
              part_number: sourcePart.written_part_number || "",
              description: sourcePart.written_description || "",
              cost: 0, price: 0, core_charge: 0,
              reason: "manual", score: 0, is_manual: true,
            };
        row.dataset.picked = JSON.stringify(picked);
      });
    }

    function collectReviewedLabors() {
      const body = $("recognizeWoReviewBody");
      if (!body) return [];
      const customerId = String(customerSel?.value || "").trim();
      const defaultRateCode = getCustomerDefaultLaborRate(customersData, customerId);

      const cards = Array.from(body.querySelectorAll(".card[data-labor-index]"));
      const out = [];
      cards.forEach((card) => {
        const labor_description = String(card.querySelector(".recognize-wo-labor-desc")?.value || "").trim();
        const labor_hours = Number(card.querySelector(".recognize-wo-labor-hours")?.value || 0) || 0;

        const parts = [];
        const rows = Array.from(card.querySelectorAll(".recognize-wo-part-row"));
        rows.forEach((row) => {
          const qty = Number(row.querySelector(".recognize-wo-qty")?.value || 1) || 1;
          let picked = null;
          try { picked = row.dataset.picked ? JSON.parse(row.dataset.picked) : null; } catch {}
          if (!picked) return;  // skipped

          if (!picked.part_number && !picked.description) return;

          parts.push({
            part_id: picked.part_id || "",
            one_time_part: false,
            part_number: picked.part_number || "",
            description: picked.description || "",
            qty,
            cost: Number(picked.cost) || 0,
            price: Number(picked.price) || 0,
            core_charge: Number(picked.core_charge) || 0,
            misc_charge: 0,
            misc_charge_description: "",
            __full_part: picked.__full_part || null,
          });
        });

        if (!labor_description && labor_hours <= 0 && parts.length === 0) return;

        out.push({
          labor_description,
          labor_hours,
          labor_rate_code: defaultRateCode || "",
          assigned_mechanics: [],
          parts,
        });
      });
      return out;
    }

    function applyReviewedLaborsToUi(blocks) {
      if (!Array.isArray(blocks) || blocks.length === 0) {
        toast("Nothing to apply.", "error");
        return;
      }

      // Reset existing blocks: keep only the first one (as a template for cloneBlock),
      // wipe its content, and remove all other blocks. Then applyInitialDataToUi
      // will clone block 0 as needed and fill in everything.
      const allBlocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
      for (let i = allBlocks.length - 1; i >= 1; i--) {
        allBlocks[i].remove();
      }
      const firstBlock = blocksContainer.querySelector(".wo-labor");
      if (firstBlock) {
        firstBlock.querySelectorAll("input").forEach(i => { i.value = ""; });
        firstBlock.querySelectorAll(".labor-assignments-json").forEach(i => { i.value = "[]"; });
        delete firstBlock.dataset.issueDescription;
        firstBlock.querySelectorAll(".laborAssignSummary").forEach(el => {
          el.textContent = "Mechanics: —";
        });
        const tbody = firstBlock.querySelector(".partsTbody");
        if (tbody) {
          tbody.innerHTML = "";
          tbody.appendChild(makePartsRow(0, 0));
        }
      }

      applyInitialDataToUi(blocksContainer, blocks);

      // Replay full part data through fillRowFromPart so core/misc charges,
      // selling-price flags, and per-block misc-charge JSON get populated
      // exactly like a manual catalog pick would.
      const blockEls = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
      blocks.forEach((b, bIdx) => {
        const blockEl = blockEls[bIdx];
        if (!blockEl) return;
        const tbody = blockEl.querySelector(".partsTbody");
        if (!tbody) return;
        const rowEls = Array.from(tbody.querySelectorAll("tr.parts-row"));
        (b.parts || []).forEach((p, rIdx) => {
          const tr = rowEls[rIdx];
          if (!tr) return;
          const fp = p.__full_part;
          if (fp && fp.id) {
            const qtyVal = Number(p.qty) || 1;
            fillRowFromPart(tr, fp);
            const qInput = tr.querySelector(".part-qty");
            if (qInput) qInput.value = String(qtyVal);
          }
        });
      });

      Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((blockEl) => {
        setupMiscChargeButton(blockEl);
        renderMiscChargesTable(blockEl);
      });
      if (typeof window.AttachmentsInit === "function") {
        window.AttachmentsInit();
      }

      recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);

      const totalParts = blocks.reduce((s, b) => s + (b.parts?.length || 0), 0);
      toast(`Applied ${blocks.length} labor(s) and ${totalParts} part(s).`, "success");
    }

    if (recognizeWoBtn && recognizeWoFileInput) {
      recognizeWoBtn.addEventListener("click", function () {
        if (recognizeWoBtn.disabled) return;
        recognizeWoFileInput.value = "";
        recognizeWoFileInput.click();
      });

      recognizeWoFileInput.addEventListener("change", async function () {
        const file = recognizeWoFileInput.files && recognizeWoFileInput.files[0];
        if (!file) return;

        // Remember the original file for later attachment to the WO.
        lastRecognizedWoFile = file;

        setRecognizeWoLoading(true);
        try {
          const fd = new FormData();
          fd.append("file", file);

          const res = await fetch("/work_orders/api/parse-handwritten", {
            method: "POST",
            body: fd,
          });
          let data = null;
          try { data = await res.json(); } catch { data = null; }

          if (!res.ok || !data || !data.ok) {
            const msg = (data && (data.error || data.message)) || `Recognition failed (${res.status})`;
            throw new Error(msg);
          }

          recognizedWoData = data;
          renderRecognizeWoReview(data.labors || [], data.preview_image_urls || []);
          const _body = $("recognizeWoReviewBody");
          if (_body) seedInitialPicks(_body);

          const modalEl = $("recognizeWoModal");
          if (modalEl && window.bootstrap && window.bootstrap.Modal) {
            const m = window.bootstrap.Modal.getOrCreateInstance(modalEl);
            m.show();
          }
        } catch (err) {
          toast(err.message || "Failed to recognize work order.", "error");
        } finally {
          setRecognizeWoLoading(false);
          recognizeWoFileInput.value = "";
        }
      });

      const applyBtn = $("recognizeWoApplyBtn");
      applyBtn?.addEventListener("click", function () {
        const blocks = collectReviewedLabors();
        applyReviewedLaborsToUi(blocks);

        // Persist the original recognized document into WO attachments.
        // If WO is already created — upload right away. Otherwise stash the
        // file in sessionStorage so we can upload after the create-form
        // submit reloads the page with a fresh workOrderId.
        if (lastRecognizedWoFile) {
          if (isCreated && workOrderId) {
            uploadRecognizedFileToWo(lastRecognizedWoFile, workOrderId);
          } else {
            stashRecognizedFile(lastRecognizedWoFile);
          }
        }

        const modalEl = $("recognizeWoModal");
        if (modalEl && window.bootstrap && window.bootstrap.Modal) {
          const m = window.bootstrap.Modal.getOrCreateInstance(modalEl);
          m.hide();
        }
      });
    }

    async function uploadRecognizedFileToWo(file, woId) {
      try {
        const fd = new FormData();
        fd.append("entity_type", "work_order");
        fd.append("entity_id", String(woId));
        fd.append("files", file, file.name || "recognized_work_order");
        const res = await fetch("/attachments/api/upload", { method: "POST", body: fd });
        const data = await res.json().catch(() => null);
        if (res.ok && data && data.ok) {
          if (typeof window.AttachmentsInit === "function") window.AttachmentsInit();
        } else {
          toast("Failed to attach the recognized file to the work order.", "error");
        }
      } catch {
        toast("Failed to attach the recognized file to the work order.", "error");
      }
    }

    function stashRecognizedFile(file) {
      try {
        const reader = new FileReader();
        reader.onload = function () {
          try {
            sessionStorage.setItem(PENDING_RECOGNIZED_KEY, JSON.stringify({
              name: file.name || "recognized_work_order",
              type: file.type || "application/octet-stream",
              dataUrl: reader.result,
            }));
          } catch {}
        };
        reader.readAsDataURL(file);
      } catch {}
    }

    function dataUrlToFile(dataUrl, name, type) {
      const comma = dataUrl.indexOf(",");
      const b64 = dataUrl.slice(comma + 1);
      const bin = atob(b64);
      const len = bin.length;
      const buf = new Uint8Array(len);
      for (let i = 0; i < len; i++) buf[i] = bin.charCodeAt(i);
      return new File([buf], name, { type: type || "application/octet-stream" });
    }

    async function flushPendingRecognizedUpload() {
      if (!isCreated || !workOrderId) return;
      let stash = null;
      try {
        const raw = sessionStorage.getItem(PENDING_RECOGNIZED_KEY);
        if (!raw) return;
        stash = JSON.parse(raw);
      } catch { return; }
      if (!stash || !stash.dataUrl) {
        try { sessionStorage.removeItem(PENDING_RECOGNIZED_KEY); } catch {}
        return;
      }
      try {
        const file = dataUrlToFile(stash.dataUrl, stash.name, stash.type);
        await uploadRecognizedFileToWo(file, workOrderId);
      } finally {
        try { sessionStorage.removeItem(PENDING_RECOGNIZED_KEY); } catch {}
      }
    }

    // ---------- created/paid state ----------
    let workOrderId = "";
    let workOrderStatus = "open"; // "open" | "paid"
    let isCreated = false;
    let customerEmail = "";
    // Механик нажал done: страница сразу в режиме правки, Save подписан Confirm.
    let mechanicDone = false;

    const createdInfo = readJsonScript("workOrderCreatedData", { created: false, id: "", status: "open" });
    if (createdInfo && createdInfo.created && createdInfo.id) {
      isCreated = true;
      workOrderId = String(createdInfo.id);
      workOrderStatus = String(createdInfo.status || "open").trim().toLowerCase();
      mechanicDone = !!createdInfo.mechanic_done;
      // If a recognized handwritten WO was waiting for the create to finish,
      // attach it now to this freshly-created work order.
      try { flushPendingRecognizedUpload(); } catch {}
    }

    function applyStateFromStatus() {
      if (!isCreated) {
        // до create: только create, форма активна по unit
        setButtonsState("created_locked_open", els); // не показываем
        const createGroup = document.getElementById("createWorkOrderGroup");
        const createDropdownToggle = document.getElementById("createWorkOrderDropdownToggle");
        if (createGroup) createGroup.style.display = "";
        if (createBtn) { createBtn.style.display = ""; createBtn.disabled = false; createBtn.textContent = "Create Work Order"; }
        if (createDropdownToggle) createDropdownToggle.disabled = false;
        if (editBtn) editBtn.style.display = "none";
        if (saveBtn) saveBtn.style.display = "none";
        if (paidBtn) paidBtn.style.display = "none";
        if (unpaidBtn) unpaidBtn.style.display = "none";
        if (deleteBtn) deleteBtn.style.display = "none";
        return;
      }

      // created: customer/unit больше не меняем
      setSelectDisabled(customerSel, true);
      setSelectDisabled(unitSel, true);
      if (addUnitBtn) addUnitBtn.disabled = true;

      if (workOrderStatus === "paid") {
        setEditingMode(false, els);
        setButtonsState("paid", els);
      } else if (mechanicDone) {
        // Механик закончил — менеджеру не нужен лишний клик Edit:
        // поля сразу редактируемы, Confirm сохраняет и закрывает ревью.
        setEditingMode(true, els);
        setButtonsState("editing_open", els);
        if (saveBtn) saveBtn.textContent = "Confirm";
      } else {
        setEditingMode(false, els);
        setButtonsState("created_locked_open", els);
      }
    }

    // edit -> enable
    editBtn?.addEventListener("click", function () {
      if (!isCreated || !workOrderId) return;
      if (workOrderStatus === "paid") return;

      setEditingMode(true, els);
      setButtonsState("editing_open", els);
    });

    // Все кнопки сохранения (Save/Confirm, стрелка выпадашки, Save In
    // Progress, Save as Estimate, Convert) выключены, пока Save в полёте:
    // второй клик не уходит вторым запросом.
    let saveInFlight = false;
    const saveActionButtons = [
      saveBtn,
      $("saveWorkOrderDropdownToggle"),
      $("saveInProgressWorkOrderBtn"),
      $("saveAsEstimateBtn"),
      $("convertEstimateBtn"),
    ].filter(Boolean);

    function setSaveButtonsBusy(busy) {
      saveActionButtons.forEach((b) => { b.disabled = !!busy; });
      if (!saveBtn) return;
      if (busy) {
        saveBtn.dataset.idleLabel = saveBtn.textContent;
        saveBtn.textContent = "Saving…";
      } else if (saveBtn.dataset.idleLabel !== undefined) {
        // Подпись могла смениться по итогам Save (Confirm → Save) — не трогаем.
        if (saveBtn.textContent === "Saving…") saveBtn.textContent = saveBtn.dataset.idleLabel;
        delete saveBtn.dataset.idleLabel;
      }
    }

    // Пока Save в полёте (и пока после него перезагружается страница), форма
    // не принимает ввод — inert, вид формы не меняется: правка, сделанная в
    // это время, в этот Save уже не попала бы, а перезагрузка стёрла бы её.
    const formBusyEls = [
      editor,
      customerSel ? customerSel.parentElement : null,
      unitSel ? unitSel.closest(".row") : null,
    ].filter(Boolean);
    function setFormBusy(busy) {
      formBusyEls.forEach((el) => {
        el.toggleAttribute("inert", !!busy);
        if (busy) el.setAttribute("aria-busy", "true");
        else el.removeAttribute("aria-busy");
      });
    }

    // Снимок формы в том виде, в каком она уходит в Save. Снимок до запроса
    // и после ответа различаются — форму меняли, пока Save был в полёте
    // (браузер без inert, автоподстановка цены, распознавание WO…).
    function saveFormSnapshot(labors, totals) {
      return JSON.stringify({
        labors,
        totals,
        unit_mileage: unitMileageInput ? String(unitMileageInput.value || "").trim() : "",
        customer_id: String(customerSel?.value || "").trim(),
        unit_id: String(unitSel?.value || "").trim(),
        work_order_date: workOrderDateInput ? String(workOrderDateInput.value || "").trim() : "",
        shop_supply_override: Number.isFinite(shopSupplyManualOverride) ? shopSupplyManualOverride : null,
      });
    }

    // save -> API update labors + totals. true — сохранено.
    // opts.reloadIf(status) — вызывающий перечитывает страницу после Save с
    // этим итоговым статусом (Save as Estimate / Convert): итог Save тогда
    // показывается уже на свежей странице.
    async function saveWorkOrderEdits(saveStatus, opts) {
      if (!isCreated || !workOrderId) return false;
      if (saveInFlight) return false;
      const reloadIf = (opts && typeof opts.reloadIf === "function") ? opts.reloadIf : null;
      saveInFlight = true;
      ownWritesInFlight += 1;
      setSaveButtonsBusy(true);

      try {
        // Блоки на момент отправки: id из ответа ложатся ровно на них, даже
        // если строки успели добавить/удалить, пока запрос был в полёте.
        const sentBlocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
        const labors = serializeBlocks(blocksContainer);
        const totals = serializeTotals(blocksContainer);

        // ✅ Get current mileage from input
        const unit_mileage = unitMileageInput ? String(unitMileageInput.value || "").trim() : "";
        const customer_id = String(customerSel?.value || "").trim();
        const unit_id = String(unitSel?.value || "").trim();

        if (!customer_id) { toast("Please select a customer."); return false; }
        if (!unit_id) { toast("Please select a unit."); return false; }
        // Сменили юнит — пробег нового юнита обязателен (иначе на WO остался
        // бы снимок пробега прежнего юнита).
        if (!mileageConfirmed && !unit_mileage) {
          if (unitMileageInput) unitMileageInput.focus();
          toast("Enter the current mileage for the selected unit.");
          return false;
        }

        const payload = {
          labors,
          totals,
          customer_id,
          unit_id,
          unit_mileage: unit_mileage ? unit_mileage : undefined,
          work_order_date: workOrderDateInput ? String(workOrderDateInput.value || "").trim() : undefined,
          // Протокол слияния: сервер сводит форму с тем, что страница видела
          // (view_id), и с текущим WO — чужие правки не теряются.
          merge_protocol: 1,
          view_id: editViewId,
          // Сумму shop supply вписали руками — сервер берёт её как есть.
          shop_supply_overridden: Number.isFinite(shopSupplyManualOverride) && shopSupplyManualOverride >= 0,
        };
        // "open" = saved as completed (default), "in_progress" = still in
        // progress, "estimate" = смета остаётся сметой (склад не трогается)
        const desired = String(saveStatus || "open").toLowerCase();
        payload.save_status = (desired === "in_progress" || desired === "estimate") ? desired : "open";

        // Что ушло в этот Save: снимок формы и флаги ручных часов блоков.
        const sentForm = saveFormSnapshot(labors, totals);
        const sentHoursFlags = sentBlocks.map((bEl) => String(bEl.dataset.hoursEdited || ""));
        setFormBusy(true);

        const resp = await apiPostJson(
          `/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/update`,
          payload
        );

        // Меняли ли форму, пока Save был в полёте? Сравниваем до того, как
        // ответ проставит строкам id (id тоже входят в снимок).
        const editedDuringSave =
          saveFormSnapshot(serializeBlocks(blocksContainer), serializeTotals(blocksContainer)) !== sentForm;

        // Сервер выдал labor_id новым строкам — подхватываем, чтобы
        // повторный Save не пересоздал id (иначе тайм-логи осиротеют).
        if (Array.isArray(resp?.labor_ids)) {
          sentBlocks.forEach((bEl, i) => {
            if (!resp.labor_ids[i]) return;
            bEl.dataset.laborId = String(resp.labor_ids[i]);
            delete bEl.dataset.clientKey;
          });
        }
        const keyed = (resp && resp.client_keys && typeof resp.client_keys === "object") ? resp.client_keys : null;
        if (keyed) {
          sentBlocks.forEach((bEl) => {
            const ck = String(bEl.dataset.clientKey || "");
            if (!ck || !keyed[ck]) return;
            bEl.dataset.laborId = String(keyed[ck]);
            delete bEl.dataset.clientKey;
          });
        }
        // Ручные часы этого Save сохранены: следующий Save не выдаёт их
        // снова за свежую правку (иначе перебил бы чужие трекнутые часы).
        // Часы, которые правили ещё раз, пока Save был в полёте, этим Save
        // не сохранены — их флаг (новый номер правки) остаётся.
        sentBlocks.forEach((bEl, i) => {
          if (hoursFlagSaved(sentHoursFlags[i], bEl.dataset.hoursEdited)) delete bEl.dataset.hoursEdited;
        });
        // Base следующего Save — то, что сервер записал по этому Save. Если
        // страница остаётся со своими строками (их меняли во время Save) —
        // отправленная вьюха: она совпадает с тем, что показывает форма.
        if (resp && typeof resp.view_id === "string") {
          editViewId = (resp.merged_foreign && !editedDuringSave)
            ? String(resp.merged_view_id || resp.view_id || "")
            : resp.view_id;
        }
        learnLaborsRev(resp && resp.labors_rev);

        // Update local status from server response if present
        if (resp && resp.status) {
          workOrderStatus = String(resp.status).toLowerCase();
        } else {
          workOrderStatus = payload.save_status;
        }

        // после сохранения снова лочим; «Save In Progress» оставляет WO
        // в ревью механика — режим Confirm сохраняется до полного сохранения.
        const wasConfirm = mechanicDone && workOrderStatus !== "in_progress";
        if (wasConfirm) {
          mechanicDone = false;
          if (saveBtn) saveBtn.textContent = "Save";
        }
        const savedMsg = workOrderStatus === "in_progress" ? "Saved as In Progress."
          : workOrderStatus === "estimate" ? "Estimate saved."
          : (wasConfirm ? "Confirmed." : "Saved.");
        const notes = Array.isArray(resp?.merge_notes) ? resp.merge_notes : [];
        const warnings = Array.isArray(resp?.warnings) ? resp.warnings : [];
        const summary = { title: savedMsg, notes, warnings, merged: !!(resp && resp.merged_foreign) };
        // Скидка закрыла остаток WO с платежами — сервер пометил его paid:
        // страница перечитывается, чтобы показать оплату и замок.
        const paidBySave = workOrderStatus === "paid";
        const action = afterSaveAction({
          merged: summary.merged,
          editedDuringSave,
          reloadAfter: paidBySave || !!(reloadIf && reloadIf(workOrderStatus)),
        });

        if (action === "reload") {
          // Пока форма была открыта, WO меняли другие — сервер слил их правки
          // с нашими, форма их не показывает (или вызывающий перечитывает
          // страницу сам): перечитываем, итог и заметки сервера — после
          // перезагрузки.
          stashMergeSummary(summary);
          pageReloading = true;
          liveReload();
          return true;
        }

        applyStateFromStatus();
        applyEstimateUi();
        if (action === "stay") {
          // Правки, сделанные во время Save, — на странице, но не сохранены:
          // остаёмся в режиме правки, человек сохраняет ещё раз.
          if (workOrderStatus !== "paid") {
            setEditingMode(true, els);
            setButtonsState("editing_open", els);
          }
          showMergeSummary({ ...summary, pending: true });
          return true;
        }
        // Заметки без чужих правок (например, юнит сменили и мы, и кто-то
        // ещё — оставлен наш) и предупреждения — списком; иначе тост.
        showMergeSummary(summary);
        return true;
      } catch (e) {
        if (e && e.code === "network") {
          // Сеть: правки остались на странице, повторный Save безопасен
          // (новые строки сервер узнает по client_key).
          toast("Network error — your changes are still on the page. Check the connection and click Save again.", "error");
        } else {
          toast((e && e.message) || "Save failed.", e && e.code === "concurrent_update" ? "warning" : undefined);
        }
        return false;
      } finally {
        saveInFlight = false;
        ownWritesInFlight = Math.max(0, ownWritesInFlight - 1);
        if (!pageReloading) {
          setSaveButtonsBusy(false);
          setFormBusy(false);
        }
      }
    }

    // Обычный Save сметы оставляет её сметой; конверсия — только явной кнопкой.
    saveBtn?.addEventListener("click", () => saveWorkOrderEdits(workOrderStatus === "estimate" ? "estimate" : "open"));
    document.getElementById("saveInProgressWorkOrderBtn")?.addEventListener("click", () => saveWorkOrderEdits("in_progress"));

    // ── Estimate mode: бейдж, скрытый Paid, пункт «Convert to Work Order» ──
    function applyEstimateUi() {
      const isEst = workOrderStatus === "estimate";
      const badge = document.getElementById("woEstimateBadge");
      if (badge) badge.classList.toggle("d-none", !isEst);
      const convItem = document.getElementById("convertEstimateItem");
      if (convItem) convItem.classList.toggle("d-none", !isEst);
      const toEstItem = document.getElementById("saveAsEstimateItem");
      if (toEstItem) toEstItem.classList.toggle("d-none", isEst);
      if (isEst && paidBtn) paidBtn.classList.add("d-none");
    }
    applyEstimateUi();

    // Обратная конверсия WO → смета: парты возвращаются на склад.
    document.getElementById("saveAsEstimateBtn")?.addEventListener("click", async () => {
      const confirmFn = window.appConfirm
        ? (m, o) => window.appConfirm(m, o)
        : (m) => Promise.resolve(window.confirm(m));
      const ok = await confirmFn(
        "Save this work order as an estimate? All its parts will be returned to inventory.",
        { confirmText: "Save as Estimate", icon: "question" }
      );
      if (!ok) return;
      // Сметой стала — перечитываем страницу; итог Save (в т.ч. предупреждение,
      // что склад не обновился) Save покажет уже после перезагрузки.
      await saveWorkOrderEdits("estimate", { reloadIf: (status) => status === "estimate" });
    });

    document.getElementById("convertEstimateBtn")?.addEventListener("click", async () => {
      const confirmFn = window.appConfirm
        ? (m, o) => window.appConfirm(m, o)
        : (m) => Promise.resolve(window.confirm(m));
      const ok = await confirmFn(
        "Convert this estimate to a work order? Parts will be deducted from inventory.",
        { confirmText: "Convert", icon: "question" }
      );
      if (!ok) return;
      await saveWorkOrderEdits("open", { reloadIf: (status) => status !== "estimate" });
    });

    // ---------- live updates (механики работают — страница обновляется сама) ----------
    // Раз в LIVE_POLL_MS опрашиваем /live_state: идущие таймеры и накопленное
    // время рисуем на месте (сводка Mechanics в строках). Строки WO
    // перечитываем целиком, когда labors_rev ушла вперёд не нашими
    // действиями (свои Save / Describe issue / правки часов страница узнаёт
    // по ответам). В режиме Edit/Confirm не перезагружаем: при Save сервер
    // сольёт чужие правки с нашими — показываем подсказку. Статус, оплата,
    // подтверждение (ревизию не двигают) — по updated_at, как раньше.
    const LIVE_POLL_MS = 5000;
    const LIVE_SCROLL_KEY = "woLiveScroll:" + workOrderId;
    const MERGE_SUMMARY_KEY = "woMergeSummary:" + workOrderId;
    const MERGE_EDIT_NOTICE = "Mechanics just updated this work order. When you save, their changes will be merged with yours.";
    let liveUpdatedAt = String((createdInfo && createdInfo.updated_at) || "");
    let livePollBusy = false;
    // Подсказку режима правки показываем один раз на каждую новую ревизию.
    let liveNoticeRev = 0;

    // Скролл, сохранённый перед live-перезагрузкой, возвращаем на место.
    try {
      const savedScroll = sessionStorage.getItem(LIVE_SCROLL_KEY);
      if (savedScroll !== null) {
        sessionStorage.removeItem(LIVE_SCROLL_KEY);
        const y = Number(savedScroll);
        if (Number.isFinite(y) && y > 0) requestAnimationFrame(() => window.scrollTo(0, y));
      }
    } catch {}

    function liveReload() {
      try { sessionStorage.setItem(LIVE_SCROLL_KEY, String(window.scrollY || 0)); } catch {}
      window.location.reload();
    }

    function isEditingNow() {
      const editor = document.getElementById("workOrderEditor");
      return !!editor && editor.style.pointerEvents !== "none";
    }

    // Итог Save, после которого страница перезагружается (слили чужие
    // правки, Save as Estimate / Convert, уход из paid без базы), переживает
    // перезагрузку (sessionStorage этой вкладки) и показывается уже на свежих
    // данных. at — когда сохранён: устаревший итог не показываем.
    function stashMergeSummary(info) {
      try { sessionStorage.setItem(MERGE_SUMMARY_KEY, JSON.stringify({ ...(info || {}), at: Date.now() })); } catch {}
    }
    function dropMergeSummary() {
      try { sessionStorage.removeItem(MERGE_SUMMARY_KEY); } catch {}
    }
    // Окно итога Save открыто (номер окна; 0 — закрыто): live-опрос ничего не
    // решает, пока его не закрыли (перезагрузка или тост стёрли бы заметки
    // слияния). Номер — чтобы запоздалый .then вытесненного окна не снял
    // отметку окна, которое его вытеснило.
    let mergeSummaryOpen = 0;
    let mergeSummarySeq = 0;
    const UNSAVED_DURING_SAVE_NOTE = "You changed the work order while it was being saved. " +
      "Those changes are still on the page but are not saved yet — save the work order again.";

    function escHtml(s) {
      return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => (
        { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
      ));
    }

    // Заметки сервера (какие чужие работы/запчасти сохранены, что удалил
    // другой человек), предупреждения Save и несохранённые правки (pending) —
    // списком в SweetAlert; без них — короткий тост. true — открыто окно;
    // onClosed(result) — когда его закрыли (или его вытеснил другой SweetAlert).
    function showMergeSummary(info, opts) {
      const clean = (arr) => (Array.isArray(arr) ? arr : []).map((x) => String(x == null ? "" : x).trim()).filter(Boolean);
      const notes = clean(info && info.notes);
      const warnings = clean(info && info.warnings);
      const title = String((info && info.title) || "Saved.");
      const merged = !!(info && info.merged);
      const pending = !!(info && info.pending);
      if (!summaryNeedsDialog({ notes, warnings, pending })) {
        toast(merged ? `${title} Changes other people made in the meantime were merged in.` : title, "success");
        return false;
      }
      if (typeof Swal === "undefined") {
        window.alert([title].concat(notes, warnings, pending ? [UNSAVED_DURING_SAVE_NOTE] : []).join("\n"));
        return false;
      }
      const intro = !merged ? ""
        : notes.length ? "Other people changed this work order while you were editing. Both sets of changes were kept:"
        : "Changes other people made in the meantime were merged in.";
      const list = (items) => `<ul class="mb-2 ps-3">${items.map((n) => `<li>${escHtml(n)}</li>`).join("")}</ul>`;
      const noAnim = { popup: "", backdrop: "" };
      const token = ++mergeSummarySeq;
      mergeSummaryOpen = token;
      const closed = (result) => {
        if (mergeSummaryOpen === token) mergeSummaryOpen = 0;
        if (opts && typeof opts.onClosed === "function") opts.onClosed(result);
      };
      Swal.fire({
        icon: (warnings.length || pending) ? "warning" : "info",
        title: escHtml(title),
        html: `<div class="text-start small">` +
          (intro ? `<p class="mb-2">${escHtml(intro)}</p>` : "") +
          (notes.length ? list(notes) : "") +
          (warnings.length ? list(warnings) : "") +
          (pending ? `<p class="mb-0 fw-semibold">${escHtml(UNSAVED_DURING_SAVE_NOTE)}</p>` : "") +
          `</div>`,
        confirmButtonText: "OK",
        confirmButtonColor: "#1a7a42",
        showClass: noAnim,
        hideClass: noAnim,
      }).then(closed, closed);
      return true;
    }

    // Итог Save, сохранённый перед перезагрузкой, — показываем. Окно со
    // списком держит итог в sessionStorage, пока его не закрыли: перезагрузка
    // в это время (F5) покажет его снова; тост и устаревший итог — сразу из
    // хранилища.
    if (isCreated && workOrderId) {
      let raw = null;
      try { raw = sessionStorage.getItem(MERGE_SUMMARY_KEY); } catch { raw = null; }
      if (raw !== null) {
        const stashed = parseStashedSummary(raw, Date.now());
        const opened = stashed
          ? showMergeSummary(stashed, { onClosed: (result) => { if (summaryWasAcknowledged(result)) dropMergeSummary(); } })
          : false;
        if (!opened) dropMergeSummary();
      }
    }

    async function pollLiveState() {
      if (!isCreated || !workOrderId || livePollBusy || document.hidden || pageReloading) return;
      livePollBusy = true;
      try {
        const res = await fetch(
          `/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/live_state`,
          { headers: { "Accept": "application/json" } }
        );
        if (!res.ok) return;
        const data = await res.json();
        if (!data || !data.ok) return;

        woTimeSummaryMap = data.time_summary || {};
        Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((blockEl) => {
          updateLaborAssignSummary(blockEl);
        });

        // Наша запись в полёте — её ревизию узнаем из ответа; сравним на
        // следующем тике. Открытое окно (оплата, письмо, часы, итог Save с
        // заметками слияния, подтверждение) перезагрузкой или тостом не
        // сбиваем — решение тоже откладываем до его закрытия.
        if (ownWritesInFlight > 0 || pageReloading) return;
        if (document.querySelector(".modal.show")) return;
        if (mergeSummaryOpen || swalDialogOpen(typeof Swal === "undefined" ? null : Swal)) return;

        const serverUpdatedAt = String(data.updated_at || "");
        const updatedAtMoved = serverUpdatedAt !== liveUpdatedAt;
        const serverRev = Number(data.labors_rev);
        const hasRev = data.labors_rev !== undefined && data.labors_rev !== null && Number.isFinite(serverRev);

        if (hasRev) {
          liveUpdatedAt = serverUpdatedAt;
          if (serverRev > knownLaborsRev) {
            if (!isEditingNow()) { liveReload(); return; }
            if (serverRev > liveNoticeRev) {
              liveNoticeRev = serverRev;
              toast(MERGE_EDIT_NOTICE, "info");
            }
            return;
          }
          // Строки на месте: сменились статус/оплата/подтверждение — вне
          // режима правки перечитываем, как раньше.
          if (updatedAtMoved && !data.updated_by_me && !isEditingNow()) liveReload();
          return;
        }

        // Сервер без labors_rev (откат версии) — прежняя логика по updated_at.
        if (!updatedAtMoved) return;
        liveUpdatedAt = serverUpdatedAt;

        // Собственное сохранение (в т.ч. из другой вкладки) — не перезагружаем.
        if (data.updated_by_me) return;
        if (!isEditingNow()) { liveReload(); return; }
        toast("This work order was just updated by a mechanic. Refresh the page before saving, or your save may overwrite their changes.", "warning");
      } catch {
        // Фоновый poll: сеть моргнула — молчим и ждём следующего тика
        // (тост здесь спамил бы при каждой просадке Wi-Fi).
      } finally {
        livePollBusy = false;
      }
    }

    if (isCreated && workOrderId) {
      setInterval(pollLiveState, LIVE_POLL_MS);
      document.addEventListener("visibilitychange", () => { if (!document.hidden) pollLiveState(); });
    }

    // Остатка нет (итог $0.00 после скидки или всё уже внесено): платёж на
    // $0 принять нельзя, поэтому окно вместо полей платежа предлагает закрыть
    // WO без платежа — кнопка становится «Mark as Paid».
    function setNothingToPayMode(on) {
      const modalEl = document.getElementById("paymentModal");
      if (!modalEl) return;
      modalEl.dataset.nothingToPay = on ? "1" : "";
      document.getElementById("paymentFields")?.classList.toggle("d-none", on);
      document.getElementById("paymentNothingToPay")?.classList.toggle("d-none", !on);
      const label = on ? "Mark as Paid" : "Record Payment";
      const title = modalEl.querySelector(".modal-title");
      if (title) title.textContent = label;
      const submit = document.getElementById("paymentSubmitBtn");
      if (submit) submit.textContent = label;
    }

    // paid -> open payment modal
    paidBtn?.addEventListener("click", async function () {
      if (!isCreated || !workOrderId) return;

      try {
        // Fetch current payment info
        const res = await fetch(`/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/payments`, {
          method: "GET",
          headers: { "Accept": "application/json" }
        });
        const data = await res.json();

        if (!data.ok) throw new Error(data.error || "Failed to load payment info");

        // Update modal with payment info
        document.getElementById("paymentInvoiceTotal").textContent = `$${(data.grand_total || 0).toFixed(2)}`;
        document.getElementById("paymentAlreadyPaid").textContent = `$${(data.paid_amount || 0).toFixed(2)}`;
        document.getElementById("paymentRemainingBalance").textContent = `$${(data.remaining_balance || 0).toFixed(2)}`;

        // Pre-fill amount with remaining balance
        const remainingBalance = data.remaining_balance || 0;
        document.getElementById("paymentAmountInput").value = remainingBalance > 0 ? remainingBalance.toFixed(2) : "";
        document.getElementById("paymentMethodInput").value = "cash";
        document.getElementById("paymentNotesInput").value = "";
        if (paymentDateInput) {
          paymentDateInput.value = paymentDateInput.defaultValue || paymentDateInput.value || "";
          if (paymentDateInput._flatpickr) { paymentDateInput._flatpickr.setDate(paymentDateInput.value || null, false, "Y-m-d"); }
        }

        setNothingToPayMode(!!data.nothing_to_pay);

        // Show modal
        const modal = new bootstrap.Modal(document.getElementById("paymentModal"));

        // Init attachment block with temp ID
        var paymentAttWrap = document.getElementById("paymentAttBlock");
        var paymentAttEl = paymentAttWrap ? paymentAttWrap.querySelector(".attachments-block") : null;
        var paymentPendingAttId = _genTempId();
        _paymentPendingAttId = paymentPendingAttId;
        if (paymentAttEl) {
          paymentAttEl.dataset.entityId = paymentPendingAttId;
          if (paymentAttEl._attBlock) {
            paymentAttEl._attBlock.setEntityId(paymentPendingAttId);
            paymentAttEl._attBlock.items = [];
            paymentAttEl._attBlock.render();
          } else if (typeof window.AttachmentsInit === "function") {
            window.AttachmentsInit();
          }
        }

        modal.show();
      } catch (e) {
        toast(e.message || "Failed to load payment info.");
      }
    });

    // unpaid -> back to open and show edit again
    unpaidBtn?.addEventListener("click", async function () {
      if (!isCreated || !workOrderId) return;

      ownWritesInFlight += 1;
      try {
        const prevStatus = workOrderStatus;
        const statusResp = await apiPostJson(`/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/status`, { status: "open" });
        learnLaborsRev(statusResp && statusResp.labors_rev);
        workOrderStatus = "open";
        if (leftPaidWithoutBase(prevStatus, workOrderStatus, editViewId, canSaveWo)) {
          // Страница оплаченного WO без базы слияния: Save с неё ничего не
          // удалял бы. Перечитываем — рендер открытого WO даст свою вьюху.
          stashMergeSummary({ title: "Marked as unpaid." });
          pageReloading = true;
          liveReload();
          return;
        }
        applyStateFromStatus();
        await loadWorkOrderTimeline();
        toast("Marked as unpaid.");
      } catch (e) {
        toast(e.message || "Failed to set unpaid.");
      } finally {
        ownWritesInFlight = Math.max(0, ownWritesInFlight - 1);
      }
    });

    // delete work order -> restore parts to inventory and soft-delete
    deleteBtn?.addEventListener("click", async function () {
      if (!isCreated || !workOrderId) return;

      const ok = await appConfirm(
        "Delete this work order? Any parts used will be returned to inventory and all payments will be removed. This cannot be undone.",
        { title: "Delete work order?", confirmText: "Delete", icon: "warning" }
      );
      if (!ok) return;

      const originalText = deleteBtn.textContent;
      deleteBtn.disabled = true;
      deleteBtn.textContent = "Deleting…";

      try {
        const res = await fetch(`/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/delete`, {
          method: "POST",
          headers: { "Accept": "application/json" },
        });
        const data = await res.json().catch(() => ({}));
        if (!res.ok || !data || !data.ok) {
          throw new Error((data && (data.error || data.message)) || "Failed to delete work order");
        }
        appAlert("Work order deleted.", "success");
        window.location.href = "/work_orders";
      } catch (e) {
        appAlert(e.message || "Failed to delete work order.", "error");
        deleteBtn.disabled = false;
        deleteBtn.textContent = originalText;
      }
    });

    document.addEventListener("click", async function (event) {
      const btn = event.target.closest(".js-delete-wo-payment-inline");
      if (!btn) return;
      if (!isCreated || !workOrderId) return;

      const paymentId = String(btn.dataset.paymentId || "").trim();
      if (!paymentId) return;
      if (!await appConfirm("Delete this payment?")) return;

      const originalText = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Deleting...";

      try {
        const prevStatus = workOrderStatus;
        const res = await fetch(`/work_orders/api/payments/${encodeURIComponent(paymentId)}/delete`, {
          method: "POST",
          headers: { "Accept": "application/json" },
        });
        const data = await res.json();
        if (!res.ok || !data || !data.ok) {
          throw new Error((data && (data.error || data.message)) || "Failed to delete payment");
        }

        workOrderStatus = (data.status || "open").toLowerCase();
        if (leftPaidWithoutBase(prevStatus, workOrderStatus, editViewId, canSaveWo)) {
          // Последний платёж снят — WO снова открыт, а базы слияния у
          // страницы нет: перечитываем (см. Unpaid).
          stashMergeSummary({ title: "Payment deleted." });
          pageReloading = true;
          liveReload();
          return;
        }
        applyStateFromStatus();
        await loadWorkOrderTimeline();
      } catch (err) {
        toast(err.message || "Failed to delete payment.");
        btn.disabled = false;
        btn.textContent = originalText;
      }
    });

    // ── Email contacts modal logic ──
    let customerContacts = [];
    const emailModal = document.getElementById("emailContactsModal");
    const emailModalTitle = document.getElementById("emailContactsModalTitle");
    const emailContactsList = document.getElementById("emailContactsList");
    const emailSendBtn = document.getElementById("emailContactsSendBtn");
    const emailAddToggle = document.getElementById("emailAddContactToggle");
    const emailNewForm = document.getElementById("emailNewContactForm");
    const emailNewAddBtn = document.getElementById("emailNewContactAdd");
    const canManageEmailContacts = !!readJsonScript("woPermissionsData", {}).manage_email_contacts;
    let _emailSendCallback = null;
    let _emailAdditionalRecipients = []; // recipients added via "Add New Contact" form
    let _emailEditIndex = null; // индекс контакта customerContacts в режиме инлайн-правки

    function emailContactEditFormHtml(c, i) {
      return '<div class="border rounded p-2 mb-2 email-contact-edit-form">' +
        '<div class="row g-2 mb-2">' +
          '<div class="col-6"><input type="text" class="form-control form-control-sm email-edit-first" placeholder="First name" value="' + escapeHtml(c.first_name || "") + '"></div>' +
          '<div class="col-6"><input type="text" class="form-control form-control-sm email-edit-last" placeholder="Last name" value="' + escapeHtml(c.last_name || "") + '"></div>' +
        '</div>' +
        '<div class="row g-2 mb-2">' +
          '<div class="col-7"><input type="email" class="form-control form-control-sm email-edit-email" placeholder="Email *" value="' + escapeHtml(c.email || "") + '"></div>' +
          '<div class="col-5"><input type="text" class="form-control form-control-sm email-edit-phone" placeholder="Phone" value="' + escapeHtml(c.phone || "") + '"></div>' +
        '</div>' +
        '<div class="d-flex gap-2">' +
          '<button type="button" class="btn btn-sm btn-primary email-contact-save" data-index="' + i + '"><i class="bi bi-check-lg me-1"></i>Save</button>' +
          '<button type="button" class="btn btn-sm btn-outline-secondary email-contact-cancel">Cancel</button>' +
        '</div>' +
        '</div>';
    }

    function renderEmailContacts(preserveChecked) {
      if (!emailContactsList) return;
      // Сохраняем отмеченные галочки: перерисовка после правки/удаления
      // не должна сбрасывать выбор получателей.
      let checkedByEmail = null;
      if (preserveChecked) {
        checkedByEmail = {};
        emailContactsList.querySelectorAll(".email-contact-check").forEach(function (cb) {
          checkedByEmail[cb.value.trim().toLowerCase()] = cb.checked;
        });
      }
      const all = customerContacts.concat(_emailAdditionalRecipients);
      if (!all.length) {
        emailContactsList.innerHTML = '<p class="text-muted small mb-0">No contacts found.</p>';
        return;
      }
      let html = "";
      all.forEach(function (c, i) {
        const name = [c.first_name || "", c.last_name || ""].join(" ").trim();
        const email = c.email || "";
        if (!email) return;
        const isSaved = i < customerContacts.length; // сохранённый контакт кастомера (не "New")
        if (isSaved && _emailEditIndex === i) {
          html += emailContactEditFormHtml(c, i);
          return;
        }
        const defaultChecked = !!(c.is_main || c._added);
        const key = email.trim().toLowerCase();
        const isChecked = checkedByEmail && (key in checkedByEmail) ? checkedByEmail[key] : defaultChecked;
        const label = name ? name + " — " + email : email;
        const badge = c.is_main ? ' <span class="badge bg-primary ms-1" style="font-size:0.65rem;">Main</span>' : "";
        const addedBadge = c._added ? ' <span class="badge bg-success ms-1" style="font-size:0.65rem;">New</span>' : "";
        let actions = "";
        if (isSaved && canManageEmailContacts) {
          actions = '<span class="ms-2 text-nowrap">' +
            '<button type="button" class="btn btn-link btn-sm p-0 me-2 email-contact-edit" data-index="' + i + '" title="Edit contact"><i class="bi bi-pencil"></i></button>' +
            '<button type="button" class="btn btn-link btn-sm p-0 text-danger email-contact-delete" data-index="' + i + '" title="Delete contact"><i class="bi bi-trash"></i></button>' +
            '</span>';
        } else if (!isSaved) {
          actions = '<button type="button" class="btn btn-link btn-sm p-0 ms-2 text-danger email-recipient-remove" data-index="' + (i - customerContacts.length) + '" title="Remove from list"><i class="bi bi-x-lg"></i></button>';
        }
        html += '<div class="form-check mb-2">' +
          '<input class="form-check-input email-contact-check" type="checkbox" id="emailContact' + i + '" value="' + escapeHtml(email) + '" ' + (isChecked ? "checked" : "") + '>' +
          '<label class="form-check-label" for="emailContact' + i + '">' + escapeHtml(label) + badge + addedBadge + '</label>' +
          actions +
          '</div>';
      });
      emailContactsList.innerHTML = html;
    }

    function openEmailModal(title, callback) {
      if (!emailModal) return;
      _emailSendCallback = callback;
      _emailAdditionalRecipients = [];
      _emailEditIndex = null;
      if (emailModalTitle) emailModalTitle.innerHTML = '<i class="bi bi-envelope me-2"></i>' + (title || "Send Email");
      if (emailNewForm) emailNewForm.style.display = "none";
      // Clear new contact form
      var fields = ["emailNewFirstName", "emailNewLastName", "emailNewEmail", "emailNewPhone"];
      fields.forEach(function (id) { var el = document.getElementById(id); if (el) el.value = ""; });
      var saveCheck = document.getElementById("emailNewSaveContact");
      if (saveCheck) saveCheck.checked = true;

      renderEmailContacts();
      var bsModal = new bootstrap.Modal(emailModal);
      bsModal.show();
    }

    function getSelectedEmails() {
      var checked = emailContactsList ? emailContactsList.querySelectorAll(".email-contact-check:checked") : [];
      var emails = [];
      checked.forEach(function (cb) {
        var v = cb.value.trim().toLowerCase();
        if (v && emails.indexOf(v) === -1) emails.push(v);
      });
      return emails;
    }

    function getNewContactForSave() {
      // Return the last added new contact if "Save to customer" was checked
      for (var i = _emailAdditionalRecipients.length - 1; i >= 0; i--) {
        if (_emailAdditionalRecipients[i]._save) return _emailAdditionalRecipients[i];
      }
      return null;
    }

    if (emailAddToggle && emailNewForm) {
      emailAddToggle.addEventListener("click", function () {
        emailNewForm.style.display = emailNewForm.style.display === "none" ? "" : "none";
        if (emailNewForm.style.display !== "none") {
          var emailInput = document.getElementById("emailNewEmail");
          if (emailInput) emailInput.focus();
        }
      });
    }

    if (emailNewAddBtn) {
      emailNewAddBtn.addEventListener("click", function () {
        var emailInput = document.getElementById("emailNewEmail");
        var email = (emailInput ? emailInput.value : "").trim().toLowerCase();
        if (!email || email.indexOf("@") === -1) {
          toast("Please enter a valid email address.");
          if (emailInput) emailInput.focus();
          return;
        }
        // Check duplicates
        var allEmails = customerContacts.map(function (c) { return (c.email || "").toLowerCase(); })
          .concat(_emailAdditionalRecipients.map(function (c) { return (c.email || "").toLowerCase(); }));
        if (allEmails.indexOf(email) !== -1) {
          toast("This email is already in the list.");
          return;
        }
        var saveCheck = document.getElementById("emailNewSaveContact");
        _emailAdditionalRecipients.push({
          first_name: (document.getElementById("emailNewFirstName") || {}).value || "",
          last_name: (document.getElementById("emailNewLastName") || {}).value || "",
          email: email,
          phone: (document.getElementById("emailNewPhone") || {}).value || "",
          _added: true,
          _save: saveCheck ? saveCheck.checked : false,
        });
        // Clear form
        ["emailNewFirstName", "emailNewLastName", "emailNewEmail", "emailNewPhone"].forEach(function (id) {
          var el = document.getElementById(id); if (el) el.value = "";
        });
        if (emailNewForm) emailNewForm.style.display = "none";
        renderEmailContacts(true);
      });
    }

    function emailContactsApiUrl(action) {
      const customerId = String(customerSel?.value || "").trim();
      return "/work_orders/api/customers/" + encodeURIComponent(customerId) + "/email-contacts/" + action;
    }

    async function postEmailContactsApi(action, payload) {
      const res = await fetch(emailContactsApiUrl(action), {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json();
      if (!res.ok || !data || !data.ok) {
        throw new Error((data && (data.error || data.message)) || "Request failed");
      }
      return data;
    }

    if (emailContactsList) {
      emailContactsList.addEventListener("click", async function (e) {
        const editBtn = e.target.closest(".email-contact-edit");
        if (editBtn) {
          _emailEditIndex = Number(editBtn.dataset.index);
          renderEmailContacts(true);
          return;
        }
        if (e.target.closest(".email-contact-cancel")) {
          _emailEditIndex = null;
          renderEmailContacts(true);
          return;
        }
        const removeBtn = e.target.closest(".email-recipient-remove");
        if (removeBtn) {
          // Получатель, добавленный в этой модалке — просто убираем из списка.
          _emailAdditionalRecipients.splice(Number(removeBtn.dataset.index), 1);
          renderEmailContacts(true);
          return;
        }
        const delBtn = e.target.closest(".email-contact-delete");
        if (delBtn) {
          const i = Number(delBtn.dataset.index);
          const c = customerContacts[i];
          if (!c) return;
          if (!await appConfirm("Delete contact " + (c.email || "") + " from this customer?")) return;
          delBtn.disabled = true;
          try {
            const data = await postEmailContactsApi("delete", { index: i, original_email: c.email || "" });
            customerContacts = Array.isArray(data.contacts) ? data.contacts : [];
            _emailEditIndex = null;
            renderEmailContacts(true);
          } catch (err) {
            toast(err.message || "Failed to delete contact.");
            delBtn.disabled = false;
          }
          return;
        }
        const saveBtn = e.target.closest(".email-contact-save");
        if (saveBtn) {
          const i = Number(saveBtn.dataset.index);
          const c = customerContacts[i];
          const form = saveBtn.closest(".email-contact-edit-form");
          if (!c || !form) return;
          const email = String(form.querySelector(".email-edit-email")?.value || "").trim().toLowerCase();
          if (!email || email.indexOf("@") === -1) {
            toast("Please enter a valid email address.");
            return;
          }
          saveBtn.disabled = true;
          try {
            const data = await postEmailContactsApi("update", {
              index: i,
              original_email: c.email || "",
              first_name: String(form.querySelector(".email-edit-first")?.value || "").trim(),
              last_name: String(form.querySelector(".email-edit-last")?.value || "").trim(),
              phone: String(form.querySelector(".email-edit-phone")?.value || "").trim(),
              email: email,
            });
            customerContacts = Array.isArray(data.contacts) ? data.contacts : [];
            _emailEditIndex = null;
            renderEmailContacts(true);
          } catch (err) {
            toast(err.message || "Failed to update contact.");
            saveBtn.disabled = false;
          }
          return;
        }
      });
    }

    if (emailSendBtn) {
      emailSendBtn.addEventListener("click", function () {
        var emails = getSelectedEmails();
        if (!emails.length) {
          toast("Please select at least one recipient.");
          return;
        }
        if (emailModal) {
          var bsModal = bootstrap.Modal.getInstance(emailModal);
          if (bsModal) bsModal.hide();
        }
        if (typeof _emailSendCallback === "function") {
          _emailSendCallback(emails, getNewContactForSave());
        }
      });
    }

    if (downloadPdfBtn) {
      downloadPdfBtn.addEventListener("click", function () {
        if (!isCreated || !workOrderId) return;
        window.open(`/work_orders/api/work_orders/${workOrderId}/download-pdf`, "_blank");
      });
    }

    function setupWoCostModal(blocksContainer, mechanicsData) {
      const btn = $("woCostBtn");
      const modalEl = $("woCostModal");
      if (!btn || !modalEl) return;

      const STORAGE_KEY = "roobico:woCost:mechanicRates";
      const fmt = (n) => `$${money(round2(Number.isFinite(n) ? n : 0))}`;

      function loadRates() {
        try {
          const raw = localStorage.getItem(STORAGE_KEY);
          const parsed = raw ? JSON.parse(raw) : {};
          return parsed && typeof parsed === "object" ? parsed : {};
        } catch { return {}; }
      }
      function saveRates(rates) {
        try { localStorage.setItem(STORAGE_KEY, JSON.stringify(rates || {})); } catch {}
      }

      function collectMechanics(blocksContainer) {
        const map = new Map();
        const blocks = Array.from(blocksContainer?.querySelectorAll(".wo-labor") || []);
        blocks.forEach((bEl) => {
          const assignments = getLaborAssignments(bEl);
          assignments.forEach((a) => {
            const id = String(a.user_id || "").trim();
            if (!id || map.has(id)) return;
            const fromList = (Array.isArray(mechanicsData) ? mechanicsData : [])
              .find((m) => String(m.id || "") === id);
            map.set(id, {
              user_id: id,
              name: String(a.name || (fromList && fromList.name) || "Mechanic").trim(),
              role: String(a.role || (fromList && fromList.role) || "").trim(),
            });
          });
        });
        return Array.from(map.values()).sort((x, y) => x.name.localeCompare(y.name));
      }

      function readBlock(bEl) {
        const description = String(bEl.querySelector(".labor-description")?.value || "").trim() || "Labor";
        const hours = Math.max(0, toNum(bEl.querySelector(".labor-hours")?.value) || 0);
        const assignments = getLaborAssignments(bEl);

        let partsCost = 0;
        let partsSale = 0;
        const partsRows = Array.from(bEl.querySelectorAll("tbody.partsTbody tr.parts-row"));
        partsRows.forEach((tr) => {
          const qty = Math.max(0, toNum(tr.querySelector(".part-qty")?.value) || 0);
          const cost = Math.max(0, toNum(tr.querySelector(".part-cost")?.value) || 0);
          const price = Math.max(0, toNum(tr.querySelector(".part-price")?.value) || 0);
          if (qty > 0 && cost > 0) partsCost += qty * cost;
          if (qty > 0 && price > 0) partsSale += qty * price;
        });

        const revenue = parseMoneyText(bEl.querySelector(".laborFullTotalDisplay")?.textContent || "0");

        return {
          description,
          hours: round2(hours),
          assignments,
          partsCost: round2(partsCost),
          partsSale: round2(partsSale),
          revenue: round2(revenue),
        };
      }

      function render() {
        const tbody = $("woCostLaborsTbody");
        const mechBody = $("woCostMechanicsTbody");
        const mechTable = $("woCostMechanicsTable");
        const mechEmpty = $("woCostMechanicsEmpty");
        const empty = $("woCostEmpty");
        if (!tbody || !mechBody) return;

        const blocks = Array.from(blocksContainer?.querySelectorAll(".wo-labor") || []);
        if (!blocks.length) {
          tbody.innerHTML = "";
          mechBody.innerHTML = "";
          if (empty) empty.style.display = "";
          if (mechTable) mechTable.style.display = "none";
          if (mechEmpty) mechEmpty.style.display = "none";
          ["woCostTotalLabor","woCostTotalParts","woCostTotalPartsSale","woCostTotalCost","woCostTotalRevenue","woCostTotalProfit"]
            .forEach((id) => { const el = $(id); if (el) el.textContent = fmt(0); });
          return;
        }
        if (empty) empty.style.display = "none";

        const rates = loadRates();
        const mechanics = collectMechanics(blocksContainer);

        if (!mechanics.length) {
          mechBody.innerHTML = "";
          if (mechTable) mechTable.style.display = "none";
          if (mechEmpty) mechEmpty.style.display = "";
        } else {
          if (mechEmpty) mechEmpty.style.display = "none";
          if (mechTable) mechTable.style.display = "";
          mechBody.innerHTML = mechanics.map((m) => {
            const rate = Number.isFinite(toNum(rates[m.user_id])) ? toNum(rates[m.user_id]) : 0;
            return `
              <tr>
                <td>${escapeText(m.name)}</td>
                <td class="text-muted">${escapeText(m.role || "—")}</td>
                <td>
                  <input type="number" class="form-control form-control-sm wo-cost-mech-rate"
                         data-mech-id="${escapeText(m.user_id)}"
                         inputmode="decimal" min="0" step="0.01"
                         value="${rate > 0 ? round2(rate) : ""}"
                         placeholder="0.00">
                </td>
              </tr>
            `;
          }).join("");
        }

        let totalLabor = 0, totalParts = 0, totalPartsSale = 0, totalRevenue = 0;
        const rows = blocks.map((bEl, idx) => {
          const info = readBlock(bEl);
          let laborCost = 0;
          info.assignments.forEach((a) => {
            const r = Number.isFinite(toNum(rates[a.user_id])) ? toNum(rates[a.user_id]) : 0;
            const pct = Number.isFinite(toNum(a.percent)) ? toNum(a.percent) : 0;
            laborCost += info.hours * r * (pct / 100);
          });
          laborCost = round2(laborCost);
          const totalCost = round2(laborCost + info.partsCost);
          const profit = round2(info.revenue - totalCost);

          totalLabor += laborCost;
          totalParts += info.partsCost;
          totalPartsSale += info.partsSale;
          totalRevenue += info.revenue;

          const mechSummary = info.assignments.length
            ? info.assignments.map((a) => {
                const pct = Number.isFinite(toNum(a.percent)) ? round2(toNum(a.percent)) : 0;
                return `${escapeText(a.name || "Mechanic")} (${pct}%)`;
              }).join(", ")
            : '<span class="text-muted">—</span>';

          const profitClass = profit >= 0 ? "text-success" : "text-danger";

          return `
            <tr>
              <td>
                <div class="fw-semibold">#${idx + 1}</div>
                <div class="small">${escapeText(info.description)}</div>
              </td>
              <td class="text-end">${money(info.hours)}</td>
              <td class="small">${mechSummary}</td>
              <td class="text-end">${fmt(laborCost)}</td>
              <td class="text-end">${fmt(info.partsCost)}</td>
              <td class="text-end">${fmt(info.partsSale)}</td>
              <td class="text-end fw-semibold">${fmt(totalCost)}</td>
              <td class="text-end">${fmt(info.revenue)}</td>
              <td class="text-end fw-semibold ${profitClass}">${fmt(profit)}</td>
            </tr>
          `;
        }).join("");
        tbody.innerHTML = rows;

        const totalCost = round2(totalLabor + totalParts);
        const totalProfit = round2(totalRevenue - totalCost);
        const set = (id, v) => { const el = $(id); if (el) el.textContent = fmt(v); };
        set("woCostTotalLabor", totalLabor);
        set("woCostTotalParts", totalParts);
        set("woCostTotalPartsSale", totalPartsSale);
        set("woCostTotalCost", totalCost);
        set("woCostTotalRevenue", totalRevenue);
        const profitEl = $("woCostTotalProfit");
        if (profitEl) {
          profitEl.textContent = fmt(totalProfit);
          profitEl.classList.remove("text-success", "text-danger");
          profitEl.classList.add(totalProfit >= 0 ? "text-success" : "text-danger");
        }
      }

      const mechBody = $("woCostMechanicsTbody");
      mechBody?.addEventListener("input", function (e) {
        const input = e.target.closest(".wo-cost-mech-rate");
        if (!input) return;
        const id = String(input.dataset.mechId || "").trim();
        if (!id) return;
        const rates = loadRates();
        const v = toNum(input.value);
        if (Number.isFinite(v) && v > 0) rates[id] = round2(v);
        else delete rates[id];
        saveRates(rates);
        render();
      });

      btn.addEventListener("click", function () {
        if (!window.bootstrap || !window.bootstrap.Modal) return;
        render();
        const modal = window.bootstrap.Modal.getOrCreateInstance(modalEl);
        modal.show();
      });
    }

    setupWoCostModal(blocksContainer, mechanicsData);

    if (emailBtn) {
      emailBtn.addEventListener("click", async function () {
        if (!isCreated || !workOrderId) return;

        openEmailModal("Send Work Order", async function (emails, newContact) {
          emailBtn.disabled = true;
          const originalText = emailBtn.textContent;
          emailBtn.textContent = "Sending…";

          try {
            const payload = { emails: emails };
            if (newContact && newContact._save) {
              payload.new_contact = {
                first_name: newContact.first_name,
                last_name: newContact.last_name,
                email: newContact.email,
                phone: newContact.phone,
              };
            }
            const res = await fetch(`/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/send-email`, {
              method: "POST",
              headers: { "Accept": "application/json", "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            });
            const data = await res.json();
            if (!res.ok || !data || !data.ok) {
              throw new Error((data && (data.error || data.message)) || "Failed to send email");
            }
            const sentList = Array.isArray(data.sent_to) ? data.sent_to.join(", ") : data.sent_to;
            toast("Work order sent to " + sentList, "success");
          } catch (err) {
            toast(err.message || "Failed to send email.", "error");
          } finally {
            emailBtn.disabled = false;
            emailBtn.textContent = originalText;
          }
        });
      });
    }

    // ───────────────────────────── Authorization send ─────────────────────────────
    async function sendAuthorization(scope, laborIndex, btnEl) {
      if (!isCreated || !workOrderId) {
        toast("Save the work order first before requesting authorization.", "error");
        return;
      }
      const title = scope === "labor"
        ? `Authorize Labor #${(laborIndex || 0) + 1}`
        : "Authorize Work Order";
      openEmailModal(title, async function (emails, newContact) {
        const originalText = btnEl ? btnEl.textContent : "";
        if (btnEl) { btnEl.disabled = true; btnEl.textContent = "Sending…"; }
        try {
          const payload = { emails: emails, scope: scope };
          if (scope === "labor") payload.labor_index = laborIndex;
          if (newContact && newContact._save) {
            payload.new_contact = {
              first_name: newContact.first_name,
              last_name: newContact.last_name,
              email: newContact.email,
              phone: newContact.phone,
            };
          }
          const res = await fetch(
            `/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/send-authorization`,
            {
              method: "POST",
              headers: { "Accept": "application/json", "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            }
          );
          const data = await res.json();
          if (!res.ok || !data || !data.ok) {
            throw new Error((data && (data.error || data.message)) || "Failed to send authorization");
          }
          const sentList = Array.isArray(data.sent_to) ? data.sent_to.join(", ") : data.sent_to;
          toast("Authorization request sent to " + sentList, "success");
        } catch (err) {
          toast(err.message || "Failed to send authorization.", "error");
        } finally {
          if (btnEl) { btnEl.disabled = false; btnEl.textContent = originalText; }
        }
      });
    }

    const sendWoAuthBtn = $("sendWoAuthBtn");
    if (sendWoAuthBtn) {
      // Only meaningful for already-created WOs.
      sendWoAuthBtn.style.display = isCreated ? "" : "none";
      sendWoAuthBtn.addEventListener("click", function () {
        sendAuthorization("work_order", null, sendWoAuthBtn);
      });
    }

    // Per-labor "Send for Authorization" link inside each block's 3-dot menu.
    if (blocksContainer) {
      blocksContainer.addEventListener("click", function (event) {
        const link = event.target.closest(".laborSendAuthBtn");
        if (!link) return;
        event.preventDefault();
        if (!isCreated || !workOrderId) {
          toast("Save the work order first before requesting authorization.", "error");
          return;
        }
        const blockEl = link.closest(".wo-labor");
        if (!blockEl) return;
        const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
        const idx = blocks.indexOf(blockEl);
        if (idx < 0) return;
        sendAuthorization("labor", idx, null);
      });
    }

    // Per-labor "Describe Issue" link — opens AI-powered modal to draft/polish
    // the issue text that will be sent to the customer for authorization.
    const describeModalEl = document.getElementById("describeIssueModal");
    const describeText = document.getElementById("describeIssueText");
    const describePolishBtn = document.getElementById("describeIssuePolishBtn");
    const describeSaveBtn = document.getElementById("describeIssueSaveBtn");
    const describeLangBadge = document.getElementById("describeIssueLangBadge");
    const describeOriginalWrap = document.getElementById("describeIssueOriginalWrap");
    const describeOriginal = document.getElementById("describeIssueOriginal");
    const describeCharCount = document.getElementById("describeIssueCharCount");
    const describeLaborLabel = document.getElementById("describeIssueLaborLabel");
    let describeModal = null;
    let describeActiveBlock = null;
    let describeActiveIdx = -1;

    function setDescribePolishLoading(loading) {
      if (!describePolishBtn) return;
      const label = describePolishBtn.querySelector(".describe-issue-polish-label");
      const spinner = describePolishBtn.querySelector(".describe-issue-polish-spinner");
      describePolishBtn.disabled = loading;
      if (label) label.style.display = loading ? "none" : "";
      if (spinner) spinner.style.display = loading ? "" : "none";
    }

    function updateDescribeCharCount() {
      if (describeCharCount && describeText) {
        describeCharCount.textContent = String(describeText.value.length);
      }
    }

    if (describeText) {
      describeText.addEventListener("input", updateDescribeCharCount);
    }

    if (describeModalEl && blocksContainer) {
      blocksContainer.addEventListener("click", function (event) {
        const link = event.target.closest(".laborDescribeIssueBtn");
        if (!link) return;
        event.preventDefault();
        const blockEl = link.closest(".wo-labor");
        if (!blockEl) return;
        const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
        const idx = blocks.indexOf(blockEl);
        if (idx < 0) return;

        describeActiveBlock = blockEl;
        describeActiveIdx = idx;

        const current = String(
          blockEl.dataset.issueDescription
          || blockEl.querySelector(".labor-issue-description")?.value
          || ""
        );
        if (describeText) describeText.value = current;
        if (describeLangBadge) describeLangBadge.textContent = "";
        if (describeOriginalWrap) describeOriginalWrap.style.display = "none";
        if (describeOriginal) describeOriginal.textContent = "";
        if (describeLaborLabel) describeLaborLabel.textContent = `(Labor #${idx + 1})`;
        updateDescribeCharCount();

        if (!describeModal) {
          describeModal = new bootstrap.Modal(describeModalEl);
        }
        describeModal.show();
      });
    }

    if (describePolishBtn) {
      describePolishBtn.addEventListener("click", async function () {
        if (!describeText) return;
        const text = describeText.value.trim();
        if (!text) {
          toast("Please type something first.", "error");
          return;
        }
        setDescribePolishLoading(true);
        try {
          const res = await fetch("/work_orders/api/ai/polish-issue", {
            method: "POST",
            headers: { "Accept": "application/json", "Content-Type": "application/json" },
            body: JSON.stringify({ text }),
          });
          const data = await res.json();
          if (!res.ok || !data || !data.ok) {
            throw new Error((data && (data.error || data.message)) || "Failed to polish text.");
          }
          if (describeOriginal) describeOriginal.textContent = text;
          if (describeOriginalWrap) describeOriginalWrap.style.display = "";
          describeText.value = String(data.polished || "");
          updateDescribeCharCount();
          if (describeLangBadge) {
            const lang = String(data.language || "").toUpperCase();
            describeLangBadge.textContent = data.is_english
              ? "Polished (EN)"
              : `Translated from ${lang || "auto"} → EN`;
          }
        } catch (err) {
          toast(err.message || "AI polish failed.", "error");
        } finally {
          setDescribePolishLoading(false);
        }
      });
    }

    if (describeSaveBtn) {
      describeSaveBtn.addEventListener("click", async function () {
        if (!describeActiveBlock || describeActiveIdx < 0 || !describeText) {
          if (describeModal) describeModal.hide();
          return;
        }
        const value = describeText.value.trim().slice(0, 4000);
        describeActiveBlock.dataset.issueDescription = value;
        const hidden = describeActiveBlock.querySelector(".labor-issue-description");
        if (hidden) hidden.value = value;

        // If WO already exists, persist immediately so the next Send for Authorization
        // sees the latest text even before a Save All round-trip.
        if (isCreated && workOrderId) {
          describeSaveBtn.disabled = true;
          ownWritesInFlight += 1;
          try {
            // Строку сервер ищет по labor_id (индекс в URL — для старых
            // вкладок): строки WO могли сдвинуться, пока страница открыта.
            // Пустой labor_id — строка ещё не сохранена: текст уйдёт с Save.
            // view_id — база страницы: сервер выводит из неё новую вьюху с
            // этим текстом, и следующий Save не путает свою запись с чужой.
            const res = await fetch(
              `/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/labors/${describeActiveIdx}/issue-description`,
              {
                method: "POST",
                headers: { "Accept": "application/json", "Content-Type": "application/json" },
                body: JSON.stringify({
                  text: value,
                  labor_id: String(describeActiveBlock.dataset.laborId || ""),
                  view_id: editViewId,
                }),
              }
            );
            const data = await res.json().catch(() => null);
            if (!res.ok || !data || !data.ok) {
              throw new Error((data && (data.message || data.error)) || "Failed to save.");
            }
            learnLaborsRev(data.labors_rev);
            adoptEditViewId(data.view_id);
            toast(data.saved === false
              ? "Issue description updated. It will be saved with the work order."
              : "Issue description saved.", "success");
          } catch (err) {
            toast(err.message || "Failed to save issue description.", "error");
            describeSaveBtn.disabled = false;
            return;
          } finally {
            ownWritesInFlight = Math.max(0, ownWritesInFlight - 1);
          }
          describeSaveBtn.disabled = false;
        } else {
          toast("Issue description updated. It will be saved with the work order.", "success");
        }

        if (describeModal) describeModal.hide();
      });
    }

    document.addEventListener("click", async function (event) {
      const btn = event.target.closest(".js-email-wo-payment-inline");
      if (!btn) return;
      if (!isCreated || !workOrderId) return;

      const paymentId = String(btn.dataset.paymentId || "").trim();
      if (!paymentId) return;

      openEmailModal("Send Payment Receipt", async function (emails, newContact) {
        const originalText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "Sending…";

        try {
          const payload = { emails: emails };
          if (newContact && newContact._save) {
            payload.new_contact = {
              first_name: newContact.first_name,
              last_name: newContact.last_name,
              email: newContact.email,
              phone: newContact.phone,
            };
          }
          const res = await fetch(`/work_orders/api/payments/${encodeURIComponent(paymentId)}/send-receipt`, {
            method: "POST",
            headers: { "Accept": "application/json", "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json();
          if (!res.ok || !data || !data.ok) {
            throw new Error((data && (data.error || data.message)) || "Failed to send receipt");
          }
          const sentList = Array.isArray(data.sent_to) ? data.sent_to.join(", ") : data.sent_to;
          toast("Receipt sent to " + sentList, "success");
        } catch (err) {
          toast(err.message || "Failed to send receipt.", "error");
          btn.disabled = false;
          btn.textContent = originalText;
        }
      });
    });

    // initial state
    if (addUnitBtn) {
      const initialCustomerId = String(customerSel?.value || "").trim();
      addUnitBtn.disabled = !initialCustomerId;
    }

    const initialCustomerId = String(customerSel?.value || "").trim();
    currentCustomerTaxable = getCustomerTaxable(customersData, initialCustomerId);
    renderCustomerInfoBlock(customersData, initialCustomerId);
    // For an already-created WO, prefer the per-WO override stored on the
    // totals snapshot so that a manual taxable toggle survives reloads.
    if (isCreated && totalsSnapshot && Object.prototype.hasOwnProperty.call(totalsSnapshot, "is_taxable")) {
      currentCustomerTaxable = !!totalsSnapshot.is_taxable;
    }
    const woTaxableToggle = $("woTaxableToggle");
    if (woTaxableToggle) {
      woTaxableToggle.checked = !!currentCustomerTaxable;
      woTaxableToggle.addEventListener("change", function () {
        currentCustomerTaxable = !!woTaxableToggle.checked;
        updateSalesTaxStateOnlyWarning();
        recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
      });
    }
    updateSalesTaxStateOnlyWarning();
    const initialDefaultRateCode = getCustomerDefaultLaborRate(customersData, initialCustomerId);
    applyDefaultLaborRateToAll(blocksContainer, initialDefaultRateCode, true);

    // Wire shop supply override input + reset button.
    const supplyGrandInputEl = $("shopSupplyGrandTotalInput");
    const supplyResetBtnEl = $("shopSupplyResetBtn");
    if (supplyGrandInputEl) {
      supplyGrandInputEl.addEventListener("input", function () {
        const raw = String(supplyGrandInputEl.value || "").trim();
        if (raw === "") {
          shopSupplyManualOverride = null;
        } else {
          const v = toNum(raw);
          shopSupplyManualOverride = (Number.isFinite(v) && v >= 0) ? round2(v) : null;
        }
        recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
      });
      supplyGrandInputEl.addEventListener("blur", function () {
        const v = toNum(supplyGrandInputEl.value);
        supplyGrandInputEl.value = money(Number.isFinite(v) && v >= 0 ? round2(v) : 0);
      });
    }
    if (supplyResetBtnEl) {
      supplyResetBtnEl.addEventListener("click", function () {
        shopSupplyManualOverride = null;
        recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
      });
    }

    // Скидка: у сохранённого WO — из снимка тоталов (до первого пересчёта).
    // Полей ввода нет у пользователя без права на скидку — он видит только
    // уже стоящую скидку, а сервер его форме скидку менять не даёт.
    if (isCreated && totalsSnapshot) {
      setDiscountState(totalsSnapshot.discount_type, totalsSnapshot.discount_value);
    }
    const discountTypeSelect = $("discountTypeSelect");
    const discountValueInput = $("discountValueInput");
    if (discountTypeSelect && discountValueInput) {
      const showDiscountValue = () => {
        discountValueInput.value = discountValue > 0
          ? (discountType === "percent" ? String(discountValue) : money(discountValue))
          : "";
      };
      discountTypeSelect.value = discountType;
      showDiscountValue();
      const onDiscountEdit = () => {
        setDiscountState(discountTypeSelect.value, discountValueInput.value);
        recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
      };
      discountValueInput.addEventListener("input", onDiscountEdit);
      discountTypeSelect.addEventListener("change", onDiscountEdit);
      // Пустое поле = скидки нет; мусор и отрицательное стираются.
      discountValueInput.addEventListener("blur", showDiscountValue);
    }

    recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);

    if (isCreated) {
      applyTotalsSnapshotToUi(blocksContainer, totalsSnapshot, shopSupplyPct);
      
      // ✅ Mileage of an existing work order = what it was at that time (the
      // snapshot stored on the WO). The unit's current mileage is used only
      // for old WOs that have no snapshot.
      (async () => {
        const storedMileage = String(unitMileageInput?.dataset?.woMileage || "").trim();
        if (storedMileage) {
          if (unitMileageInput) {
            unitMileageInput.value = storedMileage;
            unitMileageInput.style.color = "";
          }
          if (unitMileageHidden) unitMileageHidden.value = storedMileage;
          mileageConfirmed = true;
          return;
        }
        const selectedUnitId = String(unitSel?.value || "").trim();
        if (selectedUnitId) {
          const unitDetails = await fetchUnitDetails(selectedUnitId);
          if (unitDetails) {
            if (unitMileageInput) {
              unitMileageInput.value = unitDetails.mileage || "";
              unitMileageInput.style.color = "";
              if (unitMileageHidden) unitMileageHidden.value = unitDetails.mileage || "";
            }
            mileageConfirmed = true; // already-created WO — no need to re-confirm
          }
        }
      })();

      loadWorkOrderTimeline();
    } else {
      // New WO — hide editor until unit selected and mileage confirmed
      refreshEditorGate();
    }

    // Payment modal handler
    function _genTempId() {
      var h = ''; for (var i = 0; i < 24; i++) h += Math.floor(Math.random() * 16).toString(16); return h;
    }
    var _paymentPendingAttId = "";

    const paymentSubmitBtn = $("paymentSubmitBtn");
    paymentSubmitBtn?.addEventListener("click", async function () {
      if (!isCreated || !workOrderId) return;

      if (document.getElementById("paymentModal")?.dataset.nothingToPay === "1") {
        const closeBtn = this;
        const closeText = closeBtn.textContent;
        closeBtn.disabled = true;
        closeBtn.textContent = "Saving...";
        try {
          const res = await fetch(`/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/mark-paid`, {
            method: "POST",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: "{}",
          });
          const data = await res.json().catch(() => null);
          if (!res.ok || !data || !data.ok) {
            throw new Error((data && (data.message || data.error)) || "Failed to mark the work order as paid.");
          }
          bootstrap.Modal.getInstance(document.getElementById("paymentModal"))?.hide();
          workOrderStatus = "paid";
          applyStateFromStatus();
          await loadWorkOrderTimeline();
          toast("Work order marked as paid.", "success");
        } catch (e) {
          toast(e.message || "Failed to mark the work order as paid.", "error");
        } finally {
          closeBtn.disabled = false;
          closeBtn.textContent = closeText;
        }
        return;
      }

      const amount = parseFloat(document.getElementById("paymentAmountInput").value || "0");
      const paymentMethod = document.getElementById("paymentMethodInput").value;
      const notes = document.getElementById("paymentNotesInput").value;
      const paymentDate = paymentDateInput ? String(paymentDateInput.value || "").trim() : "";

      if (amount <= 0) {
        toast("Please enter a valid payment amount.");
        return;
      }

      if (!paymentDate) {
        toast("Please select payment date.");
        return;
      }

      const btn = this;
      const originalText = btn.textContent;
      btn.disabled = true;
      btn.textContent = "Saving...";

      try {
        const res = await fetch(`/work_orders/api/work_orders/${encodeURIComponent(workOrderId)}/payment`, {
          method: "POST",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify({
            amount,
            payment_method: paymentMethod,
            notes,
            payment_date: paymentDate,
            pending_attachment_id: _paymentPendingAttId || ""
          })
        });

        const data = await res.json();
        if (!data.ok) throw new Error(data.message || data.error || "Failed to record payment");

        // Close modal
        const modal = bootstrap.Modal.getInstance(document.getElementById("paymentModal"));
        modal.hide();

        // If fully paid, update button states
        if (data.is_fully_paid) {
          workOrderStatus = "paid";
          applyStateFromStatus();
        } else {
          workOrderStatus = "open";
          applyStateFromStatus();
        }

        await loadWorkOrderTimeline();

        toast("Payment recorded successfully!");
      } catch (e) {
        toast(e.message || "Failed to record payment.");
      } finally {
        btn.disabled = false;
        btn.textContent = originalText;
      }
    });

    applyStateFromStatus();

    // ── Prefill from the calendar / URL query params ──
    // presets=id,id     — apply service presets block by block;
    // mechanic_ids=a,b  — the appointment's crew (fallback: mechanic_id, the
    //                     first mechanic): every prefilled block without
    //                     assignments gets the whole crew, shares split evenly
    //                     and summing to 100 — base = floor(10000 / n) / 100,
    //                     the first mechanic takes the remainder
    //                     (33.34 / 33.33 / 33.33), one mechanic = 100;
    // note              — appointment note: labor description of the first
    //                     block when it has none and the note fits the field
    //                     (<= 200 chars), otherwise that block's issue
    //                     description (hidden field + dataset, so the
    //                     "Describe Issue" modal shows it; max 4000 chars).
    if (!isCreated) {
      const urlParams = new URLSearchParams(window.location.search);
      const presetsParam = urlParams.get("presets");
      const crewParam = String(urlParams.get("mechanic_ids") || urlParams.get("mechanic_id") || "").trim();
      const noteParam = String(urlParams.get("note") || "").trim().slice(0, 4000);
      const presetIds = presetsParam
        ? presetsParam.split(",").map(s => s.trim()).filter(Boolean)
        : [];

      // crew members known to the shop (assignable mechanics), URL order, no duplicates
      const prefillCrew = [];
      crewParam.split(",").map(s => s.trim()).filter(Boolean).forEach((id) => {
        if (prefillCrew.some((m) => String(m?.id || "") === id)) return;
        const found = Array.isArray(mechanicsData)
          ? mechanicsData.find((m) => String(m?.id || "") === id)
          : null;
        if (found) prefillCrew.push(found);
      });

      function crewShares(n) {
        if (n <= 0) return [];
        if (n === 1) return [100];
        const base = Math.floor(10000 / n) / 100;
        const shares = new Array(n).fill(base);
        shares[0] = round2(100 - base * (n - 1));
        return shares;
      }
      const crewShareList = crewShares(prefillCrew.length);
      const crewAssignments = prefillCrew.map((m, i) => ({
        user_id: String(m.id || ""),
        name: String(m.name || ""),
        role: String(m.role || ""),
        percent: crewShareList[i],
      }));

      function applyCalendarExtras() {
        const blocks = Array.from(blocksContainer.querySelectorAll(".wo-labor"));
        if (!blocks.length) return;
        if (crewAssignments.length) {
          blocks.forEach((blockEl) => {
            if (getLaborAssignments(blockEl).length) return;
            setLaborAssignments(blockEl, crewAssignments.map((a) => ({ ...a })));
          });
        }
        if (noteParam) {
          const first = blocks[0];
          const descInput = first.querySelector(".labor-description");
          const issueInput = first.querySelector(".labor-issue-description");
          const hasIssue = !!String(first.dataset.issueDescription || issueInput?.value || "").trim();
          if (descInput && !String(descInput.value || "").trim() && noteParam.length <= 200) {
            descInput.value = noteParam;
          } else if (!hasIssue) {
            first.dataset.issueDescription = noteParam;
            if (issueInput) issueInput.value = noteParam;
          }
        }
      }

      if (presetIds.length > 0) {
        (async function () {
          try {
            // Ensure editor is enabled before applying presets
            if (editor) editor.disabled = false;

            for (let i = 0; i < presetIds.length; i++) {
              let blockEl;
              if (i === 0) {
                blockEl = blocksContainer.querySelector(".wo-labor");
              } else {
                blockEl = cloneBlock(blocksContainer);
                setupMiscChargeButton(blockEl);
                Array.from(blocksContainer.querySelectorAll(".wo-labor")).forEach((b, idx) => renumberBlock(b, idx));
              }
              if (blockEl) {
                await applyPresetToBlock(presetIds[i], blockEl, blocksContainer, pricing, laborRates, shopSupplyPct);
              }
            }
            applyCalendarExtras();
            recalcAll(blocksContainer, pricing, laborRates, shopSupplyPct);
          } catch (err) {
            console.error("[WO auto-apply presets] error:", err);
            toast("Could not apply presets from the calendar.");
          }
        })();
      } else if (crewAssignments.length || noteParam) {
        if (editor) editor.disabled = false;
        applyCalendarExtras();
      }
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initWorkOrderDetailsPage, { once: true });
  } else {
    initWorkOrderDetailsPage();
  }
})();
