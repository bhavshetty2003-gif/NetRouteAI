import React, { useState, useEffect, useRef } from 'react';
import { deviceTypeLabel, NetworkDevice } from '../types/network';
import { Terminal, X, Maximize2, Minimize2, Trash2 } from 'lucide-react';
import { validateIPv4, validateSubnetMask, validateDefaultGateway, validateIpMaskPair, isUnassignedIp } from '../utils/validation';
import { pingLabDevice } from '../utils/api';

interface CiscoCLIModalProps {
  device: NetworkDevice | null;
  isOpen: boolean;
  onClose: () => void;
  onUpdateDevice: (updatedDevice: NetworkDevice) => void;
}

type CLIMode = 'user' | 'privileged' | 'config' | 'config-if';

interface OutputLine {
  text: string;
  type: 'prompt' | 'output' | 'error' | 'success';
}

export const CiscoCLIModal: React.FC<CiscoCLIModalProps> = ({
  device,
  isOpen,
  onClose,
  onUpdateDevice,
}) => {
  const [mode, setMode] = useState<CLIMode>('user');
  const [selectedInterface, setSelectedInterface] = useState<string>('');
  const [inputVal, setInputVal] = useState<string>('');
  const [lines, setLines] = useState<OutputLine[]>([]);
  const [history, setHistory] = useState<string[]>([]);
  const [historyIdx, setHistoryIdx] = useState<number>(-1);
  const [isMaximized, setIsMaximized] = useState<boolean>(false);

  const bottomRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (device) {
      setMode('user');
      setSelectedInterface('');
      setInputVal('');
      setLines([
        { text: `--- NetRouteAI CLI Simulator ---`, type: 'output' },
        { text: ``, type: 'output' },
        { text: `Press 'help' or '?' for available commands. Type 'enable' to begin.`, type: 'output' },
        { text: ``, type: 'output' },
      ]);
    }
  }, [device?.id]);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [lines]);

  useEffect(() => {
    if (isOpen) {
      setTimeout(() => {
        inputRef.current?.focus();
      }, 100);
    }
  }, [isOpen, mode]);

  if (!isOpen || !device) return null;

  const getPrompt = (): string => {
    const host = device.cliConfig?.hostname || device.name;
    switch (mode) {
      case 'user':
        return `${host}>`;
      case 'privileged':
        return `${host}#`;
      case 'config':
        return `${host}(config)#`;
      case 'config-if':
        return `${host}(config-if)#`;
    }
  };

  const executeCommand = (cmd: string) => {
    const trimmed = cmd.trim();
    if (!trimmed) {
      setLines((prev) => [...prev, { text: `${getPrompt()} `, type: 'prompt' }]);
      return;
    }

    setHistory((prev) => [...prev, trimmed]);
    setHistoryIdx(-1);

    const parts = trimmed.split(/\s+/);
    const mainCmd = parts[0].toLowerCase();
    const arg1 = parts[1]?.toLowerCase();
    const arg2 = parts[2];
    const arg3 = parts[3];

    const newOutput: OutputLine[] = [{ text: `${getPrompt()} ${trimmed}`, type: 'prompt' }];

    if (mainCmd === 'help' || mainCmd === '?') {
      newOutput.push({ text: `Available Commands in current mode:`, type: 'success' });
      if (mode === 'user') {
        newOutput.push(
          { text: `  enable             - Turn on privileged commands`, type: 'output' },
          { text: `  show version       - Show version`, type: 'output' },
          { text: `  show ip int brief  - Show interfaces`, type: 'output' },
          { text: `  ping <ip>          - Send ICMP echo`, type: 'output' },
          { text: `  clear              - Clear terminal screen`, type: 'output' },
          { text: `  exit               - Exit current session`, type: 'output' }
        );
      } else if (mode === 'privileged') {
        newOutput.push(
          { text: `  configure terminal - Enter configuration mode`, type: 'output' },
          { text: `  disable            - Return to user EXEC mode`, type: 'output' },
          { text: `  show running-config- Show configuration`, type: 'output' },
          { text: `  show ip int brief  - Show interfaces`, type: 'output' },
          { text: `  show version       - Show version`, type: 'output' },
          { text: `  ping <ip>          - Send ICMP echo`, type: 'output' },
          { text: `  clear              - Clear terminal screen`, type: 'output' },
          { text: `  exit               - Exit privileged EXEC mode`, type: 'output' }
        );
      } else if (mode === 'config') {
        newOutput.push(
          { text: `  hostname <name>    - Set system network name`, type: 'output' },
          { text: `  interface <port>   - Select an interface to configure (e.g. Gi0/0, Fa0/1)`, type: 'output' },
          { text: `  exit               - Exit global configuration mode`, type: 'output' },
          { text: `  end                - Return to privileged EXEC mode`, type: 'output' }
        );
      } else if (mode === 'config-if') {
        newOutput.push(
          { text: `  ip address <ip> <mask> - Set IP address and subnet mask`, type: 'output' },
          { text: `  no shutdown            - Administratively enable interface (UP)`, type: 'output' },
          { text: `  shutdown               - Administratively disable interface (DOWN)`, type: 'output' },
          { text: `  exit                   - Return to global configuration mode`, type: 'output' },
          { text: `  end                    - Return to privileged EXEC mode`, type: 'output' }
        );
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'clear') {
      setLines([]);
      return;
    }

    if (mainCmd === 'exit' || mainCmd === 'quit') {
      if (mode === 'config-if') {
        setMode('config');
        setSelectedInterface('');
      } else if (mode === 'config') {
        setMode('privileged');
      } else if (mode === 'privileged') {
        setMode('user');
      } else {
        onClose();
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'end') {
      if (mode === 'config' || mode === 'config-if') {
        setMode('privileged');
        setSelectedInterface('');
        newOutput.push({ text: `%SYS-5-CONFIG_I: Configured from console by console`, type: 'output' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'enable' || mainCmd === 'en') {
      if (mode === 'user') {
        setMode('privileged');
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'disable') {
      if (mode !== 'user') {
        setMode('user');
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if ((mainCmd === 'configure' && arg1 === 'terminal') || trimmed === 'conf t') {
      if (mode === 'privileged') {
        setMode('config');
        newOutput.push({ text: `Enter configuration commands, one per line. End with 'end'.`, type: 'output' });
      } else {
        newOutput.push({ text: `% Command not allowed in this mode. Type 'enable' first.`, type: 'error' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'hostname') {
      if (mode === 'config') {
        if (!arg1) {
          newOutput.push({ text: `% Incomplete command: hostname <name>`, type: 'error' });
        } else {
          const newName = parts[1];
          const updated: NetworkDevice = {
            ...device,
            name: newName,
            cliConfig: {
              ...device.cliConfig,
              hostname: newName,
            },
          };
          onUpdateDevice(updated);
          newOutput.push({ text: `Hostname changed to ${newName}`, type: 'success' });
        }
      } else {
        newOutput.push({ text: `% Command only available in configuration mode.`, type: 'error' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'interface' || mainCmd === 'int') {
      if (mode === 'config') {
        const portIdRaw = parts[1];
        if (!portIdRaw) {
          newOutput.push({ text: `% Incomplete command: interface <id> (e.g. Gi0/0 or Fa0/1)`, type: 'error' });
        } else {
          const matchIface = device.interfaces.find(
            (i) => i.id.toLowerCase() === portIdRaw.toLowerCase() || i.name.toLowerCase() === portIdRaw.toLowerCase()
          );

          if (matchIface) {
            setSelectedInterface(matchIface.id);
            setMode('config-if');
            newOutput.push({ text: `Configuring interface ${matchIface.name} (${matchIface.id})`, type: 'output' });
          } else {
            newOutput.push({
              text: `% Invalid interface. Available: ${device.interfaces.map((i) => i.id).join(', ')}`,
              type: 'error',
            });
          }
        }
      } else {
        newOutput.push({ text: `% Command only available in configuration mode.`, type: 'error' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'ip' && arg1 === 'address') {
      if (mode === 'config-if' && selectedInterface) {
        if (!arg2 || !arg3) {
          newOutput.push({ text: `% Incomplete command: ip address <IP_ADDRESS> <SUBNET_MASK>`, type: 'error' });
        } else {
          const newIp = arg2;
          const newMask = arg3;

          const ipValidation = validateIPv4(newIp, 'IP address');
          const maskValidation = validateSubnetMask(newMask);
          const pairValidation = validateIpMaskPair(newIp, newMask);

          if (!ipValidation.isValid) {
            newOutput.push({
              text: `% Invalid input detected: ${ipValidation.error}. Please rewrite (e.g. 192.168.1.1).`,
              type: 'error',
            });
          } else if (!maskValidation.isValid) {
            newOutput.push({
              text: `% Invalid input detected: ${maskValidation.error}. Please rewrite (e.g. 255.255.255.0).`,
              type: 'error',
            });
          } else if (!pairValidation.isValid) {
            newOutput.push({
              text: `% Invalid input detected: ${pairValidation.error}`,
              type: 'error',
            });
          } else {
            const updatedInterfaces = device.interfaces.map((iface) => {
              if (iface.id === selectedInterface) {
                return { ...iface, ipAddress: newIp, subnetMask: newMask };
              }
              return iface;
            });

            const updated: NetworkDevice = {
              ...device,
              interfaces: updatedInterfaces,
              ipAddress: selectedInterface === device.interfaces[0]?.id ? newIp : device.ipAddress,
              subnetMask: selectedInterface === device.interfaces[0]?.id ? newMask : device.subnetMask,
            };
            onUpdateDevice(updated);
            newOutput.push({ text: `IP address ${newIp} / ${newMask} assigned to ${selectedInterface}`, type: 'success' });
          }
        }
      } else {
        newOutput.push({ text: `% Command only available in interface configuration mode.`, type: 'error' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'ip' && (arg1 === 'default-gateway' || arg1 === 'default-gw')) {
      if (mode === 'config') {
        if (!arg2) {
          newOutput.push({ text: `% Incomplete command: ip default-gateway <GATEWAY_IP>`, type: 'error' });
        } else {
          const gwValidation = validateDefaultGateway(arg2);
          if (!gwValidation.isValid) {
            newOutput.push({
              text: `% Invalid input detected: ${gwValidation.error}. Please rewrite (e.g. 192.168.1.254).`,
              type: 'error',
            });
          } else {
            const updated: NetworkDevice = {
              ...device,
              gateway: arg2,
            };
            onUpdateDevice(updated);
            newOutput.push({ text: `Default gateway configured to ${arg2}`, type: 'success' });
          }
        }
      } else {
        newOutput.push({ text: `% Command only available in global configuration mode.`, type: 'error' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'no' && (arg1 === 'shutdown' || arg1 === 'shut')) {
      if (mode === 'config-if' && selectedInterface) {
        const updatedInterfaces = device.interfaces.map((iface) => {
          if (iface.id === selectedInterface) {
            return { ...iface, status: 'up' as const };
          }
          return iface;
        });

        const updated: NetworkDevice = { ...device, interfaces: updatedInterfaces };
        onUpdateDevice(updated);
        newOutput.push(
          { text: `%LINK-3-UPDOWN: Interface ${selectedInterface}, changed state to up`, type: 'success' }
        );
      } else {
        newOutput.push({ text: `% Command only valid in interface configuration mode.`, type: 'error' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'shutdown' || mainCmd === 'shut') {
      if (mode === 'config-if' && selectedInterface) {
        const updatedInterfaces = device.interfaces.map((iface) => {
          if (iface.id === selectedInterface) {
            return { ...iface, status: 'down' as const };
          }
          return iface;
        });

        const updated: NetworkDevice = { ...device, interfaces: updatedInterfaces };
        onUpdateDevice(updated);
        newOutput.push(
          { text: `%LINK-5-CHANGED: Interface ${selectedInterface}, changed state to administratively down`, type: 'output' }
        );
      } else {
        newOutput.push({ text: `% Command only valid in interface configuration mode.`, type: 'error' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if ((mainCmd === 'show' || mainCmd === 'sh') && (arg1 === 'running-config' || arg1 === 'run')) {
      if (mode === 'privileged' || mode === 'config' || mode === 'config-if') {
        const hostname = device.cliConfig?.hostname || device.name;
        newOutput.push(
          { text: `hostname ${hostname}`, type: 'output' },
          { text: `!`, type: 'output' }
        );

        device.interfaces.forEach((iface) => {
          newOutput.push(
            { text: `interface ${iface.name}`, type: 'output' },
            {
              text: iface.ipAddress && iface.ipAddress !== 'unassigned'
                ? ` ip address ${iface.ipAddress} ${iface.subnetMask}`
                : ` no ip address`,
              type: 'output',
            },
            { text: iface.status === 'down' ? ` shutdown` : ` no shutdown`, type: 'output' },
            { text: `!`, type: 'output' }
          );
        });

        newOutput.push({ text: `end`, type: 'output' });
      } else {
        newOutput.push({ text: `% Command available in Privileged EXEC mode ('enable')`, type: 'error' });
      }
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (
      (mainCmd === 'show' || mainCmd === 'sh') &&
      arg1 === 'ip' &&
      (parts[2]?.toLowerCase().startsWith('int') || parts[2]?.toLowerCase() === 'interface')
    ) {
      newOutput.push(
        {
          text: `Interface                  IP-Address      Status                Protocol`,
          type: 'output',
        },
        {
          text: `--------------------------------------------------------------------------`,
          type: 'output',
        }
      );

      device.interfaces.forEach((iface) => {
        const namePad = iface.name.padEnd(26, ' ');
        const ipPad = (iface.ipAddress || 'unassigned').padEnd(16, ' ');
        const statusPad = (iface.status === 'up' ? 'up' : 'administratively down').padEnd(22, ' ');
        const protoPad = iface.status === 'up' && iface.connectedTo ? 'up' : 'down';
        newOutput.push({
          text: `${namePad}${ipPad}${statusPad}${protoPad}`,
          type: iface.status === 'up' ? 'success' : 'output',
        });
      });
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if ((mainCmd === 'show' || mainCmd === 'sh') && arg1 === 'version') {
      newOutput.push(
        { text: `NetRouteAI CLI Simulator`, type: 'output' },
        { text: `Device: ${device.name} (${deviceTypeLabel(device.type)})`, type: 'output' }
      );
      setLines((prev) => [...prev, ...newOutput]);
      return;
    }

    if (mainCmd === 'ping') {
      if (!arg1) {
        newOutput.push({ text: `% Incomplete command: ping <IP_ADDRESS>`, type: 'error' });
        setLines((prev) => [...prev, ...newOutput]);
        return;
      }

      const pingTarget = arg1;
      const count = /repeat\s+(\d+)/i.exec(inputVal)?.[1]
        ? Number(/repeat\s+(\d+)/i.exec(inputVal)![1])
        : 5;
      newOutput.push({ text: `Pinging ${pingTarget} from deployed container ${device.id} ...`, type: 'output' });
      setLines((prev) => [...prev, ...newOutput]);

      pingLabDevice(device.id, pingTarget, Math.min(20, Math.max(1, count)))
        .then((r) => {
          const raw = r.output
            .split('\n')
            .map((line) => line.replace(/\r/g, '').trimEnd())
            .filter(Boolean);
          setLines((prev) => [
            ...prev,
            ...raw.map((text) => ({
              text,
              type: (text.includes('%') || /timeouts/i.test(text)
                ? ('error' as const)
                : ('output' as const)),
            })),
            {
              text: `${r.sent} packets transmitted, ${r.received} received, ${r.loss_percent.toFixed(0)}% packet loss${r.rtt_avg_ms !== null ? `, round-trip avg ${r.rtt_avg_ms.toFixed(3)} ms` : ''}`,
              type: r.reachable ? ('success' as const) : ('error' as const),
            },
            { text: `(${r.command})`, type: 'output' as const },
          ]);
        })
        .catch((err: unknown) => {
          setLines((prev) => [
            ...prev,
            { text: `% ${err instanceof Error ? err.message : String(err)}`, type: 'error' },
          ]);
        });
      return;
    }

    newOutput.push({
      text: `% Invalid input detected at '^' marker. Type 'help' or '?' for commands.`,
      type: 'error',
    });
    setLines((prev) => [...prev, ...newOutput]);
  };

  const handleKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Enter') {
      executeCommand(inputVal);
      setInputVal('');
    } else if (e.key === 'ArrowUp') {
      e.preventDefault();
      if (history.length > 0) {
        const nextIdx = historyIdx === -1 ? history.length - 1 : Math.max(0, historyIdx - 1);
        setHistoryIdx(nextIdx);
        setInputVal(history[nextIdx] || '');
      }
    } else if (e.key === 'ArrowDown') {
      e.preventDefault();
      if (historyIdx !== -1) {
        const nextIdx = historyIdx + 1;
        if (nextIdx < history.length) {
          setHistoryIdx(nextIdx);
          setInputVal(history[nextIdx] || '');
        } else {
          setHistoryIdx(-1);
          setInputVal('');
        }
      }
    }
  };

  return (
    <div
      id="cisco-cli-modal-overlay"
      className="fixed inset-0 z-50 flex items-center justify-center bg-base/70 backdrop-blur-xs p-4"
    >
      <div
        id="cisco-cli-terminal-window"
        className={`flex flex-col bg-panel border border-accent/40 rounded-xl shadow-2xl overflow-hidden transition-all duration-200 ${
          isMaximized ? 'w-[96vw] h-[92vh]' : 'w-full max-w-4xl h-[650px]'
        }`}
      >
        <div
          id="cisco-cli-header"
          className="flex items-center justify-between px-4 py-2.5 bg-panel border-b border-line select-none"
        >
          <div className="flex items-center space-x-2.5">
            <div className="p-1.5 rounded-lg bg-accent-soft text-accent border border-accent/60">
              <Terminal className="w-4 h-4" />
            </div>
            <div>
              <div className="flex items-center space-x-2">
                <span className="text-sm font-semibold text-ink">{device.name}</span>
                <span className="text-xs px-2 py-0.5 rounded bg-panel text-accent font-mono">
                  {deviceTypeLabel(device.type)} · CLI Simulator
                </span>
              </div>
              <p className="text-[11px] text-ink-muted font-mono">
                IP: {isUnassignedIp(device.ipAddress) ? 'unassigned' : device.ipAddress}
              </p>
            </div>
          </div>

          <div className="flex items-center space-x-2">
            <button
              id="cisco-cli-clear-btn"
              onClick={() => setLines([])}
              title="Clear terminal"
              className="p-1.5 text-ink-muted hover:text-ink hover:bg-raised rounded transition-colors"
            >
              <Trash2 className="w-4 h-4" />
            </button>
            <button
              id="cisco-cli-maximize-btn"
              onClick={() => setIsMaximized(!isMaximized)}
              aria-label={isMaximized ? 'Restore the CLI size' : 'Maximise the CLI'}
              className="p-1.5 text-ink-muted hover:text-ink hover:bg-raised rounded transition-colors"
            >
              {isMaximized ? <Minimize2 className="w-4 h-4" /> : <Maximize2 className="w-4 h-4" />}
            </button>
            <button
              id="cisco-cli-close-btn"
              onClick={onClose}
              aria-label="Close the CLI"
              className="p-1.5 text-ink-muted hover:text-bad hover:bg-raised rounded transition-colors"
            >
              <X className="w-4 h-4" />
            </button>
          </div>
        </div>

        <div
          id="cisco-cli-output"
          onClick={() => inputRef.current?.focus()}
          className="flex-1 p-4 font-mono text-xs sm:text-sm overflow-y-auto bg-console text-console-ink space-y-1 select-text leading-relaxed"
        >
          {lines.map((line, idx) => (
            <div
              key={idx}
              className={`whitespace-pre-wrap ${
                line.type === 'prompt'
                  ? 'text-console-accent font-semibold'
                  : line.type === 'error'
                  ? 'text-console-bad'
                  : line.type === 'success'
                  ? 'text-console-ok'
                  : 'text-console-ink'
              }`}
            >
              {line.text}
            </div>
          ))}

          <div className="flex items-center space-x-2 pt-1">
            <span className="text-console-accent font-bold whitespace-nowrap font-mono">{getPrompt()}</span>
            <input
              ref={inputRef}
              id="cisco-cli-active-input"
              type="text"
              value={inputVal}
              onChange={(e) => setInputVal(e.target.value)}
              onKeyDown={handleKeyDown}
              autoFocus
              spellCheck={false}
              autoComplete="off"
              className="flex-1 bg-transparent text-console-ok outline-none border-none font-mono text-xs sm:text-sm p-0 m-0 caret-console-accent"
            />
          </div>
          <div ref={bottomRef} />
        </div>

        <div
          id="cisco-cli-quick-bar"
          className="flex items-center justify-between px-4 py-2 bg-panel/90 border-t border-line text-xs text-ink-muted font-mono"
        >
          <div className="flex items-center space-x-2 overflow-x-auto">
            <span className="text-ink-muted">Quick:</span>
            <button
              onClick={() => executeCommand('enable')}
              className="px-2 py-0.5 rounded bg-panel hover:bg-overlay text-accent transition-colors"
            >
              enable
            </button>
            <button
              onClick={() => executeCommand('conf t')}
              className="px-2 py-0.5 rounded bg-panel hover:bg-overlay text-accent transition-colors"
            >
              conf t
            </button>
            <button
              onClick={() => executeCommand('show ip int brief')}
              className="px-2 py-0.5 rounded bg-panel hover:bg-overlay text-accent transition-colors"
            >
              sh ip int br
            </button>
            <button
              onClick={() => executeCommand('show running-config')}
              className="px-2 py-0.5 rounded bg-panel hover:bg-overlay text-accent transition-colors"
            >
              sh run
            </button>
            <button
              onClick={() => executeCommand('show version')}
              className="px-2 py-0.5 rounded bg-panel hover:bg-overlay text-accent transition-colors"
            >
              sh ver
            </button>
          </div>
          <div className="hidden sm:flex items-center space-x-2 text-[11px] text-ink-muted">
            <span>↑↓ History</span>
            <span>•</span>
            <span>'?' for Help</span>
          </div>
        </div>
      </div>
    </div>
  );
};
