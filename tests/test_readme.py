"""The English guide keeps up with the program: it names what the (Japanese) screen shows,
and options, scripts and files that exist. Expected: the page, the scripts and the files."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
JAPANESE = re.compile(r"[ぁ-んァ-ヶ一-龠]")
OTHER_TOOLS = {"--dev", "--editable", "--transport", "--help"}  # uv, claude and argparse


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_each_readme_leads_to_the_other_and_names_the_supported_language():
    assert "(README.en.md)" in read("README.md")
    assert "正式に対応する言語は日本語だけ" in read("README.md")
    assert "(README.md)" in read("README.en.md")
    assert "Japanese is the only officially supported language" in read("README.en.md")


def test_the_english_guide_translates_words_that_are_on_the_screen():
    static = "src/stackchan_sim/web/static"
    screen = read(f"{static}/index.html") + read(f"{static}/js/app.js")
    section = read("README.en.md").split("## Dashboard words", 1)[1].split("\n## ", 1)[0]
    words = [row.split("|")[1].strip() for row in section.splitlines() if row.startswith("|")]
    words = [word for word in words if JAPANESE.search(word)]
    assert len(words) > 30
    assert [word for word in words if word not in screen] == []


def test_the_english_guide_names_scripts_options_and_files_that_exist():
    guide = read("README.en.md")
    scripts = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "scripts").glob("*.py"))
    options = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", guide)) - OTHER_TOOLS
    assert options and [option for option in options if f'"{option}"' not in scripts] == []
    files = re.findall(r"scripts/\w+\.py", guide)
    files += re.findall(r"\]\((?!https?:|#)([^)#]+)", guide)
    assert files and [name for name in files if not (ROOT / name).exists()] == []
