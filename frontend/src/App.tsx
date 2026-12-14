
import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { Brain, X, XCircle } from 'lucide-react';
import {
  ActiveNavTab,
  DeviceType,
  NetworkCable,
  NetworkDevice,
  NetworkInterface,
  Packet,
  PacketGeneratorConfig,
  PacketSimulationState,
} from './types/network';
import {
  getStarTopology,
  getMeshTopology,
  getRingTopology,
  getTreeTopology,
  getBusTopology,
  createRouterInterfaces,
  createSwitchInterfaces,
  createPCInterfaces,
} from './utils/presetTopologies';
import { discoverRoute, type RouteDiscoveryResult } from './utils/networkRouting';
import {
  uploadTopology,
  getAiRouteRecommendation,
  deployLab,
  getDeployState,
  previewAddresses,
  teardownDeployedLab,
  ROUTING_METHOD_LABELS,
  type AddressClass,
  type AiRouteRecommendation,
  type DeployResult,
  type DeployState,
  type DeployTopologyPayload,
} from './utils/api';
import {
  clearMeasuredForwarding,
  getMeasuredForwarding,
  type MeasuredForwarding,
} from './utils/forwardingStore';
import { createPacket, advancePacket } from './utils/simulationEngine';
import { LiveMetricsPanel } from './components/LiveMetricsPanel';
import { LabDeployBar } from './components/LabDeployBar';
import { Navbar } from './components/Navbar';
import { Sidebar } from './components/Sidebar';
import { Toolbar } from './components/Toolbar';
import { DevicePalette } from './components/DevicePalette';
import { NetworkCanvas } from './components/NetworkCanvas';
import { DevicePropertiesPanel } from './components/DevicePropertiesPanel';
import { CablePropertiesPanel } from './components/CablePropertiesPanel';
import { InterfaceModal } from './components/InterfaceModal';
import { CiscoCLIModal } from './components/CiscoCLIModal';
import { PacketSimulatorModal } from './components/PacketSimulatorModal';
import { DrawingPalette } from './components/DrawingPalette';
import {
  AnnotationItem,
  DrawingPaletteSettings,
  DrawingTool,
  DEFAULT_DRAWING_SETTINGS,
} from './types/annotations';
import { HomeView } from './components/views/HomeView';
import { AuthScreen, AuthLoading } from './components/auth/AuthScreen';
import { fetchCurrentUser, logoutUser, type AuthUser } from './utils/auth';
import { AnalyticsView } from './components/views/AnalyticsView';
import { SettingsModal } from './components/views/SettingsModal';
import { clearTopology, loadTopology, saveTopology } from './utils/topologyStore';


type PresetName = 'star' | 'mesh' | 'tree' | 'bus' | 'ring';

function describeRouteBasis(
  basis: RouteDiscoveryResult['basis'],
  measured: MeasuredForwarding | null
): string {
  if (basis === 'measured') {
    return measured?.method
      ? `the lab-measured ${ROUTING_METHOD_LABELS[measured.method]} path`
      : 'the path the lab measured (it matches neither candidate exactly)';
  }
  return measured
    ? 'a shortest-hop preview (the measured path no longer maps onto this canvas)'
    : 'a shortest-hop preview of the canvas, not a lab measurement';
}

export default function App() {
  const [activeTab, setActiveTab] = useState<ActiveNavTab>('home');

  const [user, setUser] = useState<AuthUser | null>(null);
  const [authResolved, setAuthResolved] = useState(false);
  const [authOpen, setAuthOpen] = useState(false);

  useEffect(() => {
    let cancelled = false;
    fetchCurrentUser()
      .then((found) => {
        if (!cancelled) setUser(found);
      })
      .catch(() => {
        if (!cancelled) setUser(null);
      })
      .finally(() => {
        if (!cancelled) setAuthResolved(true);
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleAuthenticated = useCallback((next: AuthUser) => {
    setUser(next);
    setAuthOpen(false);
  }, []);

  const handleSignOut = useCallback(() => {
    void logoutUser().finally(() => {
      setUser(null);
      setActiveTab('home');
    });
  }, []);

  const [devices, setDevices] = useState<NetworkDevice[]>([]);
  const [cables, setCables] = useState<NetworkCable[]>([]);

  const [selectedDeviceId, setSelectedDeviceId] = useState<string | null>(null);
  const [selectedDeviceIds, setSelectedDeviceIds] = useState<string[]>([]);
  const [selectedCableId, setSelectedCableId] = useState<string | null>(null);

  const [annotations, setAnnotations] = useState<AnnotationItem[]>([]);

  const [selectedAnnotationId, setSelectedAnnotationId] = useState<string | null>(null);
  const [selectedAnnotationIds, setSelectedAnnotationIds] = useState<string[]>([]);

  const [isDrawingPaletteOpen, setIsDrawingPaletteOpen] = useState<boolean>(false);
  const [activeDrawingTool, setActiveDrawingTool] = useState<DrawingTool>('select');
  const [drawingSettings, setDrawingSettings] = useState<DrawingPaletteSettings>(DEFAULT_DRAWING_SETTINGS);
  const [recentColors, setRecentColors] = useState<string[]>([
    '#06B6D4',
    '#0284C7',
    '#10B981',
    '#F59E0B',
    '#EF4444',
    '#8B5CF6',
  ]);
  const [isMarqueeMode, setIsMarqueeMode] = useState<boolean>(false);

  const [isConnectMode, setIsConnectMode] = useState<boolean>(false);
  const [connectSourceDevice, setConnectSourceDevice] = useState<NetworkDevice | null>(null);
  const [connectSourceInterface, setConnectSourceInterface] = useState<NetworkInterface | null>(null);

  const [interfaceModalOpen, setInterfaceModalOpen] = useState<boolean>(false);
  const [interfaceModalTargetDevice, setInterfaceModalTargetDevice] = useState<NetworkDevice | null>(null);
  const [interfaceModalStep, setInterfaceModalStep] = useState<'source' | 'target'>('source');

  const [cliModalOpen, setCliModalOpen] = useState<boolean>(false);
  const [cliTargetDevice, setCliTargetDevice] = useState<NetworkDevice | null>(null);

  const [packetSimModalOpen, setPacketSimModalOpen] = useState<boolean>(false);

  const [aiRouteResult, setAiRouteResult] = useState<AiRouteRecommendation | null>(null);
  const [aiRoutePair, setAiRoutePair] = useState<{ source: string; destination: string } | null>(
    null
  );
  const [isAiAnalyzing, setIsAiAnalyzing] = useState<boolean>(false);
  const [aiError, setAiError] = useState<string | null>(null);

  const [settingsModalOpen, setSettingsModalOpen] = useState<boolean>(false);

  const [, setPlan] = useState<DeployResult | null>(null);
  const [deployState, setDeployState] = useState<DeployState | null>(null);
  const [isPlanning, setIsPlanning] = useState<boolean>(false);
  const [isDeploying, setIsDeploying] = useState<boolean>(false);
  const [labMessage, setLabMessage] = useState<{ kind: 'ok' | 'bad'; text: string } | null>(null);
  const [storageError, setStorageError] = useState<string | null>(null);

  const [simulationState, setSimulationState] = useState<PacketSimulationState>({
    active: false,
    sourceId: null,
    targetId: null,
    hops: [],
    currentHopIndex: 0,
    hopProgress: 0,
    status: 'idle',
    message: '',
    logs: [],
  });

  const [packets, setPackets] = useState<Packet[]>([]);
  const packetsRef = useRef<Packet[]>([]);
  const [packetGeneratorConfig, setPacketGeneratorConfig] = useState<PacketGeneratorConfig>({
    packetCount: 100,
    intervalMs: 100,
    sourceId: '',
    destinationId: '',
    running: false,
  });
  const packetGenIntervalRef = useRef<NodeJS.Timeout | null>(null);
  const packetTickRef = useRef<NodeJS.Timeout | null>(null);

  const animFrameRef = useRef<number | null>(null);
  const animTimeoutRef = useRef<NodeJS.Timeout | null>(null);

  const userId = user?.id ?? null;
  const [hydratedFor, setHydratedFor] = useState<number | null>(null);

  useEffect(() => {
    if (userId === null) {
      setDevices([]);
      setCables([]);
      setAnnotations([]);
      setSelectedDeviceId(null);
      setSelectedDeviceIds([]);
      setSelectedCableId(null);
      setSelectedAnnotationId(null);
      setSelectedAnnotationIds([]);
      setHydratedFor(null);
      return;
    }
    const saved = loadTopology(userId);
    setDevices(saved.devices);
    setCables(saved.cables);
    setAnnotations(saved.annotations);
    setSelectedDeviceId(saved.devices[0]?.id ?? null);
    setSelectedDeviceIds([]);
    setSelectedCableId(null);
    setSelectedAnnotationId(null);
    setSelectedAnnotationIds([]);
    setHydratedFor(userId);
  }, [userId]);

  useEffect(() => {
    if (userId === null || hydratedFor !== userId) return;
    const result = saveTopology(userId, { devices, cables, annotations });
    if (!result.ok) setStorageError(result.error ?? 'The canvas could not be saved.');
  }, [userId, hydratedFor, devices, cables, annotations]);

  useEffect(() => {
    clearMeasuredForwarding();
  }, [userId]);

  useEffect(() => {
    const tick = () => {
      const current = packetsRef.current;
      if (current.length > 0) {
        const cableUpdates = new Map<string, number>();
        const updated = current.map((packet) => {
          if (packet.status !== 'routing' && packet.status !== 'transmitting') return packet;
          const { packet: advanced, cableUpdates: updates } = advancePacket(packet, cables);
          updates.forEach((delta, cableId) => {
            cableUpdates.set(cableId, (cableUpdates.get(cableId) || 0) + delta);
          });
          return advanced;
        });
        if (cableUpdates.size > 0) {
          setCables((prevCables) =>
            prevCables.map((c) => {
              const delta = cableUpdates.get(c.id);
              if (!delta) return c;
              const newCount = Math.max(0, (c.currentPackets ?? 0) + delta);
              return { ...c, currentPackets: newCount };
            })
          );
        }
        packetsRef.current = updated;
        setPackets(updated);
      }
      packetTickRef.current = setTimeout(tick, 16);
    };
    packetTickRef.current = setTimeout(tick, 16);
    return () => {
      if (packetTickRef.current) clearTimeout(packetTickRef.current);
    };
  }, [cables, devices]);

  const handleStartPacketGenerator = (config: PacketGeneratorConfig) => {
    setPacketGeneratorConfig(config);
    void refreshAiRoute(config.sourceId, config.destinationId);
    let sent = 0;
    const sendPacket = () => {
      if (sent >= config.packetCount) {
        setPacketGeneratorConfig((prev) => ({ ...prev, running: false }));
        return;
      }
      const packet = createPacket(
        config.sourceId,
        config.destinationId,
        devices,
        cables,
        getMeasuredForwarding(config.sourceId, config.destinationId)?.path
      );
      if (packet) {
        const next = [...packetsRef.current, packet];
        packetsRef.current = next;
        setPackets(next);
      }
      sent++;
      packetGenIntervalRef.current = setTimeout(sendPacket, config.intervalMs);
    };
    sendPacket();
  };

  const handleStopPacketGenerator = () => {
    if (packetGenIntervalRef.current) clearTimeout(packetGenIntervalRef.current);
    setPacketGeneratorConfig((prev) => ({ ...prev, running: false }));
  };

  useEffect(() => {
    return () => {
      if (animFrameRef.current) cancelAnimationFrame(animFrameRef.current);
      if (animTimeoutRef.current) clearTimeout(animTimeoutRef.current);
    };
  }, []);

  const handleSaveTopology = () => {
    const result = saveTopology(userId, { devices, cables, annotations });
    if (result.ok) {
      setStorageError(null);
      alert('Network topology & annotations saved for this account.');
    } else {
      setStorageError(result.error ?? 'The canvas could not be saved.');
    }
  };

  const handleLoadTopology = () => {
    const saved = loadTopology(userId);
    if (!saved.devices.length) {
      alert('No saved topology for this account.');
      return;
    }
    setDevices(saved.devices);
    setCables(saved.cables);
    setAnnotations(saved.annotations);
    setSelectedDeviceId(saved.devices[0]?.id ?? null);
    setSelectedDeviceIds([]);
    setSelectedCableId(null);
    setSelectedAnnotationId(null);
    setSelectedAnnotationIds([]);
    alert('Topology & annotations restored for this account.');
  };

  const aiRunRef = useRef(0);
  const refreshAiRoute = useCallback(
    async (source: string, destination: string) => {
      if (devices.length < 2 || !source || !destination || source === destination) return;

      const run = ++aiRunRef.current;
      setIsAiAnalyzing(true);
      setAiError(null);
      setAiRouteResult(null);
      setAiRoutePair(null);

      try {
        const backendTopology = {
          devices: devices.map((d) => ({
            id: d.id,
            type: d.type,
            name: d.name,
            x: d.x,
            y: d.y,
            ip_address: d.ipAddress || undefined,
            gateway: d.gateway || undefined,
          })),
          links: cables.map((c) => ({
            source: c.fromDeviceId,
            target: c.toDeviceId,
            cost: c.cost,
            bandwidth: c.bandwidth,
            latency: c.latency,
            loss_probability: c.lossProbability,
          })),
          auto_ip: true,
        };

        const { topology_id } = await uploadTopology(backendTopology);
        const result = await getAiRouteRecommendation(topology_id, source, destination);
        if (run !== aiRunRef.current) return;
        setAiRouteResult(result);
        setAiRoutePair({ source, destination });
      } catch (e: any) {
        if (run !== aiRunRef.current) return;
        setAiError(e.message || 'AI analysis failed');
        console.error('AI route error:', e);
      } finally {
        if (run === aiRunRef.current) setIsAiAnalyzing(false);
      }
    },
    [devices, cables]
  );

  const measuredForPair = aiRoutePair
    ? getMeasuredForwarding(aiRoutePair.source, aiRoutePair.destination)
    : null;
  const highlightedPath = measuredForPair?.path ?? aiRouteResult?.best_route ?? [];

  const aiPathCableIds = new Set<string>();
  for (let i = 0; i < highlightedPath.length - 1; i++) {
    const cable = cables.find(
      (c) =>
        (c.fromDeviceId === highlightedPath[i] && c.toDeviceId === highlightedPath[i + 1]) ||
        (c.fromDeviceId === highlightedPath[i + 1] && c.toDeviceId === highlightedPath[i])
    );
    if (cable) aiPathCableIds.add(cable.id);
  }

  const handleSelectPreset = (preset: PresetName) => {
    let newTop: { devices: NetworkDevice[]; cables: NetworkCable[] };
    switch (preset) {
      case 'star':
        newTop = getStarTopology();
        break;
      case 'mesh':
        newTop = getMeshTopology();
        break;
      case 'tree':
        newTop = getTreeTopology();
        break;
      case 'bus':
        newTop = getBusTopology();
        break;
      case 'ring':
        newTop = getRingTopology();
        break;
      default:
        newTop = { devices: [], cables: [] };
        break;
    }
    setDevices(newTop.devices);
    setCables(newTop.cables);
    setSelectedDeviceId(newTop.devices[0]?.id || null);
    setSelectedCableId(null);
    setIsConnectMode(false);
    setConnectSourceDevice(null);
    setConnectSourceInterface(null);
    setLabMessage({
      kind: 'ok',
      text: 'Loaded a new topology. Build the lab from this canvas to measure it.',
    });
  };

  const handleResetCanvas = () => {
    if (confirm('Clear all devices and cables from the workspace?')) {
      setDevices([]);
      setCables([]);
      setSelectedDeviceId(null);
      setSelectedCableId(null);
    }
  };

  const handleAddDevice = (type: DeviceType, atX?: number, atY?: number) => {
    let prefix = 'PC';
    let defaultModel = 'Generic Workstation';
    let defaultIos = 'NetOS 11.4 Workstation Edition';
    let defaultInterfaces: NetworkInterface[] = [];

    if (type === 'router') {
      prefix = 'R';
      defaultModel = 'Cisco 2911 Integrated Services Router';
      defaultIos = 'Cisco IOS 15.5(3)M4b UNIVERSALK9';
      defaultInterfaces = createRouterInterfaces(8);
    } else if (type === 'switch') {
      prefix = 'SW';
      defaultModel = 'Cisco Catalyst 2960-24TT';
      defaultIos = 'Cisco IOS 15.0(2)SE4 LANBASEK9';
      defaultInterfaces = createSwitchInterfaces(4);
    } else {
      defaultInterfaces = createPCInterfaces();
    }

    const usedIds = new Set(devices.map((d) => d.id.toUpperCase()));
    let seq = 1;
    while (usedIds.has(`${prefix}${seq}`)) seq += 1;
    const id = `${prefix}${seq}`;
    const x = atX !== undefined ? atX : 250 + (devices.length % 5) * 140;
    const y = atY !== undefined ? atY : 200 + Math.floor(devices.length / 5) * 100;

    const newDevice: NetworkDevice = {
      id,
      name: id,
      type,
      x,
      y,
      status: 'running',
      ipAddress: '',
      subnetMask: '',
      gateway: '',
      macAddress: `00:1B:D4:${Math.floor(Math.random() * 89 + 10)}:${Math.floor(
        Math.random() * 89 + 10
      )}:${Math.floor(Math.random() * 89 + 10)}`,
      interfaces: defaultInterfaces,
      model: defaultModel,
      iosVersion: defaultIos,
      uptime: '1 day, 0 hours',
      cliConfig: {
        hostname: id,
        history: ['enable'],
      },
    };

    setDevices((prev) => [...prev, newDevice]);
    setSelectedDeviceId(id);
    setSelectedCableId(null);
  };

  const handleAddInterface = (device: NetworkDevice) => {
    let newIface: NetworkInterface;
    if (device.type === 'router') {
      const idx = device.interfaces.length;
      newIface = {
        id: `Gi0/${idx}`,
        name: `GigabitEthernet0/${idx}`,
        ipAddress: 'unassigned',
        subnetMask: '',
        status: 'up',
        macAddress: `00:1B:D4:AA:BB:0${idx}`,
        connectedTo: null,
      };
    } else if (device.type === 'switch') {
      const idx = device.interfaces.length + 1;
      newIface = {
        id: `Fa0/${idx}`,
        name: `FastEthernet0/${idx}`,
        ipAddress: 'unassigned',
        subnetMask: '',
        status: 'up',
        macAddress: `00:1E:F7:AA:BB:0${idx}`,
        connectedTo: null,
      };
    } else {
      return;
    }

    const updated: NetworkDevice = {
      ...device,
      interfaces: [...device.interfaces, newIface],
    };

    setDevices((prev) => prev.map((d) => (d.id === device.id ? updated : d)));
  };

  const handleMoveDevice = (deviceId: string, x: number, y: number) => {
    setDevices((prev) => prev.map((d) => (d.id === deviceId ? { ...d, x, y } : d)));
  };

  const handleMoveMultipleDevices = (moves: { id: string; x: number; y: number }[]) => {
    const moveMap = new Map<string, { x: number; y: number }>();
    moves.forEach((m) => moveMap.set(m.id, { x: m.x, y: m.y }));
    setDevices((prev) =>
      prev.map((d) => {
        const target = moveMap.get(d.id);
        return target ? { ...d, x: target.x, y: target.y } : d;
      })
    );
  };

  const handleSelectMultipleDevices = (deviceIds: string[]) => {
    setSelectedDeviceIds(deviceIds);
    setSelectedDeviceId(deviceIds.length > 0 ? deviceIds[0] : null);
    setSelectedCableId(null);
    setSelectedAnnotationId(null);
    setSelectedAnnotationIds([]);
  };

  const handleSelectAllDevices = () => {
    const allIds = devices.map((d) => d.id);
    setSelectedDeviceIds(allIds);
    setSelectedDeviceId(allIds[0] || null);
    setSelectedCableId(null);
    setSelectedAnnotationId(null);
    setSelectedAnnotationIds([]);
  };

  const handleUpdateCableControlPoint = (cableId: string, controlPoint: { x: number; y: number } | null) => {
    setCables((prev) => prev.map((c) => (c.id === cableId ? { ...c, controlPoint } : c)));
  };

  const handleUpdateCable = (updatedCable: NetworkCable) => {
    setCables((prev) =>
      prev.map((c) => (c.id === updatedCable.id ? updatedCable : c))
    );
  };

  const handleUpdateDevice = (updated: NetworkDevice) => {
    setDevices((prev) => prev.map((d) => (d.id === updated.id ? updated : d)));
  };


  const buildDeployPayload = useCallback((): DeployTopologyPayload => {
    const routerIds = new Set(devices.filter((d) => d.type === 'router').map((d) => d.id.toUpperCase()));
    const areaById = new Map(
      devices.map((d) => [d.id.toUpperCase(), d.ospfArea ?? 0] as const)
    );
    return {
      routers: devices
        .filter((d) => d.type === 'router')
        .map((d) => ({
          id: d.id,
          name: d.name,
          type: d.type,
          area: areaById.get(d.id.toUpperCase()) ?? 0,
        })),
      links: cables
        .filter((c) => routerIds.has(c.fromDeviceId.toUpperCase()) && routerIds.has(c.toDeviceId.toUpperCase()))
        .map((c) => ({
          id: c.id,
          source: c.fromDeviceId,
          target: c.toDeviceId,
          cost: c.cost ?? 10,
          area: c.ospfArea ?? areaById.get(c.fromDeviceId.toUpperCase()) ?? 0,
          address_class: (c.addressClass as AddressClass) || 'C',
          source_ip: c.sourceIp,
          target_ip: c.targetIp,
          subnet: c.subnet,
        })),
    };
  }, [devices, cables]);

  const adoptPlan = useCallback((result: DeployResult, drawn: NetworkCable[]) => {
    setPlan(result);
    const byId = new Map(result.links.map((l) => [l.id, l] as const));
    setCables((prev) =>
      prev.map((c) => {
        const allocated = byId.get(c.id);
        if (!allocated) {
          const { subnet, subnetMask, sourceIp, targetIp, ...rest } = c;
          return rest as NetworkCable;
        }
        return {
          ...c,
          subnet: allocated.subnet,
          subnetMask: allocated.mask,
          addressClass: (allocated.address_class as AddressClass) || c.addressClass,
          sourceIp: allocated.source_ip,
          targetIp: allocated.target_ip,
          cost: allocated.cost,
        };
      })
    );
    const routerIp = new Map(result.routers.map((r) => [r.id.toUpperCase(), r] as const));
    setDevices((prev) =>
      prev.map((d) => {
        const deployed = routerIp.get(d.id.toUpperCase());

        const portAddress = (portId: string): { ip: string; mask: string } | null => {
          const cable = drawn.find(
            (c) =>
              (c.fromDeviceId === d.id && c.fromPort === portId) ||
              (c.toDeviceId === d.id && c.toPort === portId)
          );
          if (!cable) return null;
          const allocated = byId.get(cable.id);
          if (!allocated) return null;
          const isSource = cable.fromDeviceId === d.id && cable.fromPort === portId;
          const ip = isSource ? allocated.source_ip : allocated.target_ip;
          if (!ip) return null;
          return { ip, mask: allocated.mask };
        };

        return {
          ...d,
          ipAddress: deployed?.ip || d.ipAddress,
          subnetMask:
            result.links.find(
              (l) => l.source === deployed?.id || l.target === deployed?.id
            )?.mask || d.subnetMask,
          interfaces: d.interfaces.map((i) => {
            if (!i.connectedTo) {
              return i.ipAddress === 'unassigned' || i.ipAddress === ''
                ? i
                : { ...i, ipAddress: 'unassigned', subnetMask: '' };
            }
            const address = portAddress(i.id);
            if (address) return { ...i, ipAddress: address.ip, subnetMask: address.mask };
            const cable = drawn.find((c) => c.id === i.connectedTo!.cableId);
            const hadAddress = cable ? Boolean(cable.sourceIp || cable.targetIp) : false;
            return hadAddress
              ? { ...i, ipAddress: 'unassigned', subnetMask: '' }
              : i;
          }),
        };
      })
    );
  }, []);

  const handlePlanAddresses = useCallback(async () => {
    setIsPlanning(true);
    setLabMessage(null);
    try {
      const result = await previewAddresses(buildDeployPayload());
      adoptPlan(result, cables);
      setLabMessage({
        kind: 'ok',
        text: result.notes?.length
          ? result.notes.join(' ')
          : 'Addresses allocated. Deploy to put them on the routers.',
      });
    } catch (err) {
      setLabMessage({ kind: 'bad', text: err instanceof Error ? err.message : String(err) });
    } finally {
      setIsPlanning(false);
    }
  }, [buildDeployPayload, adoptPlan, cables]);

  const deployableLinkIds = useMemo(() => {
    const routerIds = new Set(
      devices.filter((d) => d.type === 'router').map((d) => d.id.toUpperCase())
    );
    return new Set(
      cables
        .filter(
          (c) =>
            routerIds.has(c.fromDeviceId.toUpperCase()) &&
            routerIds.has(c.toDeviceId.toUpperCase())
        )
        .map((c) => c.id)
    );
  }, [devices, cables]);

  const unaddressedKey = useMemo(
    () =>
      cables
        .filter(
          (c) =>
            deployableLinkIds.has(c.id) && (!c.subnet || !c.sourceIp || !c.targetIp)
        )
        .map((c) => c.id)
        .sort()
        .join(','),
    [cables, deployableLinkIds]
  );
  const deviceKey = useMemo(() => devices.map((d) => d.id).sort().join(','), [devices]);
  const planKey = unaddressedKey ? `${unaddressedKey}|${deviceKey}` : '';
  const plannedKeyRef = useRef<string>('');
  const planRunRef = useRef(0);

  useEffect(() => {
    if (!planKey || planKey === plannedKeyRef.current || isPlanning) return;
    plannedKeyRef.current = planKey;
    const run = ++planRunRef.current;
    const payload = buildDeployPayload();
    (async () => {
      setIsPlanning(true);
      try {
        const result = await previewAddresses(payload);
        if (run !== planRunRef.current) return;
        adoptPlan(result, cables);
        setLabMessage(
          result.notes?.length ? { kind: 'ok', text: result.notes.join(' ') } : null
        );
        plannedKeyRef.current =
          result.links.length === payload.links.length ? '' : planKey;
      } catch (err) {
        if (run !== planRunRef.current) return;
        plannedKeyRef.current = planKey;
        setLabMessage({
          kind: 'bad',
          text: `Could not allocate an address for the new link: ${
            err instanceof Error ? err.message : String(err)
          }`,
        });
      } finally {
        if (run === planRunRef.current) setIsPlanning(false);
      }
    })();
  }, [planKey, buildDeployPayload, adoptPlan, isPlanning, cables]);

  const handleDeploy = useCallback(async () => {
    setIsDeploying(true);
    setLabMessage(null);
    try {
      const result = await deployLab(buildDeployPayload());
      adoptPlan(result, cables);
      const convergence = result.convergence;
      const convergenceNote = !convergence
        ? ''
        : convergence.converged
          ? ` OSPF finished converging after ${convergence.waited_seconds.toFixed(0)}s, so the lab is ready to measure.`
          : ` The lab is running, but OSPF had not finished converging after ${convergence.waited_seconds.toFixed(0)}s${
              convergence.detail ? ` (${convergence.detail})` : ''
            }.`;
      setLabMessage({
        kind: convergence && !convergence.converged ? 'bad' : 'ok',
        text:
          `Lab built from this canvas: ${result.routers.length} routers, ${result.links.length} links, areas ${result.areas.join(', ')}. Every address, cost and area was read back from the routers before this returned.` +
          convergenceNote +
          (result.notes?.length ? ` ${result.notes.join(' ')}` : ''),
      });
      setDeployState({
        source: 'designer',
        running: true,
        plan: { routers: result.routers, links: result.links, areas: result.areas },
        interfaces: result.interfaces,
      });
      clearMeasuredForwarding();
    } catch (err) {
      setLabMessage({ kind: 'bad', text: err instanceof Error ? err.message : String(err) });
    } finally {
      setIsDeploying(false);
    }
  }, [buildDeployPayload, adoptPlan, cables]);

  const handleTeardown = useCallback(async () => {
    setIsDeploying(true);
    setLabMessage(null);
    try {
      const result = await teardownDeployedLab();
      setLabMessage({
        kind: 'ok',
        text: result.removed ? 'Lab removed.' : `Nothing to remove. ${result.detail}`,
      });
      setDeployState({ source: null, running: false, plan: null, interfaces: null });
      clearMeasuredForwarding();
    } catch (err) {
      setLabMessage({ kind: 'bad', text: err instanceof Error ? err.message : String(err) });
    } finally {
      setIsDeploying(false);
    }
  }, []);

  useEffect(() => {
    let cancelled = false;
    getDeployState()
      .then((state) => {
        if (cancelled) return;
        setDeployState(state);
        if (state.source === 'designer' && state.plan) {
          setPlan({ ...state.plan, ok: true, lab_dir: '', replaced_containers: [], interfaces: state.interfaces || {} });
        }
      })
      .catch(() => {
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const labMatchesCanvas = useMemo(() => {
    if (!deployState) return true;
    if (!deployState.plan) return true;
    const planned = new Set(deployState.plan.routers.map((r) => r.id.toUpperCase()));
    const onCanvas = devices.filter((d) => d.type === 'router').map((d) => d.id.toUpperCase());
    if (planned.size !== onCanvas.length) return false;
    return onCanvas.every((id) => planned.has(id));
  }, [deployState, devices]);

  const deployedRouter = useCallback(
    (deviceId: string) => {
      if (!deployState?.plan || deployState.source !== 'designer') return null;
      return deployState.plan.routers.find((r) => r.id.toUpperCase() === deviceId.toUpperCase()) || null;
    },
    [deployState]
  );

  const deployedLink = useCallback(
    (cableId: string) => deployState?.plan?.links.find((l) => l.id === cableId) || null,
    [deployState]
  );

  const handleDeleteDevice = (deviceId: string) => {
    setCables((prev) =>
      prev.filter((c) => c.fromDeviceId !== deviceId && c.toDeviceId !== deviceId)
    );
    setDevices((prev) =>
      prev
        .filter((d) => d.id !== deviceId)
        .map((d) => ({
          ...d,
          interfaces: d.interfaces.map((i) =>
            i.connectedTo?.deviceId === deviceId
              ? { ...i, connectedTo: null, ipAddress: 'unassigned', subnetMask: '' }
              : i
          ),
        }))
    );
    if (selectedDeviceId === deviceId) {
      setSelectedDeviceId(null);
    }
    setSelectedDeviceIds((prev) => prev.filter((id) => id !== deviceId));
  };

  const handleDeleteMultipleDevices = (deviceIds: string[]) => {
    setCables((prev) =>
      prev.filter((c) => !deviceIds.includes(c.fromDeviceId) && !deviceIds.includes(c.toDeviceId))
    );
    setDevices((prev) =>
      prev
        .filter((d) => !deviceIds.includes(d.id))
        .map((d) => ({
          ...d,
          interfaces: d.interfaces.map((i) =>
            i.connectedTo && deviceIds.includes(i.connectedTo.deviceId)
              ? { ...i, connectedTo: null, ipAddress: 'unassigned', subnetMask: '' }
              : i
          ),
        }))
    );
    setSelectedDeviceId(null);
    setSelectedDeviceIds([]);
  };

  const handleDeleteCable = (cableId: string) => {
    const cable = cables.find((c) => c.id === cableId);
    if (cable) {
      setDevices((prev) =>
        prev.map((d) => {
          if (d.id === cable.fromDeviceId || d.id === cable.toDeviceId) {
            return {
              ...d,
              interfaces: d.interfaces.map((i) =>
                i.connectedTo?.cableId === cableId
                  ? { ...i, connectedTo: null, ipAddress: 'unassigned', subnetMask: '' }
                  : i
              ),
            };
          }
          return d;
        })
      );
    }
    setCables((prev) => prev.filter((c) => c.id !== cableId));
    if (selectedCableId === cableId) {
      setSelectedCableId(null);
    }
  };

  const handleAddAnnotation = (item: AnnotationItem) => {
    setAnnotations((prev) => [...prev, item]);
  };

  const handleUpdateAnnotation = (id: string, updates: Partial<AnnotationItem>) => {
    setAnnotations((prev) => prev.map((a) => (a.id === id ? { ...a, ...updates } : a)));
  };

  const handleDeleteAnnotation = (id: string) => {
    setAnnotations((prev) => prev.filter((a) => a.id !== id));
    if (selectedAnnotationId === id) setSelectedAnnotationId(null);
    setSelectedAnnotationIds((prev) => prev.filter((i) => i !== id));
  };

  const handleDuplicateAnnotation = (id: string) => {
    const original = annotations.find((a) => a.id === id);
    if (!original) return;
    const duplicate: AnnotationItem = {
      ...original,
      id: `annot-${original.type}-${Date.now()}`,
      x: original.x + 25,
      y: original.y + 25,
      endX: original.endX !== undefined ? original.endX + 25 : undefined,
      endY: original.endY !== undefined ? original.endY + 25 : undefined,
      layerOrder: Date.now(),
    };
    setAnnotations((prev) => [...prev, duplicate]);
    setSelectedAnnotationId(duplicate.id);
  };

  const handleBringForwardAnnotation = (id: string) => {
    setAnnotations((prev) => {
      const sorted = [...prev].sort((a, b) => a.layerOrder - b.layerOrder);
      const index = sorted.findIndex((a) => a.id === id);
      if (index === -1 || index === sorted.length - 1) return prev;
      const current = sorted[index];
      const next = sorted[index + 1];
      return prev
        .map((a) =>
          a.id === current.id
            ? { ...a, layerOrder: next.layerOrder }
            : a.id === next.id
              ? { ...a, layerOrder: current.layerOrder }
              : a
        )
        .sort((a, b) => a.layerOrder - b.layerOrder);
    });
  };

  const handleSendBackwardAnnotation = (id: string) => {
    setAnnotations((prev) => {
      const sorted = [...prev].sort((a, b) => a.layerOrder - b.layerOrder);
      const index = sorted.findIndex((a) => a.id === id);
      if (index <= 0) return prev;
      const current = sorted[index];
      const prevItem = sorted[index - 1];
      return prev
        .map((a) =>
          a.id === current.id
            ? { ...a, layerOrder: prevItem.layerOrder }
            : a.id === prevItem.id
              ? { ...a, layerOrder: current.layerOrder }
              : a
        )
        .sort((a, b) => a.layerOrder - b.layerOrder);
    });
  };

  const handleToggleLockAnnotation = (id: string) => {
    setAnnotations((prev) =>
      prev.map((a) => (a.id === id ? { ...a, isLocked: !a.isLocked } : a))
    );
  };

  const handleToggleGroupAnnotations = () => {
    if (selectedAnnotationIds.length < 2) return;
    const newGroupId = `group-${Date.now()}`;
    setAnnotations((prev) =>
      prev.map((a) => (selectedAnnotationIds.includes(a.id) ? { ...a, groupId: newGroupId } : a))
    );
  };

  const handleDeleteSelected = () => {
    if (selectedDeviceIds.length > 1) {
      handleDeleteMultipleDevices(selectedDeviceIds);
    } else if (selectedDeviceId) {
      handleDeleteDevice(selectedDeviceId);
    } else if (selectedCableId) {
      handleDeleteCable(selectedCableId);
    } else if (selectedAnnotationIds.length > 0) {
      setAnnotations((prev) => prev.filter((a) => !selectedAnnotationIds.includes(a.id)));
      setSelectedAnnotationIds([]);
      setSelectedAnnotationId(null);
    } else if (selectedAnnotationId) {
      handleDeleteAnnotation(selectedAnnotationId);
    }
  };

  const handleToggleConnectMode = () => {
    setIsConnectMode(!isConnectMode);
    setConnectSourceDevice(null);
    setConnectSourceInterface(null);
  };

  const handleDeviceClickInConnectMode = (device: NetworkDevice) => {
    if (!connectSourceDevice) {
      setInterfaceModalTargetDevice(device);
      setInterfaceModalStep('source');
      setInterfaceModalOpen(true);
    } else {
      if (device.id === connectSourceDevice.id) {
        alert('Cannot connect a device to itself.');
        return;
      }
      setInterfaceModalTargetDevice(device);
      setInterfaceModalStep('target');
      setInterfaceModalOpen(true);
    }
  };

  const handleInterfaceModalSelect = (iface: NetworkInterface) => {
    if (!interfaceModalTargetDevice) return;

    if (interfaceModalStep === 'source') {
      setConnectSourceDevice(interfaceModalTargetDevice);
      setConnectSourceInterface(iface);
      setInterfaceModalOpen(false);
    } else {
      if (!connectSourceDevice || !connectSourceInterface) return;

      const sourceDev = connectSourceDevice;
      const targetDev = interfaceModalTargetDevice;
      const targetIface = iface;

      const cableId = `cable-${Date.now()}`;
      const isCrossover =
        (sourceDev.type === 'router' && targetDev.type === 'router') ||
        (sourceDev.type === 'pc' && targetDev.type === 'pc');

      const newCable: NetworkCable = {
        id: cableId,
        fromDeviceId: sourceDev.id,
        fromPort: connectSourceInterface.id,
        toDeviceId: targetDev.id,
        toPort: targetIface.id,
        controlPoint: null,
        status: 'active',
        cableType: isCrossover ? 'crossover' : 'straight-through',
      };

      setDevices((prev) =>
        prev.map((d) => {
          if (d.id === sourceDev.id) {
            return {
              ...d,
              interfaces: d.interfaces.map((i) =>
                i.id === connectSourceInterface.id
                  ? { ...i, connectedTo: { deviceId: targetDev.id, interfaceId: targetIface.id, cableId } }
                  : i
              ),
            };
          }
          if (d.id === targetDev.id) {
            return {
              ...d,
              interfaces: d.interfaces.map((i) =>
                i.id === targetIface.id
                  ? { ...i, connectedTo: { deviceId: sourceDev.id, interfaceId: connectSourceInterface.id, cableId } }
                  : i
              ),
            };
          }
          return d;
        })
      );

      setCables((prev) => [...prev, newCable]);
      setInterfaceModalOpen(false);
      setIsConnectMode(false);
      setConnectSourceDevice(null);
      setConnectSourceInterface(null);
    }
  };

  const handleStartSimulation = (sourceId: string, targetId: string, speedMs: number = 400) => {
    void refreshAiRoute(sourceId, targetId);

    const measured = getMeasuredForwarding(sourceId, targetId);
    const route = discoverRoute(sourceId, targetId, devices, cables, measured?.path);
    const basisNote = describeRouteBasis(route.basis, measured);

    if (!route.success && route.hops.length === 0) {
      setSimulationState({
        active: true,
        sourceId,
        targetId,
        hops: [],
        currentHopIndex: 0,
        hopProgress: 0,
        status: 'failed',
        message: route.error || 'Routing failed: No valid path found.',
        logs: [
          {
            id: `log-${Date.now()}`,
            timestamp: new Date().toLocaleTimeString(),
            message: `Route discovery failed: ${route.error}`,
            type: 'error',
          },
        ],
      });
      return;
    }

    setSimulationState({
      active: true,
      sourceId,
      targetId,
      hops: route.hops,
      currentHopIndex: 0,
      hopProgress: 0,
      status: 'routing',
      message: `Routing path discovered: ${route.devicesPath.join(' → ')} (${route.hops.length} hops — ${basisNote})`,
      logs: [
        {
          id: `log-${Date.now()}`,
          timestamp: new Date().toLocaleTimeString(),
          message: `Frame transmission initiated: ${sourceId} to ${targetId}`,
          type: 'info',
        },
        {
          id: `log-${Date.now() + 1}`,
          timestamp: new Date().toLocaleTimeString(),
          message: `Route resolved (${basisNote}): ${route.devicesPath.join(' → ')}`,
          type: 'info',
        },
      ],
    });

    let currentHop = 0;
    const totalHops = route.hops.length;

    const animateHop = () => {
      const hop = route.hops[currentHop];
      const hopDuration = 600;
      const startTime = performance.now();

      const step = (now: number) => {
        const elapsed = now - startTime;
        const progress = Math.min(1, elapsed / hopDuration);

        setSimulationState((prev) => ({
          ...prev,
          currentHopIndex: currentHop,
          hopProgress: progress,
          status: 'transmitting',
          message: `Hop ${currentHop + 1}/${totalHops}: ${hop.fromDeviceId} (${hop.fromPort}) → ${
            hop.toDeviceId
          } (${hop.toPort})`,
        }));

        if (progress < 1) {
          animFrameRef.current = requestAnimationFrame(step);
        } else {
          setSimulationState((prev) => ({
            ...prev,
            logs: [
              ...prev.logs,
              {
                id: `log-hop-${currentHop}-${Date.now()}`,
                timestamp: new Date().toLocaleTimeString(),
                message: `Hop ${currentHop + 1} reached ${hop.toDeviceId} via ${hop.toPort} (canvas animation)`,
                type: 'info',
                hop: currentHop,
              },
            ],
          }));

          if (!route.success && route.droppedAtDeviceId === hop.toDeviceId) {
            setSimulationState((prev) => ({
              ...prev,
              status: 'failed',
              droppedAtHop: currentHop,
              message: `Packet Dropped: ${route.error}`,
              logs: [
                ...prev.logs,
                {
                  id: `log-drop-${Date.now()}`,
                  timestamp: new Date().toLocaleTimeString(),
                  message: `Packet dropped at ${hop.toDeviceId}: Interface administratively down`,
                  type: 'error',
                },
              ],
            }));
            return;
          }

          if (currentHop + 1 < totalHops) {
            currentHop++;
            setSimulationState((prev) => ({
              ...prev,
              status: 'waiting',
              message: `Queuing at ${hop.toDeviceId}... (${speedMs}ms pause)`,
            }));

            animTimeoutRef.current = setTimeout(() => {
              animateHop();
            }, speedMs);
          } else {
            setSimulationState((prev) => ({
              ...prev,
              status: 'success',
              hopProgress: 1,
              message: `Packet drawn to ${targetId} (flash green)`,
              logs: [
                ...prev.logs,
                {
                  id: `log-delivered-${Date.now()}`,
                  timestamp: new Date().toLocaleTimeString(),
                  message: `Packet drawn across ${totalHops} hop(s) to ${targetId} following ${basisNote}. This is the canvas animation only — no ping was sent, so latency and loss are not measured here. Use Live Metrics or Analytics to measure them on the lab.`,
                  type: 'success',
                },
              ],
            }));

            animTimeoutRef.current = setTimeout(() => {
              setSimulationState((prev) => ({ ...prev, active: false }));
            }, 4000);
          }
        }
      };

      animFrameRef.current = requestAnimationFrame(step);
    };

    animTimeoutRef.current = setTimeout(() => {
      animateHop();
    }, 200);
  };

  const selectedDevice = devices.find((d) => d.id === selectedDeviceId) || null;

  if (!authResolved) return <AuthLoading />;

  if (activeTab === 'home') {
    return (
      <div id="netrouteai-root" className="min-h-screen bg-base text-ink font-sans">
        <HomeView
          onLaunchDesigner={() => setActiveTab('designer')}
          onOpenAuth={() => setAuthOpen(true)}
          user={user}
          onUserUpdated={setUser}
          onSignOut={handleSignOut}

        />
        {authOpen && !user && (
          <AuthScreen onAuthenticated={handleAuthenticated} onClose={() => setAuthOpen(false)} />
        )}
      </div>
    );
  }

  if (!user) {
    return (
      <div id="netrouteai-root" className="min-h-screen bg-base text-ink font-sans">
        <HomeView
          onLaunchDesigner={() => setActiveTab('designer')}
          onOpenAuth={() => setAuthOpen(true)}
          user={user}
          onUserUpdated={setUser}
          onSignOut={handleSignOut}

        />
        <AuthScreen onAuthenticated={handleAuthenticated} onClose={() => setAuthOpen(false)} />
      </div>
    );
  }

  if (hydratedFor !== user.id) return <AuthLoading />;

  return (
    <div
      id="netrouteai-root"
      className="h-screen overflow-hidden bg-base text-ink flex flex-col font-sans"
    >
      <Navbar
        deviceCount={devices.length}
        cableCount={cables.length}
        activeTab={activeTab}
        onNavigate={(tab) => setActiveTab(tab)}
        user={user}
        onUserUpdated={setUser}
        onSignOut={handleSignOut}
      />

      <div className="flex-1 flex overflow-hidden">
        <Sidebar
          activeTab={activeTab}
          onTabChange={(tab) => {
            if (tab === 'settings') {
              setSettingsModalOpen(true);
            } else {
              setActiveTab(tab);
            }
          }}
          onLogout={handleSignOut}
        />

        {activeTab === 'designer' ? (
          <div className="flex-1 flex flex-col h-full overflow-hidden">
            <Toolbar
              isConnectMode={isConnectMode}
              onToggleConnectMode={handleToggleConnectMode}
              onOpenPacketSimulator={() => setPacketSimModalOpen(true)}
              onDeleteSelected={handleDeleteSelected}
              hasSelection={
                selectedDeviceIds.length > 0 ||
                !!selectedDeviceId ||
                !!selectedCableId ||
                selectedAnnotationIds.length > 0 ||
                !!selectedAnnotationId
              }
              selectedCount={
                selectedDeviceIds.length > 0
                  ? selectedDeviceIds.length
                  : selectedDeviceId
                  ? 1
                  : selectedCableId
                  ? 1
                  : selectedAnnotationIds.length > 0
                  ? selectedAnnotationIds.length
                  : selectedAnnotationId
                  ? 1
                  : 0
              }
              onSaveTopology={handleSaveTopology}
              onLoadTopology={handleLoadTopology}
              onSelectPreset={handleSelectPreset}
              onResetCanvas={handleResetCanvas}
              isSimulating={simulationState.active}
              onDeploy={handleDeploy}
              isDeploying={isDeploying}
              canDeploy={devices.filter((d) => d.type === 'router').length >= 2 && cables.length >= 1}
              isDrawingPaletteOpen={isDrawingPaletteOpen}
              onToggleDrawingPalette={() => setIsDrawingPaletteOpen(!isDrawingPaletteOpen)}
              onSelectAllDevices={handleSelectAllDevices}
              isMarqueeMode={isMarqueeMode}
              onToggleMarqueeMode={() => setIsMarqueeMode(!isMarqueeMode)}
            />

            <LabDeployBar
              routerCount={devices.filter((d) => d.type === 'router').length}
              linkCount={cables.length}
              deployState={deployState}
              matchesCanvas={labMatchesCanvas}
              isBusy={isDeploying}
              isPlanning={isPlanning}
              message={labMessage}
              onPlan={handlePlanAddresses}
              onTeardown={handleTeardown}
            />

            {storageError && (
              <div
                id="storage-error-banner"
                className="absolute top-3 left-1/2 -translate-x-1/2 z-30 max-w-lg rounded-xl border border-bad/50 bg-bad-soft/95 px-4 py-2.5 text-xs text-ink shadow-lg"
              >
                <span className="font-bold text-bad">Not saved · </span>
                <span className="font-mono text-ink-soft">{storageError}</span>
              </div>
            )}

            <div className="relative flex-1 flex h-full overflow-hidden">
              <DevicePalette onAddDevice={(type) => handleAddDevice(type)} />

              <NetworkCanvas
                devices={devices}
                cables={cables}
                selectedDeviceId={selectedDeviceId}
                selectedDeviceIds={selectedDeviceIds}
                selectedCableId={selectedCableId}
                isConnectMode={isConnectMode}
                connectSourceDevice={connectSourceDevice}
                simulationState={simulationState}
                onSelectDevice={(id, isMulti) => {
                  if (isMulti && id) {
                    setSelectedDeviceIds((prev) =>
                      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
                    );
                    setSelectedDeviceId(id);
                  } else {
                    setSelectedDeviceId(id);
                    setSelectedDeviceIds(id ? [id] : []);
                  }
                  if (id) {
                    setSelectedCableId(null);
                    setSelectedAnnotationId(null);
                    setSelectedAnnotationIds([]);
                  }
                }}
                onSelectMultipleDevices={handleSelectMultipleDevices}
                onSelectCable={(id) => {
                  setSelectedCableId(id);
                  if (id) {
                    setSelectedDeviceId(null);
                    setSelectedDeviceIds([]);
                    setSelectedAnnotationId(null);
                    setSelectedAnnotationIds([]);
                  }
                }}
                onMoveDevice={handleMoveDevice}
                onMoveMultipleDevices={handleMoveMultipleDevices}
                onUpdateCableControlPoint={handleUpdateCableControlPoint}
                onDeviceClickInConnectMode={handleDeviceClickInConnectMode}
                onDropDevice={handleAddDevice}
                annotations={annotations}
                selectedAnnotationId={selectedAnnotationId}
                selectedAnnotationIds={selectedAnnotationIds}
                onSelectAnnotation={(id, isMulti) => {
                  if (isMulti && id) {
                    setSelectedAnnotationIds((prev) =>
                      prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]
                    );
                    setSelectedAnnotationId(id);
                  } else {
                    setSelectedAnnotationId(id);
                    setSelectedAnnotationIds(id ? [id] : []);
                  }
                  if (id) {
                    setSelectedDeviceId(null);
                    setSelectedDeviceIds([]);
                    setSelectedCableId(null);
                  }
                }}
                onAddAnnotation={handleAddAnnotation}
                onUpdateAnnotation={handleUpdateAnnotation}
                onDuplicateAnnotation={handleDuplicateAnnotation}
                onBringForwardAnnotation={handleBringForwardAnnotation}
                onSendBackwardAnnotation={handleSendBackwardAnnotation}
                onToggleLockAnnotation={handleToggleLockAnnotation}
                onToggleGroupAnnotations={handleToggleGroupAnnotations}
                activeDrawingTool={activeDrawingTool}
                onSelectDrawingTool={setActiveDrawingTool}
                currentFillColor={drawingSettings.fillColor}
                currentBorderColor={drawingSettings.borderColor}
                currentBorderWidth={drawingSettings.borderWidth}
                currentOpacity={drawingSettings.opacity}
                isMarqueeMode={isMarqueeMode}
                onSelectAllDevices={handleSelectAllDevices}
                onDeleteSelected={handleDeleteSelected}
                aiPathCableIds={aiPathCableIds}
                packets={packets}
              />

              <DrawingPalette
                isOpen={isDrawingPaletteOpen}
                onClose={() => setIsDrawingPaletteOpen(false)}
                activeTool={activeDrawingTool}
                onSelectTool={(tool) => setActiveDrawingTool(tool)}
                selectedAnnotation={
                  annotations.find((a) => a.id === selectedAnnotationId) || null
                }
                selectedAnnotationsCount={
                  selectedAnnotationIds.length || (selectedAnnotationId ? 1 : 0)
                }
                onUpdateSelectedAnnotation={(updates) => {
                  if (selectedAnnotationId) handleUpdateAnnotation(selectedAnnotationId, updates);
                }}
                onDeleteSelected={handleDeleteSelected}
                onDuplicateSelected={() => {
                  if (selectedAnnotationId) handleDuplicateAnnotation(selectedAnnotationId);
                }}
                onToggleLock={() => {
                  if (selectedAnnotationId) handleToggleLockAnnotation(selectedAnnotationId);
                }}
                onToggleGroup={handleToggleGroupAnnotations}
                canGroup={selectedAnnotationIds.length > 1}
                isGrouped={!!annotations.find((a) => a.id === selectedAnnotationId)?.groupId}
                currentFillColor={drawingSettings.fillColor}
                onChangeFillColor={(color) =>
                  setDrawingSettings((prev) => ({ ...prev, fillColor: color }))
                }
                currentBorderColor={drawingSettings.borderColor}
                onChangeBorderColor={(color) =>
                  setDrawingSettings((prev) => ({ ...prev, borderColor: color }))
                }
                currentBorderWidth={drawingSettings.borderWidth}
                onChangeBorderWidth={(w) =>
                  setDrawingSettings((prev) => ({ ...prev, borderWidth: w }))
                }
                currentOpacity={drawingSettings.opacity}
                onChangeOpacity={(op) =>
                  setDrawingSettings((prev) => ({ ...prev, opacity: op }))
                }
                recentColors={recentColors}
                onAddRecentColor={(color) =>
                  setRecentColors((prev) => Array.from(new Set([color, ...prev])).slice(0, 8))
                }
              />

              {aiRouteResult && (
                <div className="absolute bottom-4 left-1/2 -translate-x-1/2 z-20 bg-base/95 border border-ok/50 rounded-xl shadow-2xl shadow-lift px-5 py-3 max-w-lg">
                  <div className="flex items-center gap-3">
                    <div className="p-2 rounded-lg bg-ok/20 border border-ok/40">
                      <Brain className="w-4 h-4 text-ok" />
                    </div>
                    <div className="flex-1">
                      <div className="flex items-center gap-2">
                        <span className="text-xs font-bold text-ok">AI Recommended Route</span>
                        {aiRoutePair && (
                          <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-raised text-ink-soft border border-line font-mono">
                            {aiRoutePair.source} → {aiRoutePair.destination}
                          </span>
                        )}
                        <span className="text-[10px] px-1.5 py-0.5 rounded-full bg-ok/20 text-ok border border-ok/30 font-mono">
                          {aiRouteResult.confidence}% confidence
                        </span>
                      </div>
                      <div className="text-xs text-ink-soft mt-0.5 font-mono">
                        {aiRouteResult.best_route.join(' → ')}
                      </div>
                      <div className="flex flex-wrap items-center gap-x-3 gap-y-1 mt-1 text-[10px] text-ink-muted font-mono">
                        {typeof aiRouteResult.latency === 'number' && (
                          <span>Latency: {aiRouteResult.latency} ms</span>
                        )}
                        <span>Hops: {aiRouteResult.hop_count}</span>
                        <span>Cost: {aiRouteResult.total_cost}</span>
                        {typeof aiRouteResult.metrics?.bandwidth === 'number' && (
                          <span>Bandwidth: {aiRouteResult.metrics.bandwidth} Mbps</span>
                        )}
                        {typeof aiRouteResult.metrics?.throughput === 'number' && (
                          <span>Throughput: {aiRouteResult.metrics.throughput} Mbps</span>
                        )}
                      </div>
                      <div className="text-[10px] text-ink-faint font-mono mt-1">
                        {aiRouteResult.measurement_note || aiRouteResult.measurement_basis}
                      </div>
                      {measuredForPair && (
                        <div className="text-[10px] font-mono mt-1 text-ai">
                          Animation follows {describeRouteBasis('measured', measuredForPair)}:{' '}
                          {measuredForPair.path.join(' → ')}
                          {aiRouteResult.best_route.join('→') !== measuredForPair.path.join('→')
                            ? ' — this recommendation differs, so the green highlight marks the measured path.'
                            : ''}
                        </div>
                      )}
                    </div>
                    <button
                      onClick={() => {
                        setAiRouteResult(null);
                        setAiRoutePair(null);
                      }}
                      aria-label="Dismiss the AI route analysis"
                      className="p-1 rounded-lg text-ink-faint hover:text-ink-soft hover:bg-panel transition-colors cursor-pointer"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              )}

              {isAiAnalyzing && (
                <div className="absolute bottom-4 left-1/2 -translate-x-1/2 z-20 bg-base/95 border border-accent/50 rounded-xl shadow-2xl px-4 py-2.5 max-w-lg">
                  <div className="flex items-center gap-2 text-xs text-ink-soft font-mono">
                    <Brain className="w-3.5 h-3.5 text-accent animate-pulse" />
                    <span>Computing AI route…</span>
                  </div>
                </div>
              )}

              {aiError && (
                <div className="absolute bottom-4 left-1/2 -translate-x-1/2 z-20 bg-base/95 border border-bad/50 rounded-xl shadow-2xl px-5 py-3 max-w-lg">
                  <div className="flex items-center gap-3">
                    <div className="p-2 rounded-lg bg-bad/20 border border-bad/40">
                      <XCircle className="w-4 h-4 text-bad" />
                    </div>
                    <div className="flex-1">
                      <span className="text-xs font-bold text-bad">AI Analysis Failed</span>
                      <div className="text-xs text-ink-soft mt-0.5">{aiError}</div>
                    </div>
                    <button
                      onClick={() => setAiError(null)}
                      aria-label="Dismiss the AI analysis error"
                      className="p-1 rounded-lg text-ink-faint hover:text-ink-soft hover:bg-panel transition-colors cursor-pointer"
                    >
                      <X className="w-3.5 h-3.5" />
                    </button>
                  </div>
                </div>
              )}

              {selectedCableId ? (
                <CablePropertiesPanel
                  cable={cables.find((c) => c.id === selectedCableId) || null}
                  onUpdateCable={handleUpdateCable}
                  allocatedSubnet={deployedLink(selectedCableId)?.subnet}
                  allocatedSourceIp={deployedLink(selectedCableId)?.source_ip}
                  allocatedTargetIp={deployedLink(selectedCableId)?.target_ip}
                  allocatedMask={deployedLink(selectedCableId)?.mask}
                />
              ) : selectedDeviceId ? (
                <DevicePropertiesPanel
                  device={selectedDevice}
                  onUpdateDevice={handleUpdateDevice}
                  onDeleteDevice={handleDeleteDevice}
                  onOpenCLI={(dev) => {
                    setCliTargetDevice(dev);
                    setCliModalOpen(true);
                  }}
                  onAddInterface={handleAddInterface}
                  deployedIp={deployedRouter(selectedDeviceId)?.ip}
                  deployedArea={deployedRouter(selectedDeviceId)?.area}
                />
              ) : (
                <LiveMetricsPanel
                  devices={devices}
                  cables={cables}
                  packets={packets}
                  deployedRouterIds={deployState?.plan?.routers.map((r) => r.id)}
                />
              )}
            </div>
          </div>
        ) : activeTab === 'analytics' ? (
          <AnalyticsView
            devices={devices}
            cables={cables}
            onOpenDesigner={() => setActiveTab('designer')}
          />
        ) : null}
      </div>

      {interfaceModalTargetDevice && (
        <InterfaceModal
          isOpen={interfaceModalOpen}
          device={interfaceModalTargetDevice}
          onClose={() => {
            setInterfaceModalOpen(false);
            setIsConnectMode(false);
            setConnectSourceDevice(null);
            setConnectSourceInterface(null);
          }}
          onSelectInterface={handleInterfaceModalSelect}
          onAddInterface={handleAddInterface}
          step={interfaceModalStep}
          sourceDeviceName={connectSourceDevice?.name}
          sourceInterfaceId={connectSourceInterface?.id}
        />
      )}

      <CiscoCLIModal
        device={cliTargetDevice}
        isOpen={cliModalOpen}
        onClose={() => {
          setCliModalOpen(false);
          setCliTargetDevice(null);
        }}
        onUpdateDevice={handleUpdateDevice}
      />

      <PacketSimulatorModal
        isOpen={packetSimModalOpen}
        onClose={() => setPacketSimModalOpen(false)}
        devices={devices}
        cables={cables}
        simulationState={simulationState}
        onStartSimulation={(src, dst, spd) => {
          setPacketSimModalOpen(false);
          setActiveTab('designer');
          handleStartSimulation(src, dst, spd);
        }}
        onStartPacketGenerator={handleStartPacketGenerator}
        onStopPacketGenerator={handleStopPacketGenerator}
        packetGeneratorConfig={packetGeneratorConfig}
      />

      <SettingsModal
        isOpen={settingsModalOpen}
        onClose={() => setSettingsModalOpen(false)}
        onClearLocalStorage={() => {
          clearTopology(userId);
          handleResetCanvas();
        }}
      />
    </div>
  );
}
