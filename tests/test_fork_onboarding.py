"""What this fork changes about guest signup, tested through the real routes.

Jellyfin and Seerr are one small HTTP server on this machine, so the requests,
their order and their bodies are checked, and no patch stands in for them.
"""

import time

import pytest

from app.models import Connection, Invitation, Library, MediaServer, User
from app.services import plex_join
from tests.fork_fakes import TEMPLATE_ID, FakeServers

PLEX = "plex"


@pytest.fixture
def servers(session, monkeypatch):
    fake = FakeServers()
    monkeypatch.setenv("WIZARR_JELLYFIN_TEMPLATE_USER_ID", TEMPLATE_ID)
    monkeypatch.setenv("WIZARR_IMPORT_JELLYFIN_TO_SEERR", "true")
    yield fake
    fake.http.shutdown()
    fake.http.server_close()


def _server(fake, server_type):
    return MediaServer(
        name=server_type.title(), server_type=server_type, url=fake.url, api_key="key"
    )


def _invite(session, fake, code, *types, seerr=True, **kwargs):
    invitation = Invitation(code=code, used=False, **kwargs)
    for server_type in types:
        server = _server(fake, server_type)
        invitation.servers.append(server)
        if seerr and server_type == "jellyfin":
            session.add(
                Connection(
                    connection_type="overseerr",
                    name="Seerr",
                    url=fake.url,
                    api_key="key",
                    media_server=server,
                )
            )
    session.add(invitation)
    session.commit()
    return invitation


def _after_plex(client, session, invitation, name="viewer", email="v@example.com"):
    """Put the browser where the Plex sign-in of a mixed invite leaves it."""
    plex = next(s for s in invitation.servers if s.server_type == PLEX)
    user = User(
        token="plex-token",
        username=name,
        email=email,
        code=invitation.code,
        server_id=plex.id,
    )
    session.add(user)
    session.commit()
    with client.session_transaction() as sess:
        sess[plex_join.SESSION_KEY] = {
            "code": invitation.code,
            "user_id": user.id,
            "username": name,
            "email": email,
        }


def _signup(client, code, username, **fields):
    return client.post(
        "/invitation/process",
        data={
            "code": code,
            "username": username,
            "password": "",
            "confirm_password": "",
            **fields,
        },
    )


def _wait(condition, seconds=5):
    end = time.monotonic() + seconds
    while not condition() and time.monotonic() < end:
        time.sleep(0.02)
    return condition()


def _new_id(fake, name):
    return next(i for i, n in fake.users.items() if n == name)


# ─── Home layout and Seerr import ───────────────────────────────────────────


@pytest.mark.parametrize("mixed", [False, True])
def test_new_jellyfin_account_gets_the_layout_and_a_seerr_account(
    client, session, servers, mixed
):
    types = (PLEX, "jellyfin") if mixed else ("jellyfin",)
    invitation = _invite(session, servers, "LAYOUT1", *types)
    if mixed:
        _after_plex(client, session, invitation)
        response = client.post("/j/LAYOUT1/password", data={})
    else:
        response = _signup(client, "LAYOUT1", "viewer")

    assert response.status_code == 302
    user_id = _new_id(servers, "viewer")
    assert _wait(lambda: servers.seerr == [user_id])
    assert _wait(lambda: user_id in servers.preferences)
    assert servers.preferences[user_id] == {"homesection0": "resume", "tvhome": "x"}


def test_layout_is_not_sent_to_an_emby_server(client, session, servers):
    _invite(session, servers, "EMBY01", "emby")

    assert _signup(client, "EMBY01", "viewer").status_code == 302

    time.sleep(0.2)
    assert not [path for _, path in servers.calls if "DisplayPreferences" in path]


def test_seerr_import_uses_the_new_account_not_an_old_one(client, session, servers):
    invitation = _invite(session, servers, "NEWEST", PLEX, "jellyfin")
    jellyfin = next(s for s in invitation.servers if s.server_type == "jellyfin")
    session.add(
        User(
            token="f" * 32,
            username="viewer",
            email="",
            code="EARLIER",
            server_id=jellyfin.id,
        )
    )
    session.commit()
    _after_plex(client, session, invitation)

    assert client.post("/j/NEWEST/password", data={}).status_code == 302

    assert _wait(lambda: servers.seerr == [_new_id(servers, "viewer")])


def test_a_slow_seerr_does_not_hold_up_the_signup(client, session, servers):
    _invite(session, servers, "SLOW01", "jellyfin")
    servers.delay["/api/v1/"] = 1.0

    start = time.monotonic()
    assert _signup(client, "SLOW01", "viewer").status_code == 302

    assert time.monotonic() - start < 1.0
    assert _wait(lambda: servers.seerr == [_new_id(servers, "viewer")])


# ─── Failures ───────────────────────────────────────────────────────────────


@pytest.mark.parametrize("mixed", [False, True])
def test_failed_signup_leaves_no_jellyfin_account(client, session, servers, mixed):
    """Its default policy opens every library, and it would block a retry."""
    types = (PLEX, "jellyfin") if mixed else ("jellyfin",)
    invitation = _invite(session, servers, "RETRY1", *types)
    if mixed:
        _after_plex(client, session, invitation)

    def attempt():
        if mixed:
            return client.post("/j/RETRY1/password", data={})
        return _signup(client, "RETRY1", "viewer")

    servers.fail.add(("GET", "/Users/0"))  # reading the new user's policy
    assert attempt().status_code == 200
    assert servers.users == {}

    servers.fail.clear()
    assert attempt().status_code == 302
    assert list(servers.users.values()) == ["viewer"]


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("server_type", ["jellyfin", "emby"])
def test_an_account_made_after_the_timeout_is_still_set_up(
    client, session, servers, monkeypatch, server_type, mixed
):
    """Left alone it would open every library, and the guest knows the password."""
    from app.services.media.jellyfin import JellyfinClient

    monkeypatch.setattr(JellyfinClient, "timeout", 0.4)
    servers.delay["/Users/New"] = 0.8
    servers.libraries = ["movies", "shows"]
    types = (PLEX, server_type) if mixed else (server_type,)
    invitation = _invite(session, servers, "LOST01", *types, seerr=False)
    server = invitation.servers[-1]
    invitation.libraries.append(
        Library(name="movies", external_id="movies", enabled=True, server=server)
    )
    session.commit()

    if mixed:
        _after_plex(client, session, invitation)
        response = client.post("/j/LOST01/password", data={})
    else:
        response = _signup(client, "LOST01", "viewer")

    assert response.status_code == 302
    assert servers.policies[_new_id(servers, "viewer")]["EnabledFolders"] == ["movies"]


@pytest.mark.parametrize("server_type", ["jellyfin", "emby"])
@pytest.mark.parametrize("answer", ["late", 504, 400])
def test_a_name_that_two_guests_ask_for_at_once_goes_to_one(
    client, session, servers, server_type, answer
):
    """The second one must not take over, or remove, the account of the first."""
    from concurrent.futures import ThreadPoolExecutor

    from app.services import fork_signup
    from app.services.media.service import get_client_for_media_server

    _invite(session, servers, "TWICE1", server_type)
    media = get_client_for_media_server(MediaServer.query.one())
    media.timeout = 0.4 if answer == "late" else 5
    servers.delay["/Users/New"] = 0.8 if answer == "late" else 0.2
    if answer != "late":
        servers.lost = answer
    app = client.application

    def signup(_):
        with app.app_context():
            try:
                return media.create_user("viewer", "secret")
            except Exception as exc:
                return type(exc)

    with ThreadPoolExecutor(2) as pool:
        results = set(pool.map(signup, range(2)))

    assert fork_signup.UsernameTaken in results
    made = next(iter(servers.users))
    # The server's own refusal (400) says nothing about who owns the name
    assert (made in results) is (answer != 400)
    assert len(servers.users) == 1


def test_an_account_that_wizarr_knows_is_never_taken_over(client, session, servers):
    import requests

    from app.services import fork_signup
    from app.services.media.service import get_client_for_media_server

    invitation = _invite(session, servers, "KNOWN1", "jellyfin")
    server = invitation.servers[0]
    session.add(User(token="7" * 32, username="viewer", code="X", server_id=server.id))
    session.commit()

    def create():
        servers.users["7" * 32] = "viewer"
        raise requests.ReadTimeout

    with pytest.raises(requests.ReadTimeout):
        fork_signup.new_account_id(
            get_client_for_media_server(server), "viewer", create
        )


@pytest.mark.parametrize(
    ("picked", "opened"),
    [
        ([], ["a", "b"]),
        (["a", "b"], ["a", "b"]),  # all that are enabled, but not "hidden"
        (["a", "hidden"], ["a", "hidden"]),
        (["elsewhere"], ["a", "b"]),
    ],
)
@pytest.mark.parametrize("enabled", [True, False])
def test_audiobookshelf_opens_only_the_invited_libraries(
    client, session, servers, picked, opened, enabled
):
    invitation = _invite(
        session, servers, "BOOKS1", "audiobookshelf", "jellyfin", seerr=False
    )
    shelf, other = invitation.servers
    names = {
        name: Library(name=name, external_id=name, enabled=on and enabled, server=srv)
        for name, on, srv in [
            ("a", True, shelf),
            ("b", True, shelf),
            ("hidden", False, shelf),
            ("elsewhere", True, other),
        ]
    }
    session.add_all(names.values())
    invitation.libraries.extend(names[name] for name in picked)
    session.commit()

    response = _signup(
        client,
        "BOOKS1",
        "viewer",
        email="v@example.com",
        password="long enough",
        confirm_password="long enough",
    )

    assert response.status_code == 302
    (user,) = servers.shelf.values()
    assert user["permissions"]["accessAllLibraries"] is False
    if enabled or set(picked) & {"a", "b"}:
        assert sorted(user["librariesAccessible"]) == opened
    else:
        assert not {"a", "b", "hidden"} & set(user["librariesAccessible"])


@pytest.mark.parametrize("fails", [False, True])
def test_mixed_audiobookshelf_account_gets_the_invited_rights(
    client, session, servers, monkeypatch, fails
):
    invitation = _invite(session, servers, "SHELF1", PLEX, "audiobookshelf")
    shelf = invitation.servers[-1]
    invitation.libraries.append(
        Library(name="Books", external_id="books", enabled=True, server=shelf)
    )
    session.commit()
    _after_plex(client, session, invitation)
    if fails:
        from app.services import expiry

        monkeypatch.setattr(expiry, "calculate_user_expiry", lambda *_: 1 / 0)
    response = client.post(
        "/j/SHELF1/password",
        data={"password": "long enough", "confirm": "long enough"},
    )

    if fails:
        assert response.status_code == 200
        assert servers.shelf == {}
        return
    assert response.status_code == 302
    (user,) = servers.shelf.values()
    assert user["librariesAccessible"] == ["books"]
    assert user["permissions"]["accessAllLibraries"] is False
    assert user["permissions"]["download"] is False


@pytest.mark.parametrize("server_type", ["jellyfin", "emby"])
def test_mixed_signup_says_when_the_plex_name_is_taken(
    client, session, servers, server_type
):
    invitation = _invite(session, servers, "TAKEN1", PLEX, server_type)
    servers.users["9" * 32] = "Viewer"
    _after_plex(client, session, invitation)

    page = client.post("/j/TAKEN1/password", data={}).get_data(as_text=True)

    assert "already used by another account" in page
    assert servers.users == {"9" * 32: "Viewer"}


# ─── Guests without an email ────────────────────────────────────────────────


def test_emby_policy_goes_to_the_new_guest(client, session, servers):
    """Two guests without an email are two people."""
    _invite(session, servers, "EMBY02", "emby", unlimited=True, allow_downloads=False)
    assert _signup(client, "EMBY02", "first").status_code == 302
    first = _new_id(servers, "first")
    servers.policies[first] = {"Marker": True}

    assert _signup(client, "EMBY02", "second").status_code == 302

    assert servers.policies[first] == {"Marker": True}
    assert "AllowCameraUpload" in servers.policies[_new_id(servers, "second")]


@pytest.mark.parametrize("server_type", ["navidrome", "kavita"])
def test_second_guest_without_an_email_is_not_a_duplicate(
    client, session, servers, server_type, monkeypatch
):
    from app.services.media.kavita import KavitaClient
    from app.services.media.navidrome import NavidromeClient

    made = []

    def create_user(_self, username, *_args, **_kwargs):
        made.append(username)
        return f"id-{username}"

    for cls in (KavitaClient, NavidromeClient):
        monkeypatch.setattr(cls, "create_user", create_user)
    invitation = _invite(session, servers, "SHARED", server_type, unlimited=True)
    session.add(
        User(
            token="1",
            username="first",
            email="",
            code="SHARED",
            server_id=invitation.servers[0].id,
        )
    )
    session.commit()
    password = {"password": "password123", "confirm_password": "password123"}

    _signup(client, "SHARED", "second", **password)

    assert made == ["second"]


@pytest.mark.parametrize(
    ("types", "email", "password"),
    [
        (("jellyfin",), False, False),
        (("emby",), False, False),
        (("navidrome",), False, True),
        (("audiobookshelf",), True, True),
        (("komga",), True, True),
        (("romm",), True, True),
        (("jellyfin", "audiobookshelf"), True, True),
    ],
)
def test_form_asks_for_what_the_servers_need(
    client, session, servers, types, email, password
):
    _invite(session, servers, "FIELDS", *types)

    page = client.get("/j/FIELDS").get_data(as_text=True)
    assert ('name="email"' in page) is email
    assert ("leave blank for no password" in page) is not password

    refused = _signup(client, "FIELDS", "viewer")
    needs_more = email or password
    assert (refused.status_code == 200) is needs_more
    if needs_more:
        assert servers.calls == []
        assert ('name="email"' in refused.get_data(as_text=True)) is email


@pytest.mark.parametrize("enabled", [None, False, True])
def test_directory_accounts_need_an_email_and_a_password(session, servers, enabled):
    from app.models import LDAPConfiguration
    from app.services.fork_signup import signup_rules

    LDAPConfiguration.query.delete()
    invitation = _invite(session, servers, "LDAP01", "jellyfin", create_ldap_user=True)
    if enabled is not None:
        session.add(
            LDAPConfiguration(
                enabled=enabled,
                server_url="ldap://localhost",
                service_account_dn="cn=a",
                service_account_password_encrypted="x",
                user_base_dn="ou=b",
            )
        )
        session.commit()

    rules = signup_rules(invitation, invitation.servers)

    LDAPConfiguration.query.delete()
    session.commit()
    assert rules.needs_email is bool(enabled)
    assert rules.min_password == (8 if enabled else 0)


def test_old_join_address_shows_the_rules_of_every_server(client, session, servers):
    _invite(session, servers, "OLDWAY", "jellyfin", "audiobookshelf")

    page = client.post("/join", data={"code": "OLDWAY"}).get_data(as_text=True)

    assert 'name="email"' in page
    assert "leave blank for no password" not in page


def test_mixed_password_step_keeps_the_rule_of_the_strictest_server(
    client, session, servers
):
    invitation = _invite(session, servers, "STRICT", PLEX, "jellyfin", "audiobookshelf")
    _after_plex(client, session, invitation)

    assert "leave blank" not in client.get("/j/STRICT/password").get_data(as_text=True)
    page = client.post("/j/STRICT/password", data={"password": "", "confirm": ""})

    assert "at least 8 characters" in page.get_data(as_text=True)
    assert servers.calls == []


# ─── Names from an invitation link ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("asked", "shown"),
    [
        ("Prefill.Test", "Prefill.Test"),
        ("Full Name", "Full.Name"),
        ("A", "A__"),
        ("Sebastian Long Name", "Sebastian.Long"),
        ("...", None),
    ],
)
def test_username_from_the_link(client, session, servers, asked, shown):
    _invite(session, servers, "PREFIL", "jellyfin")

    client.get("/j/prefil", query_string={"username": asked})
    page = client.get("/j/PREFIL").get_data(as_text=True)

    if shown:
        assert f'value="{shown}"' in page
    else:
        assert 'name="username"' in page
        assert "___" not in page


def test_invalid_public_url_is_reported_once(app, caplog):
    from app.blueprints.api.api_routes import _generate_invitation_url

    app.config["WIZARR_PUBLIC_URL"] = "http://not-https.example"
    try:
        with app.test_request_context("/"):
            assert {_generate_invitation_url("ABC123") for _ in range(5)} == {
                "/j/ABC123"
            }
    finally:
        app.config["WIZARR_PUBLIC_URL"] = ""
    assert caplog.text.count("Invalid WIZARR_PUBLIC_URL") == 1


def test_ldap_entry_without_an_email_has_no_mail_attribute(monkeypatch):
    from unittest.mock import MagicMock

    from app.models import LDAPConfiguration
    from app.services.ldap.client import LDAPClient

    config = LDAPConfiguration(
        username_attribute="uid", email_attribute="mail", user_object_class="person"
    )
    conn = MagicMock()
    client = LDAPClient.__new__(LDAPClient)
    client.config = config
    client._create_new_user(conn, "uid=a", "a", "", "password123")

    assert "mail" not in conn.add.call_args.kwargs["attributes"]


# ─── Library choice ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("server_type", ["jellyfin", "emby"])
@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize(
    ("picked", "opened"),
    [
        (["movies"], ["movies"]),
        ([], ["movies", "shows"]),
        # Picked on the other server of the invitation only
        (["elsewhere"], ["movies", "shows"]),
    ],
)
def test_only_the_invited_libraries_are_open(
    client, session, servers, server_type, mixed, picked, opened
):
    types = (PLEX, server_type) if mixed else (server_type, "jellyfin")
    invitation = _invite(session, servers, "LIBS01", *types, seerr=False)
    ours, other = (
        (invitation.servers[1], invitation.servers[0])
        if mixed
        else (invitation.servers[0], invitation.servers[1])
    )
    libraries = {
        name: Library(name=name, external_id=name, enabled=enabled, server=server)
        for name, enabled, server in [
            ("movies", True, ours),
            ("shows", True, ours),
            ("hidden", False, ours),
            ("elsewhere", True, other),
        ]
    }
    session.add_all(libraries.values())
    invitation.libraries.extend(libraries[name] for name in picked)
    session.commit()
    servers.libraries = ["movies", "shows", "hidden"]
    if mixed:
        _after_plex(client, session, invitation)
        assert client.post("/j/LIBS01/password", data={}).status_code == 302
    else:
        assert _signup(client, "LIBS01", "viewer").status_code == 302

    policy = servers.policies[f"{1:032x}"]
    assert policy["EnableAllFolders"] is False
    assert sorted(policy["EnabledFolders"]) == opened


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("server_type", ["jellyfin", "emby"])
def test_libraries_that_are_all_disabled_stay_closed(
    client, session, servers, server_type, mixed
):
    types = (PLEX, server_type) if mixed else (server_type,)
    invitation = _invite(session, servers, "CLOSED", *types, seerr=False)
    server = invitation.servers[-1]
    session.add(
        Library(name="hidden", external_id="hidden", enabled=False, server=server)
    )
    session.commit()
    servers.libraries = ["hidden"]
    if mixed:
        _after_plex(client, session, invitation)
        assert client.post("/j/CLOSED/password", data={}).status_code == 302
    else:
        assert _signup(client, "CLOSED", "viewer").status_code == 302

    policy = servers.policies[f"{1:032x}"]
    assert (policy["EnableAllFolders"], policy["EnabledFolders"]) == (False, [])


def test_an_invite_must_open_a_library_on_each_server(session, servers):
    """Without one the guest would get every enabled library there."""
    from werkzeug.datastructures import MultiDict

    from app.services.invites import create_invite

    movies, private = (_server(servers, t) for t in ("jellyfin", "emby"))
    session.add_all([movies, private])
    session.flush()
    for server, name in ((movies, "movies"), (private, "private")):
        session.add(Library(name=name, external_id=name, enabled=True, server=server))
    session.commit()
    ids = {library.name: str(library.id) for library in Library.query}

    def form(*libraries, opened=(movies, private)):
        return MultiDict(
            [("server_ids", str(movies.id)), ("server_ids", str(private.id))]
            + [("expires", "never")]
            + [("library_picker_used", str(server.id)) for server in opened]
            + [("libraries", ids[name]) for name in libraries]
        )

    with pytest.raises(ValueError, match="library of Emby"):
        create_invite(form("movies"))
    assert len(create_invite(form("movies", "private")).libraries) == 2
    # A picker that was never opened means every enabled library there
    assert len(create_invite(form("movies", opened=[movies])).libraries) == 1


def test_each_library_picker_names_its_server(app, session, servers):
    from flask import render_template

    server = _server(servers, "jellyfin")
    session.add(server)
    session.commit()

    with app.test_request_context():
        picker = render_template(
            "partials/server_library_picker.html",
            servers=[server],
            server_libs={server.id: []},
        )

    assert f'name="library_picker_used" value="{server.id}"' in picker


# ─── What the guest may type ────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("password", "confirm", "accepted"),
    [
        ("", "", True),
        ("x", "x", True),
        ("x", "y", False),
        ("x" * 129, "x" * 129, False),
    ],
)
@pytest.mark.parametrize("mixed", [False, True])
def test_password_rules_of_a_jellyfin_signup(
    client, session, servers, password, confirm, accepted, mixed
):
    types = (PLEX, "jellyfin") if mixed else ("jellyfin",)
    invitation = _invite(session, servers, "RULES1", *types)
    if mixed:
        _after_plex(client, session, invitation)
        response = client.post(
            "/j/RULES1/password", data={"password": password, "confirm": confirm}
        )
    else:
        response = _signup(
            client, "RULES1", "viewer", password=password, confirm_password=confirm
        )

    assert response.status_code == (302 if accepted else 200)
    assert bool(servers.users) is accepted


def test_generated_password_is_strong(client, session, servers):
    _after_plex(client, session, _invite(session, servers, "GENER8", PLEX, "jellyfin"))

    client.post("/j/GENER8/password", data={"generate": "true"})

    created = servers.bodies[servers.calls.index(("POST", "/Users/New"))]
    assert len(created["Password"]) == 16


def test_guest_can_change_the_name_from_the_link(client, session, servers):
    _invite(session, servers, "RENAME", "jellyfin")
    client.get("/j/RENAME?username=Suggested")

    assert _signup(client, "RENAME", "chosen").status_code == 302

    assert list(servers.users.values()) == ["chosen"]


def test_name_in_use_on_jellyfin_is_explained(client, session, servers):
    _invite(session, servers, "INUSE1", "jellyfin")
    servers.users["9" * 32] = "Viewer"

    page = _signup(client, "INUSE1", "viewer").get_data(as_text=True)

    assert "already exists on Jellyfin" in page
    assert ("POST", "/Users/New") not in servers.calls


def test_admin_password_rules_are_unchanged():
    from app.forms.admin import _password_validators

    assert any(getattr(rule, "min", None) == 8 for rule in _password_validators)


# ─── Settings that are off unless asked for ─────────────────────────────────


def test_layout_and_import_are_opt_in(client, session, servers, monkeypatch):
    monkeypatch.delenv("WIZARR_JELLYFIN_TEMPLATE_USER_ID")
    monkeypatch.delenv("WIZARR_IMPORT_JELLYFIN_TO_SEERR")
    _invite(session, servers, "OPTIN1", "jellyfin")

    assert _signup(client, "OPTIN1", "viewer").status_code == 302

    time.sleep(0.2)
    paths = {path.split("/")[1] for _, path in servers.calls}
    assert paths <= {"Users", "Library"}


def test_seerr_connection_test(session, servers):
    from app.services.companions.overseerr import OverseerrClient

    _invite(session, servers, "SEERR1", "jellyfin")
    connection = Connection.query.one()
    assert OverseerrClient().test_connection(connection)["status"] == "success"

    servers.fail.add(("GET", "/api/v1/user"))
    assert OverseerrClient().test_connection(connection)["status"] == "error"


def test_seerr_must_confirm_the_import(session, servers):
    from app.services.fork_signup import import_into_seerr

    connection = Connection(url=servers.url, api_key="key")
    import_into_seerr(connection, "c" * 32)
    import_into_seerr(connection, "c" * 32)  # safe to repeat

    servers.fail.add(("GET", "/api/v1/user/jellyfin/"))
    with pytest.raises(RuntimeError):
        import_into_seerr(connection, "d" * 32)

    servers.fail.clear()
    servers.seerr_link = "e" * 32  # another account with this name or email
    with pytest.raises(RuntimeError, match="did not confirm"):
        import_into_seerr(connection, "d" * 32)


# ─── API ────────────────────────────────────────────────────────────────────


def test_public_url_makes_full_links(app):
    from app.blueprints.api.api_routes import _generate_invitation_url

    app.config["WIZARR_PUBLIC_URL"] = "https://invites.example/"
    try:
        with app.test_request_context("/"):
            assert _generate_invitation_url("ABC123") == (
                "https://invites.example/j/ABC123"
            )
    finally:
        app.config["WIZARR_PUBLIC_URL"] = ""


def test_api_keeps_a_user_that_the_server_could_not_delete(session, servers):
    from app.blueprints.api.api_routes import UserResource

    invitation = _invite(session, servers, "DELETE", "jellyfin")
    user = User(
        token="b" * 32,
        username="viewer",
        email="",
        code="DELETE",
        server_id=invitation.servers[0].id,
    )
    session.add(user)
    session.commit()
    user_id = user.id
    servers.fail.add(("DELETE", "/Users/"))
    delete = UserResource.delete.__wrapped__

    assert delete(UserResource(), user_id)[1] == 502
    assert session.get(User, user_id) is not None

    servers.fail.clear()
    assert "message" in delete(UserResource(), user_id)
    assert session.get(User, user_id) is None


@pytest.mark.parametrize("mixed", [False, True])
@pytest.mark.parametrize("no_threads", [False, True])
def test_a_late_failure_never_undoes_a_finished_account(
    client, session, servers, monkeypatch, mixed, no_threads
):
    from types import SimpleNamespace

    from app.services import fork_signup

    def fail(*_args, **_kwargs):
        raise RuntimeError("late")

    types = (PLEX, "jellyfin") if mixed else ("jellyfin",)
    invitation = _invite(session, servers, "LATE01", *types)
    if mixed:
        _after_plex(client, session, invitation)
    if no_threads:
        monkeypatch.setattr(fork_signup, "threading", SimpleNamespace(Thread=fail))
    else:
        monkeypatch.setattr(fork_signup, "copy_home_layout", fail)
    if mixed:
        response = client.post("/j/LATE01/password", data={})
    else:
        response = _signup(client, "LATE01", "viewer")

    if no_threads:  # an extra that cannot start is no reason to refuse the guest
        assert response.status_code == 302
    assert list(servers.users.values()) == ["viewer"]
    jellyfin = invitation.servers[-1].id
    assert User.query.filter_by(username="viewer", server_id=jellyfin).count() == 1


def test_api_refuses_libraries_that_do_not_exist(app, client, session, servers):
    """Such an invitation would open every library instead of the chosen ones."""
    import hashlib

    from app.models import AdminAccount, ApiKey

    server, other = _server(servers, "jellyfin"), _server(servers, "emby")
    server.verified = True
    library = Library(name="movies", external_id="movies", server=server)
    elsewhere = Library(name="shows", external_id="shows", server=other)
    owner = AdminAccount(username="owner", password_hash="x")
    key = ApiKey(name="t", key_hash=hashlib.sha256(b"key").hexdigest())
    key.created_by = owner
    session.add_all([server, other, library, elsewhere, owner, key])
    session.commit()

    def create(*library_ids):
        body = {"server_ids": [server.id], "library_ids": list(library_ids)}
        reply = client.post("/api/invitations", json=body, headers={"X-API-Key": "key"})
        return reply.status_code

    assert create(library.id) == 201
    assert create(999) == 400
    assert create(library.id, elsewhere.id) == 400
    assert create() == 201
    assert Invitation.query.count() == 2


def test_api_lists_invitations_with_a_fixed_number_of_queries(client, session, servers):
    from sqlalchemy import event

    from app.blueprints.api.api_routes import InvitationsListResource
    from app.extensions import db

    listing = InvitationsListResource.get.__wrapped__.__wrapped__
    queries = []

    def count_queries():
        session.expire_all()
        queries.clear()
        assert listing(InvitationsListResource())["count"] == Invitation.query.count()
        return len(queries)

    def remember(*args):
        queries.append(args[2])

    first = _invite(session, servers, "QUERY0", "jellyfin", seerr=False)
    event.listen(db.engine, "before_cursor_execute", remember)
    try:
        with client.application.test_request_context("/"):
            few = count_queries()
            for number in range(1, 20):
                invitation = Invitation(code=f"QUERY{number}", used=False)
                invitation.servers.append(first.servers[0])
                session.add(invitation)
            session.commit()
            assert count_queries() <= few + 1
    finally:
        event.remove(db.engine, "before_cursor_execute", remember)
