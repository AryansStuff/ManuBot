# Robotics Shop Slack Bot

A Slack bot for managing raw-material inventory and cut-list requests in a robotics manufacturing shop. Free to run — uses SQLite for storage and the `qrcode` library for QR generation.

## Files

| File | What it does |
|---|---|
| `bot.py` | Command handlers + Slack event routing. |
| `config.py` | **Edit this** — prefix, designer/manufacturer/admin user IDs, material list, locations. |
| `db.py` | SQLite persistence (creates `robotics_bot.db` on first run). |
| `inventory.py` | Cut-list allocator. |
| `codes.py` | Generates short codes like `ALU-260519-7A2F`. |
| `requirements.txt` | Python deps. |

## Setup

### 1. Create the Slack app

1. Go to https://api.slack.com/apps → **Create New App** → **From scratch**.
2. **Socket Mode** → enable it. Generate an **App-Level Token** with `connections:write` scope. Save it as `SLACK_APP_TOKEN` (starts with `xapp-`).
3. **OAuth & Permissions** → add these **Bot Token Scopes**:
   - `chat:write` — post messages
   - `chat:write.public` — post in channels without joining
   - `im:write` — open/post in DMs
   - `im:history` — needed for reaction events in DMs
   - `channels:history`, `groups:history`, `mpim:history` — listen in channels
   - `files:write` — upload QR PNGs
   - `files:read` — read attached drawings
   - `reactions:read` — detect ✅ on request DMs
4. **Event Subscriptions** → enable, subscribe to:
   - `message.channels`, `message.groups`, `message.im`, `message.mpim`
   - `reaction_added`
5. **Install to Workspace**. Copy the **Bot User OAuth Token** (`xoxb-…`) as `SLACK_BOT_TOKEN`.

### 2. Local setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export SLACK_BOT_TOKEN=xoxb-…
export SLACK_APP_TOKEN=xapp-…
```

### 3. Edit `config.py`

Add the Slack user IDs of your designers, manufacturers, and admins. To get a user ID: open their Slack profile → **⋯** → **Copy member ID**.

### 4. Run

```bash
python bot.py
```

The bot will create `robotics_bot.db` in the working directory on first run.

## Commands

(Prefix is `!` by default — change `PREFIX` in `config.py`.)

```
!add <material> <length> <y/n>             # add 1 piece of stock
!add <qty> <material> <length> <y/n>       # bulk add
!request <len/part> <y/n> <qty> <material> # designer-only, attach a drawing
!finish <req_code> <cubby>                 # mark a request done
!edit <req_code> field=val ...             # designer edits an open request
!cancel <req_code>                         # designer cancels an open request
!undo                                      # undo your most recent add
!inventory [material]                      # list stock
!requests                                  # list open requests
!help
```

### Examples

```
!add aluminum 96 y
!add 30 aluminum_2x1 48 y
!request 12 y 8 aluminum   ← attach a drawing PNG/JPG to this message
!finish REQ-260519-9B41 C
!edit REQ-260519-9B41 quantity=10 length=14
!cancel REQ-260519-9B41
!undo
```

## How the cut-list works

When a designer requests *N* parts of length *L* in material *M*:

1. The bot pulls every available (non-reserved, non-consumed) piece of *M*.
2. If a factory edge is required, only factory-edged pieces qualify. If not required, the bot prefers non-factory-edged pieces (saving factory edges for jobs that need them).
3. Pieces are sorted shortest-first.
4. For each piece, it cuts `floor(piece_length / L)` parts — but never more than the remaining quantity needed.
5. It stops as soon as the request is filled.

Allocated stock is **reserved** until the request is finished or cancelled. On finish, those pieces are marked `consumed` and disappear from inventory. On cancel/edit, they’re released.

## Safety features

- **Unknown command**: tells the user, doesn’t crash.
- **Wrong argument count / non-numeric numbers / bad y/n**: friendly error with usage hint.
- **Unknown material**: warns but proceeds (so you can correct later).
- **`!undo`**: removes the codes from the most recent `!add` *only if* none have been reserved or consumed.
- **Stock under-supply**: a request that can’t be fully covered still gets logged, and both designer and manufacturers see a warning with how many parts are uncovered.
- **Designer-only ops**: `!request`, `!edit`, `!cancel` enforce the role; admins can override.
- **Reaction-as-finish**: a ✅ on a request DM prompts the manufacturer to send `!finish <code> <cubby>` so we capture the cubby.
- **Already-finished guards**: can’t finish, cancel, or edit a finished request.

## Notes / things you might want to tweak

- **Persistence**: SQLite file (`robotics_bot.db`). Back this up.
- **QR codes** encode the stock or request code as plain text. Any QR scanner shows the code.
- **Drawings**: stored as Slack file URLs — survive as long as the file does on Slack. For permanence, swap in S3 or local disk.
- **CNC area-based requests**: not implemented separately — you can use `length_per_part` as “area per part” if your material is stored as area, but I'd recommend a separate `!request_area` command if this matters. Easy to add following the same pattern as `cmd_request`.
- **Threading**: manufacturer reply notifications post in-thread to the original DM so finished/cancelled/edit notes don't spam the DM list.
