# End-to-end tests: Viber MCP and the Notion CRM

These tests use [e2e](https://github.com/tester-army/e2e) as the runner. The Viber MCP server has
no web or mobile screen of its own (it drives the Viber Desktop window), so the one target has no
engine: the tests start `server.py` and talk to it over MCP stdio, the way Claude does. No test
calls a model.

They sit beside the Python unit tests in `tests/` (which fake the backend). These run the real
server, and on request the real Viber and the real Notion CRM.

## What runs when

| File | Needs | What it proves |
|---|---|---|
| `tests/contract.e2e.ts` | Windows or macOS (the server has no Linux backend) | The server advertises the CRM tools, `crm_snapshot` has the expected arguments, and the rulebook it hands every client holds the CRM and privacy rules. |
| `tests/live-my-notes.e2e.ts` | `VIBER_E2E_LIVE=1`, Viber open and signed in | A note saved to My Notes is read back by `backread_chat`, and `crm_snapshot` digests the chat correctly and sends nothing. A PDF sent there is read back as a file with its name. |
| `tests/crm-notion.e2e.ts` | `NOTION_TOKEN`; the round trip also needs `VIBER_E2E_LIVE=1` | The Clients, Owners and Activity Log databases have the fields the rules write to, and a row built from a `crm_snapshot` is written to Clients and read back. |

Without the variables the live and Notion tests are reported as skipped.

## Run

```powershell
cd e2e
npm install
npx e2e doctor                      # can a run start here?
npx e2e run tests/contract.e2e.ts   # no Viber needed

$env:VIBER_E2E_LIVE = "1"           # drives the real Viber: don't use Viber while it runs
npx e2e run tests/live-my-notes.e2e.ts

$env:NOTION_TOKEN = "<integration token>"
npx e2e run tests/crm-notion.e2e.ts
```

`uv` must be on PATH (or set `UV` to its full path).

## What the live tests touch

- **Viber:** one note and one tiny PDF per run in **My Notes**, the private self-chat, both named
  `E2E CRM CHECK <id>`. Nothing is sent to any client, owner or group. They stay in My Notes.
- **Notion:** one Clients row titled `ZZ E2E TEST <time>`, moved to Notion's Trash when the test
  ends. If a run is killed before that, delete the row by hand.

## Notion token

1. In Notion: Settings, Connections, Develop or manage integrations, New integration (internal).
2. Open the page "APG Realty CRM (Viber)", the `...` menu, Connections, and add that integration.
3. Put its token in `NOTION_TOKEN` for the run. Never commit it.

The database ids are in `support/notion.ts`; `NOTION_CLIENTS_DS`, `NOTION_OWNERS_DS` and
`NOTION_ACTIVITY_DS` override them.

## What these tests do not cover

Claude is the link between the two connectors: it reads the digest and decides what to write in
Notion. That judgement (which status, which next step) is not tested here; these tests check both
ends it works with. A model-driven test of that step would need `agent.act` and a model key.
