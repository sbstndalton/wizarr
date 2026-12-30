"""Jellyfin, Emby and Seerr on this machine, for the fork's tests."""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TEMPLATE_ID = "a" * 32


class FakeServers:
    """Jellyfin/Emby and Seerr behind one address."""

    def __init__(self):
        self.users = {}  # id -> name
        self.preferences = {
            TEMPLATE_ID: {"homesection0": "resume", "tvhome": "x", "secret": "no"}
        }
        self.policies = {}
        self.libraries = []
        self.seerr = []
        self.calls = []
        self.bodies = []
        self.fail = set()  # (method, path prefix) pairs that answer 500
        self.delay = {}  # path prefix -> seconds
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def handle_any(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or "null")
                status, reply = fake.answer(self.command, self.path, body)
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_DELETE = handle_any

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def answer(self, method, path, body):
        path, _, query = path.partition("?")
        self.calls.append((method, path))
        self.bodies.append(body)
        for prefix, seconds in self.delay.items():
            if path.startswith(prefix):
                time.sleep(seconds)
        if any(method == m and path.startswith(p) for m, p in self.fail):
            return 500, {}
        parts = path.strip("/").split("/")
        if path == "/Users":
            return 200, [{"Id": i, "Name": n} for i, n in self.users.items()]
        if path == "/Library/MediaFolders":
            return 200, {"Items": [{"Name": n, "Id": n} for n in self.libraries]}
        if path == "/Users/New":
            user_id = f"{len(self.users) + 1:032x}"
            self.users[user_id] = body["Name"]
            return 200, {"Id": user_id}
        if parts[0] == "Users" and method == "DELETE":
            self.users.pop(parts[1], None)
            return 204, {}
        if parts[0] == "Users" and parts[-1] == "Policy":
            self.policies[parts[1]] = body
            return 200, {}
        if parts[0] == "Users" and len(parts) == 2:
            return 200, {"Policy": self.policies.get(parts[1], {})}
        if parts[0] == "Users":  # Password
            return 200, {}
        if parts[0] == "DisplayPreferences":
            user_id = dict(p.split("=") for p in query.split("&"))["userId"]
            if method == "GET":
                return 200, {"CustomPrefs": dict(self.preferences.get(user_id, {}))}
            self.preferences[user_id] = body["CustomPrefs"]
            return 200, {}
        if path == "/api/v1/user/import-from-jellyfin":
            self.seerr += body["jellyfinUserIds"]
            return 201, []
        if path == "/api/v1/user":
            return 200, {"results": []}
        if path.startswith("/api/v1/user/jellyfin/"):
            found = parts[-1] in self.seerr
            return (200, {"jellyfinUserId": parts[-1]}) if found else (404, {})
        return 404, {}
