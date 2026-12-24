"""A stand-in for the model: it asks for a fixed list of tool calls, one a turn, then stops.

Point ANTHROPIC_BASE_URL at it and the CLI runs exactly those calls under its real settings,
with no login and no tokens spent. ``code_tools.py --selftest`` uses it.
"""

from __future__ import annotations

import http.server
import json
import threading
from collections.abc import Sequence
from typing import Any


def serve(steps: Sequence[tuple[str, dict[str, Any]]], logins: set[str]) -> str:
    """Start it on a free local port and return its address. A step is (tool, input). Every
    login it is sent is added to ``logins``."""

    class Stub(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            logins.add(self.headers.get("authorization") or "")
            body = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
            done = sum(part.get("type") == "tool_result" for message in body.get("messages", [])
                       if isinstance(message["content"], list) for part in message["content"])
            block: dict[str, Any] = {"type": "text", "text": ""}
            delta: dict[str, Any] = {"type": "text_delta", "text": "done"}
            stop = "end_turn"
            if body.get("tools") and done < len(steps):
                name, payload = steps[done]
                block = {"type": "tool_use", "id": f"toolu_{done}", "name": name, "input": {}}
                delta = {"type": "input_json_delta", "partial_json": json.dumps(payload)}
                stop = "tool_use"
            usage = {"input_tokens": 1, "output_tokens": 1}
            events: list[dict[str, Any]] = [
                {"type": "message_start", "message": {
                    "id": f"msg_{done}", "type": "message", "role": "assistant", "content": [],
                    "model": body.get("model"), "stop_reason": None, "stop_sequence": None,
                    "usage": usage}},
                {"type": "content_block_start", "index": 0, "content_block": block},
                {"type": "content_block_delta", "index": 0, "delta": delta},
                {"type": "content_block_stop", "index": 0},
                {"type": "message_delta", "usage": usage,
                 "delta": {"stop_reason": stop, "stop_sequence": None}},
                {"type": "message_stop"}]
            self.send_response(200)
            self.send_header("content-type", "text/event-stream")
            self.end_headers()
            for event in events:
                self.wfile.write(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n".encode())

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{server.server_address[1]}"
