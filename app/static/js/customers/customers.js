(function () {
  "use strict";

  if (document.body && document.body.dataset.customersRowsBound === "1") {
    return;
  }
  if (document.body) {
    document.body.dataset.customersRowsBound = "1";
  }

  function shouldIgnoreClick(target) {
    return !!target.closest("a, button, form, input, select, textarea, label");
  }

  function bindRowNavigation(rowSelector) {
    document.addEventListener("click", function (event) {
      var row = event.target.closest(rowSelector);
      if (!row || shouldIgnoreClick(event.target)) {
        return;
      }

      var href = row.getAttribute("data-href");
      if (href) {
        window.location.href = href;
      }
    });

    document.addEventListener("keydown", function (event) {
      var row = event.target.closest(rowSelector);
      if (!row || shouldIgnoreClick(event.target)) {
        return;
      }

      if (event.key !== "Enter" && event.key !== " ") {
        return;
      }

      event.preventDefault();
      var href = row.getAttribute("data-href");
      if (href) {
        window.location.href = href;
      }
    });
  }

  bindRowNavigation(".js-customer-row");
  bindRowNavigation(".js-unit-row");

  document.addEventListener("click", async function (event) {
    var btn = event.target.closest(".js-delete-work-order-payment");
    if (!btn) {
      return;
    }

    var paymentId = String(btn.getAttribute("data-payment-id") || "").trim();
    if (!paymentId) {
      return;
    }

    if (!await appConfirm("Delete this payment?")) {
      return;
    }

    var originalText = btn.textContent;
    btn.disabled = true;
    btn.textContent = "Deleting...";

    try {
      var res = await fetch("/work_orders/api/payments/" + encodeURIComponent(paymentId) + "/delete", {
        method: "POST",
        headers: { "Accept": "application/json" }
      });
      var data = await res.json();
      if (!res.ok || !data || data.ok !== true) {
        throw new Error((data && (data.error || data.message)) || "Failed to delete payment.");
      }

      window.location.reload();
    } catch (err) {
      appAlert(err.message || "Failed to delete payment.", 'error');
      btn.disabled = false;
      btn.textContent = originalText;
    }
  });
})();

/* ── Expand / collapse work order labors on unit details ── */
(function () {
  "use strict";

  if (document.body && document.body.dataset.woLaborsExpandBound === "1") return;
  if (document.body) document.body.dataset.woLaborsExpandBound = "1";

  var _woLaborsCache = {};

  function _esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function _money(n) {
    var x = Number(n || 0);
    return Number.isFinite(x) ? x.toFixed(2) : "0.00";
  }

  function _renderLaborsHtml(labors) {
    if (!labors || !labors.length) {
      return '<span class="text-muted small">No labors in this work order.</span>';
    }
    var html = "";
    for (var i = 0; i < labors.length; i++) {
      var lb = labors[i];
      var parts = lb.parts || [];

      html += '<div class="wo-labors-item">';
      html += '<div class="wo-labors-item-head">';
      html += '<span class="wo-labors-item-icon"><i class="bi bi-tools"></i></span>';
      html += '<span class="wo-labors-item-title">' + _esc(lb.description || "Labor " + (i + 1)) + '</span>';
      if (lb.hours) {
        html += '<span class="wo-labors-hours-badge">' + _esc(lb.hours) + ' hrs</span>';
      }
      // Без work_orders.view_costs сервер не отдаёт labor_total/price —
      // показываем работы и запчасти без денег.
      var showMoney = lb.labor_total !== undefined && lb.labor_total !== null;
      if (showMoney) {
        html += '<span class="wo-labors-item-total">Labor: <strong>$' + _money(lb.labor_total) + '</strong></span>';
      }
      html += '</div>';

      if (parts.length) {
        var partsSubtotal = 0;
        html += '<div class="table-responsive">';
        html += '<table class="table table-sm mb-0 wo-labors-parts-table">';
        html += '<thead><tr><th>Part #</th><th>Description</th><th class="text-end">Qty</th>' + (showMoney ? '<th class="text-end">Price</th><th class="text-end">Total</th>' : '') + '</tr></thead><tbody>';
        for (var j = 0; j < parts.length; j++) {
          var p = parts[j];
          var qty = Number(p.qty || 0);
          var lineTotal = qty * Number(p.price || 0);
          partsSubtotal += lineTotal;
          html += '<tr>';
          html += '<td class="wo-labors-part-number">' + _esc(p.part_number || "-") + '</td>';
          html += '<td>' + _esc(p.description || "-") + '</td>';
          html += '<td class="text-end">' + qty + '</td>';
          if (!showMoney) { html += '</tr>'; continue; }
          html += '<td class="text-end">$' + _money(p.price) + '</td>';
          html += '<td class="text-end">$' + _money(lineTotal) + '</td>';
          html += '</tr>';
        }
        html += '</tbody>';
        html += '<tfoot><tr>';
        html += '<td colspan="4" class="text-end text-muted">Parts subtotal</td>';
        html += '<td class="text-end fw-semibold">$' + _money(partsSubtotal) + '</td>';
        html += '</tr></tfoot>';
        html += '</table></div>';
      } else {
        html += '<div class="wo-labors-noparts text-muted">No parts on this job.</div>';
      }
      html += '</div>';
    }
    return html;
  }

  document.addEventListener("click", async function (event) {
    var btn = event.target.closest(".js-expand-wo-labors");
    if (!btn) return;

    var woId = btn.getAttribute("data-wo-id");
    if (!woId) return;

    var detailRow = document.querySelector('tr.js-wo-labors-row[data-wo-id="' + woId + '"]');
    if (!detailRow) return;

    var isOpen = !detailRow.classList.contains("d-none");
    if (isOpen) {
      detailRow.classList.add("d-none");
      btn.querySelector("i").className = "bi bi-chevron-down me-1";
      btn.lastChild.textContent = "Show labor details";
      return;
    }

    detailRow.classList.remove("d-none");

    btn.querySelector("i").className = "bi bi-chevron-up me-1";
    btn.lastChild.textContent = "Hide labor details";

    var content = detailRow.querySelector(".js-wo-labors-content");
    if (!content) return;

    if (_woLaborsCache[woId]) {
      content.innerHTML = _renderLaborsHtml(_woLaborsCache[woId]);
      return;
    }

    content.innerHTML = '<span class="text-muted small">Loading...</span>';

    try {
      var res = await fetch("/customers/api/work_orders/" + encodeURIComponent(woId) + "/labors", {
        method: "GET",
        headers: { "Accept": "application/json" }
      });
      var data = await res.json();
      if (!res.ok || !data || !data.ok) {
        content.innerHTML = '<span class="text-danger small">' + _esc(data && data.error || "Failed to load labors") + '</span>';
        return;
      }
      _woLaborsCache[woId] = data.labors || [];
      content.innerHTML = _renderLaborsHtml(_woLaborsCache[woId]);
    } catch (err) {
      content.innerHTML = '<span class="text-danger small">Network error</span>';
    }
  });
})();

/* ── Lazy-load customer balances ── */
(function () {
  "use strict";

  if (document.body && document.body.dataset.customersBalancesBound === "1") return;
  if (document.body) document.body.dataset.customersBalancesBound = "1";

  function loadCustomerBalances() {

  // Customer list page: load balances for all visible customers
  var cells = document.querySelectorAll(".js-customer-balance");
  if (cells.length) {
    var ids = [];
    cells.forEach(function (cell) {
      var cid = cell.getAttribute("data-customer-id");
      if (cid) ids.push(cid);
    });

    if (ids.length) {
      var params = new URLSearchParams();
      ids.forEach(function (id) { params.append("ids", id); });

      fetch("/customers/api/balances?" + params.toString(), {
        method: "GET",
        headers: { "Accept": "application/json" }
      })
        .then(function (res) { return res.json(); })
        .then(function (data) {
          if (!data || !data.ok) return;
          var balances = data.balances || {};
          cells.forEach(function (cell) {
            var cid = cell.getAttribute("data-customer-id");
            var val = Number(balances[cid] || 0);
            cell.textContent = "$" + val.toFixed(2);
          });
        })
        .catch(function () {
          cells.forEach(function (cell) {
            cell.textContent = "$—";
          });
        });
    }
  }

  // Customer details page: load balance for single customer
  var detailCell = document.querySelector(".js-customer-detail-balance");
  if (detailCell) {
    var cid = detailCell.getAttribute("data-customer-id");
    if (cid) {
      var params = new URLSearchParams();
      params.append("ids", cid);
      fetch("/customers/api/balances?" + params.toString(), {
        method: "GET",
        headers: { "Accept": "application/json" }
      })
        .then(function (res) { return res.json(); })
        .then(function (data) {
          if (!data || !data.ok) return;
          var val = Number((data.balances || {})[cid] || 0);
          detailCell.textContent = "$" + val.toFixed(2);
        })
        .catch(function () {
          detailCell.textContent = "$—";
        });
    }
  }

  }

  loadCustomerBalances();
  // Мягкий поиск (public.js) подменяет контент без перезагрузки страницы —
  // балансы для свежих строк подгружаем заново.
  window.addEventListener("roobico:content-replaced", loadCustomerBalances);
})();

/* ── Customer groups: поле Group формы клиента и окно-справочник ── */
(function () {
  "use strict";

  if (document.body && document.body.dataset.customerGroupsBound === "1") return;
  if (document.body) document.body.dataset.customerGroupsBound = "1";

  function esc(val) {
    return String(val == null ? "" : val)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function notify(message, kind) {
    if (window.appAlert) return window.appAlert(message, kind || "info");
    window.alert(message);
    return Promise.resolve();
  }

  function byId(id) {
    return document.getElementById(id);
  }

  // Поле Group: «+ New group…» открывает поле имени новой группы, она
  // создаётся вместе с сохранением клиента.
  document.addEventListener("change", function (event) {
    var select = event.target && event.target.closest ? event.target.closest("[data-customer-group-select]") : null;
    if (!select || !select.parentElement) return;
    var input = select.parentElement.querySelector("[data-customer-group-new]");
    if (!input) return;
    var isNew = select.value === "__new__";
    input.classList.toggle("d-none", !isNew);
    input.required = isNew;
    if (isNew) {
      input.focus();
    } else {
      input.value = "";
    }
  });

  // ── окно Customer Groups ──
  // Список рисуется с сервера заново после каждого действия; если что-то
  // менялось, при закрытии окна страница перечитывается — фильтр, бейджи и
  // селекты групп на ней устарели.
  var changed = false;
  var busy = false;

  async function api(url, payload) {
    var options = { headers: { "Accept": "application/json" } };
    if (payload !== undefined) {
      options.method = "POST";
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(payload);
    }
    var res = await fetch(url, options);
    var data = null;
    try {
      data = await res.json();
    } catch (e) {
      data = null;
    }
    if (!res.ok || !data || data.ok !== true) {
      throw new Error((data && data.error) || ("Request failed (" + res.status + ")"));
    }
    return data;
  }

  function rowHtml(group) {
    var count = Number(group.customers || 0);
    return (
      '<tr data-group-id="' + esc(group.id) + '" data-group-name="' + esc(group.name) + '" data-group-customers="' + count + '">' +
        '<td class="js-group-name-cell"><span class="fw-semibold">' + esc(group.name) + "</span></td>" +
        '<td class="text-end">' + count + "</td>" +
        '<td class="text-end text-nowrap">' +
          '<button type="button" class="btn btn-outline-primary btn-sm me-1 js-group-rename">Rename</button>' +
          '<button type="button" class="btn btn-outline-danger btn-sm js-group-delete">Delete</button>' +
        "</td>" +
      "</tr>"
    );
  }

  function render(groups) {
    var body = byId("customerGroupsBody");
    var wrap = byId("customerGroupsTableWrap");
    var empty = byId("customerGroupsEmpty");
    var loading = byId("customerGroupsLoading");
    if (!body || !wrap || !empty) return;
    if (loading) loading.classList.add("d-none");
    body.innerHTML = (groups || []).map(rowHtml).join("");
    wrap.classList.toggle("d-none", !(groups && groups.length));
    empty.classList.toggle("d-none", !!(groups && groups.length));
  }

  async function load() {
    try {
      var data = await api("/customers/api/groups");
      render(data.groups || []);
    } catch (err) {
      var loading = byId("customerGroupsLoading");
      if (loading) loading.classList.add("d-none");
      notify("Could not load customer groups: " + err.message, "error");
    }
  }

  async function mutate(url, payload, successMessage) {
    if (busy) return false;
    busy = true;
    try {
      await api(url, payload);
      changed = true;
      await load();
      if (successMessage) notify(successMessage, "success");
      return true;
    } catch (err) {
      notify(err.message, "error");
      return false;
    } finally {
      busy = false;
    }
  }

  async function addGroup() {
    var input = byId("customerGroupAddInput");
    if (!input) return;
    var name = String(input.value || "").trim();
    if (!name) {
      input.focus();
      return;
    }
    if (await mutate("/customers/api/groups", { name: name }, 'Group "' + name + '" added.')) {
      input.value = "";
      input.focus();
    }
  }

  function startRename(row) {
    var cell = row.querySelector(".js-group-name-cell");
    if (!cell || cell.querySelector("input")) return;
    cell.innerHTML =
      '<div class="input-group input-group-sm">' +
        '<input type="text" class="form-control js-group-rename-input" maxlength="60" aria-label="Group name" value="' +
          esc(row.getAttribute("data-group-name")) + '">' +
        '<button type="button" class="btn btn-primary js-group-rename-save">Save</button>' +
        '<button type="button" class="btn btn-outline-secondary js-group-rename-cancel">Cancel</button>' +
      "</div>";
    var input = cell.querySelector("input");
    input.focus();
    input.select();
  }

  async function saveRename(row) {
    var input = row.querySelector(".js-group-rename-input");
    if (!input) return;
    var name = String(input.value || "").trim();
    if (!name) {
      input.focus();
      return;
    }
    if (name === row.getAttribute("data-group-name")) {
      load();
      return;
    }
    await mutate(
      "/customers/api/groups/" + encodeURIComponent(row.getAttribute("data-group-id")) + "/rename",
      { name: name },
      "Group renamed."
    );
  }

  async function deleteGroup(row) {
    var name = row.getAttribute("data-group-name");
    var count = Number(row.getAttribute("data-group-customers") || 0);
    var message = count > 0
      ? count + (count === 1 ? " customer stays" : " customers stay") + " in the list, just without a group."
      : "No customers are in this group.";
    var confirmed = typeof window.appConfirm === "function"
      ? await window.appConfirm(message, { title: 'Delete group "' + name + '"?', confirmText: "Delete" })
      : window.confirm('Delete group "' + name + '"? ' + message);
    if (!confirmed) return;
    await mutate(
      "/customers/api/groups/" + encodeURIComponent(row.getAttribute("data-group-id")) + "/delete",
      {},
      "Group deleted."
    );
  }

  document.addEventListener("show.bs.modal", function (event) {
    if (!event.target || event.target.id !== "customerGroupsModal") return;
    changed = false;
    var loading = byId("customerGroupsLoading");
    if (loading) loading.classList.remove("d-none");
    load();
  });

  document.addEventListener("hidden.bs.modal", function (event) {
    if (!event.target || event.target.id !== "customerGroupsModal") return;
    if (changed) window.location.reload();
  });

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || !target.closest || !target.closest("#customerGroupsModal")) return;
    if (target.closest("#customerGroupAddBtn")) {
      addGroup();
      return;
    }
    var row = target.closest("tr[data-group-id]");
    if (!row) return;
    if (target.closest(".js-group-rename")) startRename(row);
    else if (target.closest(".js-group-rename-save")) saveRename(row);
    else if (target.closest(".js-group-rename-cancel")) load();
    else if (target.closest(".js-group-delete")) deleteGroup(row);
  });

  document.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" || !event.target || !event.target.closest) return;
    if (event.target.id === "customerGroupAddInput") {
      event.preventDefault();
      addGroup();
      return;
    }
    if (event.target.classList && event.target.classList.contains("js-group-rename-input")) {
      event.preventDefault();
      var row = event.target.closest("tr[data-group-id]");
      if (row) saveRename(row);
    }
  });
})();
