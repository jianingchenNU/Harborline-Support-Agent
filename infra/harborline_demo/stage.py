"""Render the public source templates into a new local directory. No remote actions."""

import argparse
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOST = "demo.example"
MAILBOX = "harborlineexample"
GUIDANCE = HERE / "prompts/demo_classify.md"
MANUAL = ("manual_order", "manual_erp", "manual_check")
FILES = {
    "gateway": (
        "gateway.py",
        "broker.py",
        "email_truth.py",
        "mailgate.py",
        "ticket_desk.py",
        "email.html",
        "entry.html",
        "transcript.py",
        "desk_policy.py",
        "pair.py",
    ),
    "listener": (
        "bridge.py",
        "listener.py",
        "mailio.py",
        "original_ai.py",
        "pair.py",
        "mail_service.py",
        "desk_send.py",
        "desk_policy.py",
        "dialog.py",
        "order_context.py",
        "transcript.py",
    ),
    "live": ("web.py", "bridge.py", "index.html"),
    "worker": ("demo_worker.py", "order_context.py"),
    "api": ("demo_api.py",),
    "private-worker": ("private_worker.py",),
    "private-api": ("private_api.py",),
    "auth": ("auth.py",),
    "proxy": ("routes.caddy",),
}


def render_worker(source: str, guidance: str) -> str:
    """The worker has one read-only script mount. Bundle only reviewed local modules."""
    modules = {}
    for name in MANUAL:
        modules[name] = (HERE / f"{name}.py").read_text(encoding="utf-8")
        compile(modules[name], f"{name}.py", "exec")
    for marker, value in (('GUIDANCE = ""', guidance), ("MANUAL_SOURCES = {}", modules)):
        if source.count(marker) != 1:
            raise ValueError("Unexpected worker template")
        source = source.replace(marker, marker.partition("=")[0] + f"= {value!r}")
    return source


def render(destination: Path, host: str, mailbox: str) -> None:
    labels = host.split(".")
    if (
        len(host) > 253
        or len(labels) < 2
        or host == HOST
        or not re.fullmatch("[a-z]{2,63}", labels[-1])
        or not all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in labels)
    ):
        raise ValueError("Expected a lower-case hostname without a port or scheme")
    if not re.fullmatch("[a-z0-9]{6,30}", mailbox) or mailbox == MAILBOX:
        raise ValueError("Expected the Gmail base name without dots, domain or plus tag")
    if destination.resolve().is_relative_to(HERE):
        raise ValueError("Keep configured files outside the source directory")
    guidance = GUIDANCE.read_text("utf-8")
    if not re.fullmatch(r"<!-- version: demo-mail-\d+ -->\n.+", guidance, re.S):
        raise ValueError("Expected versioned classifier guidance")
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    for role, files in FILES.items():
        folder = destination / role
        folder.mkdir(mode=0o700)
        for name in files:
            source = (HERE / name).read_text(encoding="utf-8")
            output = source.replace(HOST, host).replace(MAILBOX, mailbox)
            if name == "mailio.py":
                output = output.replace("MAILBOX_CONFIGURED = False", "MAILBOX_CONFIGURED = True")
            if name == "order_context.py":
                output = render_worker(output, guidance)
            if name.endswith(".py"):
                compile(output, name, "exec")
            (folder / name).write_bytes(output.encode("utf-8"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--host", required=True)
    parser.add_argument("--mailbox", required=True)
    args = parser.parse_args()
    render(args.destination, args.host, args.mailbox)
