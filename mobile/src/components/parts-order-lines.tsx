/**
 * Строка парт-ордера и действия над ней: «Create part» (строки письма нет в
 * каталоге) и «Add to supply» (расходник — не парт). Одна и та же карточка в
 * заказе и в общем списке строк (Parts → Orders → All parts).
 */
import Ionicons from "@expo/vector-icons/Ionicons";
import { useEffect, useState } from "react";
import { Pressable, StyleSheet, Text, View } from "react-native";

import { Field, SwitchRow } from "@/components/form";
import { ModalButtons, SimpleModal } from "@/components/simple-modal";
import { Badge, RowCard } from "@/components/ui";
import { useHasPermission } from "@/context/auth";
import { useToast } from "@/context/toast";
import { ApiError, PartsOrderLine, addOrderLineAsPart, money, moveOrderLineToSupply } from "@/lib/api";
import { useTheme } from "@/lib/theme";

export type LineAction = { kind: "part" | "supply"; line: PartsOrderLine };

/** Число из поля ввода: запятая — тоже десятичный разделитель; пусто / мусор — NaN. */
function toNumber(text: string): number {
  const value = text.trim().replace(",", ".");
  return value ? Number(value) : NaN;
}

function LineBadge({ line }: { line: PartsOrderLine }) {
  if (line.source === "unmatched") return <Badge label="New part" tone="warning" />;
  if (line.source === "supply") return <Badge label="Supply" tone="info" />;
  if (line.needs_confirmation) return <Badge label="Not confirmed" tone="danger" />;
  if (line.status === "received") return <Badge label="Received" tone="success" />;
  return <Badge label="Ordered" tone="muted" />;
}

export function OrderLineCard({
  line,
  showOrder,
  onPress,
  onAction,
}: {
  line: PartsOrderLine;
  /** Подпись «заказ · вендор · дата» — в общем списке, где заказы вперемешку. */
  showOrder?: boolean;
  onPress?: () => void;
  onAction: (action: LineAction) => void;
}) {
  const theme = useTheme();
  const canEdit = useHasPermission("parts_orders.edit");
  const canCreatePart = useHasPermission("parts.create");
  const showSupply = canEdit && line.editable;
  const showCreate = showSupply && canCreatePart && line.source === "unmatched";
  const heading = line.part_number || line.description || "No part number";

  const card = (
    <RowCard>
      <View style={styles.row}>
        <Text style={[styles.partNumber, { color: theme.text }]} numberOfLines={2}>
          {heading}
        </Text>
        <Text style={[styles.total, { color: theme.text }]}>{money(line.total)}</Text>
      </View>
      {line.part_number && line.description ? (
        <Text style={{ color: theme.muted, fontSize: 13 }} numberOfLines={2}>
          {line.description}
        </Text>
      ) : null}
      <View style={styles.row}>
        <Text style={{ color: theme.muted, fontSize: 13, flexShrink: 1 }}>
          {line.quantity === null
            ? "Shop supply"
            : `×${line.quantity} @ ${money(line.price ?? 0)}${
                line.core_charge > 0 ? ` · core ${money(line.core_charge)}` : ""
              }`}
        </Text>
        {showOrder || line.source === "unmatched" ? <LineBadge line={line} /> : null}
      </View>
      {showOrder ? (
        <Text style={{ color: theme.muted, fontSize: 12 }} numberOfLines={1}>
          Order #{line.order_number ?? "—"} · {line.vendor} · {line.date}
        </Text>
      ) : null}
      {showSupply ? (
        <View style={styles.actions}>
          {showCreate ? (
            <LineButton
              icon="add-circle-outline"
              label="Create part"
              filled
              onPress={() => onAction({ kind: "part", line })}
            />
          ) : null}
          <LineButton
            icon="color-fill-outline"
            label="Add to supply"
            onPress={() => onAction({ kind: "supply", line })}
          />
        </View>
      ) : null}
    </RowCard>
  );
  // accessible={false}: иначе экранный диктор видит карточку целиком, а кнопки внутри — нет.
  return onPress ? (
    <Pressable onPress={onPress} accessible={false}>
      {card}
    </Pressable>
  ) : (
    card
  );
}

function LineButton({
  icon,
  label,
  filled,
  onPress,
}: {
  icon: keyof typeof Ionicons.glyphMap;
  label: string;
  filled?: boolean;
  onPress: () => void;
}) {
  const theme = useTheme();
  const color = filled ? "#fff" : theme.primary;
  return (
    <Pressable
      onPress={onPress}
      accessibilityRole="button"
      hitSlop={4}
      style={[
        styles.actionBtn,
        { borderColor: theme.primary, backgroundColor: filled ? theme.primary : "transparent" },
      ]}
    >
      <Ionicons name={icon} size={16} color={color} />
      <Text style={{ color, fontSize: 13, fontWeight: "700" }}>{label}</Text>
    </Pressable>
  );
}

/** Диалоги обоих действий; action === null — закрыты. */
export function OrderLineDialogs({
  action,
  onClose,
  onDone,
}: {
  action: LineAction | null;
  onClose: () => void;
  /** Строка изменена (или уже изменена кем-то другим) — данные надо перечитать. */
  onDone: () => void;
}) {
  return (
    <>
      <SupplyDialog line={action?.kind === "supply" ? action.line : null} onClose={onClose} onDone={onDone} />
      <NewPartDialog line={action?.kind === "part" ? action.line : null} onClose={onClose} onDone={onDone} />
    </>
  );
}

/** Общая отправка: тост с итогом; order_changed — строку уже изменили, список устарел. */
function useLineSubmit(onDone: () => void) {
  const toast = useToast();
  const [busy, setBusy] = useState(false);
  const submit = async (run: () => Promise<string>) => {
    setBusy(true);
    try {
      toast.show(await run(), "success");
      onDone();
    } catch (e) {
      toast.show(e instanceof ApiError ? e.message : "Failed to save the line.", "error");
      if (e instanceof ApiError && e.code === "order_changed") onDone();
    } finally {
      setBusy(false);
    }
  };
  return { busy, submit };
}

function SupplyDialog({
  line,
  onClose,
  onDone,
}: {
  line: PartsOrderLine | null;
  onClose: () => void;
  onDone: () => void;
}) {
  const theme = useTheme();
  const toast = useToast();
  const { busy, submit } = useLineSubmit(onDone);
  const [description, setDescription] = useState("");
  const [amount, setAmount] = useState("");

  useEffect(() => {
    if (!line) return;
    setDescription([line.part_number, line.description].filter(Boolean).join(" — ").slice(0, 200));
    setAmount(line.total > 0 ? line.total.toFixed(2) : "");
  }, [line]);

  const onSubmit = () => {
    const value = toNumber(amount);
    if (!line) return;
    if (!description.trim()) {
      toast.show("Enter a description.", "error");
      return;
    }
    if (!Number.isFinite(value) || value <= 0) {
      toast.show("Enter an amount greater than 0.", "error");
      return;
    }
    submit(async () => {
      await moveOrderLineToSupply(line, description.trim(), value);
      return "Added to shop supply.";
    });
  };

  return (
    <SimpleModal
      visible={!!line}
      onClose={onClose}
      title="Add to supply"
      footer={<ModalButtons onClose={onClose} onSubmit={onSubmit} busy={busy} submitLabel="Add to supply" />}
    >
      <Text style={{ color: theme.muted, fontSize: 13 }}>
        The cost stays on this order as shop supply. Nothing goes to inventory
        {line?.source === "unmatched" ? " and no part is created." : "."}
      </Text>
      <Field
        label="Description"
        value={description}
        onChangeText={setDescription}
        maxLength={200}
        multiline
      />
      <Field
        label="Amount"
        value={amount}
        onChangeText={setAmount}
        keyboardType="decimal-pad"
        placeholder="0.00"
      />
    </SimpleModal>
  );
}

function NewPartDialog({
  line,
  onClose,
  onDone,
}: {
  line: PartsOrderLine | null;
  onClose: () => void;
  onDone: () => void;
}) {
  const theme = useTheme();
  const toast = useToast();
  const { busy, submit } = useLineSubmit(onDone);
  const [partNumber, setPartNumber] = useState("");
  const [description, setDescription] = useState("");
  const [quantity, setQuantity] = useState("");
  const [price, setPrice] = useState("");
  const [sellingPrice, setSellingPrice] = useState("");
  const [core, setCore] = useState("");
  const [tracked, setTracked] = useState(true);

  useEffect(() => {
    if (!line) return;
    setPartNumber(line.part_number);
    setDescription(line.description);
    setQuantity(String(line.quantity ?? 1));
    setPrice((line.price ?? 0).toFixed(2));
    setSellingPrice("");
    setCore("");
    setTracked(true);
  }, [line]);

  const onSubmit = () => {
    if (!line) return;
    const qty = toNumber(quantity);
    const cost = toNumber(price);
    const selling = sellingPrice.trim() ? toNumber(sellingPrice) : 0;
    const coreCost = tracked && core.trim() ? toNumber(core) : 0;
    const problem = !partNumber.trim()
      ? "Enter a part number."
      : !Number.isInteger(qty) || qty <= 0
        ? "Quantity must be a whole number greater than 0."
        : ![cost, selling, coreCost].every((n) => Number.isFinite(n) && n >= 0)
          ? "Check the prices."
          : "";
    if (problem) {
      toast.show(problem, "error");
      return;
    }
    submit(async () => {
      const res = await addOrderLineAsPart(
        line,
        {
          part_number: partNumber.trim(),
          description: description.trim(),
          average_cost: cost,
          do_not_track_inventory: !tracked,
          has_selling_price: selling > 0,
          selling_price: selling,
          core_has_charge: coreCost > 0,
          core_cost: coreCost,
        },
        qty,
        cost
      );
      return res.part_created
        ? "Part created and added to the order."
        : "This part already existed — added to the order.";
    });
  };

  return (
    <SimpleModal
      visible={!!line}
      onClose={onClose}
      title="Create part"
      footer={<ModalButtons onClose={onClose} onSubmit={onSubmit} busy={busy} submitLabel="Create & add" />}
    >
      <Text style={{ color: theme.muted, fontSize: 13 }}>
        The part is added to the catalog and to this order. Stock goes up when the order is received.
      </Text>
      <Field
        label="Part number"
        value={partNumber}
        onChangeText={setPartNumber}
        autoCapitalize="characters"
        autoCorrect={false}
      />
      <Field label="Description" value={description} onChangeText={setDescription} />
      <View style={styles.fieldRow}>
        <View style={{ flex: 1 }}>
          <Field label="Quantity" value={quantity} onChangeText={setQuantity} keyboardType="number-pad" />
        </View>
        <View style={{ flex: 1 }}>
          <Field label="Unit cost" value={price} onChangeText={setPrice} keyboardType="decimal-pad" />
        </View>
      </View>
      <View style={styles.fieldRow}>
        <View style={{ flex: 1 }}>
          <Field
            label="Selling price"
            value={sellingPrice}
            onChangeText={setSellingPrice}
            keyboardType="decimal-pad"
            placeholder="Optional"
          />
        </View>
        {tracked ? (
          <View style={{ flex: 1 }}>
            <Field
              label="Core charge"
              value={core}
              onChangeText={setCore}
              keyboardType="decimal-pad"
              placeholder="Optional"
            />
          </View>
        ) : null}
      </View>
      <SwitchRow label="Track inventory" value={tracked} onValueChange={setTracked} />
    </SimpleModal>
  );
}

const styles = StyleSheet.create({
  row: { flexDirection: "row", justifyContent: "space-between", alignItems: "center", gap: 8 },
  partNumber: { fontSize: 15, fontWeight: "700", flex: 1 },
  total: { fontSize: 15, fontWeight: "700" },
  actions: { flexDirection: "row", flexWrap: "wrap", gap: 8, marginTop: 6 },
  actionBtn: {
    flexDirection: "row",
    alignItems: "center",
    gap: 6,
    borderWidth: 1,
    borderRadius: 8,
    paddingHorizontal: 12,
    paddingVertical: 7,
  },
  fieldRow: { flexDirection: "row", gap: 10 },
});
