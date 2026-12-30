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
        self.seerr_link = None  # the id Seerr answers with instead of the right one
        self.shelf = {}  # Audiobookshelf user id -> user
        self.calls = []
        self.bodies = []
        self.lost = None  # status that hides a finished /Users/New, like a proxy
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
                fake.pause(self.path)  # the work is done, only the answer is late
                data = json.dumps(reply).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = do_DELETE = handle_any

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.http.daemon_threads = True
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_port}"

    def pause(self, path):
        for prefix, seconds in self.delay.items():
            if path.startswith(prefix):
                time.sleep(seconds)

    def answer(self, method, path, body):
        path, _, query = path.partition("?")
        self.calls.append((method, path))
        self.bodies.append(body)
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
            if self.lost:
                return self.lost, {}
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
            params = dict(p.split("=") for p in query.split("&"))
            if params["client"] != "emby":  # Jellyfin keeps one layout per client
                return 200, {}
            user_id = params["userId"]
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
            return (
                (200, {"jellyfinUserId": self.seerr_link or parts[-1]})
                if found
                else (404, {})
            )
        if parts[:2] == ["api", "users"]:
            user_id = parts[2] if len(parts) > 2 else f"shelf{len(self.shelf) + 1}"
            if method == "DELETE":
                self.shelf.pop(user_id, None)
                return 200, {}
            if body:
                self.shelf[user_id] = self.shelf.get(user_id, {}) | body
            return 200, {"id": user_id} | self.shelf[user_id]
        return 404, {}
