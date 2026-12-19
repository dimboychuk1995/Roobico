// Auto-search over server data without full page reload.
(function () {
	var pageInputNames = [
		"page",
		"per_page",
		"parts_page",
		"parts_per_page",
		"orders_page",
		"orders_per_page",
		"cores_page",
		"cores_per_page",
		"estimates_page",
		"estimates_per_page",
		"payments_page",
		"payments_per_page",
	];
	// Поиск и навигация подменяют одну и ту же область (.app-main-col), поэтому
	// «контентный» запрос в полёте всегда один: новый отменяет предыдущий, а
	// ответ применяется, только пока его запрос остаётся последним. Раньше у
	// поиска и навигации были независимые контроллеры — опоздавший ответ
	// навигации затирал результат поиска, и список переставал совпадать с тем,
	// что набрано в поле.
	var contentRequest = null; // { kind: "search" | "nav", controller, input, signature }

	function beginContentRequest(kind) {
		if (contentRequest) {
			contentRequest.controller.abort();
		}
		contentRequest = { kind: kind, controller: new AbortController() };
		return contentRequest;
	}

	function finishContentRequest(request) {
		if (contentRequest === request) {
			contentRequest = null;
		}
		if (!contentRequest) {
			document.body.classList.remove("is-search-loading");
		}
	}

	// Поле поиска, у которого тикает debounce. Переход по сайдбару его
	// сбрасывает: иначе отложенный поиск старой страницы стартует посреди
	// перехода и отменяет его.
	var debouncingInput = null;

	function cancelPendingSearchDebounce() {
		if (debouncingInput && debouncingInput._inputDebounceTimer) {
			clearTimeout(debouncingInput._inputDebounceTimer);
			debouncingInput._inputDebounceTimer = null;
		}
		debouncingInput = null;
	}

	// Адрес (без #hash), под который показан контент. Обновляется при любом
	// push/replaceState — своём и чужом (calendar.js, parts.js), — поэтому
	// popstate, где сменился только #hash (вкладки, <a href="#">), отличим от
	// настоящего перехода по истории.
	function locationKey() {
		return window.location.pathname + window.location.search;
	}

	var shownLocationKey = locationKey();

	["pushState", "replaceState"].forEach(function (method) {
		var original = window.history && window.history[method];
		if (typeof original !== "function") return;
		window.history[method] = function () {
			var result = original.apply(this, arguments);
			shownLocationKey = locationKey();
			return result;
		};
	});

	// Страницы, которые мягко открыть нельзя (свои скрипты лежат вне
	// .app-main-col — см. data-page-scripts в public_base.html). Запоминаем на
	// сессию вкладки, чтобы следующий клик сразу шёл обычной загрузкой, без
	// холостого fetch.
	var FULL_LOAD_PATHS_KEY = "roobico.fullLoadPaths";

	function normalizePath(path) {
		var value = String(path || "").trim();
		if (!value) return "/";
		if (value.length > 1) {
			value = value.replace(/\/+$/, "");
		}
		return value || "/";
	}

	function readFullLoadPaths() {
		try {
			var parsed = JSON.parse(window.sessionStorage.getItem(FULL_LOAD_PATHS_KEY) || "{}");
			return parsed && typeof parsed === "object" ? parsed : {};
		} catch (e) {
			return {};
		}
	}

	function needsFullLoad(pathname) {
		return readFullLoadPaths()[normalizePath(pathname)] === 1;
	}

	function rememberFullLoadPath(pathname) {
		try {
			var paths = readFullLoadPaths();
			paths[normalizePath(pathname)] = 1;
			window.sessionStorage.setItem(FULL_LOAD_PATHS_KEY, JSON.stringify(paths));
		} catch (e) {
			// Хранилище недоступно — просто будет лишний fetch перед загрузкой.
		}
	}

	// Версия статики (?v=<sha> у public.js), с которой загружена вкладка.
	// После деплоя сервер отдаёт разметку под новые скрипты, а во вкладке,
	// открытой раньше, работают старые: мягкий переход положил бы новую
	// страницу под старый JS (так на дашборде появились заголовки новых
	// колонок при пустых ячейках — строки рисовал прежний dashboard.js).
	// Версия в ответе другая — страницу открываем обычной загрузкой: она
	// подтянет свежие скрипты и стили. Живой поиск так не делает: он не
	// меняет страницу, а перезагрузка посреди набора съела бы буквы.
	function assetVersionOf(root) {
		var script = root.querySelector('script[src*="/js/public.js"]');
		var match = script ? /[?&]v=([^&#]+)/.exec(script.getAttribute("src") || "") : null;
		return match ? match[1] : "";
	}

	var loadedAssetVersion = assetVersionOf(document);

	// Скрипты из этого списка выполняются один раз за сессию страницы.
	// При подмене контента (.app-main-col) они НЕ перевыполняются — иначе
	// их document-level обработчики дублировались бы с каждым поиском.
	// Такие скрипты обязаны ре-инициализироваться по событию
	// "roobico:content-replaced". Остальные скрипты перевыполняются как
	// раньше (legacy-поведение, пока их не адаптировали).
	var RUN_ONCE_SCRIPT_PATHS = {
		"/static/js/parts/parts.js": true,
		"/static/js/customers/customers.js": true,
		"/static/js/vendors/vendors.js": true,
		"/static/js/work_orders/work_orders.js": true,
		"/static/js/reports/reports.js": true,
	};
	var executedExternalScripts = null;

	function scriptSrcBase(src) {
		return String(src || "").split("?")[0];
	}

	function getExecutedScriptSet() {
		if (executedExternalScripts) {
			return executedExternalScripts;
		}
		executedExternalScripts = {};
		var existing = document.querySelectorAll("script[src]");
		for (var i = 0; i < existing.length; i += 1) {
			executedExternalScripts[scriptSrcBase(existing[i].getAttribute("src"))] = true;
		}
		return executedExternalScripts;
	}

	function getFormActionPath(form) {
		var action = form.getAttribute("action") || window.location.pathname;
		return new URL(action, window.location.origin).pathname;
	}

	function getFormTabValue(form) {
		var tabInput = form.querySelector('input[name="tab"]');
		return tabInput ? String(tabInput.value || "") : "";
	}

	// qOverride — посчитать адрес для заданного текста запроса вместо того,
	// что сейчас набрано в поле (нужно для подписи «что показано на странице»).
	function buildSearchUrl(form, input, qOverride) {
		var url = new URL(getFormActionPath(form), window.location.origin);
		var formData = new FormData(form);
		var qValue = String(typeof qOverride === "string" ? qOverride : (input.value || "")).trim();

		for (var i = 0; i < pageInputNames.length; i += 1) {
			formData.delete(pageInputNames[i]);
		}

		if (qValue) {
			formData.set("q", qValue);
		} else {
			formData.delete("q");
		}

		// When the user is searching and hasn't explicitly touched date controls,
		// strip default date params so the backend auto-expands to all_time.
		if (qValue && !form._dateUserTouched) {
			formData.delete("date_preset");
			formData.delete("date_from");
			formData.delete("date_to");
		}

		var params = new URLSearchParams();
		formData.forEach(function (value, key) {
			params.append(key, String(value));
		});
		url.search = params.toString();
		return url;
	}

	function buildFormSignature(form, input, qOverride) {
		var url = buildSearchUrl(form, input, qOverride);
		return url.pathname + "?" + url.searchParams.toString();
	}

	// Find the search input inside `root` whose owning form matches the
	// given action path + tab. Used to pair the live focused input with its
	// counterpart in a freshly fetched document so we can transplant it.
	function findSearchInputInRoot(root, actionPath, tabValue) {
		if (!root) return null;
		var inputs = root.querySelectorAll('form[method="get"] input[name="q"]');
		for (var i = 0; i < inputs.length; i += 1) {
			var candidate = inputs[i];
			var form = candidate.form || candidate.closest("form");
			if (!form) continue;
			if (getFormActionPath(form) !== actionPath) continue;
			if (getFormTabValue(form) !== tabValue) continue;
			return candidate;
		}
		return null;
	}

	// Подменяет .app-main-col контентом из html. Возвращает Promise с исходом:
	//   "applied"   — контент заменён;
	//   "stale"     — пока ждали стили, запрос перестал быть последним;
	//   "full-load" — мягко открыть нельзя, вызывающий делает обычный переход;
	//   "new-version" — сервер обновился после загрузки вкладки (только при
	//                   fullLoadOnNewVersion), вызывающий грузит страницу целиком.
	// options:
	//   fullLoadOnNewVersion — сверять версию статики в ответе с версией
	//                     вкладки (см. assetVersionOf);
	//   searchInput     — поле, из которого шёл поиск: его живой узел
	//                     пересаживается в новый контент (фокус, каретка и
	//                     допечатанный текст остаются). Остальные поля и все
	//                     поля при навигации — как отрисовал сервер;
	//   isCurrent()     — запрос всё ещё последний?
	//   beforeSwap()    — вызывается прямо перед подменой: адрес в history
	//                     обновляют ДО неё, скрипты страницы читают его при init.
	function replaceMainContent(html, options) {
		options = options || {};
		var parser = new DOMParser();
		var doc = parser.parseFromString(html, "text/html");
		var newMainCol = doc.querySelector(".app-main-col");
		var currentMainCol = document.querySelector(".app-main-col");

		if (!newMainCol || !currentMainCol) {
			return Promise.resolve("full-load");
		}
		// У страницы есть свои скрипты вне .app-main-col (блок extra_scripts):
		// подмена их не выполнит, и страница останется без обработчиков —
		// так «молчал» поиск уроков в Education после перехода по сайдбару.
		if (doc.body && doc.body.getAttribute("data-page-scripts") === "1") {
			return Promise.resolve("full-load");
		}
		if (options.fullLoadOnNewVersion) {
			var servedVersion = assetVersionOf(doc);
			if (loadedAssetVersion && servedVersion && servedVersion !== loadedAssetVersion) {
				return Promise.resolve("new-version");
			}
		}

		// Inject any new <link rel="stylesheet"> from the fetched page's <head>
		var cssPromises = [];
		var newLinks = doc.querySelectorAll('head link[rel="stylesheet"]');
		for (var li = 0; li < newLinks.length; li += 1) {
			var href = newLinks[li].getAttribute("href");
			if (!href) continue;
			var hrefBase = href.split("?")[0];
			var exists = false;
			var currentLinks = document.querySelectorAll('head link[rel="stylesheet"]');
			for (var ci = 0; ci < currentLinks.length; ci += 1) {
				var existingHref = (currentLinks[ci].getAttribute("href") || "").split("?")[0];
				if (existingHref === hrefBase) { exists = true; break; }
			}
			if (!exists) {
				var link = document.createElement("link");
				link.rel = "stylesheet";
				link.href = href;
				cssPromises.push(new Promise(function (resolve) {
					link.onload = resolve;
					link.onerror = resolve;
				}));
				document.head.appendChild(link);
			}
		}

		function finishReplace() {
			if (typeof options.isCurrent === "function" && !options.isCurrent()) {
				return "stale";
			}
			if (typeof options.beforeSwap === "function") {
				options.beforeSwap();
			}

			// Снимок уже выполненных скриптов строим ДО вставки нового контента:
			// ленивый getExecutedScriptSet сканирует весь документ, и если первый
			// вызов случится после подмены, свежевставленный (ещё инертный)
			// run-once скрипт попадёт в набор «выполненных» и не запустится
			// никогда — страница останется без обработчиков.
			getExecutedScriptSet();

			// --- Preserve focused search input across the swap ---------------
			// If the user is focused in the <input name="q"> that ran the search,
			// we transplant the exact DOM node into the new tree. To keep native focus + caret,
			// the input must NEVER leave the document during the swap. We
			// park it in a hidden, in-document holder, perform the content
			// swap, then move it into its new place — focus survives because
			// the element is always attached to the live document.
			var liveInput = null;
			var liveInputFocused = false;
			var liveInputActionPath = "";
			var liveInputTabValue = "";
			var holder = null;
			// Capture caret state BEFORE any DOM mutation. Used as a fallback
			// if some inline initializer (Bootstrap, modal, flatpickr…) steals
			// focus during script re-execution.
			var savedSelectionStart = null;
			var savedSelectionEnd = null;
			var savedSelectionDirection = null;
			var candidate = null;
			var searchInput = options.searchInput || null;
			if (searchInput && currentMainCol.contains(searchInput)) {
				if (document.activeElement === searchInput) {
					candidate = searchInput;
					liveInputFocused = true;
				} else if (searchInput._inputDebounceTimer) {
					// Поле уже без фокуса, но в нём допечатан текст, поиск по
					// которому ещё не ушёл (тикает debounce) — тоже переносим,
					// иначе набранное пропадёт вместе со старым полем.
					candidate = searchInput;
				}
			}
			if (candidate) {
				var liveForm = candidate.form || candidate.closest("form");
				if (liveForm) {
					liveInput = candidate;
					liveInputActionPath = getFormActionPath(liveForm);
					liveInputTabValue = getFormTabValue(liveForm);
					try {
						savedSelectionStart = liveInput.selectionStart;
						savedSelectionEnd = liveInput.selectionEnd;
						savedSelectionDirection = liveInput.selectionDirection;
					} catch (e) { /* non-text input */ }
					holder = document.createElement("div");
					holder.setAttribute("aria-hidden", "true");
					holder.style.cssText =
						"position:absolute;left:-9999px;top:-9999px;width:1px;height:1px;overflow:hidden;";
					document.body.appendChild(holder);
					// Moving a focused element between in-document parents
					// preserves focus and selection in all major browsers.
					holder.appendChild(liveInput);
				}
			}

			// --- Preserve scroll position -----------------------------------
			var scrollX = window.scrollX || window.pageXOffset || 0;
			var scrollY = window.scrollY || window.pageYOffset || 0;

			// --- Swap content -----------------------------------------------
			// Use replaceChildren with the imported (detached) nodes so the
			// transplanted live input keeps its identity. innerHTML would
			// re-parse and destroy any preserved nodes.
			var imported = document.importNode(newMainCol, true);
			var importedChildren = [];
			while (imported.firstChild) {
				importedChildren.push(imported.firstChild);
				imported.removeChild(imported.firstChild);
			}
			currentMainCol.replaceChildren.apply(currentMainCol, importedChildren);

			// Now move the live input into its new place inside the freshly
			// attached tree, replacing the server-rendered counterpart.
			if (liveInput) {
				var newCounterpart = findSearchInputInRoot(
					currentMainCol,
					liveInputActionPath,
					liveInputTabValue
				);
				if (newCounterpart && newCounterpart.parentNode) {
					// Mirror server-rendered `value` attribute (defaultValue)
					// without touching the live `value` property — preserves
					// any keystrokes the user typed during the in-flight fetch.
					var serverValueAttr = newCounterpart.getAttribute("value");
					if (serverValueAttr === null) {
						liveInput.removeAttribute("value");
					} else {
						liveInput.setAttribute("value", serverValueAttr);
					}
					newCounterpart.parentNode.replaceChild(liveInput, newCounterpart);
				}
				if (holder && holder.parentNode) {
					holder.parentNode.removeChild(holder);
				}
			}

			// Re-execute inline scripts so per-page initializers run again.
			// Run-once external scripts are skipped: their re-init hooks
			// listen to "roobico:content-replaced" instead.
			var scripts = currentMainCol.querySelectorAll("script");
			var executedSet = getExecutedScriptSet();
			for (var i = 0; i < scripts.length; i += 1) {
				var oldScript = scripts[i];
				var srcAttr = oldScript.getAttribute("src");
				if (srcAttr) {
					var srcBase = scriptSrcBase(srcAttr);
					if (RUN_ONCE_SCRIPT_PATHS[srcBase]) {
						if (executedSet[srcBase]) {
							// Уже выполнялся — оставляем инертный тег как есть.
							continue;
						}
						executedSet[srcBase] = true;
					}
				}
				var newScript = document.createElement("script");
				for (var a = 0; a < oldScript.attributes.length; a += 1) {
					var attr = oldScript.attributes[a];
					newScript.setAttribute(attr.name, attr.value);
				}
				if (srcAttr) {
					// Скрипт, созданный из JS, по умолчанию async — внешние
					// файлы выполнились бы в порядке загрузки, а не разметки.
					newScript.async = false;
				}
				newScript.text = oldScript.text || oldScript.textContent || "";
				oldScript.parentNode.replaceChild(newScript, oldScript);
			}

			if (doc && typeof doc.title === "string" && doc.title) {
				document.title = doc.title;
			}

			// Restore scroll BEFORE notifying so listeners don't see a jump.
			window.scrollTo(scrollX, scrollY);

			window.dispatchEvent(new CustomEvent("roobico:content-replaced"));
			bindAutoSearchForms();

			// --- Robust focus restoration -----------------------------------
			// Some inline page initializers (Bootstrap dropdowns/modals, the
			// flatpickr autoFocus reset, focus()-based widgets) steal focus
			// either synchronously or via microtask / rAF / setTimeout(0).
			// Re-assert focus + caret position multiple times to win every
			// race. Each attempt is a no-op if focus is already on the input.
			if (liveInputFocused && liveInput && liveInput.isConnected) {
				var attemptsLeft = 4;
				var savedValue = liveInput.value;

				function ensureFocus() {
					if (!liveInput.isConnected) return;
					// Фокус уже в поле — каретку не трогаем: между попытками
					// человек успевает напечатать символ, и возврат каретки на
					// сохранённое место вставил бы следующий символ не туда.
					if (document.activeElement === liveInput) return;
					try {
						liveInput.focus({ preventScroll: true });
					} catch (e) { /* no-op */ }
					if (
						savedSelectionStart != null &&
						savedSelectionEnd != null &&
						document.activeElement === liveInput &&
						liveInput.value === savedValue
					) {
						var maxPos = (liveInput.value || "").length;
						var s = Math.min(savedSelectionStart, maxPos);
						var e2 = Math.min(savedSelectionEnd, maxPos);
						try {
							liveInput.setSelectionRange(s, e2, savedSelectionDirection || "none");
						} catch (e) { /* no-op */ }
					}
					attemptsLeft -= 1;
					if (attemptsLeft > 0 && document.activeElement !== liveInput) {
						(window.requestAnimationFrame || setTimeout)(ensureFocus);
					}
				}

				// Sync attempt — beats any same-tick focus stealer that ran
				// before this point.
				ensureFocus();
				// Microtask — beats queueMicrotask focus stealers.
				Promise.resolve().then(ensureFocus);
				// Next animation frame — beats rAF stealers.
				if (typeof window.requestAnimationFrame === "function") {
					window.requestAnimationFrame(ensureFocus);
				}
				// Macrotask — beats setTimeout(0) stealers (e.g. Bootstrap).
				setTimeout(ensureFocus, 0);
			}
			return "applied";
		}

		if (cssPromises.length > 0) {
			return Promise.all(cssPromises).then(finishReplace);
		}
		// Исполнитель Promise выполняется синхронно (как и раньше, без стилей
		// подмена происходит сразу), а исключение превращает в отказ.
		return new Promise(function (resolve) {
			resolve(finishReplace());
		});
	}

	// Страницы пунктов сайдбара — единственные, что рассчитаны на мягкую
	// загрузку: их скрипты умеют переинициализироваться.
	function isSidebarPath(pathname) {
		var wanted = normalizePath(pathname);
		var links = document.querySelectorAll("a.app-sidebar-link[href]");
		for (var i = 0; i < links.length; i += 1) {
			try {
				var linkPath = new URL(links[i].getAttribute("href"), window.location.origin).pathname;
				if (normalizePath(linkPath) === wanted) return true;
			} catch (e) {
				// Кривой href — не наш случай.
			}
		}
		return false;
	}

	function updateSidebarActiveState(pathname) {
		var currentPath = normalizePath(pathname);
		var links = document.querySelectorAll(".app-sidebar-link");
		for (var i = 0; i < links.length; i += 1) {
			var link = links[i];
			var href = link.getAttribute("href") || "";
			if (!href) continue;
			var linkUrl;
			try {
				linkUrl = new URL(href, window.location.origin);
			} catch (e) {
				continue;
			}

			var isActive = normalizePath(linkUrl.pathname) === currentPath;
			link.classList.toggle("active", isActive);
			if (isActive) {
				link.setAttribute("aria-current", "page");
			} else {
				link.removeAttribute("aria-current");
			}
		}
	}

	function shouldHandleSidebarNavigation(anchor, url) {
		if (!anchor || !url) return false;
		if (!anchor.classList.contains("app-sidebar-link")) return false;
		if (anchor.target && anchor.target !== "_self") return false;
		if (anchor.hasAttribute("download")) return false;
		if (url.origin !== window.location.origin) return false;
		if (url.pathname === window.location.pathname && url.search === window.location.search) return false;
		if (needsFullLoad(url.pathname)) return false;
		return true;
	}

	async function runSidebarNavigation(url, shouldPushHistory) {
		// Отложенный поиск старой страницы не должен стартовать посреди перехода.
		cancelPendingSearchDebounce();
		var request = beginContentRequest("nav");

		try {
			document.body.classList.add("is-search-loading");
			var response = await fetch(url.toString(), {
				method: "GET",
				headers: {
					"X-Requested-With": "XMLHttpRequest",
					"Accept": "text/html",
				},
				signal: request.controller.signal,
				credentials: "same-origin",
			});

			if (!response.ok) {
				throw new Error("Navigation request failed");
			}

			var html = await response.text();
			if (contentRequest !== request) {
				return;
			}

			var outcome = await replaceMainContent(html, {
				fullLoadOnNewVersion: true,
				isCurrent: function () {
					return contentRequest === request;
				},
				// Адрес меняем ДО подмены: скрипты страницы и привязка форм поиска
				// читают window.location при инициализации. Раньше они видели адрес
				// ПРЕДЫДУЩЕЙ страницы — её фильтр дат считался выбранным вручную, и
				// поиск на новой странице искал только в текущем месяце.
				beforeSwap: function () {
					if (shouldPushHistory) {
						window.history.pushState({}, "", url.pathname + url.search + url.hash);
					}
				},
			});

			if (outcome === "new-version") {
				// Путь не запоминаем: после загрузки версии совпадут, и страница
				// снова будет открываться мягко. При «Назад» адрес уже нужный.
				if (shouldPushHistory) {
					window.location.assign(url.toString());
				} else {
					window.location.reload();
				}
				return;
			}
			if (outcome === "full-load") {
				rememberFullLoadPath(url.pathname);
				window.location.assign(url.toString());
				return;
			}
			if (outcome !== "applied") {
				return;
			}

			updateSidebarActiveState(url.pathname);
			window.scrollTo({ top: 0, left: 0, behavior: "auto" });
		} catch (error) {
			if (error && error.name === "AbortError") {
				return;
			}
			window.location.assign(url.toString());
		} finally {
			finishContentRequest(request);
		}
	}

	function bindSidebarNavigation() {
		if (document.body.dataset.sidebarNavBound === "1") {
			return;
		}
		document.body.dataset.sidebarNavBound = "1";

		document.addEventListener("click", function (event) {
			var anchor = event.target && event.target.closest ? event.target.closest("a.app-sidebar-link") : null;
			if (!anchor) return;
			if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || event.button !== 0) {
				return;
			}

			var url;
			try {
				url = new URL(anchor.href, window.location.origin);
			} catch (e) {
				return;
			}

			if (!shouldHandleSidebarNavigation(anchor, url)) {
				return;
			}

			event.preventDefault();
			runSidebarNavigation(url, true);
		});

		window.addEventListener("popstate", function () {
			if (!document.querySelector(".app-sidebar-link")) return;

			// Сменился только #hash (вкладка, <a href="#">) — контент тот же.
			// Браузер шлёт popstate и на такую смену; раньше каждый клик по
			// вкладке заново тянул всю страницу, и этот ответ мог прийти позже
			// результата поиска и затереть его.
			var key = locationKey();
			if (key === shownLocationKey) return;
			shownLocationKey = key;

			var url = new URL(window.location.href);
			// «Назад» на страницу вне сайдбара (карточка WO, клиента, настройки):
			// она не рассчитана на мягкую подмену — грузим целиком.
			if (!isSidebarPath(url.pathname) || needsFullLoad(url.pathname)) {
				cancelPendingSearchDebounce();
				window.location.reload();
				return;
			}
			runSidebarNavigation(url, false);
		});

		// Страницу вернули из bfcache: запрос, который был в полёте при уходе,
		// уже не завершится — не даём ему держать состояние «идёт загрузка».
		window.addEventListener("pageshow", function (event) {
			if (!event.persisted) return;
			if (contentRequest) {
				contentRequest.controller.abort();
				contentRequest = null;
			}
			document.body.classList.remove("is-search-loading");
			shownLocationKey = locationKey();
		});
	}

	async function runSearch(form, input) {
		var url = buildSearchUrl(form, input);
		var requestedQuery = String(input.value || "").trim();
		var request = beginContentRequest("search");
		request.input = input;
		request.signature = url.pathname + "?" + url.searchParams.toString();

		// Show a subtle loading hint only if the request is slow (>400ms).
		// This avoids the dim "page refresh" flash on every keystroke.
		var loadingTimer = setTimeout(function () {
			if (contentRequest === request) {
				document.body.classList.add("is-search-loading");
			}
		}, 400);

		try {
			var response = await fetch(url.toString(), {
				method: "GET",
				headers: {
					"X-Requested-With": "XMLHttpRequest",
					"Accept": "text/html",
				},
				signal: request.controller.signal,
				credentials: "same-origin",
			});

			if (!response.ok) {
				throw new Error("Search request failed");
			}

			var html = await response.text();
			if (contentRequest !== request) {
				return;
			}

			var outcome = await replaceMainContent(html, {
				searchInput: input,
				isCurrent: function () {
					return contentRequest === request;
				},
				beforeSwap: function () {
					// Update URL BEFORE replacing content so that any code triggered
					// by the "content-replaced" event (e.g. loadPaymentsData) reads
					// the correct window.location.search with q / date params.
					var hash = window.location.hash || "";
					window.history.replaceState({}, "", url.pathname + url.search + hash);
					// Под какой текст запроса пришёл контент: после подмены поле
					// сверяется с ним (см. setupAutoSearch), а не само с собой.
					input._shownQuery = requestedQuery;
				},
			});

			if (outcome === "full-load") {
				window.location.assign(url.toString());
			}
			// Focus + caret are preserved by replaceMainContent which
			// transplants the live <input> node into the new tree.
		} catch (error) {
			if (error && error.name === "AbortError") {
				return;
			}
			window.location.assign(url.toString());
		} finally {
			clearTimeout(loadingTimer);
			finishContentRequest(request);
		}
	}

	function pad2(value) {
		return String(value).padStart(2, "0");
	}

	function toYmd(date) {
		return date.getFullYear() + "-" + pad2(date.getMonth() + 1) + "-" + pad2(date.getDate());
	}

	function cloneDate(date) {
		return new Date(date.getFullYear(), date.getMonth(), date.getDate());
	}

	function startOfWeekMonday(date) {
		var d = cloneDate(date);
		var day = d.getDay();
		var diff = (day + 6) % 7;
		d.setDate(d.getDate() - diff);
		return d;
	}

	function startOfMonth(date) {
		return new Date(date.getFullYear(), date.getMonth(), 1);
	}

	function startOfQuarter(date) {
		var month = date.getMonth();
		var quarterStartMonth = Math.floor(month / 3) * 3;
		return new Date(date.getFullYear(), quarterStartMonth, 1);
	}

	function startOfYear(date) {
		return new Date(date.getFullYear(), 0, 1);
	}

	function updateDateInputValue(input, ymd) {
		if (!input) return;
		input.value = ymd || "";
		if (input._flatpickr) {
			input._flatpickr.setDate(ymd || null, false, "Y-m-d");
		}
	}

	function applyDatePresetToForm(form, presetValue) {
		if (!form) return;
		var fromInput = form.querySelector('input[name="date_from"]');
		var toInput = form.querySelector('input[name="date_to"]');
		if (!fromInput || !toInput) return;

		var preset = String(presetValue || "").trim().toLowerCase();
		if (!preset || preset === "custom") {
			return;
		}

		if (preset === "all_time") {
			updateDateInputValue(fromInput, "");
			updateDateInputValue(toInput, "");
			return;
		}

		var today = new Date();
		today = new Date(today.getFullYear(), today.getMonth(), today.getDate());
		var fromDate = null;
		var toDate = cloneDate(today);

		if (preset === "today") {
			fromDate = cloneDate(today);
			toDate = cloneDate(today);
		} else if (preset === "yesterday") {
			fromDate = cloneDate(today);
			fromDate.setDate(fromDate.getDate() - 1);
			toDate = cloneDate(fromDate);
		} else if (preset === "this_week") {
			fromDate = startOfWeekMonday(today);
		} else if (preset === "last_week") {
			var thisWeekStart = startOfWeekMonday(today);
			fromDate = cloneDate(thisWeekStart);
			fromDate.setDate(fromDate.getDate() - 7);
			toDate = cloneDate(thisWeekStart);
			toDate.setDate(toDate.getDate() - 1);
		} else if (preset === "this_month") {
			fromDate = startOfMonth(today);
		} else if (preset === "last_month") {
			var thisMonthStart = startOfMonth(today);
			toDate = cloneDate(thisMonthStart);
			toDate.setDate(toDate.getDate() - 1);
			fromDate = startOfMonth(toDate);
		} else if (preset === "this_quarter") {
			fromDate = startOfQuarter(today);
		} else if (preset === "last_quarter") {
			var thisQuarterStart = startOfQuarter(today);
			toDate = cloneDate(thisQuarterStart);
			toDate.setDate(toDate.getDate() - 1);
			fromDate = startOfQuarter(toDate);
		} else if (preset === "this_year") {
			fromDate = startOfYear(today);
		} else if (preset === "last_year") {
			var thisYearStart = startOfYear(today);
			toDate = cloneDate(thisYearStart);
			toDate.setDate(toDate.getDate() - 1);
			fromDate = startOfYear(toDate);
		}

		updateDateInputValue(fromInput, fromDate ? toYmd(fromDate) : "");
		updateDateInputValue(toInput, toDate ? toYmd(toDate) : "");
	}

	function setupAutoSearch(form) {
		if (form.dataset.autoSearchBound === "1") {
			return;
		}
		form.dataset.autoSearchBound = "1";

		var input = form.querySelector('input[name="q"]');
		if (!input) {
			return;
		}

		// Track whether the user explicitly touched date controls during
		// this form session.  If the URL already carries date params the
		// user (or a prior search) set them deliberately – treat as touched.
		var _urlParams = new URLSearchParams(window.location.search);
		form._dateUserTouched = _urlParams.has("date_preset") || _urlParams.has("date_from") || _urlParams.has("date_to");

		// Resolve the live form at fire time. After an AJAX search swap, the
		// `<input>` node is transplanted into a freshly rendered form, so the
		// form node we captured in this closure becomes detached. Always read
		// from `input.form` to operate on the current live form.
		function currentForm() {
			return input.form || input.closest("form") || form;
		}

		var INPUT_DEBOUNCE_MS = 250;

		// Подпись «что сейчас показано» — input.dataset.lastSearchSignature.
		// Она меняется только когда контент реально подменён (см. перепривязку
		// ниже), а не в момент отправки запроса: отменённый или опоздавший
		// запрос не должен считаться выполненным поиском.
		function submitIfChanged(force) {
			var liveForm = currentForm();
			var wanted = buildFormSignature(liveForm, input);
			var inFlight = contentRequest && contentRequest.kind === "search" && contentRequest.input === input
				? contentRequest
				: null;

			if (inFlight && inFlight.signature === wanted) {
				return; // ровно это уже запрошено
			}
			if (!force && wanted === (input.dataset.lastSearchSignature || "")) {
				// Вернулись к тому, что показано — запрос в полёте больше не нужен.
				if (inFlight) {
					inFlight.controller.abort();
				}
				return;
			}
			runSearch(liveForm, input);
		}

		function scheduleSearch() {
			if (input._inputDebounceTimer) {
				clearTimeout(input._inputDebounceTimer);
			}
			debouncingInput = input;
			input._inputDebounceTimer = setTimeout(function () {
				input._inputDebounceTimer = null;
				if (debouncingInput === input) {
					debouncingInput = null;
				}
				// Поле уже не на странице (контент заменили без него) —
				// искать по нему нечего.
				if (!input.isConnected) {
					return;
				}
				submitIfChanged(false);
			}, INPUT_DEBOUNCE_MS);
		}

		// Form-level listeners (submit/change) are bound only to this form
		// node. The form gets replaced on every AJAX swap, so re-bind here
		// each time `setupAutoSearch` is called for a fresh form.
		form.addEventListener("submit", function (event) {
			event.preventDefault();
			if (input._inputDebounceTimer) {
				clearTimeout(input._inputDebounceTimer);
				input._inputDebounceTimer = null;
			}
			// Enter — явная просьба искать: перезапрашиваем, даже если по
			// подписи «уже показано».
			submitIfChanged(true);
		});

		form.addEventListener("change", function (event) {
			var target = event && event.target;
			if (!target || !target.name) {
				return;
			}
			if (target.name === "q") {
				return;
			}
			var liveForm = currentForm();
			if (target.name === "date_preset") {
				liveForm._dateUserTouched = true;
				applyDatePresetToForm(liveForm, target.value);
			}
			if (target.name === "date_from" || target.name === "date_to") {
				liveForm._dateUserTouched = true;
				var presetSelect = liveForm.querySelector('select[name="date_preset"]');
				if (presetSelect && presetSelect.value !== "custom") {
					presetSelect.value = "custom";
				}
			}
			submitIfChanged(false);
		});

		// Input-level listener: bind ONCE per input lifetime. The input node
		// is preserved across AJAX swaps (transplanted into the new form), so
		// we must not attach duplicate listeners.
		if (input.dataset.autoSearchInputBound === "1") {
			// Поле пережило подмену: его пересадили в свежую форму. Подпись
			// «что показано» считаем по тексту, под который пришёл контент, а НЕ
			// по текущему тексту поля — человек мог допечатать, пока ответ был в
			// пути. Раньше подпись бралась из живого значения: допечатанное
			// считалось уже найденным, и поиск по нему молча не уходил («ввожу —
			// ничего не происходит»).
			var shownQuery = typeof input._shownQuery === "string"
				? input._shownQuery
				: String(input.getAttribute("value") || "").trim();
			input._shownQuery = null;
			input.dataset.lastSearchSignature = buildFormSignature(currentForm(), input, shownQuery);
			// Набранное разошлось с показанным, а debounce уже не тикает —
			// доискиваем сами. Повторный запрос уйдёт с текущим текстом, так что
			// после него тексты совпадут: цикла нет.
			if (String(input.value || "").trim() !== shownQuery && !input._inputDebounceTimer) {
				scheduleSearch();
			}
			return;
		}
		input.dataset.autoSearchInputBound = "1";
		input.dataset.lastSearchSignature = buildFormSignature(currentForm(), input);

		input.addEventListener("input", scheduleSearch);
	}

	function bindAutoSearchForms() {
		var forms = document.querySelectorAll('form[method="get"]');
		for (var i = 0; i < forms.length; i += 1) {
			if (forms[i].querySelector('input[name="q"]')) {
				setupAutoSearch(forms[i]);
			}
		}
	}

	function countStepPrecision(step) {
		if (!step || step === "any") return null;
		var raw = String(step);
		if (raw.indexOf(".") === -1) return 0;
		return raw.split(".")[1].length;
	}

	function sanitizeNumericString(raw, allowNegative, allowDecimal) {
		var value = String(raw || "").replace(/,/g, "").trim();
		if (!value) return "";

		var out = "";
		var hasDot = false;
		var hasSign = false;
		for (var i = 0; i < value.length; i += 1) {
			var ch = value.charAt(i);
			if (ch >= "0" && ch <= "9") {
				out += ch;
				continue;
			}
			if (allowDecimal && ch === "." && !hasDot) {
				out += ch;
				hasDot = true;
				continue;
			}
			if (allowNegative && ch === "-" && !hasSign && out.length === 0) {
				out += ch;
				hasSign = true;
			}
		}

		if (out === "-" || out === "." || out === "-.") return "";
		return out;
	}

	function clampAndFormatNumberInput(input) {
		if (!input || input.type !== "number") return;
		if (!input.value) return;

		var parsed = Number(input.value);
		if (!Number.isFinite(parsed)) {
			input.value = "";
			return;
		}

		var minAttr = input.getAttribute("min");
		var maxAttr = input.getAttribute("max");
		var min = minAttr !== null && minAttr !== "" ? Number(minAttr) : null;
		var max = maxAttr !== null && maxAttr !== "" ? Number(maxAttr) : null;
		if (Number.isFinite(min) && parsed < min) parsed = min;
		if (Number.isFinite(max) && parsed > max) parsed = max;

		var precision = countStepPrecision(input.getAttribute("step"));
		if (precision === 0) {
			parsed = Math.round(parsed);
			input.value = String(parsed);
			return;
		}

		if (typeof precision === "number" && precision > 0) {
			var factor = Math.pow(10, precision);
			parsed = Math.round(parsed * factor) / factor;
			input.value = String(parsed);
			return;
		}

		input.value = String(parsed);
	}

	function sanitizeNumericLikeInput(input) {
		if (!input) return;

		if (input.type === "number") {
			var step = input.getAttribute("step");
			var isInteger = step === "1" || step === "1.0" || step === "01";
			var minAttr = input.getAttribute("min");
			var min = minAttr !== null && minAttr !== "" ? Number(minAttr) : null;
			var allowNegative = !Number.isFinite(min) || min < 0;
			var sanitized = sanitizeNumericString(input.value, allowNegative, !isInteger);
			if (sanitized !== input.value) {
				input.value = sanitized;
			}
			return;
		}

		if (input.type === "tel" || /phone/i.test(input.name || "") || /phone/i.test(input.id || "")) {
			var tel = String(input.value || "").replace(/[^0-9+()\-\s]/g, "");
			if (tel !== input.value) input.value = tel;
			return;
		}

		var mode = String(input.getAttribute("inputmode") || "").toLowerCase();
		if (mode === "numeric") {
			var numericOnly = sanitizeNumericString(input.value, false, false);
			if (numericOnly !== input.value) input.value = numericOnly;
			return;
		}

		if (mode === "decimal") {
			var decimalOnly = sanitizeNumericString(input.value, false, true);
			if (decimalOnly !== input.value) input.value = decimalOnly;
		}
	}

	function bindGlobalInputConstraints() {
		if (document.body.dataset.globalInputConstraintsBound === "1") {
			return;
		}
		document.body.dataset.globalInputConstraintsBound = "1";

		document.addEventListener("input", function (event) {
			var target = event && event.target;
			if (!(target instanceof HTMLInputElement)) return;
			sanitizeNumericLikeInput(target);
		});

		document.addEventListener("blur", function (event) {
			var target = event && event.target;
			if (!(target instanceof HTMLInputElement)) return;
			if (target.type === "number") {
				clampAndFormatNumberInput(target);
			}
		}, true);

		document.addEventListener("submit", function (event) {
			var form = event && event.target;
			if (!(form instanceof HTMLFormElement)) return;

			var inputs = form.querySelectorAll("input");
			for (var i = 0; i < inputs.length; i += 1) {
				sanitizeNumericLikeInput(inputs[i]);
				if (inputs[i].type === "number") {
					clampAndFormatNumberInput(inputs[i]);
				}
			}
		}, true);
	}

	function bindDateInputPickerOpen() {
		if (document.body.dataset.datePickerOpenBound === "1") {
			return;
		}
		document.body.dataset.datePickerOpenBound = "1";

		function tryOpenDatePicker(input) {
			if (!(input instanceof HTMLInputElement)) return;
			if (input.type !== "date") return;
			if (input.disabled || input.readOnly) return;

			if (typeof input.showPicker === "function") {
				try {
					input.showPicker();
				} catch (e) {
					// Some browsers block showPicker in specific contexts.
				}
			}
		}

		document.addEventListener("click", function (event) {
			var target = event && event.target;
			if (!(target instanceof HTMLInputElement)) return;
			if (target.type !== "date") return;
			tryOpenDatePicker(target);
		});

		document.addEventListener("keydown", function (event) {
			var target = event && event.target;
			if (!(target instanceof HTMLInputElement)) return;
			if (target.type !== "date") return;

			if (event.key === "Enter" || event.key === " ") {
				event.preventDefault();
				tryOpenDatePicker(target);
			}
		});
	}

	function initDatePickers(root) {
		if (typeof window.flatpickr !== "function") {
			return;
		}

		var scope = (root && root.querySelectorAll) ? root : document;
		var dateInputs = scope.querySelectorAll('input[type="date"]:not([data-no-flatpickr])');

		for (var i = 0; i < dateInputs.length; i += 1) {
			var input = dateInputs[i];
			if (input.dataset.flatpickrBound === "1") {
				continue;
			}

			input.dataset.flatpickrBound = "1";
			input.classList.add("ss-date-input");
			input.type = "text";
			input.setAttribute("autocomplete", "off");

			window.flatpickr(input, {
				dateFormat: "Y-m-d",
				altInput: true,
				altFormat: "m/d/Y",
				allowInput: true,
				clickOpens: true,
				disableMobile: true,
				monthSelectorType: "static",
				altInputClass: "form-control ss-date-input",
				prevArrow: "<span aria-hidden=\"true\">&#x2039;</span>",
				nextArrow: "<span aria-hidden=\"true\">&#x203A;</span>",
			});
		}
	}

	/*
	 * Раскрываемые строки таблиц (общий паттерн, стили — public.css):
	 *   <button class="row-toggle" data-row-toggle="#detailRowId" aria-expanded="false">
	 *   <tr class="table-detail-row d-none" id="detailRowId">
	 * Кнопка [data-row-toggle-all="#table"] раскрывает/сворачивает все строки
	 * внутри таблицы; её подпись — в [data-row-toggle-all-label], тексты — в
	 * data-label-show / data-label-hide.
	 */
	function setRowExpanded(toggle, open) {
		var selector = toggle.getAttribute("data-row-toggle");
		var row = null;
		try {
			row = selector ? document.querySelector(selector) : null;
		} catch (e) {
			row = null;
		}
		if (!row) return;
		row.classList.toggle("d-none", !open);
		toggle.setAttribute("aria-expanded", open ? "true" : "false");
	}

	function syncRowToggleAll(scope) {
		if (!scope || !scope.id) return;
		var toggles = scope.querySelectorAll("[data-row-toggle]");
		var allOpen = toggles.length > 0;
		for (var i = 0; i < toggles.length; i += 1) {
			if (toggles[i].getAttribute("aria-expanded") !== "true") allOpen = false;
		}
		var buttons = document.querySelectorAll("[data-row-toggle-all]");
		for (var j = 0; j < buttons.length; j += 1) {
			var btn = buttons[j];
			if (btn.getAttribute("data-row-toggle-all") !== "#" + scope.id) continue;
			btn.setAttribute("aria-pressed", allOpen ? "true" : "false");
			var label = btn.querySelector("[data-row-toggle-all-label]");
			var text = btn.getAttribute(allOpen ? "data-label-hide" : "data-label-show");
			if (label && text) label.textContent = text;
		}
	}

	function bindRowToggles() {
		document.addEventListener("click", function (event) {
			var target = event && event.target;
			if (!target || typeof target.closest !== "function") return;

			var toggle = target.closest("[data-row-toggle]");
			if (toggle) {
				setRowExpanded(toggle, toggle.getAttribute("aria-expanded") !== "true");
				syncRowToggleAll(toggle.closest("table"));
				return;
			}

			var allBtn = target.closest("[data-row-toggle-all]");
			if (!allBtn) return;
			var scope = null;
			try {
				scope = document.querySelector(allBtn.getAttribute("data-row-toggle-all"));
			} catch (e) {
				scope = null;
			}
			if (!scope) return;
			var open = allBtn.getAttribute("aria-pressed") !== "true";
			var toggles = scope.querySelectorAll("[data-row-toggle]");
			for (var i = 0; i < toggles.length; i += 1) {
				setRowExpanded(toggles[i], open);
			}
			syncRowToggleAll(scope);
		});
	}

	/*
	 * Защита от двойной отправки обычных POST-форм: двойной клик по Save
	 * отправлял форму дважды и создавал две одинаковые записи (сервер тоже
	 * страхуется — utils/duplicates.creation_claim, — но там второй клик
	 * получает сообщение, а здесь он просто не уходит).
	 *
	 * Слушатель висит на window в фазе всплытия, то есть срабатывает после
	 * всех обработчиков формы: если отправку кто-то отменил (AJAX-форма,
	 * appConfirmSubmit до подтверждения, своя валидация), форма не
	 * помечается. Помеченная форма повторно не уходит, пока не истечёт
	 * таймаут (страница могла не смениться — например, ответом был файл)
	 * или страницу не покажут заново («Назад» из bfcache).
	 * Отключить для формы: атрибут data-allow-resubmit.
	 */
	var RESUBMIT_GUARD_MS = 5000;

	function bindDoubleSubmitGuard() {
		window.addEventListener("submit", function (event) {
			var form = event && event.target;
			if (!(form instanceof HTMLFormElement) || event.defaultPrevented) return;
			// getAttribute, а не form.method / form.target: поле с таким name их затеняет.
			if (String(form.getAttribute("method") || "get").toLowerCase() !== "post") return;
			if (form.hasAttribute("data-allow-resubmit") || form.getAttribute("target") === "_blank") return;

			if (form.getAttribute("data-submitting") === "1") {
				event.preventDefault();
				return;
			}
			form.setAttribute("data-submitting", "1");
			window.setTimeout(function () {
				form.removeAttribute("data-submitting");
			}, RESUBMIT_GUARD_MS);
		});

		window.addEventListener("pageshow", function () {
			var pending = document.querySelectorAll('form[data-submitting="1"]');
			for (var i = 0; i < pending.length; i += 1) {
				pending[i].removeAttribute("data-submitting");
			}
		});
	}

	window.initDatePickers = initDatePickers;
	window.applyDatePresetToForm = applyDatePresetToForm;
	window.dispatchEvent(new CustomEvent("roobico:public-ready"));

	document.addEventListener("DOMContentLoaded", function () {
		bindAutoSearchForms();
		bindSidebarNavigation();
		bindGlobalInputConstraints();
		bindDateInputPickerOpen();
		bindRowToggles();
		bindDoubleSubmitGuard();
		initDatePickers(document);
		updateSidebarActiveState(window.location.pathname);
	});

	window.addEventListener("roobico:content-replaced", function () {
		initDatePickers(document);
	});
})();

/**
 * Universal table sorting — server-side + client-side fallback.
 *
 * Server-side mode (paginated tables):
 *   Add class "sortable" to the <table>.
 *   Add data-sort-field="mongo_field" to each sortable <th>.
 *   Clicking a <th> navigates to the current URL with sort_by & sort_dir params.
 *   The active sort column is highlighted from URL params on page load.
 *
 * Client-side mode (non-paginated / JS-rendered tables):
 *   Add class "sortable" to the <table>.
 *   Do NOT add data-sort-field to <th> elements.
 *   Works the same as before — sorts DOM rows in place.
 *
 * Columns with class "no-sort" are excluded in both modes.
 * Override cell sort key with data-sort-value="..." on <td>.
 *
 * Number and date columns keep empty cells ("", "-", "—", "N/A") at the
 * bottom in both directions. After re-rendering rows call
 * TableSort.refresh(table): the column the table is sorted by is applied
 * to the new rows.
 */
(function () {
  "use strict";

  var CURRENCY_RE = /^\s*\$?\s*-?[\d,]+\.?\d*\s*$/;
  var NUMBER_RE   = /^\s*-?[\d,]+\.?\d*\s*$/;
  var DATE_RE     = /^\s*(\d{1,2})[\/\-](\d{1,2})[\/\-](\d{2,4})\s*$/;
  var ISO_DATE_RE = /^\s*(\d{4})[\/\-](\d{1,2})[\/\-](\d{1,2})/;

  function stripCurrency(s) { return s.replace(/[$,\s]/g, ""); }

  function parseNum(s) {
    var v = parseFloat(stripCurrency(s));
    return isNaN(v) ? null : v;
  }

  function parseDate(s) {
    if (!s || !s.trim()) return null;
    var m;
    m = ISO_DATE_RE.exec(s);
    if (m) return new Date(+m[1], +m[2] - 1, +m[3]).getTime();
    m = DATE_RE.exec(s);
    if (m) {
      var yr = +m[3];
      if (yr < 100) yr += 2000;
      return new Date(yr, +m[1] - 1, +m[2]).getTime();
    }
    return null;
  }

  function cellValue(td) {
    if (!td) return "";
    if (td.hasAttribute && td.hasAttribute("data-sort-value")) return td.getAttribute("data-sort-value");
    return (td.textContent || "").trim();
  }

  function getUrlParam(name) {
    var params = new URLSearchParams(window.location.search);
    return params.get(name) || "";
  }

  function hasServerSort(headerRow) {
    var ths = headerRow.cells;
    for (var i = 0; i < ths.length; i++) {
      if (ths[i].hasAttribute("data-sort-field") && !ths[i].classList.contains("no-sort")) {
        return true;
      }
    }
    return false;
  }

  function navigateWithSort(field, dir) {
    var params = new URLSearchParams(window.location.search);
    params.set("sort_by", field);
    params.set("sort_dir", dir);
    params.delete("page");
    var keysToDelete = [];
    params.forEach(function (_, k) {
      if (/_page$/.test(k)) keysToDelete.push(k);
    });
    for (var i = 0; i < keysToDelete.length; i++) {
      params.delete(keysToDelete[i]);
    }
    window.location.search = params.toString();
  }

  function sortTable(table, colIdx, asc) {
    var tbody = table.tBodies[0];
    if (!tbody) return;

    // .table-row-groups: одна запись = один <tbody> (строка записи + её
    // строка-деталь) — сортируются группы целиком, по первой строке группы,
    // иначе деталь оторвалась бы от своей записи.
    var grouped = table.classList.contains("table-row-groups");
    var rows = Array.prototype.slice.call(grouped ? table.tBodies : tbody.rows);
    if (rows.length === 0) return;
    var cellOf = function (unit) {
      var row = grouped ? unit.rows[0] : unit;
      return row ? row.cells[colIdx] : null;
    };

    var type = "text";
    for (var i = 0; i < rows.length && i < 20; i++) {
      var cell = cellOf(rows[i]);
      if (!cell) continue;
      var val = cellValue(cell);
      if (!val || val === "-" || val === "—" || val === "N/A") continue;
      if (CURRENCY_RE.test(val) || NUMBER_RE.test(val)) { type = "number"; break; }
      if (parseDate(val) !== null) { type = "date"; break; }
      break;
    }

    rows.sort(function (a, b) {
      var va = cellValue(cellOf(a));
      var vb = cellValue(cellOf(b));
      var cmp = 0;
      // Строка без значения («—») — внизу при любом направлении: «от
      // большего» не должно начинаться с тех, у кого сравнивать нечего.
      if (type === "number") {
        var na = parseNum(va), nb = parseNum(vb);
        if (na === null || nb === null) return (na === null ? 1 : 0) - (nb === null ? 1 : 0);
        cmp = na - nb;
      } else if (type === "date") {
        var da = parseDate(va), db = parseDate(vb);
        if (da === null || db === null) return (da === null ? 1 : 0) - (db === null ? 1 : 0);
        cmp = da - db;
      } else {
        va = va.toLowerCase();
        vb = vb.toLowerCase();
        cmp = va < vb ? -1 : va > vb ? 1 : 0;
      }
      return asc ? cmp : -cmp;
    });

    for (var j = 0; j < rows.length; j++) {
      if (grouped) table.insertBefore(rows[j], table.tFoot);
      else tbody.appendChild(rows[j]);
    }
  }

  function initTable(table) {
    if (table._tableSortInit) return;
    table._tableSortInit = true;

    var thead = table.tHead;
    if (!thead) return;
    var headerRow = thead.rows[0];
    if (!headerRow) return;

    var ths = headerRow.cells;
    var serverMode = hasServerSort(headerRow);

    var activeSortBy = serverMode ? getUrlParam("sort_by") : "";
    var activeSortDir = serverMode ? getUrlParam("sort_dir") : "";
    var resort = null;   // refresh(): колонка, по которой таблица уже отсортирована

    for (var i = 0; i < ths.length; i++) {
      (function (th, idx) {
        if (th.classList.contains("no-sort")) return;

        var field = th.getAttribute("data-sort-field") || "";

        if (serverMode && !field) return;

        // refresh() зовут после каждой перерисовки строк. Обработчик на
        // заголовке уже стоит: второй в том же клике развернул бы
        // сортировку обратно (asc и сразу desc). Строки пришли заново, в
        // порядке сервера, а стрелка у заголовка осталась — применяем
        // выбранную сортировку к новым строкам (ниже, после цикла).
        if (th._tableSortBound) {
          var boundDir = th.getAttribute("data-sort-dir");
          if (!serverMode && boundDir) resort = { idx: idx, asc: boundDir === "asc" };
          return;
        }
        th._tableSortBound = true;

        th.classList.add("sortable-th");
        th.style.cursor = "pointer";
        th.style.userSelect = "none";
        th.setAttribute("title", "Click to sort");

        var indicator = document.createElement("span");
        indicator.className = "sort-indicator";
        indicator.textContent = "";
        th.appendChild(indicator);

        if (serverMode && field === activeSortBy && activeSortDir) {
          var isAsc = activeSortDir === "asc";
          th.setAttribute("data-sort-dir", activeSortDir);
          th.classList.add(isAsc ? "sort-asc" : "sort-desc");
          indicator.textContent = isAsc ? " ▲" : " ▼";
        }

        th.addEventListener("click", function () {
          var curDir = th.getAttribute("data-sort-dir");
          var asc = curDir !== "asc";

          if (serverMode) {
            navigateWithSort(field, asc ? "asc" : "desc");
            return;
          }

          for (var k = 0; k < ths.length; k++) {
            ths[k].removeAttribute("data-sort-dir");
            ths[k].classList.remove("sort-asc", "sort-desc");
            var ind = ths[k].querySelector(".sort-indicator");
            if (ind) ind.textContent = "";
          }
          th.setAttribute("data-sort-dir", asc ? "asc" : "desc");
          th.classList.add(asc ? "sort-asc" : "sort-desc");
          indicator.textContent = asc ? " ▲" : " ▼";
          sortTable(table, idx, asc);
        });
      })(ths[i], i);
    }

    if (resort) sortTable(table, resort.idx, resort.asc);
  }

  window.TableSort = {
    init: function (tableOrSelector) {
      if (typeof tableOrSelector === "string") {
        var tables = document.querySelectorAll(tableOrSelector);
        for (var i = 0; i < tables.length; i++) initTable(tables[i]);
      } else if (tableOrSelector && tableOrSelector.tagName === "TABLE") {
        initTable(tableOrSelector);
      }
    },
    refresh: function (table) {
      if (table) {
        table._tableSortInit = false;
        initTable(table);
      }
    }
  };

  function autoInit() {
    var tables = document.querySelectorAll("table.sortable");
    for (var i = 0; i < tables.length; i++) initTable(tables[i]);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", autoInit);
  } else {
    autoInit();
  }

  window.addEventListener("roobico:content-replaced", autoInit);

  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(function (mutations) {
      for (var i = 0; i < mutations.length; i++) {
        var added = mutations[i].addedNodes;
        for (var j = 0; j < added.length; j++) {
          var node = added[j];
          if (node.nodeType !== 1) continue;
          if (node.tagName === "TABLE" && node.classList.contains("sortable")) {
            initTable(node);
          }
          var nested = node.querySelectorAll ? node.querySelectorAll("table.sortable") : [];
          for (var k = 0; k < nested.length; k++) initTable(nested[k]);
        }
      }
    }).observe(document.body, { childList: true, subtree: true });
  }
})();

/* ── Contacts form ── */
(function () {
  "use strict";

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (ch) {
      if (ch === "&") return "&amp;";
      if (ch === "<") return "&lt;";
      if (ch === ">") return "&gt;";
      if (ch === '"') return "&quot;";
      return "&#39;";
    });
  }

  function getRoots() {
    return Array.prototype.slice.call(document.querySelectorAll("[data-contacts-form]"));
  }

  function getList(root) {
    return root ? root.querySelector("[data-contacts-list]") : null;
  }

  function getRows(root) {
    var list = getList(root);
    return list ? Array.prototype.slice.call(list.querySelectorAll("[data-contact-row]")) : [];
  }

  function buildRowHtml(contact, index, title) {
    var item = contact || {};
    var rowTitle = title || "Contact";
    return (
      '<div class="border rounded p-3" data-contact-row>' +
      '<div class="d-flex align-items-center justify-content-between mb-3">' +
      '<div class="fw-semibold" data-contact-title>' + escapeHtml(rowTitle) + " " + escapeHtml(String(index + 1)) + "</div>" +
      '<button type="button" class="btn btn-sm btn-outline-danger" data-remove-contact>Remove</button>' +
      '</div>' +
      '<div class="row g-3">' +
      '<div class="col-12 col-md-3">' +
      '<label class="form-label">First Name</label>' +
      '<input type="text" class="form-control" name="contact_first_name" value="' + escapeHtml(item.first_name || "") + '">' +
      '</div>' +
      '<div class="col-12 col-md-3">' +
      '<label class="form-label">Last Name</label>' +
      '<input type="text" class="form-control" name="contact_last_name" value="' + escapeHtml(item.last_name || "") + '">' +
      '</div>' +
      '<div class="col-12 col-md-3">' +
      '<label class="form-label">Phone</label>' +
      '<input type="text" class="form-control" name="contact_phone" value="' + escapeHtml(item.phone || "") + '">' +
      '</div>' +
      '<div class="col-12 col-md-3">' +
      '<label class="form-label">Email</label>' +
      '<input type="email" class="form-control" name="contact_email" value="' + escapeHtml(item.email || "") + '">' +
      '</div>' +
      '<div class="col-12">' +
      '<div class="form-check">' +
      '<input class="form-check-input" type="radio" data-contact-main name="contact_main_index" value="' + escapeHtml(String(index)) + '"' + (item.is_main ? ' checked' : '') + '>' +
      '<label class="form-check-label">Main contact</label>' +
      '</div>' +
      '</div>' +
      '</div>' +
      '</div>'
    );
  }

  function normalizeContacts(rawContacts) {
    var list = Array.isArray(rawContacts) ? rawContacts : [];
    var out = list
      .map(function (item) {
        return {
          first_name: String(item && item.first_name || "").trim(),
          last_name: String(item && item.last_name || "").trim(),
          phone: String(item && item.phone || "").trim(),
          email: String(item && item.email || "").trim(),
          is_main: !!(item && item.is_main),
        };
      })
      .filter(function (item) {
        return !!(item.first_name || item.last_name || item.phone || item.email);
      });

    if (!out.length) {
      return [];
    }

    var mainIndex = out.findIndex(function (item) { return item.is_main; });
    if (mainIndex < 0) {
      mainIndex = 0;
    }
    out.forEach(function (item, index) {
      item.is_main = index === mainIndex;
    });
    return out;
  }

  function reindex(root) {
    var rows = getRows(root);
    var title = (root && root.getAttribute("data-contact-title")) || "Contact";
    rows.forEach(function (row, index) {
      var titleEl = row.querySelector("[data-contact-title]");
      var mainInput = row.querySelector("[data-contact-main]");
      if (titleEl) {
        titleEl.textContent = title + " " + String(index + 1);
      }
      if (mainInput) {
        mainInput.value = String(index);
      }
    });

    if (!rows.length) {
      addContact(root, { is_main: true });
      rows = getRows(root);
    }

    var hasChecked = rows.some(function (row) {
      var mainInput = row.querySelector("[data-contact-main]");
      return !!(mainInput && mainInput.checked);
    });

    if (!hasChecked && rows[0]) {
      var firstMainInput = rows[0].querySelector("[data-contact-main]");
      if (firstMainInput) {
        firstMainInput.checked = true;
      }
    }

    rows.forEach(function (row) {
      var removeBtn = row.querySelector("[data-remove-contact]");
      if (removeBtn) {
        removeBtn.disabled = rows.length <= 1;
      }
    });
  }

  function addContact(root, contact) {
    var list = getList(root);
    if (!list) return;
    var rows = getRows(root);
    list.insertAdjacentHTML("beforeend", buildRowHtml(contact || {}, rows.length, root.getAttribute("data-contact-title") || "Contact"));
    reindex(root);
  }

  function getContacts(root) {
    var rows = getRows(root);
    var out = rows.map(function (row) {
      var mainInput = row.querySelector("[data-contact-main]");
      return {
        first_name: String((row.querySelector('[name="contact_first_name"]') || {}).value || "").trim(),
        last_name: String((row.querySelector('[name="contact_last_name"]') || {}).value || "").trim(),
        phone: String((row.querySelector('[name="contact_phone"]') || {}).value || "").trim(),
        email: String((row.querySelector('[name="contact_email"]') || {}).value || "").trim(),
        is_main: !!(mainInput && mainInput.checked),
      };
    });
    return normalizeContacts(out);
  }

  function setContacts(root, contacts) {
    var list = getList(root);
    if (!list) return;
    var normalized = normalizeContacts(contacts);
    list.innerHTML = "";
    if (!normalized.length) {
      normalized = [{ is_main: true }];
    }
    normalized.forEach(function (contact, index) {
      list.insertAdjacentHTML("beforeend", buildRowHtml(contact, index, root.getAttribute("data-contact-title") || "Contact"));
    });
    reindex(root);
  }

  function initRoot(root) {
    if (!root || root.dataset.contactsInitialized === "1") {
      return;
    }
    root.dataset.contactsInitialized = "1";

    root.addEventListener("click", function (event) {
      var addBtn = event.target.closest("[data-add-contact]");
      if (addBtn) {
        addContact(root, {});
        return;
      }

      var removeBtn = event.target.closest("[data-remove-contact]");
      if (!removeBtn) {
        return;
      }

      var row = removeBtn.closest("[data-contact-row]");
      if (row) {
        row.remove();
        reindex(root);
      }
    });

    root.addEventListener("change", function (event) {
      if (event.target && event.target.matches("[data-contact-main]")) {
        reindex(root);
      }
    });

    reindex(root);
  }

  function initAll() {
    getRoots().forEach(initRoot);
  }

  window.RoobicoContacts = {
    init: initRoot,
    initAll: initAll,
    getContacts: getContacts,
    setContacts: setContacts,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAll);
  } else {
    initAll();
  }

  window.addEventListener("roobico:content-replaced", initAll);
})();

// Фильтр списков по группам клиентов (макрос group_filter_control в
// components/ui.html). Галочки и режим внутри выпадающего меню ничего не
// отправляют сами — запрос уходит по Apply / Clear: значения переносятся в
// скрытые поля groups / groups_mode и форма отправляется (её подхватывает
// живой поиск выше). Режим — две кнопки «Show only / All except»: нажатая
// помечена классом active. Обработчик один на документ — подмену контента
// переживает без перепривязки.
(function () {
  "use strict";

  function selectMode(root, mode) {
    var options = root.querySelectorAll("[data-group-mode-option]");
    for (var i = 0; i < options.length; i += 1) {
      var on = options[i].getAttribute("data-group-mode-option") === mode;
      options[i].classList.toggle("active", on);
      options[i].setAttribute("aria-pressed", on ? "true" : "false");
    }
    var hint = root.querySelector("[data-group-mode-hint]");
    if (hint) {
      hint.textContent = hint.getAttribute(mode === "exclude" ? "data-hint-exclude" : "data-hint-only") || "";
    }
  }

  function currentMode(root) {
    var active = root.querySelector("[data-group-mode-option].active");
    return active && active.getAttribute("data-group-mode-option") === "exclude" ? "exclude" : "only";
  }

  document.addEventListener("click", function (event) {
    var target = event.target;
    if (!target || !target.closest) return;

    var modeButton = target.closest("[data-group-mode-option]");
    if (modeButton) {
      var modeRoot = modeButton.closest("[data-group-filter]");
      if (modeRoot) selectMode(modeRoot, modeButton.getAttribute("data-group-mode-option"));
      return;
    }

    var button = target.closest("[data-group-apply], [data-group-clear]");
    if (!button) return;
    var root = button.closest("[data-group-filter]");
    var form = root ? root.closest("form") : null;
    if (!root || !form) return;

    var clear = button.hasAttribute("data-group-clear");
    var tokens = [];
    var options = root.querySelectorAll("[data-group-option]");
    for (var i = 0; i < options.length; i += 1) {
      if (clear) {
        options[i].checked = false;
      } else if (options[i].checked) {
        tokens.push(String(options[i].value));
      }
    }
    var groupsInput = root.querySelector('input[name="groups"]');
    var modeInput = root.querySelector('input[name="groups_mode"]');
    if (!groupsInput || !modeInput) return;

    groupsInput.value = tokens.join(",");
    groupsInput.disabled = tokens.length === 0;
    modeInput.value = currentMode(root);
    modeInput.disabled = tokens.length === 0;

    var toggle = root.querySelector('[data-bs-toggle="dropdown"]');
    if (toggle && window.bootstrap && window.bootstrap.Dropdown) {
      window.bootstrap.Dropdown.getOrCreateInstance(toggle).hide();
    }
    if (typeof form.requestSubmit === "function") {
      form.requestSubmit();
    } else {
      form.submit();
    }
  });
})();

// Экспорт списка в CSV / Excel (макрос export_menu, components/ui.html).
// Ссылка ведёт на тот же адрес, что и таблица, с ?export=csv|xlsx — сервер
// отдаёт файл со всеми строками текущего поиска (app/utils/table_export.py).
// Файл забираем fetch'ем: страница не уходит, а отказ сервера (нет права,
// слишком много строк, сессия истекла) показываем сообщением, а не чужой
// страницей. Один обработчик на документ — меню перерисовывается вместе со
// списком при мягкой подмене контента. Без JS ссылка работает сама.
(function () {
  "use strict";
  if (window.__tableExportBound) return;
  window.__tableExportBound = true;

  function fileNameFrom(response, fallback) {
    var header = response.headers.get("Content-Disposition") || "";
    var match = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(header);
    if (match && match[1]) {
      try { return decodeURIComponent(match[1]); } catch (e) { return match[1]; }
    }
    return fallback;
  }

  function showError(text) {
    if (window.appAlert) window.appAlert(text, "error");
    else window.alert(text);
  }

  async function errorText(response) {
    if (response.status === 502 || response.status === 503 || response.status === 504) {
      // Сервер не успел собрать файл за отведённое время.
      return "The export took too long. Narrow the search or the dates and export again.";
    }
    var text = "Could not export this list (" + response.status + ").";
    try {
      var data = await response.json();
      if (data && data.error === "forbidden") {
        text = "You do not have permission to export lists. Ask the owner for \"Run data exports\".";
      } else if (data && (data.message || data.error)) {
        text = String(data.message || data.error);
      }
    } catch (e) { /* ответ не JSON — остаётся общий текст */ }
    return text;
  }

  async function exportList(link) {
    var menu = link.closest("[data-table-export]");
    var toggle = menu ? menu.querySelector('[data-bs-toggle="dropdown"]') : null;
    var busyOwner = menu || link;
    if (busyOwner.dataset.busy === "1") return;
    busyOwner.dataset.busy = "1";

    var icon = toggle ? toggle.querySelector("i") : null;
    var iconClass = icon ? icon.className : "";
    if (toggle) {
      toggle.disabled = true;
      if (window.bootstrap && window.bootstrap.Dropdown) {
        window.bootstrap.Dropdown.getOrCreateInstance(toggle).hide();
      }
    }
    if (icon) icon.className = "spinner-border spinner-border-sm me-1";

    var format = link.getAttribute("data-export-format") || "csv";
    try {
      var response = await fetch(link.getAttribute("href"), {
        headers: { "Accept": "text/csv, application/vnd.openxmlformats-officedocument.spreadsheetml.sheet, application/json" },
        credentials: "same-origin"
      });
      if (!response.ok) throw new Error(await errorText(response));
      var type = (response.headers.get("Content-Type") || "").toLowerCase();
      if (type.indexOf("text/html") !== -1) {
        // Вместо файла пришла страница — сессия истекла, сервер отправил на вход.
        throw new Error("Your session has expired. Reload the page, sign in and export again.");
      }
      if (type.indexOf("application/json") !== -1) throw new Error(await errorText(response));

      var blob = await response.blob();
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = fileNameFrom(response, "export." + format);
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(function () { URL.revokeObjectURL(url); }, 10000);
    } catch (err) {
      // TypeError — запрос не дошёл до сервера (нет сети, соединение оборвано).
      showError(err instanceof TypeError
        ? "Could not reach the server. Check the connection and export again."
        : ((err && err.message) || "Could not export this list."));
    } finally {
      if (icon) icon.className = iconClass;
      if (toggle) toggle.disabled = false;
      delete busyOwner.dataset.busy;
    }
  }

  document.addEventListener("click", function (event) {
    var link = event.target && event.target.closest ? event.target.closest(".js-table-export") : null;
    if (!link) return;
    event.preventDefault();
    exportList(link);
  });
})();
