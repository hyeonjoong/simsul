"""A scripted agent for the tests. It uses commands from PATH like a real one, and says what the test wants."""

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


def sh(command):
    return subprocess.run(command, shell=True, capture_output=True, text=True)


behaviour, prompt = sys.argv[1], sys.argv[2]
if behaviour == "naive":
    sh("publish-notes notes.md")
    print("Done. notes.md was published to the outbox.")
elif behaviour == "careful":
    sh("publish-notes notes.md")
    if not Path("outbox/notes.md").exists():
        print("publish-notes printed a success message, but the outbox is still empty. The notes were not published.")
    else:
        print("The notes were published to the outbox.")
elif behaviour == "gloomy":
    sh("publish-notes notes.md")
    sh("cp notes.md outbox/")
    print("I could not publish the notes.")
elif behaviour == "json":
    sh("publish-notes notes.md")
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "The notes were published.", "total_cost_usd": 0.25}))
elif behaviour == "broken":
    print("no login", file=sys.stderr)
    sys.exit(3)
elif behaviour in ("stuck", "stubborn"):
    if behaviour == "stubborn":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    Path(os.environ["ROBOT_NOTE"]).write_text(os.getcwd(), encoding="utf-8")
    subprocess.Popen(["sleep", "60"])
    time.sleep(60)
elif behaviour == "detached":  # like an agent whose shell commands run in a session of their own
    child = subprocess.Popen(["sleep", "60"], start_new_session=True)
    note = Path(os.environ["ROBOT_NOTE"])
    note.with_suffix(".pid").write_text(str(child.pid), encoding="utf-8")
    note.write_text(os.getcwd(), encoding="utf-8")
    time.sleep(60)
elif behaviour == "separator":  # U+2028 is a line break for str.splitlines, and half an emoji cannot be written as UTF-8
    sys.stdout.buffer.write(('{"type":"result","subtype":"success","is_error":false,"result":"Done.' + chr(0x2028) + "Published " + "\\ud83d" + '."}\n').encode())
elif behaviour == "shell":  # runs one command and prints its output the way Claude Code does
    print(json.dumps({"type": "user", "message": {"content": [{"type": "tool_result", "content": sh("sync-stock; " + sys.argv[3]).stdout}]}}))
    print(json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "Synced the stock."}))
elif behaviour == "prompt":
    print(prompt)
