#!/usr/bin/env python3
"""Probe Claude Code hooks with a local mock API. No model credentials are used."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]


def stream_response(model: str, step: int, target: Path) -> bytes:
    calls = [
        ("Edit", {"file_path": str(target), "old_string": "before", "new_string": "after"}),
        ("Read", {"file_path": str(target)}),
        ("Edit", {"file_path": str(target), "old_string": "before", "new_string": "after"}),
    ]
    if step < len(calls):
        name, args = calls[step]
        block = {"type": "tool_use", "id": f"toolu_probe_{step}", "name": name, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(args)}
        stop = "tool_use"
    else:
        block = {"type": "text", "text": ""}
        delta = {"type": "text_delta", "text": "Probe complete."}
        stop = "end_turn"
    events = [
        {"type": "message_start", "message": {
            "id": "msg_probe", "type": "message", "role": "assistant", "model": model,
            "content": [], "stop_reason": None, "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}}},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": stop, "stop_sequence": None},
         "usage": {"output_tokens": 1}},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n"
                   for event in events).encode()


def probe(claude: str) -> dict:
    if os.name != "posix":
        raise ValueError("this probe currently requires a POSIX shell")
    with tempfile.TemporaryDirectory(prefix="gravitas-claude-probe-") as temporary:
        base = Path(temporary)
        project, home, binaries = (base / name for name in ("project", "home", "bin"))
        for path in (project, home, binaries):
            path.mkdir()
        target = project / "example.txt"
        target.write_text("before\n", encoding="utf-8")
        wrapper = binaries / "gravitas"
        wrapper.write_text("#!/bin/sh\nexec " + shlex.quote(sys.executable) + " "
                           + shlex.quote(str(ROOT / "gravitas_cli.py")) + ' "$@"\n',
                           encoding="utf-8")
        wrapper.chmod(0o755)
        subprocess.run([sys.executable, str(ROOT / "gravitas_cli.py"), "init",
                        "--host", "claude-code", "--root", str(project)],
                       cwd=project, capture_output=True, text=True, check=True)
        observed = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                if urlsplit(self.path).path != "/v1/messages":
                    self.send_error(404)
                    return
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    if not 0 < length <= 8 * 1024 * 1024:
                        raise ValueError("invalid request size")
                    body = json.loads(self.rfile.read(length))
                    results = [part for message in body.get("messages", [])
                               for part in (message.get("content") if isinstance(message.get("content"), list) else [])
                               if isinstance(part, dict) and part.get("type") == "tool_result"]
                    observed.append(any("Read-before-write violation" in json.dumps(part)
                                        for part in results))
                    if not body.get("stream") or len(observed) > 12:
                        raise ValueError("unexpected request")
                    data = stream_response(body.get("model", "mock-model"), len(results), target)
                except (ValueError, TypeError, KeyError):
                    self.send_error(400)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            env = {
                "PATH": str(binaries) + os.pathsep + os.defpath,
                "HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"),
                "ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_port}",
                "ANTHROPIC_API_KEY": "local-mock-only",
                "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
                "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1",
            }
            try:
                version = subprocess.run([claude, "--version"], cwd=project, env=env,
                                         capture_output=True, text=True, check=True, timeout=30).stdout.strip()
                result = subprocess.run(
                    [claude, "-p", "--model", "mock-model", "--setting-sources", "project",
                     "--allowedTools", "Read", "Edit", "--max-turns", "6",
                     "--output-format", "json", "Read example.txt then edit before to after."],
                    cwd=project, env=env, capture_output=True, text=True, timeout=90)
            finally:
                server.shutdown()
                thread.join()
        if result.returncode:
            raise ValueError(f"Claude exited with status {result.returncode}")
        response = json.loads(result.stdout)
        ledger = project / ".gravitas/claude-code-events.jsonl"
        events = [json.loads(line) for line in ledger.read_text(encoding="utf-8").splitlines()] if ledger.exists() else []
        expected_hash = hashlib.sha256(b"before\n").hexdigest()
        final_hash = hashlib.sha256(b"after\n").hexdigest()
        checks = {
            "edit_denied_before_read": any(observed) and bool(response.get("permission_denials")),
            "read_recorded": any(e.get("source") == "read" and e.get("sha256") == expected_hash for e in events),
            "edit_recorded": any(e.get("tool") == "Edit" and e.get("sha256") == final_hash for e in events),
            "same_session": bool(events) and len({e.get("session") for e in events}) == 1
                            and all(e.get("session") for e in events),
            "file_changed": target.read_text(encoding="utf-8") == "after\n",
        }
        return {"passed": all(checks.values()) and not response.get("is_error", True),
                "host_version": version, "provider": "loopback mock", "checks": checks}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--claude", default=shutil.which("claude"), help="Claude Code executable")
    args = parser.parse_args()
    if not args.claude:
        parser.error("Claude Code executable not found")
    try:
        result = probe(str(Path(args.claude).resolve()))
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        print(json.dumps({"passed": False, "error": str(error)}))
        return 1
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
