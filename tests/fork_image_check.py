"""Signs a guest up on a running fork image. fork-image-check.sh starts it.

Runs inside the container, next to Wizarr. Jellyfin and Seerr are fakes on the
same machine, so this needs no network and touches no real account.
"""

import re
import sys
import time
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

sys.path[:0] = ["/app", str(Path(__file__).parent)]

from fork_fakes import FakeServers  # noqa: E402

from app import create_app  # noqa: E402
from app.extensions import db  # noqa: E402
from app.models import Connection, Invitation, MediaServer, Settings  # noqa: E402

WIZARR = "http://127.0.0.1:5690"


def seed(url: str) -> str:
    """Put the servers and an invitation in the database; return the API's link."""
    from app.blueprints.api.api_routes import _generate_invitation_url

    app = create_app()
    with app.app_context(), app.test_request_context("/"):
        server = MediaServer(
            name="Jellyfin", server_type="jellyfin", url=url, api_key="key"
        )
        invitation = Invitation(code="IMAGE1", used=False)
        invitation.servers.append(server)
        seerr = Connection(
            connection_type="overseerr",
            name="Seerr",
            url=url,
            api_key="key",
            media_server=server,
        )
        # Without an owner, every page leads to the setup
        owner = Settings.query.filter_by(key="admin_username").first()
        if owner is None:
            owner = Settings(key="admin_username")
        owner.value = "owner"
        db.session.add_all([invitation, seerr, owner])
        db.session.commit()
        return _generate_invitation_url("IMAGE1")


def main() -> None:
    fake = FakeServers()
    assert seed(fake.url) == "https://invites.example/j/IMAGE1"

    browser = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(CookieJar())
    )
    page = browser.open(f"{WIZARR}/j/IMAGE1?username=Image%20Check").read().decode()
    assert 'value="Image.Check"' in page, "the name from the link is filled in"
    assert 'name="email"' not in page, "a Jellyfin signup asks for no email"
    token = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', page)
    form = {
        "csrf_token": token[1] if token else "",
        "code": "IMAGE1",
        "username": "Image.Check",
        "password": "",
        "confirm_password": "",
    }
    data = urllib.parse.urlencode(form).encode()
    reply = browser.open(f"{WIZARR}/invitation/process", data)

    assert "/wizard" in reply.url, f"signup ended at {reply.url}"
    ((user_id, name),) = fake.users.items()
    assert name == "Image.Check"
    end = time.monotonic() + 10
    while (
        user_id not in fake.preferences or not fake.seerr
    ) and time.monotonic() < end:
        time.sleep(0.05)
    assert fake.preferences[user_id] == {"homesection0": "resume", "tvhome": "x"}
    assert fake.seerr == [user_id]
    print("A guest signed up without email or password, with home layout and Seerr")


main()
