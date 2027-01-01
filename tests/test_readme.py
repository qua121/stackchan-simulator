"""The English guide keeps up with the program: it names options, scripts and files
that exist. Expected: the scripts and the files."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OTHER_TOOLS = {"--dev", "--editable", "--transport", "--help"}  # uv, claude and argparse


def read(path: str) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def test_each_readme_leads_to_the_other_and_names_the_supported_language():
    assert "(README.en.md)" in read("README.md")
    assert "正式に対応する言語は日本語だけ" in read("README.md")
    assert "(README.md)" in read("README.en.md")
    assert "Japanese is the only officially supported language" in read("README.en.md")


def test_the_english_guide_names_scripts_options_and_files_that_exist():
    guide = read("README.en.md")
    scripts = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "scripts").glob("*.py"))
    options = set(re.findall(r"(?<![\w-])--[a-z][a-z-]+", guide)) - OTHER_TOOLS
    assert options and [option for option in options if f'"{option}"' not in scripts] == []
    files = re.findall(r"scripts/\w+\.py", guide)
    files += re.findall(r"\]\((?!https?:|#)([^)#]+)", guide)
    assert files and [name for name in files if not (ROOT / name).exists()] == []
