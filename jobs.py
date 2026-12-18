"""Microjob system: tasks, advertiser deposits, task withdrawals (Mini App API + admin buttons)."""
import os, re, time, base64, asyncio, datetime as dt
from aiohttp import web
from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from telegram.ext import CommandHandler, CallbackQueryHandler

B = None  # the running bot module
MIN_REWARD = 5_000
# 👑 Premium profile gallery. ✔ Verified is only the badge next to the name; every animation below is Premium-only.
FX = {"shimmer", "glow", "pulse", "rainbow", "fire", "sparkle", "ice", "galaxy", "hearts", "lightning", "matrix", "royal",
      "aurora", "sunset", "ocean", "neonpink", "glitch", "gold", "toxic", "diamond"}  # 20 animated name effects
FRAMES = {"spin", "aura", "fire", "neon", "orbit", "ice", "galaxy", "royal"}  # 8 animated avatar frames


def money(x):
    v = float(x)
    if not 0 < v <= 10_000:
        raise ValueError("Invalid amount")
    return int(round(v * B.U))


REASONS = ["Screenshot is not clear", "Wrong or fake screenshot", "Task was not completed",
           "Duplicate / already used proof", "Does not follow the task rules"]


def day_start():
    """Start of today in Bangladesh time (UTC+6), as a UTC datetime."""
    n = B.now() + dt.timedelta(hours=6)
    return n.replace(hour=0, minute=0, second=0, microsecond=0) - dt.timedelta(hours=6)


def today():
    return (B.now() + dt.timedelta(hours=6)).strftime("%Y-%m-%d")


PERMS = ["rq", "wd", "jb", "ch", "us", "st", "dp"]  # dp = approve deposits; review proofs · pay withdrawals · jobs · channels · members · referral settings
DEFAULT_BRAND = "#2481cc"
SKINS = {"plus", "clean", "ios", "glass", "royal", "android"}
# Seven premium colours for seven days (Mon..Sun). Only the owner can change them.
DEFAULT_WEEK = [
    {"c": "#5a2a86", "n": "Belladonna Purple", "m": "focus & ambition"},
    {"c": "#0b5b3d", "n": "Racing Green", "m": "growth & balance"},
    {"c": "#0f4aa8", "n": "Salamanca Blue", "m": "trust & clarity"},
    {"c": "#d4af37", "n": "Champagne Gold", "m": "energy & optimism"},
    {"c": "#d40511", "n": "Rosso Corsa", "m": "passion & celebration"},
    {"c": "#ff7a00", "n": "Papaya Spark", "m": "creativity & fun"},
    {"c": "#2e5a73", "n": "Pacific Blue", "m": "calm & renewal"},
]


def theme_for(s):
    """Colour + style everybody sees. Set ONLY by the owner (fixed colour, or the 7-day rotation)."""
    skin = s.get("skin") if s.get("skin") in SKINS else "plus"
    if s.get("brand_mode", "fixed") == "daily":
        w = s.get("week")
        if not (isinstance(w, list) and len(w) == 7):
            w = DEFAULT_WEEK
        i = (B.now() + dt.timedelta(hours=6)).weekday()
        return {"brand": w[i]["c"], "bname": w[i]["n"], "bmood": w[i].get("m", ""), "skin": skin}
    b = s.get("brand", DEFAULT_BRAND)
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", str(b)):
        b = DEFAULT_BRAND
    return {"brand": b, "bname": "", "bmood": "", "skin": skin}


def perms_of(s, uid):
    """What an admin may do. Owner: everything. Admins added before permissions existed keep full admin powers."""
    if uid == B.OWNER_ID:
        return set(PERMS)
    if uid not in B.ADMIN_IDS:
        return set()
    p = s.get("perms", {}).get(str(uid))
    return set(PERMS) - {"dp"} if p is None else {x for x in p if x in PERMS}


def is_new(j):
    try:
        return B.now() - j["at"].replace(tzinfo=dt.timezone.utc) < dt.timedelta(hours=24)
    except Exception:
        return False


def review_kb(key):
    return B.IM([[B.IB("✅ Approve", callback_data=f"m:{key}:1"), B.IB("❌ Reject", callback_data=f"m:{key}:0")]])


def reason_kb(key):
    rows = [[B.IB(r, callback_data=f"mr:{key}:{i}")] for i, r in enumerate(REASONS)]
    rows.append([B.IB("◀️ Back", callback_data=f"mb:{key}")])
    return B.IM(rows)


async def alert(bot, text, key, photo=None):
    kb = review_kb(key)
    for a in B.ADMIN_IDS:
        try:
            if photo:
                await bot.send_photo(a, photo, caption=text[:1000], reply_markup=kb)
            else:
                await bot.send_message(a, text, reply_markup=kb)
        except Exception as e:
            B.log.warning("alert %s: %s", a, e)


_ping = {}


async def ping_admins(bot, text, perm="rq"):
    """One short heads-up for admins who hold this permission (at most every 5 minutes); the work happens inside the app."""
    if time.time() - _ping.get(perm, 0) < 300:
        return
    _ping[perm] = time.time()
    s = await B.S()
    for a in list(B.ADMIN_IDS):
        if perm in perms_of(s, a):
            await B.safe_send(bot, a, text, reply_markup=B.task_kb())


async def announce_job(bot, owner, title, reward):
    """Tell every active member about a new job (background task, paced to stay under Telegram limits)."""
    if not (await B.S()).get("notify", True):
        return
    ids = [x["_id"] async for x in B.db.users.find(
        {"verified": True, "banned": False, "device_dup": False, "_id": {"$ne": owner}}, {"_id": 1})]
    text = f"🆕 New task available!\n\n{title}\n💰 Reward: {B.usd(reward)}\n\nTap Task to start."
    kb, n = B.task_kb(), 0
    for uid in ids:
        if await B.safe_send(bot, uid, text, reply_markup=kb):
            n += 1
        await asyncio.sleep(0.05)
    B.log_event(bot, f"📣 New job alert sent to {n} users: {title}")


_dash = {"t": 0, "v": None}


async def dashboard():
    """Owner/admin overview. Cached 20 seconds so opening the app does not hammer the database."""
    if _dash["v"] and time.time() - _dash["t"] < 20:
        return _dash["v"]
    db = B.db

    async def total(col, match, field):
        r = await col.aggregate([{"$match": match}, {"$group": {"_id": None, "t": {"$sum": field}}}]).to_list(1)
        return r[0]["t"] if r else 0
    owed = (await total(db.users, {"earn": {"$gt": 0}}, "$earn") + await total(db.referrals, {"status": "credited"}, "$amount")
            + await total(db.withdrawals, {"status": "pending"}, "$amount"))
    start = day_start()
    _dash["v"] = {"users": await db.users.count_documents({}), "verified": await db.users.count_documents({"verified": True}),
                  "jobs_today": await db.jobs.count_documents({"at": {"$gte": start}}),
                  "done_today": await db.subs.count_documents({"at": {"$gte": start}, "status": "approved"}),
                  "owed": owed / B.U, "paid": (await B.S(True)).get("paid_out", 0) / B.U}
    _dash["t"] = time.time()
    return _dash["v"]


async def act(bot, u, d):
    db, uid, a, s = B.db, u["_id"], d.get("action"), await B.S()
    OWN = uid == B.OWNER_ID  # the owner has no limits, cooldowns or join checks
    admin = "jb" in perms_of(s, uid) and (uid == B.OWNER_ID or uid not in s["disabled_admins"])
    if a.startswith("x_"):
        import ext
        return await ext.act(bot, u, a, d)
    if a == "refwithdraw":
        wallet = str(d.get("wallet", "")).strip()
        if not (wallet.isdigit() and 6 <= len(wallet) <= 15):
            return "Enter a valid Binance Pay ID"
        await db.users.update_one({"_id": uid}, {"$set": {"wallet": wallet}})
        return await B.withdraw(bot, {**u, "wallet": wallet})
    if a == "start":  # only people who are NOT yet members can earn from a join task
        j = await db.jobs.find_one({"_id": ObjectId(d["job"]), "type": "tg", "status": "active"})
        if not j:
            return "Task not available"
        key = f"{j['_id']}:{uid}"
        if await db.starts.find_one({"_id": key}):
            return ""
        if not OWN and await member(bot, j["chat"], uid):
            return "You are already in this channel, so this task does not count"
        await db.starts.update_one({"_id": key}, {"$set": {"at": B.now()}}, upsert=True)
        return ""
    if a == "submit":
        j = await db.jobs.find_one({"_id": ObjectId(d["job"]), "status": "active", "left": {"$gt": 0}})
        if not j or (j["owner"] == uid and not OWN):
            return "Task not available"
        key, proof, photo = f"{j['_id']}:{uid}", str(d.get("proof", ""))[:300].strip(), None
        if j["type"] == "tg":
            if not OWN and not await db.starts.find_one({"_id": key}):
                return "Tap Open first, then join"
            if not OWN and not await member(bot, j["chat"], uid):
                return "Join the channel first"
        else:
            if d.get("image"):
                photo = base64.b64decode(d["image"].split(",")[-1])
            if not photo:
                return "Attach a screenshot as proof"
        if await db.subs.find_one({"_id": key}):
            return "You already did this task"
        if not (await db.jobs.update_one({"_id": j["_id"], "status": "active", "left": {"$gt": 0}}, {"$inc": {"left": -1}})).modified_count:
            return "Task is full"
        try:
            await db.subs.insert_one({"_id": key, "job": j["_id"], "uid": uid, "status": "pending", "chat": j["chat"], "at": B.now(),
                                      **({"img": photo, "has_img": True} if photo else {})})
        except DuplicateKeyError:
            await db.jobs.update_one({"_id": j["_id"]}, {"$inc": {"left": 1}})
            return "You already did this task"
        if j["type"] == "tg":
            await review(bot, "s", key, True)
            return "✅ Reward added"
        B.spawn(ping_admins(bot, "🧾 New task proofs are waiting for review.\nTap Task → Admin → Review."))
        return "Sent for review"
    if a == "request":
        text = str(d.get("text", "")).strip()[:600]
        if len(text) < 10:
            return "Describe the job you want (channel/link, quantity, budget)"
        since = B.now() - dt.timedelta(minutes=10)
        if not OWN and u.get("req_at") and u["req_at"].replace(tzinfo=dt.timezone.utc) > since:
            return "Your request was already sent. Please wait 10 minutes."
        await db.requests.insert_one({"uid": uid, "name": u.get("name"), "username": u.get("username"), "text": text,
                                      "status": "new", "at": B.now()})
        await db.users.update_one({"_id": uid}, {"$set": {"req_at": B.now()}})
        B.spawn(ping_admins(bot, "📣 New job request.\nTap Task → Admin → Jobs.", "jb"))
        return "✅ Sent. The owner will message you."
    if a == "create":
        if not admin:
            return "Only the owner and admins can post jobs"
        kind, title = d.get("type"), str(d.get("title", "")).strip()[:80]
        url, chat = str(d.get("url", "")).strip(), None
        reward, slots = money(d.get("reward")), int(d.get("slots", 0))
        if not title or kind not in ("tg", "link") or (reward < MIN_REWARD and not OWN) or not 0 < slots <= (10**9 if OWN else 1_000_000):
            return f"Check the title, reward (min {B.usd(MIN_REWARD)}) and quantity"
        if kind == "tg":
            name = "@" + url.rstrip("/").split("/")[-1].lstrip("@")
            c = await bot.get_chat(name)
            if not OWN and (await bot.get_chat_member(c.id, bot.id)).status != "administrator":
                return "Add the bot as admin in your channel first"
            chat, url = c.id, f"https://t.me/{c.username}"
        elif not url.startswith("https://"):
            return "Link must start with https://"
        free, price = True, reward
        jid = ObjectId()
        status = "active"
        await db.jobs.insert_one({"_id": jid, "owner": uid, "free": free, "type": kind, "title": title, "url": url, "chat": chat,
                                  "reward": reward, "price": price, "left": slots, "status": status, "at": B.now()})
        B.spawn(announce_job(bot, uid, title, reward))
        return "✅ Job is live"
    if a == "cancel":
        import ext
        msg = await ext.stop(u, d.get("job"), admin)
        if msg:
            return msg
        q = {"_id": ObjectId(d["job"]), "status": {"$in": ["active", "review", "paused"]}}
        if not admin:
            q["owner"] = uid
        j = await db.jobs.find_one_and_update(q, {"$set": {"status": "off"}})
        if j and not j["free"]:
            await db.users.update_one({"_id": j["owner"]}, {"$inc": {"dep": j["left"] * j["price"]}})
        return "Cancelled, unused money refunded" if j else "Not found"
    if a == "withdraw":
        await clawback(bot, uid)
        u = await db.users.find_one({"_id": uid})
        wallet, amt = str(d.get("wallet", "")).strip(), u.get("earn", 0)
        if not (wallet.isdigit() and 6 <= len(wallet) <= 15):
            return "Enter a valid Binance Pay ID"
        if amt <= 0 or (amt < s["minwd"] and not OWN):
            return f"Minimum withdrawal is {B.usd(s['minwd'])}"
        if not (await db.users.update_one({"_id": uid, "earn": amt}, {"$inc": {"earn": -amt}, "$set": {"wallet": wallet}})).modified_count:
            return "Please try again"
        wid = ObjectId()
        await db.withdrawals.insert_one({"_id": wid, "uid": uid, "amount": amt, "wallet": wallet, "kind": "task", "status": "pending", "created": B.now()})
        await B.notify_admins(bot, f"💸 Task withdrawal\nUser: {uid}\nAmount: {B.usd(amt)}\nPay ID: {wallet}\n\nPay it with Binance Pay, then mark it Paid in Task → Admin → Review.", reply_markup=B.task_kb())
        return "✅ Withdrawal requested"
    if a == "buybadge":  # paid from task earnings: only Verified is sold
        if d.get("tier") != "v":
            return "This badge is not available right now"
        pv, pp = s.get("badge_v", 500_000), s.get("badge_p", 2_000_000)
        lvl, cur = {"v": 1, "p": 2}.get(d.get("tier")), u.get("badge", 0)
        if not lvl:
            return "Invalid badge"
        if cur >= lvl:
            return "You already have this badge or a higher one"
        cost = (pv, pp)[lvl - 1] - ((pv, pp)[cur - 1] if cur else 0)
        if cost <= 0:
            return "This badge is not available right now"
        q = {"_id": uid, "earn": {"$gte": cost}, "badge": {"$in": [0, None]} if cur == 0 else cur}
        if not (await db.users.update_one(q, {"$inc": {"earn": -cost}, "$set": {"badge": lvl}})).modified_count:
            return f"Not enough task earnings. You need {B.usd(cost)}"
        await db.settings.update_one({"_id": "main"}, {"$inc": {"badge_sales": cost}})
        return "👑 Premium badge activated!" if lvl == 2 else "✔ Verified badge activated!"
    if a == "profile":  # 👑 Premium only: tagline, title, ring colour, app colour, 20 name animations, 8 avatar frames
        if not OWN and (u.get("badge") or 0) < 2:
            return "👑 Premium is needed to customise your profile"
        clean = lambda x, n: re.sub(r"[<>&\"'`\\]", "", re.sub(r"\s+", " ", str(x))).strip()[:n]
        tag, title = clean(d.get("tag", ""), 40), clean(d.get("title", ""), 14)
        ring, mine = str(d.get("ring", "")).lower(), str(d.get("mycolor", "")).lower()
        if not OWN:  # colours belong to the owner only
            ring = mine = ""
        fx, frame = str(d.get("fx", "")).lower(), str(d.get("frame", "")).lower()
        hexok = lambda c: bool(re.fullmatch(r"#[0-9a-f]{6}", c))
        if (ring and not hexok(ring)) or (mine and not hexok(mine)):
            return "Invalid colour"
        if (fx and fx not in FX) or (frame and frame not in FRAMES):
            return "Invalid animation"
        sets, unsets = {}, {}
        for k, val in (("tag", tag), ("title", title), ("ring", ring), ("mycolor", mine), ("fx", fx), ("frame", frame)):
            (sets if val else unsets)[k] = val if val else ""
        upd = {**({"$set": sets} if sets else {}), **({"$unset": unsets} if unsets else {})}
        await db.users.update_one({"_id": uid}, upd)
        return "✅ Your profile is updated"
    if a == "cpic":  # 👑 Premium: own profile picture / GIF from the phone gallery
        if not OWN and (u.get("badge") or 0) < 2:
            return "👑 Premium is needed to upload your own picture"
        img = str(d.get("img", ""))
        if not img:
            await db.users.update_one({"_id": uid}, {"$unset": {"cpic": ""}})
            return "✅ Picture removed"
        if len(img) > 200_000 or not re.fullmatch(r"data:image/(jpeg|png|gif|webp);base64,[A-Za-z0-9+/=]+", img):
            return "Use a JPG, PNG, GIF or WebP picture under 150 KB"
        await db.users.update_one({"_id": uid}, {"$set": {"cpic": img}})
        return "✅ Picture saved"
    if a == "checkin":
        bonus = s.get("checkin", 0)
        if bonus <= 0:
            return "Daily bonus is not available right now"
        r = await db.users.update_one({"_id": uid, "checkin": {"$ne": today()}}, {"$set": {"checkin": today()}, "$inc": {"earn": bonus}})
        return f"🎁 {B.usd(bonus)} added to your task earnings!" if r.modified_count else "You already checked in today. Come back tomorrow!"
    return ""


async def member(bot, chat, uid):
    m = await bot.get_chat_member(chat, uid)
    return m.status in ("member", "administrator", "creator") or (m.status == "restricted" and m.is_member)


async def clawback(bot, uid):
    """Take back rewards for channels left within 30 days and refund the advertiser."""
    db = B.db
    q = {"uid": uid, "status": "approved", "chat": {"$ne": None}, "at": {"$gt": B.now() - dt.timedelta(days=30)}}
    async for x in db.subs.find(q):
        try:
            if await member(bot, x["chat"], uid):
                continue
        except Exception as e:  # cannot check → never punish
            B.log.warning("clawback check: %s", e)
            continue
        if not (await db.subs.update_one({"_id": x["_id"], "status": "approved"}, {"$set": {"status": "revoked"}})).modified_count:
            continue
        j = await db.jobs.find_one({"_id": x["job"]})
        if not j:
            continue
        await db.users.update_one({"_id": uid}, {"$inc": {"earn": -j["reward"]}})
        if not j["free"]:
            await db.users.update_one({"_id": j["owner"]}, {"$inc": {"dep": j["price"]}})
        await B.safe_send(bot, uid, f"⚠️ {B.usd(j['reward'])} removed: you left the channel for “{j['title']}”.")


async def review(bot, kind, key, ok, reason=None):
    db = B.db
    col = {"s": db.subs, "j": db.jobs, "d": db.deposits}[kind]
    _id = ObjectId(key) if kind == "j" else key
    old = "review" if kind == "j" else "pending"
    new = (("active" if kind == "j" else "approved") if ok else "rejected")
    upd = {"status": new}
    if reason and not ok:
        upd["reason"] = reason
    x = await col.find_one_and_update({"_id": _id, "status": old}, {"$set": upd, **({"$unset": {"img": ""}} if kind == "s" else {})})
    if not x:
        return False
    if kind == "d":
        who, msg = x["uid"], "Deposit"
        if ok:
            await db.users.update_one({"_id": who}, {"$inc": {"dep": x["amount"]}})
    elif kind == "j":
        who, msg = x["owner"], "Job"
        if not ok and not x["free"]:
            await db.users.update_one({"_id": who}, {"$inc": {"dep": x["left"] * x["price"]}})
    else:
        who = x["uid"]
        j = await db.jobs.find_one({"_id": x["job"]}) or {"_id": None, "title": "Task", "reward": 0, "status": "off", "free": True}
        msg = f"Task “{j['title']}”"
        if ok:
            await db.users.update_one({"_id": who}, {"$inc": {"earn": j["reward"]}})
        elif j["status"] == "active":
            await db.jobs.update_one({"_id": j["_id"]}, {"$inc": {"left": 1}})
        elif not j["free"]:
            await db.users.update_one({"_id": j["owner"]}, {"$inc": {"dep": j["price"]}})
    tail = f"\nReason: {reason}" if reason and not ok else ""
    await B.safe_send(bot, who, f"{msg} {'approved ✅' if ok else 'rejected ❌'}{tail}")
    return True


async def admin_ok(q):
    uid, s = q.from_user.id, await B.S()
    if not B.is_admin(uid) or (uid != B.OWNER_ID and uid in s["disabled_admins"]):
        await q.answer("Not allowed", show_alert=True)
        return False
    return True


async def finish(q, note):
    """Show the result on the admin's message and remove its buttons."""
    note = f"\n\n➡️ {note} — {q.from_user.first_name}"
    try:
        if q.message.photo:
            await q.edit_message_caption((q.message.caption or "")[:900] + note)
        else:
            await q.edit_message_text((q.message.text or "") + note)
    except Exception:
        try:
            await q.edit_message_reply_markup(None)
        except Exception:
            pass


async def on_review(update, ctx):
    q = update.callback_query
    if not await admin_ok(q):
        return
    _, kind, rest = q.data.split(":", 2)
    key, ok = rest.rsplit(":", 1)
    if kind == "s" and ok == "0":  # rejecting a proof → ask for the reason first
        await q.answer()
        try:
            return await q.edit_message_reply_markup(reason_kb(key))
        except Exception:
            return
    done = await review(ctx.bot, kind, key, ok == "1")
    await q.answer("Done" if done else "Already processed")
    await finish(q, "✅ Approved" if ok == "1" else "❌ Rejected")


async def on_reason(update, ctx):
    q = update.callback_query
    if not await admin_ok(q):
        return
    key, i = q.data[3:].rsplit(":", 1)
    try:
        reason = REASONS[int(i)]
    except (ValueError, IndexError):
        return await q.answer("Invalid", show_alert=True)
    done = await review(ctx.bot, "s", key, False, reason)
    await q.answer("Rejected" if done else "Already processed")
    await finish(q, f"❌ Rejected — {reason}")


async def on_back(update, ctx):
    q = update.callback_query
    if not await admin_ok(q):
        return
    await q.answer()
    try:
        await q.edit_message_reply_markup(review_kb(q.data[3:]))
    except Exception:
        pass


def setter(key, conv):
    async def f(update, ctx):
        if update.effective_user.id != B.OWNER_ID:
            return
        try:
            v = conv(ctx.args[0])
        except Exception:
            return await update.message.reply_text("Invalid value")
        await B.set_s(**{key: v})
        await update.message.reply_text("✅ Saved")
    return f


def percent(x):
    v = int(x)
    if not 0 <= v <= 500:
        raise ValueError
    return v


async def msg_cmd(update, ctx):
    if update.effective_user.id != B.OWNER_ID:
        return
    parts = update.message.text.split(maxsplit=2)
    if len(parts) < 3 or not parts[1].isdigit():
        return await update.message.reply_text("Usage: /msg user_id message")
    sent = await B.safe_send(ctx.bot, int(parts[1]), "💬 Message from the owner:\n" + parts[2])
    await update.message.reply_text("✅ Sent" if sent else "❌ Not delivered")


def bonus_amount(x):
    v = float(x)
    if not 0 <= v <= 10:
        raise ValueError
    return int(round(v * B.U))


def flag(x):
    return {"on": True, "1": True, "off": False, "0": False}[x.lower()]


async def setbadge(update, ctx):
    """Owner: /setbadge 0.5 2  → Verified price, Premium price (USDT)."""
    if update.effective_user.id != B.OWNER_ID:
        return
    try:
        v, p = bonus_amount(ctx.args[0]), bonus_amount(ctx.args[1])
    except Exception:
        return await update.message.reply_text("Usage: /setbadge 0.5 2  (Verified price, Premium price)")
    await B.set_s(badge_v=v, badge_p=p)
    await update.message.reply_text(f"✅ Verified {B.usd(v)} | Premium {B.usd(p)}")


def register(app):
    import ext
    ext.register(app)
    app.add_handler(CommandHandler("setbadge", setbadge))
    app.add_handler(CommandHandler("msg", msg_cmd))
    app.add_handler(CallbackQueryHandler(on_review, pattern=r"^m:[sjd]:.+:[01]$"))
    app.add_handler(CallbackQueryHandler(on_reason, pattern=r"^mr:.+:\d$"))
    app.add_handler(CallbackQueryHandler(on_back, pattern=r"^mb:.+$"))
    app.add_handler(CommandHandler("setpayid", setter("payid", lambda x: str(int(x)))))
    app.add_handler(CommandHandler("setfee", setter("fee", percent)))
    app.add_handler(CommandHandler("setsupport", setter("support", lambda x: x.lstrip("@"))))
    app.add_handler(CommandHandler("setminwd", setter("minwd", money)))
    app.add_handler(CommandHandler("setcheckin", setter("checkin", bonus_amount)))
    app.add_handler(CommandHandler("setnotify", setter("notify", flag)))


async def avatar(bot, uid):
    """Profile photo as a data URL (the Telegram file link would expose the bot token)."""
    try:
        p = await bot.get_user_profile_photos(uid, limit=1)
        if not p.photos:
            return ""
        f = await p.photos[0][min(1, len(p.photos[0]) - 1)].get_file()
        return "data:image/jpeg;base64," + base64.b64encode(await f.download_as_bytearray()).decode()
    except Exception as e:
        B.log.warning("avatar: %s", e)
        return ""


async def history(uid):
    db, rows = B.db, []
    async for x in db.subs.find({"uid": uid}).sort("at", -1).limit(10):
        j = await db.jobs.find_one({"_id": x["job"]}) or {}
        rows.append((x["at"], j.get("title", "Task"), j.get("reward", 0), x["status"]))
    async for x in db.deposits.find({"uid": uid}).sort("at", -1).limit(10):
        rows.append((x["at"], "Deposit", x["amount"], x["status"]))
    async for x in db.withdrawals.find({"uid": uid}).sort("created", -1).limit(10):
        rows.append((x["created"], "Withdrawal", x["amount"], x["status"]))
    rows.sort(key=lambda r: r[0], reverse=True)
    return [{"date": r[0].strftime("%d %b %Y"), "title": r[1], "amount": r[2] / B.U, "status": r[3]} for r in rows[:15]]


async def extras(uid):
    return [{"name": (x.get("name") or "User").split()[0], "refs": x["refs"], "badge": x.get("badge", 0), "title": x.get("title", "") if x.get("badge") == 2 else "", "fx": x.get("fx", "") if x.get("badge") == 2 else ""}
            async for x in B.db.users.find({"refs": {"$gt": 0}, "banned": False}).sort("refs", -1).limit(10)]


async def api(request):
    ctx = {"theme": {"brand": DEFAULT_BRAND, "skin": "plus"}}

    def out(msg="", **kw):
        return web.json_response({"msg": msg, **ctx["theme"], **kw})
    try:
        d = await request.json()
        ctx["theme"] = theme_for(await B.S())  # colour + style even on early replies
        t = B.check_init_data(str(d.get("initData", "")))
        u = t and await B.db.users.find_one({"_id": int(t["id"])})
        bot = request.app["ptb"].bot
        if not u:
            return out("Send /start to the bot first.")
        nm = " ".join(x for x in (t.get("first_name"), t.get("last_name")) if x) or u.get("name")
        if t.get("username") != u.get("username") or nm != u.get("name"):  # keep @username fresh (admins are found by it)
            await B.db.users.update_one({"_id": u["_id"]}, {"$set": {"username": t.get("username"), "name": nm}})
            u = {**u, "username": t.get("username"), "name": nm}
        if u["_id"] == B.OWNER_ID:  # owner: every feature unlocked, always (Premium 👑, verified, never blocked)
            fix = {k: v for k, v in {"badge": 2, "verified": True, "banned": False, "device_dup": False, "dev_ok": True}.items() if u.get(k) != v}
            if fix:
                await B.db.users.update_one({"_id": u["_id"]}, {"$set": fix})
                u = {**u, **fix}
        if u.get("refs", 0) >= B.REF_VERIFIED and (u.get("badge") or 0) < (2 if u["refs"] >= B.REF_PREMIUM else 1):
            await B.milestone(bot, u["_id"])  # free badge earned by inviting friends
        ctx["theme"] = theme_for(await B.S())  # today's colour, shown to everyone
        if u.get("banned") or u.get("device_dup"):
            return out("This account is not eligible.")
        miss = await B.missing_channels(bot, u["_id"])
        if miss:
            return out(need="join", channels=[{"title": c.get("title") or "Channel", "link": c["link"]} for c in miss])
        if not u.get("verified"):
            return out(need="verify")
        if not (u.get("dev_ok") or u.get("lid")):  # silent one-account-per-device check (first app open only)
            lid, fp = str(d.get("lid", "")), str(d.get("fp", ""))
            if not (16 <= len(lid) <= 64 and lid.isalnum()):
                return out("Device check failed. Please close and reopen the app.")
            if not (len(fp) == 64 and fp.isalnum()):
                fp = ""
            if not await B.register_device(bot, u, lid, fp):
                return out(B.NO_BONUS)
        if str(d.get("action", "")).startswith("a_"):  # owner/admin panel (members can never reach it)
            if not B.is_admin(u["_id"]):
                return out("Not allowed")
            msg, kw = await B.panel.handle(bot, u, d)
            ctx["theme"] = theme_for(await B.S(True))
            return out(msg, **kw)
        msg = await act(bot, u, d)
        pic = (await B.panel.photos(bot, [u["_id"]]))[u["_id"]] if d.get("action") == "home" else ""
        uid, s, db = u["_id"], await B.S(), B.db
        u = await db.users.find_one({"_id": uid})
        top = await extras(uid)
        done = [x["job"] async for x in db.subs.find({"uid": uid}, {"job": 1})]

        def view(j):
            return {"id": str(j["_id"]), "type": j["type"], "title": j["title"], "url": j["url"], "reward": j["reward"] / B.U, "left": j["left"], "status": j["status"], "new": is_new(j)}
        jobs = [view(j) async for j in db.jobs.find({"status": "active", "left": {"$gt": 0}, **({} if uid == B.OWNER_ID else {"owner": {"$ne": uid}}), "_id": {"$nin": done}}).sort("at", -1)]
        import ext
        return out(msg, ext=await ext.data(uid, s, d), top=top, support=s.get("support", ""), pic=pic, history=await history(uid), refs=u.get("refs", 0),
                   refbal=(await B.balance_of(uid))[0] / B.U, link=f"https://t.me/{bot.username}?start=r{uid}", jobs=jobs, earn=u.get("earn", 0) / B.U, dep=u.get("dep", 0) / B.U, wallet=u.get("wallet") or "",
                   payid=s["payid"], fee=s["fee"], minwd=s["minwd"] / B.U, admin=B.is_admin(uid),
                   badge=u.get("badge", 0), rv=B.REF_VERIFIED, rp=B.REF_PREMIUM,
                   prof={k: u.get(k, "") for k in ("tag", "title", "ring", "mycolor", "fx", "frame")}, cpic=u.get("cpic", "") if u.get("badge") == 2 else "", pv=s.get("badge_v", 500_000) / B.U, pp=s.get("badge_p", 2_000_000) / B.U,
                   checkin=s.get("checkin", 0) / B.U, checked=u.get("checkin") == today(),
                   owner=uid == B.OWNER_ID, perms=sorted(perms_of(s, uid)))
    except Exception as e:
        B.log.warning("app api: %s", e)
        return out("Something went wrong. Check your input.")


async def page(request):
    return web.FileResponse(os.path.join(B.HERE, "app.html"), headers={"Cache-Control": "no-store"})


def routes(app):
    app.router.add_get("/app", page)
    app.router.add_post("/api/app", api)
