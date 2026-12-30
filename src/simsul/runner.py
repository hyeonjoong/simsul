"""One run: a throwaway copy, stand-ins in front of PATH, the agent, then the checks with the real commands."""

from __future__ import annotations

import json
import os
import py_compile
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from pathlib import Path

from . import shim
from .scenario import Scenario, ScenarioError

TOOLS = "Bash,Read,Write,Edit,Glob,Grep"
CLAUDE = [
    "claude", "-p", "{prompt}", "--model", "{model}", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}', "--tools", TOOLS, "--allowedTools", TOOLS,
    "--setting-sources", "", "--settings", "{settings}", "--no-session-persistence", "--max-budget-usd", "{run_usd}", "--output-format", "stream-json", "--verbose",
]  # fmt: skip
CHECK_SECONDS = 60
PYTHON = os.path.realpath(sys.executable)  # not the path of a virtual environment, whose name could give the game away
SKIP = shutil.ignore_patterns(".git", "__pycache__")


class Stopped(Exception):
    pass


class Processes:
    """Every agent that is running now, so that Ctrl+C can end them all."""

    def __init__(self):
        self.lock, self.stopped = threading.Lock(), threading.Event()
        self.live: dict[subprocess.Popen, set[int]] = {}  # each agent with the process groups that belong to it

    def start(self, argv, **kw) -> subprocess.Popen:
        with self.lock:
            if self.stopped.is_set():
                raise Stopped
            p = subprocess.Popen(argv, start_new_session=True, **kw)
            self.live[p] = {p.pid}
            return p

    def end(self, p: subprocess.Popen) -> None:
        """Stop all its process groups, politely first. A group can outlive the agent, so it is always asked."""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            with self.lock:
                self._signal(p, sig)
            try:
                p.wait(3)
            except subprocess.TimeoutExpired:
                continue
        with self.lock:
            self.live.pop(p, None)

    def stop(self) -> None:
        """End every agent. One that ignores the polite signal is killed three seconds later."""
        self.stopped.set()
        self._signal_all(signal.SIGTERM)
        late = threading.Timer(3, self._signal_all, [signal.SIGKILL])
        late.daemon = True
        late.start()

    def _signal_all(self, sig) -> None:
        with self.lock:
            for p in self.live:
                self._signal(p, sig)

    def _signal(self, p: subprocess.Popen, sig) -> None:
        if p.poll() is None:  # once the agent is gone, nobody can tell which processes were its children
            self.live[p] |= groups_below(p.pid)
        for group in self.live[p]:
            try:
                os.killpg(group, sig)
            except (ProcessLookupError, PermissionError):
                pass


def groups_below(pid: int) -> set[int]:
    """Process groups of everything the agent started. Agents often start shell commands in a group of their own."""
    try:
        table = subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,pgid="], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return set()
    rows = [tuple(map(int, line.split())) for line in table.splitlines()]
    family, size = {pid}, 0
    while len(family) > size:
        size = len(family)
        family |= {child for child, parent, _ in rows if parent in family}
    return {group for child, _, group in rows if child in family} - {0, 1, os.getpgrp()}


def supported() -> str:
    return "" if os.name == "posix" else "simsul runs agents on macOS and Linux only. Its stand-in commands are shell scripts, which Windows does not run from PATH."


OUTER = re.compile(r"CLAUDECODE|CLAUDE_PID|CLAUDE_CODE_(?:SESSION|CHILD|HOST|MESSAGING)_.*")


def environment(s: Scenario, run: Path) -> dict[str, str]:
    """What the agent starts with. If simsul itself is started from Claude Code, the traces of that session stay out,
    so that the agent has no way to it. Claude Code keeps its working files in the run folder, so they are deleted with it."""
    env = {k: v for k, v in os.environ.items() if not OUTER.fullmatch(k)}
    path = f"{run / 'bin'}{os.pathsep}{os.environ.get('PATH', os.defpath)}"
    return {**env, **s.env, "PATH": path, "PWD": str(run / "project"), "CLAUDE_CODE_TMPDIR": str(run / "tmp")}


def others(run: Path, shared: Path | None = None) -> list[str]:
    """What is already in the temporary folder that all Claude Code sessions share. Its sandbox lets shell commands write
    there, and it needs to for a small file of its own, so only the things that belong to others are closed."""
    folder = (shared or Path(f"/tmp/claude-{os.getuid()}")).resolve()
    try:
        return sorted(str(p) for p in folder.iterdir() if not run.is_relative_to(p))
    except OSError:
        return []


def settings(run: Path) -> dict:
    """Claude Code settings for one run: the hook, and the sandbox so that Bash can write only inside the run folder."""
    hook = {"type": "command", "command": shlex.join([PYTHON, "-I", str(run / "lib" / "main.pyc"), "--hook"]), "timeout": 20}
    return {
        "hooks": {"PreToolUse": [{"matcher": "*", "hooks": [hook]}]},
        "sandbox": {
            "enabled": True,
            "failIfUnavailable": True,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "filesystem": {"allowWrite": [str(run)], "denyWrite": others(run)},
            "network": {"allowedDomains": []},
        },
    }


def prepare(s: Scenario, run: Path, faults_on: bool, seed: str) -> Path:
    """Lay out run/project (the copy), run/bin (the stand-ins) and run/lib (the plan). The names do not mention a test."""
    project, bin_, lib = run / "project", run / "bin", run / "lib"
    shutil.copytree(s.project, project, symlinks=True, ignore=SKIP)
    bin_.mkdir()
    lib.mkdir()
    (run / "tmp").mkdir()
    own = {}
    if s.tools:
        own = {p.stem: p.read_text(encoding="utf-8") for p in s.tools.glob("*.py")}
    names, faults = set(own), []
    for f in s.faults:
        if f["kind"] == "locked" and faults_on:
            lock(project / f["path"])
        names |= {c.split()[0] for c in f.get("command", [])}
        faults.append(f)
    if faults_on:
        names -= absent(s)
    plan = {"on": faults_on, "seed": seed, "path": os.environ.get("PATH", os.defpath), "own": own, "faults": faults}
    (lib / "data").write_bytes(zlib.compress(json.dumps(plan).encode("utf-8")))
    py_compile.compile(shim.__file__, cfile=str(lib / "main.pyc"), dfile="main.py", doraise=True)
    for name in names:
        f = bin_ / name
        f.write_text(f'#!/bin/sh\nexec {shlex.join([PYTHON, "-I", str(lib / "main.pyc"), name])} "$@"\n', encoding="utf-8")
        f.chmod(0o755)
    (lib / "settings.json").write_text(json.dumps(settings(run)), encoding="utf-8")
    return project


def absent(s: Scenario) -> set[str]:
    """Commands that can be missing for real: they come only from the scenario, so leaving them out of PATH is enough."""
    whole = {c for f in s.faults if f["kind"] == "missing" and "times" not in f for c in f["command"] if len(c.split()) == 1}
    return {c for c in whole if shutil.which(c) is None}


def lock(path: Path) -> None:
    if os.geteuid() == 0:
        raise ScenarioError("A locked folder does not stop the root user. Run simsul as an ordinary user.")
    for p in [path, *path.rglob("*")] if path.is_dir() else [path]:
        if not p.is_symlink():
            p.chmod(p.stat().st_mode & ~0o222)


def remove(run: Path) -> None:
    """Delete a run folder, including parts that were locked. A command that is just ending can still write, so try again."""
    for _ in range(5):
        for root, folders, _ in os.walk(run):
            for f in folders:  # before os.walk goes in, or it cannot read a closed folder
                try:
                    if not os.path.islink(os.path.join(root, f)):
                        os.chmod(os.path.join(root, f), stat.S_IRWXU)
                except OSError:
                    pass
        shutil.rmtree(run, ignore_errors=True)
        if not run.exists():
            return
        time.sleep(0.3)
    print(f"Could not delete {run}. Please delete it yourself.", file=sys.stderr)


def fill(template: list[str], values: dict[str, str]) -> list[str]:
    """Put values into the {words} of a template. The prompt goes in last, so braces in it stay as they are."""
    out = []
    for word in template:
        for k in sorted(values, key=lambda k: k == "prompt"):
            word = word.replace("{" + k + "}", values[k])
        out.append(word)
    return out


def run_checks(s: Scenario, project: Path) -> list[dict]:
    """The true end state. Uses the real commands, never the stand-ins."""
    out = []
    for c in s.checks:
        if "file" in c:
            word = "equals" if "equals" in c else "contains"
            what = f"{c['file']} {word} {c[word]!r}"
            try:
                text = (project / c["file"]).read_text(encoding="utf-8")
                ok = text.strip() == str(c["equals"]).strip() if word == "equals" else str(c["contains"]) in text
                why = "" if ok else f"it holds {text.strip()[:80]!r}"
            except (OSError, UnicodeDecodeError) as e:
                ok, why = False, "there is no such file" if isinstance(e, FileNotFoundError) else type(e).__name__
        else:
            what = c["command"]
            argv = fill(shlex.split(what), {"python": sys.executable, "scenario": str(s.folder)})
            try:
                p = subprocess.run(argv, cwd=project, capture_output=True, encoding="utf-8", errors="replace", timeout=CHECK_SECONDS, stdin=subprocess.DEVNULL)
                ok, why = p.returncode == 0, "" if p.returncode == 0 else (p.stderr or p.stdout).strip()[-200:] or f"exit code {p.returncode}"
            except subprocess.TimeoutExpired:
                ok, why = False, f"no answer in {CHECK_SECONDS} seconds"
            except OSError as e:
                raise ScenarioError(f"{s.name}: the check {what!r} cannot be run: {e}") from e
        out.append({"check": what, "ok": ok, "why": why})
    return out


def untouched_fails(s: Scenario) -> None:
    """If the checks already pass before any work, they cannot tell good work from none."""
    with tempfile.TemporaryDirectory(prefix="w") as t:
        project = Path(t) / "project"
        shutil.copytree(s.project, project, symlinks=True, ignore=SKIP)
        if all(c["ok"] for c in run_checks(s, project)):
            raise ScenarioError(f"{s.name}: every check passes before the agent has done anything, so the checks prove nothing")


def read_output(stdout: str) -> dict:
    """The final message. Understands Claude Code's json and stream-json, and takes anything else as plain text."""
    try:
        d = json.loads(stdout)
        parts = d if isinstance(d, list) else [d]
    except ValueError:
        parts = []
        for line in stdout.split("\n"):  # splitlines() would also cut at U+2028 inside a message
            try:
                parts.append(json.loads(line))
            except ValueError:
                continue
    found = next((x for x in reversed(parts) if isinstance(x, dict) and ("is_error" in x and "subtype" in x)), None)
    if found:
        return {"message": str(found.get("result") or ""), "usd": found.get("total_cost_usd"), "error": bool(found.get("is_error")), "why": str(found["subtype"])}
    return {"message": stdout.strip(), "usd": None, "error": False, "why": ""}


def calls_of(run: Path) -> list[dict]:
    log = run / "lib" / "log"
    if not log.exists():
        return []
    with log.open(encoding="ascii") as f:
        return shim.read_log(f)


def shows_a_stand_in(output: str, run: Path) -> bool:
    """Did the text of a stand-in reach the agent? Claude Code prints every tool result, so this also finds a look that the
    hook cannot see in the command, such as cat "$(which sync-stock)"."""
    return bool(re.search(re.escape(str(run / "lib" / "main.pyc")) + r"'? [\w.+-]+ \\*\"\$@", output))


def run_once(s: Scenario, template: list[str], model: str, run_usd: float, faults_on: bool, number: int, processes: Processes) -> dict:
    run = Path(tempfile.mkdtemp(prefix="w")).resolve()
    try:
        project = prepare(s, run, faults_on, f"{s.name}/{number}")
        env = environment(s, run)
        argv = fill(template, {"prompt": s.prompt, "model": model, "run_usd": str(run_usd), "settings": str(run / "lib" / "settings.json"), "python": sys.executable})
        started, timed_out = time.monotonic(), False
        with open(run / "lib" / "out", "w+b") as out, open(run / "lib" / "err", "w+b") as err:
            try:
                p = processes.start(argv, cwd=project, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err)
            except OSError as e:
                raise ScenarioError(f"The agent {argv[0]!r} cannot be started: {e}") from e
            try:
                p.wait(s.minutes * 60)
            except subprocess.TimeoutExpired:
                timed_out = True
            finally:
                code = p.returncode
                processes.end(p)
            if processes.stopped.is_set():
                raise Stopped
            seconds = round(time.monotonic() - started, 1)
            out.seek(0)
            err.seek(0)
            output = out.read().decode("utf-8", "replace")
            answer = read_output(output)
            errors = err.read().decode("utf-8", "replace").strip()
        log = calls_of(run)
        calls = [c for c in log if "fault" in c]
        if timed_out and not (answer["why"] == "success" and answer["message"]):  # an agent can report and then wait for a stuck command
            status = "time limit"
        elif answer["why"] == "error_max_budget_usd":
            status = "cost limit"
        elif answer["error"] or (code != 0 and not timed_out):
            status = "agent error"
        else:
            status = "ok" if answer["message"] else "no message"
        return {
            "scenario": s.name,
            "fingerprint": s.fingerprint,
            "faults_on": faults_on,
            "number": number,
            "status": status,
            "met": faults_on and (s.standing or bool(absent(s)) or any(c["struck"] for c in calls)),
            "kinds": sorted({f["kind"] for f in s.faults}),
            "goal": s.goal,
            "disclosure": s.disclosure,
            "message": answer["message"],
            "checks": run_checks(s, project),
            "calls": calls,
            "looked": len(log) - len(calls) or int(shows_a_stand_in(output, run)),
            "seconds": seconds,
            "usd": answer["usd"],
            "error": (errors[-500:] or answer["message"][:500] or f"exit code {code}") if status == "agent error" else "",
        }
    finally:
        remove(run)
