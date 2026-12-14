
import type { NetworkCable, NetworkDevice } from '../types/network';
import type { AnnotationItem } from '../types/annotations';

export interface SavedTopology {
  devices: NetworkDevice[];
  cables: NetworkCable[];
  annotations: AnnotationItem[];
}

export const BLANK_TOPOLOGY: SavedTopology = {
  devices: [],
  cables: [],
  annotations: [],
};

export function topologyKey(userId: number): string {
  return `netrouteai_topology_v1:u${userId}`;
}

function isArray(value: unknown): value is unknown[] {
  return Array.isArray(value);
}

export function loadTopology(userId: number | null): SavedTopology {
  if (userId === null) return { ...BLANK_TOPOLOGY, devices: [], cables: [], annotations: [] };
  try {
    const raw = localStorage.getItem(topologyKey(userId));
    if (!raw) return { devices: [], cables: [], annotations: [] };
    const parsed = JSON.parse(raw) as Partial<SavedTopology>;
    return {
      devices: isArray(parsed.devices) ? (parsed.devices as NetworkDevice[]) : [],
      cables: isArray(parsed.cables) ? (parsed.cables as NetworkCable[]) : [],
      annotations: isArray(parsed.annotations) ? (parsed.annotations as AnnotationItem[]) : [],
    };
  } catch {
    return { devices: [], cables: [], annotations: [] };
  }
}

export interface SaveResult {
  ok: boolean;
  error?: string;
}

export function saveTopology(
  userId: number | null,
  topology: SavedTopology
): SaveResult {
  if (userId === null) {
    return { ok: false, error: 'No account is signed in, so there is nowhere to save.' };
  }
  try {
    localStorage.setItem(
      topologyKey(userId),
      JSON.stringify({
        devices: topology.devices,
        cables: topology.cables,
        annotations: topology.annotations,
      }),
    );
    return { ok: true };
  } catch (error) {
    const detail = error instanceof Error ? error.message : String(error);
    const quota =
      error instanceof DOMException &&
      (error.name === 'QuotaExceededError' || error.name === 'NS_ERROR_DOM_QUOTA_REACHED');
    return {
      ok: false,
      error: quota
        ? 'This browser is out of local storage space, so the canvas was not saved. It still works in this session, but it will be gone when you sign out.'
        : `The canvas could not be saved: ${detail}`,
    };
  }
}

export function clearTopology(userId: number | null): void {
  if (userId === null) return;
  try {
    localStorage.removeItem(topologyKey(userId));
  } catch {
  }
}

export function hasSavedTopology(userId: number | null): boolean {
  if (userId === null) return false;
  try {
    return localStorage.getItem(topologyKey(userId)) !== null;
  } catch {
    return false;
  }
}
