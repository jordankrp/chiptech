/**
 * Message shapes published by the Virtual Factory.
 *
 * These describe the wire format only — how you model OEE internally is up to you.
 * See the factory reference for the full topic and sensor documentation.
 */

/** Topic: factory/<lineId>/<machineType>/state — published on every state change. */
export interface StateMessage {
  machineId: string;
  lineId: string;
  machineType: MachineType;
  state: MachineState;
  timestamp: string;
  uptime_seconds: number;
}

/** Topic: factory/<lineId>/<machineType>/telemetry — published every 5 seconds. */
export interface TelemetryMessage {
  machineId: string;
  lineId: string;
  machineType: MachineType;
  timestamp: string;
  sensors: {
    /** Cycles per hour. Non-zero only while the machine state is `running`. */
    throughput: number;
    temperature: number;
    [sensor: string]: number;
  };
}

export type MachineType = 'die-saw' | 'die-bonder' | 'wire-bonder' | 'mold-press' | 'trim-form';

export type MachineState =
  | 'idle'
  | 'running'
  | 'fault'
  | 'maintenance'
  | 'emergency-stop'
  | 'off';

export const MACHINE_TYPES: MachineType[] = [
  'die-saw',
  'die-bonder',
  'wire-bonder',
  'mold-press',
  'trim-form',
];

/**
 * Command payload for factory/<yourLineId>/<machineType>/cmd/start.
 *
 * A flat object of parameter names to values — parameter names, units and valid
 * ranges are in the factory reference. Values outside a documented range are
 * accepted by the broker but will not help you.
 */
export type StartCommand = Record<string, number>;
