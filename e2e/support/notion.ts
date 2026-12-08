// The Notion side of the CRM, through Notion's public API. The MCP server never writes to
// Notion (Claude does, through the Notion connector), so these tests check the place Claude
// writes to: the three databases under "APG Realty CRM (Viber)".
//
// NOTION_TOKEN is an internal integration's token; the CRM page has to be shared with that
// integration. The ids below are the databases' data sources.
const API = 'https://api.notion.com/v1';
const VERSION = '2025-09-03';

export const CLIENTS = process.env.NOTION_CLIENTS_DS ?? '430c077f-a870-81d4-97a7-000b4e4fc981';
export const OWNERS = process.env.NOTION_OWNERS_DS ?? '430c077f-a870-8190-ae1e-000b72cf864c';
export const ACTIVITY = process.env.NOTION_ACTIVITY_DS ?? '430c077f-a870-8182-a601-000b3eb01307';

export const NOTION = Boolean(process.env.NOTION_TOKEN);

type Json = Record<string, any>;

async function notion(method: string, path: string, body?: Json): Promise<Json> {
  const response = await fetch(`${API}${path}`, {
    method,
    headers: {
      authorization: `Bearer ${process.env.NOTION_TOKEN ?? ''}`,
      'notion-version': VERSION,
      'content-type': 'application/json',
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const json = (await response.json()) as Json;
  if (!response.ok) {
    throw new Error(`Notion ${method} ${path}: HTTP ${response.status} ${json.message ?? ''}`);
  }
  return json;
}

export const dataSource = (id: string) => notion('GET', `/data_sources/${id}`);

const text = (value: string) => ({ rich_text: [{ text: { content: value.slice(0, 1900) } }] });

/** A Clients row built the way the guidelines' CRM section maps a crm_snapshot. */
export function createClientRow(row: {
  gcName: string;
  clientName: string;
  status: string;
  lastFrom: 'Us' | 'Client';
  listingsSent: string;
  notes: string;
}): Promise<Json> {
  return notion('POST', '/pages', {
    parent: { type: 'data_source_id', data_source_id: CLIENTS },
    properties: {
      'GC Name': { title: [{ text: { content: row.gcName } }] },
      'Client Name': text(row.clientName),
      Status: { select: { name: row.status } },
      'Last From': { select: { name: row.lastFrom } },
      'Listings Sent': text(row.listingsSent),
      Notes: text(row.notes),
    },
  });
}

export const getPage = (id: string) => notion('GET', `/pages/${id}`);

/** Test rows go to Notion's Trash, never stay in the CRM. */
export const trashPage = (id: string) => notion('PATCH', `/pages/${id}`, { in_trash: true });

export function plain(property: Json | undefined): string {
  const parts = property?.title ?? property?.rich_text ?? [];
  return parts.map((part: Json) => part.plain_text ?? '').join('');
}
