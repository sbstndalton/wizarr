# sbstndalton's Wizarr fork

This is a community fork of **[wizarrrr/wizarr](https://github.com/wizarrrr/wizarr)**. Wizarr's authors retain credit for the original application. The original [MIT license](LICENSE.md), copyright notice, source history, and upstream documentation are preserved. This fork is independently maintained and is not an official Wizarr release.

## Changes

The signup rules live in `app/services/fork_signup.py`. Upstream's files hold only short calls into it, so upstream merges stay small. The rules are tested in `tests/test_fork_onboarding.py`.

- **Email:** a guest is asked for one only when a server on the invitation needs it (Audiobookshelf, Drop, Komga, RomM) or the invitation makes a directory (LDAP) account. A supplied email is always validated. Guests without an email are told apart by username.
- **Password:** Plex, Jellyfin and Emby accept a blank password, or up to 128 characters without uppercase or number requirements. With any other server or a directory account on the invitation, the password needs 8 characters. It must match its confirmation. Guest reset paths accept 1 to 128 characters. Administrator password requirements are unchanged.
- **Mixed Plex invitations:** the accounts made after the Plex sign-in follow the same rules as all others. They get the invitation's libraries, the Jellyfin home layout and the Seerr import.
- **Libraries:** on Jellyfin, Emby and Audiobookshelf a guest gets the libraries picked on the invitation. Where none is picked for a server, that means every library enabled in Wizarr, and never one that is disabled there. The invite form refuses an opened library picker with nothing ticked in it. The API refuses library IDs that do not exist on the invitation's servers.
- **Names in use:** signup asks Jellyfin and Emby for existing usernames, including accounts missing from Wizarr's list, and explains the conflict.
- **Failed signups:** an account that was only half made is removed again, so it cannot keep the server's default access or block the name. If the server stops answering before that, Wizarr's log names the account to remove by hand. A finished account is never removed.
- **Deleting users through the API** needs the media server to confirm it. When it does not, the local record stays and the API returns an error.
- `/j/INVITECODE?username=Requested.Name` prefills an editable username. The name survives pre-invite wizard redirects and is normalized to the existing username format and length. It never replaces an applicant's posted username.
- Invitation validation, approval, server permissions, and account creation remain in their existing paths. A name in a URL does not grant access.
- Set `WIZARR_PUBLIC_URL=https://your-public-wizarr-host` to return complete invitation links in the API's existing `url` field on creation and listing. Without it, upstream's relative `/j/CODE` response is preserved. The `code` field remains the invitation identifier. A client copying only `code` must use `url` to share a complete link; this fork cannot change a closed-source client's copy button.

The companion [Jellyfin Wizarr Requests plugin](https://github.com/sbstndalton/jellyfin-plugin-wizarr-requests) can collect a name and note, require administrator approval, and create a single-use invitation. Enable its name prefill option when using this fork. Set the public Jellyfin address in Wizarr's media server settings; no server address is embedded in this source.

Optional onboarding integrations:

- `WIZARR_IMPORT_JELLYFIN_TO_SEERR=true` imports the exact newly created Jellyfin identity into a Seerr/Jellyseerr connection mapped to that media server. Configure its URL and API key in Wizarr. Seerr assigns its own default permissions; no admin privileges or signup passwords are sent. Existing identities are verified by Jellyfin ID, so retries do not duplicate them. Name/email collisions are reported for review, never silently linked to an old account.
- `WIZARR_JELLYFIN_TEMPLATE_USER_ID=<Jellyfin user UUID>` copies that user's Apple TV/theme choice, home-row order, and other whitelisted home presentation preferences to new Jellyfin accounts. It copies no credentials, permissions, playback history, or arbitrary custom preferences. Configure Jellyfin Enhanced's own default user settings separately for its per-user features. Both run in the background. A failure is logged and never holds up or undoes the signup.

Omitting email also means that email-based account recovery cannot deliver a message for those accounts. A server administrator can handle recovery. Username query parameters can appear in browser history and proxy logs; do not include passwords or other secrets in them.

## Build and run

Build from this fork's source using its existing Dockerfile:

```sh
git clone https://github.com/sbstndalton/wizarr.git
cd wizarr
docker build --build-arg APP_VERSION=2026.12.0-sbstndalton.1 \
  --build-arg VCS_REF="$(git rev-parse HEAD)" -t wizarr-community:2026.12.0-sbstndalton.1 .
docker run -d --name wizarr -p 5690:5690 \
  -v /path/to/wizarr/database:/data/database \
  -e PUID=1000 -e PGID=1000 --restart unless-stopped \
  wizarr-community:2026.12.0-sbstndalton.1
```

Replace the database path and user/group IDs with your deployment values. For an existing installation, back up the database and configuration, then recreate its container using the fork image while preserving its environment, network, ports, and database mount. Do not run two writers against the same database.

### Published images

Publishing a release in this fork (not a pre-release) builds its image, runs the fork checks on it and pushes it to `ghcr.io/sbstndalton/wizarr` under the release tag and `stable`. The tag must be on `main`, look like `2026.12.0-sbstndalton.1` and match the version in this file. Merging to `main` publishes nothing. A server that follows `stable` can run a release minutes after it is published, so back up first and publish only what you want to run.

## Keep the fork updated

The fork starts from upstream commit `e84918bf69f0fb75f1e49b9178ffae9db723b16e` (upstream application version `2026.10.1`). Its changes are separate commits so Git can merge future upstream changes.

```sh
git remote add upstream https://github.com/wizarrrr/wizarr.git
git fetch upstream --tags
git switch main
git pull --ff-only origin main
git switch -c update-upstream-YYYY-MM-DD
git merge upstream/main
# Resolve conflicts while retaining the changes described above.
docker build -t wizarr-fork-check .
uv run pytest --ignore=tests/e2e
tests/fork-image-check.sh wizarr-fork-check
git push -u origin update-upstream-YYYY-MM-DD
```

If `upstream` already exists, skip the `remote add` command. Open a pull request into this fork's `main` and wait for the fork build/check workflow before merging. GitHub's **Sync fork** button can also merge upstream, but never use **Discard commits**: that removes the custom changes. Conflicts need manual resolution. Review upstream migrations/release notes, choose a new fork release tag, and back up before deploying the rebuilt image.

[Compare this fork with upstream](https://github.com/wizarrrr/wizarr/compare/main...sbstndalton:wizarr:main). Merging an update never deploys it. Only a published release does, and only on a server set up to follow `stable`.

The dedicated **Fork build and onboarding checks** workflow builds the full image and signs a guest up on it against stand-in servers. Upstream publishing/Discord/translation workflows remain in source for easier merges but are disabled in this fork's GitHub settings. Keep them disabled when syncing upstream. This fork publishes only through **Fork release image** (`fork-release.yml`). Agent folders and instruction files are excluded from the current fork source.
