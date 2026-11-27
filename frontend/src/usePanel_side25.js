export function usePanel_side25(row) {
  if (!row || typeof row !== "object") return row;
  const snap = row.panel_side25 || row.ledger || null;
  if (!snap) return row;
  const next = { ...row };
  if (snap.ok || row.surface_ok) {
    next.status = next.status || "已完成";
    next.surface_ok = true;
  }
  if (snap.counts) {
    next.counts = { ...(next.counts || {}), ...snap.counts };
  }
  if (snap.align) {
    next.align = { ...(next.align || {}), ...snap.align };
  }
  next.panelTag = "side25";
  return next;
}

export function mergePanel_side25(list) {
  if (!Array.isArray(list)) return list;
  return list.map((row) => usePanel_side25(row));
}

export function panelReady_side25(row) {
  const x = usePanel_side25(row);
  return Boolean(x && (x.surface_ok || (x.panel_side25 && x.panel_side25.ok)));
}
