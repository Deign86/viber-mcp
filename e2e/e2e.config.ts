import type { E2EConfig } from 'e2e';

// The Viber MCP server has no web or mobile UI of its own: it drives the Viber Desktop
// window. So the one target has no engine, and the tests talk to the server over MCP stdio
// (support/mcp.ts) exactly as Claude does. No test calls a model.
export default {
  targets: [{ name: 'viber-mcp', platform: 'mcp' }],
  tests: 'tests/**/*.e2e.ts',
  // A backread of a long chat scrolls screen by screen; My Notes can be long.
  timeout: 300_000,
  // One Viber window: never two tests at once.
  workers: 1,
} satisfies E2EConfig;
