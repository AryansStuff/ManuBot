"""
  !add <material> <length> <factory_edge y/n> [qty]
  !request <length_per_part> <factory_edge y/n> <quantity> <material>
       (attach a part drawing as an image with the same message)
  !finish <part_code> <cubby>
  !cancel <request_code>            (designer who created it, or admin)
  !edit <request_code> <field>=<value> ...   (designer only)
  !undo                              (undo your last add — safety net)
  !inventory [material]              (list stock)
  !requests                          (list open requests)
  !help
"""

import os
import io
import re
import logging
from datetime import datetime

import qrcode
from slack_bolt import App
from slack_bolt.adapter.socket_mode import SocketModeHandler

import config
import db
import inventory
import codes
import roles

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("robotics-bot")

app = App(token=os.environ["SLACK_BOT_TOKEN"])

PREFIX = config.PREFIX


def is_designer(user_id: str) -> bool:
    return roles.is_designer(user_id) or roles.is_admin(user_id)


def is_manufacturer(user_id: str) -> bool:
    return roles.is_manufacturer(user_id) or roles.is_admin(user_id)


def is_admin(user_id: str) -> bool:
    return roles.is_admin(user_id)


def normalize_material(name: str) -> str:
    """Lowercase, collapse internal whitespace to single underscore.
    'Aluminum 2x1' and 'aluminum_2x1' both -> 'aluminum_2x1'."""
    return "_".join(name.lower().split())


_MENTION_RE = re.compile(r"^<@([UW][A-Z0-9]+)(\|[^>]*)?>$")


def parse_user_mention(token: str):
    """Accept either a Slack mention `<@U07ABC123>` or a raw ID `U07ABC123`.
    Returns the user ID, or None if it doesn't look like either."""
    m = _MENTION_RE.match(token.strip())
    if m:
        return m.group(1)
    t = token.strip()
    if re.fullmatch(r"[UW][A-Z0-9]{6,}", t):
        return t
    return None


def parse_yn(token: str) -> bool:
    """Parse y/n/yes/no/true/false into a bool. Raises ValueError on garbage."""
    t = token.strip().lower()
    if t in ("y", "yes", "true", "t", "1"):
        return True
    if t in ("n", "no", "false", "f", "0"):
        return False
    raise ValueError(f"expected y/n, got {token!r}")


def parse_number(token: str, name: str) -> float:
    try:
        return float(token)
    except ValueError:
        raise ValueError(f"{name} must be a number, got {token!r}")


def parse_int(token: str, name: str) -> int:
    try:
        v = int(token)
        if v <= 0:
            raise ValueError
        return v
    except ValueError:
        raise ValueError(f"{name} must be a positive integer, got {token!r}")


def dm(client, user_id: str, text: str = "", **kwargs):
    """Open a DM channel with a user and post a message."""
    resp = client.conversations_open(users=user_id)
    channel = resp["channel"]["id"]
    return client.chat_postMessage(channel=channel, text=text, **kwargs)


def dm_with_qr(client, user_id: str, code: str, caption: str):
    """DM a user a caption and an attached QR-code PNG for `code`."""
    png_bytes = make_qr_png(code)
    resp = client.conversations_open(users=user_id)
    channel = resp["channel"]["id"]
    client.files_upload_v2(
        channel=channel,
        filename=f"{code}.png",
        title=f"QR for {code}",
        initial_comment=caption,
        content=png_bytes,
    )


def make_qr_png(value: str) -> bytes:
    img = qrcode.make(value)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def material_location(material: str) -> str:
    return config.MATERIAL_LOCATIONS.get(
        normalize_material(material), config.DEFAULT_LOCATION
    )


def err(say, msg: str, usage: str = ""):
    text = f":warning: {msg}"
    if usage:
        text += f"\n*Usage:* `{usage}`"
    say(text)

@app.message(re.compile(rf"^{re.escape(PREFIX)}\s*(\S+)(.*)$", re.DOTALL))
def on_prefixed(message, say, client, context):
    if message.get("subtype") in ("bot_message", "message_changed", "message_deleted"):
        return
    if message.get("bot_id"):
        return

    user_id = message["user"]
    match = context["matches"]
    cmd = match[0].lower()
    rest = match[1].strip()

    handlers = {
        "add": cmd_add,
        "request": cmd_request,
        "finish": cmd_finish,
        "cancel": cmd_cancel,
        "edit": cmd_edit,
        "undo": cmd_undo,
        "inventory": cmd_inventory,
        "requests": cmd_requests,
        "role": cmd_role,
        "help": cmd_help,
    }
    handler = handlers.get(cmd)
    if handler is None:
        err(say, f"unknown command `{cmd}`. Try `{PREFIX}help`.")
        return

    try:
        handler(user_id=user_id, args=rest, message=message, say=say, client=client)
    except ValueError as e:
        err(say, str(e))
    except Exception as e:
        log.exception("handler crashed")
        err(say, f"internal error: {e}")


def cmd_add(user_id, args, message, say, client):
    """
    !add <material...> <length> <y/n>          -> add 1 piece
    !add <qty> <material...> <length> <y/n>    -> bulk add `qty` pieces

    Material name can be multiple words (e.g. "aluminum 2x1") — they
    get joined with underscores internally.

    Examples:
        !add aluminum 96 y
        !add aluminum 2x1 96 y
        !add 30 aluminum 2x1 96 y
    """
    usage = (
        f"`{PREFIX}add <material...> <length> <y/n>`           (one piece)\n"
        f"`{PREFIX}add <qty> <material...> <length> <y/n>`     (bulk)\n"
        f"Examples:\n"
        f"  `{PREFIX}add aluminum 2x1 20 y`         → 1 piece\n"
        f"  `{PREFIX}add 4 aluminum 2x1 20 y`       → 4 pieces"
    )
    tokens = args.split()
    if len(tokens) < 3:
        return err(say, "wrong number of arguments.", usage)

    if (len(tokens) >= 4
            and tokens[-1].isdigit()
            and tokens[-2].lower() in ("y", "n", "yes", "no")):
        suggested = " ".join([tokens[-1]] + tokens[:-1])
        return err(
            say,
            f"looks like you put the quantity LAST. Quantity goes first.\n"
            f"Try: `{PREFIX}add {suggested}`",
            usage,
        )

    fe_s = tokens[-1]
    length_s = tokens[-2]
    factory_edge = parse_yn(fe_s)
    length = parse_number(length_s, "length")
    if length <= 0:
        return err(say, "length must be positive.", usage)

    middle = tokens[:-2]
    if not middle:
        return err(say, "missing material name.", usage)

    if len(middle) >= 2 and middle[0].isdigit():
        qty = parse_int(middle[0], "quantity")
        material_tokens = middle[1:]
    else:
        qty = 1
        material_tokens = middle

    material = normalize_material(" ".join(material_tokens))

    if material not in config.KNOWN_MATERIALS:
        say(
            f":information_source: `{material}` is not in the known materials list "
            f"({', '.join(config.KNOWN_MATERIALS)}). Adding anyway."
        )

    added_codes = []
    for _ in range(qty):
        code = codes.new_stock_code(material)
        db.add_stock(
            code=code,
            material=material,
            length=length,
            factory_edge=factory_edge,
            added_by=user_id,
        )
        added_codes.append(code)

    db.record_last_add(user_id, added_codes)

    location = material_location(material)
    say(
        f":white_check_mark: Added *{qty}* × `{material}` "
        f"({length}\" long, factory_edge={factory_edge}) to inventory. "
        f"Codes sent in DM. Place in *{location}*."
    )

    if qty == 1:
        code = added_codes[0]
        dm_with_qr(
            client,
            user_id,
            code,
            caption=(
                f"*Stock added:* `{code}`\n"
                f"Material: `{material}`  Length: `{length}\"`  "
                f"Factory edge: `{factory_edge}`\n"
                f"Place in: *{location}*"
            ),
        )
    else:
        dm(
            client,
            user_id,
            text=(
                f"*Bulk stock added:* {qty} × `{material}` "
                f"({length}\", factory_edge={factory_edge}).\n"
                f"Place all in: *{location}*\n"
                f"Codes:\n"
                + "\n".join(f"• `{c}`" for c in added_codes)
                + f"\n\nQR codes for each follow. Type `{PREFIX}undo` "
                f"within a few minutes if this was wrong."
            ),
        )
        for code in added_codes:
            dm_with_qr(client, user_id, code, caption=f"QR for `{code}`")

def cmd_undo(user_id, args, message, say, client):
    codes_to_remove = db.pop_last_add(user_id)
    if not codes_to_remove:
        return err(say, "nothing to undo (no recent add found for you).")

    blocked = db.find_used_codes(codes_to_remove)
    if blocked:
        db.record_last_add(user_id, codes_to_remove)
        return err(
            say,
            f"can't undo — these pieces are already reserved/used: "
            f"{', '.join('`'+c+'`' for c in blocked)}.",
        )

    db.delete_stock(codes_to_remove)
    say(f":leftwards_arrow_with_hook: Undid last add: {len(codes_to_remove)} piece(s) removed.")

def cmd_request(user_id, args, message, say, client):
    """
    !request <length_per_part> <factory_edge y/n> <quantity> <material...>

    Attach a part drawing as an image to the same Slack message.
    Material can be multi-word (e.g. "aluminum 2x1").
    """
    usage = (f"{PREFIX}request <length_per_part> <factory_edge y/n> <quantity> "
             f"<material...>  (attach a part drawing)")
    if not is_designer(user_id):
        return err(say, "only designers may submit requests.")

    tokens = args.split()
    if len(tokens) < 4:
        return err(say, "wrong number of arguments.", usage)

    length_per_part = parse_number(tokens[0], "length per part")
    needs_factory_edge = parse_yn(tokens[1])
    quantity = parse_int(tokens[2], "quantity")
    material = normalize_material(" ".join(tokens[3:]))

    if length_per_part <= 0:
        return err(say, "length per part must be positive.")

    drawing_file = None
    for f in message.get("files", []) or []:
        if f.get("mimetype", "").startswith("image/"):
            drawing_file = f
            break
    if drawing_file is None:
        say(
            ":information_source: No drawing image attached to your request. "
            "Manufacturers will be told the drawing was not supplied."
        )

    allocation, remaining = inventory.allocate_for_request(
        material=material,
        length_per_part=length_per_part,
        needs_factory_edge=needs_factory_edge,
        quantity=quantity,
    )

    if remaining > 0 and not allocation:
        msg = (
            f"no stock of `{material}` long enough ({length_per_part}\", "
            f"factory_edge={needs_factory_edge}) to make any of these "
            f"{quantity} parts. Order or add stock first."
        )
        err(say, msg)
        try:
            dm(
                client,
                user_id,
                text=(
                    f":no_entry: *Your request couldn't be allocated.*\n"
                    f"Material: `{material}`  Per-part: `{length_per_part}\"`  "
                    f"Factory edge: `{needs_factory_edge}`  Qty: `{quantity}`\n"
                    f"Reason: no available stock of `{material}` is long enough "
                    f"(or factory-edged) to make any of these parts.\n"
                    f"Order or add stock, then re-submit with `{PREFIX}request`."
                ),
            )
        except Exception:
            log.exception("failed to DM designer about empty allocation")
        return

    req_code = codes.new_request_code()
    location = material_location(material)
    db.create_request(
        code=req_code,
        designer=user_id,
        material=material,
        length_per_part=length_per_part,
        needs_factory_edge=needs_factory_edge,
        quantity=quantity,
        drawing_file_id=(drawing_file or {}).get("id"),
        drawing_url=(drawing_file or {}).get("url_private"),
        allocation=allocation,
    )

    alloc_lines = "\n".join(
        f"  • `{a['stock_code']}` ({a['stock_length']}\", "
        f"fe={a['factory_edge']}) — cut *{a['parts_from_this']}* part(s)"
        for a in allocation
    )
    summary = (
        f":hammer_and_wrench: Request *{req_code}* logged.\n"
        f"Material: `{material}`  Per-part length: `{length_per_part}\"`  "
        f"Factory edge required: `{needs_factory_edge}`  Qty: `{quantity}`\n"
        f"Allocated from stock:\n{alloc_lines or '  (none)'}"
    )
    if remaining > 0:
        summary += (
            f"\n:warning: Stock only covers *{quantity - remaining}* of *{quantity}*. "
            f"Remaining *{remaining}* could not be allocated."
        )
    say(summary)

    if remaining > 0:
        try:
            dm(
                client,
                user_id,
                text=(
                    f":warning: *Heads up — your request `{req_code}` is short on stock.*\n"
                    f"Requested: *{quantity}* × `{material}` "
                    f"({length_per_part}\", factory_edge={needs_factory_edge}).\n"
                    f"Allocated: *{quantity - remaining}*.\n"
                    f"Still uncovered: *{remaining}*.\n"
                    f"The request is open and the allocated parts will still be cut. "
                    f"Add more stock with `{PREFIX}add` or edit the quantity with "
                    f"`{PREFIX}edit {req_code} quantity=<n>`."
                ),
            )
        except Exception:
            log.exception("failed to DM designer about partial allocation")

    manuf_text = (
        f"*New request:* `{req_code}`\n"
        f"From: <@{user_id}>\n"
        f"Material: `{material}`  Per-part: `{length_per_part}\"`  "
        f"Factory edge: `{needs_factory_edge}`  Qty: `{quantity}`\n"
        f"Stock location: *{location}*\n"
        f"Cut plan:\n{alloc_lines or '  (none — escalate to designer)'}\n"
        + (f"Drawing: {drawing_file['url_private']}\n" if drawing_file else "(no drawing attached)\n")
        + (f":warning: Only {quantity - remaining}/{quantity} can be cut from current stock.\n" if remaining > 0 else "")
        + f"React :white_check_mark: when finished, or run "
          f"`{PREFIX}finish {req_code} <cubby>` to close it out."
    )

    for m_user in roles.manufacturers():
        try:
            posted = dm_with_request_artifacts(
                client, m_user, req_code, manuf_text, drawing_file
            )
            db.record_request_dm(
                req_code, m_user, posted["channel"], posted["ts"]
            )
        except Exception as e:
            log.exception("failed to DM manufacturer %s", m_user)


def dm_with_request_artifacts(client, user_id, req_code, text, drawing_file):
    """DM the manufacturer the request text + a QR code for the request.
    Returns the chat.postMessage response (so we can capture ts)."""
    resp = client.conversations_open(users=user_id)
    channel = resp["channel"]["id"]
    main = client.chat_postMessage(channel=channel, text=text)
    png = make_qr_png(req_code)
    client.files_upload_v2(
        channel=channel,
        filename=f"{req_code}.png",
        title=f"QR for request {req_code}",
        initial_comment=f"Scan to look up request `{req_code}`.",
        content=png,
    )
    return main

def cmd_finish(user_id, args, message, say, client):
    """
    !finish <request_code> <cubby>
    """
    usage = f"{PREFIX}finish <request_code> <cubby>"
    tokens = args.split()
    if len(tokens) != 2:
        return err(say, "wrong number of arguments.", usage)

    req_code, cubby = tokens
    req = db.get_request(req_code)
    if req is None:
        return err(say, f"no such request `{req_code}`.")
    if req["status"] == "finished":
        return err(
            say,
            f"request `{req_code}` was already finished by <@{req['finished_by']}> "
            f"and is in cubby *{req['cubby']}*.",
        )

    db.finish_request(req_code, finished_by=user_id, cubby=cubby)
    db.consume_allocation(req_code)

    say(f":package: Marked `{req_code}` finished, sitting in cubby *{cubby}*.")

    try:
        dm(
            client,
            req["designer"],
            text=(
                f":package: Your request *{req_code}* is *done*!\n"
                f"Picked up by <@{user_id}> and placed in cubby *{cubby}*."
            ),
        )
    except Exception:
        log.exception("failed to DM designer")

    for m_user, ch, ts in db.get_request_dms(req_code):
        if m_user == user_id:
            continue
        try:
            client.chat_postMessage(
                channel=ch,
                thread_ts=ts,
                text=f":white_check_mark: <@{user_id}> finished `{req_code}` (cubby *{cubby}*).",
            )
        except Exception:
            log.exception("failed to notify manufacturer %s", m_user)

@app.event("reaction_added")
def on_reaction(event, client):
    if event.get("reaction") not in ("white_check_mark", "heavy_check_mark", "ballot_box_with_check"):
        return
    item = event.get("item", {})
    if item.get("type") != "message":
        return
    ch, ts = item.get("channel"), item.get("ts")
    if not ch or not ts:
        return
    req_code = db.find_request_by_dm(ch, ts)
    if not req_code:
        return
    user_id = event["user"]
    req = db.get_request(req_code)
    if req is None or req["status"] == "finished":
        return
    try:
        dm(
            client,
            user_id,
            text=(
                f":wave: You checkmarked request `{req_code}`. "
                f"To finish it, please run:\n"
                f"`{PREFIX}finish {req_code} <cubby>`"
            ),
        )
    except Exception:
        log.exception("failed to DM manufacturer about cubby")

def cmd_cancel(user_id, args, message, say, client):
    usage = f"{PREFIX}cancel <request_code>"
    tokens = args.split()
    if len(tokens) != 1:
        return err(say, "wrong number of arguments.", usage)
    req_code = tokens[0]
    req = db.get_request(req_code)
    if req is None:
        return err(say, f"no such request `{req_code}`.")
    if not (user_id == req["designer"] or is_admin(user_id)):
        return err(say, "only the designer who created this request (or an admin) can cancel it.")
    if req["status"] == "finished":
        return err(say, f"can't cancel — `{req_code}` is already finished.")
    db.cancel_request(req_code)
    say(f":x: Cancelled request `{req_code}`. Allocated stock released.")

    for m_user, ch, ts in db.get_request_dms(req_code):
        try:
            client.chat_postMessage(
                channel=ch,
                thread_ts=ts,
                text=f":x: Request `{req_code}` was cancelled by <@{user_id}>.",
            )
        except Exception:
            pass


def cmd_edit(user_id, args, message, say, client):
    """
    !edit <request_code> field=value [field=value ...]
    Editable fields: length, factory_edge, quantity
    """
    usage = f"{PREFIX}edit <request_code> length=<n> factory_edge=<y/n> quantity=<n>"
    tokens = args.split()
    if len(tokens) < 2:
        return err(say, "need a request code and at least one field=value.", usage)
    req_code = tokens[0]
    req = db.get_request(req_code)
    if req is None:
        return err(say, f"no such request `{req_code}`.")
    if not (user_id == req["designer"] or is_admin(user_id)):
        return err(say, "only the designer who created this request (or an admin) can edit it.")
    if req["status"] == "finished":
        return err(say, f"can't edit — `{req_code}` is already finished.")

    updates = {}
    for tok in tokens[1:]:
        if "=" not in tok:
            return err(say, f"bad field spec {tok!r}, expected key=value.", usage)
        key, value = tok.split("=", 1)
        key = key.strip().lower()
        if key in ("length", "length_per_part"):
            updates["length_per_part"] = parse_number(value, "length")
        elif key in ("factory_edge", "fe"):
            updates["needs_factory_edge"] = parse_yn(value)
        elif key in ("quantity", "qty"):
            updates["quantity"] = parse_int(value, "quantity")
        else:
            return err(say, f"unknown field `{key}`. Editable: length, factory_edge, quantity.")

    db.release_allocation(req_code)
    new_params = {**req, **updates}
    allocation, remaining = inventory.allocate_for_request(
        material=new_params["material"],
        length_per_part=new_params["length_per_part"],
        needs_factory_edge=new_params["needs_factory_edge"],
        quantity=new_params["quantity"],
    )
    db.update_request(req_code, updates, allocation)

    alloc_lines = "\n".join(
        f"  • `{a['stock_code']}` ({a['stock_length']}\", fe={a['factory_edge']}) "
        f"— cut *{a['parts_from_this']}*"
        for a in allocation
    )
    say(
        f":pencil2: Updated `{req_code}`. New cut plan:\n{alloc_lines or '  (none)'}\n"
        + (f":warning: {remaining} part(s) still uncovered by stock.\n" if remaining > 0 else "")
    )

    if remaining > 0:
        try:
            dm(
                client,
                req["designer"],
                text=(
                    f":warning: *Your edited request `{req_code}` is short on stock.*\n"
                    f"After edit: *{new_params['quantity']}* × `{new_params['material']}` "
                    f"({new_params['length_per_part']}\", "
                    f"factory_edge={bool(new_params['needs_factory_edge'])}).\n"
                    f"Allocated: *{new_params['quantity'] - remaining}*.\n"
                    f"Still uncovered: *{remaining}*.\n"
                    f"Add more stock with `{PREFIX}add` or lower the quantity."
                ),
            )
        except Exception:
            log.exception("failed to DM designer about partial allocation after edit")

    for m_user, ch, ts in db.get_request_dms(req_code):
        try:
            client.chat_postMessage(
                channel=ch,
                thread_ts=ts,
                text=(
                    f":pencil2: `{req_code}` was edited by <@{user_id}>. "
                    f"New cut plan:\n{alloc_lines or '  (none)'}"
                ),
            )
        except Exception:
            pass

def cmd_inventory(user_id, args, message, say, client):
    tokens = args.split()
    material_filter = normalize_material(" ".join(tokens)) if tokens else None
    rows = db.list_stock(material_filter)
    if not rows:
        return say("inventory is empty.")
    lines = [
        f"• `{r['code']}` — {r['material']} {r['length']}\" "
        f"(fe={r['factory_edge']}) — "
        f"{'_reserved_' if r['reserved_for'] else 'available'}"
        for r in rows
    ]
    say("*Inventory*\n" + "\n".join(lines))


def cmd_requests(user_id, args, message, say, client):
    rows = db.list_open_requests()
    if not rows:
        return say("no open requests.")
    lines = [
        f"• `{r['code']}` — {r['quantity']} × {r['material']} "
        f"({r['length_per_part']}\", fe={r['needs_factory_edge']}) "
        f"— designer <@{r['designer']}>"
        for r in rows
    ]
    say("*Open requests*\n" + "\n".join(lines))


def cmd_role(user_id, args, message, say, client):
    """
    Admin-only role management.

    !role add @user designer        # promote
    !role remove @user manufacturer # demote
    !role list                      # show current roles
    """
    usage = (
        f"{PREFIX}role add @user <designer|manufacturer|admin>\n"
        f"{PREFIX}role remove @user <designer|manufacturer|admin>\n"
        f"{PREFIX}role list"
    )
    tokens = args.split()
    if not tokens:
        return err(say, "missing subcommand.", usage)

    sub = tokens[0].lower()

    if sub == "list":
        if not is_admin(user_id):
            return err(say, "only admins can view the role list.")
        all_roles = roles.list_roles()
        lines = []
        for role in ("admin", "designer", "manufacturer"):
            members = all_roles.get(role, set())
            if members:
                pretty = ", ".join(f"<@{u}>" for u in sorted(members))
            else:
                pretty = "_(none)_"
            lines.append(f"*{role}s:* {pretty}")
        return say("\n".join(lines))

    if sub not in ("add", "remove"):
        return err(say, f"unknown subcommand `{sub}`.", usage)

    if not is_admin(user_id):
        return err(say, "only admins can modify roles.")

    if len(tokens) != 3:
        return err(say, "wrong number of arguments.", usage)

    target_token, role_name = tokens[1], tokens[2].lower().rstrip("s")
    target = parse_user_mention(target_token)
    if not target:
        return err(
            say,
            f"can't parse user {target_token!r}. Use an @mention or a "
            f"raw Slack ID like `U07ABC123DE`.",
        )

    try:
        if sub == "add":
            newly = roles.add_role(target, role_name)
            if newly:
                say(f":white_check_mark: <@{target}> is now a *{role_name}*.")

                try:
                    dm(
                        client,
                        target,
                        text=(
                            f":wave: <@{user_id}> gave you the *{role_name}* "
                            f"role in the shop bot. Run `{PREFIX}help` to see "
                            f"what you can do."
                        ),
                    )
                except Exception:
                    log.exception("failed to DM new role-holder")
            else:
                say(f":information_source: <@{target}> already had the *{role_name}* role.")
        else:
            removed = roles.remove_role(target, role_name)
            if removed:
                say(f":wastebasket: Removed *{role_name}* role from <@{target}>.")
            else:
                say(f":information_source: <@{target}> didn't have the *{role_name}* role.")
    except ValueError as e:
        return err(say, str(e), usage)


def cmd_help(user_id, args, message, say, client):
    text = (
        f"*Robotics shop bot — commands* (prefix `{PREFIX}`)\n"
        f"`{PREFIX}add [qty] <material...> <length> <y/n>` — add stock "
        f"(material can be multi-word: `aluminum 2x1`)\n"
        f"`{PREFIX}request <len/part> <y/n> <qty> <material...>` — request parts (attach drawing)\n"
        f"`{PREFIX}finish <req_code> <cubby>` — mark a request done\n"
        f"`{PREFIX}edit <req_code> length=.. factory_edge=.. quantity=..` — designer edit\n"
        f"`{PREFIX}cancel <req_code>` — cancel an open request\n"
        f"`{PREFIX}undo` — undo your most recent add (if nothing's been used)\n"
        f"`{PREFIX}inventory [material]` — list stock\n"
        f"`{PREFIX}requests` — list open requests\n"
    )
    if is_admin(user_id):
        text += (
            f"\n*Admin commands*\n"
            f"`{PREFIX}role add @user <designer|manufacturer|admin>`\n"
            f"`{PREFIX}role remove @user <role>`\n"
            f"`{PREFIX}role list`\n"
        )
    say(text)
if __name__ == "__main__":
    db.init()
    roles.init_from_config()
    handler = SocketModeHandler(app, os.environ["SLACK_APP_TOKEN"])
    handler.start()