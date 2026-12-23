/**
 * Календарь (вкладка, доступна всем с calendar.view — и механику): записи
 * одного дня доской по статусам, как «By status» на вебе. День выбирается
 * лентой недели, выпадающим месяцем или свайпом; фильтр «только мои».
 * Данные кэшируются по загруженным неделям.
 */
import AsyncStorage from "@react-native-async-storage/async-storage";
import Ionicons from "@expo/vector-icons/Ionicons";
import { useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import * as ScreenOrientation from "expo-screen-orientation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { ActivityIndicator, Platform, Pressable, StyleSheet, Text, View } from "react-native";
import { useSafeAreaInsets } from "react-native-safe-area-context";

import {
  DAY_LETTERS,
  DateRange,
  MONTHS,
  Mechanic,
  addDays,
  addMonths,
  dayKey,
  eventStart,
  isMine,
  makeColorOf,
  monthRange,
  rangeCovers,
  sameDay,
  startOfDay,
  startOfWeek,
  weekRange,
} from "@/components/calendar/dates";
import { EventDetailModal, EventFormModal, EventFormState } from "@/components/calendar/event-modals";
import { MonthPicker } from "@/components/calendar/month-picker";
import { StatusBoard } from "@/components/calendar/status-board";
import { useAuth, useHasPermission, useIsMechanic } from "@/context/auth";
import { useToast } from "@/context/toast";
import {
  ApiError,
  CalendarEvent,
  CalendarStatus,
  fetchCalendarEvents,
  fetchCalendarMechanics,
  fetchCalendarStatuses,
  fetchCalendarWoStates,
} from "@/lib/api";
import { useTheme } from "@/lib/theme";

const MINE_KEY = "roobico.calendar.mine";

export default function CalendarScreen() {
  const theme = useTheme();
  const toast = useToast();
  const router = useRouter();
  const insets = useSafeAreaInsets();
  const { session } = useAuth();
  const isMechanic = useIsMechanic();
  const canCreate = useHasPermission("calendar.create");
  const canEdit = useHasPermission("calendar.edit");
  const canDelete = useHasPermission("calendar.delete");
  // Механику тоже: из записи он стартует работу («Start work» — WO с привязкой).
  const canCreateWo = useHasPermission("work_orders.create");
  const userId = session?.user.id || "";
  // Диплинк / стенд скриншотов: /calendar?date=YYYY-MM-DD.
  const params = useLocalSearchParams<{ date?: string }>();

  const [prefsReady, setPrefsReady] = useState(false);
  const [selectedDay, setSelectedDay] = useState(() => startOfDay(new Date()));
  const [mine, setMine] = useState(false);
  const [mechanics, setMechanics] = useState<Mechanic[]>([]);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerMonth, setPickerMonth] = useState(() => startOfDay(new Date()));

  const [events, setEvents] = useState<CalendarEvent[]>([]);
  const [loadedRanges, setLoadedRanges] = useState<DateRange[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [statuses, setStatuses] = useState<CalendarStatus[]>([]);
  const [woStates, setWoStates] = useState<CalendarStatus[]>([]);
  const [formState, setFormState] = useState<EventFormState | null>(null);
  const [detailEvent, setDetailEvent] = useState<CalendarEvent | null>(null);
  const [nowTick, setNowTick] = useState(Date.now());
  const fetchSeq = useRef(0);

  // Фильтр «только мои» помним между запусками.
  useEffect(() => {
    (async () => {
      try {
        if ((await AsyncStorage.getItem(MINE_KEY)) === "1") setMine(true);
        const dm = /^(\d{4})-(\d{2})-(\d{2})$/.exec(params.date || "");
        if (dm) setSelectedDay(new Date(Number(dm[1]), Number(dm[2]) - 1, Number(dm[3])));
      } finally {
        setPrefsReady(true);
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  // Механики магазина — цвета бейджей на карточках (список редкий, грузим раз).
  useEffect(() => {
    fetchCalendarMechanics()
      .then((list) => setMechanics(list.map((m) => ({ id: String(m.id), name: m.name }))))
      .catch(() => setMechanics([]));
  }, []);
  const toggleMine = () => {
    setMine((m) => {
      AsyncStorage.setItem(MINE_KEY, m ? "0" : "1").catch(() => {});
      return !m;
    });
  };
  const today = startOfDay(new Date(nowTick));
  const range = useMemo<DateRange>(() => weekRange(selectedDay), [selectedDay]);
  // Для точек в выпадающем месяце подгружаем и его сетку.
  const pickerRange = useMemo<DateRange | null>(
    () => (pickerOpen ? monthRange(pickerMonth) : null),
    [pickerOpen, pickerMonth]
  );

  const isLoaded = useCallback(
    (r: DateRange) => loadedRanges.some((lr) => rangeCovers(lr, r)),
    [loadedRanges]
  );

  /** Загрузить диапазон (всегда целыми неделями) и влить в кэш. */
  const loadRange = useCallback(
    async (r: DateRange, opts: { force?: boolean; silent?: boolean } = {}) => {
      const start = startOfWeek(r.start);
      const end = addDays(startOfWeek(addDays(r.end, -1)), 7);
      const seq = ++fetchSeq.current;
      if (!opts.silent) setLoading(true);
      try {
        const [list, sts, wos] = await Promise.all([
          fetchCalendarEvents(start.toISOString(), end.toISOString()),
          statuses.length ? Promise.resolve(statuses) : fetchCalendarStatuses().catch(() => [] as CalendarStatus[]),
          woStates.length ? Promise.resolve(woStates) : fetchCalendarWoStates().catch(() => [] as CalendarStatus[]),
        ]);
        if (!statuses.length && sts.length) setStatuses(sts);
        if (!woStates.length && wos.length) setWoStates(wos);
        setEvents((prev) => {
          // Заменяем всё, что попадает в перезагруженный диапазон.
          const keep = prev.filter((e) => {
            const t = eventStart(e).getTime();
            return t < start.getTime() || t >= end.getTime();
          });
          const seen = new Set(keep.map((e) => e.id));
          return keep.concat(list.filter((e) => !seen.has(e.id)));
        });
        setLoadedRanges((prev) => (opts.force ? [{ start, end }] : prev.concat([{ start, end }])));
      } catch (e) {
        toast.show(e instanceof ApiError ? e.message : "Failed to load calendar.", "error");
      } finally {
        if (seq === fetchSeq.current) setLoading(false);
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [statuses.length, woStates.length]
  );

  // Неделя дня / сетка пикера не покрыта кэшем — догружаем.
  useEffect(() => {
    if (!prefsReady) return;
    if (!isLoaded(range)) loadRange(range);
  }, [prefsReady, range, isLoaded, loadRange]);
  useEffect(() => {
    if (pickerRange && !isLoaded(pickerRange)) loadRange(pickerRange, { silent: true });
  }, [pickerRange, isLoaded, loadRange]);

  /**
   * Перезагрузка текущего диапазона (после правок и при возврате на экран):
   * force оставляет в кэше только его, остальное догрузится при навигации.
   * Кэш заранее не сбрасываем — иначе эффект догрузки выстрелит вторым
   * параллельным запросом за тем же диапазоном.
   */
  const reload = useCallback(
    (silent = true) => loadRange(range, { force: true, silent }),
    [loadRange, range]
  );

  // Первый заход грузит эффект догрузки (со спиннером); тут — только
  // повторные возвраты на вкладку.
  const firstFocus = useRef(true);
  useFocusEffect(
    useCallback(() => {
      if (prefsReady) {
        if (firstFocus.current) firstFocus.current = false;
        else reload(true);
      }
      const t = setInterval(() => setNowTick(Date.now()), 60_000);
      return () => clearInterval(t);
      // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [prefsReady])
  );

  // Вращать экран можно только в календаре: в landscape колонки доски встают
  // рядом. Остальное приложение — портрет (лок в корневом layout).
  useFocusEffect(
    useCallback(() => {
      if (Platform.OS === "web") return undefined;
      ScreenOrientation.unlockAsync().catch(() => {});
      return () => {
        ScreenOrientation.lockAsync(ScreenOrientation.OrientationLock.PORTRAIT_UP).catch(() => {});
      };
    }, [])
  );

  const onRefresh = async () => {
    setRefreshing(true);
    try {
      await reload(true);
    } finally {
      setRefreshing(false);
    }
  };

  const colorOf = useMemo(() => makeColorOf(statuses, woStates), [statuses, woStates]);

  const visibleEvents = useMemo(
    () => events.filter((e) => e.start_time && (!mine || isMine(e, userId))),
    [events, mine, userId]
  );
  const dayEvents = useMemo(
    () => visibleEvents.filter((e) => sameDay(eventStart(e), selectedDay)),
    [visibleEvents, selectedDay]
  );
  const eventDays = useMemo(() => {
    const s = new Set<string>();
    for (const e of visibleEvents) s.add(dayKey(eventStart(e)));
    return s;
  }, [visibleEvents]);

  const openCreate = () => {
    const startMin = sameDay(selectedDay, today) ? Math.min(23, new Date().getHours() + 1) * 60 : 9 * 60;
    setFormState({ mode: "create", date: selectedDay, startMin, endMin: Math.min(24 * 60, startMin + 60) });
  };
  const openWorkOrder = (id: string) => {
    setDetailEvent(null);
    router.push({ pathname: "/work-order/[id]", params: { id } });
  };
  const createWorkOrderFrom = (ev: CalendarEvent) => {
    setDetailEvent(null);
    // Заметка записи — непустой title, отличный от имени клиента (так
    // календарь заполняет title, когда ничего не написали): то же правило,
    // что у сервера (appointment_note).
    const title = (ev.title || "").trim();
    const note = title && title !== (ev.customer_label || "").trim() ? title : "";
    router.push({
      pathname: "/work-order-form",
      params: {
        customerId: ev.customer_id || "",
        // У механика нет customers.view — имя клиента форма берёт отсюда.
        customerLabel: ev.customer_label || "",
        unitId: ev.unit_id || "",
        calendarEventId: ev.id,
        // Пресеты записи офис применяет в форме сам; механику работы из
        // записи собирает сервер при создании WO с calendar_event_id.
        presetIds: (ev.presets || []).map((p) => String(p.id || "")).filter(Boolean).join(","),
        note,
      },
    });
  };

  const title = `${MONTHS[selectedDay.getMonth()]} ${selectedDay.getFullYear()}`;
  const initialLoading = loading && !loadedRanges.length;

  return (
    // В landscape вырез/скругления по бокам — отступы по insets.
    <View style={{ flex: 1, backgroundColor: theme.bg, paddingLeft: insets.left, paddingRight: insets.right }}>
      {/* Шапка в стиле Google Calendar */}
      <View
        style={[
          styles.header,
          { paddingTop: insets.top + 6, backgroundColor: theme.surface, borderBottomColor: theme.border },
        ]}
      >
        <Pressable
          onPress={() => {
            setPickerMonth(selectedDay);
            setPickerOpen((o) => !o);
          }}
          style={styles.titleBtn}
          hitSlop={6}
        >
          <Text style={[styles.title, { color: theme.text }]} numberOfLines={1}>
            {title}
          </Text>
          <Ionicons name={pickerOpen ? "chevron-up" : "chevron-down"} size={16} color={theme.muted} />
          {loading && !initialLoading ? <ActivityIndicator size="small" color={theme.primary} /> : null}
        </Pressable>
        <Pressable onPress={toggleMine} hitSlop={8} style={styles.headerBtn}>
          <Ionicons name={mine ? "person" : "person-outline"} size={21} color={mine ? theme.primary : theme.text} />
        </Pressable>
        <Pressable onPress={() => setSelectedDay(today)} hitSlop={8} style={styles.headerBtn}>
          <View style={[styles.todayIcon, { borderColor: theme.text }]}>
            <Text style={{ color: theme.text, fontSize: 10, fontWeight: "800", lineHeight: 12 }}>{today.getDate()}</Text>
          </View>
        </Pressable>
        {isMechanic ? (
          <Pressable onPress={() => router.push("/settings")} hitSlop={8} style={styles.headerBtn}>
            <Ionicons name="settings-outline" size={21} color={theme.muted} />
          </Pressable>
        ) : null}
      </View>

      {/* Лента недели */}
      <View style={[styles.weekStrip, { borderBottomColor: theme.border, backgroundColor: theme.surface }]}>
        <Pressable onPress={() => setSelectedDay((d) => addDays(d, -7))} hitSlop={8}>
          <Ionicons name="chevron-back" size={20} color={theme.muted} />
        </Pressable>
        {Array.from({ length: 7 }, (_, i) => addDays(startOfWeek(selectedDay), i)).map((day, i) => {
          const selected = sameDay(day, selectedDay);
          const isToday = sameDay(day, today);
          const has = eventDays.has(dayKey(day));
          return (
            <Pressable key={i} style={styles.dayChip} onPress={() => setSelectedDay(day)}>
              <Text style={{ color: isToday ? theme.primary : theme.muted, fontSize: 11, fontWeight: "600" }}>
                {DAY_LETTERS[i]}
              </Text>
              <View
                style={[
                  styles.dayNum,
                  selected && { backgroundColor: theme.primary },
                  !selected && isToday && { borderWidth: 1.5, borderColor: theme.primary },
                ]}
              >
                <Text
                  style={{
                    color: selected ? "#fff" : isToday ? theme.primary : theme.text,
                    fontWeight: isToday || selected ? "800" : "500",
                    fontSize: 15,
                  }}
                >
                  {day.getDate()}
                </Text>
              </View>
              <View style={[styles.dot, { backgroundColor: has ? theme.primary : "transparent" }]} />
            </Pressable>
          );
        })}
        <Pressable onPress={() => setSelectedDay((d) => addDays(d, 7))} hitSlop={8}>
          <Ionicons name="chevron-forward" size={20} color={theme.muted} />
        </Pressable>
      </View>

      <View style={{ flex: 1 }}>
        {initialLoading ? (
          <ActivityIndicator color={theme.primary} size="large" style={{ marginTop: 48 }} />
        ) : (
          <StatusBoard
            events={dayEvents}
            statuses={statuses}
            mechanics={mechanics}
            colorOf={colorOf}
            refreshing={refreshing}
            onRefresh={onRefresh}
            onPressEvent={setDetailEvent}
            onSwipe={(dir) => setSelectedDay((d) => addDays(d, dir))}
          />
        )}

        {pickerOpen ? (
          <MonthPicker
            month={pickerMonth}
            selected={selectedDay}
            eventDays={eventDays}
            onSelect={(day) => {
              setSelectedDay(day);
              setPickerOpen(false);
            }}
            onChangeMonth={(dir) => setPickerMonth((m) => addMonths(m, dir))}
            onClose={() => setPickerOpen(false)}
          />
        ) : null}
      </View>

      {/* FAB */}
      {canCreate ? (
        <Pressable
          style={[styles.fab, { backgroundColor: theme.primary }]}
          onPress={openCreate}
        >
          <Ionicons name="add" size={28} color="#fff" />
        </Pressable>
      ) : null}

      <EventFormModal
        state={formState}
        statuses={statuses}
        onClose={() => setFormState(null)}
        onDone={() => {
          setFormState(null);
          reload(true);
        }}
      />

      <EventDetailModal
        event={detailEvent}
        statuses={statuses}
        woStates={woStates}
        colorOf={colorOf}
        canEdit={canEdit}
        canDelete={canDelete}
        canCreateWorkOrder={canCreateWo}
        isMechanic={isMechanic}
        onClose={() => setDetailEvent(null)}
        onChanged={() => {
          setDetailEvent(null);
          reload(true);
        }}
        onEdit={(ev) => {
          setDetailEvent(null);
          setFormState({ mode: "edit", event: ev });
        }}
        onOpenWorkOrder={openWorkOrder}
        onCreateWorkOrder={createWorkOrderFrom}
      />
    </View>
  );
}

const styles = StyleSheet.create({
  header: {
    flexDirection: "row",
    alignItems: "center",
    paddingHorizontal: 6,
    paddingBottom: 8,
    borderBottomWidth: 1,
    gap: 2,
  },
  headerBtn: { padding: 8 },
  titleBtn: { flex: 1, flexDirection: "row", alignItems: "center", gap: 4, paddingHorizontal: 8, paddingVertical: 6 },
  title: { fontSize: 19, fontWeight: "700" },
  todayIcon: {
    width: 22,
    height: 22,
    borderWidth: 2,
    borderRadius: 5,
    alignItems: "center",
    justifyContent: "flex-end",
    paddingBottom: 1,
  },
  weekStrip: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "space-between",
    paddingHorizontal: 8,
    paddingVertical: 6,
    borderBottomWidth: 1,
  },
  dayChip: { alignItems: "center", gap: 2, width: 36 },
  dayNum: { width: 32, height: 32, borderRadius: 16, alignItems: "center", justifyContent: "center" },
  dot: { width: 4, height: 4, borderRadius: 2 },
  fab: {
    position: "absolute",
    right: 20,
    bottom: 24,
    width: 56,
    height: 56,
    borderRadius: 16,
    alignItems: "center",
    justifyContent: "center",
    elevation: 6,
    shadowColor: "#000",
    shadowOpacity: 0.3,
    shadowRadius: 6,
    shadowOffset: { width: 0, height: 3 },
  },
});
