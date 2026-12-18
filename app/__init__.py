import os
import time
from datetime import datetime, timedelta

from flask import Flask, g, session, request, redirect, flash, url_for, jsonify, render_template
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from bson import ObjectId

# Сколько дней после конца оплаченного периода тенант со статусом past_due
# (карта не списалась, Stripe ретраит) ещё может работать. Trial и просто
# истёкшие подписки grace не получают — блокируются сразу.
PAST_DUE_GRACE_DAYS = 7


def _is_tenant_subscription_blocked(tenant: dict) -> bool:
    """
    True → tenant must NOT be allowed into the app.
    Rule:
      - subscription_status == "expired" → blocked.
      - subscription_until is datetime and is in the past → blocked,
        EXCEPT status == "past_due" within PAST_DUE_GRACE_DAYS of the end
        (failed auto-charge being retried — don't lock paying tenants out
        the same night their card bounces).
      - otherwise → allowed (tenants without any subscription field set
        are treated as not yet billed and pass through).
    """
    if not tenant:
        return False
    status = (tenant.get("subscription_status") or "").lower()
    if status == "expired":
        return True
    until = tenant.get("subscription_until")
    if isinstance(until, datetime) and until <= datetime.utcnow():
        if status == "past_due" and until + timedelta(days=PAST_DUE_GRACE_DAYS) > datetime.utcnow():
            return False
        return True
    return False


def _rescue_free_tenant(tenant: dict) -> bool:
    """
    Бесплатный тир: 1 локация + 1 полный юзер = $0/мес — такой тенант не
    блокируется никогда, даже с истёкшей датой подписки или статусом
    expired. Проверяем текущую расчётную сумму (с учётом индивидуальной
    цены) и, если она нулевая, «лечим» документ: продлеваем период на 30
    дней вперёд, чтобы быстрый датовый чек проходил без пересчёта юнитов
    на каждый запрос. Если тенант позже добавит юзеров/локации/механиков,
    renewal-cron выставит инвойс по концу этого же периода обычным путём.

    Возвращает True, если тенант бесплатный (и разблокирован).
    """
    from app.utils.stripe_client import (
        apply_billing_discount, compute_amount_cents, count_billable,
    )
    try:
        amount, _ = apply_billing_discount(
            compute_amount_cents(count_billable(tenant["_id"])), tenant
        )
    except Exception:
        from flask import current_app
        current_app.logger.exception(
            "free-tier check failed for tenant %s", tenant.get("slug")
        )
        return False
    if amount > 0:
        return False
    get_master_db().tenants.update_one(
        {"_id": tenant["_id"]},
        {"$set": {
            "subscription_status": "active",
            "subscription_until": datetime.utcnow() + timedelta(days=30),
            "updated_at": datetime.utcnow(),
        }},
    )
    return True

from app.config import Config
from app.extensions import init_mongo, get_master_db, csrf
from app.utils.auth import SESSION_USER_ID, SESSION_TENANT_ID
from app.blueprints.reports.audit.journal import build_request_id, write_audit_journal

# Версия статики, общая для всего процесса: короткий SHA задеплоенного
# коммита (fallback — время старта, если git недоступен). Автоматически
# добавляется ко всем url_for('static', ...) как ?v=..., поэтому после
# каждого деплоя URL файлов меняются и браузеры/Cloudflare обязаны
# скачать свежие CSS/JS. ВАЖНО: не прописывать v='...' в шаблонах руками —
# ручное значение перекрывает автоматическое и замораживает кеш навсегда.
def _compute_asset_version() -> str:
    # SHA читаем из файлов .git напрямую, без вызова git: под systemd бинарь
    # git может отсутствовать в PATH или падать на "dubious ownership", и
    # тогда все воркеры уезжали бы на разные timestamp-версии.
    try:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".git", "HEAD"), encoding="utf-8") as fh:
            head = fh.read().strip()
        if head.startswith("ref: "):
            ref = head[5:].strip()
            ref_path = os.path.join(root, ".git", *ref.split("/"))
            if os.path.exists(ref_path):
                with open(ref_path, encoding="utf-8") as fh:
                    return fh.read().strip()[:7]
            packed = os.path.join(root, ".git", "packed-refs")
            if os.path.exists(packed):
                with open(packed, encoding="utf-8") as fh:
                    for line in fh:
                        line = line.strip()
                        if line.endswith(" " + ref):
                            return line.split()[0][:7]
        elif len(head) >= 7:
            return head[:7]
    except Exception:
        pass
    return str(int(time.time()))


ASSET_VERSION = _compute_asset_version()


# Endpoints that MUST live on the public host (roobico.com).
# Everything else MUST live on the app host (app.roobico.com).
PUBLIC_HOST_ENDPOINTS = frozenset({
    "main.index",
    "auth.login",
    "auth.logout",
    "auth.forgot_password_page",
    "auth.forgot_password",
    "auth.reset_password_page",
    "auth.reset_password",
    # Форма «Contact us» на странице логина.
    "contact.submit",
})

# Admin-only endpoints (admin.roobico.com). All admin_panel.* views are
# admin-host bound; everything else is forbidden on the admin host.
ADMIN_BLUEPRINT_NAME = "admin_panel"


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)

    # Sentry включается только при заданном SENTRY_DSN (прод). Инициализация
    # до всего остального, чтобы ловить в том числе ошибки старта.
    if app.config.get("SENTRY_DSN"):
        import sentry_sdk
        from sentry_sdk.scrubber import DEFAULT_DENYLIST, EventScrubber
        sentry_sdk.init(
            dsn=app.config["SENTRY_DSN"],
            environment=app.config.get("SENTRY_ENVIRONMENT", "production"),
            traces_sample_rate=app.config.get("SENTRY_TRACES_SAMPLE_RATE", 0),
            # Не отправляем PII (email/IP пользователей) в третью сторону.
            send_default_pii=False,
            # Секреты не уходят в Sentry и во вложенных словарях (тело запроса,
            # локальные переменные): стандартный denylist сравнивает ключи
            # целиком, поэтому пароль портала вендора добавлен явно.
            event_scrubber=EventScrubber(
                denylist=[*DEFAULT_DENYLIST, "portal_password", "portal_password_enc", "plaintext"],
                recursive=True,
            ),
        )

    # We sit behind Cloudflare → nginx → gunicorn (unix socket). Trust the
    # X-Forwarded-Proto / X-Forwarded-For headers from one proxy hop so that
    # request.is_secure and url_for(_external=True) report HTTPS correctly
    # (otherwise emailed links — customer portal, password reset, WO PDFs —
    # would all be built with http://).
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=0)

    # Per-host session cookies: admin uses a separate, host-only cookie so
    # tenant app sessions can never be promoted to admin and vice versa.
    from app.utils.sessions import HostAwareSessionInterface
    app.session_interface = HostAwareSessionInterface()

    init_mongo(app)
    csrf.init_app(app)

    # Автоматически добавляем ?v=<ASSET_VERSION> ко всем url_for('static', ...)
    # — единый cache-buster, чтобы не плодить ручные ?v=... в шаблонах.
    @app.url_defaults
    def _add_static_version(endpoint, values):
        if endpoint == "static" or endpoint.endswith(".static"):
            values.setdefault("v", ASSET_VERSION)

    # Expose selected config keys to all templates.
    @app.context_processor
    def inject_public_config():
        from app.blueprints.contact.services import SUPPORT_PHONE_DISPLAY, SUPPORT_PHONE_TEL

        return {
            "mapbox_access_token": app.config.get("MAPBOX_ACCESS_TOKEN", ""),
            # Телефон поддержки — страница логина, справка, Education Center.
            "support_phone_display": SUPPORT_PHONE_DISPLAY,
            "support_phone_tel": SUPPORT_PHONE_TEL,
        }

    # Настройки таблиц юзера (flex_tables.js) — на все страницы всех
    # рендер-путей (_render_app_page, render_internal_page, механик).
    # Без сессии (анонимные страницы, портал) — пусто: фронт уходит в
    # localStorage-fallback.
    @app.context_processor
    def inject_table_prefs():
        import json as _json

        from flask import g as _g, session as _session

        cached = getattr(_g, "_table_prefs_json", None)
        if cached is None:
            cached = ""
            try:
                user_id = _session.get("user_id")
                if user_id:
                    from bson import ObjectId as _OID

                    from app.extensions import get_master_db as _gm

                    doc = _gm().user_table_prefs.find_one(
                        {"user_id": _OID(str(user_id))}, {"tables": 1})
                    tables = (doc or {}).get("tables")
                    cached = _json.dumps(tables if isinstance(tables, dict) else {})
            except Exception:  # noqa: BLE001 — страница важнее настроек таблиц
                app.logger.exception("table prefs load failed")
                cached = ""
            _g._table_prefs_json = cached
        return {"user_table_prefs_json": cached}

    # Права текущего пользователя — во все шаблоны всех рендер-путей
    # (render_internal_page, _render_app_page, механик), чтобы условия вида
    # {% if "reports.view_audit" in user_permissions %} работали одинаково
    # везде. Явно переданное user_permissions из роута имеет приоритет
    # (Flask не перетирает значения, пришедшие из render_template).
    @app.context_processor
    def inject_user_permissions():
        from flask import g as _g, session as _session

        perms = getattr(_g, "user_permissions", None)
        if perms is None:
            perms = set()
            try:
                if _session.get("user_id"):
                    from app.utils.permissions import get_effective_permissions

                    perms = set(get_effective_permissions())
            except Exception:  # noqa: BLE001 — страница важнее флагов прав
                app.logger.exception("user permissions load failed")
                perms = set()
            _g.user_permissions = perms
        return {"user_permissions": sorted(perms), "user_permissions_set": set(perms)}

    # Право на экспорт списков — глобал Jinja, а не переменная контекста:
    # макрос export_menu (components/ui.html) импортируется без контекста и
    # user_permissions не видит.
    def _can_export_lists() -> bool:
        from flask import session as _session

        try:
            if not _session.get("user_id"):
                return False
            from app.utils import table_export
            from app.utils.permissions import has_permission

            return has_permission(table_export.PERMISSION)
        except Exception:  # noqa: BLE001 — страница важнее кнопки экспорта
            app.logger.exception("export permission check failed")
            return False

    app.jinja_env.globals["can_export_lists"] = _can_export_lists

    # каждый запрос: если есть сессия — поднимем g.user и g.tenant
    @app.before_request
    def enforce_host_split():
        """
        Production routing rule:
          * roobico.com  → only login / forgot-password / reset / logout
          * app.roobico.com → everything else (dashboard, customer portal,
            public auth-token pages sent by email, etc.)
        Anything reaching the wrong host is 301'd to the right one. Disabled
        by default in dev (ENFORCE_HOST_SPLIT=false) and never engages for
        hosts we don't recognise (localhost, IP access, etc.).
        """
        if not app.config.get("ENFORCE_HOST_SPLIT"):
            return None

        endpoint = request.endpoint or ""
        # Static / no-endpoint requests pass through; nginx serves /static
        # directly anyway. Healthcheck дергается локально без "правильного"
        # Host-заголовка — редиректить его нельзя.
        if endpoint == "static" or endpoint.endswith(".static") or not endpoint or endpoint == "main.healthz":
            return None

        # Pull just the hostname (strip port, lowercase).
        host = (request.host or "").split(":", 1)[0].lower()
        public_host = (app.config.get("PUBLIC_HOST") or "").lower()
        app_host = (app.config.get("APP_HOST") or "").lower()
        admin_host = (app.config.get("ADMIN_HOST") or "").lower()
        public_aliases = {
            h.lower() for h in app.config.get("PUBLIC_HOST_ALIASES") or []
        }

        known_hosts = {public_host, app_host, admin_host} | public_aliases
        known_hosts.discard("")
        if host not in known_hosts:
            # Unknown host (dev, IP, preview) → no rewriting.
            return None

        is_public_endpoint = endpoint in PUBLIC_HOST_ENDPOINTS
        is_admin_endpoint = (
            endpoint.startswith(f"{ADMIN_BLUEPRINT_NAME}.")
            or endpoint.startswith("billing.admin_")
        )
        # `main.index` is the literal `/` route — it dispatches by Host
        # itself (renders admin placeholder on the admin host), so we must
        # let it through on every known host instead of redirecting it.
        is_root_index = endpoint == "main.index"
        on_public_host = host in {public_host} | public_aliases
        on_app_host = host == app_host
        on_admin_host = bool(admin_host) and host == admin_host

        target_base = None

        # Admin host: only admin_panel.* (and root index) allowed; otherwise bounce to app.
        if on_admin_host and not (is_admin_endpoint or is_root_index):
            target_base = app.config.get("APP_BASE_URL")
        # Admin endpoints are admin-host only.
        elif is_admin_endpoint and not on_admin_host:
            target_base = app.config.get("ADMIN_BASE_URL")
        elif on_public_host and not is_public_endpoint:
            target_base = app.config.get("APP_BASE_URL")
        elif on_app_host and is_public_endpoint:
            target_base = app.config.get("PUBLIC_BASE_URL")

        if not target_base:
            return None

        # Preserve the original path + query string when redirecting.
        target = target_base.rstrip("/") + request.full_path.rstrip("?")
        # 302 (not 301): browsers cache 301s indefinitely, which makes any
        # future change to the host split impossible to recover from
        # without users manually clearing their cache.
        return redirect(target, code=302)

    @app.before_request
    def load_current_context():
        g._request_start_time = time.perf_counter()
        g.request_id = build_request_id()
        g._audit_journal_written = False
        g.user = None
        g.tenant = None

        user_id = session.get(SESSION_USER_ID)
        tenant_id = session.get(SESSION_TENANT_ID)
        if not user_id or not tenant_id:
            return

        master = get_master_db()

        try:
            uid = ObjectId(user_id)
            tid = ObjectId(tenant_id)
        except Exception:
            # битая сессия
            session.clear()
            return

        user = master.users.find_one({"_id": uid, "is_active": True})
        if not user:
            session.clear()
            return

        tenant = master.tenants.find_one({"_id": tid, "status": "active"})
        if not tenant:
            session.clear()
            return

        # защита: tenant из сессии должен совпадать с tenant у user
        if user.get("tenant_id") != tenant["_id"]:
            session.clear()
            return

        # защита: подписка истекла. Owner'а не выкидываем, а запираем на
        # странице биллинга (там он может оплатить инвойс / привязать карту
        # и разблокироваться сам); остальные роли — из сессии на public login.
        # Бесплатный тир (1 локация + 1 юзер, $0/мес) не блокируется —
        # _rescue_free_tenant продлевает ему период и пускает дальше.
        if _is_tenant_subscription_blocked(tenant) and not _rescue_free_tenant(tenant):
            BILLING_SELF_SERVICE_ENDPOINTS = {
                "billing.subscription_page",
                "billing.setup_card",
                "billing.pay_now",
                "auth.logout",
                "static",
            }
            endpoint = request.endpoint or ""
            if endpoint in BILLING_SELF_SERVICE_ENDPOINTS:
                pass  # разрешённая страница — пропускаем ниже к shop-guard'ам
            elif (user.get("role") or "").strip().lower() == "owner":
                return redirect(url_for("billing.subscription_page"))
            else:
                session.clear()
                flash(
                    "Your subscription has expired. Please ask the account owner to renew it.",
                    "error",
                )
                from app.utils.hosts import public_url
                target = public_url("main.index")
                if not target.startswith("http"):
                    target = url_for("main.index")
                return redirect(target)

        # защита: список доступных локаций берём из документа пользователя
        # на каждый запрос, а не из сессии времени логина — если менеджер
        # убрал у человека доступ к локации, он теряет его сразу, а не после
        # перелогина. Пустой shop_ids в документе (легаси) не трогаем.
        user_shop_ids = [
            str(x) for x in (user.get("shop_ids") if isinstance(user.get("shop_ids"), list) else [])
            if x is not None
        ]
        if user_shop_ids:
            session_shop_ids = [str(x) for x in (session.get("shop_ids") or [])]
            if session_shop_ids != user_shop_ids:
                session["shop_ids"] = user_shop_ids
                session.modified = True
            active_now = str(session.get("shop_id") or "")
            if active_now and active_now not in user_shop_ids:
                session.pop("shop_id", None)
                session["shop_id"] = user_shop_ids[0]
                session.modified = True

        # защита: если активный shop стал inactive — переключаем на первый
        # активный из allowed; если активных нет — обнуляем shop_id, чтобы
        # никакой раздел не работал с отключённой локацией.
        active_shop_raw = session.get("shop_id")
        if active_shop_raw:
            try:
                active_shop_oid = ObjectId(str(active_shop_raw))
            except Exception:
                active_shop_oid = None

            allowed_oids_guard = []
            for sid in (session.get("shop_ids") or []):
                try:
                    allowed_oids_guard.append(ObjectId(str(sid)))
                except Exception:
                    pass

            current_active = None
            if active_shop_oid is not None:
                current_active = master.shops.find_one(
                    {"_id": active_shop_oid, "tenant_id": tenant["_id"], "is_active": True},
                    {"_id": 1},
                )

            if current_active is None:
                fallback = None
                if allowed_oids_guard:
                    fallback = master.shops.find_one(
                        {"_id": {"$in": allowed_oids_guard}, "tenant_id": tenant["_id"], "is_active": True},
                        {"_id": 1},
                        sort=[("created_at", 1)],
                    )
                if fallback is not None:
                    session["shop_id"] = str(fallback["_id"])
                else:
                    session.pop("shop_id", None)
                session.modified = True

        g.user = user
        g.tenant = tenant

    @app.after_request
    def journal_after_request(response):
        elapsed = (time.perf_counter() - getattr(g, '_request_start_time', time.perf_counter())) * 1000
        from flask import request as _req
        if elapsed > 50:
            app.logger.info(f"[PERF] {_req.method} {_req.path} → {response.status_code} in {elapsed:.0f}ms")
        write_audit_journal(response=response)

        # Запрещаем браузеру кешировать динамический HTML, иначе после
        # деплоя пользователи продолжают видеть старую разметку (без
        # новых блоков, кнопок и т.п.) пока не сделают жёсткий refresh.
        # Для статики (/static/*) этот хук тоже срабатывает, но она
        # отдаётся nginx-ом напрямую (location /static), поэтому не
        # пересекается. На всякий случай не трогаем уже выставленные
        # заголовки кеша.
        ctype = (response.mimetype or "").lower()
        path = _req.path or ""
        if (
            ctype.startswith("text/html")
            and not path.startswith("/static/")
            and "Cache-Control" not in response.headers
        ):
            response.headers["Cache-Control"] = "no-store, max-age=0, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"

        # ── Чистим «протухшую» cookie от прежнего host-split ──────────────
        # Во время старого разделения хостов (roobico.com / app.roobico.com)
        # session-cookie выдавалась с Domain=.roobico.com (+ Secure). Сейчас
        # приложение использует host-only cookie, поэтому ту старую
        # доменную cookie session.clear() удалить НЕ может — она остаётся в
        # браузерах вернувшихся пользователей и загоняет их в цикл
        # редиректов (ERR_TOO_MANY_REDIRECTS), который «лечится» только
        # ручной очисткой кэша/cookie. Если запрос пришёл с session-cookie,
        # но валидной сессии не получилось (g.user пуст), принудительно
        # гасим именно эту доменную cookie. delete_cookie с domain=.roobico.com
        # удаляет ДРУГУЮ cookie, не текущую host-only, поэтому рабочие
        # сессии не затрагиваются.
        legacy_cookie_name = app.config.get("SESSION_COOKIE_NAME", "session")
        if (
            getattr(g, "user", None) is None
            and _req.cookies.get(legacy_cookie_name) is not None
        ):
            response.delete_cookie(
                legacy_cookie_name,
                domain=".roobico.com",
                path="/",
                secure=True,
                samesite="Lax",
            )

        return response

    @app.after_request
    def set_security_headers(response):
        # Заголовки ставим на уровне приложения, а не nginx: так они едины
        # для всех хостов (public/app/admin) и не теряются при изменении
        # прокси-конфига. Уже выставленные значения не перетираем.
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        # HSTS только по HTTPS (за ProxyFix is_secure отражает исходную схему),
        # иначе локальная разработка по http сломает себе браузерный кеш политики.
        if request.is_secure:
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )
        return response

    @app.teardown_request
    def journal_teardown_request(exc):
        if exc is not None:
            write_audit_journal(error=exc)

    # ── Глобальные обработчики ошибок ─────────────────────────────────────
    def _wants_json() -> bool:
        if "/api/" in (request.path or ""):
            return True
        accept = request.accept_mimetypes
        return accept["application/json"] >= accept["text/html"] and accept["application/json"] > 0

    from flask_wtf.csrf import CSRFError

    @app.errorhandler(CSRFError)
    def handle_csrf_error(e):
        app.logger.warning("CSRF failure on %s %s: %s", request.method, request.path, e.description)
        if _wants_json():
            return jsonify(ok=False, error="csrf_failed", message="Session expired — refresh the page and try again."), 400
        flash("Your session has expired. Please try again.", "error")
        return redirect(request.referrer or url_for("main.index"))

    @app.errorhandler(404)
    def handle_not_found(e):
        if _wants_json():
            return jsonify(ok=False, error="not_found"), 404
        return render_template("errors/404.html"), 404

    @app.errorhandler(Exception)
    def handle_unexpected_error(e):
        # Известные HTTP-ошибки (403, 405, 413 и т.п.) отдаём как есть —
        # ловим только необработанные исключения приложения.
        if isinstance(e, HTTPException):
            return e
        # Наш errorhandler «гасит» исключение раньше, чем его увидит
        # интеграция Sentry, поэтому отправляем явно (no-op без SENTRY_DSN).
        try:
            import sentry_sdk
            sentry_sdk.capture_exception(e)
        except Exception:
            pass
        app.logger.exception(
            "Unhandled exception on %s %s (request_id=%s)",
            request.method,
            request.path,
            getattr(g, "request_id", "-"),
        )
        if _wants_json():
            return jsonify(ok=False, error="internal_error"), 500
        return render_template("errors/500.html"), 500

    # Blueprints
    from app.blueprints.main import main_bp
    from app.blueprints.reports import reports_bp
    from app.blueprints.dashboard import dashboard_bp
    from app.blueprints.auth import auth_bp
    from app.blueprints.tenant import tenant_bp
    from app.blueprints.settings import settings_bp
    from app.blueprints.vendors import vendors_bp
    from app.blueprints.parts import parts_bp
    from app.blueprints.customers import customers_bp
    from app.blueprints.work_orders import work_orders_bp
    from app.blueprints.calendar import calendar_bp
    from app.blueprints.attachments import attachments_bp
    from app.blueprints.import_export import import_export_bp
    from app.blueprints.customer_portal import customer_portal_bp
    from app.blueprints.admin_panel import admin_panel_bp
    from app.blueprints.billing import billing_bp
    from app.blueprints.mobile_api import mobile_api_bp
    from app.blueprints.mechanic import mechanic_bp
    from app.blueprints.assistant import assistant_bp
    from app.blueprints.perks import perks_bp
    from app.blueprints.inbound_email import inbound_email_bp
    from app.blueprints.contact import contact_bp
    from app.blueprints.education import education_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(dashboard_bp)
    app.register_blueprint(calendar_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(tenant_bp)
    app.register_blueprint(settings_bp)
    app.register_blueprint(vendors_bp)
    app.register_blueprint(parts_bp)
    app.register_blueprint(customers_bp)
    app.register_blueprint(work_orders_bp)
    app.register_blueprint(attachments_bp)
    app.register_blueprint(import_export_bp)
    app.register_blueprint(customer_portal_bp)
    app.register_blueprint(admin_panel_bp)
    app.register_blueprint(billing_bp)
    app.register_blueprint(mobile_api_bp)
    app.register_blueprint(mechanic_bp)
    app.register_blueprint(assistant_bp)
    app.register_blueprint(perks_bp)
    app.register_blueprint(inbound_email_bp)
    app.register_blueprint(contact_bp)
    app.register_blueprint(education_bp)

    return app
