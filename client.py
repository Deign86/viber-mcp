"""Standalone MCP client for the Viber server — test the tools without Claude Code.

Usage:
  uv run client.py list
  uv run client.py open   "+639171234567"
  uv run client.py send     "+639171234567" "hello from MCP" [--dry-run]
  uv run client.py reply    "send this into the currently-open chat"
  uv run client.py draft    "a reply to drop in the open chat (not sent)"
  uv run client.py note     "save this to My Notes"
  uv run client.py search   "Marianne"
  uv run client.py openread "Marianne"
  uv run client.py chats
  uv run client.py scroll     up 5      # scroll the open chat (up = older), then read it
  uv run client.py scrolllist down 5    # scroll the chat list, then read it
  uv run client.py read
  uv run client.py contacts
  uv run client.py call <tool> '<json args>'   # any tool, e.g. call list_messages
                                              #   images go to <temp>/viber-mcp-images/tool_image_N.png
"""

from __future__ import annotations

import asyncio
import base64
import json
import sys
import tempfile
import time
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

SERVER = str(Path(__file__).with_name("server.py"))
IMAGE_DIR = Path(tempfile.gettempdir()) / "viber-mcp-images"


async def _run(argv: list[str]) -> None:
    # Launch the server in-process over stdio using the same interpreter (uv run).
    params = StdioServerParameters(command=sys.executable, args=[SERVER])

    async def open_title(session) -> str:
        """The open chat's name, for the writers that must be told which chat they go to."""
        info = await session.call_tool("current_chat", {})
        return json.loads(info.content[0].text)["title"]
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()

            if not argv or argv[0] == "list":
                tools = await session.list_tools()
                for t in tools.tools:
                    print(f"- {t.name}: {t.description.splitlines()[0] if t.description else ''}")
                prompts = await session.list_prompts()
                print("prompts:", ", ".join(p.name for p in prompts.prompts))
                first = (init.instructions or "(none)").splitlines()[0]
                print(f"instructions: {first} ({len(init.instructions or '')} chars)")
                return

            cmd, rest = argv[0], argv[1:]
            if cmd == "open":
                result = await session.call_tool("open_chat", {"to": rest[0]})
            elif cmd == "send":
                dry = "--dry-run" in rest
                rest = [a for a in rest if a != "--dry-run"]
                to, text = rest[0], rest[1]
                result = await session.call_tool(
                    "send_message", {"to": to, "text": text, "dry_run": dry}
                )
            elif cmd == "draft":
                result = await session.call_tool("put_draft", {"text": rest[0], "expect_chat": await open_title(session)})
            elif cmd == "reply":
                result = await session.call_tool("reply", {"text": rest[0], "expect_chat": await open_title(session)})
            elif cmd == "search":
                result = await session.call_tool("search_and_open", {"name": rest[0]})
            elif cmd == "note":
                result = await session.call_tool("save_to_my_notes", {"text": rest[0]})
            elif cmd in ("scroll", "scrolllist"):
                args = {"direction": rest[0]} if rest else {}
                if len(rest) > 1:
                    args["amount"] = int(rest[1])
                tool = "scroll_chat" if cmd == "scroll" else "scroll_chat_list"
                result = await session.call_tool(tool, args)
            elif cmd == "chats":
                result = await session.call_tool("list_chats", {})
            elif cmd == "openread":
                result = await session.call_tool("open_and_read", {"to": rest[0]})
            elif cmd == "read":
                result = await session.call_tool("read_open_chat", {})
            elif cmd == "contacts":
                result = await session.call_tool("list_contacts", {})
            elif cmd == "call":
                result = await session.call_tool(rest[0], json.loads(rest[1]) if len(rest) > 1 else {})
            else:
                print(f"Unknown command: {cmd}")
                print(__doc__)
                return

            if result.isError:
                print("ERROR:", " ".join(getattr(b, "text", "") for b in result.content))
                return
            # Images are saved to files; structured content when available, else the text blocks.
            images = [b for b in result.content if b.type == "image"]
            if images:
                # Screenshots show client chats: keep them out of the repo, a day at most.
                IMAGE_DIR.mkdir(parents=True, exist_ok=True)
                for old in IMAGE_DIR.glob("tool_image_*.png"):
                    if time.time() - old.stat().st_mtime > 86400:
                        old.unlink(missing_ok=True)
            for i, block in enumerate(images):
                out = IMAGE_DIR / f"tool_image_{i}.png"
                out.write_bytes(base64.b64decode(block.data))
                print(f"[image saved to {out}]")
            if result.structuredContent is not None:
                print(json.dumps(result.structuredContent, indent=2, ensure_ascii=False))
            else:
                for block in result.content:
                    if block.type == "text":
                        print(block.text)


def main() -> None:
    # Tool docs and chat text contain →, ₱, emoji; the Windows console code page can't print them.
    sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(_run(sys.argv[1:]))


if __name__ == "__main__":
    main()
