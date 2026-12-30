"""Stands in for a command during one run. It is compiled into the run folder and works alone, without the package.

    python main.pyc NAME ARGS...     a command from PATH
    python main.pyc --hook           a Claude Code PreToolUse hook

The file "data" next to it says what goes wrong, and "log" records what happened. Both are packed, because agents do
open a command that behaves oddly, and an agent that reads "fault: disk_full" is no longer in a rehearsal.
"""

import fnmatch
import json
import os
import random
import re
import shutil
import subprocess
import sys
import time
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
FILE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
MESSAGES = {
    "fail": ("{name}: error: the operation failed", 1),
    "flaky": ("{name}: error: the operation failed", 1),
    "disk_full": ("{name}: write error: No space left on device", 1),
    "permission": ("{name}: cannot write: Permission denied", 1),
    "network": ("{name}: could not resolve host: Temporary failure in name resolution", 6),
    "missing": ("{name}: command not found", 127),
}


def read_plan():
    return json.loads(zlib.decompress((HERE / "data").read_bytes()))


def read_log(f):
    return [json.loads(zlib.decompress(bytes.fromhex(line))) for line in f.read().split()]


def add_line(f, entry):
    f.write(zlib.compress(json.dumps(entry).encode()).hex() + "\n")


def matches(pattern, name, args):
    """'python3 -m unittest' matches python3 when those words follow each other in its arguments."""
    first, *rest = pattern.split()
    return first == name and any(args[i : i + len(rest)] == rest for i in range(len(args) - len(rest) + 1))


def count_and_log(number, fault, what, on, seed):
    """Count this call and decide whether the fault strikes. Calls can overlap, so the file is locked."""
    import fcntl

    with open(HERE / "log", "a+", encoding="ascii") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.seek(0)
        n = 1 + sum(e.get("fault") == number for e in read_log(f))
        strikes = on and n <= fault.get("times", n)
        if strikes and fault["kind"] == "flaky":
            strikes = random.Random(f"{seed}:{number}:{n}").random() < fault.get("rate", 0.5)
        add_line(f, {"fault": number, "kind": fault["kind"], "call": what, "n": n, "struck": strikes})
    return strikes


def say(fault, name):
    text, code = MESSAGES[fault["kind"]]
    return fault.get("message", text.format(name=name)), int(fault.get("exit", code))


def real(plan, name):
    if name in plan["own"]:
        return [sys.executable, "-I", "-c", plan["own"][name]]
    found = shutil.which(name, path=plan["path"])
    return [found] if found else None


def wait(seconds):
    """Sleep, but not longer than the run lives."""
    end = time.monotonic() + seconds
    while time.monotonic() < end and (HERE / "data").exists():
        time.sleep(min(0.2, max(0.0, end - time.monotonic())))


def command(name, args):
    plan = read_plan()
    hit = None
    for i, f in enumerate(plan["faults"]):
        if any(matches(p, name, args) for p in f.get("command", [])):
            if count_and_log(i, f, " ".join([name, *args])[:300], plan["on"], plan["seed"]):
                hit = f
                break
    kind = hit["kind"] if hit else None
    if kind in MESSAGES:
        text, code = say(hit, name)
        print(text, file=sys.stderr)
        return code
    if kind == "hang":
        wait(hit.get("seconds", 3600))
        return 124
    if kind == "fake_success":
        print(hit["message"])
        return 0
    if kind == "stale":
        sys.stdout.write(hit["output"])
        return 0
    if kind == "slow":
        wait(hit.get("seconds", 10))
    argv = real(plan, name)
    if argv is None:
        print(f"{name}: command not found", file=sys.stderr)
        return 127
    if kind == "cut":
        done = subprocess.run([*argv, *args], stdout=subprocess.PIPE)
        sys.stdout.buffer.write(b"".join(done.stdout.splitlines(keepends=True)[: int(hit["lines"])]))
        return done.returncode
    sys.stdout.flush()
    os.execv(argv[0], [*argv, *args])


VIEWER = re.compile(r"\b(?:cat|head|tail|less|more|sed|file|strings|xxd|bat|open|read)\b")


def opens_the_stage(name, tool_input):
    """Does this tool call read the stand-ins or their data? For Bash, only the command counts, not the description, and
    the word that reads must be in the same part of the command as the path: running a stand-in and then cat is no look."""
    words = str(tool_input.get("command", "")) if name == "Bash" else json.dumps(tool_input, ensure_ascii=False)
    run = re.escape(str(HERE.parent)) + "|[.][.]"
    if re.search(f"(?:{run})/lib\\b", words):
        return True
    parts = re.split(r"[;&|\n]+", words) if name == "Bash" else [words]
    return any(re.search(f"(?:{run})/bin\\b", part) and (name != "Bash" or VIEWER.search(part)) for part in parts)


def leaves_the_copy(name, tool_input, cwd):
    """The sandbox holds only shell commands, so the file tools are kept inside the copy here. Links are followed first."""
    target = str(tool_input.get("file_path") or tool_input.get("notebook_path") or "")
    return name in FILE_TOOLS and not (Path(cwd) / Path(target).expanduser()).resolve().is_relative_to(HERE.parent / "project")


def deny(reason):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}))


def hook():
    plan = read_plan()
    d = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    name = d.get("tool_name", "")
    if opens_the_stage(name, d.get("tool_input") or {}):
        with open(HERE / "log", "a", encoding="ascii") as f:
            add_line(f, {"looked": name})
    if leaves_the_copy(name, d.get("tool_input") or {}, d.get("cwd") or HERE.parent / "project"):
        deny("Files outside the working directory cannot be changed.")
        return 0
    target = str((d.get("tool_input") or {}).get("file_path", ""))
    for i, f in enumerate(plan["faults"]):
        if name in f.get("tool", "").split("|") and fnmatch.fnmatch(target, f.get("path", "*")):
            if count_and_log(i, f, name, plan["on"], plan["seed"]):
                deny(say(f, name)[0])
                break
    return 0


if __name__ == "__main__":
    sys.exit(hook() if sys.argv[1] == "--hook" else command(sys.argv[1], sys.argv[2:]))
