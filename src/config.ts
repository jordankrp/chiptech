import fs from 'fs';
import path from 'path';
import { fileURLToPath } from 'url';

const ROOT = path.resolve(fileURLToPath(import.meta.url), '../../');

export interface Config {
  mqtt: {
    endpoint: string;
    port: number;
    clientId: string;
    ca: string;
    cert: string;
    key: string;
  };
}

/**
 * Load config.json and resolve the certificate paths relative to the project root,
 * so the app works regardless of the directory you run it from.
 */
export function loadConfig(): Config {
  const configPath = path.join(ROOT, 'config.json');
  const raw = JSON.parse(fs.readFileSync(configPath, 'utf-8')) as Config;

  raw.mqtt.ca = path.resolve(ROOT, raw.mqtt.ca);
  raw.mqtt.cert = path.resolve(ROOT, raw.mqtt.cert);
  raw.mqtt.key = path.resolve(ROOT, raw.mqtt.key);

  if (raw.mqtt.clientId === 'YOUR_LINE_ID') {
    throw new Error('Set "mqtt.clientId" in config.json to your assigned line id (e.g. "line3")');
  }

  return raw;
}
