const number = new Intl.NumberFormat(undefined, { maximumFractionDigits: 2 });

export function formatReading(value: number | null | undefined, unit = "") {
  return value == null ? "—" : `${number.format(value)}${unit}`;
}

export function formatMemory(mib: number | null | undefined) {
  return mib != null && mib >= 1024 ? formatReading(mib / 1024, " GiB") : formatReading(mib, " MiB");
}

export function formatUptime(seconds: number | null | undefined) {
  if (seconds == null) return "—";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor(seconds / 3600) % 24;
  const minutes = Math.floor(seconds / 60) % 60;
  if (days > 0) return `${days} d ${hours} h`;
  if (hours > 0) return `${hours} h ${minutes} min`;
  if (minutes > 0) return `${minutes} min ${seconds % 60} s`;
  return `${seconds} s`;
}
