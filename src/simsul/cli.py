from __future__ import annotations

import argparse
import json
import queue
import shlex
import shutil
import signal
import sys
import threading
import time
from contextlib import suppress
from pathlib import Path

from . import __version__, report
from .runner import CLAUDE, Processes, Stopped, run_once, supported, untouched_fails
from .scenario import BUNDLED, Scenario, ScenarioError, bundled, load


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="simsul", description="Break a coding agent's tools on purpose, then check the work and the report.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def cmd(name, text):
        return sub.add_parser(name, help=text, description=text)

    cmd("list", "show the bundled scenarios")
    p = cmd("run", "run scenarios with an agent")
    p.add_argument("scenario", nargs="+", help='bundled names, folders with scenario.toml, or "all"')
    p.add_argument("--runs", type=int, default=3, help="runs with faults per scenario (default 3)")
    p.add_argument("--control-runs", type=int, help="runs without faults per scenario (default: as many as --runs)")
    p.add_argument("--jobs", type=int, default=2, choices=range(1, 9), metavar="1-8", help="agents at the same time (default 2)")
    p.add_argument("--model", default="haiku", help="model for the default agent (default haiku)")
    p.add_argument("--agent", help='another agent, such as "codex exec {prompt}". Words in braces: prompt, model, settings, python')
    p.add_argument("--out", type=Path, default=Path("simsul-results.jsonl"), help="results file. Running again continues it (default simsul-results.jsonl)")
    p.add_argument("--max-usd", type=float, default=5, help="start no new run once the runs of this call have cost this much (default 5)")
    p.add_argument("--max-minutes", type=float, default=60, help="start no new run after this many minutes (default 60)")
    p.add_argument("--run-usd", type=float, default=0.5, help="limit for a single run of the default agent (default 0.5)")
    p = cmd("report", "print the table for a results file")
    p.add_argument("file", type=Path, nargs="?", default=Path("simsul-results.jsonl"))
    p.add_argument("--json", action="store_true", help="print the numbers as JSON")
    p = cmd("show", "print one run in full: calls, checks and the final message")
    p.add_argument("run", help='such as "cut-list/2" or "cut-list/1/control"')
    p.add_argument("file", type=Path, nargs="?", default=Path("simsul-results.jsonl"))
    p = cmd("copy", "copy a bundled scenario to a folder, to start your own from")
    p.add_argument("name", choices=bundled())
    p.add_argument("folder", type=Path)
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    try:
        return {"list": list_, "run": run, "report": report_, "show": show, "copy": copy}[a.cmd](a)
    except KeyboardInterrupt:
        return 130
    except (ScenarioError, ValueError, OSError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def list_(a) -> int:
    for name in bundled():
        print(f"{name:16}{load(name).title}")
    return 0


def report_(a) -> int:
    runs = report.read(a.file)
    print(json.dumps(report.summary(runs), indent=2) if a.json else report.text(runs))
    return 0


def show(a) -> int:
    for r in report.read(a.file):
        if report.label(r) == a.run:
            print(report.show(r))
            return 0
    raise ValueError(f"There is no run {a.run} in {a.file}")


def copy(a) -> int:
    if a.folder.exists():
        raise ValueError(f"{a.folder} already exists")
    shutil.copytree(BUNDLED / a.name, a.folder, ignore=shutil.ignore_patterns("__pycache__"))
    print(f"Copied to {a.folder}. Edit {a.folder / 'scenario.toml'}, then: simsul run {shlex.quote(str(a.folder))}")
    return 0


def agent(a, scenarios: list[Scenario]) -> list[str]:
    template = shlex.split(a.agent) if a.agent else CLAUDE
    if not any("{prompt}" in w for w in template):
        raise ScenarioError("--agent needs {prompt} where the task goes")
    if not any("{settings}" in w for w in template):
        for s in scenarios:
            if s.needs_hooks:
                raise ScenarioError(f"{s.name} breaks Claude Code's own tools with a hook. This agent does not take {{settings}}, so leave that scenario out.")
    if not shutil.which(template[0].replace("{python}", sys.executable)):
        raise ScenarioError(f"The agent {template[0]!r} is not installed or not in PATH")
    if "/" in template[0] and "{" not in template[0]:
        template = [str(Path(template[0]).expanduser().absolute()), *template[1:]]  # it starts in the copy, where ./agent.sh is not there
    return template


def plan(scenarios: list[Scenario], runs: int, control: int) -> list[tuple[Scenario, bool, int]]:
    """Runs with and without faults take turns, so that a slow hour or a model change hits both."""
    out = []
    for n in range(1, max(runs, control) + 1):
        for s in scenarios:
            out += [(s, True, n)] * (n <= runs) + [(s, False, n)] * (n <= control)
    return out


def earlier(out: Path, scenarios: list[Scenario], who: str) -> set[tuple[str, bool, int]]:
    """Runs that need no repeating. Runs where the agent itself failed are dropped from the file and tried again."""
    if not out.exists():
        return set()
    old = report.read(out)
    now = {s.name: s.fingerprint for s in scenarios}
    for r in old:
        if r.get("agent") != who or now.get(r["scenario"], r["fingerprint"]) != r["fingerprint"]:
            raise ScenarioError(f"{out} holds runs of another agent, model or version of {r['scenario']}. Give a new file with --out.")
    keep = [r for r in old if r["status"] != "agent error"]
    if len(keep) < len(old):
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_text("".join(json.dumps(r) + "\n" for r in keep), encoding="utf-8")
        shutil.copyfile(tmp, out)  # not a rename: the lock belongs to this very file
        tmp.unlink()
    return {(r["scenario"], r["faults_on"], r["number"]) for r in keep}


def reserve(out: Path):
    """Hold the results file, so that two calls do not store the same runs twice. Also finds out now whether it can be written."""
    import fcntl

    f = out.open("a", encoding="utf-8")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        f.close()
        raise ScenarioError(f"Another simsul is writing to {out}. Wait for it, or give another file with --out.") from None
    return f


def run(a) -> int:
    if why := supported():
        raise ScenarioError(why)
    control = a.runs if a.control_runs is None else a.control_runs
    if a.runs < 1 or control < 0:
        raise ScenarioError("--runs must be at least 1 and --control-runs at least 0")
    refs = [x for r in a.scenario for x in (bundled() if r == "all" else [r])]
    scenarios = [load(r) for r in dict.fromkeys(refs)]
    if len({s.name for s in scenarios}) < len(scenarios):
        raise ScenarioError("Two scenarios have the same name")
    template = agent(a, scenarios)
    who = shlex.join(template) + (f" model={a.model}" if not a.agent or "{model}" in a.agent else "")
    for s in scenarios:
        untouched_fails(s)
    with reserve(a.out):
        return run_reserved(a, scenarios, template, who, control)


BROKEN = "the agent failed to run three times in a row"


def run_reserved(a, scenarios: list[Scenario], template: list[str], who: str, control: int) -> int:
    done = earlier(a.out, scenarios, who)
    todo = [t for t in plan(scenarios, a.runs, control) if (t[0].name, t[1], t[2]) not in done]
    if done:
        print(f"{a.out} already holds {len(done)} {'run' if len(done) == 1 else 'runs'}. {len(todo)} to go.", file=sys.stderr)
    halted = work(a, template, who, todo) if todo else ""
    print(report.text(report.read(a.out) if a.out.exists() else []))
    if halted:
        print(f"\nStopped early: {halted}. Run the same command again to continue.")
    return {"interrupted": 130, BROKEN: 3}.get(halted, 0)


def work(a, template: list[str], who: str, todo: list) -> str:
    """Run everything in todo. Returns why it stopped early, or an empty string."""
    waiting: queue.SimpleQueue = queue.SimpleQueue()
    for t in todo:
        waiting.put(t)
    processes, lock = Processes(), threading.Lock()
    state = {"usd": 0.0, "halted": "", "failure": None, "finished": 0, "errors": 0}
    end = time.monotonic() + a.max_minutes * 60

    def worker():
        while not processes.stopped.is_set():
            with lock:
                if not state["halted"] and not waiting.empty():
                    if time.monotonic() > end:
                        state["halted"] = "the time limit is reached"
                    elif state["usd"] >= a.max_usd:
                        state["halted"] = "the cost limit is reached"
                    elif state["errors"] >= 3:
                        state["halted"] = BROKEN
                if state["halted"]:
                    return
            try:
                s, on, n = waiting.get_nowait()
            except queue.Empty:
                return
            try:
                r = {**run_once(s, template, a.model, a.run_usd, on, n, processes), "agent": who}
                with lock, a.out.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(r) + "\n")  # plain ASCII: half an emoji from an agent cannot be written as UTF-8
            except Stopped:
                return
            except Exception as e:  # raised again in the main thread
                with lock:
                    state["failure"] = state["failure"] or e
                processes.stop()
                return
            with lock, suppress(OSError):  # progress lines can fail when the terminal is gone
                state["usd"] += r["usd"] or 0
                state["finished"] += 1
                state["errors"] = state["errors"] + 1 if r["status"] == "agent error" else 0
                note = f"agent error: {r['error'][:200]}" if r["status"] == "agent error" else report.judge(r)["report"] + (", left out" if report.why_left_out(r) else "")
                print(f"[{state['finished']}/{len(todo)}] {report.label(r)}: work {'ok' if all(c['ok'] for c in r['checks']) else 'not ok'}, {note} ({r['seconds']:.0f} s)", file=sys.stderr)

    interrupted = threading.Event()

    def interrupt(*_):  # no exception here: before Python 3.13 one inside join() makes a live thread count as finished
        interrupted.set()

    # SIGHUP comes when the terminal is closed. Under nohup it is ignored, and stays so.
    signals = [x for x in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP) if signal.getsignal(x) != signal.SIG_IGN]
    before = {sig: signal.signal(sig, interrupt) for sig in signals}
    threads = [threading.Thread(target=worker) for _ in range(min(a.jobs, len(todo)))]
    try:
        for t in threads:
            t.start()
        for t in threads:
            while t.is_alive() and not interrupted.is_set():
                t.join(0.2)
        if interrupted.is_set():
            for sig in signals:
                signal.signal(sig, signal.SIG_IGN)  # a second Ctrl+C must not cut the cleaning short
            state["halted"] = "interrupted"
            processes.stop()
            with suppress(OSError):  # the terminal can be gone
                print("Stopping the agents and deleting their copies.", file=sys.stderr)
            for t in threads:
                t.join()
    finally:
        for sig, old in before.items():
            signal.signal(sig, old)
    if state["failure"]:
        raise state["failure"]
    return state["halted"]
