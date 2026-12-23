/**
 * Общие утилиты календаря: даты (без библиотек), колонки доски статусов,
 * цвета. Время событий — настенные часы магазина без зоны; телефон считается
 * в той же зоне.
 */
import { CalendarEvent, CalendarStatus } from "@/lib/api";

export const MONTHS = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];
/** Пн-первый порядок, как на веб-календаре. */
export const DAY_LETTERS = ["M", "T", "W", "T", "F", "S", "S"];
export const DAY_SHORT = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function startOfDay(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), d.getDate());
}

export function startOfWeek(d: Date): Date {
  const out = startOfDay(d);
  out.setDate(out.getDate() - ((out.getDay() + 6) % 7)); // понедельник
  return out;
}

export function startOfMonth(d: Date): Date {
  return new Date(d.getFullYear(), d.getMonth(), 1);
}

export function addDays(d: Date, n: number): Date {
  const out = new Date(d);
  out.setDate(out.getDate() + n);
  return out;
}

export function addMonths(d: Date, n: number): Date {
  // День месяца зажимаем, чтобы 31 янв + 1 мес не перескочил в март.
  const first = new Date(d.getFullYear(), d.getMonth() + n, 1);
  const lastDay = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
  first.setDate(Math.min(d.getDate(), lastDay));
  return first;
}

export function sameDay(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth() && a.getDate() === b.getDate();
}

export function sameMonth(a: Date, b: Date): boolean {
  return a.getFullYear() === b.getFullYear() && a.getMonth() === b.getMonth();
}

/** Ключ дня "YYYY-MM-DD" в локальном времени. */
export function dayKey(d: Date): string {
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** Индекс дня недели, Пн = 0. */
export function weekdayIndex(d: Date): number {
  return (d.getDay() + 6) % 7;
}

export function fmtTime(d: Date): string {
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function fmtMinutes(min: number): string {
  return `${String(Math.floor(min / 60)).padStart(2, "0")}:${String(min % 60).padStart(2, "0")}`;
}

export function fmtDuration(seconds: number): string {
  const h = Math.floor(seconds / 3600);
  const m = Math.round((seconds % 3600) / 60);
  if (!h) return `${m}m`;
  return m ? `${h}h ${m}m` : `${h}h`;
}

/** "Mon, Nov 2" */
export function fmtDayShort(d: Date): string {
  return `${DAY_SHORT[weekdayIndex(d)]}, ${MONTHS[d.getMonth()].slice(0, 3)} ${d.getDate()}`;
}

export function parseEventDate(iso: string): Date {
  return new Date(iso);
}

export function eventStart(ev: CalendarEvent): Date {
  return parseEventDate(ev.start_time);
}

export function eventEnd(ev: CalendarEvent): Date {
  return parseEventDate(ev.end_time);
}

export interface DateRange {
  start: Date;
  end: Date; // исключительно
}

/** Неделя дня: события грузятся целыми неделями, чтобы точки на ленте не моргали. */
export function weekRange(day: Date): DateRange {
  const start = startOfWeek(day);
  return { start, end: addDays(start, 7) };
}

/** Сетка выпадающего месяца: 6 недель от понедельника недели 1-го числа. */
export function monthRange(day: Date): DateRange {
  const start = startOfWeek(startOfMonth(day));
  return { start, end: addDays(start, 42) };
}

export function rangeCovers(outer: DateRange, inner: DateRange): boolean {
  return outer.start.getTime() <= inner.start.getTime() && outer.end.getTime() >= inner.end.getTime();
}

// ── цвета / фильтры ──────────────────────────────────────────────────

export const DEFAULT_EVENT_COLOR = "#1a73e8";

export function makeColorOf(statuses: CalendarStatus[], woStates: CalendarStatus[]) {
  const st = new Map(statuses.map((s) => [s.key, s.color]));
  const wo = new Map(woStates.map((s) => [s.key, s.color]));
  return (ev: CalendarEvent): string => {
    if (ev.kind === "work_order") return wo.get(ev.wo_state) || DEFAULT_EVENT_COLOR;
    return st.get(ev.status) || DEFAULT_EVENT_COLOR;
  };
}

export function eventTitle(ev: CalendarEvent): string {
  if (ev.kind === "work_order") {
    return [ev.title || (ev.wo_number ? `WO #${ev.wo_number}` : "Work order"), ev.customer_label]
      .filter(Boolean)
      .join(" · ");
  }
  return ev.title || ev.customer_label || "Appointment";
}

export function isMine(ev: CalendarEvent, userId: string): boolean {
  if (!userId) return false;
  if (ev.mechanic_id === userId) return true;
  return (ev.mechanic_ids || []).includes(userId);
}

/** Читаемый контрастный текст поверх цвета статуса. */
export function textOn(hex: string): string {
  const m = /^#?([0-9a-f]{6})$/i.exec(hex.trim());
  if (!m) return "#fff";
  const n = parseInt(m[1], 16);
  const r = (n >> 16) & 255;
  const g = (n >> 8) & 255;
  const b = n & 255;
  const lum = (0.299 * r + 0.587 * g + 0.114 * b) / 255;
  return lum > 0.72 ? "#1a2e22" : "#fff";
}

// ── механики: цвета, инициалы ───────────────────────────────────────

/** Палитра механиков — та же, что на веб-календаре (цвет = позиция в списке). */
export const MECHANIC_COLORS = [
  "#d81b60", "#f4511e", "#8d6e63", "#00acc1", "#c0ca33", "#6d4c41",
  "#ad1457", "#ff8f00", "#607d8b", "#9e9d24", "#e91e63", "#546e7a",
];

export interface Mechanic {
  id: string;
  name: string;
}

export function mechanicColor(id: string, mechanics: Mechanic[]): string {
  let idx = mechanics.findIndex((m) => String(m.id) === String(id));
  if (idx < 0) {
    // Нет в списке (деактивирован) — стабильный цвет по хэшу id.
    let h = 0;
    const s = String(id || "");
    for (let c = 0; c < s.length; c++) h = (h * 31 + s.charCodeAt(c)) & 0xffff;
    idx = h;
  }
  return MECHANIC_COLORS[idx % MECHANIC_COLORS.length];
}

export function mechanicInitials(name: string): string {
  const parts = String(name || "").trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

/** Механики события: mechanics[] с сервера либо одиночный mechanic_id. */
export function eventMechanics(ev: CalendarEvent): Mechanic[] {
  if (Array.isArray(ev.mechanics) && ev.mechanics.length) return ev.mechanics;
  if (ev.mechanic_id) return [{ id: ev.mechanic_id, name: ev.mechanic_name || "" }];
  return [];
}

// ── доска по статусам ────────────────────────────────────────────────

export type BoardColumn = "scheduled" | "in_progress" | "completed";
export const BOARD_COLUMNS: BoardColumn[] = ["scheduled", "in_progress", "completed"];

/**
 * Колонка записи — правило веб-доски «By status» (boardColumnOf в
 * calendar.js): In progress и Completed — свои колонки, все остальные живые
 * статусы (Scheduled, Confirmed, свои статусы магазина) ещё впереди и ждут в
 * первой; отменённой записи на доске нет (null).
 */
export function boardColumnOf(ev: CalendarEvent): BoardColumn | null {
  if (ev.status === "cancelled") return null;
  return ev.status === "in_progress" || ev.status === "completed" ? ev.status : "scheduled";
}

export function byStart(a: CalendarEvent, b: CalendarEvent): number {
  return (
    a.start_time.localeCompare(b.start_time) ||
    a.end_time.localeCompare(b.end_time) ||
    a.id.localeCompare(b.id)
  );
}
