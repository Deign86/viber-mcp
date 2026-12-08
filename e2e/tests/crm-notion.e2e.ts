// The Notion half: the CRM databases have the fields the rules name, and a row built from a
// crm_snapshot can be written and read back. The row is titled "ZZ E2E TEST ..." and goes to
// Notion's Trash when the test ends.
//
// Needs NOTION_TOKEN (see e2e/README.md). The round trip also needs VIBER_E2E_LIVE=1.
import { afterAll, beforeAll, describe, expect, test } from 'e2e';
import { LIVE, startViberMcp, type ViberMcp } from '../support/mcp.ts';
import {
  ACTIVITY,
  CLIENTS,
  NOTION,
  OWNERS,
  createClientRow,
  dataSource,
  getPage,
  plain,
  trashPage,
} from '../support/notion.ts';

const options = (property: any): string[] =>
  (property?.select?.options ?? []).map((option: { name: string }) => option.name);

describe('Notion CRM databases', { skip: !NOTION }, () => {
  test('Clients has the fields the rules write to', async () => {
    const { properties } = await dataSource(CLIENTS);
    expect(properties['GC Name'].type).toBe('title');
    for (const name of [
      'Client Name',
      'Business',
      'Preferred SQM',
      'Budget',
      'Preferred Location',
      'Listings Sent',
      'Next Step',
      'Notes',
    ]) {
      expect(properties[name]?.type).toBe('rich_text');
    }
    expect(properties['Viber Number'].type).toBe('phone_number');
    expect(properties['Last Activity'].type).toBe('date');
    expect(options(properties['Last From']).sort()).toEqual(['Client', 'Us']);
    const statuses = options(properties.Status);
    for (const status of [
      'New',
      'Listings sent',
      'Waiting on client',
      'Waiting on owner',
      'Ocular set',
      'Ocular done',
      'Negotiating / LOI',
      'Closed',
      'Dropped',
      'Broker - ignore',
    ]) {
      expect(statuses).toContain(status);
    }
  });

  test('Owners keeps owner contacts and availability apart from Clients', async () => {
    const { properties } = await dataSource(OWNERS);
    expect(properties['Owner / Contact'].type).toBe('title');
    for (const name of ['Number', 'Properties', 'Latest Availability', 'Open Questions', 'Handling Rules']) {
      expect(properties[name]).toBeDefined();
    }
    // The privacy rule: owner contacts stay in Owners, so Clients has no owner field at all.
    const clients = await dataSource(CLIENTS);
    expect(Object.keys(clients.properties).filter((name) => /owner/i.test(name))).toEqual([]);
  });

  test('Activity Log links each entry to a client and an owner', async () => {
    const { properties } = await dataSource(ACTIVITY);
    expect(properties.Entry.type).toBe('title');
    expect(properties.Date.type).toBe('date');
    expect(properties.Client.type).toBe('relation');
    expect(properties.Owner.type).toBe('relation');
    expect(options(properties.Type)).toContain('Listing sent');
  });
});

describe('a crm_snapshot becomes a Clients row', { skip: !(NOTION && LIVE) }, () => {
  let viber: ViberMcp;
  let pageId: string | undefined;

  beforeAll(async () => {
    viber = await startViberMcp();
  });

  afterAll(async () => {
    if (pageId) await trashPage(pageId);
    await viber?.close();
  });

  test('the digest of My Notes is written to Clients and read back unchanged', async () => {
    await viber.call('open_my_notes');
    const snapshot = await viber.call<{
      chat: string;
      listings_sent: string[];
      last_from: 'us' | 'them' | null;
      complete: boolean;
    }>('crm_snapshot', { screens: 1 });
    expect(snapshot.chat).toContain('My Notes');

    const gcName = `ZZ E2E TEST ${new Date().toISOString()}`;
    const row = {
      gcName,
      clientName: snapshot.chat,
      status: 'New',
      lastFrom: snapshot.last_from === 'them' ? ('Client' as const) : ('Us' as const),
      listingsSent: snapshot.listings_sent.join('; ') || 'None',
      notes: `e2e test row, safe to delete. Seeded from crm_snapshot (complete=${snapshot.complete}).`,
    };
    const created = await createClientRow(row);
    pageId = created.id;

    const { properties } = await getPage(created.id);
    expect(plain(properties['GC Name'])).toBe(gcName);
    expect(plain(properties['Client Name'])).toBe(row.clientName);
    expect(properties.Status.select.name).toBe('New');
    expect(properties['Last From'].select.name).toBe(row.lastFrom);
    expect(plain(properties['Listings Sent'])).toBe(row.listingsSent);
  });
});
