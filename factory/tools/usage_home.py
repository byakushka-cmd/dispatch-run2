#!/usr/bin/env python3
"""Make a copy of Claude Code session logs that `harness usage` can read.

`harness usage` splits each log with `str.splitlines()`, which also breaks a line at
U+2028, U+2029 and U+0085. A JSON string may hold those characters raw. The seats' logs
did: their own input-validation tests used strings such as "ops<U+2028>", which reached
commands, command output and messages. The harness then failed with JSONDecodeError on
valid logs. This script copies every session log under `<source>/projects/` into `<dest>/projects/`
and replaces each raw U+2028, U+2029 and U+0085 with its JSON escape (`\\u2028`, `\\u2029`,
`\\u0085`). The escape decodes to the same character, so every record and every token count
stays identical. Logs that do not change are copied as they are.

    usage_home.py ~/.claude <dest>
    python -m harness usage <workspace> --home <dest> --exclude <id> ... --out usage.json
"""
import json
import pathlib
import sys

ESCAPES = {" ": "\\u2028", " ": "\\u2029", "\u0085": "\\u0085"}


def main(source, dest):
    source, dest = pathlib.Path(source).expanduser(), pathlib.Path(dest)
    changed = 0
    for path in sorted(source.glob("projects/*/*.jsonl")):
        text = path.read_text(encoding="utf-8", errors="replace")
        fixed = text
        for raw, escaped in ESCAPES.items():
            fixed = fixed.replace(raw, escaped)
        out = dest / path.relative_to(source)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(fixed, encoding="utf-8")
        if fixed != text:
            changed += 1
            # the escape must not change any record
            for a, b in zip(text.split("\n"), fixed.split("\n")):
                if a.strip():
                    assert json.loads(a) == json.loads(b), path
    print(f"copied logs to {dest / 'projects'}; {changed} needed escaping")


if __name__ == "__main__":
    main(*sys.argv[1:3])
