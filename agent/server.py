"""
Challenge 04 — DDS Early Intervention Triage & Google ADK Server.

Endpoints:
  GET  /api/bootstrap  -> Initial turn, ADK agent status, starter prompts, BigQuery SQL bundle
  POST /api/chat       -> Multi-turn ADK agent conversation (`{message, session_state, history}`)
  POST /api/adk-key    -> Configure runtime GEMINI_API_KEY / GOOGLE_API_KEY for live ADK LLM calls
  POST /api/reset      -> Resets working session state back to Track 1 baseline
"""

import argparse
import json
import mimetypes
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse

from adk_bridge import get_adk_status, process_adk_turn, set_runtime_api_key
from agent_engine import default_session_state, get_initial_bootstrap

BASE_DIR = Path(__file__).parent
STATIC_DIR = BASE_DIR / "static"
BQ_DIR = BASE_DIR / "bigquery"
ADK_DIR = BASE_DIR / "dds_triage_agent"


def load_code_and_sql_bundle() -> dict:
    bundle = {}
    if ADK_DIR.is_dir():
        for py_file in ("agent.py", "tools.py"):
            p = ADK_DIR / py_file
            if p.is_file():
                bundle[f"dds_triage_agent/{py_file}"] = p.read_text(encoding="utf-8")
    if BQ_DIR.is_dir():
        for sql_file in sorted(BQ_DIR.glob("*.sql")):
            bundle[f"bigquery/{sql_file.name}"] = sql_file.read_text(encoding="utf-8")
    return bundle


class TriageStudioHandler(BaseHTTPRequestHandler):
    def _send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def do_GET(self) -> None:
        path = urlparse(self.path).path

        if path in ("/api/bootstrap", "/api/overview"):
            data = get_initial_bootstrap()
            data["adk_status"] = get_adk_status()
            data["bigquery_sql"] = load_code_and_sql_bundle()
            self._send_json(data)
            return

        rel = "index.html" if path in ("/", "") else path.lstrip("/")
        file_path = (STATIC_DIR / rel).resolve()
        if not str(file_path).startswith(str(STATIC_DIR.resolve())) or not file_path.is_file():
            self._send_json({"error": "Not found"}, status=404)
            return

        mime, _ = mimetypes.guess_type(str(file_path))
        content = file_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self) -> None:
        path = urlparse(self.path).path
        try:
            body = self._read_json_body()
        except json.JSONDecodeError:
            self._send_json({"error": "Invalid JSON"}, status=400)
            return

        if path == "/api/chat":
            message = (body.get("message") or "").strip()
            if not message:
                self._send_json({"error": "message is required"}, status=400)
                return
            session_state = body.get("session_state")
            history = body.get("history") or []
            result = process_adk_turn(message, session_state=session_state, history=history)
            self._send_json(result)
            return

        if path == "/api/adk-key":
            status = set_runtime_api_key(body.get("api_key"))
            self._send_json({"status": "ok", "adk_status": status})
            return

        if path == "/api/reset":
            boot = get_initial_bootstrap()
            turn = process_adk_turn(boot["initial_prompt"], session_state=default_session_state())
            self._send_json(turn)
            return

        self._send_json({"error": "Not found"}, status=404)

    def log_message(self, fmt: str, *args) -> None:
        return


def create_server(host: str = "127.0.0.1", port: int = 8765) -> HTTPServer:
    return HTTPServer((host, port), TriageStudioHandler)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Challenge 04 DDS EI Triage + Google ADK Studio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()

    httpd = create_server(args.host, args.port)
    print(f"DDS Early Intervention ADK Triage Studio running at http://{args.host}:{args.port}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        httpd.server_close()
