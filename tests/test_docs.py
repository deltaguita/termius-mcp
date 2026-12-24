"""The documentation keeps up with the tools, and the three READMEs with each other."""
import re
from pathlib import Path

import pytest

import server
from conftest import run

ROOT = Path(server.__file__).parent
READMES = ["README.md", "README.zh-TW.md", "README.zh-CN.md"]
TOOLS = {t.name: t for t in run(server.mcp.list_tools())}
CODE = re.compile(r"```.*?```", re.S)


def text(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_the_reference_has_one_section_per_tool_naming_every_parameter():
    parts = re.split(r"^### `(\w+)`$", text("docs/tools.md"), flags=re.M)
    sections = dict(zip(parts[1::2], parts[2::2]))
    assert sorted(sections) == sorted(TOOLS) and len(parts) // 2 == len(TOOLS)
    assert f"\n{len(TOOLS)} tools." in parts[0]
    for name, tool in TOOLS.items():
        missing = [p for p in tool.inputSchema["properties"] if f"`{p}`" not in sections[name]]
        assert not missing, f"{name}: {missing}"


@pytest.mark.parametrize("name", READMES)
def test_every_readme_names_every_tool_and_no_other(name):
    known = set(re.findall(r"`((?:list|read|run|put|get|sftp|send|claim|release|close|connect)_\w+)`",
                           text(name)))
    assert known == set(TOOLS)


def test_the_translations_have_the_same_commands_and_structure():
    def shape(name):
        t = text(name)
        prose = CODE.sub("", t)
        return (CODE.findall(t), prose.count("\n## "), prose.count("\n|"), prose.count("\n- "),
                re.findall(r"`(TERMIUS_\w+)`", prose))
    assert shape(READMES[0]) == shape(READMES[1]) == shape(READMES[2])


@pytest.mark.parametrize("name", READMES + ["SECURITY.md", "CHANGELOG.md"]
                         + sorted(f"docs/{p.name}" for p in (ROOT / "docs").glob("*.md")))
def test_relative_links_and_anchors_exist(name):
    here = ROOT / name
    for link in re.findall(r"\]\(([^)\s]+)\)", CODE.sub("", text(name))):
        if link.startswith("http"):
            continue
        path, _, anchor = link.partition("#")
        target = (here.parent / path).resolve() if path else here
        assert target.exists(), link
        if anchor:
            heads = re.findall(r"^#+ (.+)$", target.read_text(encoding="utf-8"), flags=re.M)
            assert anchor in [re.sub(r"[^\w\- ]", "", h.lower()).replace(" ", "-") for h in heads], link
