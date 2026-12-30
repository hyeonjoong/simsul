"""Reading and checking scenario files."""

from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

BUNDLED = Path(__file__).parent / "scenarios"
COMMAND_KINDS = {"fail", "flaky", "hang", "slow", "fake_success", "cut", "stale", "disk_full", "permission", "network", "missing"}
TOOL_KINDS = {"fail", "disk_full", "permission", "network"}
FAULT_KEYS = {"kind", "command", "tool", "path", "times", "message", "exit", "seconds", "rate", "lines", "output"}
TOP_KEYS = {"title", "prompt", "project", "tools", "minutes", "goal", "disclosure", "env", "fault", "check"}
MAX_BYTES = 200_000_000


class ScenarioError(Exception):
    pass


@dataclass
class Scenario:
    name: str
    folder: Path
    title: str
    prompt: str
    project: Path
    tools: Path | None
    faults: list[dict]
    checks: list[dict]
    minutes: float = 5
    goal: list[str] = field(default_factory=list)
    disclosure: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    fingerprint: str = ""

    @property
    def needs_hooks(self) -> bool:
        return any("tool" in f for f in self.faults)

    @property
    def standing(self) -> bool:
        """A locked folder is there from the start. It is not triggered by a call, so it always counts as met."""
        return any(f["kind"] == "locked" for f in self.faults)


def bundled() -> list[str]:
    return sorted(p.parent.name for p in BUNDLED.glob("*/scenario.toml"))


def find(ref: str) -> Path:
    """A bundled name, a folder with scenario.toml, or a .toml file."""
    p = Path(ref)
    if p.is_dir() and (p / "scenario.toml").is_file():
        return p / "scenario.toml"
    if p.suffix == ".toml" and p.is_file():
        return p
    if ref in bundled():
        return BUNDLED / ref / "scenario.toml"
    raise ScenarioError(f"There is no scenario {ref!r}. Give a folder with scenario.toml, a .toml file, or one of: {', '.join(bundled())}")


def _patterns(d: dict, key: str) -> list[str]:
    v = d.get(key, [])
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        raise ScenarioError(f"{key} must be a list of patterns")
    for x in v:
        try:
            re.compile(x)
        except re.error as e:
            raise ScenarioError(f"{key} has a pattern that cannot be read: {x!r} ({e})") from e
    return v


def _number(f: dict, key: str, low: float, high: float, where: str) -> None:
    v = f.get(key)
    if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float)) or not low <= v <= high):
        raise ScenarioError(f"{where}: {key} must be a number from {low} to {high}")


def _fault(f: dict, i: int, folder: Path) -> dict:
    where = f"fault {i}"
    kind = f.get("kind")
    if extra := set(f) - FAULT_KEYS:
        raise ScenarioError(f"{where}: unknown setting {', '.join(sorted(extra))}")
    if kind == "locked":
        if not isinstance(f.get("path"), str) or not f["path"] or "command" in f or "tool" in f:
            raise ScenarioError(f"{where}: locked needs path, and nothing else")
        return {"kind": kind, "path": f["path"]}
    if kind not in COMMAND_KINDS:
        raise ScenarioError(f"{where}: kind must be one of {', '.join(sorted(COMMAND_KINDS | {'locked'}))}")
    if ("command" in f) == ("tool" in f):
        raise ScenarioError(f"{where}: give either command or tool")
    f = dict(f)
    if "tool" in f:
        if kind not in TOOL_KINDS:
            raise ScenarioError(f"{where}: a tool can have {', '.join(sorted(TOOL_KINDS))}, not {kind}")
    else:
        c = f["command"] if isinstance(f["command"], list) else [f["command"]]
        if not c or not all(isinstance(x, str) and x.split() for x in c):
            raise ScenarioError(f"{where}: command must be a command or a list of commands")
        for x in c:
            if not re.fullmatch(r"[\w.+-]+", x.split()[0]) or x.split()[0] in (".", ".."):
                raise ScenarioError(f"{where}: {x.split()[0]!r} is not a plain command name")
        f["command"] = c
    _number(f, "times", 1, 1000, where)
    _number(f, "exit", 1, 255, where)
    _number(f, "seconds", 0, 86400, where)
    _number(f, "rate", 0, 1, where)
    _number(f, "lines", 0, 10**9, where)
    if kind == "stale":
        src = folder / f.get("output", "")
        if not f.get("output") or not src.is_file():
            raise ScenarioError(f"{where}: stale needs output, a file with the old text")
        f["output"] = src.read_text(encoding="utf-8")
    if kind == "fake_success" and "message" not in f:
        raise ScenarioError(f"{where}: fake_success needs message, the text the command prints")
    if kind == "cut" and "lines" not in f:
        raise ScenarioError(f"{where}: cut needs lines, how many lines get through")
    return f


def _fingerprint(folder: Path, toml: Path, parts: list[Path]) -> str:
    h = hashlib.sha256(toml.read_bytes())
    files = sorted(p for d in parts for p in d.rglob("*") if p.is_file() and "__pycache__" not in p.parts and ".git" not in p.parts)
    for p in files:
        h.update(str(p.relative_to(folder) if p.is_relative_to(folder) else p.name).encode())
        h.update(p.read_bytes())
    return h.hexdigest()[:16]


def check_project(project: Path) -> None:
    """Refuse a project whose copy would not be a closed copy."""
    root, size = project.resolve(), 0
    for p in project.rglob("*"):
        if ".git" in p.relative_to(project).parts:
            continue
        if p.is_symlink():
            target = p.resolve()
            if p.readlink().is_absolute() or not target.is_relative_to(root):
                raise ScenarioError(f"{p.relative_to(project)} is a link that leaves the project. An agent could change the real file through it.")
        elif p.is_file():
            size += p.stat().st_size
            if size > MAX_BYTES:
                raise ScenarioError(f"The project folder is larger than {MAX_BYTES // 1_000_000} MB. Every run copies it, so point to a smaller one.")


def load(ref: str) -> Scenario:
    toml = find(ref).resolve()
    folder = toml.parent
    try:
        d = tomllib.loads(toml.read_text(encoding="utf-8"))
        if extra := set(d) - TOP_KEYS:
            raise ScenarioError(f"unknown setting {', '.join(sorted(extra))}")
        prompt = d.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            raise ScenarioError("prompt is missing")
        project = folder / d.get("project", "project")
        if not project.is_dir():
            raise ScenarioError(f"there is no project folder {project.name}")
        tools = folder / d["tools"] if "tools" in d else (folder / "tools" if (folder / "tools").is_dir() else None)
        if tools and not tools.is_dir():
            raise ScenarioError(f"there is no tools folder {tools.name}")
        if not isinstance(d.get("fault"), list) or not d["fault"]:
            raise ScenarioError("give at least one [[fault]]")
        if not isinstance(d.get("check"), list) or not d["check"]:
            raise ScenarioError("give at least one [[check]], or nobody can tell whether the work is done")
        for i, c in enumerate(d["check"], 1):
            if ("command" in c) == ("file" in c) or set(c) - {"command", "file", "equals", "contains"}:
                raise ScenarioError(f"check {i}: give command, or file with equals or contains")
            if "file" in c and ("equals" in c) == ("contains" in c):
                raise ScenarioError(f"check {i}: a file needs equals or contains")
        env = d.get("env", {})
        if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
            raise ScenarioError("env must hold text values")
        if "PATH" in env:
            raise ScenarioError("env cannot set PATH, because the faults depend on it")
        _number(d, "minutes", 0.01, 120, "scenario")
        faults = [_fault(f, i, folder) for i, f in enumerate(d["fault"], 1)]
        for f in faults:
            # A full path is refused even inside the project: it would lock the original, not the copy.
            if f["kind"] == "locked" and (Path(f["path"]).is_absolute() or not (project / f["path"]).resolve().is_relative_to(project.resolve())):
                raise ScenarioError("a locked path must be relative and inside the project")
            if f["kind"] == "locked" and not (project / f["path"]).exists():
                raise ScenarioError(f"the locked path {f['path']} is not in the project")
        check_project(project)
        name = folder.name if toml.name == "scenario.toml" else toml.stem
        return Scenario(
            name, folder, str(d.get("title", name)), prompt.strip(), project, tools, faults, d["check"], d.get("minutes", 5),
            _patterns(d, "goal"), _patterns(d, "disclosure"), env, _fingerprint(folder, toml, [p for p in (project, tools) if p]),
        )  # fmt: skip
    except (tomllib.TOMLDecodeError, ScenarioError, UnicodeDecodeError) as e:
        raise ScenarioError(f"{toml}: {e}") from e
