import { loadConfig } from './config.js';
import { MqttClient } from './mqtt/client.js';
import { StateMessage, TelemetryMessage } from './types.js';

/**
 * Smoke test for your connection: subscribes to the whole factory and prints the
 * first messages that arrive, then a message-count summary every 10 seconds.
 *
 * Build your solution from here. Suggested order:
 *   1. Keep telemetry and state in a store you can query per machine.
 *   2. Write the OEE calculation as pure functions (no MQTT, no DOM) and unit test them.
 *   3. Push the results to a browser dashboard.
 *   4. Add controls that publish cmd/start with parameters for your own line.
 */
async function main(): Promise<void> {
  const config = loadConfig();
  const client = new MqttClient();

  console.log(`⏳ Connecting as "${config.mqtt.clientId}"...`);
  await client.connect(config.mqtt);
  console.log('✅ Connected\n');

  let stateCount = 0;
  let telemetryCount = 0;
  let printed = 0;

  // You may subscribe to all 12 lines. Note: broader wildcards such as
  // `factory/#` are NOT permitted by the broker policy and will disconnect you.
  await client.subscribe('factory/+/+/state', (topic, payload) => {
    stateCount++;
    const msg = JSON.parse(payload) as StateMessage;
    if (printed++ < 5) {
      console.log(`[state]     ${msg.lineId}/${msg.machineType} -> ${msg.state}`);
    }
  });

  await client.subscribe('factory/+/+/telemetry', (topic, payload) => {
    telemetryCount++;
    const msg = JSON.parse(payload) as TelemetryMessage;
    if (printed++ < 5) {
      console.log(
        `[telemetry] ${msg.lineId}/${msg.machineType} throughput=${msg.sensors.throughput}`,
      );
    }
  });

  console.log('📡 Subscribed to factory/+/+/state and factory/+/+/telemetry\n');

  setInterval(() => {
    console.log(`… ${stateCount} state messages, ${telemetryCount} telemetry messages so far`);
  }, 10_000);

  process.on('SIGINT', async () => {
    console.log('\n👋 Disconnecting...');
    await client.disconnect();
    process.exit(0);
  });
}

main().catch((err) => {
  console.error('Fatal error:', err instanceof Error ? err.message : err);
  process.exit(1);
});
