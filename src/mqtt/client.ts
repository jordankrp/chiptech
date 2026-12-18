import fs from 'fs';
import mqtt, { MqttClient as MqttLibClient } from 'mqtt';

export interface MqttConfig {
  endpoint: string;
  port: number;
  clientId: string;
  ca: string;
  cert: string;
  key: string;
}

export type MessageHandler = (topic: string, payload: string) => void;

/**
 * Thin wrapper around the mqtt library, configured for AWS IoT Core with TLS
 * mutual authentication.
 *
 * Two things worth knowing about this broker:
 *  - Your client id must equal your assigned line id, and only one connection
 *    may use it at a time — a second connection disconnects the first.
 *  - Subscriptions are re-established on every reconnect (see the 'connect'
 *    handler). Without that, a dropped session leaves you connected but deaf.
 */
export class MqttClient {
  private client: MqttLibClient | null = null;
  private subscriptions: Array<{ filter: string; handler: MessageHandler }> = [];

  connect(config: MqttConfig): Promise<void> {
    return new Promise((resolve, reject) => {
      const client = mqtt.connect({
        host: config.endpoint,
        port: config.port,
        protocol: 'mqtts',
        clientId: config.clientId,
        ca: fs.readFileSync(config.ca),
        cert: fs.readFileSync(config.cert),
        key: fs.readFileSync(config.key),
        rejectUnauthorized: true,
        clean: true,
        reconnectPeriod: 1_000,
      });
      this.client = client;

      client.on('message', (topic, message) => {
        const payload = message.toString();
        for (const sub of this.subscriptions) {
          if (topicMatches(topic, sub.filter)) sub.handler(topic, payload);
        }
      });

      // Fires on the first connect and on every reconnect.
      client.on('connect', () => {
        const filters = [...new Set(this.subscriptions.map((s) => s.filter))];
        if (filters.length > 0) {
          client.subscribe(filters, { qos: 1 }, (err, granted) => {
            if (err) console.error('Re-subscribe failed:', err.message);
            // A granted qos of 128 means the broker refused the filter (policy).
            for (const g of granted ?? []) {
              if ((g.qos as number) === 128) console.error('Subscription refused:', g.topic);
            }
          });
        }
        resolve();
      });

      client.on('error', (err) => reject(err));
    });
  }

  /**
   * Subscribe to a topic filter. Safe to call before the connection is up:
   * the filter is remembered and sent as soon as the broker connects.
   */
  subscribe(filter: string, handler: MessageHandler): Promise<void> {
    this.subscriptions.push({ filter, handler });

    return new Promise((resolve, reject) => {
      if (!this.client || !this.client.connected) {
        resolve(); // queued — the 'connect' handler will subscribe
        return;
      }
      this.client.subscribe(filter, { qos: 1 }, (err) => (err ? reject(err) : resolve()));
    });
  }

  /**
   * Publish a command. You may only publish to your own line — publishing to
   * another line's topics gets your connection closed by the broker.
   */
  publish(topic: string, payload: string): Promise<void> {
    return new Promise((resolve, reject) => {
      if (!this.client) return reject(new Error('Not connected'));
      this.client.publish(topic, payload, { qos: 1 }, (err) => (err ? reject(err) : resolve()));
    });
  }

  disconnect(): Promise<void> {
    return new Promise((resolve) => {
      if (!this.client) return resolve();
      this.client.end(false, undefined, () => resolve());
    });
  }
}

/** Standard MQTT topic matching: '+' matches one level, '#' the remainder. */
export function topicMatches(topic: string, filter: string): boolean {
  const t = topic.split('/');
  const f = filter.split('/');

  for (let i = 0; i < f.length; i++) {
    if (f[i] === '#') return true;
    if (i >= t.length) return false;
    if (f[i] !== '+' && f[i] !== t[i]) return false;
  }

  return t.length === f.length;
}
