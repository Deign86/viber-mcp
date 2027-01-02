// The Viber half of the CRM flow on the real, signed-in Viber: write a note, read it back
// from the app's own UI, and digest the chat for the CRM.
//
// The only writes are one note and one small PDF in My Notes, the private self-chat (the repo's rule: test writes
// go to My Notes only). Run with VIBER_E2E_LIVE=1 on the computer where Viber is open, while
// nobody is using Viber.
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { afterAll, beforeAll, describe, expect, test } from 'e2e';
import { LIVE, startViberMcp, type ViberMcp } from '../support/mcp.ts';

type Message = { from: string; kind: string; text?: string; name?: string };

describe('Viber to CRM digest, live in My Notes', { skip: !LIVE }, () => {
  let viber: ViberMcp;
  // Letters and digits only: OCR and Viber's own text marks leave them alone.
  const marker = `E2E CRM CHECK ${Date.now().toString(36).toUpperCase()}`;

  beforeAll(async () => {
    viber = await startViberMcp();
  });

  afterAll(async () => {
    await viber?.close();
  });

  test('setup is ready: Viber running and the permissions granted', async () => {
    const setup = await viber.call<{
      ready: boolean;
      viber_running: boolean;
      permissions: Record<string, boolean>;
      to_fix: string[];
    }>('check_setup');
    expect(setup.viber_running).toBe(true);
    expect(Object.values(setup.permissions).every(Boolean)).toBe(true);
  });

  test('a note saved to My Notes lands in My Notes', async () => {
    const saved = await viber.call<{ saved_to: string; sent: boolean }>('save_to_my_notes', {
      text: marker,
    });
    expect(saved.saved_to).toBe('My Notes');
    expect(saved.sent).toBe(true);

    // The header, not the sidebar, says which chat is open.
    const chat = await viber.call<{ open: boolean; title: string; is_group: boolean }>(
      'current_chat',
    );
    expect(chat.open).toBe(true);
    expect(chat.title).toContain('My Notes');
    expect(chat.is_group).toBe(false);
  });

  test('backread_chat reads the note back as our own newest message', async () => {
    const backread = await viber.call<{ count: number; last_from: string; messages: Message[] }>(
      'backread_chat',
      { screens: 2, until: marker },
    );
    expect(backread.count).toBeGreaterThan(0);
    const newest = backread.messages[backread.messages.length - 1];
    expect(newest.from).toBe('me');
    expect(newest.text ?? '').toContain(marker);
    expect(backread.last_from).toBe('me');
  });

  test('crm_snapshot digests the open chat without sending anything', async () => {
    const before = await viber.call<{ messages: Message[] }>('backread_chat', { screens: 1 });

    const snapshot = await viber.call<{
      chat: string;
      kind: string;
      gc: Record<string, string>;
      listings_sent: string[];
      counts: { ours: number; theirs: number };
      last_from: string | null;
      they_replied: boolean;
      mentions: { ocular: boolean; loi: boolean; says_broker: boolean };
      our_latest: string[];
    }>('crm_snapshot', { screens: 2 });

    expect(snapshot.chat).toContain('My Notes');
    // My Notes is neither a client GC (no NAME-TYPE-(SQM, CITY) name) nor a group.
    expect(snapshot.kind).toBe('one_to_one');
    expect(snapshot.gc).toEqual({});
    expect(snapshot.last_from).toBe('us');
    expect(snapshot.counts.ours).toBeGreaterThan(0);
    // Nobody else writes in My Notes.
    expect(snapshot.they_replied).toBe(false);
    expect(snapshot.counts.theirs).toBe(0);
    expect(snapshot.mentions.says_broker).toBe(false);
    expect(snapshot.our_latest.join('\n')).toContain(marker);

    // Still the same newest message: the digest sent nothing.
    const after = await viber.call<{ messages: Message[] }>('backread_chat', { screens: 1 });
    const last = (messages: Message[]) => messages[messages.length - 1]?.text ?? '';
    expect(last(after.messages)).toBe(last(before.messages));
    expect(last(after.messages)).toContain(marker);
  });

  test('a PDF is read back as a file with its name', async () => {
    const folder = await mkdtemp(join(tmpdir(), 'viber-e2e-'));
    const name = `${marker}.pdf`;
    try {
      await writeFile(
        join(folder, name),
        '%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n' +
          '2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n' +
          '3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n' +
          'trailer<</Root 1 0 R>>\n%%EOF\n',
      );
      await viber.call('send_files', { paths: [join(folder, name)], expect_chat: 'My Notes' });
    } finally {
      await rm(folder, { recursive: true, force: true });
    }

    const { messages } = await viber.call<{ messages: Message[] }>('backread_chat', { screens: 1 });
    const newest = messages[messages.length - 1];
    expect(newest.kind).toBe('file');
    expect(newest.from).toBe('me');
    // The name is read off the screen: letters can be misread, the extension and words not.
    expect(newest.name ?? '').toContain('E2E CRM CHECK');
    expect((newest.name ?? '').toLowerCase()).toContain('.pdf');
  });
});
