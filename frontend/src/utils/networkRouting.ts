import { NetworkCable, NetworkDevice, PacketHop } from '../types/network';

export interface RouteDiscoveryResult {
  success: boolean;
  hops: PacketHop[];
  devicesPath: string[];
  error?: string;
  droppedAtDeviceId?: string;
  basis: 'measured' | 'canvas';
}

function downInterface(
  hops: PacketHop[],
  deviceMap: Map<string, NetworkDevice>
): { error: string; droppedAtDeviceId: string } | null {
  for (const hop of hops) {
    const fromDev = deviceMap.get(hop.fromDeviceId);
    const toDev = deviceMap.get(hop.toDeviceId);

    const fromIf = fromDev?.interfaces.find((i) => i.id === hop.fromPort);
    const toIf = toDev?.interfaces.find((i) => i.id === hop.toPort);

    if (fromIf?.status === 'down') {
      return {
        error: `Interface ${hop.fromPort} on ${fromDev?.name || hop.fromDeviceId} is administratively DOWN`,
        droppedAtDeviceId: hop.fromDeviceId,
      };
    }

    if (toIf?.status === 'down') {
      return {
        error: `Interface ${hop.toPort} on ${toDev?.name || hop.toDeviceId} is administratively DOWN`,
        droppedAtDeviceId: hop.toDeviceId,
      };
    }
  }
  return null;
}

export function routeAlongPath(
  sourceDeviceId: string,
  targetDeviceId: string,
  devices: NetworkDevice[],
  cables: NetworkCable[],
  chain: string[]
): RouteDiscoveryResult | null {
  if (
    chain.length < 2 ||
    chain[0] !== sourceDeviceId ||
    chain[chain.length - 1] !== targetDeviceId
  ) {
    return null;
  }

  const deviceMap = new Map<string, NetworkDevice>();
  devices.forEach((d) => deviceMap.set(d.id, d));

  const hops: PacketHop[] = [];

  for (let i = 0; i < chain.length - 1; i++) {
    const fromDeviceId = chain[i];
    const toDeviceId = chain[i + 1];
    if (fromDeviceId === toDeviceId) return null;

    const fromDev = deviceMap.get(fromDeviceId);
    const toDev = deviceMap.get(toDeviceId);
    if (!fromDev || !toDev) return null;
    if (fromDev.status !== 'running' || toDev.status !== 'running') return null;

    const cable = cables.find(
      (c) =>
        c.status === 'active' &&
        ((c.fromDeviceId === fromDeviceId && c.toDeviceId === toDeviceId) ||
          (c.fromDeviceId === toDeviceId && c.toDeviceId === fromDeviceId))
    );
    if (!cable) return null;

    const forwards = cable.fromDeviceId === fromDeviceId;
    hops.push({
      fromDeviceId,
      toDeviceId,
      cableId: cable.id,
      hopIndex: i,
      fromPort: forwards ? cable.fromPort : cable.toPort,
      toPort: forwards ? cable.toPort : cable.fromPort,
    });
  }

  const down = downInterface(hops, deviceMap);
  if (down) {
    return { success: false, hops, devicesPath: chain, basis: 'measured', ...down };
  }

  return { success: true, hops, devicesPath: chain, basis: 'measured' };
}

export function discoverRoute(
  sourceDeviceId: string,
  targetDeviceId: string,
  devices: NetworkDevice[],
  cables: NetworkCable[],
  preferredPath?: string[]
): RouteDiscoveryResult {
  if (sourceDeviceId === targetDeviceId) {
    return {
      success: false,
      hops: [],
      devicesPath: [sourceDeviceId],
      error: 'Source and destination cannot be the same device',
      basis: 'canvas',
    };
  }

  const deviceMap = new Map<string, NetworkDevice>();
  devices.forEach((d) => deviceMap.set(d.id, d));

  const sourceDevice = deviceMap.get(sourceDeviceId);
  const targetDevice = deviceMap.get(targetDeviceId);

  if (!sourceDevice || !targetDevice) {
    return {
      success: false,
      hops: [],
      devicesPath: [],
      error: 'Source or target device not found in topology',
      basis: 'canvas',
    };
  }

  if (sourceDevice.status === 'stopped') {
    return {
      success: false,
      hops: [],
      devicesPath: [],
      error: `Source device '${sourceDevice.name}' is stopped`,
      basis: 'canvas',
    };
  }
  if (targetDevice.status === 'stopped') {
    return {
      success: false,
      hops: [],
      devicesPath: [],
      error: `Target device '${targetDevice.name}' is stopped`,
      basis: 'canvas',
    };
  }

  if (preferredPath && preferredPath.length >= 2) {
    const measured = routeAlongPath(
      sourceDeviceId,
      targetDeviceId,
      devices,
      cables,
      preferredPath
    );
    if (measured) return measured;
  }

  interface Edge {
    neighborId: string;
    cable: NetworkCable;
    fromPort: string;
    toPort: string;
  }

  const adj = new Map<string, Edge[]>();
  devices.forEach((d) => {
    if (d.status === 'running') adj.set(d.id, []);
  });

  cables.forEach((cable) => {
    if (cable.status !== 'active') return;

    const fromDev = deviceMap.get(cable.fromDeviceId);
    const toDev = deviceMap.get(cable.toDeviceId);
    if (!fromDev || !toDev) return;
    if (fromDev.status !== 'running' || toDev.status !== 'running') return;

    if (!adj.has(cable.fromDeviceId)) adj.set(cable.fromDeviceId, []);
    if (!adj.has(cable.toDeviceId)) adj.set(cable.toDeviceId, []);

    adj.get(cable.fromDeviceId)!.push({
      neighborId: cable.toDeviceId,
      cable,
      fromPort: cable.fromPort,
      toPort: cable.toPort,
    });

    adj.get(cable.toDeviceId)!.push({
      neighborId: cable.fromDeviceId,
      cable,
      fromPort: cable.toPort,
      toPort: cable.fromPort,
    });
  });

  interface QueueItem {
    deviceId: string;
    hops: PacketHop[];
    devicePath: string[];
  }

  const queue: QueueItem[] = [
    {
      deviceId: sourceDeviceId,
      hops: [],
      devicePath: [sourceDeviceId],
    },
  ];

  const visited = new Set<string>();
  visited.add(sourceDeviceId);

  while (queue.length > 0) {
    const current = queue.shift()!;

    if (current.deviceId === targetDeviceId) {
      const down = downInterface(current.hops, deviceMap);
      if (down) {
        return {
          success: false,
          hops: current.hops,
          devicesPath: current.devicePath,
          basis: 'canvas',
          ...down,
        };
      }

      return {
        success: true,
        hops: current.hops,
        devicesPath: current.devicePath,
        basis: 'canvas',
      };
    }

    const neighbors = adj.get(current.deviceId) || [];
    for (const edge of neighbors) {
      if (!visited.has(edge.neighborId)) {
        visited.add(edge.neighborId);

        const newHop: PacketHop = {
          fromDeviceId: current.deviceId,
          toDeviceId: edge.neighborId,
          cableId: edge.cable.id,
          hopIndex: current.hops.length,
          fromPort: edge.fromPort,
          toPort: edge.toPort,
        };

        queue.push({
          deviceId: edge.neighborId,
          hops: [...current.hops, newHop],
          devicePath: [...current.devicePath, edge.neighborId],
        });
      }
    }
  }

  return {
    success: false,
    hops: [],
    devicesPath: [],
    error: `No route found between ${sourceDevice.name} and ${targetDevice.name}. Verify cable connections.`,
    basis: 'canvas',
  };
}

export function getPointOnCable(
  x1: number,
  y1: number,
  x2: number,
  y2: number,
  controlPoint: { x: number; y: number } | null,
  t: number
): { x: number; y: number } {
  const clampedT = Math.max(0, Math.min(1, t));

  if (!controlPoint) {
    return {
      x: x1 + (x2 - x1) * clampedT,
      y: y1 + (y2 - y1) * clampedT,
    };
  }

  const u = 1 - clampedT;
  const tt = clampedT * clampedT;
  const uu = u * u;

  const x = uu * x1 + 2 * u * clampedT * controlPoint.x + tt * x2;
  const y = uu * y1 + 2 * u * clampedT * controlPoint.y + tt * y2;

  return { x, y };
}
