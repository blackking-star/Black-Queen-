"""Admin Mini App API — everything the owner and admins can do, in one place (no bot commands/buttons needed)."""
import asyncio, base64, json, re, time
from bson import ObjectId
import jobs

B = None  # the running bot module (set by bot.py)
WD_PAGE = 8
_av = {}  # uid -> (time, data-url): profile photos are cached for an hour


def at(t):
    return B.bd(t) if t else ""


async def photos(bot, ids):
    sem = asyncio.Semaphore(8)

    async def one(i):
        c = _av.get(i)
        if c and time.time() - c[0] < 3600:
            return i, c[1]
        async with sem:
            url = await jobs.avatar(bot, i)
        if len(_av) > 2000:
            _av.clear()
        _av[i] = (time.time(), url)
        return i, url
    return dict(await asyncio.gather(*[one(i) for i in ids]))


async def people(bot, ids):
    """{str(id): {id, name, un, pic, badge}} for a list of user ids."""
    ids = list(dict.fromkeys(int(i) for i in ids))
    us = {x["_id"]: x async for x in B.db.users.find({"_id": {"$in": ids}}, {"name": 1, "username": 1, "badge": 1, "fx": 1})}

    async def lookup(i):
        if i not in us:
            try:
                c = await bot.get_chat(i)
                us[i] = {"name": c.full_name or c.title, "username": c.username}
            except Exception:
                us[i] = {}
    await asyncio.gather(*[lookup(i) for i in ids])
    pics = await photos(bot, ids)
    return {str(i): {"id": i, "name": us[i].get("name") or "User", "un": us[i].get("username") or "",
                     "pic": pics.get(i, ""), "badge": us[i].get("badge", 0), "fx": us[i].get("fx", "")} for i in ids}


# ======================= Views (read) =======================
async def v_ov(bot, u, d):
    db, s = B.db, await B.S(True)
    c = db.users.count_documents
    data = {**await jobs.dashboard(),
            "banned": await c({"banned": True}), "dups": await c({"device_dup": True}),
            "pend_wd": await db.withdrawals.count_documents({"status": "pending"}),
            "pend_proof": await db.subs.count_documents({"status": "pending"}),
            "budget": s["budget"] / B.U, "credited": s["credited"] / B.U, "active": s["active"],
            "left": max(0, (s["budget"] - s["credited"]) // max(1, s["reward"])),
            "refs": await db.referrals.count_documents({"status": {"$in": ["credited", "withdrawn"]}})}
    return {"view": "ov", "data": data}


async def v_rq(bot, u, d):
    db, items = B.db, []
    pm = d["_pm"]
    subs = [x async for x in db.subs.find({"status": "pending"}, {"img": 0}).sort("at", 1).limit(20)] if "rq" in pm else []
    jt = {j["_id"]: j async for j in db.jobs.find({"_id": {"$in": [x["job"] for x in subs]}})}
    for x in subs:
        j = jt.get(x["job"], {})
        items.append({"kind": "s", "id": x["_id"], "uid": x["uid"], "title": j.get("title", "Task"),
                      "reward": j.get("reward", 0) / B.U, "has_img": bool(x.get("has_img")), "at": at(x.get("at"))})
    async for x in db.withdrawals.find({"status": "pending"} if "wd" in pm else {"_id": None}).sort("created", 1).limit(20):
        items.append({"kind": "w", "id": str(x["_id"]), "uid": x["uid"], "amount": x["amount"] / B.U,
                      "wallet": x["wallet"], "type": x.get("kind", "referral"), "at": at(x.get("created"))})
    async for x in db.deposits.find({"status": "pending"} if "rq" in pm else {"_id": None}).limit(20):
        items.append({"kind": "d", "id": x["_id"], "uid": x["uid"], "amount": x["amount"] / B.U, "at": at(x.get("at"))})
    async for x in db.jobs.find({"status": "review"} if "rq" in pm else {"_id": None}).limit(20):
        items.append({"kind": "j", "id": str(x["_id"]), "uid": x["owner"], "title": x["title"], "url": x["url"], "at": at(x.get("at"))})
    return {"view": "rq", "data": {"items": items, "people": await people(bot, [i["uid"] for i in items]), "reasons": jobs.REASONS}}


async def v_wd(bot, u, d):
    db = B.db
    key = d.get("f") if d.get("f") in ("p", "d", "r", "a") else "p"
    page = max(0, int(d.get("page") or 0))
    agg = {x["_id"]: x["n"] async for x in db.withdrawals.aggregate([{"$group": {"_id": "$status", "n": {"$sum": 1}}}])}
    counts = {"p": agg.get("pending", 0), "d": agg.get("paid", 0), "r": agg.get("rejected", 0), "a": sum(agg.values())}
    q = {} if key == "a" else {"status": B.WD_KEY[key]}
    total = counts[key]
    pages = max(1, -(-total // WD_PAGE))
    page = min(page, pages - 1)
    rows = await db.withdrawals.find(q).sort("created", -1).skip(page * WD_PAGE).limit(WD_PAGE).to_list(WD_PAGE)
    out = [{"id": str(r["_id"]), "uid": r["uid"], "amount": r["amount"] / B.U, "wallet": r["wallet"], "status": r["status"],
            "type": r.get("kind", "referral"), "at": at(r.get("created")), "done": at(r.get("done"))} for r in rows]
    return {"view": "wd", "data": {"f": key, "page": page, "pages": pages, "counts": counts, "rows": out,
                                   "people": await people(bot, [r["uid"] for r in rows])}}


async def v_jb(bot, u, d):
    db = B.db
    js = [j async for j in db.jobs.find({"status": {"$in": ["active", "review", "paused"]}}).sort("at", -1).limit(50)]
    stats = {}
    if js:
        async for x in db.subs.aggregate([{"$match": {"job": {"$in": [j["_id"] for j in js]}}},
                                          {"$group": {"_id": {"j": "$job", "s": "$status"}, "n": {"$sum": 1}}}]):
            stats.setdefault(x["_id"]["j"], {})[x["_id"]["s"]] = x["n"]
    rows = [{"id": str(j["_id"]), "type": j["type"], "title": j["title"], "url": j["url"], "reward": j["reward"] / B.U,
             "left": j["left"], "status": j["status"], "pending": stats.get(j["_id"], {}).get("pending", 0),
             "done": stats.get(j["_id"], {}).get("approved", 0)} for j in js]
    rq = [r async for r in db.requests.find({"status": "new"}).sort("at", 1).limit(30)]
    ppl = await people(bot, [r["uid"] for r in rq])
    reqs = [{"id": str(r["_id"]), "text": r["text"], "at": at(r.get("at")), "p": ppl[str(r["uid"])]} for r in rq]
    return {"view": "jb", "data": {"rows": rows, "reqs": reqs}}


async def v_ch(bot, u, d):
    chs = [c async for c in B.db.channels.find()]

    async def info(c):
        ok, n = False, None
        try:
            ok = (await bot.get_chat_member(c["_id"], bot.id)).status == "administrator"
        except Exception:
            pass
        try:
            n = await bot.get_chat_member_count(c["_id"])
        except Exception:
            pass
        return {"id": str(c["_id"]), "title": c.get("title") or "Channel", "un": c.get("username", ""), "link": c["link"],
                "bot_admin": ok, "members": n}
    return {"view": "ch", "data": {"rows": list(await asyncio.gather(*[info(c) for c in chs]))}}


async def v_us(bot, u, d):
    db, q = B.db, str(d.get("q", "")).strip().lstrip("@")
    recent = [{"id": x["_id"], "name": x.get("name") or "User", "un": x.get("username") or ""}
              async for x in db.users.find({}, {"name": 1, "username": 1}).sort("created", -1).limit(8)]
    data, user, err = {"q": q, "recent": recent, "user": None}, None, ""
    if q:
        doc = (await db.users.find_one({"_id": int(q)})) if q.isdigit() else \
              (await db.users.find_one({"username": {"$regex": f"^{re.escape(q)}$", "$options": "i"}}))
        if not doc:
            err = "User not found"
        else:
            uid = doc["_id"]
            bal, n = await B.balance_of(uid)
            pic = (await photos(bot, [uid]))[uid]
            data["user"] = {"id": uid, "name": doc.get("name") or "User", "un": doc.get("username") or "", "pic": pic,
                            "badge": doc.get("badge", 0), "fx": doc.get("fx", ""), "verified": bool(doc.get("verified")), "dup": bool(doc.get("device_dup")),
                            "dup_of": doc.get("dup_of"), "banned": bool(doc.get("banned")), "refs": doc.get("refs", 0),
                            "ref_by": doc.get("ref_by"), "balance": bal / B.U, "earn": doc.get("earn", 0) / B.U,
                            "wallet": doc.get("wallet") or "", "wds": await B.wd_count(uid), "flag": doc.get("fp_flag")}
    data["err"] = err
    return {"view": "us", "data": data}


async def v_st(bot, u, d):
    s = await B.S(True)
    g = lambda k, dflt=0: s.get(k, dflt)
    return {"view": "st", "data": {
        "reward": g("reward") / B.U, "budget": g("budget") / B.U, "credited": g("credited") / B.U,
        "tiers": ",".join(map(str, g("tiers", [3, 6, 10]))), "active": g("active", True), "minwd": g("minwd") / B.U,
        "fee": g("fee"), "payid": g("payid", ""), "support": g("support", ""), "checkin": g("checkin") / B.U,
        "notify": g("notify", True), "badge_v": g("badge_v", 500_000) / B.U, "badge_p": g("badge_p", 2_000_000) / B.U,
        "badge_sales": g("badge_sales") / B.U, "brand": g("brand", jobs.DEFAULT_BRAND),
        "brand_mode": g("brand_mode", "fixed"), "skin": g("skin", "plus") if g("skin", "plus") in jobs.SKINS else "plus",
        "week": g("week") if isinstance(g("week"), list) and len(g("week")) == 7 else jobs.DEFAULT_WEEK}}


async def v_ad(bot, u, d):
    s = await B.S(True)
    extra, off = set(s.get("admins", [])), set(s["disabled_admins"])
    ids = sorted(B.ADMIN_IDS, key=lambda a: (a != B.OWNER_ID, a))
    ppl = await people(bot, ids)
    rows = [{**ppl[str(i)], "role": "owner" if i == B.OWNER_ID else "admin", "on": i == B.OWNER_ID or i not in off,
             "removable": i in extra, "perms": sorted(jobs.perms_of(s, i))} for i in ids]
    return {"view": "ad", "data": {"rows": rows}}


VIEW = {"ov": v_ov, "rq": v_rq, "wd": v_wd, "jb": v_jb, "ch": v_ch, "us": v_us, "st": v_st, "ad": v_ad}


# ======================= Actions (write) =======================
async def decide(bot, uid, kind, key, ok, reason):
    if kind in ("s", "j", "d"):
        why = None
        if kind == "s" and not ok:
            try:
                why = jobs.REASONS[int(reason)]
            except (TypeError, ValueError, IndexError):
                why = None
        return "Done" if await jobs.review(bot, kind, key, ok, why) else "Already processed"
    if kind == "w":
        if not ok:
            wd = await B.reject_wd(bot, ObjectId(key), uid, "admin")
            if wd:
                B.log_event(bot, f"❌ REJECTED | user {wd['uid']} | {B.usd(wd['amount'])} | by {uid}")
            return "Rejected" if wd else "Already processed"
        wd = await B.db.withdrawals.find_one_and_update({"_id": ObjectId(key), "status": "pending"},
                                                        {"$set": {"status": "paid", "by": uid, "done": B.now()}})
        if not wd:
            return "Already processed"
        await B.db.settings.update_one({"_id": "main"}, {"$inc": {"paid_out": wd["amount"]}})
        await B.safe_send(bot, wd["uid"], f"✅ {B.usd(wd['amount'])} has been sent to your Binance!")
        B.log_event(bot, f"✅ PAID | user {wd['uid']} | {B.usd(wd['amount'])} | by {uid}")
        return "Marked as paid"
    return "Invalid"


async def w_rq(bot, u, d, op, owner):
    return await decide(bot, u["_id"], d.get("kind"), str(d.get("id")), op == "ok", d.get("reason"))


async def w_jb(bot, u, d, op, owner):
    if op == "create":
        return await jobs.act(bot, u, {**d, "action": "create"})
    if op == "cancel":
        return await jobs.act(bot, u, {**d, "action": "cancel"})
    if op in ("pause", "resume", "slots"):
        try:
            jid = ObjectId(str(d.get("job")))
            n = int(d.get("n") or 0)
        except Exception:
            return "Invalid"
        if op == "pause":
            r = await B.db.jobs.update_one({"_id": jid, "status": "active"}, {"$set": {"status": "paused"}})
            return "⏸ Paused. Members no longer see it." if r.modified_count else "Not active"
        if op == "resume":
            r = await B.db.jobs.update_one({"_id": jid, "status": "paused"}, {"$set": {"status": "active"}})
            return "▶️ Live again" if r.modified_count else "Not paused"
        if not 0 < n <= 1_000_000:
            return "Enter how many slots to add"
        r = await B.db.jobs.update_one({"_id": jid, "status": {"$in": ["active", "paused"]}}, {"$inc": {"left": n}})
        return f"✅ {n} slots added" if r.modified_count else "Job not found"
    if op in ("reply", "rdone"):
        try:
            r = await B.db.requests.find_one({"_id": ObjectId(str(d.get("id")))})
        except Exception:
            r = None
        if not r:
            return "Request not found"
        if op == "rdone":
            await B.db.requests.update_one({"_id": r["_id"]}, {"$set": {"status": "done", "by": u["_id"]}})
            return "✔ Marked done"
        text = str(d.get("text", "")).strip()[:1000]
        if not text:
            return "Write your reply first"
        ok = await B.safe_send(bot, r["uid"], "💬 Reply to your job request:\n" + text)
        return "✅ Reply sent" if ok else "❌ Not delivered (member may have blocked the bot)"
    return "Invalid"


async def w_ch(bot, u, d, op, owner):
    if op == "add":
        chat, link = str(d.get("chat", "")).strip(), str(d.get("link", "")).strip()
        if not chat:
            return "Enter @username or the channel ID"
        if chat.startswith("https://t.me/"):
            if "+" in chat:
                return "For a private channel enter its ID (-100…) here and put the invite link in the second box"
            chat = "@" + chat.rstrip("/").split("/")[-1]
        elif chat.lstrip("-").isdigit():
            chat = int(chat)
        elif not chat.startswith("@"):
            chat = "@" + chat
        try:
            c = await bot.get_chat(chat)
            if (await bot.get_chat_member(c.id, bot.id)).status != "administrator":
                return "Make the bot an admin in this channel first"
        except Exception as e:
            return f"Channel not added: {e}"
        link = link or (f"https://t.me/{c.username}" if c.username else c.invite_link)
        if not link:
            return "Private channels need an invite link too"
        r = await B.db.channels.update_one({"_id": c.id}, {"$set": {"title": c.title, "username": (c.username or "").lower(), "link": link}}, upsert=True)
        B._joined_until.clear()  # everyone is re-checked against the new list
        B._ch_cache["t"] = 0
        if r.upserted_id is not None:
            B.spawn(B.announce_channel(bot, {"title": c.title, "link": link}))
        return f"✅ Added: {c.title}"
    if op == "del":
        try:
            r = await B.db.channels.delete_one({"_id": int(d.get("id"))})
        except (TypeError, ValueError):
            return "Invalid"
        B._ch_cache["t"] = 0
        B._joined_until.clear()
        return "✅ Removed" if r.deleted_count else "Not found"
    return "Invalid"


async def broadcast(bot, by, text):
    ids = [x["_id"] async for x in B.db.users.find({"banned": False}, {"_id": 1})]
    ok = fail = 0
    for i in ids:
        if await B.safe_send(bot, i, text, reply_markup=B.task_kb()):
            ok += 1
        else:
            fail += 1
        await asyncio.sleep(0.05)
    await B.safe_send(bot, by, f"📣 Broadcast finished. Sent: {ok} | Failed: {fail}")


async def w_us(bot, u, d, op, owner):
    db = B.db
    if op == "bcast":
        text = str(d.get("text", "")).strip()[:1000]
        if len(text) < 3:
            return "Write the message first"
        B.spawn(broadcast(bot, u["_id"], text))
        return "📣 Sending in the background. You will get a report here."
    try:
        uid = int(d.get("id"))
    except (TypeError, ValueError):
        return "Invalid user"
    if op in ("ban", "unban"):
        if uid == B.OWNER_ID:
            return "The owner can never be blocked"
        await db.users.update_one({"_id": uid}, {"$set": {"banned": op == "ban"}})
        return f"✅ {uid} {'banned' if op == 'ban' else 'unbanned'}"
    if op == "undup":
        user = await db.users.find_one_and_update({"_id": uid, "verified": True, "device_dup": True},
                                                  {"$set": {"device_dup": False, "dup_reason": "admin-ok"}})
        if not user:
            return "No such blocked account"
        await B.credit_referrer(bot, user)
        await B.safe_send(bot, uid, "✅ Your account is approved. You can start earning.", reply_markup=B.task_kb())
        return "✅ Account approved (referrer paid if budget allows)"
    if op == "free":
        r = await db.devices.delete_many({"uid": uid})
        return "✅ Device released" if r.deleted_count else "No device registered for this user"
    if op == "badge":  # owner only: 0 = none, 1 = Verified ✔, 2 = Premium 👑
        if not owner:
            return "Only the owner can give or remove badges"
        if uid == B.OWNER_ID:
            return "The owner always keeps the Premium 👑 badge"
        try:
            lvl = int(d.get("lvl"))
        except (TypeError, ValueError):
            return "Invalid badge"
        if lvl not in (0, 1, 2):
            return "Invalid badge"
        if not (await db.users.update_one({"_id": uid}, {"$set": {"badge": lvl}})).matched_count:
            return "User not found"
        names = {0: "removed", 1: "✔ Verified given", 2: "👑 Premium given"}
        await B.safe_send(bot, uid, {0: "Your badge was removed by the owner.", 1: "✔ The owner gave you the Verified badge!", 2: "👑 The owner gave you the Premium badge!"}[lvl])
        return f"✅ Badge {names[lvl]} · {uid}"
    if op == "msg":
        if not owner:
            return "Only the owner can message users"
        text = str(d.get("text", "")).strip()[:1000]
        if not text:
            return "Write the message first"
        return "✅ Sent" if await B.safe_send(bot, uid, "💬 Message from the owner:\n" + text) else "❌ Not delivered"
    return "Invalid"


ADMIN_KEYS = {"reward", "budget", "tiers", "active"}


def parse_setting(key, val):
    val = str(val).strip()
    if key in ("reward", "budget"):
        v = int(round(float(val) * B.U))
        assert v > 0
        return v
    if key == "tiers":
        t = [int(x) for x in val.split(",")]
        assert t and all(x > 0 for x in t)
        return t
    if key in ("active", "notify"):
        return val.lower() in ("1", "true", "on")
    if key == "minwd":
        return jobs.money(val)
    if key == "fee":
        return jobs.percent(val)
    if key == "payid":
        return str(int(val))
    if key == "support":
        return val.lstrip("@")
    if key == "brand":
        assert re.fullmatch(r"#[0-9a-fA-F]{6}", val)
        return val.lower()
    if key == "skin":
        assert val in jobs.SKINS
        return val
    if key == "brand_mode":
        assert val in ("daily", "fixed")
        return val
    if key == "week":
        if val == "reset":
            return jobs.DEFAULT_WEEK
        arr = json.loads(val)
        assert isinstance(arr, list) and len(arr) == 7
        out = []
        for i, x in enumerate(arr):
            c = str(x["c"]).lower()
            assert re.fullmatch(r"#[0-9a-f]{6}", c)
            out.append({"c": c, "n": str(x.get("n", "")).strip()[:24] or jobs.DEFAULT_WEEK[i]["n"], "m": jobs.DEFAULT_WEEK[i]["m"]})
        return out
    if key in ("checkin", "badge_v", "badge_p"):
        return jobs.bonus_amount(val)
    raise KeyError(key)


async def w_st(bot, u, d, op, owner):
    key = str(d.get("key"))
    if key not in ADMIN_KEYS and not owner:
        return "Only the owner can change this"
    try:
        v = parse_setting(key, d.get("value", ""))
    except Exception:
        return "Invalid value"
    extra = {"budget_alerted": False} if key in ("reward", "budget", "active") else {}
    if key == "brand":
        extra["brand_mode"] = "fixed"  # picking one colour means "use this one every day"
    await B.set_s(**{key: v}, **extra)
    return "✅ Saved"


async def find_member(ref):
    """Find a member who has opened the bot: by @username, t.me link or numeric Telegram ID."""
    ref = str(ref or "").strip()
    if "t.me/" in ref:
        ref = ref.rstrip("/").split("/")[-1]
    ref = ref.lstrip("@").strip()
    if not ref:
        return None
    if ref.isdigit():
        return await B.db.users.find_one({"_id": int(ref)})
    if not re.fullmatch(r"[A-Za-z0-9_]{3,32}", ref):
        return None
    return await B.db.users.find_one({"username": {"$regex": f"^{re.escape(ref)}$", "$options": "i"}})


async def w_ad(bot, u, d, op, owner):
    db = B.db
    raw = str(d.get("id", "")).strip()
    if op == "add":
        if not raw:
            return "Enter a @username or Telegram ID"
        m = await find_member(raw)
        if not m:
            return "Member not found. They must open the bot and send /start once, then try again."
        aid = m["_id"]
        if aid in B.ADMIN_IDS:
            return "Already an admin"
        await db.settings.update_one({"_id": "main"}, {"$addToSet": {"admins": aid}, "$set": {f"perms.{aid}": ["rq", "jb", "us"]}}, upsert=True)
        B.ADMIN_IDS.add(aid)
        B._s_cache["t"] = 0
        await B.safe_send(bot, aid, "🛡 You are now an admin.\nTap Task and open the Admin tab.", reply_markup=B.task_kb())
        who = m.get("name") or "User"
        return f"✅ {who}{' (@' + m['username'] + ')' if m.get('username') else ''} is now an admin (Review, Jobs, Members). Change access below."
    try:
        aid = int(raw)
    except ValueError:
        return "Invalid admin"
    if aid == B.OWNER_ID or aid not in B.ADMIN_IDS:
        return "Not in the admin list (or it is the owner)"
    if op == "perm":
        ps = [p for p in (d.get("perms") or []) if p in jobs.PERMS]
        await db.settings.update_one({"_id": "main"}, {"$set": {f"perms.{aid}": ps}}, upsert=True)
        B._s_cache["t"] = 0
        return "✅ Permissions saved"
    if op == "del":
        if aid not in set((await B.S(True)).get("admins", [])):
            return "This admin is set in the server settings. You can disable it instead."
        await db.settings.update_one({"_id": "main"}, {"$pull": {"admins": aid, "disabled_admins": aid}, "$unset": {f"perms.{aid}": ""}})
        B.ADMIN_IDS.discard(aid)
        B._s_cache["t"] = 0
        await B.safe_send(bot, aid, "🛡 Your admin access was removed.")
        return "✅ Admin removed"
    if op in ("on", "off"):
        await db.settings.update_one({"_id": "main"}, {("$addToSet" if op == "off" else "$pull"): {"disabled_admins": aid}})
        B._s_cache["t"] = 0
        await B.safe_send(bot, aid, "🔒 Your admin powers are temporarily off." if op == "off" else "✅ Your admin powers are back on.")
        return f"✅ {'Disabled (view only)' if op == 'off' else 'Enabled'}"
    return "Invalid"


WRITE = {"rq": w_rq, "jb": w_jb, "ch": w_ch, "us": w_us, "st": w_st, "ad": w_ad}


TAB_PERM = {"rq": {"rq", "wd"}, "wd": {"wd"}, "jb": {"jb"}, "ch": {"ch"}, "us": {"us"}, "st": {"st"}}
DENY = "You don't have permission for this"


async def handle(bot, u, d):
    """Entry point for every admin action: 'a_<tab>' reads a tab, 'a_<tab>_<op>' changes something then re-reads.
    Every call is checked against what the owner allowed this admin to do."""
    try:
        uid, parts = u["_id"], str(d.get("action", "")).split("_")
        tab, op = (parts[1] if len(parts) > 1 else ""), (parts[2] if len(parts) > 2 else "")
        if tab not in VIEW:
            return "Unknown action", {}
        s = await B.S()
        owner, pm = uid == B.OWNER_ID, jobs.perms_of(s, uid)
        allowed = lambda t: t == "ov" or (t == "ad" and owner) or bool(TAB_PERM.get(t, set()) & pm)
        if not allowed(tab):
            return (DENY if tab != "ad" else "Only the owner can manage admins"), {}
        if tab == "rq" and op == "img":  # read-only: one screenshot
            if "rq" not in pm:
                return DENY, {}
            x = await B.db.subs.find_one({"_id": str(d.get("id"))}, {"img": 1})
            src = "data:image/jpeg;base64," + base64.b64encode(bytes(x["img"])).decode() if x and x.get("img") else ""
            return "", {"view": "img", "data": {"id": str(d.get("id")), "src": src}}
        msg = ""
        if op:
            if not (owner or uid not in s["disabled_admins"]):
                return "🔒 Your admin powers are off — view only.", {}
            if tab == "rq" and ("wd" if d.get("kind") == "w" else "rq") not in pm:
                return DENY, {}
            if tab == "us" and op != "bcast":
                d = {**d, "q": str(d.get("id", d.get("q", "")))}
            msg = await WRITE[tab](bot, u, d, op, owner)
        show = d.get("back") if d.get("back") in VIEW and allowed(d.get("back")) else tab
        try:
            return msg, await VIEW[show](bot, u, {**d, "_pm": pm})
        except Exception as e:  # the change itself worked; only the refresh failed
            B.log.warning("panel view %s: %s", show, e, exc_info=True)
            return msg or "Done", {}
    except Exception as e:
        B.log.warning("panel: %s", e, exc_info=True)
        return "Something went wrong. Check your input.", {}
