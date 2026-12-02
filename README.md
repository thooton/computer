# computer

## Sign in to Antigravity automatically

On the Linux computer where you are already signed in, copy the **full** GNOME
Keyring / Secret Service entry to a GitHub Codespaces **user** secret. The
access/refresh-token-only export is not the format the app expects.

```bash
set -o pipefail
secret-tool lookup service gemini username antigravity \
  | gh secret set ANTIGRAVITY_KEYRING_JSON --user --repos thooton/computer
```

Use your own `OWNER/REPO` if running from a fork. If `gh` lacks the `codespace`
scope, run `gh auth refresh -h github.com -s codespace` first. You can also set
`ANTIGRAVITY_KEYRING_JSON` at [Codespaces user secrets](https://github.com/settings/codespaces)
and restrict it to the selected repository. Do not paste the JSON into a command
line, a repository file, or a Docker build argument.

Push these workstation changes and rebuild an existing Codespace once to install
the keyring helper. After adding or replacing the secret, stop and start the
Codespace to pick up the new value. Open **Google Antigravity** from the noVNC
menu. For `agy` from a terminal, run `with-antigravity-keyring agy` (the noVNC
CLI shortcut does this automatically).

On startup the bootstrap seeds an in-memory GNOME Keyring if the secret is
present. It will not overwrite credentials that Antigravity has already refreshed
in the running container. Without the secret, manual sign-in is unchanged. If
Google revokes the refresh token, sign in again locally and update the secret.

Codespaces exposes user secrets to processes in that Codespace. Only grant this
secret to a repository you trust to run code, and keep the forwarded noVNC and
VNC ports private.
