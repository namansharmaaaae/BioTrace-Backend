"""FAKE tree-identification API for demos and frontend work. Identifies nothing.

It returns the same fixed answer for every photo, in the format Member 3's real
API must use, so the "live" path can be shown before that API exists.

    py scripts/fake_ai_server.py                      normal answer
    py scripts/fake_ai_server.py --fail               always HTTP 500
    py scripts/fake_ai_server.py --delay 5            slow API

Then set AI_API_URL=http://127.0.0.1:9000/identify in .env and restart the backend.
"""
import argparse
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def make_server(port: int, species: str, scientific: str | None, confidence: float,
                delay: float = 0, fail: bool = False) -> ThreadingHTTPServer:
    answer = {"species_name": species, "scientific_name": scientific,
              "confidence": confidence, "note": "FAKE AI server: fixed answer, not identification"}

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            time.sleep(delay)
            body = json.dumps({"error": "simulated failure"} if fail else answer).encode()
            self.send_response(500 if fail else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)  # this computer only


def main() -> None:
    parser = argparse.ArgumentParser(description="FAKE AI server for demos")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--species", default="Neem (FAKE AI)")
    parser.add_argument("--scientific", default=None)
    parser.add_argument("--confidence", type=float, default=0.5)
    parser.add_argument("--delay", type=float, default=0, help="seconds before answering")
    parser.add_argument("--fail", action="store_true", help="always answer HTTP 500")
    args = parser.parse_args()
    server = make_server(args.port, args.species, args.scientific, args.confidence,
                         args.delay, args.fail)
    print(f"FAKE AI server on http://127.0.0.1:{args.port}/identify (Ctrl+C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
