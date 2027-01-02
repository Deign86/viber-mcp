// What every client gets from the server before any tool runs: the tools of the CRM chain
// and the CRM rules. Needs the server to start (Windows or macOS), not a signed-in Viber.
import { afterAll, beforeAll, describe, expect, test } from 'e2e';
import { startViberMcp, type ViberMcp } from '../support/mcp.ts';

describe('server contract for the CRM flow', () => {
  let viber: ViberMcp;

  beforeAll(async () => {
    viber = await startViberMcp();
  });

  afterAll(async () => {
    await viber?.close();
  });

  test('advertises the tools the CRM flow needs', async () => {
    const { tools } = await viber.client.listTools();
    const names = tools.map((tool) => tool.name);
    for (const name of [
      'check_setup',
      'current_chat',
      'list_chats',
      'search_and_open',
      'open_my_notes',
      'save_to_my_notes',
      'backread_chat',
      'crm_snapshot',
    ]) {
      expect(names).toContain(name);
    }
  });

  test('crm_snapshot takes a chat name and a screen limit, both optional', async () => {
    const { tools } = await viber.client.listTools();
    const snapshot = tools.find((tool) => tool.name === 'crm_snapshot');
    expect(snapshot).toBeDefined();
    const schema = snapshot!.inputSchema as {
      properties?: Record<string, unknown>;
      required?: string[];
    };
    expect(Object.keys(schema.properties ?? {}).sort()).toEqual(['chat', 'screens']);
    expect(schema.required ?? []).toEqual([]);
    expect(snapshot!.description ?? '').toContain('Sends nothing');
  });

  test('the chat readers say how attachments are listed', async () => {
    const { tools } = await viber.client.listTools();
    for (const name of ['list_messages', 'backread_chat']) {
      const description = tools.find((tool) => tool.name === name)?.description ?? '';
      for (const kind of ['"file"', '"video"', '"voice"', '"attachment"']) {
        expect(description).toContain(kind);
      }
    }
  });

  test('hands the client the CRM rules', async () => {
    const rules = JSON.stringify(await viber.call('get_rules', { topic: 'crm' }));
    expect(rules).toContain('APG Realty CRM (Viber)');
    // The server never writes to Notion itself: the client pairs it with the Notion connector.
    expect(rules).toContain("can't");
    expect(rules).toContain('Notion connector');
    for (const database of ['Clients', 'Owners', 'Activity Log']) {
      expect(rules).toContain(database);
    }
    expect(rules).toContain('Read before you act');
    expect(rules).toContain('Write after you act');
    expect(rules).toContain('crm_snapshot');
    // Privacy rules that keep the CRM inside the Data Privacy Act.
    expect(rules).toContain('Data Privacy Act');
    expect(rules).toContain('Owner contacts stay in Owners');
    expect(rules).toContain('Broker - ignore');
  });
});
