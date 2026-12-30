"""What this fork adds to guest signup, kept in one place.

The upstream files hold only short calls into this module, so an upstream merge
seldom touches the fork's own rules. FORK.md describes them for people.
"""

import logging
import re
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import lru_cache
from os import getenv
from typing import Any, cast
from urllib.parse import urlsplit

import requests
from sqlalchemy import or_

from app.config import env_bool
from app.forms.validators import USERNAME_MAX_LENGTH, USERNAME_MIN_LENGTH
from app.models import Connection, Invitation, Library, MediaServer, User
from app.services import outbound

logger = logging.getLogger(__name__)

MAX_PASSWORD = 128

# ─── What the signup form asks for ──────────────────────────────────────────

# Accounts on these servers work with a blank password.
_BLANK_PASSWORD_SERVERS = {"plex", "jellyfin", "emby"}
# These servers refuse an account without an email address.
_EMAIL_SERVERS = {"audiobookshelf", "drop", "komga", "romm"}


@dataclass(frozen=True)
class SignupRules:
    needs_email: bool = False
    min_password: int = 0

    def password_error(self, password: str) -> str | None:
        if len(password) < self.min_password:
            return f"Password must be at least {self.min_password} characters."
        if len(password) > MAX_PASSWORD:
            return f"Password must be at most {MAX_PASSWORD} characters."
        return None


def signup_rules(
    invitation: Invitation | None, servers: Iterable[MediaServer]
) -> SignupRules:
    """The strictest needs of the servers that get an account.

    A directory (LDAP) account needs both: with a blank password the directory
    makes up one that nobody knows.
    """
    types = {server.server_type for server in servers}
    from app.services.ldap.invitation_ldap import InvitationLDAPHandler

    ldap = (
        invitation is not None
        and InvitationLDAPHandler(invitation).should_create_ldap_user()
    )
    return SignupRules(
        needs_email=ldap or bool(types & _EMAIL_SERVERS),
        min_password=8 if ldap or types - _BLANK_PASSWORD_SERVERS else 0,
    )


def username_from_link(name: str) -> str:
    """Turn the name in /j/CODE?username=NAME into a username the form accepts."""
    name = re.sub(r"[^\w'.-]+", ".", name).strip(".")
    name = name[:USERNAME_MAX_LENGTH].rstrip(".")
    return name.ljust(USERNAME_MIN_LENGTH, "_") if name else ""


def same_account(username: str, email: str):
    """Filter for a User with this name or email. A blank email matches nobody."""
    if email:
        return or_(User.username == username, User.email == email)
    return User.username == username


# ─── New accounts ───────────────────────────────────────────────────────────


class UsernameTaken(ValueError):
    """The media server already has an account with this name."""


def invited_libraries(invitation: Invitation | None, server_id: int | None) -> list:
    """The server's own ids of the libraries that the invitation opens on it.

    No library picked on this server means every library enabled in Wizarr. An
    empty list opens everything, so it is only for a server without a scan yet.
    """
    chosen = cast(Any, invitation.libraries if invitation else None) or []
    picked = [x.external_id for x in chosen if x.server_id == server_id]
    if picked:
        return picked
    known = Library.query.filter_by(server_id=server_id).all()
    enabled = [library.external_id for library in known if library.enabled]
    return enabled or (["no enabled library"] if known else [])


def server_without_a_library(
    servers: Iterable[MediaServer], picked: Iterable[Library]
) -> MediaServer | None:
    """The first server that would open everything although none was picked on it."""
    covered = {library.server_id for library in picked}
    for server in servers:
        if (
            server.id not in covered
            and Library.query.filter_by(server_id=server.id, enabled=True).first()
        ):
            return server
    return None


def _account_id(client, username: str) -> str | None:
    for user in client.get("/Users").json():
        if user.get("Name", "").casefold() == username.casefold():
            return user["Id"]
    return None


_creating: set[tuple[str, str]] = set()
_creating_lock = threading.Lock()


def new_account_id(client, username: str, create: Callable[[], Any]) -> str:
    """Create an account whose name was free, also when the answer gets lost.

    A slow server, or a proxy in front of it, can give up on an account that
    does get made. Left alone it would open every library and block the name.
    Only one signup at a time may use a name, so an account that is there
    afterwards is this guest's own.
    """
    key = (client.url, username.casefold())
    with _creating_lock:
        if key in _creating:
            raise UsernameTaken(f"{username} is being created right now")
        _creating.add(key)
    try:
        if _account_id(client, username):
            raise UsernameTaken(f"{username} already exists on the media server")
        try:
            return create().json()["Id"]
        except requests.RequestException as exc:
            user_id = _account_id(client, username) if _answer_lost(exc) else None
            if user_id is None or User.query.filter_by(token=user_id).first():
                raise
            return user_id
    finally:
        with _creating_lock:
            _creating.discard(key)


def _answer_lost(exc: requests.RequestException) -> bool:
    """Did the request arrive, and only its answer not come back?"""
    if isinstance(exc, requests.HTTPError):
        return exc.response is not None and exc.response.status_code in (502, 503, 504)
    lost = isinstance(exc, (requests.ReadTimeout, requests.ConnectionError))
    return lost and not isinstance(exc, requests.ConnectTimeout)


def discard_account(client, user_id: str) -> None:
    """Remove an account that a failed signup left half made.

    It would keep its default policy, which opens every library, and it would
    block the name for a retry.
    """
    try:
        client.delete_user(user_id)
    except Exception as exc:
        logger.error("Remove the unfinished account %s by hand: %s", user_id, exc)


def tell_companions(username: str, email: str, server_id: int, password: str) -> None:
    """Invite a new account to the request apps connected to its server."""
    from app.services.ombi_client import invite_user_to_connections

    try:
        results = invite_user_to_connections(username, email, server_id, password)
    except Exception as exc:
        logger.error("Could not invite %r to connected apps: %s", username, exc)
        return
    for result in results:
        if result["status"] == "error":
            logger.warning(
                "Could not invite %r to %s: %s",
                username,
                result["connection_name"],
                result["message"],
            )


def _in_background(what: str, job: Callable[..., None], *args) -> None:
    """Run an optional extra without holding up or failing the signup.

    The job gets plain values only: it has no app context and no database.
    """

    def run():
        try:
            job(*args)
            logger.info("%s: done", what)
        except Exception as exc:
            logger.warning("%s failed, the account itself is fine: %s", what, exc)

    try:
        threading.Thread(target=run, name=what, daemon=True).start()
    except RuntimeError as exc:
        logger.warning("%s was not started: %s", what, exc)


# ─── Jellyfin home layout ───────────────────────────────────────────────────

_LAYOUT_KEYS = (
    *(f"homesection{i}" for i in range(10)),
    "dashboardTheme",
    "tvhome",
    "useEpisodeImagesInNextUpAndResume",
    "useModularHome",
)


def copy_home_layout(client, user_id: str) -> None:
    """Give a new Jellyfin account the home layout of the template user."""
    template = getenv("WIZARR_JELLYFIN_TEMPLATE_USER_ID", "").strip()
    if template:
        _in_background(
            f"Home layout for {user_id}", _copy_home_layout, client, template, user_id
        )


def _copy_home_layout(client, template: str, user_id: str) -> None:
    source, target = uuid.UUID(template).hex, uuid.UUID(user_id).hex
    if source == target:
        return
    path = "/DisplayPreferences/usersettings"

    def params(user):
        return {"userId": user, "client": "emby"}

    layout = client.get(path, params=params(source)).json().get("CustomPrefs") or {}
    preferences = client.get(path, params=params(target)).json()
    preferences["CustomPrefs"] = (preferences.get("CustomPrefs") or {}) | {
        key: layout[key] for key in _LAYOUT_KEYS if key in layout
    }
    client.post(path, params=params(target), json=preferences)


# ─── Seerr import ───────────────────────────────────────────────────────────

_SEERR_SETUP = "Configure the Seerr URL and API key for Jellyfin import."


def imports_into_seerr(connection: Connection) -> bool:
    return (
        env_bool("WIZARR_IMPORT_JELLYFIN_TO_SEERR")
        and connection.media_server is not None
        and connection.media_server.server_type == "jellyfin"
    )


def _seerr(call, connection: Connection, path: str, timeout: int = 15, **kwargs):
    return call(
        connection.url.rstrip("/") + "/api/v1/user" + path,
        headers={"X-Api-Key": connection.api_key},
        timeout=timeout,
        allow_redirects=False,
        **kwargs,
    )


def start_seerr_import(username: str, connection: Connection) -> dict[str, str]:
    """Import the account just made, found by its Jellyfin id, never by its name."""
    if not connection.url or not connection.api_key:
        return {"status": "error", "message": _SEERR_SETUP}
    user = (
        User.query.filter_by(username=username, server_id=connection.media_server_id)
        .order_by(User.id.desc())
        .first()
    )
    if not user:
        return {"status": "error", "message": "The new Jellyfin account was not found."}
    # A copy without the database behind it, for the thread
    plain = Connection(url=connection.url, api_key=connection.api_key)
    _in_background(
        f"Seerr import of {username!r}", import_into_seerr, plain, user.token
    )
    return {"status": "info_only", "message": "Seerr import started."}


def import_into_seerr(connection: Connection, jellyfin_id: str) -> None:
    """Import one Jellyfin account and check that Seerr has it. Raise if not.

    Seerr answers with an empty list when it already has the account, so the
    check goes by the id. That makes a repeat safe, and a clash with another
    account's name or email stays an error.
    """
    media_id = uuid.UUID(jellyfin_id).hex
    reply = _seerr(
        outbound.post,
        connection,
        "/import-from-jellyfin",
        json={"jellyfinUserIds": [media_id]},
    )
    if reply.status_code not in (200, 201):
        raise RuntimeError(f"Seerr answered HTTP {reply.status_code}")
    found = _seerr(outbound.get, connection, f"/jellyfin/{media_id}")
    linked = found.json().get("jellyfinUserId") if found.status_code == 200 else ""
    if (linked or "").replace("-", "").lower() != media_id:
        raise RuntimeError("Seerr did not confirm the imported account")


def check_seerr(connection: Connection) -> dict[str, str]:
    """The connection test for a Seerr that gets imports."""
    if not connection.url or not connection.api_key:
        return {"status": "error", "message": _SEERR_SETUP}
    try:
        reply = _seerr(outbound.get, connection, "?take=1&skip=0", timeout=10)
        if reply.status_code == 200 and isinstance(reply.json().get("results"), list):
            return {
                "status": "success",
                "message": "Seerr API reachable; automatic Jellyfin import enabled.",
            }
    except Exception as exc:
        logger.warning("Seerr connection test failed: %s", exc)
    return {
        "status": "error",
        "message": "Seerr API access failed; check its URL, API key and permissions.",
    }


# ─── Full invitation links in the API ───────────────────────────────────────


@lru_cache(maxsize=1)
def public_base(url: str) -> str:
    """WIZARR_PUBLIC_URL without its last slash, or "" when it can't be used."""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        extras = (parts.username, parts.password, parts.query, parts.fragment)
        if parts.scheme == "https" and parts.hostname and not any(extras):
            return url.rstrip("/")
    except ValueError:
        pass
    logger.warning("Invalid WIZARR_PUBLIC_URL; the API returns relative links")
    return ""
