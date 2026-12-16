"""Home grid features: team (3 generations), gift code, daily spin, target bonus."""
import random
from telegram.ext import CommandHandler
import jobs as J


async def act(uid, a, d):
    B = J.B
    db, U = B.db, B.U
    s = await B.S()
    if a == "x_team":
        ids, out = [uid], []
        for g in (1, 2, 3):
            ids = [x["_id"] async for x in db.users.find({"ref_by": {"$in": ids}}, {"_id": 1}).limit(5000)]
            out.append(f"Gen {g}: {len(ids)}")
        return " | ".join(out)
    if a == "x_gift":
        code = str(d.get("code", "")).strip().upper()[:32]
        g = await db.gifts.find_one_and_update({"_id": code, "left": {"$gt": 0}, "used": {"$ne": uid}},
                                               {"$inc": {"left": -1}, "$push": {"used": uid}})
        if not g:
            return "কোডটি ভুল, শেষ হয়ে গেছে, অথবা আগে ব্যবহার করেছেন"
        await db.users.update_one({"_id": uid}, {"$inc": {"earn": g["amount"]}})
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


def register(app):
    for name, usage, fn in (("addgift", "/addgift CODE amount uses", addgift), ("setspin", "/setspin max_amount", setspin),
                            ("settarget", "/settarget refs amount", settarget)):
        app.add_handler(CommandHandler(name, owner(usage, fn)))
