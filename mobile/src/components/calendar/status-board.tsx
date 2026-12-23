/**
 * Доска «по статусам» — единственный вид календаря в приложении, тот же, что
 * «By status» на вебе: один день, колонки Scheduled / In progress / Completed.
 * На телефоне колонки идут одна под другой, на планшете — рядом.
 */
import Ionicons from "@expo/vector-icons/Ionicons";
import { useState } from "react";
import { Pressable, RefreshControl, ScrollView, StyleSheet, Text, View, useWindowDimensions } from "react-native";

import { CalendarEvent, CalendarStatus } from "@/lib/api";
import { useTheme } from "@/lib/theme";

import {
  BOARD_COLUMNS,
  Mechanic,
  boardColumnOf,
  byStart,
  eventEnd,
  eventMechanics,
  eventStart,
  fmtDuration,
  fmtTime,
  mechanicColor,
  mechanicInitials,
  textOn,
} from "./dates";
import { useSwipe } from "./swipe";

/** С этой ширины три колонки помещаются рядом. */
const WIDE_FROM = 700;

const COLUMN_LABELS = { scheduled: "Scheduled", in_progress: "In progress", completed: "Completed" };

interface Props {
  /** Записи выбранного дня. */
  events: CalendarEvent[];
  statuses: CalendarStatus[];
  mechanics: Mechanic[];
  colorOf: (ev: CalendarEvent) => string;
  refreshing: boolean;
  onRefresh: () => void;
  onPressEvent: (ev: CalendarEvent) => void;
  /** Свайп влево / вправо — следующий / предыдущий день. */
  onSwipe: (dir: 1 | -1) => void;
}

export function StatusBoard({
  events,
  statuses,
  mechanics,
  colorOf,
  refreshing,
  onRefresh,
  onPressEvent,
  onSwipe,
}: Props) {
  const theme = useTheme();
  const wide = useWindowDimensions().width >= WIDE_FROM;
  const pan = useSwipe(onSwipe);
  const [showCancelled, setShowCancelled] = useState(false);

  const sorted = [...events].sort(byStart);
  const cancelled = sorted.filter((ev) => boardColumnOf(ev) === null);
  const labelOf = (key: string) => statuses.find((s) => s.key === key)?.label;

  const card = (ev: CalendarEvent, column: string) => (
    <EventCard
      key={ev.id}
      ev={ev}
      color={colorOf(ev)}
      // Confirmed и свои статусы магазина делят первую колонку — подписываем, какой это.
      statusLabel={ev.status === column ? "" : labelOf(ev.status) || ev.status}
      mechanics={mechanics}
      onPress={() => onPressEvent(ev)}
    />
  );

  return (
    <View style={{ flex: 1 }} {...pan}>
      <ScrollView
        contentContainerStyle={styles.content}
        refreshControl={<RefreshControl refreshing={refreshing} onRefresh={onRefresh} tintColor={theme.primary} />}
      >
        <View style={wide ? styles.columnsWide : styles.columns}>
          {BOARD_COLUMNS.map((key) => {
            const items = sorted.filter((ev) => boardColumnOf(ev) === key);
            const color = statuses.find((s) => s.key === key)?.color || theme.muted;
            return (
              <View
                key={key}
                style={[
                  styles.column,
                  wide && { flex: 1 },
                  { backgroundColor: theme.surfaceSoft, borderColor: theme.border, borderTopColor: color },
                ]}
              >
                <View style={styles.columnHead}>
                  <Text style={[styles.columnTitle, { color: theme.text }]}>{labelOf(key) || COLUMN_LABELS[key]}</Text>
                  <View style={[styles.count, { backgroundColor: theme.border }]}>
                    <Text style={{ color: theme.text, fontSize: 12, fontWeight: "700" }}>{items.length}</Text>
                  </View>
                </View>
                {items.length ? (
                  items.map((ev) => card(ev, key))
                ) : (
                  <Text style={[styles.empty, { color: theme.muted }]}>No appointments</Text>
                )}
              </View>
            );
          })}
        </View>

        {cancelled.length ? (
          <View style={{ marginTop: 12 }}>
            <Pressable
              style={styles.cancelledToggle}
              onPress={() => setShowCancelled((v) => !v)}
              accessibilityRole="button"
              accessibilityState={{ expanded: showCancelled }}
            >
              <Text style={{ color: theme.muted, fontSize: 13, fontWeight: "600" }}>Cancelled ({cancelled.length})</Text>
              <Ionicons name={showCancelled ? "chevron-up" : "chevron-down"} size={16} color={theme.muted} />
            </Pressable>
            {showCancelled ? cancelled.map((ev) => card(ev, "cancelled")) : null}
          </View>
        ) : null}
      </ScrollView>
    </View>
  );
}

function EventCard({
  ev,
  color,
  statusLabel,
  mechanics,
  onPress,
}: {
  ev: CalendarEvent;
  color: string;
  statusLabel: string;
  mechanics: Mechanic[];
  onPress: () => void;
}) {
  const theme = useTheme();
  const title = ev.title || ev.customer_label || "Appointment";
  const crew = eventMechanics(ev);
  const worked = (ev.worked || []).filter((w) => w.seconds > 0 || w.running);
  return (
    <Pressable
      onPress={onPress}
      style={[styles.card, { backgroundColor: theme.surface, borderColor: theme.border, borderLeftColor: color }]}
    >
      <View style={styles.cardHead}>
        <Text style={{ color: theme.muted, fontSize: 13, fontWeight: "600" }}>
          {fmtTime(eventStart(ev))} – {fmtTime(eventEnd(ev))}
        </Text>
        {statusLabel ? (
          <View style={[styles.chip, { backgroundColor: color }]}>
            <Text style={{ color: textOn(color), fontSize: 11, fontWeight: "700" }}>{statusLabel}</Text>
          </View>
        ) : null}
        {ev.work_order_id ? (
          <View style={[styles.chip, { backgroundColor: theme.border }]}>
            <Text style={{ color: theme.text, fontSize: 11, fontWeight: "700" }}>WO #{ev.wo_number ?? "?"}</Text>
          </View>
        ) : null}
      </View>
      <Text style={[styles.cardTitle, { color: theme.text }]} numberOfLines={3}>
        {title}
      </Text>
      {ev.customer_label && ev.customer_label !== title ? (
        <Text style={[styles.cardSub, { color: theme.muted }]} numberOfLines={1}>
          {ev.customer_label}
        </Text>
      ) : null}
      {ev.unit_label ? (
        <Text style={[styles.cardSub, { color: theme.muted }]} numberOfLines={1}>
          {ev.unit_label}
        </Text>
      ) : null}
      {crew.length ? (
        <View style={styles.crew}>
          {crew.map((m) => {
            const mechColor = mechanicColor(m.id, mechanics);
            return (
              <View key={m.id} style={styles.crewItem}>
                <View style={[styles.initials, { backgroundColor: mechColor }]}>
                  <Text style={{ color: textOn(mechColor), fontSize: 10, fontWeight: "800" }}>
                    {mechanicInitials(m.name)}
                  </Text>
                </View>
                <Text style={{ color: theme.text, fontSize: 13 }}>{m.name}</Text>
              </View>
            );
          })}
        </View>
      ) : (
        <Text style={[styles.cardSub, { color: theme.muted, fontStyle: "italic" }]}>Unassigned</Text>
      )}
      {worked.length ? (
        <Text style={[styles.cardSub, { color: theme.muted }]}>
          {worked.map((w) => `${w.name} ${fmtDuration(w.seconds)}${w.running ? " ▶" : ""}`).join(", ")}
        </Text>
      ) : null}
    </Pressable>
  );
}

const styles = StyleSheet.create({
  // Снизу место под круглую кнопку «+».
  content: { padding: 12, paddingBottom: 96 },
  columns: { gap: 12 },
  columnsWide: { flexDirection: "row", alignItems: "flex-start", gap: 12 },
  column: { borderWidth: 1, borderTopWidth: 3, borderRadius: 12, padding: 10, gap: 8 },
  columnHead: { flexDirection: "row", alignItems: "center", gap: 8 },
  columnTitle: { fontSize: 15, fontWeight: "800", flexShrink: 1 },
  count: { borderRadius: 999, minWidth: 24, paddingHorizontal: 7, paddingVertical: 2, alignItems: "center" },
  empty: { fontSize: 13, paddingVertical: 6 },
  card: { borderWidth: 1, borderLeftWidth: 4, borderRadius: 10, padding: 10, gap: 3 },
  cardHead: { flexDirection: "row", flexWrap: "wrap", alignItems: "center", gap: 6 },
  cardTitle: { fontSize: 15, fontWeight: "700" },
  cardSub: { fontSize: 13 },
  chip: { borderRadius: 999, paddingHorizontal: 8, paddingVertical: 2 },
  crew: { flexDirection: "row", flexWrap: "wrap", gap: 10, marginTop: 2 },
  crewItem: { flexDirection: "row", alignItems: "center", gap: 5 },
  initials: { width: 22, height: 22, borderRadius: 11, alignItems: "center", justifyContent: "center" },
  cancelledToggle: { flexDirection: "row", alignItems: "center", gap: 4, paddingVertical: 6 },
});
