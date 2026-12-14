export type DeviceType = 'router' | 'switch' | 'pc';

export type InterfaceStatus = 'up' | 'down';

export type DeviceStatus = 'running' | 'stopped';

export interface NetworkInterface {
  id: string;
  name: string;
  ipAddress: string;
  subnetMask: string;
  status: InterfaceStatus;
  macAddress: string;
  connectedTo: {
    deviceId: string;
    interfaceId: string;
    cableId: string;
  } | null;
}

export interface DeviceCLIConfig {
  hostname: string;
  banner?: string;
  enableSecret?: string;
  history: string[];
}

export interface NetworkDevice {
  id: string;
  name: string;
  type: DeviceType;
  x: number;
  y: number;
  ipAddress: string;
  subnetMask: string;
  gateway: string;
  macAddress: string;
  interfaces: NetworkInterface[];
  ospfArea?: number;
  model: string;
  iosVersion: string;
  uptime: string;
  cliConfig: DeviceCLIConfig;
  status: DeviceStatus;
}

export interface NetworkCable {
  id: string;
  fromDeviceId: string;
  fromPort: string;
  toDeviceId: string;
  toPort: string;
  controlPoint: { x: number; y: number } | null;
  status: 'active' | 'down';
  cableType: 'straight-through' | 'crossover' | 'fiber' | 'serial';
  addressClass?: 'A' | 'B' | 'C';
  subnet?: string;
  subnetMask?: string;
  sourceIp?: string;
  targetIp?: string;
  ospfArea?: number;
  cost?: number;
  bandwidth?: number;
  latency?: number;
  lossProbability?: number;
  delay?: number;
  packetLoss?: number;
  currentPackets?: number;
}

export interface PacketHop {
  fromDeviceId: string;
  toDeviceId: string;
  cableId: string;
  hopIndex: number;
  fromPort: string;
  toPort: string;
}

export interface PacketLogEntry {
  id: string;
  timestamp: string;
  message: string;
  type: 'info' | 'success' | 'warn' | 'error';
  hop?: number;
}

export interface Packet {
  id: string;
  source: string;
  destination: string;
  route: string[];
  currentHop: number;
  progress: number;
  color: string;
  status: 'routing' | 'transmitting' | 'success' | 'failed' | 'dropped';
  droppedAtHop?: number;
  dropReason?: string;
  logs: PacketLogEntry[];
  createdAt: number;
}

export interface PacketSimulationState {
  active: boolean;
  sourceId: string | null;
  targetId: string | null;
  hops: PacketHop[];
  currentHopIndex: number;
  hopProgress: number;
  status: 'idle' | 'routing' | 'transmitting' | 'waiting' | 'success' | 'failed';
  droppedAtHop?: number;
  message: string;
  logs: PacketLogEntry[];
}

export interface PacketGeneratorConfig {
  packetCount: number;
  intervalMs: number;
  sourceId: string;
  destinationId: string;
  running: boolean;
}

export interface SimulationMetrics {
  packetsSent: number;
  packetsDelivered: number;
  packetsDropped: number;
  packetDeliveryRatio: number;
  averageDelay: number;
  throughput: number;
  linkUtilization: number;
  activeFlows: number;
  failedLinks: number;
  aiRouteChanges: number;
  averageHopCount: number;
}

export type ActiveNavTab =
  | 'home'
  | 'designer'
  | 'analytics'
  | 'settings';
