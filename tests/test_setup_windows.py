"""setup.ps1 registers the server in every config Claude Desktop and Antigravity may read.

Regression (2026-12-30, a staff PC): the Microsoft Store Claude Desktop now reads
%LOCALAPPDATA%\\Claude-Data\\claude_<id>, but the script only knew the older folders, so the server
never loaded; then it crashed at the Antigravity step (`Join-Path a b, Join-Path c d` is one call).

Runs the real script in Windows PowerShell with temporary profile folders. uv, claude, agy and
Get-Process are replaced by functions, so nothing is installed or registered on this PC.
"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="runs setup.ps1")

FAKES = ("function uv {}; function claude {}; function agy {}; "
         "function Get-Process { 'Viber' }; ")


def _run(tmp_path):
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    for name in ("setup.ps1", "contacts.example.json"):
        shutil.copy(ROOT / name, checkout / name)
    home = tmp_path / "home"
    env = {**os.environ, "USERPROFILE": str(home), "HOMEDRIVE": home.drive,
           "HOMEPATH": str(home)[len(home.drive):],
           "APPDATA": str(home / "AppData/Roaming"), "LOCALAPPDATA": str(home / "AppData/Local")}
    result = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command",
         f"{FAKES}& '{checkout / 'setup.ps1'}'"],
        env=env, capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    return checkout


def _viber(config: Path):
    data = config.read_bytes()
    assert not data.startswith(b"\xef\xbb\xbf"), "a BOM breaks strict JSON readers"
    return json.loads(data.decode("utf-8"))


def test_every_claude_desktop_folder_and_antigravity_get_the_server(tmp_path):
    home = tmp_path / "home"
    local = home / "AppData/Local"
    claude = [home / "AppData/Roaming/Claude",
              local / "Packages/Claude_pzs8sxrjxfjjc/LocalCache/Roaming/Claude",
              local / "Claude-Data/claude_pzs8sxrjxfjjc"]
    for folder in claude:
        folder.mkdir(parents=True)

    checkout = _run(tmp_path)

    configs = [folder / "claude_desktop_config.json" for folder in claude]
    for config in [*configs, home / ".gemini/config/mcp_config.json"]:
        entry = _viber(config)["mcpServers"]["viber"]
        assert entry["command"].endswith(r".venv\Scripts\python.exe")
        assert [Path(a).name for a in entry["args"]] == ["server.py"]
    assert (checkout / "contacts.json").exists()


def test_other_settings_are_kept_and_backed_up(tmp_path):
    folder = tmp_path / "home/AppData/Local/Claude-Data/claude_pzs8sxrjxfjjc"
    folder.mkdir(parents=True)
    config = folder / "claude_desktop_config.json"
    before = {"preferences": {"name": "Ni\u00f1o"}, "mcpServers": {"other": {"command": "x"}}}
    config.write_text(json.dumps(before, ensure_ascii=False), encoding="utf-8")

    _run(tmp_path)

    after = _viber(config)
    assert after["mcpServers"].pop("viber")
    assert after == before
    backup = folder / "claude_desktop_config.json.bak"
    assert json.loads(backup.read_text(encoding="utf-8")) == before
