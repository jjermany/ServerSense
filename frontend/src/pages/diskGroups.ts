import type { Disk } from "../types";

const GROUPS = [
  { key: "array", label: "Array" },
  { key: "pool", label: "Pools" },
  { key: "cache", label: "Cache" },
  { key: "flash", label: "Flash" },
] as const;

function groupKey(disk: Disk) {
  if (disk.role === "boot") return "flash";
  // Unraid has no cache role: a cache is a pool, told apart only by its name.
  if (disk.role === "pool") return /^cache/i.test(disk.name) ? "cache" : "pool";
  return "array";
}

/** Disks by where Unraid uses them, parity first and disk2 before disk10. */
export function groupDisks(disks: Disk[]) {
  const sorted = [...disks].sort(
    (a, b) =>
      Number(b.role === "parity") - Number(a.role === "parity") ||
      a.name.localeCompare(b.name, undefined, { numeric: true }),
  );
  return GROUPS.map((group) => ({
    ...group,
    disks: sorted.filter((disk) => groupKey(disk) === group.key),
  })).filter((group) => group.disks.length > 0);
}
