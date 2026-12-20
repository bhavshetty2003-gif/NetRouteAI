import React from 'react';
import { DeviceType } from '../types/network';
import { RouterIcon, SwitchIcon, PCIcon } from './DeviceIcons';
import { Plus } from 'lucide-react';

interface DevicePaletteProps {
  onAddDevice: (type: DeviceType) => void;
}

export const DevicePalette: React.FC<DevicePaletteProps> = ({ onAddDevice }) => {
  const handleDragStart = (e: React.DragEvent, type: DeviceType) => {
    e.dataTransfer.setData('text/plain', type);
  };

  const devices: Array<{ type: DeviceType; name: string; icon: React.ReactNode; specs: string }> = [
    {
      type: 'router',
      name: 'Router',
      icon: <RouterIcon size={44} />,
      specs: 'Cisco 2911 (8x Gi Ports)',
    },
    {
      type: 'switch',
      name: 'Switch',
      icon: <SwitchIcon size={44} />,
      specs: 'Cisco 2960 (4x Fa Ports)',
    },
    {
      type: 'pc',
      name: 'PC',
      icon: <PCIcon size={44} />,
      specs: 'Workstation (1x Fa Port)',
    },
  ];

  return (
    <div
      id="device-palette-sidebar"
      className="w-56 lg:w-60 h-full bg-panel border-r border-line flex flex-col select-none overflow-y-auto"
    >
      <div className="p-3.5 border-b border-line bg-panel/40">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-accent">Device Palette</h3>
      </div>

      <div className="p-3 space-y-2.5 flex-1">
        {devices.map((item) => (
          <div
            key={item.type}
            id={`palette-item-${item.type}`}
            draggable
            onDragStart={(e) => handleDragStart(e, item.type)}
            onClick={() => onAddDevice(item.type)}
            className="group relative flex items-center p-3 rounded-xl bg-panel/60 hover:bg-raised/90 border border-line hover:border-accent/50 cursor-grab active:cursor-grabbing transition-all duration-150 shadow-sm hover:shadow-lift"
          >
            <div className="mr-3 shrink-0 flex items-center justify-center p-1 rounded-lg bg-panel group-hover:bg-panel/80 transition-colors">
              {item.icon}
            </div>
            <div className="flex-1 min-w-0">
              <div className="flex items-center justify-between">
                <span className="text-xs font-bold text-ink group-hover:text-accent transition-colors">
                  {item.name}
                </span>
                <Plus className="w-3.5 h-3.5 text-accent group-hover:text-accent opacity-0 group-hover:opacity-100 transition-opacity" />
              </div>
              <p className="text-[10px] text-ink-muted font-mono truncate mt-0.5">{item.specs}</p>
            </div>
          </div>
        ))}
      </div>
    </div>
  );
};
