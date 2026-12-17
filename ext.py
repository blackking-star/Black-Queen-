"""Home grid features: team (3 generations), gift code, daily spin, target bonus."""
import random
from telegram.ext import CommandHandler
import jobs as J


TYPES = ("typing", "quiz", "shop", "product", "resell", "digital", "video", "tournament", "gift")
LINKS = ("channel", "devchannel", "group", "devgroup", "admin1", "admin2", "wa1", "wa2", "youtube")


async def earned(uid, amount):
    await J.B.db.users.update_one({"_id": uid}, {"$inc": {"earn": amount}})
    await J.B.db.income.insert_one({"uid": uid, "amt": amount, "at": J.B.now()})


async def upline(ref, s):
    """Generation 2 and 3 bonus. No joining fee: the owner sets and funds it."""
    for key in ("gen2", "gen3"):
        ref = ref.get("ref_by") and await J.B.db.users.find_one({"_id": ref["ref_by"]})
        if not ref or ref.get("banned"):
            return
        if s.get(key):
            await earned(ref["_id"], s[key])


async def data(uid, s):
    db, U, start = J.B.db, J.B.U, J.day_start()
    day = __import__("datetime").timedelta(days=1)
    items = [{"id": x["_id"], "type": x["type"], "title": x["title"], "price": x["price"] / U}
             async for x in db.items.find().limit(100)]
    income = []
    for lo, hi in ((start - day, start), (start - 6 * day, start + day), (start - 29 * day, start + day)):
        t = 0
        for coll, who, amt in ((db.income, "uid", "amt"), (db.referrals, "referrer", "amount")):
            async for r in coll.aggregate([{"$match": {who: uid, "at": {"$gte": lo, "$lt": hi}}},
                                           {"$group": {"_id": None, "t": {"$sum": "$" + amt}}}]):
                t += r["t"]
        income.append(t / U)
    ids, gens = [uid], []
    for rate in (s.get("reward", 0), s.get("gen2", 0), s.get("gen3", 0)):
        ids = [x["_id"] async for x in db.users.find({"ref_by": {"$in": ids}}, {"_id": 1}).limit(5000)]
        gens.append({"n": len(ids), "rate": rate / U, "active": await db.users.count_documents({"_id": {"$in": ids}, "verified": True})})
    async def total(coll, match, field):
        async for r in coll.aggregate([{"$match": match}, {"$group": {"_id": None, "t": {"$sum": "$" + field}}}]):
            return r["t"] / U
        return 0
    me = await db.users.find_one({"_id": uid}) or {}
    by = me.get("ref_by") and await db.users.find_one({"_id": me["ref_by"]})
    hold = 0
    async for x in db.subs.find({"uid": uid, "status": "pending"}):
        hold += (await db.jobs.find_one({"_id": x["job"]}) or {}).get("reward", 0)
    bonus = await total(db.referrals, {"referrer": uid, "status": "credited"}, "amount")
    stats = {"direct": [{"name": x.get("name") or "User", "ok": bool(x.get("verified"))}
                        async for x in db.users.find({"ref_by": uid}).sort("created", -1).limit(30)],
             "by": by.get("name") if by else "", "joined": me["created"].strftime("%d %b %Y") if me.get("created") else "—",
             "hold": hold / U, "bonus": bonus, "income": bonus + await total(db.income, {"uid": uid}, "amt"),
             "withdrawn": await total(db.withdrawals, {"uid": uid, "status": "paid"}, "amount"),
             "deposited": await total(db.deposits, {"uid": uid, "status": "approved"}, "amount")}
    return {"stats": stats, "notice": s.get("notice", ""), "gens": gens, "items": items, "links": s.get("links", {}), "income": income}


async def act(bot, u, a, d):
    B, uid = J.B, u["_id"]
    db, U = B.db, B.U
    s = await B.S()
    if a == "x_team":
        ids, out = [uid], []
        for g in (1, 2, 3):
            ids = [x["_id"] async for x in db.users.find({"ref_by": {"$in": ids}}, {"_id": 1}).limit(5000)]
            out.append(f"Gen {g}: {len(ids)}")
        return " | ".join(out)
    if a == "x_answer":
        it = await db.items.find_one({"_id": str(d.get("id")), "type": {"$in": ["typing", "quiz"]}})
        if not it or str(d.get("text", "")).strip().casefold() != it["answer"].casefold():
            return "উত্তর মেলেনি"
        r = await db.items.update_one({"_id": it["_id"], "done": {"$ne": uid}}, {"$push": {"done": uid}})
        if not r.modified_count:
            return "এই কাজটি আগে করেছেন"
        await earned(uid, it["price"])
        return f"✅ ${it['price'] / U:g} যোগ হয়েছে"
    if a in ("x_order", "x_dep"):
        text = str(d.get("text", "")).strip()[:500]
        if len(text) < 5:
            return "বিস্তারিত লিখুন"
        if await db.orders.count_documents({"uid": uid, "at": {"$gte": J.day_start()}}) >= 10:
            return "আজকের অনুরোধের সীমা শেষ"
        await db.orders.insert_one({"uid": uid, "kind": a, "text": text, "at": B.now()})
        await J.ping_admins(bot, f"{'💰 Deposit' if a == 'x_dep' else '🛒 Order'} from {uid}\n{__import__('html').escape(text)}")
        return "অনুরোধ অ্যাডমিনের কাছে গেছে"
    if a == "x_gift":
        code = str(d.get("code", "")).strip().upper()[:32]
        g = await db.gifts.find_one_and_update({"_id": code, "left": {"$gt": 0}, "used": {"$ne": uid}},
                                               {"$inc": {"left": -1}, "$push": {"used": uid}})
        if not g:
            return "কোডটি ভুল, শেষ হয়ে গেছে, অথবা আগে ব্যবহার করেছেন"
        await earned(uid, g["amount"])
        return f"🎁 ${g['amount'] / U:g} যোগ হয়েছে"
    if a == "x_spin":
        top = s.get("spin", 0)
        if top <= 0:
            return "স্পিন এখন বন্ধ আছে"
        win = random.randint(0, top)
        r = await db.users.update_one({"_id": uid, "spin": {"$ne": J.today()}},
                                      {"$set": {"spin": J.today()}, "$inc": {"earn": win}})
        return f"🎡 পেয়েছেন ${win / U:g}" if r.modified_count else "আজকের স্পিন শেষ"
    if a == "x_target":
        need, pay = s.get("target_refs", 0), s.get("target_pay", 0)
        if not need or not pay:
            return "টার্গেট বোনাস এখন বন্ধ আছে"
        u = await db.users.find_one({"_id": uid})
        if u.get("refs", 0) < need:
            return f"টার্গেট: {u.get('refs', 0)}/{need} রেফার"
        r = await db.users.update_one({"_id": uid, "target_done": {"$ne": need}},
                                      {"$set": {"target_done": need}, "$inc": {"earn": pay}})
        return f"🎯 ${pay / U:g} বোনাস যোগ হয়েছে" if r.modified_count else "এই টার্গেট বোনাস নিয়ে ফেলেছেন"
    return "Unknown action"


def owner(usage, fn):
    async def cmd(update, ctx):
        if update.effective_user.id != J.B.OWNER_ID:
            return
        try:
            await fn(ctx.args)
            await update.effective_message.reply_text("✅ Saved")
        except (ValueError, IndexError):
            await update.effective_message.reply_text(usage)
    return cmd


def units(x):
    v = float(x)
    if not 0 <= v <= 1000:
        raise ValueError
    return round(v * J.B.U)


async def addgift(a):
    await J.B.db.gifts.update_one({"_id": a[0].upper()}, {"$set": {"amount": units(a[1]), "left": int(a[2])},
                                  "$setOnInsert": {"used": []}}, upsert=True)


async def setspin(a):
    await J.B.set_s(spin=units(a[0]))


async def settarget(a):
    await J.B.set_s(target_refs=int(a[0]), target_pay=units(a[1]))


async def additem(a):
    kind, price = a[0], units(a[1])
    title, _, answer = " ".join(a[2:]).partition("|")
    if kind not in TYPES or not title.strip() or (kind in ("typing", "quiz") and not answer.strip()):
        raise ValueError
    key = __import__("secrets").token_hex(4)
    await J.B.db.items.insert_one({"_id": key, "type": kind, "price": price, "title": title.strip(), "answer": answer.strip()})


async def delitems(a):
    await J.B.db.items.delete_many({"type": a[0]})


async def setlink(a):
    if a[0] not in LINKS or not a[1].startswith("https://"):
        raise ValueError
    await J.B.set_s(links={**(await J.B.S(True)).get("links", {}), a[0]: a[1]})


async def setgen(a):
    await J.B.set_s(gen2=units(a[0]), gen3=units(a[1]))


async def setnotice(a):
    await J.B.set_s(notice=" ".join(a)[:300])


async def dep(a):
    uid, amt = int(a[0]), units(a[1])
    r = await J.B.db.users.update_one({"_id": uid}, {"$inc": {"dep": amt}})
    if not r.modified_count:
        raise ValueError
    await J.B.db.deposits.insert_one({"uid": uid, "amount": amt, "status": "approved", "at": J.B.now()})


def register(app):
    for name, usage, fn in (("additem", "/additem type price title | answer", additem), ("delitems", "/delitems type", delitems),
                            ("setlink", "/setlink name https://...", setlink), ("setgen", "/setgen gen2 gen3", setgen),
                            ("dep", "/dep user_id amount", dep), ("setnotice", "/setnotice text", setnotice)):
        app.add_handler(CommandHandler(name, owner(usage, fn)))
    for name, usage, fn in (("addgift", "/addgift CODE amount uses", addgift), ("setspin", "/setspin max_amount", setspin),
                            ("settarget", "/settarget refs amount", settarget)):
        app.add_handler(CommandHandler(name, owner(usage, fn)))
