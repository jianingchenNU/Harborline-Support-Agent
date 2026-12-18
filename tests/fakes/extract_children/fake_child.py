"""Fake extraction child for tests of `agent.normalize.attachments.extract_text_bounded`.

Started as `python fake_child.py <marker_dir> <mode> <kind>` (the tests set `CHILD_ARGV` to
`(sys.executable, this_file, marker_dir, mode)`; the parent appends the kind). Every run
leaves a file `<marker_dir>/<pid>` holding "<start> <end>" wall-clock times (end is added when
the child finishes on its own), so the tests can find and check the process afterwards.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

marker_dir, mode, kind = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
marker = marker_dir / str(os.getpid())
marker.write_text(f"{time.time()} ")
data = sys.stdin.buffer.read()


def finish() -> None:
    marker.write_text(f"{marker.read_text().strip()} {time.time()}")


def forever() -> None:
    while True:
        time.sleep(60)


if mode == "echo":
    print(json.dumps({"text": f"ok:{kind}:" + data.decode("latin-1")}))
elif mode == "echo_raw":
    print(json.dumps({"text": data.decode("latin-1")}))
elif mode == "echo_or_stuck":
    if data.startswith(b"STUCK"):
        forever()
    print(json.dumps({"text": "ok:" + data.decode("latin-1")}))
elif mode == "slow_echo":
    time.sleep(0.4)
    print(json.dumps({"text": "ok"}))
    finish()
elif mode == "sleep_forever":
    forever()
elif mode == "ignore_sigterm":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    forever()
elif mode == "grandchild":
    grand = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    (marker_dir / f"grandchild-{grand.pid}").write_text("")
    forever()
elif mode == "big_output":
    sys.stdout.write("x" * (5 * 1024 * 1024))
    sys.stdout.flush()
    forever()  # killed as soon as the cap is passed
elif mode == "exit_nonzero":
    print(json.dumps({"text": "should not be used"}))
    sys.exit(3)
elif mode == "invalid_json":
    print("this is {not json")
elif mode == "no_text_key":
    print(json.dumps({"other": "x"}))
elif mode == "text_not_string":
    print(json.dumps({"text": 5}))
elif mode == "env_dump":
    print(json.dumps({"text": json.dumps(dict(os.environ))}))
elif mode == "huge_text":
    print(json.dumps({"text": "a" * 150_000 + "\x00" + "b" * 150_000}))
else:
    sys.exit(2)
