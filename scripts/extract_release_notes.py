"""Extract one release's notes from the Chinese and English changelogs."""
from __future__ import annotations

import argparse
import re
from pathlib import Path


def extract_section(changelog: Path, tag: str) -> str:
    version = tag.removeprefix("v")
    heading_pattern = re.compile(
        rf"\[v?{re.escape(version)}\](?: \(\d{{4}}-\d{{2}}-\d{{2}}\)| - \d{{4}}-\d{{2}}-\d{{2}})"
    )
    sections = re.split(r"^##(?:[ \t]+|$)", changelog.read_text(encoding="utf-8"), flags=re.M)
    matches = []
    for section in sections[1:]:
        heading, _, body = section.partition("\n")
        if heading_pattern.fullmatch(heading.rstrip()):
            matches.append(body.strip())

    if len(matches) != 1 or not matches[0]:
        raise ValueError(f"{changelog.name}: expected exactly one non-empty section for {tag}")
    return matches[0]


def release_notes(tag: str, directory: Path) -> str:
    chinese = extract_section(directory / "CHANGELOG.md", tag)
    english = extract_section(directory / "CHANGELOG.en.md", tag)
    return f"## 简体中文\n\n{chinese}\n\n## English\n\n{english}\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", help="Release tag, such as v0.1.1")
    parser.add_argument("--output", type=Path, help="Write UTF-8 notes to this file")
    args = parser.parse_args()
    try:
        notes = release_notes(args.tag, Path(__file__).resolve().parents[1])
        if args.output is None:
            print(notes, end="")
        else:
            args.output.write_text(notes, encoding="utf-8", newline="\n")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
