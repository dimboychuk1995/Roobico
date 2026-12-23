
(function () {
	"use strict";
	const APP_TIMEZONE = document.body?.dataset?.appTimezone || "UTC";

	// Мягкий поиск/навигация (public.js) пересоздаёт .app-main-col и заново
	// вызывает initPartsPage через "roobico:content-replaced". Document-level
	// обработчики прошлой инициализации отстреливаются через AbortController,
	// чтобы они не дублировались.
	let partsInitAbort = null;

	// Права страницы (из #partsPermissionsData, см. parts.html). Читаем
	// каждый раз: после мягкой навигации разметка страницы новая.
	function partsPerms() {
		try {
			const el = document.getElementById('partsPermissionsData');
			return el ? (JSON.parse(el.textContent || '{}') || {}) : {};
		} catch (e) {
			return {};
		}
	}
	function partsCanEditStockQty() {
		return !!partsPerms().edit_stock_qty;
	}

	function initPartsPage() {
		if (partsInitAbort) {
			partsInitAbort.abort();
			partsInitAbort = null;
		}
		// Маркер страницы Parts: после мягкой навигации на другую страницу
		// initPartsPage тоже вызывается — тогда просто выходим.
		if (!document.getElementById("orderModal") && !document.getElementById("createPartModal")) {
			return;
		}
		partsInitAbort = new AbortController();
		const initSignal = partsInitAbort.signal;
		const onDocument = (type, handler) => document.addEventListener(type, handler, { signal: initSignal });
		// Полная модалка парта (#createPartModal) в режиме заказа: Create & Add
		// у несматченных строк AI Order Reader / заказа из почты открывает ту
		// же форму, что Add Part. API выставляет блок «Edit Part Modal Logic»
		// ниже (он на уровне функции, код заказа — внутри try composer'а).
		let partModalApi = null;

		const toggle = document.getElementById("coreChargeToggle");
		const group = document.getElementById("coreCostGroup");
			const miscToggle = document.getElementById("miscChargeToggle");
			const miscGroup = document.getElementById("miscChargesGroup");
			const miscBody = document.getElementById("miscChargesBody");
			const addMiscBtn = document.getElementById("addMiscChargeBtn");

		if (toggle && group) {
			const syncCoreUi = () => {
				group.style.display = toggle.checked ? "" : "none";
			};

			toggle.addEventListener("change", syncCoreUi);
			syncCoreUi();
		}

			function buildMiscRow(idx, desc, price, taxable) {
				const tr = document.createElement("tr");
				tr.dataset.index = String(idx);
				const isChecked = taxable !== false;
				tr.innerHTML = `
					<td>
						<input class="form-control form-control-sm misc-desc" name="misc_charges[${idx}][description]" value="${desc || ""}" maxlength="200" />
					</td>
					<td class="text-end">
						<input class="form-control form-control-sm text-end misc-price" name="misc_charges[${idx}][price]" type="number" min="0" step="0.01" value="${price || ""}" />
					</td>
					<td class="text-center">
						<input class="form-check-input misc-taxable" name="misc_charges[${idx}][taxable]" type="checkbox" value="1" ${isChecked ? "checked" : ""}>
					</td>
					<td class="text-end">
						<button type="button" class="btn btn-sm btn-outline-danger remove-misc-btn">Remove</button>
					</td>
				`;
				return tr;
			}

			function renumberMiscRows() {
				if (!miscBody) return;
				const rows = Array.from(miscBody.querySelectorAll("tr"));
				rows.forEach((tr, idx) => {
					tr.dataset.index = String(idx);
					const desc = tr.querySelector(".misc-desc");
					const price = tr.querySelector(".misc-price");
					const taxable = tr.querySelector(".misc-taxable");
					if (desc) desc.name = `misc_charges[${idx}][description]`;
					if (price) price.name = `misc_charges[${idx}][price]`;
					if (taxable) taxable.name = `misc_charges[${idx}][taxable]`;
				});
			}

			function addMiscRow() {
				if (!miscBody) return;
				const idx = miscBody.querySelectorAll("tr").length;
				miscBody.appendChild(buildMiscRow(idx));
			}

			function clearMiscRows() {
				if (!miscBody) return;
				miscBody.innerHTML = "";
			}

			function syncMiscUi() {
				if (!miscToggle || !miscGroup) return;
				miscGroup.style.display = miscToggle.checked ? "" : "none";
				if (miscToggle.checked && miscBody && miscBody.querySelectorAll("tr").length === 0) {
					addMiscRow();
				}
				if (!miscToggle.checked) {
					clearMiscRows();
				}
			}

			if (miscToggle && miscGroup && miscBody && addMiscBtn) {
				miscToggle.addEventListener("change", syncMiscUi);
				addMiscBtn.addEventListener("click", addMiscRow);
				miscBody.addEventListener("click", function (e) {
					const btn = e.target.closest(".remove-misc-btn");
					if (!btn) return;
					const tr = btn.closest("tr");
					if (tr) tr.remove();
					renumberMiscRows();
				});
				syncMiscUi();
			}

		const vendorSelect = document.getElementById("order_vendor");
		const vendorSearchInput = document.getElementById("order_vendor_search");
		const vendorDropdown = document.getElementById("orderVendorDropdown");
		const partSearch = document.getElementById("partSearch");
		const dropdown = document.getElementById("partSearchDropdown");
		const itemsBody = document.getElementById("orderItemsBody");

		const createOrderBtn = document.getElementById("createOrderBtn");
		const receiveBtn = document.getElementById("receiveBtn");
		const createdOrderId = document.getElementById("createdOrderId");
		const orderCreatedBox = document.getElementById("orderCreatedBox");
		const orderAlert = document.getElementById("orderAlert");
		const orderTotalAmount = document.getElementById("orderTotalAmount");
		const orderDateInput = document.getElementById("orderDateInput");
		const orderDatesBlock = document.getElementById("orderDatesBlock");
		const orderMetaCreated = document.getElementById("orderMetaCreated");
		const orderMetaReceived = document.getElementById("orderMetaReceived");
		const orderMetaPaymentsBody = document.getElementById("orderMetaPaymentsBody");
		const payOrderModalBtn = document.getElementById("payOrderModalBtn");
		const receiveOrderModalBtn = document.getElementById("receiveOrderModalBtn");
		const unreceiveOrderModalBtn = document.getElementById("unreceiveOrderModalBtn");
		const nonInventoryBody = document.getElementById("nonInventoryBody");
		const orderModal = document.getElementById("orderModal");

		let orderItems = [];
		let currentOrderStatus = null;
		let currentVendorBill = "";
		// Снимок формы заказа на момент загрузки в модалку: Receive Order
		// сначала сохраняет несохранённые правки количеств/цен (см. orderModalIsDirty).
		let loadedOrderSnapshot = "";
		// Список заказов на странице рендерится сервером: после мутаций,
		// сделанных из модалки (создание, платёж), помечаем список устаревшим
		// и перезагружаем страницу при закрытии модалки.
		let orderListNeedsRefresh = false;
		let scannedInvoiceFile = null;
		let scannedVendorData = null;

		// Контекст страницы Work Order: общий компонент модалки несёт
		// data-атрибуты привязки (work_order_id или pending-id до сохранения WO).
		// Там перезагрузка страницы недопустима — она убила бы несохранённую
		// форму WO, поэтому вместо location.reload() шлём событие, по которому
		// wo_parts_orders.js обновляет блок заказов.
		function woLinkContext() {
			const el = document.getElementById("orderModal");
			if (!el) return null;
			const workOrderId = String(el.dataset.workOrderId || "").trim();
			const pendingWorkOrderId = String(el.dataset.pendingWorkOrderId || "").trim();
			if (!workOrderId && !pendingWorkOrderId) return null;
			return { workOrderId, pendingWorkOrderId };
		}

		function notifyWoPartsOrders() {
			if (woLinkContext()) {
				window.dispatchEvent(new CustomEvent("roobico:wo-parts-orders-changed"));
			}
		}

		function finishOrderMutation() {
			if (!woLinkContext()) {
				location.reload();
				return;
			}
			document.querySelectorAll(".modal.show").forEach((el) => {
				const inst = window.bootstrap?.Modal?.getInstance(el);
				if (inst) inst.hide();
			});
			notifyWoPartsOrders();
		}

		const canUseOrderComposer = !!(
			vendorSelect && vendorSearchInput && vendorDropdown && partSearch && dropdown && itemsBody &&
			createOrderBtn && createdOrderId && orderCreatedBox && orderAlert && orderTotalAmount && nonInventoryBody
		);

		if (canUseOrderComposer) {
			try {

			const vendorOptions = Array.from(vendorSelect.options)
				.filter((opt) => opt.value)
				.map((opt) => ({ id: String(opt.value), label: String(opt.textContent || "").trim() }));

			let searchAbort = null;

		
	function escapeHtml(str) {
				return (str || "").replace(/[&<>"']/g, (m) => ({
					"&": "&amp;",
					"<": "&lt;",
					">": "&gt;",
					'"': "&quot;",
					"'": "&#039;",
				}[m]));
			}

			function showError(msg) {
				orderAlert.textContent = msg || "Error";
				orderAlert.classList.remove("d-none");
			}

		function clearError() {
			orderAlert.textContent = "";
			orderAlert.classList.add("d-none");
		}

		function calculateOrderTotal() {
			let total = 0;
			const rows = Array.from(itemsBody.querySelectorAll("tr[data-part-id]"));
			
			rows.forEach(tr => {
				const qty = parseInt((tr.querySelector(".qty-input")?.value || "0"), 10);
				const price = parseFloat((tr.querySelector(".price-input")?.value || "0"));
				const coreHasCharge = tr.getAttribute("data-core-has-charge") === "true";
				const coreCost = parseFloat(tr.getAttribute("data-core-cost") || "0");
				const coreToggle = tr.querySelector(".item-core-toggle");
				const coreIncluded = coreToggle ? !!coreToggle.checked : (coreHasCharge && coreCost > 0);

				// Сумма строки = qty × price (+ core, если включён) — показывается в колонке Total.
				let lineTotal = 0;
				if (qty > 0 && price >= 0) {
					lineTotal = price * qty;
					if (coreHasCharge && coreCost > 0 && coreIncluded) {
						lineTotal += coreCost * qty;
					}
				}
				const lineTotalCell = tr.querySelector(".line-total");
				if (lineTotalCell) lineTotalCell.textContent = "$" + lineTotal.toFixed(2);
				total += lineTotal;
			});

			const nonInventoryRows = Array.from(nonInventoryBody.querySelectorAll("tr"));
			nonInventoryRows.forEach((tr) => {
				const amount = parseFloat((tr.querySelector(".non-inv-amount")?.value || "0"));
				if (Number.isFinite(amount) && amount > 0) {
					total += amount;
				}
			});
			
			orderTotalAmount.textContent = "$" + total.toFixed(2);
		}

		function nonInventoryRowHasData(tr) {
			if (!tr) return false;
			const type = String(tr.querySelector(".non-inv-type")?.value || "").trim();
			const desc = String(tr.querySelector(".non-inv-desc")?.value || "").trim();
			const amount = parseFloat(tr.querySelector(".non-inv-amount")?.value || "0");
			return !!type || !!desc || (Number.isFinite(amount) && amount > 0);
		}

		function appendNonInventoryRow(type, description, amount, disabled) {
			const tr = document.createElement("tr");
			tr.innerHTML = `
				<td>
					<select class="form-select form-select-sm non-inv-type" ${disabled ? "disabled" : ""}>
						<option value="">-- Select type --</option>
						<option value="shop_supply" ${type === "shop_supply" ? "selected" : ""}>shop supply</option>
						<option value="tools" ${type === "tools" ? "selected" : ""}>tools</option>
						<option value="utilities" ${type === "utilities" ? "selected" : ""}>utilities</option>
						<option value="payment_to_another_service" ${type === "payment_to_another_service" ? "selected" : ""}>payment to another service</option>
					</select>
				</td>
				<td>
					<input type="text" class="form-control form-control-sm non-inv-desc" maxlength="200" placeholder="e.g. bolts, shop supplies, tool" value="${escapeHtml(description || "")}" ${disabled ? "disabled" : ""}>
				</td>
				<td class="text-end">
					<input type="number" class="form-control form-control-sm text-end non-inv-amount" min="0" step="0.01" value="${Number(amount || 0) > 0 ? Number(amount).toFixed(2) : ""}" ${disabled ? "disabled" : ""}>
				</td>
				<td class="text-end">
					<button type="button" class="btn btn-sm btn-outline-danger non-inv-remove-btn" ${disabled ? "disabled" : ""}>Remove</button>
				</td>
			`;
			nonInventoryBody.appendChild(tr);
			return tr;
		}

		function ensureTrailingNonInventoryRow(disabled) {
			const rows = Array.from(nonInventoryBody.querySelectorAll("tr"));
			if (rows.length === 0) {
				appendNonInventoryRow("", "", 0, !!disabled);
				return;
			}
			const last = rows[rows.length - 1];
			if (nonInventoryRowHasData(last) && !disabled) {
				appendNonInventoryRow("", "", 0, false);
			}
		}

		function renderNonInventoryRows(lines, disabled) {
			nonInventoryBody.innerHTML = "";
			const source = Array.isArray(lines) ? lines : [];
			source.forEach((line) => {
				if (!line || typeof line !== "object") return;
				appendNonInventoryRow(line.type || "", line.description || "", line.amount || 0, !!disabled);
			});
			ensureTrailingNonInventoryRow(!!disabled);
			calculateOrderTotal();
		}

		// ── «Add to supply»: строка заказа / скана / письма — не парт, а
		// расходник. Её сумма переезжает в Non inventory amount типом shop
		// supply; парт не создаётся, склад не меняется, итог заказа тот же.
		// Подпись — как supply_description в services/order_lines.py.
		const SUPPLY_BTN_TITLE = "Not a stock part: put the cost of this line on the order as shop supply";

		function supplyDescription(partNumber, description) {
			return [partNumber, description]
				.map((s) => String(s || "").trim())
				.filter(Boolean)
				.join(" — ")
				.slice(0, 200)
				.trim();
		}

		/* true — supply-строка добавлена; иначе причина показана в диалоге. */
		function addSupplyLine(partNumber, description, amount) {
			clearError();
			const text = supplyDescription(partNumber, description);
			const sum = Number(Number(amount || 0).toFixed(2));
			if (!text) { showError("Enter a part number or a description for this line first."); return false; }
			if (!(sum > 0)) { showError("Enter the price of this line first: a supply amount must be greater than 0."); return false; }
			// Пустая строка-заготовка внизу таблицы остаётся последней.
			nonInventoryBody.querySelectorAll("tr").forEach((tr) => { if (!nonInventoryRowHasData(tr)) tr.remove(); });
			appendNonInventoryRow("shop_supply", text, sum, false);
			ensureTrailingNonInventoryRow(false);
			calculateOrderTotal();
			return true;
		}

		function collectNonInventoryAmounts() {
			const rows = Array.from(nonInventoryBody.querySelectorAll("tr"));
			const lines = [];
			for (const tr of rows) {
				const type = String(tr.querySelector(".non-inv-type")?.value || "").trim();
				const description = String(tr.querySelector(".non-inv-desc")?.value || "").trim();
				const rawAmount = String(tr.querySelector(".non-inv-amount")?.value || "").trim();
				const amount = parseFloat(rawAmount || "0");

				if (!type && !description && !rawAmount) {
					continue;
				}

				if (!type) {
					return { lines: [], error: "Select non inventory type." };
				}

				if (!description) {
					return { lines: [], error: "Non inventory description is required." };
				}

				if (!Number.isFinite(amount) || amount <= 0) {
					return { lines: [], error: "Non inventory amount must be greater than 0." };
				}

				lines.push({ type, description, amount: Number(amount.toFixed(2)) });
			}

			return { lines, error: null };
		}

		function hideDropdown() {
			dropdown.style.display = "none";
			dropdown.innerHTML = "";
		}

		function hideVendorDropdown() {
			vendorDropdown.style.display = "none";
			vendorDropdown.innerHTML = "";
		}

		function formatMoney(value) {
			const x = Number(value || 0);
			return `$${Number.isFinite(x) ? x.toFixed(2) : "0.00"}`;
		}

		function setDateInputLocked(input, isLocked) {
			if (!input) return;
			const locked = !!isLocked;

			input.disabled = locked;
			input.readOnly = locked;

			const fp = input._flatpickr;
			if (!fp) return;

			if (fp.input) {
				fp.input.disabled = locked;
				fp.input.readOnly = locked;
			}
			if (fp.altInput) {
				fp.altInput.disabled = locked;
				fp.altInput.readOnly = locked;
			}

			fp.set("clickOpens", !locked);
			fp.set("allowInput", !locked);
		}

		function getBootstrapModalClass() {
			if (window.bootstrap && window.bootstrap.Modal) return window.bootstrap.Modal;
			if (typeof bootstrap !== "undefined" && bootstrap.Modal) return bootstrap.Modal;
			return null;
		}

		const partsOrderPaymentModalEl = document.getElementById("partsOrderPaymentModal");
		const partsOrderPaymentOrderIdInput = document.getElementById("partsOrderPaymentOrderId");
		const partsOrderPaymentOrderMeta = document.getElementById("partsOrderPaymentOrderMeta");
		const partsOrderPaymentInvoiceTotal = document.getElementById("partsOrderPaymentInvoiceTotal");
		const partsOrderPaymentAlreadyPaid = document.getElementById("partsOrderPaymentAlreadyPaid");
		const partsOrderPaymentRemainingBalance = document.getElementById("partsOrderPaymentRemainingBalance");
		const partsOrderPaymentAmountInput = document.getElementById("partsOrderPaymentAmountInput");
		const partsOrderPaymentMethodInput = document.getElementById("partsOrderPaymentMethodInput");
		const partsOrderPaymentDateInput = document.getElementById("partsOrderPaymentDateInput");
		const partsOrderPaymentNotesInput = document.getElementById("partsOrderPaymentNotesInput");
		const partsOrderPaymentSubmitBtn = document.getElementById("partsOrderPaymentSubmitBtn");
		let _partsPaymentPendingAttId = "";

		function _genTempId() {
			var h = ''; for (var i = 0; i < 24; i++) h += Math.floor(Math.random() * 16).toString(16); return h;
		}

		function formatDateTime(v) {
			if (!v) return "-";
			const raw = String(v).trim();
			const dateOnly = raw.match(/^(\d{4})-(\d{2})-(\d{2})$/);
			if (dateOnly) {
				return `${dateOnly[2]}/${dateOnly[3]}/${dateOnly[1]}`;
			}
			const d = new Date(raw);
			if (Number.isNaN(d.getTime())) return "-";
			return new Intl.DateTimeFormat("en-US", {
				timeZone: APP_TIMEZONE,
				month: "2-digit",
				day: "2-digit",
				year: "numeric",
			}).format(d);
		}

		async function renderOrderTimeline(orderId, orderData) {
			if (!orderDatesBlock || !orderMetaPaymentsBody || !orderId) return;

			let summary = null;
			try {
				summary = await loadPartsOrderPaymentSummary(orderId);
			} catch (err) {
				orderDatesBlock.classList.remove("d-none");
				orderMetaPaymentsBody.innerHTML = `<tr><td colspan="5" class="text-danger">Failed to load payment data.</td></tr>`;
				return;
			}

			orderDatesBlock.classList.remove("d-none");
			if (orderMetaCreated) {
				orderMetaCreated.textContent = formatDateTime((orderData && orderData.created_at) || summary.created_at);
			}
			if (orderMetaReceived) {
				orderMetaReceived.textContent = formatDateTime((orderData && orderData.received_at) || summary.received_at);
			}
			if (payOrderModalBtn) {
				const isPaid = String(summary.payment_status || "").toLowerCase() === "paid"
					|| Number(summary.remaining_balance || 0) <= 0.01;
				payOrderModalBtn.style.display = (!isPaid && orderId) ? "inline-flex" : "none";
			}

			const payments = Array.isArray(summary.payments) ? summary.payments : [];
			if (payments.length === 0) {
				orderMetaPaymentsBody.innerHTML = `<tr><td colspan="5" class="text-center text-muted small py-3">No payments yet.</td></tr>`;
				return;
			}

			orderMetaPaymentsBody.innerHTML = payments.map((p) => {
				const pid = String(p.id || "");
				const dateLabel = formatDateTime(p.payment_date || p.created_at);
				const amount = Number(p.amount || 0);
				const method = String(p.payment_method || "cash");
				const notes = String(p.notes || "");
				return `
					<tr>
						<td>${escapeHtml(dateLabel)}</td>
						<td class="text-end fw-semibold">$${Number.isFinite(amount) ? amount.toFixed(2) : "0.00"}</td>
						<td>${escapeHtml(method)}</td>
						<td>${notes ? escapeHtml(notes) : "-"}</td>
						<td class="text-end">
							<button type="button" class="btn btn-sm btn-outline-secondary js-open-att-modal me-1" data-entity-type="parts_order_payment" data-entity-id="${escapeHtml(pid)}" data-bs-toggle="modal" data-bs-target="#attachmentsModal" title="Attachments"><i class="bi bi-paperclip me-1"></i>Attachments</button>
							<button type="button" class="btn btn-sm btn-outline-danger js-delete-order-payment-inline" data-order-id="${escapeHtml(orderId)}" data-payment-id="${escapeHtml(pid)}">Delete</button>
						</td>
					</tr>
				`;
			}).join("");

			// Re-init sorting for refreshed payments table
			var payTbl = orderMetaPaymentsBody && orderMetaPaymentsBody.closest("table");
			if (payTbl && window.TableSort) window.TableSort.refresh(payTbl);
		}

		function isPartsPageAlive() {
			const partsPageRootMarker = document.getElementById("orderModal") || document.getElementById("createPartModal");
			return !!(partsPageRootMarker && document.body && document.body.contains(partsPageRootMarker));
		}

		async function loadPartsOrderPaymentSummary(orderId) {
			const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/payments`, {
				method: "GET",
				headers: { "Accept": "application/json" },
			});
			const data = await res.json();
			if (!res.ok || !data || !data.ok) {
				throw new Error((data && (data.error || data.message)) || "Failed to load payment summary");
			}
			return data;
		}

		async function openPartsOrderPaymentModal(orderId) {
			if (!orderId) return;

			const data = await loadPartsOrderPaymentSummary(orderId);
			partsOrderPaymentOrderIdInput.value = orderId;
			partsOrderPaymentOrderMeta.textContent = `Order #${data.order_number || "-"}`;
			partsOrderPaymentInvoiceTotal.textContent = formatMoney(data.grand_total || 0);
			partsOrderPaymentAlreadyPaid.textContent = formatMoney(data.paid_amount || 0);
			partsOrderPaymentRemainingBalance.textContent = formatMoney(data.remaining_balance || 0);
			partsOrderPaymentAmountInput.value = (Number(data.remaining_balance || 0) > 0)
				? Number(data.remaining_balance).toFixed(2)
				: "";
			partsOrderPaymentMethodInput.value = "cash";
			const isReceivedOrder = String(data.order_status || "").toLowerCase() === "received";
			if (partsOrderPaymentDateInput) {
				partsOrderPaymentDateInput.value = partsOrderPaymentDateInput.defaultValue || partsOrderPaymentDateInput.value || "";
				if (partsOrderPaymentDateInput._flatpickr) { partsOrderPaymentDateInput._flatpickr.setDate(partsOrderPaymentDateInput.value || null, false, "Y-m-d"); }
				setDateInputLocked(partsOrderPaymentDateInput, isReceivedOrder);
			}
			partsOrderPaymentNotesInput.value = "";

			// Init attachment block with temp ID
			_partsPaymentPendingAttId = _genTempId();
			var attWrap = document.getElementById("partsPaymentAttBlock");
			var attEl = attWrap ? attWrap.querySelector(".attachments-block") : null;
			if (attEl) {
				attEl.dataset.entityId = _partsPaymentPendingAttId;
				if (attEl._attBlock) {
					attEl._attBlock.setEntityId(_partsPaymentPendingAttId);
					attEl._attBlock.items = [];
					attEl._attBlock.render();
				} else if (typeof window.AttachmentsInit === "function") {
					window.AttachmentsInit();
				}
			}

			if (!partsOrderPaymentModalEl) return;
			const modal = bootstrap.Modal.getOrCreateInstance(partsOrderPaymentModalEl);
			modal.show();
		}

		async function loadOrderIntoModal(orderId) {
			if (!orderId) return;

			const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}`, {
				method: "GET",
				headers: { "Accept": "application/json" },
			});
			if (!res.ok) {
				showError("Failed to load order");
				return;
			}

			const data = await res.json();
			if (!data.ok || !data.order) {
				showError("Order not found");
				return;
			}

			const order = data.order;
			applyOrderToModal(order, orderId);
		}

		// ── Заказ из почты (AI inbox): блок "From email" + несматченные строки ──
		// Несматченные строки рисуются теми же классами, что и панель AI Order
		// Reader (tr[data-scan-unmatched] / .create-scanned-part-btn), поэтому
		// кнопка "Create & Add" работает без отдельного кода.
		const emailReviewBox = document.getElementById("emailOrderReviewBox");
		const emailReviewInfo = document.getElementById("emailOrderReviewInfo");
		const emailReviewLines = document.getElementById("emailOrderReviewLines");
		const confirmEmailOrderBtn = document.getElementById("confirmEmailOrderBtn");
		const rejectEmailOrderBtn = document.getElementById("rejectEmailOrderBtn");

		// Сумма строки в таблицах AI-скана / email-строк: qty × price.
		function scanLineTotal(qty, price) {
			const q = parseInt(qty || "0", 10);
			const p = parseFloat(price || "0");
			return ((q > 0 && p >= 0) ? q * p : 0).toFixed(2);
		}

		// Цена, которую парсер вывел из суммы строки (а не прочитал как unit price),
		// помечается подсказкой — пользователь видит, что её стоит перепроверить.
		function scanPriceTitle(item) {
			return item && item.price_note
				? `title="Unit price derived from the printed line amount (line total ÷ qty) — please double-check"`
				: "";
		}

		// Пересчёт суммы строки при правке qty/price в таблицах скана и email-строк.
		onDocument("input", function (e) {
			const t = e.target;
			if (!(t instanceof HTMLElement)) return;
			const isQty = t.classList.contains("scan-match-qty") || t.classList.contains("scan-new-qty");
			const isPrice = t.classList.contains("scan-match-price") || t.classList.contains("scan-new-price");
			if (!isQty && !isPrice) return;
			const tr = t.closest("tr");
			if (!tr) return;
			const qtyEl = tr.querySelector(".scan-match-qty, .scan-new-qty");
			const priceEl = tr.querySelector(".scan-match-price, .scan-new-price");
			const cell = tr.querySelector(".scan-line-total");
			if (cell) cell.textContent = "$" + scanLineTotal(qtyEl?.value, priceEl?.value);
		});

		function renderEmailOrderReview(order, orderId) {
			if (!emailReviewBox) return;
			const needsConfirmation = !!(order && order.needs_confirmation);
			if (receiveOrderModalBtn && needsConfirmation) receiveOrderModalBtn.style.display = "none";
			if (confirmEmailOrderBtn) confirmEmailOrderBtn.style.display = needsConfirmation ? "inline-flex" : "none";
			if (rejectEmailOrderBtn) rejectEmailOrderBtn.style.display = needsConfirmation ? "inline-flex" : "none";
			if (!needsConfirmation) {
				emailReviewBox.classList.add("d-none");
				if (emailReviewLines) emailReviewLines.innerHTML = "";
				return;
			}

			const src = order.source || {};
			const unmatched = Array.isArray(order.unmatched_items) ? order.unmatched_items : [];
			const receivedAt = src.received_at ? formatDateTime(src.received_at) : "";
			let info = `<div><strong>From:</strong> ${escapeHtml(src.from_name ? `${src.from_name} <${src.from_email}>` : (src.from_email || "-"))}</div>`;
			if (src.vendor_sender && src.vendor_sender !== src.from_email) {
				info += `<div><strong>Vendor email:</strong> ${escapeHtml(src.vendor_sender_name ? `${src.vendor_sender_name} <${src.vendor_sender}>` : src.vendor_sender)}</div>`;
			}
			info += `<div><strong>Subject:</strong> ${escapeHtml(src.subject || "-")}</div>`;
			if (receivedAt) info += `<div><strong>Received:</strong> ${escapeHtml(receivedAt)}</div>`;
			if (src.vendor_ref) info += `<div><strong>Vendor order / invoice #:</strong> ${escapeHtml(src.vendor_ref)}</div>`;
			if (src.vendor_created) info += `<div class="text-warning-emphasis"><i class="bi bi-exclamation-triangle me-1"></i>The vendor was created automatically from this email — check its name and contacts.</div>`;
			if (emailReviewInfo) emailReviewInfo.innerHTML = info;

			let lines = "";
			if (unmatched.length > 0) {
				lines += `<div class="mt-2"><strong>Lines from the email not found in the parts catalog:</strong> <span class="text-muted">create them as parts (they are added to the order), add them to supply if they are consumables, or leave them and they will be dropped on confirm.</span></div>`;
				lines += `<div class="table-responsive mt-1"><table class="table table-sm table-bordered mb-0"><thead><tr>`;
				lines += `<th style="min-width:140px;">Part #</th><th style="min-width:200px;">Description</th><th style="width:80px;">Qty</th><th style="width:110px;">Price</th><th style="width:100px;" class="text-end">Total</th><th style="width:1%;">Action</th>`;
				lines += `</tr></thead><tbody>`;
				for (const item of unmatched) {
					lines += `<tr data-scan-unmatched="1" data-email-unmatched="1">
						<td><input type="text" class="form-control form-control-sm scan-new-pn" value="${escapeHtml(item.part_number || "")}" placeholder="Part number"></td>
						<td><input type="text" class="form-control form-control-sm scan-new-desc" value="${escapeHtml(item.description || "")}" placeholder="Description"></td>
						<td><input type="number" class="form-control form-control-sm scan-new-qty" min="1" step="1" value="${Number(item.quantity || 1)}"></td>
						<td><input type="number" class="form-control form-control-sm scan-new-price" min="0" step="0.01" value="${Number(item.price || 0).toFixed(2)}"></td>
						<td class="text-end scan-line-total">$${scanLineTotal(item.quantity, item.price)}</td>
						<td class="text-nowrap"><button type="button" class="btn btn-sm btn-outline-primary create-scanned-part-btn"><i class="bi bi-plus-lg me-1"></i>Create & Add</button> <button type="button" class="btn btn-sm btn-outline-secondary scan-to-supply-btn" title="${SUPPLY_BTN_TITLE}">Add to supply</button></td>
					</tr>`;
				}
				lines += `</tbody></table></div>`;
			} else {
				lines += `<div class="mt-2 text-muted small">All lines from the email were matched to existing parts. Check quantities and prices, then confirm.</div>`;
			}
			if (emailReviewLines) emailReviewLines.innerHTML = lines;
			emailReviewBox.classList.remove("d-none");
		}

		// Строки письма, которые ещё не стали ни партом, ни supply.
		function unresolvedEmailRows() {
			if (!emailReviewLines) return [];
			return Array.from(emailReviewLines.querySelectorAll("tr[data-email-unmatched]")).filter((tr) => {
				const btn = tr.querySelector(".create-scanned-part-btn");
				return !!btn && !btn.disabled;
			});
		}

		function countUnresolvedEmailLines() {
			return unresolvedEmailRows().length;
		}

		async function saveOrderChanges(orderId) {
			const collected = collectOrderPayload();
			if (collected.error) { showError(collected.error); return false; }
			const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/update`, {
				method: "PUT",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify(collected.payload),
			});
			const data = await res.json();
			if (!data.ok) { showError(data.error || "Update order failed."); return false; }
			return true;
		}

		async function confirmEmailOrder(orderId) {
			clearError();
			const unresolved = countUnresolvedEmailLines();
			const question = unresolved > 0
				? `${unresolved} line(s) from the email were not added as parts and will be dropped. Confirm the order anyway?`
				: "Confirm this order? It becomes a regular parts order (receivable and payable).";
			if (!(await appConfirm(question))) return;

			if (confirmEmailOrderBtn) confirmEmailOrderBtn.disabled = true;
			try {
				if (!(await saveOrderChanges(orderId))) return;
				const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/confirm`, {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({ drop_unmatched: true }),
				});
				const data = await res.json();
				if (!data.ok) { showError(data.error || "Failed to confirm order."); return; }
				appAlert("Order confirmed", "success");
				const modalEl = document.getElementById("orderModal");
				const inst = window.bootstrap?.Modal?.getInstance(modalEl);
				if (inst) inst.hide();
				finishOrderMutation();
			} catch (err) {
				showError("Network error while confirming order.");
			} finally {
				if (confirmEmailOrderBtn) confirmEmailOrderBtn.disabled = false;
			}
		}

		async function rejectEmailOrder(orderId) {
			if (!(await appConfirm("Reject this order? It will be removed from the list; the email stays in the inbox history as rejected."))) return;
			try {
				const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/reject`, { method: "POST" });
				const data = await res.json();
				if (!data.ok) { appAlert(data.error || "Failed to reject order", "error"); return false; }
				appAlert("Order rejected", "success");
				return true;
			} catch (err) {
				appAlert("Network error while rejecting order", "error");
				return false;
			}
		}

		confirmEmailOrderBtn?.addEventListener("click", function () {
			const orderId = createdOrderId.value;
			if (orderId) confirmEmailOrder(orderId);
		});
		rejectEmailOrderBtn?.addEventListener("click", async function () {
			const orderId = createdOrderId.value;
			if (!orderId) return;
			if (await rejectEmailOrder(orderId)) {
				const modalEl = document.getElementById("orderModal");
				const inst = window.bootstrap?.Modal?.getInstance(modalEl);
				if (inst) inst.hide();
				finishOrderMutation();
			}
		});

		async function openOrderEditModal(orderId) {
			if (!orderId) return;
			clearError();
			await loadOrderIntoModal(orderId);
			const modalEl = document.getElementById("orderModal");
			const ModalClass = getBootstrapModalClass();
			if (modalEl && ModalClass) {
				ModalClass.getOrCreateInstance(modalEl).show();
			}
		}

		function applyOrderToModal(order, orderId) {
			if (!order || typeof order !== "object") return;
			currentOrderStatus = String(order.status || "").trim().toLowerCase();
			currentVendorBill = String(order.vendor_bill || "").trim();
			const isReceived = currentOrderStatus === "received";
			if (receiveOrderModalBtn) receiveOrderModalBtn.style.display = isReceived ? "none" : "block";
			if (unreceiveOrderModalBtn) unreceiveOrderModalBtn.style.display = isReceived ? "block" : "none";
			if (payOrderModalBtn) {
				const paymentSummary = (order && typeof order.payment_summary === "object") ? order.payment_summary : null;
				const paymentStatus = String(
					(paymentSummary && paymentSummary.payment_status)
					|| order.payment_status
					|| ""
				).toLowerCase();
				const remaining = Number((paymentSummary && paymentSummary.remaining_balance) || order.remaining_balance || 0);
				const isPaid = paymentStatus === "paid" || remaining <= 0.01;
				payOrderModalBtn.style.display = (!isPaid && orderId && !order.needs_confirmation) ? "inline-flex" : "none";
			}
			renderEmailOrderReview(order, orderId);

			if (isReceived) {
				vendorSelect.disabled = true;
				vendorSearchInput.disabled = true;
				partSearch.disabled = true;
				createOrderBtn.disabled = true;
			} else {
				vendorSelect.disabled = false;
				vendorSearchInput.disabled = false;
				partSearch.disabled = !vendorSelect.value;
				createOrderBtn.disabled = false;
			}

			vendorSelect.value = order.vendor_id || "";
			syncVendorSearchFromSelect();
			orderItems = [];
			const rawItems = Array.isArray(order.items)
				? order.items
				: (Array.isArray(order.parts) ? order.parts : []);
			if (rawItems.length > 0) {
				orderItems = rawItems.map(item => ({
					part_id: item.part_id,
					part_number: item.part_number,
					description: item.description,
					quantity: item.quantity ?? item.qty ?? 0,
					ordered_quantity: (typeof item.ordered_quantity === "number") ? item.ordered_quantity : null,
					price: item.price ?? item.cost ?? 0,
					in_stock: item.in_stock ?? 0,
					core_has_charge: item.core_has_charge || false,
					core_cost: item.core_cost || 0,
					// Сохранённый core charge строки: без него тумблер «+ Core»
					// рисовался выключенным и любое сохранение (в т.ч. автосейв
					// перед приёмкой) выкидывало core charge из заказа.
					core_charge: Number(item.core_charge || 0)
				}));
			}

			const nonInventoryLines = Array.isArray(order.non_inventory_amounts)
				? order.non_inventory_amounts
				: [];
			renderOrderItems();
			renderNonInventoryRows(nonInventoryLines, isReceived);
			if (orderDateInput) {
				orderDateInput.value = String(order.order_date || orderDateInput.defaultValue || "").trim();
				if (orderDateInput._flatpickr) { orderDateInput._flatpickr.setDate(orderDateInput.value || null, false, "Y-m-d"); }
				setDateInputLocked(orderDateInput, isReceived);
			}
			createdOrderId.value = orderId;
			orderCreatedBox.classList.add("d-none");
			createOrderBtn.textContent = "Save";
			loadedOrderSnapshot = isReceived ? "" : currentOrderFormSnapshot();
			renderOrderTimeline(orderId, order);

			// Show attachments block when editing order
			var attGroup = document.getElementById('orderAttachmentsGroup');
			if (attGroup) {
				if (orderId) {
					attGroup.classList.remove('d-none');
					var attBlock = attGroup.querySelector('.attachments-block');
					if (attBlock) {
						attBlock.setAttribute('data-entity-id', orderId);
						var ctrl = window.AttachmentsGetBlock ? window.AttachmentsGetBlock(attBlock) : null;
						if (ctrl) { ctrl.setEntityId(orderId); ctrl.load(); }
						else if (window.AttachmentsInit) window.AttachmentsInit();
					}
				} else {
					attGroup.classList.add('d-none');
				}
			}
		}

		onDocument("click", async function (e) {
			if (!isPartsPageAlive()) return;
			const inlineDeleteBtn = e.target.closest(".js-delete-order-payment-inline");
			if (inlineDeleteBtn) {
				const paymentId = String(inlineDeleteBtn.getAttribute("data-payment-id") || "").trim();
				const orderId = String(inlineDeleteBtn.getAttribute("data-order-id") || "").trim();
				if (!paymentId || !orderId) return;
				if (!await appConfirm("Delete this payment?")) return; // inline delete

				const originalText = inlineDeleteBtn.textContent;
				inlineDeleteBtn.disabled = true;
				inlineDeleteBtn.textContent = "Deleting...";

				try {
					const res = await fetch(`/parts/api/payments/${encodeURIComponent(paymentId)}/delete`, {
						method: "POST",
						headers: { "Accept": "application/json" },
					});
					const data = await res.json();
					if (!res.ok || !data || !data.ok) {
						throw new Error((data && (data.message || data.error)) || "Failed to delete payment");
					}
					orderListNeedsRefresh = true;
					await loadOrderIntoModal(orderId);
					notifyWoPartsOrders();
				} catch (err) {
					appAlert(err.message || "Failed to delete payment", 'error');
					inlineDeleteBtn.disabled = false;
					inlineDeleteBtn.textContent = originalText;
				}
				return;
			}

			const btn = e.target.closest(".js-order-payment");
			if (!btn) return;

			const rowPaymentStatus = String(btn.getAttribute("data-payment-status") || "").trim().toLowerCase();
			if (rowPaymentStatus === "paid") return;

			const orderId = String(btn.getAttribute("data-order-id") || "").trim();
			if (!orderId) return;

			try {
				await openPartsOrderPaymentModal(orderId);
			} catch (err) {
				appAlert(err.message || "Failed to open payment modal", 'error');
			}
		});

		payOrderModalBtn?.addEventListener("click", async function () {
			const orderId = String(createdOrderId?.value || "").trim();
			if (!orderId) {
				appAlert("Create order first.", 'warning');
				return;
			}

			try {
				await openPartsOrderPaymentModal(orderId);
			} catch (err) {
				appAlert(err.message || "Failed to open payment modal", 'error');
			}
		});

		partsOrderPaymentSubmitBtn?.addEventListener("click", async function () {
			const orderId = String(partsOrderPaymentOrderIdInput?.value || "").trim();
			if (!orderId) return;

			const amount = parseFloat(partsOrderPaymentAmountInput?.value || "0");
			if (!(amount > 0)) {
				appAlert("Enter valid payment amount.", 'warning');
				return;
			}

			const method = String(partsOrderPaymentMethodInput?.value || "cash").trim() || "cash";
			const paymentDate = String(partsOrderPaymentDateInput?.value || "").trim();
			const notes = String(partsOrderPaymentNotesInput?.value || "").trim();

			if (!paymentDate) {
				appAlert("Select payment date.", 'warning');
				return;
			}

			const originalText = partsOrderPaymentSubmitBtn.textContent;
			partsOrderPaymentSubmitBtn.disabled = true;
			partsOrderPaymentSubmitBtn.textContent = "Saving...";

			try {
				const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/payment`, {
					method: "POST",
					headers: { "Content-Type": "application/json", "Accept": "application/json" },
					body: JSON.stringify({ amount, payment_method: method, payment_date: paymentDate, notes, pending_attachment_id: _partsPaymentPendingAttId || "" }),
				});
				const data = await res.json();
				if (!res.ok || !data || !data.ok) {
					throw new Error((data && (data.message || data.error)) || "Failed to save payment");
				}

				const openedOverOrderModal = !!(orderModal && orderModal.classList.contains("show"));
				const modal = bootstrap.Modal.getInstance(partsOrderPaymentModalEl);
				if (modal) modal.hide();

				if (openedOverOrderModal) {
					orderListNeedsRefresh = true;
					await loadOrderIntoModal(orderId);
					notifyWoPartsOrders();
				} else {
					finishOrderMutation();
				}
			} catch (err) {
				appAlert(err.message || "Failed to save payment", 'error');
			} finally {
				partsOrderPaymentSubmitBtn.disabled = false;
				partsOrderPaymentSubmitBtn.textContent = originalText;
			}
		});

		onDocument("click", async function (e) {
			if (!isPartsPageAlive()) return;

			const btn = e.target.closest(".js-delete-parts-payment");
			if (!btn) return;

			const paymentId = String(btn.getAttribute("data-payment-id") || "").trim();
			if (!paymentId) return;

			if (!await appConfirm("Delete this payment?")) return;

			const originalText = btn.textContent;
			btn.disabled = true;
			btn.textContent = "Deleting...";

			try {
				const res = await fetch(`/parts/api/payments/${encodeURIComponent(paymentId)}/delete`, {
					method: "POST",
					headers: { "Accept": "application/json" },
				});
				const data = await res.json();
				if (!res.ok || !data || !data.ok) {
					throw new Error((data && (data.message || data.error)) || "Failed to delete payment");
				}

				finishOrderMutation();
			} catch (err) {
				appAlert(err.message || "Failed to delete payment", 'error');
				btn.disabled = false;
				btn.textContent = originalText;
			}
		});

		function showVendorDropdown() {
			vendorDropdown.style.display = "block";
		}

		function getVendorLabelById(vendorId) {
			const option = vendorSelect.querySelector(`option[value="${vendorId}"]`);
			if (!option) return "";
			return String(option.textContent || "").trim();
		}

		function syncVendorSearchFromSelect() {
			const vendorId = String(vendorSelect.value || "").trim();
			if (!vendorId) {
				vendorSearchInput.value = "";
				vendorSearchInput.placeholder = "Search vendor...";
				return;
			}
			vendorSearchInput.value = getVendorLabelById(vendorId);
		}

		function renderVendorDropdown(filterText) {
			const q = String(filterText || "").trim().toLowerCase();
			const visible = q
				? vendorOptions.filter((v) => v.label.toLowerCase().includes(q))
				: vendorOptions;

			vendorDropdown.innerHTML = "";
			if (visible.length === 0) {
				vendorDropdown.innerHTML = `<div class="list-group-item text-muted">No vendors found</div>`;
				showVendorDropdown();
				return;
			}

			visible.forEach((vendor) => {
				const btn = document.createElement("button");
				btn.type = "button";
				btn.className = "list-group-item list-group-item-action";
				btn.textContent = vendor.label;
				btn.addEventListener("click", function () {
					vendorSelect.value = vendor.id;
					vendorSelect.dispatchEvent(new Event("change", { bubbles: true }));
					syncVendorSearchFromSelect();
					hideVendorDropdown();
				});
				vendorDropdown.appendChild(btn);
			});

			showVendorDropdown();
		}

		function showDropdown() {
			dropdown.style.display = "block";
		}

		async function searchParts(q) {
			if (searchAbort) searchAbort.abort();
			searchAbort = new AbortController();

			// include_inactive: в заказ можно положить неактивный парт — заказ его реактивирует.
			const res = await fetch(`/parts/api/search?q=${encodeURIComponent(q)}&limit=30&include_inactive=1`, {
				signal: searchAbort.signal,
			});
			return await res.json();
		}

		function ensureEmptyRowRemoved() {
			const empty = document.getElementById("emptyOrderRow");
			if (empty) empty.remove();
		}

		function ensureEmptyRowShown() {
			if (itemsBody.querySelectorAll("tr").length === 0) {
				const empty = document.createElement("tr");
				empty.id = "emptyOrderRow";
				empty.innerHTML = `<td colspan="7" class="text-center text-muted small py-3">No items added yet.</td>`;
				itemsBody.appendChild(empty);
			}
		}

		function addOrIncrementItem(item) {
			const pid = item.id;
			if (!pid) return;

			// Prevent adding items if order is received
			if (vendorSelect.disabled) {
				return;
			}

			const existing = itemsBody.querySelector(`tr[data-part-id="${pid}"]`);
			if (existing) {
				const qtyInput = existing.querySelector(".qty-input");
				if (qtyInput) {
					const cur = parseInt(qtyInput.value || "0", 10);
					qtyInput.value = String((cur || 0) + 1);
				}
				calculateOrderTotal();
				hideDropdown();
				partSearch.value = "";
				partSearch.focus();
				return;
			}

			ensureEmptyRowRemoved();

			const pn = item.part_number || "";
			const desc = item.description || "";
			// Цена по умолчанию — последняя закупочная (last_price); если заказов
			// ещё не было — средняя себестоимость.
			const hasLastPrice = item.last_price !== undefined && item.last_price !== null && Number(item.last_price) > 0;
			const price = (hasLastPrice ? Number(item.last_price) : Number(item.average_cost || 0)).toFixed(2);
			const inStock = parseInt(item.in_stock || 0, 10);
			const coreHasCharge = item.core_has_charge || false;
			const coreCost = Number(item.core_cost || 0).toFixed(2);
			const coreIncludedDefault = (item.include_core === undefined || item.include_core === null)
				? (coreHasCharge && Number(coreCost) > 0)
				: !!item.include_core;

			const corePriceCell = (coreHasCharge && Number(coreCost) > 0)
				? `<div class="form-check form-switch mt-1 d-inline-flex align-items-center" style="margin: 0;">
					<input class="form-check-input item-core-toggle" type="checkbox" ${coreIncludedDefault ? 'checked' : ''}>
					<label class="form-check-label small text-muted ms-1" style="margin-bottom: 0;">+ Core $${coreCost}</label>
				</div>`
				: '';

			// Неактивный парт: бейдж-подсказка — создание заказа сделает его активным.
			const inactiveBadge = (item.is_active === false)
				? ` <span class="badge text-bg-secondary ms-1" title="Inactive part — it becomes active again when this order is created">Inactive</span>`
				: "";

			const tr = document.createElement("tr");
			tr.setAttribute("data-part-id", pid);
			tr.setAttribute("data-part-number", pn);
			tr.setAttribute("data-part-description", desc);
			tr.setAttribute("data-core-has-charge", coreHasCharge ? "true" : "false");
			tr.setAttribute("data-core-cost", coreCost);
			tr.innerHTML = `
				<td class="fw-semibold">${escapeHtml(pn)}${inactiveBadge}</td>
				<td class="text-muted">${escapeHtml(desc) || "-"}</td>
				<td class="text-end text-muted">${inStock}${item.unit_short && item.unit_short !== 'ea' ? ' ' + item.unit_short : ''}</td>
				<td class="text-end">
					<input class="form-control form-control-sm text-end qty-input" type="number" min="1" step="1" value="1" required>
				</td>
				<td class="text-end">
					<input class="form-control form-control-sm text-end price-input" type="number" min="0" step="0.01" value="${price}" required>
					${corePriceCell}
				</td>
				<td class="text-end fw-semibold line-total">$0.00</td>
				<td class="text-end text-nowrap">
					<button type="button" class="btn btn-sm btn-outline-secondary item-to-supply-btn" title="${SUPPLY_BTN_TITLE}">Add to supply</button>
					<button type="button" class="btn btn-sm btn-outline-danger remove-item-btn">Remove</button>
				</td>
			`;
			itemsBody.appendChild(tr);

			calculateOrderTotal();
			hideDropdown();
			partSearch.value = "";
			partSearch.focus();
		}

		function renderOrderItems() {
			itemsBody.innerHTML = "";
			if (orderItems.length === 0) {
				ensureEmptyRowShown();
				calculateOrderTotal();
				return;
			}
			ensureEmptyRowRemoved();
			const isReceived = currentOrderStatus === "received";
			
			orderItems.forEach(item => {
				const coreHasCharge = !!item.core_has_charge;
				const coreCost = Number(item.core_cost || 0);
				const coreCharge = Number(item.core_charge || 0);
				// If the saved order had core_charge > 0, treat it as included.
				// Otherwise default ON for parts that have a core (matches new-row behavior).
				const coreIncluded = coreHasCharge && coreCost > 0
					? (coreCharge > 0)
					: false;
				const inStock = parseInt(item.in_stock || 0, 10);
				// Частичная приёмка: строка приведена к принятому, заказанное — подписью.
				const orderedQty = (typeof item.ordered_quantity === "number") ? item.ordered_quantity : null;
				const orderedNote = (isReceived && orderedQty !== null && orderedQty !== Number(item.quantity))
					? `<div class="small text-muted">ordered ${orderedQty}</div>`
					: "";

				const corePriceCell = (coreHasCharge && coreCost > 0)
					? `<div class="form-check form-switch mt-1 d-inline-flex align-items-center" style="margin: 0;">
						<input class="form-check-input item-core-toggle" type="checkbox" ${coreIncluded ? 'checked' : ''} ${isReceived ? 'disabled' : ''}>
						<label class="form-check-label small text-muted ms-1" style="margin-bottom: 0;">+ Core $${coreCost.toFixed(2)}</label>
					</div>`
					: '';

				const tr = document.createElement("tr");
				tr.setAttribute("data-part-id", item.part_id);
				tr.setAttribute("data-part-number", item.part_number || "");
				tr.setAttribute("data-part-description", item.description || "");
				tr.setAttribute("data-core-has-charge", coreHasCharge ? "true" : "false");
				tr.setAttribute("data-core-cost", coreCost.toFixed(2));

				const removeBtn = isReceived
					? `<button type="button" class="btn btn-sm btn-outline-danger remove-item-btn" disabled title="Unreceive order to delete items">Remove</button>`
					: `<button type="button" class="btn btn-sm btn-outline-danger remove-item-btn">Remove</button>`;
				// Принятый заказ не правится — кнопки supply в нём нет.
				const supplyBtn = isReceived
					? ""
					: `<button type="button" class="btn btn-sm btn-outline-secondary item-to-supply-btn" title="${SUPPLY_BTN_TITLE}">Add to supply</button>`;

				tr.innerHTML = `
					<td class="fw-semibold">${escapeHtml(item.part_number)}</td>
					<td class="text-muted">${escapeHtml(item.description) || "-"}</td>
					<td class="text-end text-muted">${inStock}${item.unit_short && item.unit_short !== 'ea' ? ' ' + item.unit_short : ''}</td>
					<td class="text-end">
						<input class="form-control form-control-sm text-end qty-input" type="number" min="1" step="1" value="${item.quantity}" required ${isReceived ? 'disabled' : ''}>
						${orderedNote}
					</td>
					<td class="text-end">
						<input class="form-control form-control-sm text-end price-input" type="number" min="0" step="0.01" value="${item.price}" required ${isReceived ? 'disabled' : ''}>
						${corePriceCell}
					</td>
					<td class="text-end fw-semibold line-total">$0.00</td>
					<td class="text-end text-nowrap">
						${supplyBtn}
						${removeBtn}
					</td>
				`;
				itemsBody.appendChild(tr);
			});
			calculateOrderTotal();
		}

		vendorSelect.addEventListener("change", function () {
			clearError();
			// Don't allow vendor change if order is received
			if (vendorSelect.disabled) {
				return;
			}
			syncVendorSearchFromSelect();
			partSearch.disabled = !vendorSelect.value;
			partSearch.value = "";
			hideDropdown();
			if (vendorSelect.value) partSearch.focus();
		});

		vendorSearchInput.addEventListener("focus", function () {
			if (vendorSearchInput.disabled) return;
			renderVendorDropdown(vendorSearchInput.value);
		});

		vendorSearchInput.addEventListener("input", function () {
			if (vendorSearchInput.disabled) return;
			renderVendorDropdown(vendorSearchInput.value);
		});

		partSearch.addEventListener("input", async function () {
			const q = (partSearch.value || "").trim();
			if (q.length < 2) { hideDropdown(); return; }

			try {
				const data = await searchParts(q);
				if (!data.ok) { hideDropdown(); return; }

				dropdown.innerHTML = "";

				if (!data.items || data.items.length === 0) {
					dropdown.innerHTML = `<div class="list-group-item text-muted">No results</div>`;
					showDropdown();
					return;
				}

				data.items.forEach((item) => {
					const el = document.createElement("button");
					el.type = "button";
					el.className = "list-group-item list-group-item-action";

					// Last — цена последнего заказа (дефолт строки), Avg — средняя себестоимость.
					const avgDisplay = Number(item.average_cost || 0).toFixed(2);
					const hasLast = item.last_price !== undefined && item.last_price !== null && Number(item.last_price) > 0;
					const priceDisplay = hasLast
						? `<span title="Price on the latest parts order">Last $${Number(item.last_price).toFixed(2)}</span> <span title="Average cost">· Avg $${avgDisplay}</span>`
						: `<span title="Average cost (no orders yet)">Avg $${avgDisplay}</span>`;
					const inStock = parseInt(item.in_stock || 0, 10);
					const coreInfo = item.core_has_charge && item.core_cost > 0
						? `<span class="badge bg-warning text-dark ms-1" title="Core charge included">+Core $${Number(item.core_cost).toFixed(2)}</span>`
						: '';
					const inactiveInfo = (item.is_active === false)
						? `<span class="badge text-bg-secondary ms-1" title="Inactive part — adding it to the order makes it active again">Inactive</span>`
						: '';

					el.innerHTML = `
						<div class="d-flex justify-content-between">
							<div class="fw-semibold">${escapeHtml(item.part_number)}${inactiveInfo}</div>
							<div class="text-muted small">${priceDisplay}${coreInfo} <span class="ms-2 badge ${item.stock_state === 'below' ? 'bg-danger' : item.stock_state === 'near' ? 'bg-warning text-dark' : (inStock > 0 ? 'bg-success' : 'bg-secondary')}">${inStock}${item.unit_short && item.unit_short !== 'ea' ? ' ' + item.unit_short : ''} in stock${item.stock_state === 'below' ? ' · below min' : item.stock_state === 'near' ? ' · near min' : ''}</span></div>
						</div>
						<div class="text-muted small">${escapeHtml(item.description)}</div>
					`;
					el.addEventListener("click", () => addOrIncrementItem(item));
					dropdown.appendChild(el);

					// Взаимозаменяемые парты — отдельными строками под основным результатом.
					(Array.isArray(item.alternates) ? item.alternates : []).forEach((alt) => {
						const altEl = document.createElement("button");
						altEl.type = "button";
						altEl.className = "list-group-item list-group-item-action cross-ref-alt-item";
						const altPrice = Number(alt.average_cost || 0).toFixed(2);
						const altStock = parseInt(alt.in_stock || 0, 10);
						altEl.innerHTML = `
							<div class="d-flex justify-content-between">
								<div><span class="text-muted small">&#8646; Cross ref:</span> <span class="fw-semibold">${escapeHtml(alt.part_number)}</span></div>
								<div class="text-muted small">$${altPrice} <span class="ms-2 badge ${altStock > 0 ? 'bg-success' : 'bg-secondary'}">${altStock} in stock</span></div>
							</div>
							<div class="text-muted small">${escapeHtml(alt.description || "")}</div>
						`;
						altEl.addEventListener("click", () => addOrIncrementItem(alt));
						dropdown.appendChild(altEl);
					});
				});

				showDropdown();
			} catch (e) {
				hideDropdown();
			}
		});

		onDocument("click", function (e) {
			if (!isPartsPageAlive()) return;
			if (!dropdown.contains(e.target) && e.target !== partSearch) hideDropdown();
			if (!vendorDropdown.contains(e.target) && e.target !== vendorSearchInput) hideVendorDropdown();
		});

		itemsBody.addEventListener("click", function (e) {
			const btn = e.target.closest(".item-to-supply-btn");
			if (!btn || btn.disabled || vendorSelect.disabled) return;
			const tr = btn.closest("tr[data-part-id]");
			if (!tr) return;
			// Сумма — как в колонке Total, вместе с включённым core charge.
			const amount = parseFloat((tr.querySelector(".line-total")?.textContent || "").replace("$", ""));
			if (!addSupplyLine(tr.getAttribute("data-part-number"), tr.getAttribute("data-part-description"), amount)) return;
			tr.remove();
			ensureEmptyRowShown();
			calculateOrderTotal();
		});

		itemsBody.addEventListener("click", function (e) {
			const btn = e.target.closest(".remove-item-btn");
			if (!btn) return;
			
			// Prevent deletion if received
			if (btn.disabled || vendorSelect.disabled) {
				return;
			}
			
			const tr = btn.closest("tr");
			if (tr) tr.remove();
			ensureEmptyRowShown();
			calculateOrderTotal();
		});

		// Recalculate total when quantity or price changes
		itemsBody.addEventListener("input", function (e) {
			if (e.target.classList.contains("qty-input") || e.target.classList.contains("price-input")) {
				calculateOrderTotal();
			}
		});

		itemsBody.addEventListener("change", function (e) {
			if (e.target.classList.contains("item-core-toggle")) {
				calculateOrderTotal();
			}
		});

		nonInventoryBody.addEventListener("input", function (e) {
			if (e.target.classList.contains("non-inv-desc") || e.target.classList.contains("non-inv-amount")) {
				ensureTrailingNonInventoryRow(vendorSelect.disabled);
				calculateOrderTotal();
			}
		});

		nonInventoryBody.addEventListener("change", function (e) {
			if (e.target.classList.contains("non-inv-type")) {
				ensureTrailingNonInventoryRow(vendorSelect.disabled);
			}
		});

		nonInventoryBody.addEventListener("click", function (e) {
			const btn = e.target.closest(".non-inv-remove-btn");
			if (!btn) return;
			if (btn.disabled || vendorSelect.disabled) return;

			const tr = btn.closest("tr");
			if (tr) tr.remove();
			ensureTrailingNonInventoryRow(false);
			calculateOrderTotal();
		});

		// Собирает vendor/date/items/non-inventory из модалки. Возвращает
		// { error } либо { payload, rows } — общий код для Create/Update и
		// для "Confirm order" (сохранить, потом подтвердить).
		function collectOrderPayload() {
			const vendorId = vendorSelect.value || "";
			const orderDate = String(orderDateInput?.value || "").trim();
			if (!vendorId) return { error: "Select vendor." };
			if (!orderDate) return { error: "Select order date." };

			const rows = Array.from(itemsBody.querySelectorAll("tr[data-part-id]"));

			const nonInventoryPayload = collectNonInventoryAmounts();
			if (nonInventoryPayload.error) return { error: nonInventoryPayload.error };

			if (rows.length === 0 && nonInventoryPayload.lines.length === 0) {
				return { error: "Add at least one item or non inventory amount." };
			}

			// Check if order is received
			if (vendorSelect.disabled) {
				return { error: "Cannot update received orders. Click 'Unreceive' first." };
			}

			const items = [];
			for (const tr of rows) {
				const pid = tr.getAttribute("data-part-id");
				const qty = parseInt((tr.querySelector(".qty-input")?.value || "0"), 10);
				const price = parseFloat((tr.querySelector(".price-input")?.value || "0"));
				const coreHasCharge = tr.getAttribute("data-core-has-charge") === "true";
				const coreToggle = tr.querySelector(".item-core-toggle");
				const includeCore = coreHasCharge && (coreToggle ? !!coreToggle.checked : true);

				if (!pid) continue;
				if (!qty || qty <= 0) return { error: "Qty must be > 0." };
				if (price < 0) return { error: "Price cannot be negative." };

				items.push({ part_id: pid, quantity: qty, price: price, include_core: includeCore });
			}

			const payload = { vendor_id: vendorId, order_date: orderDate, items, non_inventory_amounts: nonInventoryPayload.lines };
			// Заказ из почты: сервер оставит в нём только нерешённые строки. Иначе
			// после Save уже добавленная строка снова ждала бы решения и попала бы
			// в заказ второй раз.
			if (emailReviewLines?.querySelector("tr[data-email-unmatched]")) {
				payload.unmatched_items = unresolvedEmailRows().map((tr) => ({
					part_number: tr.querySelector(".scan-new-pn")?.value || "",
					description: tr.querySelector(".scan-new-desc")?.value || "",
					quantity: tr.querySelector(".scan-new-qty")?.value || "1",
					price: tr.querySelector(".scan-new-price")?.value || "0",
				}));
			}
			return { rows, payload };
		}

		// Снимок «сырого» состояния формы заказа: вендор, дата, строки партов
		// (id / qty / price / тумблер core) и non-inventory строки. Именно DOM,
		// а не collectOrderPayload(): тот возвращает ошибку (например, вендор
		// деактивирован), и правки молча считались бы отсутствующими — а
		// saveOrderChanges() эту ошибку покажет и приёмку остановит.
		function currentOrderFormSnapshot() {
			const items = Array.from(itemsBody.querySelectorAll("tr[data-part-id]")).map((tr) => {
				const coreToggle = tr.querySelector(".item-core-toggle");
				return [
					String(tr.getAttribute("data-part-id") || ""),
					String(tr.querySelector(".qty-input")?.value ?? ""),
					String(tr.querySelector(".price-input")?.value ?? ""),
					coreToggle ? (coreToggle.checked ? "1" : "0") : "",
				];
			});
			const nonInventory = Array.from(nonInventoryBody.querySelectorAll("tr")).map((tr) => [
				String(tr.querySelector(".non-inv-type")?.value ?? ""),
				String(tr.querySelector(".non-inv-desc")?.value ?? ""),
				String(tr.querySelector(".non-inv-amount")?.value ?? ""),
			]);
			return JSON.stringify({
				vendor_id: String(vendorSelect.value || ""),
				order_date: String(orderDateInput?.value || ""),
				items,
				non_inventory: nonInventory,
			});
		}

		// Есть ли в модалке правки, не сохранённые с момента загрузки заказа.
		function orderModalIsDirty() {
			return currentOrderFormSnapshot() !== loadedOrderSnapshot;
		}

		async function createOrderAjax() {
			clearError();

			const collected = collectOrderPayload();
			if (collected.error) { showError(collected.error); return; }
			const rows = collected.rows;

			createOrderBtn.disabled = true;

			try {
				const isEdit = createdOrderId.value !== "";
				const endpoint = isEdit
					? `/parts/api/orders/${createdOrderId.value}/update`
					: "/parts/api/orders/create";
				const method = isEdit ? "PUT" : "POST";

				const payload = collected.payload;
				const woLink = woLinkContext();
				if (!isEdit && woLink) {
					if (woLink.workOrderId) payload.work_order_id = woLink.workOrderId;
					else payload.pending_work_order_id = woLink.pendingWorkOrderId;
				}

				const res = await fetch(endpoint, {
					method: method,
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify(payload),
				});
				const data = await res.json();

				if (!data.ok) {
					showError(data.error || (isEdit ? "Update order failed." : "Create order failed."));
					createOrderBtn.disabled = false;
					return;
				}

				if (isEdit) {
					// Список на странице остаётся серверным HTML — после правки
					// закрываем модалку и обновляем его, как receive/delete.
					appAlert("Order updated", "success");
					const modalEl = document.getElementById("orderModal");
					const inst = window.bootstrap?.Modal?.getInstance(modalEl);
					if (inst) inst.hide();
					finishOrderMutation();
					return;
				}

				if (!isEdit) {
					orderListNeedsRefresh = true;
					createdOrderId.value = data.order_id;

					// Auto-attach scanned invoice file
					if (scannedInvoiceFile) {
						const attachFD = new FormData();
						attachFD.append("entity_type", "parts_order");
						attachFD.append("entity_id", data.order_id);
						attachFD.append("files", scannedInvoiceFile);
						fetch("/attachments/api/upload", {
							method: "POST",
							body: attachFD,
						}).catch(() => {});
						scannedInvoiceFile = null;
					}
				}
				orderCreatedBox.classList.remove("d-none");

				vendorSelect.disabled = true;
				partSearch.disabled = true;

				rows.forEach((tr) => {
					const q = tr.querySelector(".qty-input");
					const p = tr.querySelector(".price-input");
					if (q) q.disabled = true;
					if (p) p.disabled = true;
					tr.querySelectorAll(".remove-item-btn, .item-to-supply-btn").forEach((b) => { b.disabled = true; });
				});

				Array.from(nonInventoryBody.querySelectorAll("input,button")).forEach((el) => {
					el.disabled = true;
				});

				// Только что созданный заказ = сохранённое состояние формы: Receive
				// из этого же диалога не должен считать её «с правками».
				loadedOrderSnapshot = currentOrderFormSnapshot();

				notifyWoPartsOrders();

			} catch (e) {
				showError("Network error while " + (createdOrderId.value ? "updating" : "creating") + " order.");
				createOrderBtn.disabled = false;
			}
		}

		// Диалог приёмки: vendor bill, фактически принятое количество по каждой
		// строке (принято ≠ заказано — бэкенд приводит заказ к принятому, 0
		// выкидывает строку) и, если в магазине есть локации, куда положить парт.
		// Дефолт селекта — дефолтная локация парта; если у парта её нет,
		// выбранная здесь локация станет дефолтной (логика на бэкенде).
		async function askReceiveDetails(orderId, defaultValue) {
			if (typeof Swal === 'undefined') {
				const value = window.prompt("Vendor Bill (invoice number). Leave blank if none.", String(defaultValue || "").trim());
				if (value === null) return null;
				return { vendorBill: String(value || "").trim(), itemLocations: {}, itemQuantities: {} };
			}

			// Без контекста диалог не открываем: иначе заказ принялся бы «как
			// заказано», хотя пользователь строк не видел. null = отмена.
			let ctx = null;
			try {
				const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/receive-context`, {
					headers: { "Accept": "application/json" }
				});
				let data = null;
				try {
					data = await res.json();
				} catch (parseErr) {
					data = null;
				}
				if (!res.ok || !data || !data.ok) {
					appAlert((data && data.error) || `Failed to load order lines (HTTP ${res.status}).`, "error");
					return null;
				}
				ctx = data;
			} catch (err) {
				appAlert("Network error while loading order lines.", "error");
				return null;
			}

			const items = Array.isArray(ctx.items) ? ctx.items : [];
			const locations = Array.isArray(ctx.locations) ? ctx.locations : [];
			const hasLocations = locations.length > 0;
			// Заказ с non-inventory суммами бэкенд принимает и при нулях по всем
			// строкам (счёт только за shop supply) — клиентская проверка «хотя бы
			// одна строка принята» только когда таких сумм нет.
			const hasNonInventoryAmounts = !!ctx.has_non_inventory_amounts;

			const locationOptions = function (selectedId) {
				const opts = ['<option value=""' + (!selectedId ? ' selected' : '') + '>Unassigned</option>'];
				locations.forEach(function (l) {
					opts.push('<option value="' + escapeHtml(l.id) + '"' +
						(selectedId === l.id ? ' selected' : '') + '>' + escapeHtml(l.path) + '</option>');
				});
				return opts.join("");
			};

			let html =
				'<div class="text-start" data-flex-table="off">' +
				'<label class="form-label small mb-1">Vendor Bill (leave blank if none)</label>' +
				'<input type="text" id="swalVendorBill" class="form-control form-control-sm" placeholder="e.g. INV-12345" value="' +
				escapeHtml(String(defaultValue || "").trim()) + '">';

			if (items.length) {
				// \u041f\u043e\u0434\u0441\u043a\u0430\u0437\u043a\u0430 \u043f\u0440\u043e \u0447\u0430\u0441\u0442\u0438\u0447\u043d\u0443\u044e \u043f\u0440\u0438\u0451\u043c\u043a\u0443 \u2014 \u0442\u043e\u043b\u044c\u043a\u043e \u043a\u043e\u0433\u0434\u0430 \u0435\u0441\u0442\u044c \u0441\u0442\u0440\u043e\u043a\u0438
				// (\u0437\u0430\u043a\u0430\u0437 \u043b\u0438\u0448\u044c \u0441 non-inventory \u0441\u0443\u043c\u043c\u0430\u043c\u0438 \u043f\u043e\u043a\u0430\u0437\u044b\u0432\u0430\u0435\u0442 \u043e\u0434\u0438\u043d Vendor Bill).
				html += '<div class="form-text">Received fewer or more than ordered? Enter the actual quantity \u2014 the order is updated to match. 0 removes the line.</div>';
				html += '<div class="mt-3" style="max-height: 300px; overflow-y: auto;">' +
					'<table class="table table-sm align-middle mb-0"><thead><tr>' +
					'<th class="small">Part</th>' +
					'<th class="small text-end">Ordered</th>' +
					'<th class="small text-end" style="width: 96px;">Received</th>' +
					(hasLocations ? '<th class="small" style="width: 40%;">Location</th>' : '') +
					'</tr></thead><tbody>';
				items.forEach(function (it) {
					const ordered = Number(it.quantity || 0);
					const description = String(it.description || "").trim();
					const inactiveBadge = (it.is_active === false)
						? ' <span class="badge text-bg-secondary">Inactive</span>'
						: '';
					html += '<tr>' +
						'<td class="small"><strong>' + escapeHtml(it.part_number) + '</strong>' + inactiveBadge +
						(description ? '<div class="text-muted small">' + escapeHtml(description) + '</div>' : '') +
						'</td>' +
						'<td class="small text-end">' + ordered + '</td>' +
						'<td><input type="number" min="0" step="1" class="form-control form-control-sm text-end swal-recv-qty" data-part-id="' +
						escapeHtml(it.part_id) + '" value="' + ordered + '"></td>';
					if (hasLocations) {
						html += '<td>' + ((it.tracked === false)
							? '<span class="text-muted">\u2014</span>'
							: '<select class="form-select form-select-sm swal-recv-loc" data-part-id="' +
								escapeHtml(it.part_id) + '">' + locationOptions(it.default_location_id) + '</select>') +
							'</td>';
					}
					html += '</tr>';
				});
				html += '</tbody></table></div>';
			}
			html += '</div>';

			// Temporarily hide the Bootstrap modal so its focus trap doesn't block SweetAlert input
			const openModal = document.querySelector('.modal.show');
			if (openModal) openModal.style.display = 'none';
			const noAnim = { popup: '', backdrop: '' };
			const result = await Swal.fire({
				title: 'Receive Order',
				html: html,
				width: (items.length && hasLocations) ? '42em' : undefined,
				showCancelButton: true,
				confirmButtonText: 'Receive Order',
				cancelButtonText: 'Cancel',
				confirmButtonColor: '#1a7a42',
				cancelButtonColor: '#6c757d',
				showClass: noAnim,
				hideClass: noAnim,
				focusConfirm: false,
				preConfirm: function () {
					const vendorBill = String((document.getElementById("swalVendorBill") || {}).value || "").trim();
					const itemLocations = {};
					document.querySelectorAll(".swal-recv-loc").forEach(function (sel) {
						itemLocations[sel.dataset.partId] = sel.value || "";
					});
					const itemQuantities = {};
					let invalid = false;
					let anyReceived = false;
					const qtyInputs = document.querySelectorAll(".swal-recv-qty");
					qtyInputs.forEach(function (inp) {
						const raw = String(inp.value || "").trim();
						const qty = raw === "" ? NaN : Number(raw);
						if (!Number.isInteger(qty) || qty < 0) { invalid = true; return; }
						itemQuantities[inp.dataset.partId] = qty;
						if (qty > 0) anyReceived = true;
					});
					if (invalid) {
						Swal.showValidationMessage('Received quantity must be a whole number (0 or more).');
						return false;
					}
					if (qtyInputs.length && !anyReceived && !hasNonInventoryAmounts) {
						Swal.showValidationMessage('Enter at least one received quantity.');
						return false;
					}
					return { vendorBill: vendorBill, itemLocations: itemLocations, itemQuantities: itemQuantities };
				},
			});
			if (openModal) openModal.style.display = '';
			if (!result.isConfirmed) return null;
			return result.value || { vendorBill: "", itemLocations: {}, itemQuantities: {} };
		}

		async function receiveOrderWithVendorBill(orderId, vendorBill, itemLocations, itemQuantities) {
			const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/receive`, {
				method: "POST",
				headers: { "Content-Type": "application/json", "Accept": "application/json" },
				body: JSON.stringify({
					vendor_bill: String(vendorBill || "").trim(),
					item_locations: itemLocations || {},
					item_quantities: itemQuantities || {},
				}),
			});
			const data = await res.json();
			if (!res.ok || !data || !data.ok) {
				throw new Error((data && (data.error || data.message)) || "Receive failed.");
			}
			return data;
		}

		function receiveSuccessMessage(data) {
			const changes = Array.isArray(data && data.quantity_changes) ? data.quantity_changes : [];
			if (changes.length) {
				return `Order received \u2014 quantities updated to what was received (${changes.length} line(s)).`;
			}
			return `Order received! ${data.updated_parts} parts updated.`;
		}

		// После unreceive / удаления принятого заказа: парты, ушедшие в минус
		// (их уже списали на work orders). Итог операции (lead) входит в то же
		// предупреждение — отдельный success-тост сменялся бы им сразу. Ждём
		// «OK»: страница перезагружается сразу после. Возвращает true, если
		// предупреждение показано (иначе вызывающий показывает обычный success).
		async function warnNegativeStock(list, lead) {
			if (!Array.isArray(list) || list.length === 0) return false;
			const names = list.map(function (row) {
				const after = String(row.stock_after).replace("-", "\u2212");
				return `${row.part_number || row.part_id || "?"} (${after})`;
			});
			const message = (lead ? String(lead).trim() + " " : "") + "Stock is now negative: " + names.join(", ");
			await appAlert(message, "warning");
			return true;
		}

		async function receiveOrderAjax() {
			clearError();

			const oid = createdOrderId.value || "";
			if (!oid) { showError("Order id missing."); return; }
			const details = await askReceiveDetails(oid, currentVendorBill);
			if (details === null) return;

			receiveBtn.disabled = true;

			try {
				await receiveOrderWithVendorBill(oid, details.vendorBill, details.itemLocations, details.itemQuantities);
				currentVendorBill = details.vendorBill;

				const modalEl = document.getElementById("orderModal");
				const modal = window.bootstrap?.Modal?.getInstance(modalEl);
				if (modal) modal.hide();

				finishOrderMutation();
			} catch (e) {
				showError("Network error while receiving order.");
				receiveBtn.disabled = false;
			}
		}

		createOrderBtn.addEventListener("click", createOrderAjax);
		if (receiveBtn) {
			receiveBtn.addEventListener("click", receiveOrderAjax);
		}

		// Receive order button in modal
		if (receiveOrderModalBtn) {
			receiveOrderModalBtn.addEventListener("click", async function () {
				const orderId = createdOrderId.value;
				if (!orderId) return;
				// Правки количеств/цен в таблице заказа сначала сохраняются —
				// диалог приёмки открывается с сохранёнными количествами.
				if (orderModalIsDirty()) {
					clearError();
					let saved = false;
					try {
						saved = await saveOrderChanges(orderId);
					} catch (err) {
						showError("Network error while saving order.");
					}
					if (!saved) return;
					orderListNeedsRefresh = true;
					// На странице WO блок заказов обновляется событием (вне WO — no-op).
					notifyWoPartsOrders();
					loadedOrderSnapshot = currentOrderFormSnapshot();
				}
				const details = await askReceiveDetails(orderId, currentVendorBill);
				if (details === null) return;

				try {
					const data = await receiveOrderWithVendorBill(orderId, details.vendorBill, details.itemLocations, details.itemQuantities);
					currentVendorBill = details.vendorBill;
					appAlert(receiveSuccessMessage(data), 'success');
					const modalEl = document.getElementById("orderModal");
					const modal = window.bootstrap?.Modal?.getInstance(modalEl);
					if (modal) modal.hide();
					finishOrderMutation();
				} catch (err) {
					appAlert(err.message || "Network error while receiving order", 'error');
				}
			});
		}

		// Unreceive order button in modal
		if (unreceiveOrderModalBtn) {
			unreceiveOrderModalBtn.addEventListener("click", async function () {
				const orderId = createdOrderId.value;
				if (!orderId) return;

				if (await appConfirm("Unreceive this order? Received quantities are taken back out of stock (stock can go below zero if parts were already used).")) {
					try {
						const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/unreceive`, {
							method: "POST"
						});
						const data = await res.json();

						if (data.ok) {
							const warned = await warnNegativeStock(
								data.negative_stock,
								`Order unreceived (${data.updated_parts} parts removed).`
							);
							if (!warned) appAlert(`Order unreceived! ${data.updated_parts} parts removed from inventory.`, 'success');
							const modalEl = document.getElementById("orderModal");
							const modal = window.bootstrap?.Modal?.getInstance(modalEl);
							if (modal) modal.hide();
							finishOrderMutation();
						} else {
							appAlert("Error: " + (data.error || "Failed to unreceive order"), 'error');
						}
					} catch (err) {
						appAlert("Network error while unreceiving order", 'error');
					}
				}
			});
		}

		// Reset form when modal is closed
		orderModal?.addEventListener("hidden.bs.modal", function () {
			if (orderListNeedsRefresh) {
				orderListNeedsRefresh = false;
				// В контексте WO страница не перезагружается (см. finishOrderMutation) —
				// блок заказов уже обновлён событием.
				if (!woLinkContext()) {
					location.reload();
					return;
				}
			}
			vendorSelect.value = "";
			vendorSelect.disabled = false;
			vendorSearchInput.value = "";
			vendorSearchInput.disabled = false;
			if (orderDateInput) {
				orderDateInput.value = orderDateInput.defaultValue || "";
				setDateInputLocked(orderDateInput, false);
			}
			hideVendorDropdown();
			partSearch.value = "";
			partSearch.disabled = true;
			dropdown.style.display = "none";
			orderItems = [];
			renderOrderItems();
			renderNonInventoryRows([], false);
			createdOrderId.value = "";
			orderCreatedBox.classList.add("d-none");
			orderAlert.classList.add("d-none");
			createOrderBtn.textContent = "Create order";
			createOrderBtn.disabled = false;
			if (receiveOrderModalBtn) receiveOrderModalBtn.style.display = "none";
			if (unreceiveOrderModalBtn) unreceiveOrderModalBtn.style.display = "none";
			if (payOrderModalBtn) payOrderModalBtn.style.display = "none";
			renderEmailOrderReview(null, "");
			currentVendorBill = "";
			loadedOrderSnapshot = "";
			if (receiveBtn) receiveBtn.disabled = false;
			if (orderDatesBlock) orderDatesBlock.classList.add("d-none");
			if (orderMetaCreated) orderMetaCreated.textContent = "-";
			if (orderMetaReceived) orderMetaReceived.textContent = "-";
			if (orderMetaPaymentsBody) orderMetaPaymentsBody.innerHTML = `<tr><td colspan="5" class="text-center text-muted small py-3">No payments yet.</td></tr>`;

			// Reset scan UI
			const scanProgress = document.getElementById("invoiceScanProgress");
			const scanResult = document.getElementById("invoiceScanResult");
			if (scanProgress) scanProgress.classList.add("d-none");
			if (scanResult) scanResult.classList.add("d-none");
			const fileInput = document.getElementById("invoiceFileInput");
			if (fileInput) fileInput.value = "";
			scannedInvoiceFile = null;
			scannedVendorData = null;
		});

		// ── Invoice AI Scan ──────────────────────────────────────────────────
		const invoiceFileInput = document.getElementById("invoiceFileInput");
		const scanProgress = document.getElementById("invoiceScanProgress");
		const scanResult = document.getElementById("invoiceScanResult");
		const scanDetails = document.getElementById("invoiceScanDetails");
		const dismissScanBtn = document.getElementById("dismissScanResult");

		if (invoiceFileInput) {
			invoiceFileInput.addEventListener("change", async function () {
				const file = this.files?.[0];
				if (!file) return;

				// Show progress
				scanProgress?.classList.remove("d-none");
				scanResult?.classList.add("d-none");
				clearError();

				// Keep file for attachment later
				scannedInvoiceFile = file;

				const formData = new FormData();
				formData.append("invoice", file);

				try {
					const resp = await fetch("/parts/api/orders/parse-invoice", {
						method: "POST",
						body: formData,
					});
					const data = await resp.json();

					scanProgress?.classList.add("d-none");

					if (!data.ok) {
						showError(data.error || "Failed to scan invoice.");
						return;
					}

					// Apply vendor match
					if (data.vendor_match && !vendorSelect.disabled) {
						vendorSelect.value = data.vendor_match.vendor_id;
						vendorSearchInput.value = data.vendor_match.vendor_name;
						vendorSelect.dispatchEvent(new Event("change"));
						partSearch.disabled = false;
					}

					// Save scanned vendor data for modal pre-fill
					scannedVendorData = {
						name: data.vendor_name || "",
						address: data.vendor_address || "",
						phone: data.vendor_phone || "",
						email: data.vendor_email || "",
						website: data.vendor_website || "",
						contact_first_name: data.vendor_contact_first_name || "",
						contact_last_name: data.vendor_contact_last_name || "",
					};

					// Build result summary
					const matched = data.items.filter(i => i.matched_part);
					const unmatched = data.items.filter(i => !i.matched_part);

					let details = "";

					// ── Vendor section ───────────────────────────────────
					if (data.vendor_match) {
						details += `<div class="mb-2"><i class="bi bi-check-circle text-success me-1"></i><strong>Vendor:</strong> ${escapeHtml(data.vendor_match.vendor_name)} — matched</div>`;
					} else {
						details += `<div class="mb-2 p-2 border rounded bg-light">`;
						details += `<div class="d-flex align-items-center gap-2 flex-wrap">`;
						details += `<i class="bi bi-exclamation-triangle text-warning me-1"></i>`;
						details += `<strong>Vendor not found:</strong> ${escapeHtml(data.vendor_name)}`;
						details += `<button type="button" class="btn btn-sm btn-outline-success" id="openScanVendorModalBtn" data-vendor-name="${escapeHtml(data.vendor_name)}"><i class="bi bi-plus-lg me-1"></i>Create Vendor</button>`;
						details += `</div></div>`;
					}

					details += `<div class="mb-2"><strong>Invoice #:</strong> ${escapeHtml(data.invoice_number)} &nbsp; <strong>Date:</strong> ${escapeHtml(data.invoice_date)}</div>`;
					details += `<div class="mb-2"><strong>Items:</strong> ${data.items.length} found — ${matched.length} matched, ${unmatched.length} new</div>`;

					// ── Matched items (editable) ─────────────────────────
					if (matched.length > 0) {
						details += `<div class="mt-2"><strong>Matched parts:</strong></div>`;
						details += `<div class="table-responsive mt-1"><table class="table table-sm table-bordered mb-0"><thead><tr>`;
						details += `<th>Part #</th><th>Description</th><th style="width:80px;">Qty</th><th style="width:110px;">Price</th><th style="width:100px;" class="text-end">Total</th><th style="width:1%;">Action</th>`;
						details += `</tr></thead><tbody>`;
						for (const item of matched) {
							const mp = item.matched_part;
							const hasCore = !!mp.core_has_charge && Number(mp.core_cost || 0) > 0;
							const coreCost = Number(mp.core_cost || 0).toFixed(2);
							const coreBadge = hasCore
								? ` <span class="badge bg-warning text-dark" title="Core charge: $${coreCost} per unit">+ Core $${coreCost}</span>`
								: '';
							const inactiveBadge = (mp.is_active === false)
								? ` <span class="badge text-bg-secondary" title="Inactive part — it becomes active again when the order is created">Inactive</span>`
								: '';
							details += `<tr data-scan-matched="1" data-scan-part-id="${escapeHtml(mp.part_id)}" data-scan-core-has-charge="${hasCore ? 'true' : 'false'}" data-scan-core-cost="${coreCost}">
								<td><strong>${escapeHtml(mp.part_number)}</strong>${coreBadge}${inactiveBadge}</td>
								<td class="text-muted">${escapeHtml(mp.description || item.description)}</td>
								<td><input type="number" class="form-control form-control-sm scan-match-qty" min="1" step="1" value="${item.quantity}"></td>
								<td><input type="number" class="form-control form-control-sm scan-match-price" min="0" step="0.01" value="${Number(item.price).toFixed(2)}" ${scanPriceTitle(item)}></td>
								<td class="text-end scan-line-total">$${scanLineTotal(item.quantity, item.price)}</td>
								<td class="text-nowrap"><button type="button" class="btn btn-sm btn-primary add-scanned-matched-btn"><i class="bi bi-plus-lg me-1"></i>Add</button> <button type="button" class="btn btn-sm btn-outline-secondary scan-to-supply-btn" title="${SUPPLY_BTN_TITLE}">Add to supply</button></td>
							</tr>`;
						}
						details += `</tbody></table></div>`;
						if (matched.length > 1) {
							details += `<div class="mt-1"><button type="button" class="btn btn-sm btn-primary" id="addAllMatchedBtn"><i class="bi bi-plus-lg me-1"></i>Add All Matched</button></div>`;
						}
					}

					// ── Unmatched items (editable) ───────────────────────
					if (unmatched.length > 0) {
						details += `<div class="mt-3"><strong>New parts (not in database):</strong></div>`;
						details += `<div class="table-responsive mt-1"><table class="table table-sm table-bordered mb-0"><thead><tr>`;
						details += `<th style="min-width:140px;">Part #</th><th style="min-width:200px;">Description</th><th style="width:80px;">Qty</th><th style="width:110px;">Price</th><th style="width:100px;" class="text-end">Total</th><th style="width:1%;">Action</th>`;
						details += `</tr></thead><tbody>`;
						for (const item of unmatched) {
							details += `<tr data-scan-unmatched="1">
								<td><input type="text" class="form-control form-control-sm scan-new-pn" value="${escapeHtml(item.part_number)}" placeholder="Part number"></td>
								<td><input type="text" class="form-control form-control-sm scan-new-desc" value="${escapeHtml(item.description)}" placeholder="Description"></td>
								<td><input type="number" class="form-control form-control-sm scan-new-qty" min="1" step="1" value="${item.quantity}"></td>
								<td><input type="number" class="form-control form-control-sm scan-new-price" min="0" step="0.01" value="${Number(item.price).toFixed(2)}" ${scanPriceTitle(item)}></td>
								<td class="text-end scan-line-total">$${scanLineTotal(item.quantity, item.price)}</td>
								<td class="text-nowrap"><button type="button" class="btn btn-sm btn-outline-primary create-scanned-part-btn"><i class="bi bi-plus-lg me-1"></i>Create & Add</button> <button type="button" class="btn btn-sm btn-outline-secondary scan-to-supply-btn" title="${SUPPLY_BTN_TITLE}">Add to supply</button></td>
							</tr>`;
						}
						details += `</tbody></table></div>`;
						if (unmatched.length > 1) {
							details += `<div class="mt-1"><button type="button" class="btn btn-sm btn-outline-primary" id="createAllUnmatchedBtn"><i class="bi bi-plus-lg me-1"></i>Create & Add All</button></div>`;
						}
					}

					if (scanDetails) scanDetails.innerHTML = details;
					scanResult?.classList.remove("d-none");

				} catch (err) {
					scanProgress?.classList.add("d-none");
					showError("Network error during invoice scan.");
					console.error(err);
				}

				// Reset file input so the same file can be re-selected
				this.value = "";
			});
		}

		dismissScanBtn?.addEventListener("click", () => {
			scanResult?.classList.add("d-none");
		});

		// ── Create Vendor from scan (modal) ──────────────────────────────
		const scanVendorModalEl = document.getElementById("scanVendorModal");
		const scanVendorModal = scanVendorModalEl ? new bootstrap.Modal(scanVendorModalEl) : null;
		const scanVendorNameInput = document.getElementById("scanVendorNameInput");
		const scanVendorWebsite = document.getElementById("scanVendorWebsite");
		const scanVendorAddress = document.getElementById("scanVendorAddress");
		const scanVendorNotesInput = document.getElementById("scanVendorNotesInput");
		const scanVendorContactsForm = document.getElementById("scanVendorContactsForm");
		const scanVendorSubmitBtn = document.getElementById("scanVendorSubmitBtn");
		const scanVendorAlert = document.getElementById("scanVendorAlert");

		// Open vendor modal from scan results
		onDocument("click", function (e) {
			const btn = e.target.closest("#openScanVendorModalBtn");
			if (!btn || !scanVendorModal) return;

			// Pre-fill all fields from scanned data
			const vd = scannedVendorData || {};
			if (scanVendorNameInput) scanVendorNameInput.value = vd.name || btn.dataset.vendorName || "";
			if (scanVendorWebsite) scanVendorWebsite.value = vd.website || "";
			if (scanVendorAddress) scanVendorAddress.value = vd.address || "";
			if (scanVendorNotesInput) scanVendorNotesInput.value = "";
			if (scanVendorAlert) scanVendorAlert.classList.add("d-none");
			if (scanVendorSubmitBtn) {
				scanVendorSubmitBtn.disabled = false;
				scanVendorSubmitBtn.textContent = "Create Vendor";
			}

			// Pre-fill contacts from scanned data
			const hasContact = vd.contact_first_name || vd.contact_last_name || vd.phone || vd.email;
			if (scanVendorContactsForm && window.RoobicoContacts) {
				if (hasContact) {
					window.RoobicoContacts.setContacts(scanVendorContactsForm, [{
						first_name: vd.contact_first_name || "",
						last_name: vd.contact_last_name || "",
						phone: vd.phone || "",
						email: vd.email || "",
						is_main: true,
					}]);
				} else {
					window.RoobicoContacts.setContacts(scanVendorContactsForm, [{ is_main: true }]);
				}
			}

			scanVendorModal.show();
		});

		// Submit vendor creation from modal
		if (scanVendorSubmitBtn) {
			scanVendorSubmitBtn.addEventListener("click", function () {
				const name = (scanVendorNameInput?.value || "").trim();
				if (!name) {
					if (scanVendorAlert) {
						scanVendorAlert.textContent = "Vendor name is required.";
						scanVendorAlert.classList.remove("d-none");
					}
					return;
				}

				if (scanVendorAlert) scanVendorAlert.classList.add("d-none");

				// Collect contacts
				let contacts = [];
				if (scanVendorContactsForm && window.RoobicoContacts) {
					contacts = window.RoobicoContacts.getContacts(scanVendorContactsForm);
				}

				scanVendorSubmitBtn.disabled = true;
				scanVendorSubmitBtn.innerHTML = `<span class="spinner-border spinner-border-sm me-1"></span>Creating...`;

				fetch("/vendors/api/create", {
					method: "POST",
					headers: { "Content-Type": "application/json" },
					body: JSON.stringify({
						name: name,
						website: (scanVendorWebsite?.value || "").trim(),
						address: (scanVendorAddress?.value || "").trim(),
						notes: (scanVendorNotesInput?.value || "").trim(),
						contacts: contacts,
					}),
				})
				.then(r => r.json())
				.then(result => {
					if (result.ok && result.vendor_id) {
						// Add to vendor select dropdown
						const opt = document.createElement("option");
						opt.value = result.vendor_id;
						opt.textContent = result.vendor_name;
						vendorSelect.appendChild(opt);

						// Select the new vendor
						vendorSelect.value = result.vendor_id;
						vendorSearchInput.value = result.vendor_name;
						vendorSelect.dispatchEvent(new Event("change"));
						partSearch.disabled = false;

						// Close modal
						scanVendorModal.hide();

						// Update scan result UI
						const vendorSection = scanResult?.querySelector(".bg-light");
						if (vendorSection) {
							vendorSection.innerHTML = `<i class="bi bi-check-circle text-success me-1"></i><strong>Vendor:</strong> ${escapeHtml(result.vendor_name)} — created & selected`;
							vendorSection.classList.remove("bg-light");
						}
					} else {
						scanVendorSubmitBtn.disabled = false;
						scanVendorSubmitBtn.textContent = "Create Vendor";
						if (scanVendorAlert) {
							scanVendorAlert.textContent = result.message || result.error || "Failed to create vendor.";
							scanVendorAlert.classList.remove("d-none");
						}
					}
				})
				.catch(() => {
					scanVendorSubmitBtn.disabled = false;
					scanVendorSubmitBtn.textContent = "Create Vendor";
					if (scanVendorAlert) {
						scanVendorAlert.textContent = "Network error creating vendor.";
						scanVendorAlert.classList.remove("d-none");
					}
				});
			});
		}

		// Ensure z-index stacking when scan vendor modal opens over order modal
		scanVendorModalEl?.addEventListener("shown.bs.modal", function () {
			const backdrops = document.querySelectorAll(".modal-backdrop.show");
			if (backdrops.length > 1) {
				backdrops[backdrops.length - 1].style.zIndex = "1070";
			}
			scanVendorModalEl.style.zIndex = "1075";
		});

		scanVendorModalEl?.addEventListener("hidden.bs.modal", function () {
			scanVendorModalEl.style.zIndex = "";
			if (orderModal && orderModal.classList.contains("show")) {
				document.body.classList.add("modal-open");
			}
		});

		// ── Add single matched part from scan ────────────────────────────
		onDocument("click", function (e) {
			const btn = e.target.closest(".add-scanned-matched-btn");
			if (!btn) return;

			const tr = btn.closest("tr[data-scan-matched]");
			if (!tr) return;

			const partId = tr.getAttribute("data-scan-part-id");
			const partNumber = tr.querySelector("td strong")?.textContent || "";
			const desc = tr.querySelector("td.text-muted")?.textContent || "";
			const qty = parseInt(tr.querySelector(".scan-match-qty")?.value || "1", 10);
			const price = parseFloat(tr.querySelector(".scan-match-price")?.value || "0");
			const coreHasCharge = tr.dataset.scanCoreHasCharge === "true";
			const coreCost = parseFloat(tr.dataset.scanCoreCost || "0");

			addOrIncrementItem({
				id: partId,
				part_number: partNumber,
				description: desc,
				average_cost: price,
				core_has_charge: coreHasCharge,
				core_cost: coreCost,
			});
			const row = itemsBody.querySelector(`tr[data-part-id="${partId}"]`);
			if (row) {
				const qtyInput = row.querySelector(".qty-input");
				if (qtyInput) qtyInput.value = String(qty);
				const priceInput = row.querySelector(".price-input");
				if (priceInput) priceInput.value = Number(price).toFixed(2);
			}
			calculateOrderTotal();

			btn.innerHTML = `<i class="bi bi-check-lg"></i> Added`;
			btn.classList.remove("btn-primary");
			btn.classList.add("btn-success");
			btn.disabled = true;
			tr.querySelector(".scan-to-supply-btn")?.remove();
		});

		// ── Строка скана / письма → supply ───────────────────────────────
		onDocument("click", function (e) {
			const btn = e.target.closest(".scan-to-supply-btn");
			if (!btn || vendorSelect.disabled) return;
			const tr = btn.closest("tr[data-scan-matched], tr[data-scan-unmatched]");
			if (!tr) return;

			const isNew = tr.hasAttribute("data-scan-unmatched");
			const added = addSupplyLine(
				isNew ? tr.querySelector(".scan-new-pn")?.value : tr.querySelector("td strong")?.textContent,
				isNew ? tr.querySelector(".scan-new-desc")?.value : tr.querySelector("td.text-muted")?.textContent,
				scanLineTotal(
					tr.querySelector(".scan-match-qty, .scan-new-qty")?.value,
					tr.querySelector(".scan-match-price, .scan-new-price")?.value,
				),
			);
			if (!added) return;
			// Строка решена: вторая кнопка гаснет, поэтому «Add All» / «Create &
			// Add All» и счётчик нерешённых строк письма её пропускают.
			const other = tr.querySelector(".add-scanned-matched-btn, .create-scanned-part-btn");
			if (other) {
				other.disabled = true;
				other.classList.add("d-none");
			}
			tr.querySelectorAll("input").forEach((inp) => { inp.disabled = true; });
			btn.innerHTML = `<i class="bi bi-check-lg me-1"></i>In supply`;
			btn.classList.remove("btn-outline-secondary");
			btn.classList.add("btn-success");
			btn.disabled = true;
		});

		// ── Add all matched parts ────────────────────────────────────────
		onDocument("click", function (e) {
			const btn = e.target.closest("#addAllMatchedBtn");
			if (!btn) return;

			const rows = document.querySelectorAll("tr[data-scan-matched]");
			rows.forEach(tr => {
				const addBtn = tr.querySelector(".add-scanned-matched-btn");
				if (addBtn && !addBtn.disabled) addBtn.click();
			});
			btn.innerHTML = `<i class="bi bi-check-lg me-1"></i>All Added`;
			btn.classList.remove("btn-primary");
			btn.classList.add("btn-success");
			btn.disabled = true;
		});

		// ── Create & Add: новый парт из несматченной строки (AI Order Reader /
		// заказ из почты) через полную модалку парта #createPartModal — ту же,
		// что Add Part на странице Parts (режим заказа: partModalApi.openForOrder,
		// блок «Edit Part Modal Logic» ниже). Парт создаётся через
		// /parts/api/create, затем строка помечается Created и уходит в заказ.
		function markUnmatchedRowCreated(tr) {
			const createBtn = tr.querySelector(".create-scanned-part-btn");
			if (createBtn) {
				createBtn.innerHTML = `<i class="bi bi-check-lg me-1"></i>Created`;
				createBtn.classList.remove("btn-outline-primary");
				createBtn.classList.add("btn-success");
				createBtn.disabled = true;
			}
			tr.querySelector(".scan-to-supply-btn")?.remove();
			tr.querySelectorAll("input").forEach(inp => inp.disabled = true);
		}

		onDocument("click", function (e) {
			const btn = e.target.closest(".create-scanned-part-btn");
			if (!btn) return;
			if (!partModalApi) return;

			const tr = btn.closest("tr[data-scan-unmatched]");
			if (!tr) return;

			const pn = (tr.querySelector(".scan-new-pn")?.value || "").trim();
			const desc = (tr.querySelector(".scan-new-desc")?.value || "").trim();
			const qty = parseInt(tr.querySelector(".scan-new-qty")?.value || "1", 10);
			const price = parseFloat(tr.querySelector(".scan-new-price")?.value || "0");

			partModalApi.openForOrder({
				part_number: pn,
				description: desc,
				average_cost: price,
				vendor_id: vendorSelect.value || "",
				onCreated(partId, formData, extra) {
					markUnmatchedRowCreated(tr);

					// В заказ — с тем, что реально сохранили в форме.
					addOrIncrementItem({
						id: partId,
						part_number: formData.part_number,
						description: formData.description,
						average_cost: formData.average_cost,
						in_stock: formData.do_not_track_inventory ? 0 : formData.in_stock,
						core_has_charge: formData.core_has_charge,
						core_cost: formData.core_cost,
						unit_short: (extra && extra.unit_short) || "",
					});
					const row = itemsBody.querySelector(`tr[data-part-id="${partId}"]`);
					if (row) {
						const qtyInput = row.querySelector(".qty-input");
						if (qtyInput && qty > 1) qtyInput.value = String(qty);
						const priceInput = row.querySelector(".price-input");
						if (priceInput) priceInput.value = Number(price).toFixed(2);
					}
					calculateOrderTotal();
				},
			});
		});

		// ── Create & Add All: строки по очереди через ту же модалку ──────
		// Следующая строка открывается через ~200 мс после закрытия модалки
		// (парт создан или нажали Cancel — очередь идёт дальше, как раньше).
		let orderPartQueue = [];
		let orderPartQueueBtn = null;

		function finishOrderPartQueue() {
			const btn = orderPartQueueBtn;
			orderPartQueueBtn = null;
			if (!btn) return;
			const stillPending = Array.from(document.querySelectorAll("tr[data-scan-unmatched] .create-scanned-part-btn"))
				.some(b => !b.disabled);
			if (stillPending) {
				// Часть строк отменили — кнопку возвращаем, можно повторить.
				btn.disabled = false;
				btn.innerHTML = `<i class="bi bi-plus-lg me-1"></i>Create & Add All`;
				return;
			}
			btn.innerHTML = `<i class="bi bi-check-lg me-1"></i>All Created`;
			btn.classList.remove("btn-outline-primary");
			btn.classList.add("btn-success");
		}

		function openNextQueuedPart() {
			if (orderPartQueue.length === 0) {
				finishOrderPartQueue();
				return;
			}
			const nextBtn = orderPartQueue.shift();
			nextBtn.click();
		}

		// Продолжение очереди — по закрытию полной модалки парта. Элемент
		// берём по id: const createPartModal объявлена ниже (TDZ на init).
		document.getElementById("createPartModal")?.addEventListener("hidden.bs.modal", function () {
			if (orderPartQueueBtn) {
				setTimeout(openNextQueuedPart, 200);
			}
		}, { signal: initSignal });

		onDocument("click", function (e) {
			const btn = e.target.closest("#createAllUnmatchedBtn");
			if (!btn) return;

			const rows = document.querySelectorAll("tr[data-scan-unmatched]");
			const pending = [];
			rows.forEach(tr => {
				const createBtn = tr.querySelector(".create-scanned-part-btn");
				if (createBtn && !createBtn.disabled) pending.push(createBtn);
			});

			if (pending.length === 0) return;

			btn.disabled = true;
			btn.innerHTML = `<span class="spinner-border spinner-border-sm me-1"></span>Creating ${pending.length}...`;
			orderPartQueueBtn = btn;
			orderPartQueue = pending.slice(1);
			pending[0].click();
		});

		partsOrderPaymentModalEl?.addEventListener("shown.bs.modal", function () {
			if (!(orderModal && orderModal.classList.contains("show"))) return;

			const backdrops = document.querySelectorAll(".modal-backdrop.show");
			if (backdrops.length > 0) {
				const topBackdrop = backdrops[backdrops.length - 1];
				topBackdrop.style.zIndex = "1080";
			}
			if (partsOrderPaymentModalEl) {
				partsOrderPaymentModalEl.style.zIndex = "1090";
			}
		});

		partsOrderPaymentModalEl?.addEventListener("hidden.bs.modal", function () {
			if (partsOrderPaymentModalEl) {
				partsOrderPaymentModalEl.style.zIndex = "";
			}
			if (orderModal && orderModal.classList.contains("show")) {
				document.body.classList.add("modal-open");
			}
		});

		const partHistoryModal = document.getElementById("partHistoryModal");
		const partHistoryMeta = document.getElementById("partHistoryMeta");
		const partHistoryOrdersBody = document.getElementById("partHistoryOrdersBody");
		const partHistoryWorkOrdersBody = document.getElementById("partHistoryWorkOrdersBody");
		const partHistoryDateFrom = document.getElementById("partHistoryDateFrom");
		const partHistoryDateTo = document.getElementById("partHistoryDateTo");
		const partHistoryDatePreset = document.getElementById("partHistoryDatePreset");
		const partHistoryFilterRow = document.getElementById("partHistoryFilterRow");

		// Cache raw history data for client-side date filtering
		let _historyOrders = [];
		let _historyWorkOrders = [];
		let _historyPart = {};
		let _historyPartId = "";
		let _ordersCurrentPage = 1;
		let _woCurrentPage = 1;

		function money(n) {
			const x = Number(n || 0);
			return Number.isFinite(x) ? x.toFixed(2) : "0.00";
		}

		function _getHistoryDateVal(el) {
			if (!el) return "";
			if (el._flatpickr) {
				var d = el._flatpickr.selectedDates;
				return d && d.length ? el._flatpickr.formatDate(d[0], "Y-m-d") : "";
			}
			return el.value || "";
		}

		function _renderHistoryTables(orders, workOrders, ordersPg, woPg) {
			partHistoryMeta.textContent = `${_historyPart.part_number || ""}${_historyPart.description ? ` — ${_historyPart.description}` : ""} | Orders: ${(ordersPg && ordersPg.total) || orders.length}, Work Orders: ${(woPg && woPg.total) || workOrders.length}`;

			if (orders.length === 0) {
				partHistoryOrdersBody.innerHTML = `<tr><td colspan="7" class="text-muted">No orders found for this part.</td></tr>`;
			} else {
				partHistoryOrdersBody.innerHTML = orders.map(function (row) {
					var orderNum = row.order_number || (row.order_id ? "#" + row.order_id.slice(-6) : "-");
					return '<tr>' +
						'<td><span class="badge bg-secondary">' + orderNum + '</span></td>' +
						'<td>' + escapeHtml(row.status || "-") + '</td>' +
						'<td>' + escapeHtml(row.vendor || "-") + '</td>' +
						'<td class="text-end">' + Number(row.quantity || 0) + '</td>' +
						'<td class="text-end">$' + money(row.price) + '</td>' +
						'<td class="small">' + escapeHtml(formatDateTime(row.created_at)) + '</td>' +
						'<td class="small">' + escapeHtml(formatDateTime(row.received_at)) + '</td>' +
						'</tr>';
				}).join("");
			}

			// Orders pagination
			var ordersPagEl = document.getElementById("partHistoryOrdersPagination");
			if (ordersPagEl && ordersPg) {
				if (ordersPg.pages > 1) {
					var prevDisabled = !ordersPg.has_prev ? " disabled" : "";
					var nextDisabled = !ordersPg.has_next ? " disabled" : "";
					ordersPagEl.innerHTML =
						'<div class="wo-pagination-row mt-2">' +
						'<div class="small text-muted wo-pagination-meta">Page ' + ordersPg.page + ' of ' + ordersPg.pages + ' &middot; ' + ordersPg.total + ' total</div>' +
						'<div class="wo-pagination-actions"><div class="btn-group btn-group-sm" role="group" aria-label="Orders pagination">' +
						'<button type="button" class="btn btn-outline-secondary js-history-orders-page' + prevDisabled + '" data-page="' + ordersPg.prev_page + '"' + (prevDisabled ? ' tabindex="-1"' : '') + '>Prev</button>' +
						'<button type="button" class="btn btn-outline-secondary js-history-orders-page' + nextDisabled + '" data-page="' + ordersPg.next_page + '"' + (nextDisabled ? ' tabindex="-1"' : '') + '>Next</button>' +
						'</div></div></div>';
				} else if (ordersPg.total) {
					ordersPagEl.innerHTML = '<div class="mt-2"><div class="small text-muted">' + ordersPg.total + ' total</div></div>';
				} else {
					ordersPagEl.innerHTML = '';
				}
			}

			if (workOrders.length === 0) {
				partHistoryWorkOrdersBody.innerHTML = `<tr><td colspan="7" class="text-muted">No work orders found for this part.</td></tr>`;
			} else {
				partHistoryWorkOrdersBody.innerHTML = workOrders.map(function (row) {
					var woNum = row.wo_number || (row.work_order_id ? "#" + row.work_order_id.slice(-6) : "-");
					return '<tr style="cursor: pointer;" class="workOrderHistoryRow" data-wo-id="' + row.work_order_id + '">' +
						'<td><span class="badge bg-secondary">' + woNum + '</span></td>' +
						'<td>' + escapeHtml(row.status || "-") + '</td>' +
						'<td>' + escapeHtml(row.customer || "-") + '</td>' +
						'<td>' + escapeHtml(row.unit || "-") + '</td>' +
						'<td class="text-end">' + Number(row.used_qty || 0) + '</td>' +
						'<td class="text-end">$' + money(row.grand_total) + '</td>' +
						'<td class="small">' + escapeHtml(formatDateTime(row.created_at)) + '</td>' +
						'</tr>';
				}).join("");
			}

			// Work orders pagination
			var woPagEl = document.getElementById("partHistoryWoPagination");
			if (woPagEl && woPg) {
				if (woPg.pages > 1) {
					var wPrevDisabled = !woPg.has_prev ? " disabled" : "";
					var wNextDisabled = !woPg.has_next ? " disabled" : "";
					woPagEl.innerHTML =
						'<div class="wo-pagination-row mt-2">' +
						'<div class="small text-muted wo-pagination-meta">Page ' + woPg.page + ' of ' + woPg.pages + ' &middot; ' + woPg.total + ' total</div>' +
						'<div class="wo-pagination-actions"><div class="btn-group btn-group-sm" role="group" aria-label="Work orders pagination">' +
						'<button type="button" class="btn btn-outline-secondary js-history-wo-page' + wPrevDisabled + '" data-page="' + woPg.prev_page + '"' + (wPrevDisabled ? ' tabindex="-1"' : '') + '>Prev</button>' +
						'<button type="button" class="btn btn-outline-secondary js-history-wo-page' + wNextDisabled + '" data-page="' + woPg.next_page + '"' + (wNextDisabled ? ' tabindex="-1"' : '') + '>Next</button>' +
						'</div></div></div>';
				} else if (woPg.total) {
					woPagEl.innerHTML = '<div class="mt-2"><div class="small text-muted">' + woPg.total + ' total</div></div>';
				} else {
					woPagEl.innerHTML = '';
				}
			}

			if (window.TableSort) {
				var oTbl = partHistoryOrdersBody && partHistoryOrdersBody.closest("table");
				var wTbl = partHistoryWorkOrdersBody && partHistoryWorkOrdersBody.closest("table");
				if (oTbl) window.TableSort.refresh(oTbl);
				if (wTbl) window.TableSort.refresh(wTbl);
			}
		}

		async function loadPartHistory(partId, ordersPage, woPage) {
			if (!partHistoryMeta || !partHistoryOrdersBody || !partHistoryWorkOrdersBody) return;

			if (partId) _historyPartId = partId;
			if (typeof ordersPage === "number" && ordersPage >= 1) _ordersCurrentPage = ordersPage;
			if (typeof woPage === "number" && woPage >= 1) _woCurrentPage = woPage;

			partHistoryMeta.textContent = "Loading...";
			partHistoryOrdersBody.innerHTML = `<tr><td colspan="7" class="text-muted">Loading...</td></tr>`;
			partHistoryWorkOrdersBody.innerHTML = `<tr><td colspan="7" class="text-muted">Loading...</td></tr>`;

			try {
				var apiParams = new URLSearchParams();
				apiParams.set("orders_page", String(_ordersCurrentPage));
				apiParams.set("wo_page", String(_woCurrentPage));

				var dateFrom = _getHistoryDateVal(partHistoryDateFrom);
				var dateTo = _getHistoryDateVal(partHistoryDateTo);
				var datePreset = partHistoryDatePreset ? partHistoryDatePreset.value : "";
				if (datePreset) apiParams.set("date_preset", datePreset);
				if (dateFrom) apiParams.set("date_from", dateFrom);
				if (dateTo) apiParams.set("date_to", dateTo);

				const res = await fetch(`/parts/api/${encodeURIComponent(_historyPartId)}/history?${apiParams.toString()}`, {
					method: "GET",
					headers: { "Accept": "application/json" }
				});
				const data = await res.json();

				if (!res.ok || !data.ok) {
					partHistoryMeta.textContent = data?.error || "Failed to load part history";
					partHistoryOrdersBody.innerHTML = `<tr><td colspan="7" class="text-center text-muted small py-3">No orders for this part yet.</td></tr>`;
					partHistoryWorkOrdersBody.innerHTML = `<tr><td colspan="7" class="text-center text-muted small py-3">No work orders with this part yet.</td></tr>`;
					return;
				}

				_historyPart = data.part || {};
				_historyOrders = Array.isArray(data.orders) ? data.orders : [];
				_historyWorkOrders = Array.isArray(data.work_orders) ? data.work_orders : [];

				_renderHistoryTables(_historyOrders, _historyWorkOrders, data.orders_pagination || {}, data.wo_pagination || {});
			} catch (err) {
				partHistoryMeta.textContent = "Network error while loading history";
				partHistoryOrdersBody.innerHTML = `<tr><td colspan="7" class="text-center text-muted small py-3">No orders for this part yet.</td></tr>`;
				partHistoryWorkOrdersBody.innerHTML = `<tr><td colspan="7" class="text-center text-muted small py-3">No work orders with this part yet.</td></tr>`;
			}
		}

		onDocument("click", function (e) {
			if (!isPartsPageAlive()) return;
			const btn = e.target.closest(".partHistoryBtn");
			if (!btn) return;
			const partId = btn.getAttribute("data-part-id");
			if (!partId) return;
			loadPartHistory(partId);
		});

		// ---------------------------------------------------------------
		// Cross references modal (взаимозаменяемые парты)
		// ---------------------------------------------------------------
		const partCrossRefsModal = document.getElementById("partCrossRefsModal");
		let _crossRefPartId = null;

		onDocument("click", function (e) {
			if (!isPartsPageAlive()) return;
			const btn = e.target.closest(".partCrossRefsBtn");
			if (!btn) return;
			const partId = btn.getAttribute("data-part-id");
			if (!partId) return;
			_crossRefPartId = partId;
			const titleEl = document.getElementById("crossRefsPartNumber");
			if (titleEl) titleEl.textContent = btn.getAttribute("data-part-number") || "";
			if (crossRefsBody) crossRefsBody.innerHTML = '<tr><td colspan="5" class="text-center text-muted small py-3">Loading...</td></tr>';
			_reloadCrossRefs();
		});

		partCrossRefsModal?.addEventListener("hidden.bs.modal", function () {
			_crossRefPartId = null;
			_renderCrossRefs([]);
			_hideCrossRefDropdown();
			if (crossRefSearch) crossRefSearch.value = "";
			// Модалка могла открываться поверх Edit part: Bootstrap снимает
			// modal-open с body — возвращаем, пока нижняя модалка открыта.
			if (document.querySelector(".modal.show")) {
				document.body.classList.add("modal-open");
			}
		});

		const crossRefsBody = document.getElementById("partCrossRefsBody");
		const crossRefSearch = document.getElementById("crossRefSearch");
		const crossRefDropdown = document.getElementById("crossRefDropdown");
		let _crossRefs = [];
		let _crossRefAbort = null;

		function _renderCrossRefs(list) {
			_crossRefs = Array.isArray(list) ? list : [];
			if (!crossRefsBody) return;
			if (!_crossRefs.length) {
				crossRefsBody.innerHTML = '<tr><td colspan="5" class="text-center text-muted small py-3">No cross references yet.</td></tr>';
				return;
			}
			crossRefsBody.innerHTML = _crossRefs.map(function (x) {
				const stock = x.do_not_track_inventory ? "Not tracked" : String(x.in_stock != null ? x.in_stock : 0);
				const partUrl = "/parts/?tab=parts&q=" + encodeURIComponent(x.part_number || "");
				return '<tr>' +
					'<td class="fw-semibold"><a href="' + escapeHtml(partUrl) + '" target="_blank" rel="noopener" class="text-decoration-none">' + escapeHtml(x.part_number || "") + '</a></td>' +
					'<td class="text-muted">' + (escapeHtml(x.description || "") || "-") + '</td>' +
					'<td class="text-end">' + escapeHtml(stock) + '</td>' +
					// Без parts.view_costs сервер не отдаёт average_cost — колонки нет.
					(x.average_cost !== undefined ? '<td class="text-end">' + Number(x.average_cost || 0).toFixed(2) + '</td>' : '') +
					'<td class="text-end"><button type="button" class="btn btn-sm btn-outline-danger cross-ref-remove-btn" data-cross-ref-id="' + escapeHtml(x.id || "") + '">Remove</button></td>' +
					'</tr>';
			}).join("");
		}

		function _hideCrossRefDropdown() {
			if (crossRefDropdown) {
				crossRefDropdown.style.display = "none";
				crossRefDropdown.innerHTML = "";
			}
		}

		async function _reloadCrossRefs() {
			if (!_crossRefPartId) return;
			try {
				const res = await fetch(`/parts/api/${encodeURIComponent(_crossRefPartId)}/cross-refs`, {
					headers: { "Accept": "application/json" }
				});
				const data = await res.json();
				if (res.ok && data.ok) {
					_renderCrossRefs(data.items);
				} else {
					_renderCrossRefs([]);
					appAlert((data && data.error) || "Failed to load cross references", "error");
				}
			} catch (err) {
				_renderCrossRefs([]);
				appAlert("Network error while loading cross references", "error");
			}
		}

		async function _addCrossRef(otherId) {
			_hideCrossRefDropdown();
			if (crossRefSearch) crossRefSearch.value = "";
			try {
				const res = await fetch(`/parts/api/${encodeURIComponent(_crossRefPartId)}/cross-refs/add`, {
					method: "POST",
					headers: { "Content-Type": "application/json", "Accept": "application/json" },
					body: JSON.stringify({ other_part_id: otherId }),
				});
				const data = await res.json();
				if (!res.ok || !data.ok) {
					appAlert((data && data.error) || "Failed to add cross reference", "error");
					return;
				}
				_renderCrossRefs(data.items);
			} catch (err) {
				appAlert("Network error while adding cross reference", "error");
			}
		}

		crossRefSearch?.addEventListener("input", async function () {
			const q = (crossRefSearch.value || "").trim();
			if (q.length < 2) { _hideCrossRefDropdown(); return; }

			try {
				if (_crossRefAbort) _crossRefAbort.abort();
				_crossRefAbort = new AbortController();
				const res = await fetch(`/parts/api/search?q=${encodeURIComponent(q)}&limit=20`, {
					signal: _crossRefAbort.signal,
				});
				const data = await res.json();
				if (!data.ok || !crossRefDropdown) { _hideCrossRefDropdown(); return; }

				const existingIds = new Set(_crossRefs.map(function (x) { return x.id; }));
				const items = (data.items || []).filter(function (it) {
					return it.id !== _crossRefPartId && !existingIds.has(it.id);
				});

				crossRefDropdown.innerHTML = "";
				if (!items.length) {
					crossRefDropdown.innerHTML = '<div class="list-group-item text-muted small">No parts found</div>';
				} else {
					items.forEach(function (it) {
						const btn = document.createElement("button");
						btn.type = "button";
						btn.className = "list-group-item list-group-item-action";
						const inStock = parseInt(it.in_stock || 0, 10);
						btn.innerHTML =
							'<div class="d-flex justify-content-between">' +
							'<span class="fw-semibold">' + escapeHtml(it.part_number || "") + '</span>' +
							'<span class="badge ' + (inStock > 0 ? "bg-success" : "bg-secondary") + '">' + inStock + ' in stock</span>' +
							'</div>' +
							'<div class="text-muted small">' + (escapeHtml(it.description || "") || "-") + '</div>';
						btn.addEventListener("click", function () { _addCrossRef(it.id); });
						crossRefDropdown.appendChild(btn);
					});
				}
				crossRefDropdown.style.display = "block";
			} catch (err) {
				if (err && err.name !== "AbortError") _hideCrossRefDropdown();
			}
		});

		crossRefsBody?.addEventListener("click", async function (e) {
			const btn = e.target.closest(".cross-ref-remove-btn");
			if (!btn) return;
			const refId = btn.getAttribute("data-cross-ref-id");
			if (!refId) return;
			if (!await appConfirm("Remove this part from the cross reference group?")) return;
			try {
				const res = await fetch(`/parts/api/${encodeURIComponent(refId)}/cross-refs/remove`, {
					method: "POST",
					headers: { "Content-Type": "application/json", "Accept": "application/json" },
					body: JSON.stringify({}),
				});
				const data = await res.json();
				if (!res.ok || !data.ok) {
					appAlert((data && data.error) || "Failed to remove cross reference", "error");
					return;
				}
				await _reloadCrossRefs();
			} catch (err) {
				appAlert("Network error while removing cross reference", "error");
			}
		});

		onDocument("click", function (e) {
			if (!isPartsPageAlive() || !crossRefDropdown) return;
			if (!crossRefDropdown.contains(e.target) && e.target !== crossRefSearch) _hideCrossRefDropdown();
		});

		// ---------------------------------------------------------------
		// Stock by location modal (раскладка остатка по локациям + перенос)
		// ---------------------------------------------------------------
		let _locPartId = null;

		function _plmEl(id) { return document.getElementById(id); }

		function _plmSetLoading(loading) {
			const loadEl = _plmEl("partLocationsLoading");
			const contentEl = _plmEl("partLocationsContent");
			if (loadEl) loadEl.classList.toggle("d-none", !loading);
			if (contentEl) contentEl.classList.toggle("d-none", loading);
		}

		function renderPartLocations(data) {
			const part = data.part || {};
			const rows = Array.isArray(data.rows) ? data.rows : [];
			const locations = Array.isArray(data.locations) ? data.locations : [];

			const pn = _plmEl("plmPartNumber");
			const total = _plmEl("plmTotal");
			if (pn) pn.textContent = part.part_number || "-";
			if (total) total.textContent = String(part.in_stock != null ? part.in_stock : 0);

			const body = _plmEl("plmRows");
			if (body) {
				if (!rows.length) {
					body.innerHTML = '<tr><td colspan="3" class="text-center text-muted small py-3">No stock at any location yet.</td></tr>';
				} else {
					const canSetQty = partsCanEditStockQty();
					body.innerHTML = rows.map(function (r) {
						const name = escapeHtml(r.location_name || "Unassigned") +
							(r.is_primary ? ' <span class="badge bg-secondary ms-1">primary</span>' : "");
						const locId = escapeHtml(r.location_id || "");
						const setCell = canSetQty
							? '<div class="input-group input-group-sm flex-nowrap justify-content-end">' +
							  '<input type="number" step="1" class="form-control form-control-sm plm-adjust-input" style="max-width:90px;" value="' + Number(r.qty || 0) + '">' +
							  '<button type="button" class="btn btn-outline-primary plm-adjust-btn" data-location-id="' + locId + '">Set</button>' +
							  '</div>'
							: '<span class="text-muted small" title="Only managers can set quantities directly">&mdash;</span>';
						return '<tr>' +
							'<td>' + name + '</td>' +
							'<td class="text-end fw-semibold">' + Number(r.qty || 0) + '</td>' +
							'<td class="text-end">' + setCell + '</td>' +
							'</tr>';
					}).join("");
				}
			}

			const optionsHtml = ['<option value="">Unassigned</option>'].concat(
				locations.map(function (l) {
					return '<option value="' + escapeHtml(l.id) + '">' + escapeHtml(l.path) + '</option>';
				})
			).join("");
			const fromSel = _plmEl("plmFrom");
			const toSel = _plmEl("plmTo");
			if (fromSel) fromSel.innerHTML = optionsHtml;
			if (toSel) toSel.innerHTML = optionsHtml;
			const qtyInput = _plmEl("plmQty");
			if (qtyInput) qtyInput.value = "";
		}

		async function loadPartLocations(partId) {
			_locPartId = partId;
			_plmSetLoading(true);
			try {
				const res = await fetch(`/parts/api/${encodeURIComponent(partId)}/locations`, {
					method: "GET",
					headers: { "Accept": "application/json" }
				});
				const data = await res.json();
				if (!res.ok || !data.ok) {
					appAlert((data && data.error) || "Failed to load locations", "error");
					return;
				}
				renderPartLocations(data);
				_plmSetLoading(false);
			} catch (err) {
				appAlert("Network error while loading locations", "error");
			}
		}

		onDocument("click", function (e) {
			if (!isPartsPageAlive()) return;
			const btn = e.target.closest(".partLocationsBtn");
			if (!btn) return;
			const partId = btn.getAttribute("data-part-id");
			if (!partId) return;
			loadPartLocations(partId);
		});

		onDocument("click", async function (e) {
			if (!isPartsPageAlive()) return;
			const btn = e.target.closest(".plm-adjust-btn");
			if (!btn || !_locPartId) return;
			const row = btn.closest("tr");
			const input = row ? row.querySelector(".plm-adjust-input") : null;
			if (!input || input.value === "") {
				appAlert("Enter quantity first.", "warning");
				return;
			}
			try {
				const res = await fetch(`/parts/api/${encodeURIComponent(_locPartId)}/locations/adjust`, {
					method: "POST",
					headers: { "Content-Type": "application/json", "Accept": "application/json" },
					body: JSON.stringify({
						location_id: btn.getAttribute("data-location-id") || "",
						qty: input.value
					})
				});
				const data = await res.json();
				if (!res.ok || !data.ok) {
					appAlert((data && data.error) || "Failed to update quantity", "error");
					return;
				}
				appAlert("Quantity updated.", "success");
				loadPartLocations(_locPartId);
			} catch (err) {
				appAlert("Network error while updating quantity", "error");
			}
		});

		onDocument("click", async function (e) {
			if (!isPartsPageAlive()) return;
			const btn = e.target.closest("#plmTransferBtn");
			if (!btn || !_locPartId) return;
			const fromSel = _plmEl("plmFrom");
			const toSel = _plmEl("plmTo");
			const qtyInput = _plmEl("plmQty");
			const qty = parseInt((qtyInput && qtyInput.value) || "0", 10);
			if (!qty || qty <= 0) {
				appAlert("Enter transfer quantity.", "warning");
				return;
			}
			if ((fromSel ? fromSel.value : "") === (toSel ? toSel.value : "")) {
				appAlert("Choose two different locations.", "warning");
				return;
			}
			try {
				const res = await fetch(`/parts/api/${encodeURIComponent(_locPartId)}/locations/transfer`, {
					method: "POST",
					headers: { "Content-Type": "application/json", "Accept": "application/json" },
					body: JSON.stringify({
						from_location_id: fromSel ? fromSel.value : "",
						to_location_id: toSel ? toSel.value : "",
						qty: qty
					})
				});
				const data = await res.json();
				if (!res.ok || !data.ok) {
					appAlert((data && data.error) || "Transfer failed", "error");
					return;
				}
				appAlert("Transferred.", "success");
				loadPartLocations(_locPartId);
			} catch (err) {
				appAlert("Network error while transferring", "error");
			}
		});

		onDocument("click", function (e) {
			if (!isPartsPageAlive()) return;
			const woRow = e.target.closest(".workOrderHistoryRow");
			if (!woRow) return;
			const woId = woRow.getAttribute("data-wo-id");
			if (!woId) return;
			window.open(`/work_orders/details?work_order_id=${woId}`, "_blank");
		});

		// Pagination click handlers for history tables
		onDocument("click", function (e) {
			if (!isPartsPageAlive()) return;
			var btn = e.target.closest(".js-history-orders-page");
			if (btn && !btn.classList.contains("disabled")) {
				var page = parseInt(btn.dataset.page, 10);
				if (page >= 1) loadPartHistory(null, page, undefined);
				return;
			}
			var woBtn = e.target.closest(".js-history-wo-page");
			if (woBtn && !woBtn.classList.contains("disabled")) {
				var woPage = parseInt(woBtn.dataset.page, 10);
				if (woPage >= 1) loadPartHistory(null, undefined, woPage);
			}
		});

		partHistoryModal?.addEventListener("hidden.bs.modal", function () {
			if (partHistoryMeta) partHistoryMeta.textContent = "Loading...";
			if (partHistoryOrdersBody) partHistoryOrdersBody.innerHTML = `<tr><td colspan="7" class="text-center text-muted small py-3">No orders for this part yet.</td></tr>`;
			if (partHistoryWorkOrdersBody) partHistoryWorkOrdersBody.innerHTML = `<tr><td colspan="7" class="text-center text-muted small py-3">No work orders with this part yet.</td></tr>`;
			_historyOrders = [];
			_historyWorkOrders = [];
			_historyPart = {};
			_historyPartId = "";
			_ordersCurrentPage = 1;
			_woCurrentPage = 1;
			var ordersPagEl = document.getElementById("partHistoryOrdersPagination");
			var woPagEl = document.getElementById("partHistoryWoPagination");
			if (ordersPagEl) ordersPagEl.innerHTML = '';
			if (woPagEl) woPagEl.innerHTML = '';
			if (partHistoryDateFrom && partHistoryDateFrom._flatpickr) partHistoryDateFrom._flatpickr.clear();
			if (partHistoryDateTo && partHistoryDateTo._flatpickr) partHistoryDateTo._flatpickr.clear();
			if (partHistoryDatePreset) partHistoryDatePreset.value = "all_time";
		});

		partHistoryModal?.addEventListener("shown.bs.modal", function () {
			if (typeof window.initDatePickers === "function") {
				window.initDatePickers(partHistoryModal);
			}
		});

		// Date filter change handlers — re-fetch from server with page reset
		function _onHistoryDateChange() {
			if (_historyPartId) {
				_ordersCurrentPage = 1;
				_woCurrentPage = 1;
				loadPartHistory(null, 1, 1);
			}
		}

		if (partHistoryDatePreset) {
			partHistoryDatePreset.addEventListener("change", function () {
				if (typeof window.applyDatePresetToForm === "function") {
					window.applyDatePresetToForm(partHistoryFilterRow, partHistoryDatePreset.value);
				}
				_onHistoryDateChange();
			});
		}

		if (partHistoryDateFrom) {
			partHistoryDateFrom.addEventListener("change", function () {
				if (partHistoryDatePreset && partHistoryDatePreset.value !== "custom") {
					partHistoryDatePreset.value = "custom";
				}
				_onHistoryDateChange();
			});
		}
		if (partHistoryDateTo) {
			partHistoryDateTo.addEventListener("change", function () {
				if (partHistoryDatePreset && partHistoryDatePreset.value !== "custom") {
					partHistoryDatePreset.value = "custom";
				}
				_onHistoryDateChange();
			});
		}

		partHistoryModal?.addEventListener("show.bs.modal", function (e) {
			const trigger = e.relatedTarget;
			const partId = String(trigger?.getAttribute("data-part-id") || "").trim();
			if (!partId) return;
			loadPartHistory(partId);
		});

		orderModal?.addEventListener("show.bs.modal", function (e) {
			if (!isPartsPageAlive()) return;
			const trigger = e.relatedTarget;
			const editBtn = trigger ? trigger.closest(".editOrderBtn") : null;
			if (!editBtn) {
				// Creating new order — hide attachments
				var attGroup = document.getElementById('orderAttachmentsGroup');
				if (attGroup) attGroup.classList.add('d-none');
				ensureTrailingNonInventoryRow(false);
				return;
			}
			const orderId = String(editBtn.getAttribute("data-order-id") || "").trim();
			if (!orderId) return;
			// Всегда грузим заказ с сервера: инлайновый JSON из строки списка
			// устаревает после сохранения и не содержит core-полей — редактирование
			// по нему молча откатывало предыдущие правки и терял core charge.
			loadOrderIntoModal(orderId).catch(function () {
				showError("Network error while loading order");
			});
		});

		// ---- Order List Management (Receive from Status, Delete from Orders tab) ----
		onDocument("click", async function (e) {
			if (!isPartsPageAlive()) return;
			// Receive order by clicking on status button
			const receiveStatusBtn = e.target.closest(".receiveStatusBtn");
			if (receiveStatusBtn) {
				const orderId = receiveStatusBtn.getAttribute("data-order-id");
				if (!orderId) return;

				const vendorBillDefault = String(receiveStatusBtn.getAttribute("data-vendor-bill") || "").trim();
				const details = await askReceiveDetails(orderId, vendorBillDefault);
				if (details === null) return;

				try {
					const data = await receiveOrderWithVendorBill(orderId, details.vendorBill, details.itemLocations, details.itemQuantities);
					appAlert(receiveSuccessMessage(data), 'success');
					finishOrderMutation();
				} catch (err) {
					appAlert(err.message || "Network error while receiving order", 'error');
				}
				return;
			}

			// Возврат вендору: диалог с позициями и доступным к возврату количеством
			const returnBtn = e.target.closest(".returnOrderBtn");
			if (returnBtn) {
				const orderId = returnBtn.getAttribute("data-order-id");
				if (!orderId) return;

				let ctx = null;
				try {
					const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/return-context`, {
						headers: { "Accept": "application/json" }
					});
					const data = await res.json();
					if (!res.ok || !data || !data.ok) {
						appAlert((data && data.error) || "Failed to load return details", "error");
						return;
					}
					ctx = data;
				} catch (err) {
					appAlert("Network error while loading return details", "error");
					return;
				}

				const returnableItems = (ctx.items || []).filter(function (it) { return it.returnable > 0; });
				if (!returnableItems.length) {
					appAlert("Nothing left to return on this order.", "info");
					return;
				}

				let html =
					'<div class="text-start" data-flex-table="off">' +
					'<div class="small text-muted mb-2">Order #' + escapeHtml(String(ctx.order_number || "")) +
					' — enter quantities to return:</div>' +
					'<div style="max-height: 260px; overflow-y: auto;">' +
					'<table class="table table-sm align-middle mb-2"><tbody>';
				returnableItems.forEach(function (it) {
					html += '<tr>' +
						'<td class="small"><strong>' + escapeHtml(it.part_number) + '</strong>' +
						'<div class="text-muted">$' + Number(it.price || 0).toFixed(2) +
						' · returnable: ' + Number(it.returnable) + '</div></td>' +
						'<td style="width: 110px;"><input type="number" min="0" max="' + Number(it.returnable) +
						'" step="1" value="0" class="form-control form-control-sm swal-return-qty" data-part-id="' +
						escapeHtml(it.part_id) + '"></td>' +
						'</tr>';
				});
				html += '</tbody></table></div>' +
					'<label class="form-label small mb-1">Notes (optional)</label>' +
					'<input type="text" id="swalReturnNotes" class="form-control form-control-sm" maxlength="500" placeholder="Reason, RMA number...">' +
					'</div>';

				const result = await Swal.fire({
					title: "Return to vendor",
					html: html,
					showCancelButton: true,
					confirmButtonText: "Create return",
					cancelButtonText: "Cancel",
					focusConfirm: false,
					preConfirm: function () {
						const items = [];
						document.querySelectorAll(".swal-return-qty").forEach(function (input) {
							const qty = parseInt(input.value || "0", 10);
							if (qty > 0) items.push({ part_id: input.dataset.partId, quantity: qty });
						});
						if (!items.length) {
							Swal.showValidationMessage("Enter a quantity for at least one item.");
							return false;
						}
						return {
							items: items,
							notes: String((document.getElementById("swalReturnNotes") || {}).value || "").trim()
						};
					},
				});
				if (!result.isConfirmed || !result.value) return;

				try {
					const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}/returns`, {
						method: "POST",
						headers: { "Content-Type": "application/json", "Accept": "application/json" },
						body: JSON.stringify(result.value)
					});
					const data = await res.json();
					if (!res.ok || !data || !data.ok) {
						appAlert((data && data.error) || "Failed to create return", "error");
						return;
					}
					appAlert(`Return R-${data.order_number} created (credit $${Number(data.credit_total || 0).toFixed(2)}).`, "success");
					finishOrderMutation();
				} catch (err) {
					appAlert("Network error while creating return", "error");
				}
				return;
			}

			// Заказ из почты: "Confirm" в колонке статуса открывает модалку ревью
			const confirmBtn = e.target.closest(".confirmOrderBtn");
			if (confirmBtn) {
				const orderId = confirmBtn.getAttribute("data-order-id");
				if (orderId) openOrderEditModal(orderId);
				return;
			}

			// Заказ из почты: отклонить прямо из списка
			const rejectBtn = e.target.closest(".rejectOrderBtn");
			if (rejectBtn) {
				const orderId = rejectBtn.getAttribute("data-order-id");
				if (!orderId) return;
				if (await rejectEmailOrder(orderId)) finishOrderMutation();
				return;
			}

			// Delete order button
			const deleteBtn = e.target.closest(".deleteOrderBtn");
			if (deleteBtn) {
				const orderId = deleteBtn.getAttribute("data-order-id");
				if (!orderId) return;

				const confirmText = deleteBtn.getAttribute("data-is-return")
					? "Delete this return? Returned items will be added back to inventory."
					: "Delete this order? If received, items will be removed from inventory.";
				if (await appConfirm(confirmText)) {
					try {
						const res = await fetch(`/parts/api/orders/${encodeURIComponent(orderId)}`, {
							method: "DELETE"
						});
						const data = await res.json();

						if (data.ok) {
							const warned = await warnNegativeStock(data.negative_stock, "Order deleted.");
							if (!warned) appAlert("Order deleted successfully", 'success');
							finishOrderMutation();
						} else {
							appAlert("Error: " + (data.error || "Failed to delete order"), 'error');
						}
					} catch (err) {
						appAlert("Network error while deleting order", 'error');
					}
				}
				return;
			}
		});
			} catch (err) {
				console.error("Parts order composer init failed:", err);
			}
		}

		// Auto-open order modal if ?open_order=<id> is in URL
		(function checkUrlOpenOrder() {
			var params = new URLSearchParams(window.location.search);
			var openOrderId = (params.get("open_order") || "").trim();
			if (!openOrderId) return;
			// Clean URL without reloading
			params.delete("open_order");
			var cleanUrl = window.location.pathname + (params.toString() ? "?" + params.toString() : "") + window.location.hash;
			window.history.replaceState({}, "", cleanUrl);
			// Create a virtual trigger button that mimics an editOrderBtn
			var modalEl = document.getElementById("orderModal");
			if (!modalEl) return;
			var virtualBtn = document.createElement("button");
			virtualBtn.classList.add("editOrderBtn");
			virtualBtn.setAttribute("data-order-id", openOrderId);
			var ModalClass = (window.bootstrap && window.bootstrap.Modal) ? window.bootstrap.Modal : null;
			if (ModalClass) {
				ModalClass.getOrCreateInstance(modalEl).show(virtualBtn);
			}
		})();

	// ---- Edit Part Modal Logic ----
	const createPartModal = document.getElementById('createPartModal');
	if (createPartModal) {
		const editingPartId = document.getElementById('editingPartId');
		const modalTitle = document.getElementById('createPartModalLabel');
		const partNumberInput = createPartModal.querySelector('input[name="part_number"]');
		const descriptionInput = createPartModal.querySelector('input[name="description"]');
		const referenceInput = createPartModal.querySelector('input[name="reference"]');
		const vendorSelectParts = createPartModal.querySelector('select[name="vendor_id"]');
		const categorySelect = createPartModal.querySelector('select[name="category_id"]');
		const locationSelect = createPartModal.querySelector('select[name="location_id"]');
		const inStockGroup = document.getElementById('inStockGroup');
		const inStockInput = createPartModal.querySelector('input[name="in_stock"]');
		const averageCostInput = createPartModal.querySelector('input[name="average_cost"]');
		const lastPriceInput = createPartModal.querySelector('input[name="last_price"]'); // read-only, не уходит в payload
		const doNotTrackInventoryCheckbox = document.getElementById('doNotTrackInventoryToggle');
		const coreCheckbox = document.getElementById('coreChargeToggle');
		const coreCostInput = createPartModal.querySelector('input[name="core_cost"]');
		const coreCostGroup = document.getElementById('coreCostGroup');
		const miscCheckbox = document.getElementById('miscChargeToggle');
		const miscBodyParts = document.getElementById('miscChargesBody');
		const sellingPriceCheckbox = document.getElementById('sellingPriceToggle');
		const sellingPriceInput = document.getElementById('sellingPriceInput');
		const sellingPriceGroup = document.getElementById('sellingPriceGroup');
		// Единица измерения и минимальный остаток (reorder point).
		const unitSelect = document.getElementById('partUnitSelect');
		const minStockCheckbox = document.getElementById('minStockToggle');
		const minStockInput = document.getElementById('minStockInput');
		const minStockGroup = document.getElementById('minStockGroup');
		const minStockToggleGroup = document.getElementById('minStockToggleGroup');
		const form = createPartModal.querySelector('form[action*="/parts/create"]');
		// Ошибки модалки (валидация, ответ сервера, сеть) — внутри неё
		// (#partModalAlert), а не SweetAlert: в режиме заказа модалка лежит
		// поверх #orderModal (z-index 1080), Swal (1060) оказывался под ней, и
		// клик по «OK» попадал в модалку — Bootstrap её закрывал, форма
		// сбрасывалась, а очередь Create & Add All шла дальше.
		const partModalAlert = document.getElementById('partModalAlert');
		function showPartModalError(message) {
			if (!partModalAlert) {
				appAlert(message, 'error');
				return;
			}
			partModalAlert.textContent = message || 'Error';
			partModalAlert.classList.remove('d-none');
			partModalAlert.scrollIntoView({ block: 'nearest' });
		}
		function clearPartModalError() {
			if (!partModalAlert) return;
			partModalAlert.textContent = '';
			partModalAlert.classList.add('d-none');
		}
		// Режим заказа: модалку открыли из парт-ордера (Create & Add) — вместо
		// POST формы парт создаётся через /parts/api/create и уходит в заказ.
		let orderMode = null;
		function parsePartJsonAttr(raw) {
			if (!raw) return null;
			const decodeHtml = function (s) {
				const el = document.createElement('textarea');
				el.innerHTML = String(s || '');
				return el.value;
			};
			try {
				return JSON.parse(raw);
			} catch (e) {
				try {
					return JSON.parse(decodeHtml(raw));
				} catch (e2) {
					try {
						return JSON.parse(decodeHtml(decodeHtml(raw)));
					} catch (e3) {
						return null;
					}
				}
			}
		}
		function boolFromAttr(v) {
			return String(v || '').trim() === '1' || String(v || '').trim().toLowerCase() === 'true';
		}

		function applyPartToModal(item, partId) {
			if (!item || typeof item !== 'object') return;
			editingPartId.value = partId || '';
			modalTitle.textContent = 'Edit part: ' + (item.part_number || '');
			// Остаток существующего парта правят только с parts.edit_stock_qty;
			// поле остаётся видимым (значение уходит в payload без изменений).
			const stockLocked = !partsCanEditStockQty();
			inStockInput.disabled = stockLocked;
			const lockedHint = document.getElementById('inStockLockedHint');
			if (lockedHint) lockedHint.classList.toggle('d-none', !stockLocked);

			// Кнопка Cross references доступна только при редактировании.
			const crossBtn = document.getElementById('editPartCrossRefsBtn');
			if (crossBtn) {
				crossBtn.classList.toggle('d-none', !partId);
				crossBtn.setAttribute('data-part-id', partId || '');
				crossBtn.setAttribute('data-part-number', item.part_number || '');
			}

			partNumberInput.value = item.part_number || '';
			descriptionInput.value = item.description || '';
			referenceInput.value = item.reference || '';
			vendorSelectParts.value = item.vendor_id || '';
			categorySelect.value = item.category_id || '';
			locationSelect.value = item.location_id || '';
			inStockInput.value = item.in_stock ?? 0;
			averageCostInput.value = item.average_cost ?? 0;
			if (lastPriceInput) {
				const hasLast = item.last_price !== undefined && item.last_price !== null;
				lastPriceInput.value = hasLast ? Number(item.last_price).toFixed(2) : '';
				lastPriceInput.title = hasLast && item.last_price_order_number
					? `From parts order #${item.last_price_order_number}`
					: 'Price on the latest parts order with this part — set automatically';
			}

			if (doNotTrackInventoryCheckbox) {
				doNotTrackInventoryCheckbox.checked = !!item.do_not_track_inventory;
			}
			syncInStockVisibility();

			if (coreCheckbox) coreCheckbox.checked = !!item.core_has_charge;
			if (coreCostInput) coreCostInput.value = item.core_cost ?? 0;
			syncInStockVisibility();

			miscCheckbox.checked = !!item.misc_has_charge;
			if (miscBodyParts) {
				miscBodyParts.innerHTML = '';
				if (item.misc_charges && item.misc_charges.length > 0) {
					item.misc_charges.forEach((charge, idx) => {
						miscBodyParts.appendChild(buildMiscRow(idx, charge.description, charge.price, charge.taxable));
					});
				}
			}

			document.getElementById('miscChargesGroup').style.display = item.misc_has_charge ? '' : 'none';

			if (sellingPriceCheckbox) sellingPriceCheckbox.checked = !!item.has_selling_price;
			if (sellingPriceInput) sellingPriceInput.value = item.selling_price ?? 0;
			syncSellingPriceVisibility();

			if (unitSelect) unitSelect.value = item.unit_of_measure || item.unit || 'each';
			if (minStockCheckbox) minStockCheckbox.checked = !!item.min_stock_enabled;
			if (minStockInput) minStockInput.value = item.min_stock_enabled ? String(item.min_stock ?? 0) : '';
			syncMinStockVisibility();

			// Show attachments block when editing
			var attGroup = document.getElementById('partAttachmentsGroup');
			if (attGroup) {
				if (partId) {
					attGroup.style.display = '';
					var attBlock = attGroup.querySelector('.attachments-block');
					if (attBlock) {
						attBlock.setAttribute('data-entity-id', partId);
						var ctrl = window.AttachmentsGetBlock ? window.AttachmentsGetBlock(attBlock) : null;
						if (ctrl) { ctrl.setEntityId(partId); ctrl.load(); }
						else if (window.AttachmentsInit) window.AttachmentsInit();
					}
				} else {
					attGroup.style.display = 'none';
				}
			}
		}

		async function loadPartIntoEditModal(partId) {
			if (!partId) return;

			const res = await fetch(`/parts/api/${encodeURIComponent(partId)}`, {
				method: 'GET',
				headers: { 'Accept': 'application/json' }
			});
			const data = await res.json();
			if (!res.ok || !data.ok || !data.item) {
				throw new Error((data && (data.error || data.message)) || 'Failed to load part data');
			}

			const item = data.item;
			applyPartToModal(item, partId);
		}

		async function openPartEditModal(partId, inlineData) {
			if (!partId) return;
			if (inlineData && typeof inlineData === 'object') {
				applyPartToModal(inlineData, partId);
			} else {
				await loadPartIntoEditModal(partId);
			}
			const ModalClass = getBootstrapModalClass();
			if (ModalClass) {
				ModalClass.getOrCreateInstance(createPartModal).show();
			}
		}

		function syncSellingPriceVisibility() {
			const show = !!(sellingPriceCheckbox && sellingPriceCheckbox.checked);
			if (sellingPriceGroup) sellingPriceGroup.style.display = show ? '' : 'none';
			if (sellingPriceInput) {
				sellingPriceInput.disabled = !show;
				if (!show) sellingPriceInput.value = '0';
				if (show && String(sellingPriceInput.value || '').trim() === '') sellingPriceInput.value = '0';
			}
		}

		// Минимальный остаток: без учёта склада (do not track) чекбокс скрыт и
		// снят; поле «Minimum stock» видно только при включённом чекбоксе.
		function syncMinStockVisibility() {
			const untracked = !!(doNotTrackInventoryCheckbox && doNotTrackInventoryCheckbox.checked);
			if (minStockToggleGroup) minStockToggleGroup.style.display = untracked ? 'none' : '';
			if (minStockCheckbox) {
				minStockCheckbox.disabled = untracked;
				if (untracked) minStockCheckbox.checked = false;
			}
			const show = !untracked && !!(minStockCheckbox && minStockCheckbox.checked);
			if (minStockGroup) minStockGroup.style.display = show ? '' : 'none';
			if (minStockInput) {
				minStockInput.disabled = !show;
				minStockInput.required = show;
				if (!show) minStockInput.value = '';
			}
		}

		function minStockRequired() {
			return !!(minStockCheckbox && minStockCheckbox.checked && !minStockCheckbox.disabled);
		}

		// Та же проверка, что на сервере: при включённом минимуме — целое >= 0.
		function minStockValidationError() {
			if (!minStockRequired()) return '';
			const raw = String(minStockInput ? minStockInput.value : '').trim();
			if (raw === '') return 'Minimum stock is required when the part requires minimum stock';
			const n = Number(raw);
			if (!Number.isInteger(n) || n < 0) return 'Minimum stock must be a whole number (0 or more)';
			return '';
		}

		const MISC_DESC_REQUIRED = 'Misc charge description is required.';

		// Первая строка misc charge с ценой, но без описания — её поле описания
		// (null — всё в порядке). Строки, где ничего не введено, игнорируются.
		function miscRowMissingDescription() {
			if (!(miscCheckbox && miscCheckbox.checked) || !miscBodyParts) return null;
			for (const tr of miscBodyParts.querySelectorAll('tr')) {
				const descInput = tr.querySelector('.misc-desc');
				const desc = String(descInput ? descInput.value : '').trim();
				const priceRaw = String(tr.querySelector('.misc-price')?.value || '').trim();
				if (!desc && priceRaw !== '') return descInput || tr;
			}
			return null;
		}

		// Та же проверка, что на сервере (parts_create / parts_api_create /
		// parts_api_update): у misc charge с ценой обязательно описание.
		function miscChargeValidationError() {
			return miscRowMissingDescription() ? MISC_DESC_REQUIRED : '';
		}

		function syncInStockVisibility() {
			const hide = !!(doNotTrackInventoryCheckbox && doNotTrackInventoryCheckbox.checked);
			if (inStockGroup) inStockGroup.style.display = hide ? 'none' : '';
			if (inStockInput) {
				inStockInput.disabled = hide;
				if (hide) inStockInput.value = '';
				if (!hide && String(inStockInput.value || '').trim() === '') inStockInput.value = '0';
			}

			if (coreCheckbox) {
				coreCheckbox.disabled = hide;
				if (hide) coreCheckbox.checked = false;
			}
			if (coreCostInput) {
				coreCostInput.disabled = hide || !(coreCheckbox && coreCheckbox.checked);
				if (hide) coreCostInput.value = '0';
			}
			if (coreCostGroup) {
				coreCostGroup.style.display = hide ? 'none' : ((coreCheckbox && coreCheckbox.checked) ? '' : 'none');
			}

			syncMinStockVisibility();
		}

		doNotTrackInventoryCheckbox?.addEventListener('change', syncInStockVisibility);
		coreCheckbox?.addEventListener('change', syncInStockVisibility);
		sellingPriceCheckbox?.addEventListener('change', syncSellingPriceVisibility);
		minStockCheckbox?.addEventListener('change', syncMinStockVisibility);

		createPartModal.addEventListener('show.bs.modal', function(e) {
			const trigger = e.relatedTarget;
			const editBtn = trigger ? trigger.closest('.editPartBtn') : null;
			if (!editBtn) {
				// Creating new part — hide attachments and cross references
				var attGroup = document.getElementById('partAttachmentsGroup');
				if (attGroup) attGroup.style.display = 'none';
				document.getElementById('editPartCrossRefsBtn')?.classList.add('d-none');
				return;
			}
			const partId = String(editBtn.getAttribute('data-part-id') || '').trim();
			if (!partId) return;
			const inlineData = parsePartJsonAttr(editBtn.getAttribute('data-part-json'));
			if (inlineData && typeof inlineData === 'object') {
				applyPartToModal(inlineData, partId);
				return;
			}
			loadPartIntoEditModal(partId).catch(err => {
				console.error('Error loading part:', err);
				showPartModalError('Error loading part data');
			});
		});

		// JSON-payload формы для AJAX-режимов: edit → /parts/api/<id>/update,
		// режим заказа → /parts/api/create. Ключи совпадают с полями формы.
		function collectPartFormData() {
			const formData = {
				part_number: partNumberInput.value.trim(),
				description: descriptionInput.value.trim(),
				reference: referenceInput.value.trim(),
				vendor_id: vendorSelectParts.value,
				category_id: categorySelect.value,
				location_id: locationSelect.value,
				in_stock: parseInt(inStockInput.value || '0'),
				average_cost: parseFloat(averageCostInput.value || '0'),
				do_not_track_inventory: !!(doNotTrackInventoryCheckbox && doNotTrackInventoryCheckbox.checked),
				unit_of_measure: unitSelect ? (unitSelect.value || 'each') : 'each',
				min_stock_enabled: minStockRequired(),
				min_stock: minStockRequired() ? parseInt(minStockInput.value || '0', 10) : 0,
				has_selling_price: !!(sellingPriceCheckbox && sellingPriceCheckbox.checked),
				selling_price: parseFloat(sellingPriceInput?.value || '0'),
				core_has_charge: coreCheckbox.checked,
				core_cost: parseFloat(coreCostInput.value || '0'),
				misc_has_charge: miscCheckbox.checked,
				misc_charges: []
			};

			// Misc charges — ровно как их отправила бы форма: строка уходит, если
			// в ней есть описание ИЛИ цена (описание у строки с ценой проверяет
			// сервер, см. miscChargeValidationError); строки, где ничего не
			// введено, пропускаются.
			if (miscBodyParts) {
				const rows = miscBodyParts.querySelectorAll('tr');
				rows.forEach(tr => {
					const desc = String(tr.querySelector('.misc-desc')?.value || '').trim();
					const priceRaw = String(tr.querySelector('.misc-price')?.value || '').trim();
					const taxableEl = tr.querySelector('.misc-taxable');
					if (!desc && priceRaw === '') return;
					formData.misc_charges.push({
						description: desc,
						price: priceRaw === '' ? 0 : parseFloat(priceRaw),
						taxable: !!(taxableEl && taxableEl.checked),
					});
				});
			}
			return formData;
		}

		// Короткое обозначение выбранной единицы из текста опции селекта
		// («Gallon (gal)» → gal; без скобок short == key, например box).
		function selectedUnitShort() {
			if (!unitSelect) return '';
			const opt = unitSelect.options[unitSelect.selectedIndex];
			if (!opt) return '';
			const m = String(opt.textContent || '').match(/\(([^()]+)\)\s*$/);
			return m ? m[1].trim() : String(opt.value || '').trim();
		}

		// Чистое состояние «Create new part» — то же, что при закрытии модалки.
		function resetToCreateState() {
			clearPartModalError();
			editingPartId.value = '';
			modalTitle.textContent = 'Create new part';
			inStockInput.disabled = false;
			const createLockedHint = document.getElementById('inStockLockedHint');
			if (createLockedHint) createLockedHint.classList.add('d-none');
			document.getElementById('editPartCrossRefsBtn')?.classList.add('d-none');
			if (form) form.reset();
			clearMiscRows();
			syncInStockVisibility();
			syncSellingPriceVisibility();
			if (coreCostGroup) coreCostGroup.style.display = 'none';
			if (document.getElementById('miscChargesGroup')) {
				document.getElementById('miscChargesGroup').style.display = 'none';
			}
			const attGroup = document.getElementById('partAttachmentsGroup');
			if (attGroup) attGroup.style.display = 'none';
		}

		// Режим заказа: та же модалка открывается из парт-ордера (Create & Add
		// у несматченных строк AI Order Reader / заказа из почты) с
		// предзаполнением номера, описания, цены и вендора заказа. Парт
		// создаётся через /parts/api/create, затем вызывается
		// opts.onCreated(partId, formData, { unit_short }).
		function openForOrder(opts) {
			if (!form) return;
			resetToCreateState();
			partNumberInput.value = (opts && opts.part_number) || '';
			descriptionInput.value = (opts && opts.description) || '';
			averageCostInput.value = Number((opts && opts.average_cost) || 0).toFixed(2);
			vendorSelectParts.value = (opts && opts.vendor_id) || '';
			orderMode = opts || {};
			const ModalClass = (window.bootstrap && window.bootstrap.Modal) ? window.bootstrap.Modal : null;
			if (ModalClass) {
				// Уже открыта (двойной клик по Create & Add): форма перезаполнена
				// выше, экземпляр не трогаем — dispose во время анимации показа
				// уронил бы её колбэк.
				if (createPartModal.classList.contains('show')) return;
				// Поверх модалки заказа клик по фону форму не закрывает (иначе
				// случайный клик сбрасывал её, а Create & Add All шёл дальше).
				// Bootstrap читает backdrop только при создании экземпляра, поэтому
				// текущий (обычный, со страницы Parts) сносим и создаём статичный;
				// обработчик hidden ниже возвращает всё как было. Escape — как и
				// раньше (keyboard по умолчанию).
				ModalClass.getInstance(createPartModal)?.dispose();
				new ModalClass(createPartModal, { backdrop: 'static' }).show();
			}
		}
		partModalApi = { openForOrder };

		// Handle form submission: create = обычный POST формы, edit и режим
		// заказа = AJAX.
		if (form) {
			form.addEventListener('submit', async function(e) {
				clearPartModalError();
				// Минимальный остаток и misc charges проверяем до отправки во всех
				// режимах (create — обычный POST формы, edit / заказ — AJAX).
				const minStockError = minStockValidationError();
				if (minStockError) {
					e.preventDefault();
					showPartModalError(minStockError);
					if (minStockInput) minStockInput.focus();
					return false;
				}
				const miscError = miscChargeValidationError();
				if (miscError) {
					e.preventDefault();
					showPartModalError(miscError);
					const missing = miscRowMissingDescription();
					if (missing && typeof missing.focus === 'function') missing.focus();
					return false;
				}

				// Режим заказа: создаём парт через JSON API и отдаём его в заказ.
				if (orderMode) {
					e.preventDefault();
					const mode = orderMode;
					const formData = collectPartFormData();
					const submitBtn = form.querySelector('button[type="submit"]');
					const submitHtml = submitBtn ? submitBtn.innerHTML : '';
					const setBusy = (busy) => {
						if (!submitBtn) return;
						submitBtn.disabled = busy;
						submitBtn.innerHTML = busy
							? '<span class="spinner-border spinner-border-sm me-1"></span>Creating...'
							: submitHtml;
					};
					setBusy(true);
					try {
						const res = await fetch('/parts/api/create', {
							method: 'POST',
							headers: { 'Content-Type': 'application/json' },
							body: JSON.stringify(formData)
						});
						const result = await res.json();
						if (result.ok && result.part_id) {
							const unitShort = selectedUnitShort();
							setBusy(false);
							const ModalClass = (window.bootstrap && window.bootstrap.Modal) ? window.bootstrap.Modal : null;
							if (ModalClass) ModalClass.getOrCreateInstance(createPartModal).hide();
							if (typeof mode.onCreated === 'function') {
								mode.onCreated(result.part_id, formData, { unit_short: unitShort });
							}
						} else {
							// Модалка остаётся открытой, строка заказа не трогается.
							showPartModalError(result.error || 'Failed to create part.');
							setBusy(false);
						}
					} catch (err) {
						console.error('Error creating part:', err);
						showPartModalError('Network error creating part.');
						setBusy(false);
					}
					return false;
				}

				// If we're in edit mode, use AJAX instead of form submission
				if (editingPartId && editingPartId.value) {
					e.preventDefault();

					const partId = editingPartId.value;
					const formData = collectPartFormData();

					// Send AJAX request
					try {
						const res = await fetch(`/parts/api/${encodeURIComponent(partId)}/update`, {
							method: 'POST',
							headers: { 'Content-Type': 'application/json' },
							body: JSON.stringify(formData)
						});
						const result = await res.json();

						if (result.ok) {
							// Close modal and reload page
							const modal = bootstrap.Modal.getInstance(createPartModal);
							if (modal) modal.hide();
							location.reload();
						} else {
							showPartModalError('Update failed: ' + (result.error || 'Unknown error'));
						}
					} catch (err) {
						console.error('Error updating part:', err);
						showPartModalError('Network error while updating part');
					}

					return false;
				}
				// Otherwise, use default form submission for create
			});
		}

		// Reset form when modal is hidden
		createPartModal.addEventListener('hidden.bs.modal', function() {
			resetToCreateState();
			clearPartModalError();
			// Режим заказа: снимаем z-index поверх #orderModal и возвращаем
			// body.modal-open, пока модалка заказа ещё открыта. Очередь
			// Create & Add All продолжает свой обработчик hidden (выше).
			createPartModal.style.zIndex = '';
			if (orderMode) {
				// Экземпляр со static backdrop (см. openForOrder) сносим: следующий
				// Add Part на странице Parts (data-bs-toggle / getOrCreateInstance)
				// создаст обычный. Слушатели shown/hidden висят на элементе, а не
				// на экземпляре — dispose их не трогает.
				const ModalClass = (window.bootstrap && window.bootstrap.Modal) ? window.bootstrap.Modal : null;
				const inst = ModalClass ? ModalClass.getInstance(createPartModal) : null;
				if (inst) inst.dispose();
			}
			orderMode = null;
			const orderModalEl = document.getElementById('orderModal');
			if (orderModalEl && orderModalEl.classList.contains('show')) {
				document.body.classList.add('modal-open');
			}
		});

		// Режим заказа: модалка парта поверх модалки заказа (тот же приём,
		// что у модалок платежа и вендора: backdrop 1075 / modal 1080).
		createPartModal.addEventListener('shown.bs.modal', function () {
			if (!orderMode) return;
			const backdrops = document.querySelectorAll('.modal-backdrop.show');
			if (backdrops.length > 0) {
				backdrops[backdrops.length - 1].style.zIndex = '1075';
			}
			createPartModal.style.zIndex = '1080';
		});

		syncInStockVisibility();
		syncSellingPriceVisibility();
	}
	}

	if (document.readyState === "loading") {
		document.addEventListener("DOMContentLoaded", initPartsPage, { once: true });
	} else {
		initPartsPage();
	}
	// Ре-инициализация после мягкой подмены контента (поиск / сайдбар).
	window.addEventListener("roobico:content-replaced", initPartsPage);
})();

/* ── Cores: возврат ядер вендору (вкладка Cores → журнал Cores Returns) ── */
(function () {
	"use strict";

	var maxQty = 0;
	var coreCost = 0;

	function money(v) {
		return "$" + (Math.round(v * 100) / 100).toFixed(2);
	}

	function getModalEl() {
		return document.getElementById("coreReturnModal");
	}

	function refreshCredit() {
		var qtyInput = document.getElementById("coreReturnQty");
		var credit = document.getElementById("coreReturnCredit");
		var qty = parseInt(qtyInput.value, 10) || 0;
		if (qty > maxQty) { qtyInput.value = maxQty; qty = maxQty; }
		if (qty < 0) { qtyInput.value = 0; qty = 0; }
		credit.textContent = money(qty * coreCost);
	}

	// Ручная правка количества коров на руках (не возврат: кредит не создаётся)
	document.addEventListener("click", function (event) {
		var qtySaveBtn = event.target.closest(".js-core-qty-save");
		if (!qtySaveBtn) return;
		var group = qtySaveBtn.closest(".input-group");
		var input = group ? group.querySelector(".js-core-qty-input") : null;
		if (!input) return;
		var qty = parseInt(input.value, 10);
		if (isNaN(qty) || qty < 0) {
			if (window.appAlert) window.appAlert("Quantity must be zero or a positive number.", "warning");
			return;
		}
		qtySaveBtn.disabled = true;
		fetch("/parts/api/cores/" + encodeURIComponent(qtySaveBtn.dataset.coreId) + "/quantity", {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ quantity: qty }),
		})
			.then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
			.then(function (res) {
				if (!res.ok || !res.body.ok) {
					if (window.appAlert) window.appAlert((res.body && res.body.error) || "Failed to update quantity", "error");
					return;
				}
				input.value = res.body.quantity;
				var row = qtySaveBtn.closest("tr");
				var returnBtn = row ? row.querySelector(".js-core-return-btn") : null;
				if (returnBtn) returnBtn.dataset.maxQty = String(res.body.quantity);
				if (window.appAlert) window.appAlert("Core quantity updated.", "success");
			})
			.catch(function () {
				if (window.appAlert) window.appAlert("Network error while updating core quantity", "error");
			})
			.finally(function () { qtySaveBtn.disabled = false; });
	});

	document.addEventListener("click", function (event) {
		var openBtn = event.target.closest(".js-core-return-btn");
		if (openBtn) {
			var modalEl = getModalEl();
			if (!modalEl) return;
			maxQty = parseInt(openBtn.dataset.maxQty, 10) || 0;
			coreCost = parseFloat(openBtn.dataset.coreCost) || 0;
			document.getElementById("coreReturnCoreId").value = openBtn.dataset.coreId || "";
			document.getElementById("coreReturnMeta").textContent =
				"Part # " + (openBtn.dataset.partNumber || "-") + " · core cost " + money(coreCost);
			document.getElementById("coreReturnMaxHint").textContent = "On hand: " + maxQty;
			var qtyInput = document.getElementById("coreReturnQty");
			qtyInput.value = maxQty > 0 ? 1 : 0;
			qtyInput.max = maxQty;
			document.getElementById("coreReturnNotes").value = "";
			document.getElementById("coreReturnVendor").value = "";
			refreshCredit();
			bootstrap.Modal.getOrCreateInstance(modalEl).show();
			return;
		}

		if (event.target && event.target.id === "coreReturnSubmit") {
			var submitBtn = event.target;
			var coreId = document.getElementById("coreReturnCoreId").value;
			var qty = parseInt(document.getElementById("coreReturnQty").value, 10) || 0;
			if (!coreId || qty <= 0) {
				if (window.appAlert) window.appAlert("Enter a quantity to return.", "warning");
				return;
			}
			submitBtn.disabled = true;
			fetch("/parts/api/cores/" + encodeURIComponent(coreId) + "/return", {
				method: "POST",
				headers: { "Content-Type": "application/json" },
				body: JSON.stringify({
					quantity: qty,
					vendor_id: document.getElementById("coreReturnVendor").value || "",
					notes: document.getElementById("coreReturnNotes").value || "",
				}),
			})
				.then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
				.then(function (res) {
					if (!res.ok || !res.body.ok) {
						if (window.appAlert) window.appAlert(res.body.error || "Failed to record the return.", "error");
						submitBtn.disabled = false;
						return;
					}
					bootstrap.Modal.getOrCreateInstance(getModalEl()).hide();
					// Перезагружаем вкладку Cores: количества изменились.
					window.location.href = "/parts/?tab=cores";
				})
				.catch(function () {
					if (window.appAlert) window.appAlert("Network error. Please try again.", "error");
					submitBtn.disabled = false;
				});
		}
	});

	document.addEventListener("input", function (event) {
		if (event.target && event.target.id === "coreReturnQty") refreshCredit();
	});
})();
