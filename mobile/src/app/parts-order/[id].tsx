import Ionicons from "@expo/vector-icons/Ionicons";
import { Stack, useFocusEffect, useLocalSearchParams, useRouter } from "expo-router";
import { useCallback, useState } from "react";
import {
  ActivityIndicator,
  Alert,
  Pressable,
  RefreshControl,
  ScrollView,
  StyleSheet,
  Text,
  TextInput,
  View,
} from "react-native";

import { LineAction, OrderLineCard, OrderLineDialogs } from "@/components/parts-order-lines";
import { ModalButtons, SimpleModal } from "@/components/simple-modal";
import { Badge, KV, RowCard } from "@/components/ui";
import { useToast } from "@/context/toast";
import {
  ApiError,
  PartsOrderDetail,
  PartsOrderLine,
  ReturnContextItem,
  confirmPartsOrder,
  createOrderReturn,
  fetchPartsOrder,
  fetchReturnContext,
  money,
  payPartsOrder,
  receivePartsOrder,
  rejectPartsOrder,
  unreceivePartsOrder,
} from "@/lib/api";
import { useHasPermission } from "@/context/auth";
import { useTheme } from "@/lib/theme";

const CHARGE_LABELS: Record<string, string> = {
  shop_supply: "Shop supply",
  tools: "Tools",
  utilities: "Utilities",
  payment_to_another_service: "Payment to another service",
};

/** Строки заказа в общем виде карточки: сперва то, чего нет в каталоге, потом парты. */
function orderLines(order: PartsOrderDetail): PartsOrderLine[] {
  const common = {
    order_id: order.id,
    order_number: order.order_number ?? null,
    vendor: order.vendor_name,
    vendor_bill: order.vendor_bill,
    status: order.status,
    needs_confirmation: order.needs_confirmation,
    date: order.order_date,
    editable: order.status !== "received" && !order.is_return,
  };
  return [
    ...order.unmatched_items.map((it) => ({
      ...common,
      ...it,
      id: `unmatched:${it.index}`,
      source: "unmatched" as const,
      part_id: "",
      core_charge: 0,
      total: it.quantity * it.price,
    })),
    ...order.items.map((it, index) => ({
      ...common,
      ...it,
      id: `item:${index}`,
      source: "item" as const,
      index,
      total: it.quantity * (it.price + it.core_charge),
    })),
  ];
}

export default function PartsOrderDetailsScreen() {
  const { id } = useLocalSearchParams<{ id: string }>();
  const theme = useTheme();
  const toast = useToast();
  const router = useRouter();
  const canReceive = useHasPermission("parts_orders.receive");
  const canPayOrder = useHasPermission("parts_orders.manage_payments");
  const canEdit = useHasPermission("parts_orders.edit");

  const [order, setOrder] = useState<PartsOrderDetail | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [payOpen, setPayOpen] = useState(false);
  const [receiveOpen, setReceiveOpen] = useState(false);
  const [returnOpen, setReturnOpen] = useState(false);
  const [decision, setDecision] = useState<"confirm" | "reject" | null>(null);
  const [lineAction, setLineAction] = useState<LineAction | null>(null);

  const load = useCallback(async () => {
    if (!id) return;
    try {
      setOrder(await fetchPartsOrder(id));
      setError("");
    } catch (e) {
      setError(e instanceof ApiError ? e.message : "Failed to load order.");
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  }, [id]);

  useFocusEffect(
    useCallback(() => {
      load();
    }, [load])
  );

  const onUnreceive = () => {
    Alert.alert("Unreceive order", "Parts will be removed from inventory. Continue?", [
      { text: "Cancel", style: "cancel" },
      {
        text: "Unreceive",
        style: "destructive",
        onPress: async () => {
          setBusy(true);
          try {
            await unreceivePartsOrder(id!);
            toast.show("Order unreceived.", "success");
            load();
          } catch (e) {
            toast.show(e instanceof ApiError ? e.message : "Failed.", "error");
          } finally {
            setBusy(false);
          }
        },
      },
    ]);
  };

  if (loading) {
    return (
      <View style={[styles.center, { backgroundColor: theme.bg }]}>
        <Stack.Screen options={{ title: "Parts Order" }} />
        <ActivityIndicator color={theme.primary} size="large" />
      </View>
    );
  }

  if (error || !order) {
    return (
      <View style={[styles.center, { backgroundColor: theme.bg }]}>
        <Stack.Screen options={{ title: "Parts Order" }} />
        <Text style={{ color: theme.danger, textAlign: "center", padding: 24 }}>
          {error || "Order not found."}
        </Text>
      </View>
    );
  }

  const summary = order.payment_summary;
  const received = order.status === "received";
  const isReturn = !!order.is_return;
  const unconfirmed = order.needs_confirmation;
  const canReturn =
    canReceive && !isReturn && !unconfirmed && (received || summary.payment_status === "paid");
  const lines = orderLines(order);
  const newLines = lines.filter((l) => l.source === "unmatched");
  const partLines = lines.filter((l) => l.source === "item");
  const sumOf = (rows: { total: number }[]) => rows.reduce((s, l) => s + l.total, 0);
  const chargesTotal = order.non_inventory_amounts.reduce((s, x) => s + x.amount, 0);

  return (
    <ScrollView
      style={{ backgroundColor: theme.bg }}
      contentContainerStyle={styles.container}
      refreshControl={
        <RefreshControl
          refreshing={refreshing}
          onRefresh={() => {
            setRefreshing(true);
            load();
          }}
          tintColor={theme.primary}
        />
      }
    >
      <Stack.Screen options={{ title: isReturn ? "Vendor Return" : "Parts Order" }} />

      <RowCard>
        <View style={styles.headerRow}>
          <Text style={[styles.title, { color: theme.text }]}>
            {isReturn ? "Return" : "Order"} #{order.order_number ?? "—"}
          </Text>
          {isReturn ? (
            <Badge label="Return" tone="danger" />
          ) : unconfirmed ? (
            <Badge label="Not confirmed" tone="danger" />
          ) : received ? (
            <Badge label="Received" tone="success" />
          ) : (
            <Badge label={order.status || "ordered"} tone="warning" />
          )}
        </View>
        <KV label="Vendor" value={order.vendor_name} />
        {isReturn ? (
          <>
            <KV label="For order" value={`#${order.return_for_order_number ?? "—"}`} />
            <KV label="Vendor credit" value={money(order.credit_total ?? 0)} />
            {order.notes ? <KV label="Notes" value={order.notes} /> : null}
          </>
        ) : (
          <>
            <KV label="Vendor bill" value={order.vendor_bill} />
            <KV label="Order date" value={order.order_date} />
            {order.received_at ? <KV label="Received at" value={order.received_at.slice(0, 10)} /> : null}
            {unconfirmed ? null : <KV label="Payment" value={summary.payment_status} />}
          </>
        )}
      </RowCard>

      {unconfirmed && order.source ? (
        <RowCard>
          <Text style={{ color: theme.text, fontSize: 14, fontWeight: "700" }}>Created from an email</Text>
          <KV label="From" value={order.source.from_name || order.source.from_email} />
          <KV label="Subject" value={order.source.subject} />
          <KV label="Vendor order / invoice #" value={order.source.vendor_ref} />
          {order.source.vendor_created ? (
            <Text style={{ color: theme.warning, fontSize: 12, fontWeight: "600" }}>
              The vendor was created automatically from this email — check its name.
            </Text>
          ) : null}
        </RowCard>
      ) : null}

      {newLines.length > 0 ? (
        <>
          <Text style={[styles.sectionTitle, { color: theme.muted }]}>
            NOT IN THE PARTS CATALOG ({newLines.length})
          </Text>
          {newLines.map((line) => (
            <OrderLineCard key={line.id} line={line} onAction={setLineAction} />
          ))}
        </>
      ) : null}

      <Text style={[styles.sectionTitle, { color: theme.muted }]}>PARTS ({partLines.length})</Text>
      {partLines.map((line) => (
        <OrderLineCard key={line.id} line={line} onAction={setLineAction} />
      ))}

      {order.non_inventory_amounts.length > 0 ? (
        <>
          <Text style={[styles.sectionTitle, { color: theme.muted }]}>OTHER CHARGES</Text>
          <RowCard>
            {order.non_inventory_amounts.map((x, i) => (
              <View key={i} style={styles.headerRow}>
                <View style={{ flex: 1 }}>
                  <Text style={{ color: theme.text, fontSize: 13 }}>{x.description}</Text>
                  <Text style={{ color: theme.muted, fontSize: 12 }}>{CHARGE_LABELS[x.type] || x.type}</Text>
                </View>
                <Text style={{ color: theme.text, fontSize: 13, fontWeight: "600" }}>{money(x.amount)}</Text>
              </View>
            ))}
          </RowCard>
        </>
      ) : null}

      <Text style={[styles.sectionTitle, { color: theme.muted }]}>TOTALS</Text>
      <RowCard>
        <KV label="Parts" value={money(sumOf(partLines))} />
        {chargesTotal > 0 ? <KV label="Other charges" value={money(chargesTotal)} /> : null}
        <KV label="Total" value={money(summary.total_amount)} />
        {newLines.length > 0 ? (
          <KV label="Not in the total yet (new lines)" value={money(sumOf(newLines))} />
        ) : null}
        {unconfirmed ? null : (
          <>
            <KV label="Paid" value={money(summary.paid_amount)} />
            <View style={styles.headerRow}>
              <Text style={{ color: theme.muted, fontSize: 13 }}>Balance</Text>
              <Text
                style={{
                  color: summary.remaining_balance > 0 ? theme.warning : theme.primary,
                  fontWeight: "800",
                  fontSize: 15,
                }}
              >
                {money(summary.remaining_balance)}
              </Text>
            </View>
          </>
        )}
      </RowCard>

      {unconfirmed && canEdit ? (
        <>
          <Pressable
            style={[styles.primaryBtn, { backgroundColor: theme.primary }]}
            onPress={() => setDecision("confirm")}
          >
            <Ionicons name="checkmark-circle-outline" size={18} color="#fff" />
            <Text style={styles.primaryBtnText}>Confirm order</Text>
          </Pressable>
          <Pressable
            style={[styles.secondaryBtn, { borderColor: theme.border, backgroundColor: theme.surface }]}
            onPress={() => setDecision("reject")}
          >
            <Ionicons name="close-circle-outline" size={16} color={theme.danger} />
            <Text style={{ color: theme.danger, fontWeight: "600" }}>Reject</Text>
          </Pressable>
        </>
      ) : null}

      {isReturn || unconfirmed || !canReceive ? null : !received ? (
        <Pressable
          style={[styles.primaryBtn, { backgroundColor: theme.primary, opacity: busy ? 0.7 : 1 }]}
          onPress={() => setReceiveOpen(true)}
          disabled={busy}
        >
          <Ionicons name="checkmark-circle-outline" size={18} color="#fff" />
          <Text style={styles.primaryBtnText}>Receive order</Text>
        </Pressable>
      ) : (
        <Pressable
          style={[styles.secondaryBtn, { borderColor: theme.border, backgroundColor: theme.surface }]}
          onPress={onUnreceive}
          disabled={busy}
        >
          <Ionicons name="arrow-undo-outline" size={16} color={theme.warning} />
          <Text style={{ color: theme.warning, fontWeight: "600" }}>Unreceive order</Text>
        </Pressable>
      )}

      {!isReturn && !unconfirmed && canPayOrder && summary.remaining_balance > 0 ? (
        <Pressable
          style={[styles.secondaryBtn, { borderColor: theme.border, backgroundColor: theme.surface }]}
          onPress={() => setPayOpen(true)}
        >
          <Ionicons name="cash-outline" size={16} color={theme.primary} />
          <Text style={{ color: theme.primary, fontWeight: "600" }}>Record payment</Text>
        </Pressable>
      ) : null}

      {canReturn ? (
        <Pressable
          style={[styles.secondaryBtn, { borderColor: theme.border, backgroundColor: theme.surface }]}
          onPress={() => setReturnOpen(true)}
          disabled={busy}
        >
          <Ionicons name="return-down-back-outline" size={16} color={theme.danger} />
          <Text style={{ color: theme.danger, fontWeight: "600" }}>Return to vendor</Text>
        </Pressable>
      ) : null}

      <OrderLineDialogs
        action={lineAction}
        onClose={() => setLineAction(null)}
        onDone={() => {
          setLineAction(null);
          load();
        }}
      />
      <DecisionModal
        decision={decision}
        orderId={order.id}
        dropped={newLines.length}
        onClose={() => setDecision(null)}
        onConfirmed={() => {
          setDecision(null);
          load();
        }}
        onRejected={() => {
          setDecision(null);
          router.back();
        }}
      />

      <ReturnModal
        visible={returnOpen}
        orderId={order.id}
        onClose={() => setReturnOpen(false)}
        onDone={() => {
          setReturnOpen(false);
          load();
        }}
      />

      <ReceiveModal
        visible={receiveOpen}
        defaultBill={order.vendor_bill}
        onClose={() => setReceiveOpen(false)}
        onDone={() => {
          setReceiveOpen(false);
          load();
        }}
        orderId={order.id}
      />
      <PayOrderModal
        visible={payOpen}
        defaultAmount={summary.remaining_balance}
        onClose={() => setPayOpen(false)}
        onDone={() => {
          setPayOpen(false);
          load();
        }}
        orderId={order.id}
      />
    </ScrollView>
  );
}

/** Подтвердить / отклонить заказ, который AI создал из письма. */
function DecisionModal({
  decision,
  orderId,
  dropped,
  onClose,
  onConfirmed,
  onRejected,
}: {
  decision: "confirm" | "reject" | null;
  orderId: string;
  /** Сколько строк письма ещё не разобрано: при подтверждении они отбрасываются. */
  dropped: number;
  onClose: () => void;
  onConfirmed: () => void;
  onRejected: () => void;
}) {
  const theme = useTheme();
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const reject = decision === "reject";

  const onSubmit = async () => {
    setBusy(true);
    try {
      if (reject) {
        await rejectPartsOrder(orderId);
        toast.show("Order rejected.", "success");
        onRejected();
      } else {
        await confirmPartsOrder(orderId);
        toast.show("Order confirmed.", "success");
        onConfirmed();
      }
    } catch (e) {
      toast.show(e instanceof ApiError ? e.message : "Failed.", "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <SimpleModal
      visible={!!decision}
      onClose={onClose}
      title={reject ? "Reject order" : "Confirm order"}
      footer={
        <ModalButtons
          onClose={onClose}
          onSubmit={onSubmit}
          busy={busy}
          submitLabel={reject ? "Reject" : "Confirm"}
          danger={reject}
        />
      }
    >
      <Text style={{ color: theme.text, fontSize: 14 }}>
        {reject
          ? "The order is removed from the list. The email stays in the inbox history as rejected."
          : "It becomes a regular parts order: you can receive it and pay it."}
      </Text>
      {!reject && dropped > 0 ? (
        <Text style={{ color: theme.danger, fontSize: 14, fontWeight: "600", marginTop: 10 }}>
          {dropped === 1
            ? "1 line is not in the parts catalog and will be dropped."
            : `${dropped} lines are not in the parts catalog and will be dropped.`}{" "}
          Create the parts or add the lines to supply first if you need them.
        </Text>
      ) : null}
    </SimpleModal>
  );
}

function ReturnModal({
  visible,
  orderId,
  onClose,
  onDone,
}: {
  visible: boolean;
  orderId: string;
  onClose: () => void;
  onDone: () => void;
}) {
  const theme = useTheme();
  const toast = useToast();
  const [items, setItems] = useState<ReturnContextItem[]>([]);
  const [qtys, setQtys] = useState<Record<string, string>>({});
  const [notes, setNotes] = useState("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loadedFor, setLoadedFor] = useState("");

  // Загружаем доступное к возврату при каждом открытии.
  if (visible && loadedFor !== orderId + ":open") {
    setLoadedFor(orderId + ":open");
    setLoading(true);
    setQtys({});
    setNotes("");
    fetchReturnContext(orderId)
      .then((d) => setItems((d.items || []).filter((it) => it.returnable > 0)))
      .catch((e) => {
        toast.show(e instanceof ApiError ? e.message : "Failed to load return details.", "error");
        onClose();
      })
      .finally(() => setLoading(false));
  }
  if (!visible && loadedFor) {
    setLoadedFor("");
  }

  const onSubmit = async () => {
    const payload = items
      .map((it) => ({ part_id: it.part_id, quantity: parseInt(qtys[it.part_id] || "0", 10) || 0 }))
      .filter((x) => x.quantity > 0);
    if (!payload.length) {
      toast.show("Enter a quantity for at least one item.", "error");
      return;
    }
    const over = items.find(
      (it) => (parseInt(qtys[it.part_id] || "0", 10) || 0) > it.returnable
    );
    if (over) {
      toast.show(`Only ${over.returnable} of ${over.part_number} can be returned.`, "error");
      return;
    }
    setBusy(true);
    try {
      const res = await createOrderReturn(orderId, payload, notes.trim());
      toast.show(`Return R-${res.order_number} created (credit ${money(res.credit_total)}).`, "success");
      onDone();
    } catch (e) {
      toast.show(e instanceof ApiError ? e.message : "Failed to create return.", "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <SimpleModal
      visible={visible}
      onClose={onClose}
      title="Return to vendor"
      footer={<ModalButtons onClose={onClose} onSubmit={onSubmit} busy={busy} submitLabel="Create return" />}
    >
      {loading ? (
        <ActivityIndicator color={theme.primary} style={{ marginVertical: 16 }} />
      ) : items.length === 0 ? (
        <Text style={{ color: theme.muted, fontSize: 13 }}>Nothing left to return on this order.</Text>
      ) : (
        <>
          {items.map((it) => (
            <View key={it.part_id} style={{ flexDirection: "row", alignItems: "center", gap: 10, marginTop: 10 }}>
              <View style={{ flex: 1 }}>
                <Text style={{ color: theme.text, fontWeight: "700", fontSize: 13 }} numberOfLines={1}>
                  {it.part_number}
                </Text>
                <Text style={{ color: theme.muted, fontSize: 12 }}>
                  {money(it.price)} · returnable {it.returnable}
                </Text>
              </View>
              <TextInput
                style={[
                  styles.input,
                  { width: 76, textAlign: "center", backgroundColor: theme.surfaceSoft, borderColor: theme.border, color: theme.text },
                ]}
                value={qtys[it.part_id] || ""}
                onChangeText={(v) => setQtys((prev) => ({ ...prev, [it.part_id]: v }))}
                keyboardType="number-pad"
                placeholder="0"
                placeholderTextColor={theme.muted}
              />
            </View>
          ))}
        </>
      )}
      <Text style={[styles.inputLabel, { color: theme.muted }]}>NOTES (OPTIONAL)</Text>
      <TextInput
        style={[styles.input, { backgroundColor: theme.surfaceSoft, borderColor: theme.border, color: theme.text }]}
        value={notes}
        onChangeText={setNotes}
        placeholder="Reason, RMA number…"
        placeholderTextColor={theme.muted}
        maxLength={500}
      />
    </SimpleModal>
  );
}

function ReceiveModal({
  visible,
  defaultBill,
  orderId,
  onClose,
  onDone,
}: {
  visible: boolean;
  defaultBill: string;
  orderId: string;
  onClose: () => void;
  onDone: () => void;
}) {
  const theme = useTheme();
  const toast = useToast();
  const [bill, setBill] = useState(defaultBill);
  const [busy, setBusy] = useState(false);

  const onSubmit = async () => {
    setBusy(true);
    try {
      await receivePartsOrder(orderId, bill.trim());
      toast.show("Order received — parts added to stock.", "success");
      onDone();
    } catch (e) {
      toast.show(e instanceof ApiError ? e.message : "Receive failed.", "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <SimpleModal
      visible={visible}
      onClose={onClose}
      title="Receive order"
      footer={<ModalButtons onClose={onClose} onSubmit={onSubmit} busy={busy} submitLabel="Receive" />}
    >
      <Text style={{ color: theme.muted, fontSize: 13 }}>
        Parts will be added to inventory.
      </Text>
      <Text style={[styles.inputLabel, { color: theme.muted }]}>VENDOR BILL # (OPTIONAL)</Text>
      <TextInput
        style={[styles.input, { backgroundColor: theme.surfaceSoft, borderColor: theme.border, color: theme.text }]}
        value={bill}
        onChangeText={setBill}
        placeholder="INV-1234"
        placeholderTextColor={theme.muted}
      />
    </SimpleModal>
  );
}

function PayOrderModal({
  visible,
  defaultAmount,
  orderId,
  onClose,
  onDone,
}: {
  visible: boolean;
  defaultAmount: number;
  orderId: string;
  onClose: () => void;
  onDone: () => void;
}) {
  const theme = useTheme();
  const toast = useToast();
  const [amount, setAmount] = useState(defaultAmount > 0 ? defaultAmount.toFixed(2) : "");
  const [notes, setNotes] = useState("");
  const [busy, setBusy] = useState(false);

  const onSubmit = async () => {
    const num = parseFloat(amount.replace(",", "."));
    if (!Number.isFinite(num) || num <= 0) {
      toast.show("Enter a valid amount.", "error");
      return;
    }
    setBusy(true);
    try {
      await payPartsOrder(orderId, num, "cash", notes.trim());
      toast.show("Payment recorded.", "success");
      onDone();
    } catch (e) {
      toast.show(e instanceof ApiError ? e.message : "Payment failed.", "error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <SimpleModal
      visible={visible}
      onClose={onClose}
      title="Record payment"
      footer={<ModalButtons onClose={onClose} onSubmit={onSubmit} busy={busy} submitLabel="Save" />}
    >
      <Text style={[styles.inputLabel, { color: theme.muted }]}>AMOUNT</Text>
      <TextInput
        style={[styles.input, { backgroundColor: theme.surfaceSoft, borderColor: theme.border, color: theme.text }]}
        value={amount}
        onChangeText={setAmount}
        keyboardType="decimal-pad"
        placeholder="0.00"
        placeholderTextColor={theme.muted}
      />
      <Text style={[styles.inputLabel, { color: theme.muted }]}>NOTES (OPTIONAL)</Text>
      <TextInput
        style={[styles.input, { backgroundColor: theme.surfaceSoft, borderColor: theme.border, color: theme.text }]}
        value={notes}
        onChangeText={setNotes}
        placeholder="Check #, reference…"
        placeholderTextColor={theme.muted}
      />
    </SimpleModal>
  );
}

const styles = StyleSheet.create({
  // На планшете — центрированная колонка, как у списков.
  container: { padding: 12, paddingBottom: 40, width: "100%", maxWidth: 760, alignSelf: "center" },
  center: { flex: 1, alignItems: "center", justifyContent: "center" },
  headerRow: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", gap: 8 },
  title: { fontSize: 17, fontWeight: "800" },
  sectionTitle: { fontSize: 11, fontWeight: "700", letterSpacing: 1, marginTop: 14, marginBottom: 2 },
  primaryBtn: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 8,
    borderRadius: 12,
    paddingVertical: 14,
    marginTop: 16,
  },
  primaryBtnText: { color: "#fff", fontSize: 15, fontWeight: "700" },
  secondaryBtn: {
    flexDirection: "row",
    alignItems: "center",
    justifyContent: "center",
    gap: 8,
    borderWidth: 1,
    borderRadius: 12,
    paddingVertical: 13,
    marginTop: 10,
  },
  inputLabel: { fontSize: 11, fontWeight: "700", letterSpacing: 1, marginTop: 12, marginBottom: 4 },
  input: { borderWidth: 1, borderRadius: 10, paddingHorizontal: 12, paddingVertical: 10, fontSize: 15 },
});
