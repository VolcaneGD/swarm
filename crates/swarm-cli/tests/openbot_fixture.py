"""Local HTTP contract fixture used by the native Swarm reaction test."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
from urllib.parse import urlsplit
from uuid import uuid4


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        body = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.headers.get("X-API-Key") != "fixture-only":
            return self.send_error(403)
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path.endswith("/conversations"):
            bot, = data["botIds"]
            convo = str(uuid4())
            self.server.bots[convo] = bot
            self.reply({"conversation": {"id": convo, "botIds": [bot]}})
        else:
            convo = self.path.split("/")[-2]
            assert self.server.bots[convo] == data["botId"]
            self.reply({"id": data["id"], "queued": True})

    def do_GET(self):
        convo = urlsplit(self.path).path.split("/")[-2]
        bot = self.server.bots[convo]
        self.reply({"messages": [{"role": "bot", "botId": bot, "status": "completed",
                                  "text": f"Reply from {bot}"}], "nextCursor": None})


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.bots = {}
        target = Path(sys.argv[1])
        tmp = target.with_suffix(".tmp")
        tmp.write_text(str(server.server_port), encoding="ascii")
        tmp.replace(target)
        server.serve_forever()
