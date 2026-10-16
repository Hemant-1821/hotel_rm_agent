"""Skill-pack tests: layout, frontmatter, discovery by deepagents, and judgment content."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml
from deepagents.backends.filesystem import FilesystemBackend
from deepagents.middleware.skills import _list_skills

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"
SKILL_FILES = sorted(SKILLS_DIR.glob("*/SKILL.md"))
TOOL_NAMES = {"get_otb_summary", "get_segment_mix", "get_pickup_delta",
              "get_as_of_otb", "get_block_vs_transient_mix"}

# Skills that must encode commercial judgment: a numeric threshold and an action.
JUDGMENT_SKILLS = ["ota-concentration", "cancellation-pace", "pickup-interpretation",
                   "block-concentration", "adr-yield"]


def _frontmatter(path: Path) -> dict:
    text = path.read_text()
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    assert match, f"{path} has no YAML frontmatter"
    return yaml.safe_load(match.group(1))


def test_no_stray_markdown_outside_skill_dirs():
    # deepagents only discovers skills/<name>/SKILL.md — flat files are silently ignored.
    assert list(SKILLS_DIR.glob("*.md")) == []
    assert len(SKILL_FILES) >= 9


@pytest.mark.parametrize("path", SKILL_FILES, ids=lambda p: p.parent.name)
def test_frontmatter_name_matches_directory_and_spec(path):
    meta = _frontmatter(path)
    assert meta["name"] == path.parent.name
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", meta["name"])
    assert 20 <= len(meta["description"]) <= 1024


def test_deepagents_discovers_every_skill():
    backend = FilesystemBackend(root_dir=str(ROOT), virtual_mode=False)
    found = {s["name"] for s in _list_skills(backend, str(SKILLS_DIR))}
    assert found == {p.parent.name for p in SKILL_FILES}


@pytest.mark.parametrize("name", JUDGMENT_SKILLS)
def test_judgment_skills_have_thresholds_and_actions(name):
    body = (SKILLS_DIR / name / "SKILL.md").read_text()
    assert re.search(r"\d+\s*%|£\s?\d+|\b0 room nights\b", body), "no numeric threshold"
    assert re.search(r"recommend|action", body, re.I), "no recommended action"
    assert re.search(r"HIGH|CRITICAL|MODERATE|floor", body), "no severity / floor language"


def test_skills_only_reference_real_tools():
    for path in SKILL_FILES:
        for ref in set(re.findall(r"\bget_[a-z_]+\b", path.read_text())):
            assert ref in TOOL_NAMES, f"{path.parent.name} references unknown tool {ref}"


def test_index_lists_every_other_skill():
    index = (SKILLS_DIR / "skill-index" / "SKILL.md").read_text()
    for path in SKILL_FILES:
        if path.parent.name != "skill-index":
            assert f"`{path.parent.name}`" in index, path.parent.name
