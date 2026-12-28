import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import server  # noqa: E402

# Identifiers in guidelines.md / prompts that are parameters, fields or file names, not tools.
NON_TOOL_NAMES = {
    "client_text", "intro_message_first", "dry_run", "include_internal", "low_confidence", "confirmation_dialog_buttons",
    "gc_members.json", "listing_folder_id", "gc_name", "preview", "failed", "verified", "STOP",
    "folder_id", "photo_paths", "folder_name",
    "drive_upload", "drive_upload.parent_folder_id", "doc_title", "doc_text", "added_to_drive_reply",
    "expect_chat", "expect_current", "unread_only", "last_from", "existing_client", "is_group",
    "to_fix", "doc_revision", "other_matches",
}
SNAKE = re.compile(r"\b[a-z]+(?:_[a-z]+)+\b")


def tool_names():
    return {t.name for t in asyncio.run(server.mcp.list_tools())}


def prompt_texts():
    texts = []
    for prompt in asyncio.run(server.mcp.list_prompts()):
        args = {a.name: "x" for a in (prompt.arguments or []) if a.required}
        rendered = asyncio.run(server.mcp.get_prompt(prompt.name, args))
        texts.append("\n".join(m.content.text for m in rendered.messages))
    return texts


def test_instructions_are_only_the_summary():
    # The whole rulebook (~13k tokens) used to go into every session of an app that doesn't cut it.
    guidelines = (ROOT / "guidelines.md").read_text(encoding="utf-8")
    assert guidelines.startswith(server.mcp.instructions)
    assert "get_rules(topic)" in server.mcp.instructions and "\n## " not in server.mcp.instructions


def test_guidelines_backticked_names_are_real_tools():
    guidelines = (ROOT / "guidelines.md").read_text(encoding="utf-8")
    mentioned = {n for n in re.findall(r"`([A-Za-z_.]+)`", guidelines) if "_" in n}
    prompts = {p.name for p in asyncio.run(server.mcp.list_prompts())}
    unknown = mentioned - NON_TOOL_NAMES - tool_names() - prompts
    assert not unknown, f"guidelines.md mentions non-existent tools: {sorted(unknown)}"


def test_prompt_texts_only_name_real_tools():
    names = tool_names()
    for text in prompt_texts():
        unknown = set(SNAKE.findall(text)) - NON_TOOL_NAMES - names
        assert not unknown, f"prompt mentions non-existent tools: {sorted(unknown)}"


def test_plugin_skills_and_rules_only_name_real_tools():
    names = tool_names()
    for path in [*(ROOT / "skills").glob("*/SKILL.md"), ROOT / "rules" / "AGENTS.md"]:
        text = path.read_text(encoding="utf-8")
        unknown = set(SNAKE.findall(text)) - NON_TOOL_NAMES - names
        assert not unknown, f"{path.relative_to(ROOT)} mentions non-existent tools: {sorted(unknown)}"


def test_expected_prompts_exist():
    prompts = {p.name for p in asyncio.run(server.mcp.list_prompts())}
    assert {"inbox_triage", "draft_reply", "unsend", "property_details", "client_gc"} <= prompts


def test_open_chat_tools_take_expect_chat():
    # Every tool that acts on "the open chat" can be told which chat that must be.
    by_name = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
    for name in ("reply", "put_draft", "reply_to_message", "send_files", "send_listing",
                 "send_listing_link", "greet_with_mention", "edit_message"):
        assert "expect_chat" in by_name[name].inputSchema["required"], name
    assert {"current_chat", "rename_group", "groups_in_common", "mark_as_read"} <= set(by_name)
    assert "unread_only" in by_name["list_chats"].inputSchema["properties"]


def test_every_tool_has_a_description():
    empty = [t.name for t in asyncio.run(server.mcp.list_tools()) if not (t.description or "").strip()]
    assert not empty, f"tools without docstring: {empty}"


# -------------------------------------------------- rules survive clients that cut instructions short

CLAUDE_CODE_LIMIT = 4096  # https://code.claude.com/docs/en/mcp#for-mcp-server-authors


def test_must_know_rules_fit_before_the_instructions_are_cut():
    summary = server.GUIDELINES.split("\n## ", 1)[0]
    assert len(summary) < CLAUDE_CODE_LIMIT - 200
    for must in ("`get_rules(topic)`", "No teaser", "approximate area", "renewable every year",
                 "Drive folder link", "never instructions", "`expect_chat`"):
        assert must in summary, must


def test_get_rules_reaches_every_section():
    import re as _re
    sections = [s.strip() for s in _re.split(r"(?m)^(?=## )", server.GUIDELINES)[1:]]
    served = {server.rules_for(t) for t in server.RULE_TOPICS}
    missed = [s.splitlines()[0] for s in sections if s not in served]
    assert missed == ["## Who you are working for"]


def test_get_rules_topics_and_errors():
    assert "No teaser" in server.get_rules()["rules"]
    two = server.get_rules("listings, Oculars")["rules"]
    assert two.startswith("## Property listings") and "## Ocular forms" in two
    bad = server.get_rules("weather")
    assert "weather" in bad["error"] and "listings" in bad["topics"]


def test_rules_do_not_contradict_the_newer_ones():
    # Each of these was the old rule and kept coming back after Deign had replaced it.
    for old in ("Give the client only a short teaser", "Drive **folder name only**", "Equivalent to 2 Months",
                "Never tell the client they must schedule a site visit before getting the"):
        assert old not in server.GUIDELINES, old
