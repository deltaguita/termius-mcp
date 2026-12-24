"""The script header, the package and the plugin describe one server; keep them agreeing."""
import json
import re
import tomllib
from pathlib import Path

import server

ROOT = Path(server.__file__).parent
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
PLUGIN = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())


def test_the_script_header_and_the_package_pin_the_same_dependencies():
    block = re.search(r"^# /// script\n(.*?)^# ///$", (ROOT / "server.py").read_text(),
                      re.M | re.S).group(1)
    header = tomllib.loads(re.sub(r"^# ?", "", block, flags=re.M))
    assert header["dependencies"] == PROJECT["dependencies"]
    assert header["requires-python"] == PROJECT["requires-python"]


def test_the_plugin_and_the_changelog_carry_the_package_version():
    assert PLUGIN["version"] == PROJECT["version"]
    newest = re.search(r"^## (\S+)", (ROOT / "CHANGELOG.md").read_text(), re.M).group(1)
    assert newest == PROJECT["version"]


def test_the_plugin_starts_this_server_and_asks_about_host_keys():
    spec = PLUGIN["mcpServers"]["termius"]
    assert spec["args"][-1] == "${CLAUDE_PLUGIN_ROOT}/server.py"
    assert PLUGIN["userConfig"]["hostkey"]["default"] == "ask"
    used = set(re.findall(r"\$\{user_config\.(\w+)\}", json.dumps(spec)))
    assert used == set(PLUGIN["userConfig"])
