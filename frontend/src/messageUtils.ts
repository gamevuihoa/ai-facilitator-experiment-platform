import type { Message } from "./types";

export function mergeMessages<T extends Message>(current: T[], incoming: T[]): T[] {
  const bySequence = new Map(current.map((item) => [item.sequence, item]));
  incoming.forEach((item) => bySequence.set(item.sequence, item));
  return [...bySequence.values()].sort((a, b) => a.sequence - b.sequence);
}
