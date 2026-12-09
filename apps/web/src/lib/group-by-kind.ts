/** Consecutive items of one kind, in the order they arrived. */
export function groupByKind<T extends { kind?: string | null }>(
  items: T[],
): Array<{ kind: string; items: T[] }> {
  const groups: Array<{ kind: string; items: T[] }> = [];
  for (const item of items) {
    const kind = item.kind ?? "other titles";
    const last = groups[groups.length - 1];
    if (last && last.kind === kind) last.items.push(item);
    else groups.push({ kind, items: [item] });
  }
  return groups;
}
