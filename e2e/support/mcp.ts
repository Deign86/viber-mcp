// A real MCP stdio session with the Viber MCP server in this checkout, started the same way
// Claude starts it (`uv run server.py`). Every test goes through here.
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { Client } from '@modelcontextprotocol/sdk/client/index.js';
import { StdioClientTransport } from '@modelcontextprotocol/sdk/client/stdio.js';

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), '..', '..');

export type ViberMcp = {
  client: Client;
  /** The rulebook the server hands every client (guidelines.md). */
  instructions: string;
  /** Call a tool and return its JSON result; a tool error throws with the server's message. */
  call<T = Record<string, unknown>>(name: string, args?: Record<string, unknown>): Promise<T>;
  close(): Promise<void>;
};

function inheritedEnv(): Record<string, string> {
  const env: Record<string, string> = {};
  for (const [key, value] of Object.entries(process.env)) {
    if (value !== undefined) env[key] = value;
  }
  return env;
}

export async function startViberMcp(): Promise<ViberMcp> {
  const transport = new StdioClientTransport({
    command: process.env.UV ?? 'uv',
    args: ['--directory', REPO, 'run', 'server.py'],
    env: inheritedEnv(),
    stderr: 'inherit',
  });
  const client = new Client({ name: 'viber-mcp-e2e', version: '1.0.0' });
  await client.connect(transport);

  return {
    client,
    instructions: client.getInstructions() ?? '',
    async call<T>(name: string, args: Record<string, unknown> = {}): Promise<T> {
      // Viber tools scroll and wait on the real app; the SDK's 60 s default is too short.
      const result = await client.callTool({ name, arguments: args }, undefined, {
        timeout: 240_000,
      });
      const content = (result.content ?? []) as Array<{ type: string; text?: string }>;
      const text = content
        .filter((part) => part.type === 'text')
        .map((part) => part.text ?? '')
        .join('\n');
      if (result.isError) throw new Error(`${name} failed: ${text}`);
      if (result.structuredContent !== undefined) return result.structuredContent as T;
      return JSON.parse(text) as T;
    },
    close: () => client.close(),
  };
}

/** Live tests drive the signed-in Viber on this computer; they run only when asked to. */
export const LIVE = process.env.VIBER_E2E_LIVE === '1';
