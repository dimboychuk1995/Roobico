from __future__ import annotations

from pymongo import MongoClient, ASCENDING, DESCENDING
from pymongo.errors import OperationFailure
from flask import current_app
from flask_wtf import CSRFProtect

# Глобальная CSRF-защита. Живёт здесь (а не в app/__init__.py), чтобы
# blueprint'ы могли импортировать её для @csrf.exempt без циклических импортов.
csrf = CSRFProtect()

def get_mongo_client() -> MongoClient:
    client = current_app.extensions.get("mongo_client")
    if client is None:
        raise RuntimeError("Mongo client is not initialized. Call init_mongo(app) inside create_app().")
    return client

def get_master_db():
    client = get_mongo_client()
    return client[current_app.config["MASTER_DB_NAME"]]


def _safe_create_index(collection, keys, **kwargs):
    try:
        return collection.create_index(keys, **kwargs)
    except OperationFailure as exc:
        msg = str(exc)
        code = getattr(exc, "code", None)
        # Existing equivalent index may have another name in legacy datasets.
        if code == 85 and "already exists with a different name" in msg:
            return None
        raise


# New default markup scale (matches Parts settings screenshot).
NEW_DEFAULT_PRICING_MODE = "markup"
NEW_DEFAULT_PRICING_RULES = [
    {"from": 0,       "to": 1,       "value_percent": 500},
    {"from": 1.01,    "to": 5,       "value_percent": 200},
    {"from": 5.01,    "to": 10,      "value_percent": 100},
    {"from": 10.01,   "to": 25,      "value_percent": 75},
    {"from": 25.01,   "to": 75,      "value_percent": 55},
    {"from": 75.01,   "to": 150,     "value_percent": 45},
    {"from": 150.01,  "to": 300,     "value_percent": 40},
    {"from": 300.01,  "to": 500,     "value_percent": 35},
    {"from": 500.01,  "to": 1000,    "value_percent": 30},
    {"from": 1000.01, "to": 5000,    "value_percent": 20},
    {"from": 5000.01, "to": None,    "value_percent": 15},
]
PRICING_RULES_SEED_VERSION = 2


def _migrate_parts_pricing_rules(shop_db):
    """
    Migrate legacy single-doc-per-shop pricing rules to multi-scale schema.
    - Drops the legacy unique index on (shop_id) so multiple named scales can coexist.
    - Backfills `name`, `is_default` on legacy docs.
    - One-time hard reset of legacy 3-tier margin defaults to the new markup scale,
      gated by `_seed_v` so user customizations are preserved across restarts.
    """
    col = shop_db.parts_pricing_rules

    # Drop legacy unique-by-shop index that prevents multiple scales per shop.
    try:
        col.drop_index("uniq_parts_pricing_rules_shop")
    except OperationFailure:
        pass
    except Exception:
        pass

    # Backfill name + is_default for legacy docs.
    try:
        col.update_many(
            {"name": {"$exists": False}},
            {"$set": {"name": "Default", "is_default": True}},
        )
    except Exception:
        pass

    # One-time replace of legacy 3-tier margin defaults with the new markup scale.
    try:
        for doc in col.find({"_seed_v": {"$exists": False}}):
            rules = doc.get("rules") or []
            mode = (doc.get("mode") or "").lower()
            looks_like_legacy_default = (
                mode == "margin"
                and len(rules) == 3
                and float(rules[0].get("value_percent") or 0) == 100.0
                and float(rules[1].get("value_percent") or 0) == 60.0
                and float(rules[2].get("value_percent") or 0) == 50.0
            )
            update = {"$set": {"_seed_v": PRICING_RULES_SEED_VERSION}}
            if looks_like_legacy_default:
                update["$set"]["mode"] = NEW_DEFAULT_PRICING_MODE
                update["$set"]["rules"] = [dict(r) for r in NEW_DEFAULT_PRICING_RULES]
            col.update_one({"_id": doc["_id"]}, update)
    except Exception:
        pass


def ensure_master_collections_indexes(master_db):
    """
    Create indexes for master DB collections.
    Safe to call multiple times.
    """
    _safe_create_index(master_db.tenants, [("slug", ASCENDING)], unique=True, name="uniq_tenant_slug")
    _safe_create_index(master_db.tenants, [("db_name", ASCENDING)], unique=True, name="uniq_tenant_db_name")

    # global unique email (so login can be email+password only)
    _safe_create_index(master_db.users, [("email", ASCENDING)], unique=True, name="uniq_user_email_global")
    _safe_create_index(master_db.users, [("tenant_id", ASCENDING), ("is_active", ASCENDING)], name="idx_users_tenant_active")

    _safe_create_index(master_db.shops, [("tenant_id", ASCENDING)], name="idx_shop_tenant_id")
    _safe_create_index(master_db.shops, [("tenant_id", ASCENDING), ("created_at", ASCENDING)], name="idx_shop_tenant_created")
    # Inbound email inbox per location: webhook resolves token → shop.
    _safe_create_index(master_db.shops, [("inbound_email_token", ASCENDING)], unique=True, sparse=True, name="uniq_shop_inbound_email_token")

    # Centralized ZIP -> sales tax lookup data for all shops.
    _safe_create_index(master_db.zip_sales_tax_rates, [("zip_code", ASCENDING)], unique=True, name="uniq_zip_sales_tax_rates_zip")
    _safe_create_index(master_db.zip_sales_tax_rates, [("updated_at", DESCENDING)], name="idx_zip_sales_tax_rates_updated_desc")

    # Audit journal for create/edit/delete operations across all routes.
    # Настройки таблиц (flex tables): один документ на юзера
    _safe_create_index(master_db.user_table_prefs, [("user_id", ASCENDING)], name="uniq_user_table_prefs_user", unique=True)

    _safe_create_index(master_db.audit_journal, [("created_at", DESCENDING)], name="idx_audit_journal_created_desc")
    _safe_create_index(master_db.audit_journal, [("tenant_id", ASCENDING), ("created_at", DESCENDING)], name="idx_audit_journal_tenant_created")

    # AI assistant: месячный счётчик токенов и лог вопросов-ответов.
    _safe_create_index(master_db.assistant_usage, [("tenant_id", ASCENDING), ("month", ASCENDING)], unique=True, name="uniq_assistant_usage_tenant_month")
    _safe_create_index(master_db.assistant_logs, [("tenant_id", ASCENDING), ("created_at", DESCENDING)], name="idx_assistant_logs_tenant_created")
    _safe_create_index(master_db.audit_journal, [("shop_id", ASCENDING), ("created_at", DESCENDING)], name="idx_audit_journal_shop_created")
    _safe_create_index(master_db.audit_journal, [("endpoint", ASCENDING), ("created_at", DESCENDING)], name="idx_audit_journal_endpoint_created")
    _safe_create_index(master_db.audit_journal, [("method", ASCENDING), ("created_at", DESCENDING)], name="idx_audit_journal_method_created")
    # Бизнес-журнал (app/utils/audit_log): фильтры по пользователю, объекту, действию, виду строк.
    _safe_create_index(master_db.audit_journal, [("tenant_id", ASCENDING), ("user_id", ASCENDING), ("created_at", DESCENDING)], name="idx_audit_journal_tenant_user_created")
    _safe_create_index(master_db.audit_journal, [("tenant_id", ASCENDING), ("entity_type", ASCENDING), ("entity_id", ASCENDING), ("created_at", DESCENDING)], name="idx_audit_journal_tenant_entity_created")
    _safe_create_index(master_db.audit_journal, [("tenant_id", ASCENDING), ("action", ASCENDING), ("created_at", DESCENDING)], name="idx_audit_journal_tenant_action_created")
    _safe_create_index(master_db.audit_journal, [("tenant_id", ASCENDING), ("kind", ASCENDING), ("created_at", DESCENDING)], name="idx_audit_journal_tenant_kind_created")

    # Customer authorization tokens for work orders / individual labor items.
    _safe_create_index(master_db.work_order_authorizations, [("token", ASCENDING)], unique=True, name="uniq_wo_auth_token")
    _safe_create_index(master_db.work_order_authorizations, [("shop_id", ASCENDING), ("work_order_id", ASCENDING), ("created_at", DESCENDING)], name="idx_wo_auth_shop_wo_created")

    # Customer portal tokens (read-only customer cabinet links).
    _safe_create_index(master_db.customer_portal_tokens, [("token", ASCENDING)], unique=True, name="uniq_customer_portal_token")
    _safe_create_index(master_db.customer_portal_tokens, [("shop_id", ASCENDING), ("customer_id", ASCENDING)], unique=True, name="uniq_customer_portal_shop_customer")
    _safe_create_index(master_db.customer_portal_tokens, [("expires_at", ASCENDING)], name="idx_customer_portal_expires")

    # Admin panel users (admin.roobico.com). Completely separate from
    # tenant users — never join, never share permissions.
    _safe_create_index(master_db.admin_users, [("email", ASCENDING)], unique=True, name="uniq_admin_user_email")

    # Admin panel audit log: every state-changing action from admin.roobico.com.
    _safe_create_index(master_db.admin_audit, [("created_at", DESCENDING)], name="idx_admin_audit_created_desc")
    _safe_create_index(master_db.admin_audit, [("admin_id", ASCENDING), ("created_at", DESCENDING)], name="idx_admin_audit_admin_created")
    _safe_create_index(master_db.admin_audit, [("target_type", ASCENDING), ("target_id", ASCENDING), ("created_at", DESCENDING)], name="idx_admin_audit_target")

    # Mobile push-токены (Expo): upsert по токену, выборка по пользователям.
    _safe_create_index(master_db.push_tokens, [("token", ASCENDING)], unique=True, name="uniq_push_tokens_token")
    _safe_create_index(master_db.push_tokens, [("user_id", ASCENDING)], name="idx_push_tokens_user")

    # Rate limiting (login / forgot-password). TTL подчищает неактивные ключи.
    _safe_create_index(master_db.rate_limits, [("updated_at", ASCENDING)], expireAfterSeconds=3600, name="ttl_rate_limits_updated")

    # Stripe billing. stripe_events — дедуп webhook-событий (_id = event id),
    # TTL 90 дней: Stripe ретраит доставку максимум ~3 дня, запас кратный.
    _safe_create_index(master_db.stripe_events, [("created_at", ASCENDING)], expireAfterSeconds=90 * 24 * 3600, name="ttl_stripe_events_created")
    # billing_invoices — наш реестр инвойсов (_id = invoice id): renewal-cron
    # ищет открытые инвойсы тенанта, админка/отчёты — историю по дате.
    _safe_create_index(master_db.billing_invoices, [("tenant_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)], name="idx_billing_invoices_tenant_status_created")

    # Заявки «Contact us» со страницы логина: список в админке по статусу/дате.
    _safe_create_index(master_db.contact_requests, [("status", ASCENDING), ("created_at", DESCENDING)], name="idx_contact_requests_status_created")
    _safe_create_index(master_db.contact_requests, [("created_at", DESCENDING)], name="idx_contact_requests_created_desc")

    # Education Center: прогресс прохождения уроков — один документ на юзера.
    _safe_create_index(master_db.education_progress, [("user_id", ASCENDING)], unique=True, name="uniq_education_progress_user")


def ensure_shop_collections_indexes(shop_db):
    """
    Create indexes for shop-scoped DB collections.
    Safe to call multiple times.
    """
    # Vendors
    _safe_create_index(shop_db.vendors, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("name", ASCENDING)], name="idx_vendors_shop_active_name")
    _safe_create_index(shop_db.vendors, [("shop_id", ASCENDING), ("created_at", DESCENDING)], name="idx_vendors_shop_created_desc")

    # Parts
    _safe_create_index(shop_db.parts, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("part_number", ASCENDING)], name="idx_parts_shop_active_partnum")
    _safe_create_index(shop_db.parts, [("shop_id", ASCENDING), ("vendor_id", ASCENDING), ("is_active", ASCENDING)], name="idx_parts_shop_vendor_active")
    _safe_create_index(shop_db.parts, [("shop_id", ASCENDING), ("category_id", ASCENDING), ("is_active", ASCENDING)], name="idx_parts_shop_category_active")
    _safe_create_index(shop_db.parts, [("shop_id", ASCENDING), ("location_id", ASCENDING), ("is_active", ASCENDING)], name="idx_parts_shop_location_active")
    _safe_create_index(shop_db.parts, [("search_terms", ASCENDING)], name="idx_parts_search_terms")
    # Cross references: поиск партов одной группы взаимозаменяемости.
    _safe_create_index(shop_db.parts, [("shop_id", ASCENDING), ("interchange_group", ASCENDING)], name="idx_parts_shop_interchange_group")
    # Минимальный остаток: фильтр и счётчики «ниже / близко к минимуму» (min_stock_enabled + $expr по остатку).
    _safe_create_index(shop_db.parts, [("shop_id", ASCENDING), ("min_stock_enabled", ASCENDING)], name="idx_parts_shop_min_stock_enabled")

    # Parts orders
    _safe_create_index(shop_db.parts_orders, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_parts_orders_shop_active_created_desc")
    _safe_create_index(shop_db.parts_orders, [("shop_id", ASCENDING), ("vendor_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_parts_orders_shop_vendor_active_created_desc")
    _safe_create_index(shop_db.parts_orders, [("shop_id", ASCENDING), ("order_number", ASCENDING)], name="idx_parts_orders_shop_order_number")
    # last_price: последний по дате заказ с конкретным партом (services/costing.py)
    _safe_create_index(shop_db.parts_orders, [("shop_id", ASCENDING), ("items.part_id", ASCENDING), ("order_date", DESCENDING)], name="idx_parts_orders_shop_item_part_order_date_desc")
    # Привязка заказов к WO: блок на странице WO + бейджи "PO #" в списке WO.
    _safe_create_index(shop_db.parts_orders, [("shop_id", ASCENDING), ("work_order_id", ASCENDING)], name="idx_parts_orders_shop_work_order")
    _safe_create_index(shop_db.parts_orders, [("payment_status", ASCENDING)], name="idx_parts_orders_payment_status")
    _safe_create_index(shop_db.parts_orders, [("status", ASCENDING)], name="idx_parts_orders_status")
    # Orders created from the email inbox waiting for a human ("Not confirmed" filter + counter).
    _safe_create_index(shop_db.parts_orders, [("shop_id", ASCENDING), ("needs_confirmation", ASCENDING), ("is_active", ASCENDING)], name="idx_parts_orders_shop_needs_confirmation")
    _safe_create_index(shop_db.parts_orders, [("shop_id", ASCENDING), ("vendor_id", ASCENDING), ("vendor_bill", ASCENDING)], name="idx_parts_orders_shop_vendor_bill")

    # Inbound emails (AI-monitored inbox → parts orders).
    _safe_create_index(shop_db.inbound_emails, [("shop_id", ASCENDING), ("message_id", ASCENDING)], unique=True, name="uniq_inbound_emails_shop_message")
    _safe_create_index(shop_db.inbound_emails, [("shop_id", ASCENDING), ("status", ASCENDING), ("received_at", ASCENDING)], name="idx_inbound_emails_shop_status_received")
    _safe_create_index(shop_db.inbound_emails, [("shop_id", ASCENDING), ("received_at", DESCENDING)], name="idx_inbound_emails_shop_received_desc")
    _safe_create_index(shop_db.vendors, [("shop_id", ASCENDING), ("email_senders", ASCENDING)], name="idx_vendors_shop_email_senders")
    _safe_create_index(shop_db.vendors, [("shop_id", ASCENDING), ("email_domains", ASCENDING)], name="idx_vendors_shop_email_domains")

    # Parts order payments
    _safe_create_index(shop_db.parts_order_payments, [("parts_order_id", ASCENDING), ("is_active", ASCENDING)], name="idx_parts_order_payments_order_active")
    _safe_create_index(shop_db.parts_order_payments, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_parts_order_payments_shop_active_created_desc")

    # Customers and units
    _safe_create_index(shop_db.customers, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_customers_shop_active_created_desc")
    _safe_create_index(shop_db.customers, [("shop_id", ASCENDING), ("name", ASCENDING)], name="idx_customers_shop_name")
    _safe_create_index(shop_db.customers, [("search_terms", ASCENDING)], name="idx_customers_search_terms")
    # Группы клиентов: фильтр списков идёт по customers.group_id; имя группы
    # уникально в магазине без учёта регистра (name_key).
    _safe_create_index(shop_db.customers, [("shop_id", ASCENDING), ("group_id", ASCENDING)], name="idx_customers_shop_group")
    _safe_create_index(shop_db.customer_groups, [("shop_id", ASCENDING), ("name_key", ASCENDING)], unique=True, name="uniq_customer_groups_shop_name_key")
    _safe_create_index(shop_db.units, [("shop_id", ASCENDING), ("customer_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_units_shop_customer_active_created_desc")
    _safe_create_index(shop_db.units, [("search_terms", ASCENDING)], name="idx_units_search_terms")

    # Recall notifications journal (ночной джоб check_recalls: дедуп отправок)
    _safe_create_index(shop_db.recall_notifications, [("unit_id", ASCENDING), ("campaign_number", ASCENDING)], name="idx_recall_notifications_unit_campaign")
    _safe_create_index(shop_db.recall_notifications, [("shop_id", ASCENDING), ("created_at", DESCENDING)], name="idx_recall_notifications_shop_created_desc")

    # Work orders and payments
    _safe_create_index(shop_db.work_orders, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_work_orders_shop_active_created_desc")
    _safe_create_index(shop_db.work_orders, [("shop_id", ASCENDING), ("customer_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_work_orders_shop_customer_active_created_desc")
    _safe_create_index(shop_db.work_orders, [("shop_id", ASCENDING), ("unit_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_work_orders_shop_unit_active_created_desc")
    _safe_create_index(shop_db.work_orders, [("shop_id", ASCENDING), ("status", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_work_orders_shop_status_active_created_desc")
    # Live-сигнатура списка WO: max(updated_at) по магазину (services/live_state)
    _safe_create_index(shop_db.work_orders, [("shop_id", ASCENDING), ("updated_at", DESCENDING)], name="idx_work_orders_shop_updated_desc")

    _safe_create_index(shop_db.work_order_payments, [("work_order_id", ASCENDING), ("is_active", ASCENDING)], name="idx_work_order_payments_order_active")
    _safe_create_index(shop_db.work_order_payments, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("created_at", DESCENDING)], name="idx_work_order_payments_shop_active_created_desc")

    # Кэш ответов uAttend /reports/punch для дашборда (короткоживущий)
    _safe_create_index(shop_db.uattend_punch_cache, [("shop_id", ASCENDING), ("key", ASCENDING)], name="idx_uattend_punch_cache_shop_key")
    _safe_create_index(shop_db.uattend_punch_cache, [("fetched_at", ASCENDING)], name="ttl_uattend_punch_cache_fetched", expireAfterSeconds=900)

    # Заявки «создаю сущность с таким ключом» (utils/duplicates.creation_claim):
    # уникальный ключ не даёт двум одновременным запросам (двойной клик)
    # создать два одинаковых парта; TTL убирает заявки умерших запросов.
    # Те же имена и параметры, что в duplicates.ensure_creation_claim_indexes.
    _safe_create_index(shop_db.creation_claims, [("shop_id", ASCENDING), ("kind", ASCENDING), ("key", ASCENDING)], unique=True, name="uniq_creation_claims_shop_kind_key")
    _safe_create_index(shop_db.creation_claims, [("created_at", ASCENDING)], name="ttl_creation_claims_created", expireAfterSeconds=120)

    # Кэш AI-матчинга uAttend-сотрудников: поиск по отпечатку состава
    _safe_create_index(shop_db.uattend_match_cache, [("shop_id", ASCENDING), ("key", ASCENDING)], name="idx_uattend_match_cache_shop_key")

    # Годовые инспекции (AVIR): история юнита, последняя — действующая
    _safe_create_index(shop_db.annual_inspections, [("shop_id", ASCENDING), ("unit_id", ASCENDING), ("created_at", DESCENDING)], name="idx_annual_inspections_shop_unit_created")

    # Логи времени механиков (start/stop на labor-строках WO)
    _safe_create_index(shop_db.wo_time_logs, [("shop_id", ASCENDING), ("user_id", ASCENDING), ("stopped_at", ASCENDING)], name="idx_wo_time_logs_shop_user_open")
    _safe_create_index(shop_db.wo_time_logs, [("shop_id", ASCENDING), ("work_order_id", ASCENDING), ("labor_id", ASCENDING)], name="idx_wo_time_logs_shop_wo_labor")
    _safe_create_index(shop_db.wo_time_logs, [("shop_id", ASCENDING), ("started_at", DESCENDING)], name="idx_wo_time_logs_shop_started_desc")
    # Live-сигнатура списка WO: max(updated_at) по магазину (services/live_state)
    _safe_create_index(shop_db.wo_time_logs, [("shop_id", ASCENDING), ("updated_at", DESCENDING)], name="idx_wo_time_logs_shop_updated_desc")

    # Settings/reference collections used in lookups and pagination
    _safe_create_index(shop_db.labor_rates, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("name", ASCENDING)], name="idx_labor_rates_shop_active_name")
    _safe_create_index(shop_db.labor_rates, [("shop_id", ASCENDING), ("code", ASCENDING)], name="idx_labor_rates_shop_code")

    _safe_create_index(shop_db.parts_categories, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("name", ASCENDING)], name="idx_parts_categories_shop_active_name")
    _safe_create_index(shop_db.parts_locations, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("name", ASCENDING)], name="idx_parts_locations_shop_active_name")
    _safe_create_index(shop_db.parts_locations, [("shop_id", ASCENDING), ("parent_id", ASCENDING)], name="idx_parts_locations_shop_parent")

    # Раскладка остатков по локациям: одна строка на (part, location);
    # location_id=null («Unassigned») тоже уникален в рамках парта.
    _safe_create_index(
        shop_db.part_location_stock,
        [("shop_id", ASCENDING), ("part_id", ASCENDING), ("location_id", ASCENDING)],
        unique=True,
        name="uniq_part_location_stock_shop_part_location",
    )
    _safe_create_index(shop_db.part_location_stock, [("shop_id", ASCENDING), ("location_id", ASCENDING)], name="idx_part_location_stock_shop_location")

    # Журнал движений склада (append-only): история парта + отчёты по периоду.
    _safe_create_index(shop_db.inventory_movements, [("shop_id", ASCENDING), ("part_id", ASCENDING), ("created_at", DESCENDING)], name="idx_inventory_movements_shop_part_created_desc")
    _safe_create_index(shop_db.inventory_movements, [("shop_id", ASCENDING), ("created_at", DESCENDING)], name="idx_inventory_movements_shop_created_desc")

    # Инвентаризации (stocktakes) и их позиции.
    _safe_create_index(shop_db.stocktakes, [("shop_id", ASCENDING), ("status", ASCENDING), ("created_at", DESCENDING)], name="idx_stocktakes_shop_status_created_desc")
    _safe_create_index(
        shop_db.stocktake_items,
        [("stocktake_id", ASCENDING), ("part_id", ASCENDING), ("location_id", ASCENDING)],
        unique=True,
        name="uniq_stocktake_items_stocktake_part_location",
    )
    _safe_create_index(shop_db.stocktake_items, [("stocktake_id", ASCENDING), ("status", ASCENDING)], name="idx_stocktake_items_stocktake_status")
    _migrate_parts_pricing_rules(shop_db)
    _safe_create_index(shop_db.parts_pricing_rules, [("shop_id", ASCENDING)], name="idx_parts_pricing_rules_shop")
    _safe_create_index(
        shop_db.parts_pricing_rules,
        [("shop_id", ASCENDING), ("name", ASCENDING)],
        unique=True,
        name="uniq_parts_pricing_rules_shop_name",
    )

    _safe_create_index(shop_db.cores, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("part_id", ASCENDING)], name="idx_cores_shop_active_part")
    _safe_create_index(shop_db.cores, [("shop_id", ASCENDING), ("quantity", DESCENDING)], name="idx_cores_shop_quantity_desc")
    # Журнал возвратов ядер вендорам (вкладка Cores Returns).
    _safe_create_index(shop_db.core_returns, [("shop_id", ASCENDING), ("returned_at", DESCENDING)], name="idx_core_returns_shop_returned_desc")

    # Generic counters/settings collections used by parts/work-orders settings.
    _safe_create_index(shop_db.counters, [("_id", ASCENDING)], name="idx_counters_id")
    _safe_create_index(shop_db.settings, [("shop_id", ASCENDING)], name="idx_settings_shop")

    # Attachments (photos / PDFs stored as BSON Binary)
    _safe_create_index(shop_db.attachments, [("entity_type", ASCENDING), ("entity_id", ASCENDING), ("uploaded_at", DESCENDING)], name="idx_attachments_entity_type_id")
    _safe_create_index(shop_db.attachments, [("parent_id", ASCENDING)], name="idx_attachments_parent_id", sparse=True)

    # Calendar
    _safe_create_index(shop_db.calendar_events, [("shop_id", ASCENDING), ("start_time", ASCENDING)], name="idx_calendar_events_shop_start")
    _safe_create_index(shop_db.calendar_events, [("shop_id", ASCENDING), ("customer_id", ASCENDING), ("start_time", ASCENDING)], name="idx_calendar_events_shop_customer_start")
    _safe_create_index(shop_db.calendar_events, [("shop_id", ASCENDING), ("unit_id", ASCENDING), ("start_time", ASCENDING)], name="idx_calendar_events_shop_unit_start")
    # Записи, привязанные к WO (календарь ↔ work orders): unlink при удалении WO.
    _safe_create_index(shop_db.calendar_events, [("shop_id", ASCENDING), ("work_order_id", ASCENDING)], name="idx_calendar_events_shop_wo")
    # Записи механика (фильтр mechanic_id= в GET /calendar/api/events, отчёты):
    # бригада в mechanic_ids (multikey), старые записи — в mechanic_id.
    _safe_create_index(shop_db.calendar_events, [("shop_id", ASCENDING), ("mechanic_ids", ASCENDING), ("start_time", ASCENDING)], name="idx_calendar_events_shop_mechanics_start")
    _safe_create_index(shop_db.calendar_events, [("shop_id", ASCENDING), ("mechanic_id", ASCENDING), ("start_time", ASCENDING)], name="idx_calendar_events_shop_mechanic_start")
    _safe_create_index(shop_db.calendar_settings, [("key", ASCENDING)], unique=True, name="uniq_calendar_settings_key")

    # Work order presets
    _safe_create_index(shop_db.wo_presets, [("shop_id", ASCENDING), ("is_active", ASCENDING), ("name", ASCENDING)], name="idx_wo_presets_shop_active_name")

    # Core charge rules (one-per-shop config)
    _safe_create_index(shop_db.core_charge_rules, [("shop_id", ASCENDING)], name="idx_core_charge_rules_shop")

    # PDF design (one-per-shop config)
    _safe_create_index(shop_db.pdf_design, [("shop_id", ASCENDING)], name="idx_pdf_design_shop")

    # Shop-scoped settings collection (key-based)
    _safe_create_index(shop_db.shop_settings, [("key", ASCENDING)], unique=True, name="uniq_shop_settings_key")

    # Timezone / location lookup
    _safe_create_index(shop_db.timezone_location, [("shop_id", ASCENDING)], name="idx_timezone_location_shop")

    # Edit views WO (база трёхстороннего merge сохранений)
    ensure_wo_edit_views_indexes(shop_db)


# Edit views WO (services/edit_views.py) живут 14 дней.
# ВАЖНО: TTL не менять пересозданием индекса с другим expireAfterSeconds —
# create_index упадёт с IndexOptionsConflict (code 85), _safe_create_index
# пробросит ошибку, приложение не стартует и деплой откатится. Менять через
# collMod: db.runCommand({collMod: "wo_edit_views", index: {name:
# "ttl_wo_edit_views_created", expireAfterSeconds: <секунды>}}) на каждой
# shop-базе, потом поправить константу.
WO_EDIT_VIEWS_TTL_SECONDS = 14 * 24 * 3600


def ensure_wo_edit_views_indexes(shop_db):
    """
    Индексы wo_edit_views: легаси-поиск base (магазин, WO, пользователь,
    сессия устройства, канал — от новых к старым) и TTL по created_at.
    Зовётся и на старте (ensure_shop_collections_indexes), и при создании
    нового магазина (tenant/routes.py) — иначе у нового магазина TTL
    появился бы только после рестарта.
    """
    if shop_db is None:
        return
    _safe_create_index(
        shop_db.wo_edit_views,
        [
            ("shop_id", ASCENDING),
            ("work_order_id", ASCENDING),
            ("user_id", ASCENDING),
            ("sid", ASCENDING),
            ("channel", ASCENDING),
            ("created_at", DESCENDING),
        ],
        name="idx_wo_edit_views_lookup",
    )
    _safe_create_index(
        shop_db.wo_edit_views,
        [("created_at", ASCENDING)],
        expireAfterSeconds=WO_EDIT_VIEWS_TTL_SECONDS,
        name="ttl_wo_edit_views_created",
    )


def ensure_all_shop_databases_indexes(client, master_db):
    shops_cursor = master_db.shops.find(
        {
            "$or": [
                {"db_name": {"$exists": True, "$ne": None}},
                {"database": {"$exists": True, "$ne": None}},
                {"db": {"$exists": True, "$ne": None}},
                {"mongo_db": {"$exists": True, "$ne": None}},
                {"shop_db": {"$exists": True, "$ne": None}},
            ]
        },
        {"db_name": 1, "database": 1, "db": 1, "mongo_db": 1, "shop_db": 1},
    )

    seen = set()
    for shop in shops_cursor:
        db_name = (
            shop.get("db_name")
            or shop.get("database")
            or shop.get("db")
            or shop.get("mongo_db")
            or shop.get("shop_db")
        )
        if not db_name:
            continue
        db_name = str(db_name)
        if db_name in seen:
            continue
        seen.add(db_name)
        ensure_shop_collections_indexes(client[db_name])

def init_mongo(app):
    client = MongoClient(
        app.config["MONGO_URI"],
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        # Без socketTimeout запрос может висеть бесконечно, удерживая
        # gunicorn-воркер. 60s с запасом покрывает тяжёлые отчёты.
        socketTimeoutMS=60000,
        waitQueueTimeoutMS=10000,
        maxPoolSize=50,
        retryWrites=True,
    )
    app.extensions["mongo_client"] = client

    # fail fast if mongo not reachable
    client.admin.command("ping")

    from app.utils.mongo_tx import transactions_supported
    app.logger.info(
        "Mongo transactions: %s",
        "enabled (replica set)" if transactions_supported(client) else "disabled (standalone) — money flows run sequentially",
    )

    master_db = client[app.config["MASTER_DB_NAME"]]
    ensure_master_collections_indexes(master_db)
    ensure_all_shop_databases_indexes(client, master_db)
