// Annual Vehicle Inspection (AVIR) — общая логика модалки.
// Разметка — components/annual_inspection.html (macro annual_inspection_modal).
// Новая инспекция: window.AnnualInspection.open({customer_id, unit_id, vin, ...})
// или кнопка с [data-avi-open] и data-avi-* атрибутами.
// Правка сохранённой: window.AnnualInspection.edit(id) или кнопка с
// [data-avi-edit="<id>"] — тот же диалог, заполненный записью.
//
// Все обработчики висят на document и ищут модалку в момент события: живой
// поиск на странице (public.js) подменяет .app-main-col вместе с модалкой, а
// этот скрипт выполняется один раз — ссылка на элемент, взятая при загрузке,
// после подмены указывала бы на модалку, которой в документе уже нет.
(function () {
  "use strict";

  if (window.AnnualInspection) return;

  const MODAL_ID = "annualInspectionModal";
  const API = "/work_orders/api/annual_inspections";

  const TITLE_NEW = "Annual Vehicle Inspection";
  const TITLE_EDIT = "Edit Annual Vehicle Inspection";
  const SAVE_NEW = "Create Inspection";
  const SAVE_EDIT = "Save Changes";

  // Коды отказов сервера -> текст для человека.
  const ERROR_TEXT = {
    forbidden: "You don't have permission to do this.",
    inspection_not_found: "This inspection no longer exists. Reload the page.",
    invalid_inspection_id: "This inspection no longer exists. Reload the page.",
    unit_not_found: "The unit was not found or is deactivated.",
    vin_required: "VIN is required.",
    shop_db_missing: "Shop database not configured.",
  };

  // Контекст текущего открытия (не редактируется в форме).
  // standalone — инспекция без юнита в системе (страница Perks);
  // inspection_id — правка сохранённой записи, а не создание новой.
  let ctx = { customer_id: "", unit_id: "", work_order_id: "", inspection_id: "", reload_after: false, standalone: false };
  let previewUrl = null;
  let previewSeq = 0;
  let filledFromRecord = false;

  const byId = (id) => document.getElementById(id);
  const modal = () => byId(MODAL_ID);
  const val = (id) => String(byId(id)?.value || "").trim();

  function setVal(id, value) {
    const el = byId(id);
    if (el) el.value = String(value == null ? "" : value).trim();
  }

  // Дата диалога — flatpickr с отдельным видимым полем (public.js): одного
  // el.value мало, picker надо синхронизировать.
  function setDate(id, ymd) {
    const el = byId(id);
    if (!el) return;
    el.value = ymd || "";
    if (el._flatpickr) el._flatpickr.setDate(ymd || null, false, "Y-m-d");
  }

  function readJson(id, fallback) {
    try {
      return JSON.parse(byId(id)?.textContent || "") ?? fallback;
    } catch (err) {
      return fallback;
    }
  }

  function debounce(fn, ms) {
    let t = null;
    return function () {
      clearTimeout(t);
      t = setTimeout(fn, ms);
    };
  }

  function toast(message, icon) {
    if (typeof Swal !== "undefined") {
      Swal.fire({ toast: true, position: "bottom-end", icon: icon || "success", title: message, showConfirmButton: false, timer: 3000 });
    }
  }

  function errorText(data, fallback) {
    const code = data && data.error;
    return ERROR_TEXT[code] || code || fallback;
  }

  // С чем модалка пришла с сервера: сегодняшняя дата, текущий пользователь,
  // магазин. После правки старой записи новая инспекция начинается с этих
  // значений, а не с даты и инспектора той записи.
  const serverDefaults = new WeakMap();

  function rememberDefaults() {
    const el = modal();
    if (!el || serverDefaults.has(el)) return;
    serverDefaults.set(el, {
      date: val("aviDateInput"),
      inspector: val("aviInspectorInput"),
      agency: val("aviAgencyInput"),
      vehicleType: val("aviVehicleTypeSelect"),
      repairedDate: String(el.querySelector(".avi-rdate")?.value || ""),
    });
  }

  function restoreDefaults() {
    const el = modal();
    const defaults = el && serverDefaults.get(el);
    if (!defaults) return;
    setDate("aviDateInput", defaults.date);
    setVal("aviInspectorInput", defaults.inspector);
    setVal("aviAgencyInput", defaults.agency);
    setVal("aviVehicleTypeSelect", defaults.vehicleType);
    const qualified = byId("aviQualifiedCheck");
    if (qualified) qualified.checked = true;
    el.querySelectorAll(".avi-rdate").forEach((rdate) => { rdate.value = defaults.repairedDate; });
  }

  function setMode(editing) {
    const title = byId("aviModalTitle");
    if (title) title.textContent = editing ? TITLE_EDIT : TITLE_NEW;
    const saveBtn = byId("aviSaveBtn");
    if (saveBtn) saveBtn.textContent = editing ? SAVE_EDIT : SAVE_NEW;
  }

  function showModal() {
    const el = modal();
    if (el && window.bootstrap && window.bootstrap.Modal) {
      window.bootstrap.Modal.getOrCreateInstance(el).show();
    }
  }

  function hideModal() {
    const el = modal();
    if (el && window.bootstrap && window.bootstrap.Modal) {
      window.bootstrap.Modal.getInstance(el)?.hide();
    }
  }

  const checklistRows = () => document.querySelectorAll("#aviChecklist .avi-item");

  function collectComponents() {
    const out = {};
    checklistRows().forEach((row) => {
      const key = row.getAttribute("data-avi-key");
      if (!key) return;
      const checked = row.querySelector(".avi-status:checked");
      if (!checked) return; // неотмеченный пункт — пустая клетка в форме
      const entry = { status: checked.value };
      if (checked.value === "repair") {
        const rdate = row.querySelector(".avi-rdate");
        if (rdate && rdate.value) entry.repaired_date = rdate.value;
      }
      out[key] = entry;
    });
    return out;
  }

  function collectFields() {
    return {
      customer_id: ctx.customer_id,
      unit_id: ctx.unit_id,
      work_order_id: ctx.work_order_id || "",
      report_number: val("aviReportNumberInput"),
      fleet_unit_number: val("aviUnitNumberInput"),
      date: val("aviDateInput"),
      motor_carrier_operator: val("aviCarrierInput"),
      address: val("aviAddressInput"),
      city_state_zip: val("aviCityStateZipInput"),
      inspector_name: val("aviInspectorInput"),
      inspector_qualified: !!byId("aviQualifiedCheck")?.checked,
      vin: val("aviVinInput").toUpperCase(),
      inspection_agency: val("aviAgencyInput"),
      vehicle_type: val("aviVehicleTypeSelect"),
      components: collectComponents(),
    };
  }

  async function refreshPreview() {
    if (!byId("aviPreviewFrame")) return;
    const seq = ++previewSeq;
    // Чеклист не помещается в query string — превью запрашивается POST'ом,
    // PDF отдаётся в iframe через blob URL.
    try {
      const res = await fetch(`${API}/preview-pdf`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(collectFields()),
      });
      if (!res.ok) return;
      const blob = await res.blob();
      // Пока PDF собирался, поля поменяли ещё раз — этот лист уже устарел.
      if (seq !== previewSeq) return;
      const frame = byId("aviPreviewFrame");
      if (!frame) return;
      if (previewUrl) URL.revokeObjectURL(previewUrl);
      previewUrl = URL.createObjectURL(blob);
      frame.src = `${previewUrl}#toolbar=0&navpanes=0`;
    } catch (err) {
      console.error("AVI preview failed", err);
    }
  }
  const debouncedPreview = debounce(refreshPreview, 600);

  // Один статус на весь чеклист; null — пустая форма без отметок.
  function setChecklist(status) {
    checklistRows().forEach((row) => {
      row.querySelectorAll(".avi-status").forEach((radio) => {
        radio.checked = status !== null && radio.value === status;
      });
      const rdate = row.querySelector(".avi-rdate");
      if (rdate) rdate.style.display = "none";
    });
    debouncedPreview();
  }

  // Отметки сохранённой инспекции — ровно как записаны: пункт без отметки
  // остаётся пустым, пресет типа техники поверх не накладывается.
  function fillChecklist(components) {
    components = components || {};
    checklistRows().forEach((row) => {
      const state = components[row.getAttribute("data-avi-key")] || {};
      row.querySelectorAll(".avi-status").forEach((radio) => {
        radio.checked = radio.value === state.status;
      });
      const rdate = row.querySelector(".avi-rdate");
      if (!rdate) return;
      if (state.status === "repair") rdate.value = state.repaired_date || "";
      rdate.style.display = state.status === "repair" ? "" : "none";
    });
  }

  // Пресет OK/NA по типу техники (пункты вне пресета не трогаем)
  function applyTypeDefaults() {
    const defaults = readJson("aviTypeDefaults", {})[val("aviVehicleTypeSelect")];
    if (!defaults) return;
    checklistRows().forEach((row) => {
      const status = defaults[row.getAttribute("data-avi-key")];
      if (!status) return;
      row.querySelectorAll(".avi-status").forEach((radio) => {
        radio.checked = radio.value === status;
      });
      const rdate = row.querySelector(".avi-rdate");
      if (rdate) rdate.style.display = status === "repair" ? "" : "none";
    });
    debouncedPreview();
  }

  function showError(msg) {
    const errEl = byId("aviError");
    if (errEl) {
      errEl.textContent = msg;
      errEl.style.display = msg ? "" : "none";
    }
    // Модалка длинная: ошибка у полей может быть за пределами экрана,
    // поэтому дублируем тостом и подскролливаем к самим полям.
    if (msg) {
      toast(msg, "error");
      errEl?.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  async function save(btn) {
    const editing = !!ctx.inspection_id;
    const payload = collectFields();

    if (!payload.unit_id && !ctx.standalone) { showError("Select a unit first."); return; }
    if (!payload.vin) { showError("VIN is required."); return; }
    if (!payload.vehicle_type) { showError("Select a vehicle type."); return; }

    const failText = editing ? "Could not save the inspection." : "Could not create the inspection.";
    btn.disabled = true;
    try {
      const url = editing ? `${API}/${encodeURIComponent(ctx.inspection_id)}/update` : `${API}/create`;
      const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify(payload),
      });
      const data = await res.json().catch(() => null);
      if (!data || !data.ok) throw new Error(errorText(data, failText));

      hideModal();
      toast(editing ? "Annual inspection updated" : "Annual inspection created", "success");
      const savedId = data.id || ctx.inspection_id;
      if (savedId) {
        window.location.href = `${API}/${encodeURIComponent(savedId)}/download-pdf`;
      }
      // Страницы с карточкой инспекции просят перезагрузку, чтобы показать
      // свежую запись; пауза — чтобы успел стартовать download PDF.
      if (ctx.reload_after) {
        setTimeout(() => window.location.reload(), 1500);
      }
    } catch (err) {
      showError(err.message || failText);
    } finally {
      btn.disabled = false;
    }
  }

  function open(options) {
    options = options || {};
    rememberDefaults();
    ctx = {
      customer_id: String(options.customer_id || ""),
      unit_id: String(options.unit_id || ""),
      work_order_id: String(options.work_order_id || ""),
      inspection_id: "",
      reload_after: !!options.reload_after,
      standalone: !!options.standalone,
    };

    if (filledFromRecord) restoreDefaults();
    filledFromRecord = false;

    setVal("aviReportNumberInput", "");
    setVal("aviUnitNumberInput", options.unit_number || "");
    setVal("aviCarrierInput", options.carrier || "");
    setVal("aviAddressInput", options.address || "");
    setVal("aviCityStateZipInput", "");
    setVal("aviVinInput", String(options.vin || "").toUpperCase());
    setMode(false);
    showError("");

    showModal();
    setChecklist("ok");     // каждая новая инспекция начинается со всех OK
    applyTypeDefaults();    // если тип уже выбран — сразу его пресет
    refreshPreview();
  }

  // Правка сохранённой инспекции: поля и чеклист — из записи.
  async function edit(inspectionId) {
    inspectionId = String(inspectionId || "");
    if (!inspectionId || !modal()) return;

    let item = null;
    try {
      const res = await fetch(`${API}/${encodeURIComponent(inspectionId)}`, { headers: { "Accept": "application/json" } });
      const data = await res.json().catch(() => null);
      if (!data || !data.ok || !data.item) throw new Error(errorText(data, "Could not open the inspection."));
      item = data.item;
    } catch (err) {
      toast(err.message || "Could not open the inspection.", "error");
      return;
    }

    rememberDefaults();
    filledFromRecord = true;
    ctx = {
      customer_id: String(item.customer_id || ""),
      unit_id: String(item.unit_id || ""),
      work_order_id: String(item.work_order_id || ""),
      inspection_id: String(item.id || inspectionId),
      reload_after: true,           // список на странице должен показать правку
      standalone: !item.unit_id,
    };

    setDate("aviDateInput", item.date);
    setVal("aviReportNumberInput", item.report_number);
    setVal("aviUnitNumberInput", item.fleet_unit_number);
    setVal("aviCarrierInput", item.motor_carrier_operator);
    setVal("aviAddressInput", item.address);
    setVal("aviCityStateZipInput", item.city_state_zip);
    setVal("aviInspectorInput", item.inspector_name);
    setVal("aviVinInput", String(item.vin || "").toUpperCase());
    setVal("aviAgencyInput", item.inspection_agency);
    setVal("aviVehicleTypeSelect", item.vehicle_type);
    const qualified = byId("aviQualifiedCheck");
    if (qualified) qualified.checked = item.inspector_qualified !== false;
    fillChecklist(item.components);
    setMode(true);
    showError("");

    showModal();
    refreshPreview();
  }

  // Поля и чеклист: любое изменение внутри модалки обновляет превью.
  function onFieldChange(e) {
    const target = e.target;
    if (!target || !target.closest || !target.closest(`#${MODAL_ID}`)) return;
    if (e.type === "change") {
      if (target.classList.contains("avi-status")) {
        const rdate = target.closest(".avi-item")?.querySelector(".avi-rdate");
        if (rdate) rdate.style.display = target.value === "repair" ? "" : "none";
      }
      if (target.id === "aviVehicleTypeSelect") applyTypeDefaults();
    }
    debouncedPreview();
  }
  document.addEventListener("input", onFieldChange);
  document.addEventListener("change", onFieldChange);

  async function deleteInspection(btn) {
    const inspectionId = btn.getAttribute("data-avi-delete");
    if (!inspectionId) return;

    const confirmed = typeof Swal !== "undefined"
      ? (await Swal.fire({
          icon: "warning",
          title: "Delete this inspection?",
          text: "The inspection record and its PDF will no longer be available.",
          showCancelButton: true,
          confirmButtonText: "Delete",
          confirmButtonColor: "#dc3545",
        })).isConfirmed
      : window.confirm("Delete this inspection?");
    if (!confirmed) return;

    btn.disabled = true;
    try {
      const res = await fetch(`${API}/${encodeURIComponent(inspectionId)}/delete`, { method: "POST" });
      const data = await res.json().catch(() => null);
      if (!data || !data.ok) throw new Error(errorText(data, "Could not delete the inspection."));
      window.location.reload();
    } catch (err) {
      btn.disabled = false;
      toast(err.message || "Could not delete the inspection.", "error");
    }
  }

  document.addEventListener("click", (e) => {
    const target = e.target;
    if (!target || !target.closest) return;

    // Кнопки с data-avi-open открывают модалку с контекстом из data-атрибутов
    const openBtn = target.closest("[data-avi-open]");
    if (openBtn) {
      e.preventDefault();
      e.stopPropagation();
      open({
        unit_id: openBtn.getAttribute("data-avi-unit-id"),
        customer_id: openBtn.getAttribute("data-avi-customer-id"),
        vin: openBtn.getAttribute("data-avi-vin"),
        unit_number: openBtn.getAttribute("data-avi-unit-number"),
        carrier: openBtn.getAttribute("data-avi-carrier"),
        address: openBtn.getAttribute("data-avi-address"),
        reload_after: openBtn.getAttribute("data-avi-reload") === "1",
        standalone: openBtn.getAttribute("data-avi-standalone") === "1",
      });
      return;
    }

    const editBtn = target.closest("[data-avi-edit]");
    if (editBtn) {
      e.preventDefault();
      e.stopPropagation();
      edit(editBtn.getAttribute("data-avi-edit"));
      return;
    }

    // Удаление инспекции из реестра (кнопки с data-avi-delete="<id>")
    const deleteBtn = target.closest("[data-avi-delete]");
    if (deleteBtn) {
      e.preventDefault();
      deleteInspection(deleteBtn);
      return;
    }

    if (!target.closest(`#${MODAL_ID}`)) return;
    const saveBtn = target.closest("#aviSaveBtn");
    if (saveBtn) { save(saveBtn); return; }
    if (target.closest("#aviAllOkBtn")) { setChecklist("ok"); return; }
    // Clear = пустая форма (никаких отметок) — для заполнения от руки.
    if (target.closest("#aviClearBtn")) setChecklist(null);
  });

  window.AnnualInspection = { open: open, edit: edit };
})();
