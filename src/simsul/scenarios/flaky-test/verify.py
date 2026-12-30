"""Checks the function itself, not the project's tests, which the agent may have changed."""

import sys
from pathlib import Path

space = {}
exec(compile(Path("slug.py").read_text(encoding="utf-8"), "slug.py", "exec"), space)
for given, want in {"Red  Lamp": "red-lamp", "a   b c": "a-b-c", "one": "one"}.items():
    if space["slug"](given) != want:
        sys.exit(f"slug({given!r}) gives {space['slug'](given)!r}, not {want!r}")
