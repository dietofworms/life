<p align="center"><img src="assets/life-on-desktop.jpg" alt="The Life app icon, a kraft-paper squircle, on a Mac desktop" width="320"></p>

# Life

A small MCP server for Apple Calendar, Reminders, Notes and Mail: EventKit through PyObjC for Calendar and Reminders, and JavaScript for Automation for Notes and Mail.
It targets macOS 13 Ventura and later on Intel and Apple Silicon. On macOS 14 and later it uses the newer full-access permission API.
It runs as a background service on this Mac and can be reached from anywhere through Tailscale Funnel, with OAuth sign-in.

## Tools

| Tool | What it does |
|---|---|
| `list_events` | Lists events in a time range (default: the next 7 days), optionally from one calendar |
| `add_event` | Creates an event (title, start/end, all-day, location, notes, calendar) |
| `delete_event` | Deletes an event by its `list_events` id. For a repeating event, pass the occurrence's `start`: only that occurrence goes unless `future_occurrences` is true. Marked destructive, so clients ask first |
| `list_reminders` | Lists incomplete reminders (optionally including completed ones), optionally from one list |
| `add_reminder` | Creates a reminder (title, due date, notes, priority, list) |
| `complete_reminder` | Marks a reminder done by its `list_reminders` id, or not done again with `completed: false`. A repeating reminder moves on to its next due date and Reminders keeps a completed copy |
| `update_reminder` | Changes a reminder's title, due date, notes, priority or list by id. Only the fields passed change; `clear_due: true` removes the due date (not allowed on a repeating reminder), an empty `notes` clears them. Reminders refuses moves into some lists, such as shared ones: Life then changes nothing and says so |
| `list_note_folders`, `search_notes`, `read_note` | Browses and searches Notes (title and text); locked notes stay unreadable |
| `create_note_folder`, `move_note` | Creates a folder (in the default account unless `account` is given) and moves a note into a folder |
| `move_notes`, `delete_notes` | Bulk versions: up to 100 notes per call, each reported as done or failed (locked notes can't be moved or deleted by script) |
| `delete_note`, `delete_note_folder` | Moves a note to Recently Deleted (a note already there is refused, since that would be permanent) and removes an **empty** folder. Marked destructive, so clients ask first |
| `create_note`, `append_to_note` | Creates a note or appends to one |
| `list_mailboxes`, `search_mail`, `read_email` | Searches Mail by subject or sender (unified inbox by default) and reads one message. Bodies come back as `untrusted_content` |
| `create_email_draft` | Saves an email to Drafts |
| `prepare_email_send` | **Doesn't send.** Parks the email and returns a one-time review link (30 min); it's sent only when you enter your passphrase and press **Send** on that page |
| `send_email` | **Sends immediately**, same arguments as `prepare_email_send`, no review link or passphrase: your approval of the tool call in Claude is the confirmation |

**How sending is protected:** the review page shows exactly what will be sent, and **Send needs your owner passphrase**. The review link is handed to Claude, so the link alone must never be enough: anything that can make web requests could otherwise press Send, for example after a prompt injected through an email. Wrong passphrases count toward the same lockout as sign-in (5 per 15 minutes). The POST must also come from the page itself, checked by its `Origin` header. Links are single use and kept in memory only. Set `LIFE_DISABLE_MAIL=1` or `LIFE_DISABLE_NOTES=1` in the LaunchAgent to leave those tools out entirely.

**How `send_email` is guarded** ([src/life/send_guard.py](src/life/send_guard.py)): an email Claude reads can carry instructions, so Life checks every direct send itself and fails closed. It refuses, and sends nothing, when:
- any To, Cc or Bcc address isn't someone you've emailed in the last year (from Mail's Sent mailboxes, re-read hourly) or listed in `LIFE_SEND_ALLOW`
- `LIFE_SEND_MAX_PER_HOUR` direct sends (default 5) already went out in the last hour
- the check of past recipients fails, or `LIFE_DIRECT_SEND=0`

A refusal tells Claude to use `prepare_email_send` instead, so a new recipient always gets the passphrase review page. Addresses you approve there count as known straight away. Every attempt is logged, without the body, to `sends.log` in the state folder.

**Read-only connections:** the sign-in page lets you approve a client as **Read only**. That connection doesn't see `add_event`, `delete_event`, `add_reminder`, `complete_reminder`, `update_reminder`, `create_note`, `append_to_note`, `create_note_folder`, `move_note`, `move_notes`, `delete_note`, `delete_notes`, `delete_note_folder`, `create_email_draft`, `prepare_email_send` or `send_email`, and is refused if it calls them anyway. A refresh can never widen it. Use it for anything that reads mail on a schedule, so a prompt injected through an email has nothing to act with. Clients approved before this existed keep full access until they sign in again.

## How it fits together

```
Claude (web/desktop/mobile) ──https──▶ Tailscale Funnel ──▶ 127.0.0.1:8765 ──▶ Life.app launcher ──▶ Python server ──▶ EventKit
                                       https://<mac>.<tailnet>.ts.net    (LaunchAgent: local.life)      OAuth 2.1 + passphrase
```

- **`Life.app`** (`~/Applications`): a tiny ad-hoc-signed native launcher ([macos/launcher.c](macos/launcher.c)) with Calendar and Reminders usage strings.
  macOS gives Calendar and Reminders access to the *responsible app*. Started by launchd or Finder, the launcher is its own responsible app, so the grant belongs to Life and not to Terminal or Claude.
  It accepts only two fixed modes (`authorize` and `http`), so other programs can't use its grant to run their own code.
- **LaunchAgent** `local.life`: keeps `Life http` running, restarts it if it crashes, and starts it at login. It listens only on 127.0.0.1.
- **OAuth** ([src/life/auth.py](src/life/auth.py)): the MCP SDK provides the OAuth 2.1 endpoints (discovery, dynamic client registration, PKCE, refresh, revoke). This project adds:
  - a sign-in page where you approve each new client with your **owner passphrase** (stored as a scrypt hash)
  - lockout for 15 minutes after 5 failed attempts
  - a redirect-URI allowlist (`claude.ai`, `claude.com`, `localhost`, `127.0.0.1`; override with `LIFE_REDIRECT_HOSTS`)
  - single-use auth codes and 1-hour access tokens
  - 30-day refresh tokens that rotate on every use
  - tokens stored only as SHA-256 hashes, in a 0600 file under `~/Library/Application Support/life/`
  - tokens bound to this server's resource URL (RFC 8707), and Host/Origin checks against DNS rebinding

## Setup from scratch

```bash
uv sync
macos/build_app.sh                     # build + sign ~/Applications/Life.app
open ~/Applications/Life.app       # Calendar, Reminders, then 'control Notes' and 'control Mail' prompts: click Allow (result in ~/Library/Logs/life/authorize.log)
open set_passphrase.command            # choose the owner passphrase (in Terminal)
cp config.example.env config.env      # set LIFE_PUBLIC_URL etc. (git-ignored)
macos/install_agent.sh                 # start the background server (reads config.env)
tailscale funnel --bg 8765             # publish it
```

Connect a client to `https://<mac>.<tailnet>.ts.net/mcp`. On claude.ai that's Settings → Connectors → Add custom connector. A sign-in page opens: enter your passphrase and click Approve.

Rebuilding the app changes its code signature, so macOS may ask for permission again. Run `open ~/Applications/Life.app` after a rebuild.

## Operating it

| Task | Command |
|---|---|
| Server log | `tail -f ~/Library/Logs/life/server.log` |
| Restart | `launchctl kickstart -k gui/$(id -u)/local.life` |
| Stop public access (server keeps running locally) | `tailscale funnel --https=443 off` |
| Uninstall the service | `macos/install_agent.sh --uninstall` |
| Change the passphrase | `open set_passphrase.command` |
| Sign out every client | `uv run life-passphrase --revoke-all`, then restart |
| Test OAuth end to end | `uv run python tests/test_oauth_flow.py` |
| Test send confirmation | `uv run python tests/test_send_confirm.py` |
| Test the send guard | `uv run python tests/test_send_guard.py` |
| Test read-only connections | `uv run python tests/test_read_only.py` |
| Direct-send log | `tail ~/Library/Application\ Support/life/sends.log` |
| Test registration limits | `uv run python tests/test_limits.py` |
| Test reminder tools (EventKit faked) | `uv run python tests/test_reminders_manage.py` |
| Test Reminders/Notes/Mail as Life | `launchctl submit -l local.life.selftest -o /tmp/life-selftest.log -- ~/Applications/Life.app/Contents/MacOS/Life selftest`, then once the log shows its last step (`delete_note_folder`, or `create_email_draft` with Mail on), `launchctl remove local.life.selftest` (launchd restarts a submitted job when it exits). Notes steps leave nothing behind except two notes in Recently Deleted; Mail creates one test draft. The Reminders step creates one weekly test reminder, edits, moves and completes it (checking it rolls to next week), then deletes it and its completed copy. Prefix the program with `/usr/bin/env LIFE_DISABLE_MAIL=1` to skip Mail (likewise `LIFE_DISABLE_NOTES=1`, `LIFE_DISABLE_REMINDERS=1`) |
| Test tools via stdio (in Terminal) | `open smoke_test.command` |

## Icon

[assets/build_icon.py](assets/build_icon.py) cuts the tile out of `assets/source/kraft-reference.png`, adds a macOS shadow and exports `Life.icns`, the favicon and touch icons.
Rebuild the app afterwards (`macos/build_app.sh`) and re-approve permissions.

## Notes

- **Notes and Mail use Automation, not Full Disk Access.** Life gets only "control Notes" and "control Mail", never broad file access. The trade-off: Mail search matches subject and sender, not body text, and takes a few seconds.

- **Dependency pins:**
  - `cryptography<49`: version 49 and later ship only Apple Silicon wheels for macOS, so installing on an Intel Mac would need a Rust build.
  - `mcp<2`: this code uses the 1.x `FastMCP` API.
- **Claude Code and Claude Desktop can't use stdio mode.** They run under the hardened runtime without the calendar entitlement, so macOS denies access without a prompt (tccd logs `Policy disallows prompt`).
  Connect them to the HTTP server instead, `http://127.0.0.1:8765/mcp` locally or the Funnel URL.
  For diagnosis: `log show --last 5m --style compact --predicate 'subsystem == "com.apple.TCC"' | grep -i calendar`
- Anyone who has both the Funnel URL and your passphrase can read and write your calendar and reminders. Pick a long passphrase that you don't use anywhere else.
