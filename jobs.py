"""Microjob system: tasks, advertiser deposits, task withdrawals (Mini App API + admin buttons)."""
import os, base64, datetime as dt
from aiohttp import web
from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from telegram.ext import CommandHandler, CallbackQueryHandler

B = None  # the running bot module
MIN_REWARD = 5_000


def money(x):
    v = float(x)
    if not 0 < v <= 10_000:
        raise ValueError("Invalid amount")
    return int(round(v * B.U))


async def alert(bot, text, key, photo=None):
    kb = B.IM([[B.IB("✅ Approve", callback_data=f"m:{key}:1"), B.IB("❌ Reject", callback_data=f"m:{key}:0")]])
    for a in B.ADMIN_IDS:
        try:
            if photo:
                await bot.send_photo(a, photo, caption=text[:1000], reply_markup=kb)
            else:
                await bot.send_message(a, text, reply_markup=kb)
        except Exception as e:
            B.log.warning("alert %s: %s", a, e)


async def act(bot, u, d):
    db, uid, a, s = B.db, u["_id"], d.get("action"), await B.S()
    admin = B.is_admin(uid) and (uid == B.OWNER_ID or uid not in s["disabled_admins"])
    if a == "refwithdraw":
        wallet = str(d.get("wallet", "")).strip()
        if not (wallet.isdigit() and 6 <= len(wallet) <= 15):
            return "Enter a valid Binance Pay ID"
        await db.users.update_one({"_id": uid}, {"$set": {"wallet": wallet}})
        return await B.withdraw(bot, {**u, "wallet": wallet})
    if a == "admin":
        if not admin:
            return "Not allowed"
        kind, key, ok = d.get("kind"), str(d.get("id")), bool(d.get("ok"))
        if kind in ("j", "d"):
            return "Done" if await review(bot, kind, key, ok) else "Already processed"
        if not ok:
            return "Rejected" if await B.reject_wd(bot, ObjectId(key), uid, "admin") else "Already processed"
        wd = await db.withdrawals.find_one_and_update({"_id": ObjectId(key), "status": "pending"}, {"$set": {"status": "paid", "by": uid, "done": B.now()}})
        if not wd:
            return "Already processed"
        await db.settings.update_one({"_id": "main"}, {"$inc": {"paid_out": wd["amount"]}})
        await B.safe_send(bot, wd["uid"], f"✅ {B.usd(wd['amount'])} has been sent to your Binance!")
        return "Marked as paid"
    if a == "start":  # only people who are NOT yet members can earn from a join task
        j = await db.jobs.find_one({"_id": ObjectId(d["job"]), "type": "tg", "status": "active"})
        if not j:
            return "Task not available"
        key = f"{j['_id']}:{uid}"
        if await db.starts.find_one({"_id": key}):
            return ""
        if await member(bot, j["chat"], uid):
            return "You are already in this channel, so this task does not count"
        await db.starts.update_one({"_id": key}, {"$set": {"at": B.now()}}, upsert=True)
        return ""
    if a == "submit":
        j = await db.jobs.find_one({"_id": ObjectId(d["job"]), "status": "active", "left": {"$gt": 0}})
        if not j or j["owner"] == uid:
            return "Task not available"
        key, proof, photo = f"{j['_id']}:{uid}", str(d.get("proof", ""))[:300].strip(), None
        if j["type"] == "tg":
            if not await db.starts.find_one({"_id": key}):
                return "Tap Open first, then join"
            if not await member(bot, j["chat"], uid):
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
            await db.subs.insert_one({"_id": key, "job": j["_id"], "uid": uid, "status": "pending", "chat": j["chat"], "at": B.now()})
        except DuplicateKeyError:
            await db.jobs.update_one({"_id": j["_id"]}, {"$inc": {"left": 1}})
            return "You already did this task"
        if j["type"] == "tg":
            await review(bot, "s", key, True)
            return "✅ Reward added"
        await alert(bot, f"🧾 Task proof\n{j['title']}\n{j['url']}\nUser: {uid}\n{proof}", f"s:{key}", photo)
        return "Sent for review"
    if a == "request":
        text = str(d.get("text", "")).strip()[:600]
        if len(text) < 10:
            return "Describe the job you want (channel/link, quantity, budget)"
        since = B.now() - dt.timedelta(minutes=10)
        if u.get("req_at") and u["req_at"].replace(tzinfo=dt.timezone.utc) > since:
            return "Your request was already sent. Please wait 10 minutes."
        who = f"@{u['username']}" if u.get("username") else "no username"
        if not await B.safe_send(bot, B.OWNER_ID, f"📣 Job request\n{u.get('name')} ({who})\nID: {uid}\n\n{text}\n\nReply: /msg {uid} your message"):
            return "Could not send, please try again"
        await db.users.update_one({"_id": uid}, {"$set": {"req_at": B.now()}})
        return "✅ Sent. The owner will message you."
    if a == "create":
        if not admin:
            return "Only the owner and admins can post jobs"
        kind, title = d.get("type"), str(d.get("title", "")).strip()[:80]
        url, chat = str(d.get("url", "")).strip(), None
        reward, slots = money(d.get("reward")), int(d.get("slots", 0))
        if not title or kind not in ("tg", "link") or reward < MIN_REWARD or not 0 < slots <= 1_000_000:
            return f"Check the title, reward (min {B.usd(MIN_REWARD)}) and quantity"
        if kind == "tg":
            name = "@" + url.rstrip("/").split("/")[-1].lstrip("@")
            c = await bot.get_chat(name)
            if (await bot.get_chat_member(c.id, bot.id)).status != "administrator":
                return "Add the bot as admin in your channel first"
            chat, url = c.id, f"https://t.me/{c.username}"
        elif not url.startswith("https://"):
            return "Link must start with https://"
        free, price = True, reward
        jid = ObjectId()
        status = "active"
        await db.jobs.insert_one({"_id": jid, "owner": uid, "free": free, "type": kind, "title": title, "url": url, "chat": chat,
                                  "reward": reward, "price": price, "left": slots, "status": status, "at": B.now()})
        return "✅ Job is live"
    if a == "cancel":
        q = {"_id": ObjectId(d["job"]), "status": {"$in": ["active", "review"]}}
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
        if amt < s["minwd"]:
            return f"Minimum withdrawal is {B.usd(s['minwd'])}"
        if not (await db.users.update_one({"_id": uid, "earn": amt}, {"$inc": {"earn": -amt}, "$set": {"wallet": wallet}})).modified_count:
            return "Please try again"
        wid = ObjectId()
        await db.withdrawals.insert_one({"_id": wid, "uid": uid, "amount": amt, "wallet": wallet, "kind": "task", "status": "pending", "created": B.now()})
        kb = B.IM([[B.IB("✅ Paid", callback_data=f"wd:ok:{wid}"), B.IB("❌ Reject", callback_data=f"wd:no:{wid}")]])
        await B.notify_admins(bot, f"💸 Task withdrawal\nUser: {uid}\nAmount: {B.usd(amt)}\nPay ID: {wallet}", reply_markup=kb)
        return "✅ Withdrawal requested"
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
        await db.users.update_one({"_id": uid}, {"$inc": {"earn": -j["reward"]}})
        if not j["free"]:
            await db.users.update_one({"_id": j["owner"]}, {"$inc": {"dep": j["price"]}})
        await B.safe_send(bot, uid, f"⚠️ {B.usd(j['reward'])} removed: you left the channel for “{j['title']}”.")


async def review(bot, kind, key, ok):
    db = B.db
    col = {"s": db.subs, "j": db.jobs, "d": db.deposits}[kind]
    _id = ObjectId(key) if kind == "j" else key
    old = "review" if kind == "j" else "pending"
    new = ("active" if kind == "j" else "approved") if ok else "rejected"
    x = await col.find_one_and_update({"_id": _id, "status": old}, {"$set": {"status": new}})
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
        who, msg = x["uid"], "Task"
        j = await db.jobs.find_one({"_id": x["job"]})
        if ok:
            await db.users.update_one({"_id": who}, {"$inc": {"earn": j["reward"]}})
        elif j["status"] == "active":
            await db.jobs.update_one({"_id": j["_id"]}, {"$inc": {"left": 1}})
        elif not j["free"]:
            await db.users.update_one({"_id": j["owner"]}, {"$inc": {"dep": j["price"]}})
    await B.safe_send(bot, who, f"{msg} {'approved ✅' if ok else 'rejected ❌'}")
    return True


async def on_review(update, ctx):
    q = update.callback_query
    uid, s = q.from_user.id, await B.S()
    if not B.is_admin(uid) or (uid != B.OWNER_ID and uid in s["disabled_admins"]):
        return await q.answer("Not allowed", show_alert=True)
    _, kind, rest = q.data.split(":", 2)
    key, ok = rest.rsplit(":", 1)
    done = await review(ctx.bot, kind, key, ok == "1")
    await q.answer("Done" if done else "Already processed")
    await q.edit_message_reply_markup(None)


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


def register(app):
    app.add_handler(CommandHandler("msg", msg_cmd))
    app.add_handler(CallbackQueryHandler(on_review, pattern=r"^m:[sjd]:.+:[01]$"))
    app.add_handler(CommandHandler("setpayid", setter("payid", lambda x: str(int(x)))))
    app.add_handler(CommandHandler("setfee", setter("fee", percent)))
    app.add_handler(CommandHandler("setsupport", setter("support", lambda x: x.lstrip("@"))))
    app.add_handler(CommandHandler("setminwd", setter("minwd", money)))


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
    db = B.db
    top = [{"name": (x.get("name") or "User").split()[0], "refs": x["refs"]}
           async for x in db.users.find({"refs": {"$gt": 0}, "banned": False}).sort("refs", -1).limit(10)]
    queue = []
    if B.is_admin(uid):
        async for x in db.withdrawals.find({"status": "pending"}).limit(20):
            queue.append({"kind": "w", "id": str(x["_id"]), "text": f"Withdrawal {B.usd(x['amount'])} · Pay ID {x['wallet']} · user {x['uid']}"})
        async for x in db.deposits.find({"status": "pending"}).limit(20):
            queue.append({"kind": "d", "id": x["_id"], "text": f"Deposit {B.usd(x['amount'])} · order {x['_id']} · user {x['uid']}"})
        async for x in db.jobs.find({"status": "review"}).limit(20):
            queue.append({"kind": "j", "id": str(x["_id"]), "text": f"Job: {x['title']} · {x['url']}"})
    return top, queue


async def api(request):
    def out(msg="", **kw):
        return web.json_response({"msg": msg, **kw})
    try:
        d = await request.json()
        t = B.check_init_data(str(d.get("initData", "")))
        u = t and await B.db.users.find_one({"_id": int(t["id"])})
        bot = request.app["ptb"].bot
        if not u:
            return out("Send /start to the bot first.")
        if u.get("banned") or u.get("device_dup"):
            return out("This account is not eligible.")
        miss = await B.missing_channels(bot, u["_id"])
        if miss:
            return out(need="join", channels=[{"title": c.get("title") or "Channel", "link": c["link"]} for c in miss])
        if not u.get("verified"):
            return out(need="verify")
        msg = await act(bot, u, d)
        pic = await avatar(bot, u["_id"]) if d.get("action") == "home" else ""
        uid, s, db = u["_id"], await B.S(), B.db
        u = await db.users.find_one({"_id": uid})
        top, queue = await extras(uid)
        done = [x["job"] async for x in db.subs.find({"uid": uid}, {"job": 1})]

        def view(j):
            return {"id": str(j["_id"]), "type": j["type"], "title": j["title"], "url": j["url"], "reward": j["reward"] / B.U, "left": j["left"], "status": j["status"]}
        jobs = [view(j) async for j in db.jobs.find({"status": "active", "left": {"$gt": 0}, "owner": {"$ne": uid}, "_id": {"$nin": done}}).sort("at", -1)]
        mine = [view(j) async for j in db.jobs.find({"status": "active"}).sort("at", -1)] if B.is_admin(uid) else []
        return out(msg, top=top, queue=queue, support=s.get("support", ""), pic=pic, history=await history(uid), refs=u.get("refs", 0),
                   refbal=(await B.balance_of(uid))[0] / B.U, link=f"https://t.me/{bot.username}?start=r{uid}", jobs=jobs, mine=mine, earn=u.get("earn", 0) / B.U, dep=u.get("dep", 0) / B.U, wallet=u.get("wallet") or "",
                   payid=s["payid"], fee=s["fee"], minwd=s["minwd"] / B.U, admin=B.is_admin(uid))
    except Exception as e:
        B.log.warning("app api: %s", e)
        return out("Something went wrong. Check your input.")


async def page(request):
    return web.FileResponse(os.path.join(B.HERE, "app.html"), headers={"Cache-Control": "no-store"})


def routes(app):
    app.router.add_get("/app", page)
    app.router.add_post("/api/app", api)
