# Roobico Mobile — план до паритета с вебом

Expo SDK 54 (ровно под Expo Go пользователя; поднимем, когда обновится стор),
TypeScript, expo-router, `mobile/` монорепы. Бэкенд — тот же Flask:
существующие JSON-API + тонкие `/api/mobile/*` там, где веб рендерит HTML.

## Принципы

- **Бэкенд не дублируем**: mobile-эндпоинты — тонкие обёртки над сервисным
  слоем (`services/`), как уже сделано для списков. Каждый новый эндпоинт —
  с тестом в `tests/test_mobile_api.py`.
- **Права**: те же `permission_required`, что и в вебе; UI прячет действия
  по `session.permissions`.
- **Один список — один компонент**: `list-screen.tsx` переиспользуется везде.
- Деньги/даты форматируются как в вебе (UTC в базе, таймзона магазина).

## Статус

**v0, v1 и v2 готовы** (2026-07-03): логин/магазины, дашборд, все списки и
деталки (WO/customer/unit/vendor/part+history), платежи (запись/удаление/
mark paid/unpaid), CRUD клиентов/юнитов (VIN-декодер)/вендоров, вкладки
Payments/Estimates, **полный WO-редактор** (создание/правка: клиент/юнит,
лейборы, поиск запчастей с автоценой по прайсинг-матрице, пресеты,
issue description + AI-полировка, серверный расчёт тоталов+налога,
списание/возврат склада), удаление WO, отправка на утверждение клиенту.

**Из v3 готово**: parts orders полный цикл (список — вкладка Orders в Parts,
деталка, создание с поиском запчастей, receive/unreceive с движением склада,
оплата), календарь (неделя по дням, создание записи: клиент/юнит/механик/время).

**v3 готово**: календарь в Google-стиле (лента недели, таймлайн дня с
часовой сеткой и цветными блоками, линия «сейчас», создание тапом/FAB,
деталка со сменой статуса и удалением), отчёты (все 7 standard-отчётов:
generic-рендер summary+таблица с пресетами дат), email WO (PDF письмом),
вложения с камеры/галереи (общий блок на WO и юните, удаление лонг-тапом).

**Из v4 готово**: AI-скан инвойса камерой/из галереи (заполняет вендора и
позиции заказа), AI-распознавание бумажного WO камерой (лейборы + запчасти,
топ-кандидат из каталога, нераспознанные — one-time строки), глобальный
поиск (в More: результаты по всем сущностям с переходом в деталки).

**VIN-скан готов** (2026-09-01): кнопка «Scan VIN» на экране нового WO
(и иконка на форме юнита) — expo-camera читает VIN-баркод (Code 39/128,
DataMatrix, QR, PDF417) живьём: навёл — подхватилось, без кнопок. Резолв —
`POST /api/mobile/vin/resolve`: юнит найден → клиент+юнит подставляются
сразу; VIN на нескольких компаниях → выбор; юнита нет → автосоздание под
системным клиентом «NEW Customer» (is_system, не деактивируется; офис потом
переносит WO кнопкой Transfer). Тесты — `tests/test_vin_scan.py`.

**Push-уведомления готовы** (2026-08-05): офисным ролям приходит пуш, когда
механик берёт WO в работу и когда помечает Done (только WO-уровень, не
таймеры строк). Токены — master.push_tokens (регистрация после логина через
`POST /api/mobile/push-token`, снятие при logout), отправка — Expo Push API
в фоне (`app/utils/push_notifications.py`), события —
`work_orders/services/push_events.py` (старт таймера + сохранения механика
в вебе и mobile). Тап по пушу открывает WO (с переключением магазина).
В Expo Go remote push не работает (SDK 53+) — проверять в TestFlight-сборке.

**Календарь — только доска по статусам** (2026-12-23, решение владельца):
один день, колонки Scheduled / In progress / Completed, как «By status» на
вебе; на телефоне друг под другом, от 700 px — рядом
(`src/components/calendar/status-board.tsx`). Schedule / Day / 3 Day / Week /
Month, дорожки механиков и pinch-zoom удалены — ниже по тексту они описаны
как история. Форма записи, деталка, «Start work», «только мои», поворот
экрана остались.

**Парт-ордеры построчно** (2026-12-23): Parts → Orders → Confirmed / Not
confirmed / All parts (`GET /api/mobile/parts_orders?state=`,
`GET /api/mobile/parts_order_lines`); на строке Create part и Add to supply
(`POST /parts/api/orders/<id>/lines/add-part`, `…/lines/to-supply`), в заказе
из почты — Confirm / Reject. Логика строк —
`app/blueprints/parts/services/order_lines.py`.

**Календарь v2 готов** (2026-11-02): отдельная вкладка для всех с
`calendar.view` — механик тоже (таб-бар у механика показывается, когда
вкладок две). Виды как в Google Calendar: Schedule / Day / 3 Day / Week /
Month, выпадающий месяц по тапу на заголовок, свайпы, фильтр «только мои»
(AsyncStorage), WO-блоки с сервера (`include_work_orders=1`: сессии
таймеров + полоса «не расписанных» WO), деталка с Open work order,
создание/редактирование записи с выбором времени чипами, «Create work
order» из записи с привязкой (`calendarEventId` → PUT work_order_id).
Код — `src/components/calendar/*`, экран — `src/app/(tabs)/calendar.tsx`.
2026-11-03: дорожки механиков в Day / 3 Day / Week (как «By mechanic» на
вебе, пустые дни тоже; палитра/инициалы — те же), ширины в px с
горизонтальным скроллом (шапка синхронизирована, колонка времени стоит),
тап в дорожке подставляет механика в форму, переключатель в меню видов.
Дата в форме — только текст (день = тап по сетке); несколько механиков на
запись (`mechanic_ids`/`mechanics`, сервер хранит список + legacy первый);
механику — «Start work» из записи (POST WO с `calendar_event_id`, сервер
линкует даже при 409 «юнит уже в работе»); статус привязанной записи
следует за WO (`sync_linked_appointments_status`: таймер / сохранение /
Done механика, линковка). Week всегда целиком на экране (дорожки — только
если влезают, ≥28px), поворот экрана разрешён только на календаре
(`expo-screen-orientation`: unlock на фокусе вкладки, портрет — в корне;
`app.json` orientation=default). Pinch-zoom сетки (RNGH `Gesture.Pinch` +
`onTouchesMove` по осям): вертикально — высота часа 36–160px с якорем
под пальцами, горизонтально — множитель ширины дня ×1–4 (3 Day / Week);
хранится в `roobico.calendar.zoom`, «Reset zoom» в меню видов.
2026-11-03 (вечер): запись календаря и WO синхронизированы полностью.
«Start work» механика: сервер сам собирает WO из записи
(`work_orders/services/appointment_prefill.py`: по одной работе на пресет
с часами/ценами из `build_mechanic_labors_payload`, вся бригада в
`assigned_mechanics` с ровным сплитом, заметка записи →
`issue_description` первой работы); офисная форма подставляет пресеты и
заметку сама (`presetIds`/`note` в параметрах `work-order-form`),
`issueOpen` раскрыт для работ с заметкой. Деталка WO получает
`appointments` → карточка «Scheduled». В привязанной записи клиент/юнит
не редактируются (сервер отвечает 409), статусы In progress/Completed
следуют за WO. Сервер: `sync_linked_appointments_status` на всех путях
смены состояния WO (статус/подтверждение/платежи/трансфер/тайм-логи),
откат на `scheduled` при возврате WO в open,
`refresh_linked_appointments_identity`, `follow_wo_mechanics`
(перестановка механика в WO двигает будущие записи), обратная связь
drag → `assigned_mechanics`; веб опрашивает
`/calendar/api/live_signature` каждые 15 с.
Мобилка: форма WO из записи работает и у механика без customers.view (имя клиента — параметр `customerLabel`, юниты — `/work_orders/api/units`); пресеты офиса строит `buildLaborFromPreset`, деталка WO рисует карточку Scheduled по `appointments`.
2026-11-03 (парты): минимальный остаток и единица измерения. `GET
/api/mobile/parts` отдаёт `unit` / `unit_short` / `unit_label`,
`min_stock_enabled` / `min_stock`, `stock_state` (below / near / null) и
`counts: {below, near}` (near включает below — как и фильтр); параметр
`stock_level=below|near` снимает ограничение `in_stock > 0`. В приложении:
чипы All / Below min / Near min под поиском на вкладке Stock (число в чипе
= сколько строк он покажет; выбор хранится в `roobico.parts.stockLevel`,
смена чипа перемонтирует список), бейджи Below min / Near min и остаток с
единицей («12 gal», «×12» для штук — `stockQty` / `stockLabel` в
`api.ts`), в деталке парта строки Unit of measure / Minimum stock
(`GET /parts/api/<id>` отдаёт `unit_of_measure`, `unit_label`,
`stock_state`). Формы парта в мобилке нет (сервер при отсутствии ключей в
payload обновления сохраняет прежние значения); единица строки WO
(`unit` / `unit_short` в payload) на экранах WO пока не показывается.
2026-11-07 (календарь переписан с нуля, веб + сервер): календарь — только
записи (`calendar_events`). `GET /calendar/api/events` больше не отдаёт
виртуальные блоки WO (полей `unscheduled` / `superseded` / `worked` /
`running` / `source` нет; `include_work_orders=1` принимается и
игнорируется), занятость механика не проверяется (409 `conflict_message`
не бывает — пересечения разрешены), `follow_wo_mechanics` и обратная
связь drag → `assigned_mechanics` удалены (календарь в WO не пишет,
переназначение в WO записи не двигает), статусы записей не откатываются
на `scheduled` при возврате WO в open, `/calendar/api/live_signature`
удалён (веб перезапрашивает события каждые 30 с). Пути и поля, которые
читает приложение (`id`, `title`, `start_time`, `end_time`, `status`,
`customer_*`, `unit_*`, `mechanics`, `mechanic_ids`, `mechanic_id`,
`mechanic_name`, `presets`, `note`, `work_order_id`, `wo_number`,
`wo_state`, `labor_summary`), не изменились; смена клиента/юнита у
привязанной записи отвечает 400 с текстом (раньше 409). Новое:
`GET/PUT /calendar/api/settings` (статусы + рабочие часы сетки
`start_hour` / `end_hour`), `GET /calendar/api/work_orders/<id>/snapshot`
(предзаполнение записи из WO). В мобилке ветки `event.unscheduled` /
`superseded` и strip «Not scheduled» стали мёртвым кодом — можно убрать.

Осталось: AVIR (годовая инспекция), chart в отчётах,
labor-scope авторизация, выбор кандидатов при AI-скане (сейчас топ-1).

## v0 (готово)

- [x] Логин (cookie-сессия + CSRF), настройка сервера, auth-гард
- [x] Табы: Dashboard / Work Orders / Customers / Parts / More
- [x] Списки WO, Customers, Parts, Vendors: поиск, пагинация, refresh
- [x] Dashboard: метрики периода с пресетами дат
- [x] Settings: переключение магазина, аккаунт, logout
- [x] Бэкенд: `/api/mobile/{login,session,logout,active-shop,work_orders,customers,vendors,parts}` + 7 тестов

## v1 — Просмотр и деньги (WO details, платежи, детали сущностей)

Цель: из приложения можно открыть любой WO/клиента/юнит/запчасть,
посмотреть всё и принять оплату.

**Экраны:**
- [ ] WO details (read): шапка (клиент/юнит/статус/даты), лейборы с
  запчастями, тоталы (labor/parts/tax/misc/core/grand), баланс
- [ ] Платежи WO: список, записать платёж (сумма/метод/заметка/дата),
  удалить платёж, mark paid → флоу как в вебе (баланс, overpayment)
- [ ] Список Payments и Estimates как отдельные вкладки/фильтры в Work Orders
- [ ] Customer details: карточка + вкладки (WOs, Units, Payments, Estimates),
  баланс, кнопка Portal Link
- [ ] Unit details (read): данные юнита, WO юнита, годовая инспекция
- [ ] Part details: карточка, история (`/parts/api/<id>/history`)
- [ ] Vendor details: карточка + part orders вендора
  (`/vendors/api/<id>/part-orders` — уже JSON)

**Бэкенд добавить** (тонкие, поверх сервисов):
- [ ] `GET /api/mobile/work_orders/<id>` — полная деталка WO
  (reuse pdf_contexts/common сервисы)
- [ ] `GET /api/mobile/customers/<id>` — деталка + units
- [ ] `GET /api/mobile/units/<id>` — деталка юнита + WOs
- [ ] Реюз существующих: `POST /work_orders/api/work_orders/<id>/payment`,
  `POST /work_orders/api/payments/<id>/delete`, `GET .../payments`,
  `GET /work_orders/api/estimates`, `/customers/api/balances`,
  `/portal/api/customers/<id>/send-link` — работают с cookie+CSRF как есть

**Инфраструктура:**
- [ ] Тост-система (успех/ошибка) вместо Alert
- [ ] Формы: числовой инпут денег, дата-пикер (@react-native-community/datetimepicker)
- [ ] Деталка открывается тапом по карточке списка (router push с id)

## v2 — Создание и редактирование

Цель: создать WO с запчастями в поле, завести клиента/юнит/вендора/запчасть.

- [ ] Create/Edit Customer (контакты, taxable, pricing scale, labor rate)
- [ ] Create/Edit Unit + VIN-декодер (`/work_orders/api/vin` готов)
- [ ] Create/Edit Vendor
- [ ] Create/Edit Part (без misc-конструктора в первой итерации)
- [ ] Create WO: выбор клиента/юнита, лейборы (описание/часы/rate),
  поиск запчастей (`/work_orders/api/parts/search` готов), пресеты
  (`/work_orders/api/presets` готов), тоталы с налогом — расчёт на бэке
- [ ] Edit WO + Save In Progress / Complete (reuse `/update` — уже JSON,
  диф инвентаря на бэке готов)
- [ ] Delete WO (возврат запчастей — готов)
- [ ] Estimates: создать, конвертировать в WO

**Бэкенд:** create/update у customers/vendors/parts уже JSON
(`/customers/api/*`, `/vendors/api/*`, `/parts/api/*`); create WO — форма
(form-data) → добавить JSON-вариант `POST /api/mobile/work_orders` поверх
той же логики (вынести парсинг формы из route в сервис).

## v3 — Календарь, отчёты, вложения, PDF

- [x] Calendar: доска по статусам на день, создание/редактирование записи
  (все `/calendar/api/*` уже JSON: events, customers, units, presets,
  mechanics, statuses)
- [ ] Reports: standard-отчёты таблицей (`/reports/api/standard/<key>`
  готов), пресеты дат; график — react-native-svg (по данным API)
- [ ] Timecard/Salary — таблица
- [ ] Audit journal — список (нужен `GET /api/mobile/audit` или JSON-вариант)
- [ ] Вложения: просмотр списка/фото; загрузка с камеры/галереи
  (expo-image-picker) через существующий attachments API
- [ ] WO PDF: скачать/поделиться (expo-sharing), отправить клиенту email
  (`/send-email` готов), отправить авторизацию (`/send-authorization` готов)

## v4 — Продвинутое

- [ ] AI: сфотографировать бумажный WO → распознать
  (`/work_orders/api/parse-handwritten` готов — идеальный мобильный сценарий)
- [ ] AI-скан инвойса в parts order (`/parts/api/orders/parse-invoice` готов)
- [ ] Parts Orders полный цикл: создать заказ, receive/unreceive, оплата,
  cores (все `/parts/api/orders/*` уже JSON)
- [ ] Annual inspection (AVIR): создать с юнита, PDF
- [ ] Settings-подмножество: presets (CRUD готов JSON), users (просмотр),
  labor rates / tax (просмотр)
- [ ] Push-уведомления (expo-notifications + бэкенд-рассылка: новая
  авторизация от клиента, платёж)
- [ ] Global search (`/api/global-search` готов) — поиск из шапки

## Вне скоупа мобилки (остаётся в вебе)

Import/Export (не работает и в вебе), PDF-дизайнер, roles-матрица
редактирование, integrations (uAttend), billing/Stripe, admin panel,
организация/workflows.

## Технический долг мобилки

- [ ] Вернуться на актуальный SDK, когда Expo Go в сторе пользователя
  обновится (сейчас 54); либо перейти на development build (EAS) и
  отвязаться от Expo Go
- [ ] EAS build профили (dev/preview/production) + иконка/сплэш Roobico
- [ ] Обработка истечения сессии (401 → экран логина) — глобально в api.ts
- [ ] E2E-смоук (maestro) по основным флоу
