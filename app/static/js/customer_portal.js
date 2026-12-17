// Клиентский портал (templates/public/customer_portal/dashboard.html).
//
// - Вкладки грузятся фрагментами при первом показе (data-portal-url на кнопке).
// - Одна строка поиска на все вкладки: запрос уходит параметром q, список
//   ищется на сервере (он постраничный). Вкладка перечитывается, когда её
//   поиск или фильтр по юниту отстали от текущих; ответ на устаревший запрос
//   отбрасывается, чтобы быстрый набор не подменял результат старым.
// - Клик по юниту фильтрует Work Orders / Payments / Authorizations.
// - Unit # клиент правит сам: карандаш в ячейке → поле → Save.
(function () {
  "use strict";

  if (!document.getElementById("portalTabs")) return;

  // Вкладки, которые учитывают фильтр по юниту.
  var FILTERABLE = ["#tab-pane-work-orders", "#tab-pane-payments", "#tab-pane-authorizations"];
  // Вкладки, где показана подпись юнита: после смены номера их перечитываем.
  var SHOW_UNIT_LABEL = ["#tab-pane-work-orders", "#tab-pane-maintenance"];
  var SEARCH_DELAY_MS = 300;

  var loaded = Object.create(null);      // pane selector -> { unitId, q } | null
  var requestSeq = Object.create(null);  // pane selector -> номер последнего запроса
  var selectedUnitId = null;
  var searchQuery = "";
  var searchTimer = null;

  var searchInput = document.getElementById("portalSearch");
  var searchClear = document.getElementById("portalSearchClear");

  function notify(message, type) {
    if (window.appAlert) window.appAlert(message, type || "info");
    else window.alert(message);
  }

  function paneEl(sel) { return document.querySelector(sel); }
  function btnFor(sel) { return document.querySelector('#portalTabs [data-bs-target="' + sel + '"]'); }
  function unitFor(sel) { return FILTERABLE.indexOf(sel) !== -1 ? selectedUnitId : null; }

  function activePaneSel() {
    var pane = document.querySelector("#portalTabsContent .tab-pane.active");
    return pane ? "#" + pane.id : null;
  }

  function buildUrl(baseUrl, opts) {
    var u = new URL(baseUrl, window.location.origin);
    if (opts && opts.unitId) u.searchParams.set("unit_id", opts.unitId);
    if (opts && opts.q) u.searchParams.set("q", opts.q);
    if (opts && opts.offset) u.searchParams.set("offset", opts.offset);
    return u.toString();
  }

  function isFresh(sel) {
    var state = loaded[sel];
    return !!state && state.q === searchQuery && state.unitId === unitFor(sel);
  }

  function showLoader(pane) {
    pane.innerHTML =
      '<div class="portal-tab-loader">' +
      '<span class="spinner-border text-success" role="status" aria-hidden="true"></span>' +
      "Loading…</div>";
  }

  function loadTab(targetSel) {
    var btn = btnFor(targetSel);
    var pane = paneEl(targetSel);
    if (!btn || !pane) return;

    var unitId = unitFor(targetSel);
    var q = searchQuery;
    var seq = (requestSeq[targetSel] || 0) + 1;
    requestSeq[targetSel] = seq;

    // Уже показанный список не меняем на спиннер при каждой букве поиска —
    // он лишь бледнеет, пока едет ответ.
    if (pane.querySelector(".portal-tab-loader") || !pane.children.length) showLoader(pane);
    else pane.classList.add("portal-pane-busy");

    fetch(buildUrl(btn.getAttribute("data-portal-url"), { unitId: unitId, q: q }),
          { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.text();
      })
      .then(function (html) {
        if (requestSeq[targetSel] !== seq) return;  // уже ушёл более новый запрос
        pane.classList.remove("portal-pane-busy");
        pane.innerHTML = html;
        loaded[targetSel] = { unitId: unitId, q: q };
      })
      .catch(function () {
        if (requestSeq[targetSel] !== seq) return;
        pane.classList.remove("portal-pane-busy");
        loaded[targetSel] = null;
        pane.innerHTML =
          '<div class="text-danger small p-2">Failed to load. ' +
          '<button type="button" class="btn btn-link btn-sm p-0 align-baseline portal-retry-btn">Retry</button></div>';
      });
  }

  function refreshActive() {
    var sel = activePaneSel();
    if (sel && !isFresh(sel)) loadTab(sel);
  }

  function activateTab(targetSel) {
    var btn = btnFor(targetSel);
    if (btn && window.bootstrap && window.bootstrap.Tab) {
      window.bootstrap.Tab.getOrCreateInstance(btn).show();
    }
  }

  // ---------- поиск ----------

  function updateSearchHint(sel) {
    var btn = sel ? btnFor(sel) : null;
    var hint = btn ? btn.getAttribute("data-portal-search-hint") : "";
    if (searchInput && hint) searchInput.setAttribute("placeholder", hint);
  }

  function setSearch(value) {
    var q = String(value || "").replace(/\s+/g, " ").trim();
    if (searchClear) searchClear.classList.toggle("d-none", !(searchInput && searchInput.value));
    if (q === searchQuery) return;
    searchQuery = q;
    refreshActive();
  }

  function clearSearch() {
    if (searchTimer) window.clearTimeout(searchTimer);
    if (searchInput) searchInput.value = "";
    setSearch("");
  }

  if (searchInput) {
    searchInput.addEventListener("input", function () {
      if (searchTimer) window.clearTimeout(searchTimer);
      if (searchClear) searchClear.classList.toggle("d-none", !searchInput.value);
      searchTimer = window.setTimeout(function () { setSearch(searchInput.value); }, SEARCH_DELAY_MS);
    });
    searchInput.addEventListener("keydown", function (e) {
      if (e.key === "Enter") {
        e.preventDefault();
        if (searchTimer) window.clearTimeout(searchTimer);
        setSearch(searchInput.value);
      } else if (e.key === "Escape" && searchInput.value) {
        e.preventDefault();
        clearSearch();
      }
    });
  }
  if (searchClear) {
    searchClear.addEventListener("click", function () {
      clearSearch();
      if (searchInput) searchInput.focus();
    });
  }

  // ---------- Unit # правит клиент ----------

  function unitNumberCell(el) { return el.closest(".portal-unit-number-cell"); }

  function stopUnitNumberEdit(cell) {
    var form = cell.querySelector(".portal-unit-number-form");
    if (form) form.remove();
    var view = cell.querySelector(".portal-unit-number-view");
    if (view) view.classList.remove("d-none");
  }

  function startUnitNumberEdit(cell) {
    if (cell.querySelector(".portal-unit-number-form")) return;
    var view = cell.querySelector(".portal-unit-number-view");
    var form = document.createElement("div");
    form.className = "input-group input-group-sm portal-unit-number-form";
    form.innerHTML =
      '<input type="text" class="form-control" placeholder="Unit #" aria-label="Unit number" autocomplete="off">' +
      '<button type="button" class="btn btn-success portal-unit-number-save">Save</button>' +
      '<button type="button" class="btn btn-outline-secondary portal-unit-number-cancel">Cancel</button>';
    var input = form.querySelector("input");
    input.maxLength = parseInt(cell.getAttribute("data-unit-number-max") || "30", 10);
    input.value = cell.getAttribute("data-unit-number") || "";
    if (view) view.classList.add("d-none");
    cell.appendChild(form);
    input.focus();
    input.select();
  }

  function applyUnitNumber(cell, data) {
    var number = String(data.unit_number || "");
    cell.setAttribute("data-unit-number", number);
    var text = cell.querySelector(".portal-unit-number-text");
    if (text) text.textContent = number || "—";
    var add = cell.querySelector(".portal-unit-number-add");
    if (add) add.classList.toggle("d-none", !!number);
    var row = cell.closest("tr");
    if (row && data.unit_label) {
      row.setAttribute("data-unit-label", data.unit_label);
      var history = row.querySelector(".portal-unit-history-btn");
      if (history) history.setAttribute("data-unit-label", data.unit_label);
    }
  }

  function saveUnitNumber(cell) {
    var form = cell.querySelector(".portal-unit-number-form");
    if (!form || form.getAttribute("data-busy") === "1") return;
    var input = form.querySelector("input");
    var value = String(input.value || "").replace(/\s+/g, " ").trim();
    if (value === (cell.getAttribute("data-unit-number") || "")) {
      stopUnitNumberEdit(cell);
      return;
    }

    form.setAttribute("data-busy", "1");
    var buttons = form.querySelectorAll("button");
    buttons.forEach(function (b) { b.disabled = true; });

    fetch(cell.getAttribute("data-update-url"), {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ unit_number: value }),
    })
      .then(function (r) {
        return r.json().catch(function () { return null; }).then(function (data) {
          if (!r.ok || !data || data.ok !== true) {
            throw new Error((data && data.message) || ("Could not save the unit number (" + r.status + ")."));
          }
          return data;
        });
      })
      .then(function (data) {
        applyUnitNumber(cell, data);
        stopUnitNumberEdit(cell);
        // Подпись юнита показана и на других вкладках — перечитаем их при показе.
        SHOW_UNIT_LABEL.forEach(function (sel) { loaded[sel] = null; });
        notify(data.message || "Unit number saved.", "success");
      })
      .catch(function (err) {
        form.removeAttribute("data-busy");
        buttons.forEach(function (b) { b.disabled = false; });
        notify(err.message || "Could not save the unit number.", "error");
        input.focus();
      });
  }

  // ---------- вкладки ----------

  document.querySelectorAll('#portalTabs [data-bs-toggle="tab"]').forEach(function (btn) {
    btn.addEventListener("shown.bs.tab", function (e) {
      var sel = e.target.getAttribute("data-bs-target");
      updateSearchHint(sel);
      if (!isFresh(sel)) loadTab(sel);
    });
  });

  var initial = activePaneSel();
  if (initial) {
    updateSearchHint(initial);
    loadTab(initial);
  }

  document.addEventListener("keydown", function (e) {
    // Поле номера юнита: Enter сохраняет, Esc отменяет.
    var numberInput = e.target.closest ? e.target.closest(".portal-unit-number-form input") : null;
    if (numberInput) {
      if (e.key === "Enter") {
        e.preventDefault();
        saveUnitNumber(unitNumberCell(numberInput));
      } else if (e.key === "Escape") {
        e.preventDefault();
        stopUnitNumberEdit(unitNumberCell(numberInput));
      }
      return;
    }

    // Строки юнитов фокусируемы (role="button") — Enter/Space как клик.
    if (e.key !== "Enter" && e.key !== " ") return;
    // Настоящие кнопки и поля внутри строки работают сами.
    if (e.target.closest("button, a, input")) return;
    var row = e.target.closest(".portal-unit-row");
    if (!row) return;
    e.preventDefault();
    row.click();
  });

  document.addEventListener("click", function (e) {
    // Кнопка Recalls живёт в строке юнита — её ведёт unit_recalls.js,
    // фильтр по юниту при этом включаться не должен.
    if (e.target.closest(".js-open-recalls-modal")) return;

    // Номер юнита: карандаш, Save, Cancel и само поле — не клик по строке.
    var editBtn = e.target.closest(".portal-unit-number-edit");
    if (editBtn) {
      startUnitNumberEdit(unitNumberCell(editBtn));
      e.preventDefault();
      return;
    }
    var saveBtn = e.target.closest(".portal-unit-number-save");
    if (saveBtn) {
      saveUnitNumber(unitNumberCell(saveBtn));
      return;
    }
    var cancelBtn = e.target.closest(".portal-unit-number-cancel");
    if (cancelBtn) {
      stopUnitNumberEdit(unitNumberCell(cancelBtn));
      return;
    }
    if (e.target.closest(".portal-unit-number-form")) return;

    var unitEl = e.target.closest(".portal-unit-history-btn, .portal-unit-row");
    if (unitEl) {
      selectedUnitId = unitEl.getAttribute("data-unit-id") || null;
      var woSel = "#tab-pane-work-orders";
      if (activePaneSel() === woSel) refreshActive();
      else activateTab(woSel);  // shown.bs.tab перечитает вкладку с новым фильтром
      e.preventDefault();
      return;
    }

    if (e.target.closest(".portal-clear-filter-btn")) {
      selectedUnitId = null;
      refreshActive();
      e.preventDefault();
      return;
    }

    if (e.target.closest(".portal-clear-search-btn")) {
      clearSearch();
      e.preventDefault();
      return;
    }

    if (e.target.closest(".portal-retry-btn")) {
      var retrySel = activePaneSel();
      if (retrySel) loadTab(retrySel);
      e.preventDefault();
      return;
    }

    var mtBtn = e.target.closest(".portal-mt-download");
    if (mtBtn) {
      var mtRow = mtBtn.closest("tr");
      var quarter = mtRow.querySelector(".portal-mt-quarter").value;
      var year = mtRow.querySelector(".portal-mt-year").value;
      mtBtn.setAttribute("href", mtBtn.getAttribute("data-base-url") +
        "?year=" + encodeURIComponent(year) + "&quarter=" + encodeURIComponent(quarter));
      // Дальше — обычный переход по ссылке (target=_blank).
      return;
    }

    var moreBtn = e.target.closest(".portal-loadmore-btn");
    if (moreBtn) {
      var pane = moreBtn.closest(".tab-pane");
      var tabBtn = pane ? btnFor("#" + pane.id) : null;
      if (!pane || !tabBtn) return;
      var paneSel = "#" + pane.id;
      var state = loaded[paneSel] || { unitId: unitFor(paneSel), q: searchQuery };
      var nextOffset = parseInt(moreBtn.getAttribute("data-next-offset") || "0", 10);
      var seqAtClick = requestSeq[paneSel];

      moreBtn.disabled = true;
      moreBtn.textContent = "Loading…";

      // Следующая страница — того же списка, что на экране: его поиск и юнит.
      fetch(buildUrl(tabBtn.getAttribute("data-portal-url"),
                     { unitId: state.unitId, q: state.q, offset: nextOffset }),
            { credentials: "same-origin", headers: { "X-Requested-With": "fetch" } })
        .then(function (r) { if (!r.ok) throw new Error(); return r.text(); })
        .then(function (html) {
          if (requestSeq[paneSel] !== seqAtClick) return;  // список уже перечитан
          var tpl = document.createElement("template");
          tpl.innerHTML = html.trim();
          var newRows = tpl.content.querySelector("[data-portal-rows]");
          var newLoadmore = tpl.content.querySelector("[data-portal-loadmore]");
          var existingTbody = pane.querySelector("[data-portal-rows]");
          var existingLoadmore = pane.querySelector("[data-portal-loadmore]");
          if (newRows && existingTbody) {
            while (newRows.firstChild) existingTbody.appendChild(newRows.firstChild);
          }
          if (existingLoadmore && newLoadmore) existingLoadmore.replaceWith(newLoadmore);
          else if (existingLoadmore) existingLoadmore.remove();
        })
        .catch(function () {
          moreBtn.disabled = false;
          moreBtn.textContent = "Show more";
          notify("Failed to load more.", "error");
        });
      e.preventDefault();
    }
  });
})();
