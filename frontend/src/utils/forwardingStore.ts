import type { RoutingMethod } from './api';

export interface MeasuredForwarding {
  source: string;
  destination: string;
  method: RoutingMethod | null;
  path: string[];
}

const entries = new Map<string, MeasuredForwarding>();

const pairKey = (source: string, destination: string) =>
  `${source}\u0000${destination}`;

export function recordMeasuredForwarding(entry: MeasuredForwarding): void {
  if (entry.path.length < 2) return;
  entries.set(pairKey(entry.source, entry.destination), entry);
}

export function forgetMeasuredForwarding(source: string, destination: string): void {
  entries.delete(pairKey(source, destination));
}

export function getMeasuredForwarding(
  source: string,
  destination: string
): MeasuredForwarding | null {
  return entries.get(pairKey(source, destination)) ?? null;
}

export function clearMeasuredForwarding(): void {
  entries.clear();
}
