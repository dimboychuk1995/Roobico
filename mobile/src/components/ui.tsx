/**
 * Мелкие общие элементы: карточка строки списка, бэдж статуса,
 * строка "лейбл-значение".
 */
import React from "react";
import { StyleProp, StyleSheet, Text, View, ViewStyle } from "react-native";

import { palette, useTheme } from "@/lib/theme";

export function RowCard({
  children,
  style,
}: {
  children: React.ReactNode;
  style?: StyleProp<ViewStyle>;
}) {
  const theme = useTheme();
  return (
    <View
      style={[
        styles.card,
        { backgroundColor: theme.surface, borderColor: theme.border },
        style,
      ]}
    >
      {children}
    </View>
  );
}

export function Badge({
  label,
  tone,
}: {
  label: string;
  tone: "success" | "warning" | "muted" | "danger" | "info";
}) {
  const theme = useTheme();
  // Тёмный текст бейджа на тёмной карточке не читается — в тёмной теме светлее.
  const dark = theme === palette.dark;
  const tones = {
    success: { bg: "rgba(34,197,94,0.16)", fg: dark ? "#4ade80" : theme.primaryDeep },
    warning: { bg: "rgba(245,158,11,0.18)", fg: dark ? "#fbbf24" : "#b45309" },
    muted: { bg: "rgba(148,163,184,0.18)", fg: theme.muted },
    danger: { bg: "rgba(239,68,68,0.16)", fg: dark ? "#f87171" : theme.danger },
    info: { bg: "rgba(56,189,248,0.18)", fg: dark ? "#67e8f9" : "#0e7490" },
  } as const;
  const t = tones[tone];
  return (
    <View style={[styles.badge, { backgroundColor: t.bg }]}>
      <Text style={[styles.badgeText, { color: t.fg }]}>{label}</Text>
    </View>
  );
}

/**
 * Строка «лейбл — значение». onPress — значение как ссылка (цвет primary),
 * selectable — значение копируется долгим нажатием (логин портала и т. п.).
 */
export function KV({
  label,
  value,
  onPress,
  selectable,
}: {
  label: string;
  value: string;
  onPress?: () => void;
  selectable?: boolean;
}) {
  const theme = useTheme();
  if (!value) return null;
  return (
    <View style={styles.kvRow}>
      <Text style={[styles.kvLabel, { color: theme.muted }]}>{label}</Text>
      <Text
        style={[styles.kvValue, { color: onPress ? theme.primary : theme.text }]}
        numberOfLines={1}
        onPress={onPress}
        selectable={selectable}
        accessibilityRole={onPress ? "link" : undefined}
      >
        {value}
      </Text>
    </View>
  );
}

const styles = StyleSheet.create({
  card: {
    borderWidth: 1,
    borderRadius: 12,
    padding: 12,
    marginTop: 8,
    gap: 4,
  },
  badge: {
    borderRadius: 999,
    paddingHorizontal: 8,
    paddingVertical: 2,
    alignSelf: "flex-start",
  },
  badgeText: { fontSize: 12, fontWeight: "700" },
  kvRow: { flexDirection: "row", justifyContent: "space-between", gap: 12 },
  kvLabel: { fontSize: 13 },
  kvValue: { fontSize: 13, fontWeight: "500", flexShrink: 1 },
});
