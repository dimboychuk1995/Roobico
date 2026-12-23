/**
 * Модалка-карточка по центру экрана и её кнопки «Cancel / действие».
 * Содержимое прокручивается, если не помещается над клавиатурой.
 */
import React from "react";
import {
  ActivityIndicator,
  KeyboardAvoidingView,
  Modal,
  Platform,
  Pressable,
  ScrollView,
  StyleSheet,
  Text,
  View,
} from "react-native";

import { useTheme } from "@/lib/theme";

export function SimpleModal({
  visible,
  onClose,
  title,
  footer,
  children,
}: {
  visible: boolean;
  onClose: () => void;
  title: string;
  /** Кнопки: остаются на месте, когда содержимое прокручивается. */
  footer: React.ReactNode;
  children: React.ReactNode;
}) {
  const theme = useTheme();
  return (
    <Modal visible={visible} transparent animationType="fade" onRequestClose={onClose}>
      <KeyboardAvoidingView
        style={styles.backdrop}
        behavior={Platform.OS === "ios" ? "padding" : undefined}
      >
        <View style={[styles.card, { backgroundColor: theme.surface, borderColor: theme.border }]}>
          <Text style={[styles.title, { color: theme.text }]}>{title}</Text>
          <ScrollView style={styles.body} keyboardShouldPersistTaps="handled">
            {children}
          </ScrollView>
          {footer}
        </View>
      </KeyboardAvoidingView>
    </Modal>
  );
}

export function ModalButtons({
  onClose,
  onSubmit,
  busy,
  submitLabel,
  danger,
}: {
  onClose: () => void;
  onSubmit: () => void;
  busy: boolean;
  submitLabel: string;
  danger?: boolean;
}) {
  const theme = useTheme();
  return (
    <View style={styles.buttons}>
      <Pressable style={[styles.btn, { borderColor: theme.border }]} onPress={onClose} disabled={busy}>
        <Text style={{ color: theme.text, fontWeight: "600" }}>Cancel</Text>
      </Pressable>
      <Pressable
        style={[styles.btn, styles.btnPrimary, { backgroundColor: danger ? theme.danger : theme.primary }]}
        onPress={onSubmit}
        disabled={busy}
      >
        {busy ? (
          <ActivityIndicator color="#fff" size="small" />
        ) : (
          <Text style={{ color: "#fff", fontWeight: "700" }}>{submitLabel}</Text>
        )}
      </Pressable>
    </View>
  );
}

const styles = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: "rgba(0,0,0,0.5)", justifyContent: "center", padding: 20 },
  card: {
    borderWidth: 1,
    borderRadius: 16,
    padding: 18,
    width: "100%",
    maxWidth: 520,
    maxHeight: "100%",
    alignSelf: "center",
  },
  title: { fontSize: 17, fontWeight: "800", marginBottom: 8 },
  body: { flexGrow: 0, flexShrink: 1 },
  buttons: { flexDirection: "row", gap: 10, marginTop: 18 },
  btn: { flex: 1, borderWidth: 1, borderRadius: 10, paddingVertical: 12, alignItems: "center" },
  btnPrimary: { borderWidth: 0 },
});
