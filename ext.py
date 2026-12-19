"""Home grid features: team (3 generations), gift code, daily spin, target bonus."""
import random
import re
from telegram.ext import CommandHandler
import jobs as J


TYPES = ("typing", "quiz", "shop", "product", "resell", "digital", "video", "tournament", "gift", "service", "premium", "pass")
SCREENS = ("home", "earn", "team", "wal", "me", "ads", "spt", "shop")
LINKS = ("channel", "devchannel", "group", "devgroup", "admin1", "admin2", "wa1", "wa2", "youtube")
THEMES = ("obsidian", "aurora", "crimson", "emerald", "sapphire", "royal", "clean", "glass", "ios", "android")
FONTS = ("jakarta", "inter", "hind", "sf", "serif", "mono")
COLOR_KEYS = ("acc", "sec", "bg", "card", "btn", "btxt", "text", "tile", "nav")
HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
IMG_DATA_RE = re.compile(r"^data:image/(jpeg|png|gif|webp);base64,[A-Za-z0-9+/=]+$")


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


GUIDE = """১. সার্ভিস যোগ: আইটেমে type=service, দাম ও নাম দিয়ে "যোগ করুন"।
২. ডিপোজিট: "ডিপোজিট" তালিকায় TxID আপনার পেমেন্ট অ্যাপে মিলিয়ে পরিমাণ লিখে অনুমোদন দিন (শুধু owner)।
৩. অর্ডার: Pending → Processing → Done। Reject করলে সার্ভিসের টাকা ফেরত যায়।
৪. টাস্ক/জব, প্রুফ রিভিউ, উইথড্র, চ্যানেল, ইউজার ব্যান, ব্রডকাস্ট, অ্যাডমিন: ⚙ Admin ট্যাবে।
৫. সেটিংস: নাম বেছে মান লিখে সেভ (শুধু owner)। spin, gen2, gen3 USDT-তে; লিংক https:// দিয়ে; target এভাবে: 10 0.1
৬. গিফট কোড: CODE পরিমাণ কতজন। যেমন EID50 0.05 100
৭. কুইজ/টাইপিং: নামের ঘরে প্রশ্ন | উত্তর।
৮. পেমেন্ট মেথড (শুধু owner): নাম (যেমন Binance, bKash Merchant) ও নম্বর/ID লিখে সেভ। মুছতে নাম লিখে বিবরণ খালি রাখুন।
৯. ডিপোজিট অনুমোদনে সবসময় USDT পরিমাণ লিখুন (টাকায় পেলে রেট হিসাব করে)। আগে নিজের অ্যাপে TxID মিলিয়ে নিন, একই TxID দুবার নয়।
১০. ইউজারের জব: "অপেক্ষমাণ জব" থেকে লিংক দেখে Approve বা Reject। Reject বা বন্ধ করলে বাকি টাকা ফেরত যায়। jobfee = আপনার কমিশন (%)।
১২. টাকার রেট (শুধু owner): সেটিংসে rate বেছে ১ USDT = কত টাকা লিখুন।
১৩. ডিজাইন ও থিম (শুধু owner): "ডিজাইন স্টুডিও" অংশে থিম, কালার, এনিমেশন, ফন্ট সাইজ এবং নামের পেছনের ব্যাকগ্রাউন্ড ইমেজ লাইভ পরিবর্তন করতে পারবেন।
১৪. ওয়ার্ক পাস: আইটেম টাইপ pass। নাম ঘরে লিখুন: পাসের নাম | দৈনিক পুরস্কার | কত দিন | অ্যাড লিংক। দাম = পাসের ফি। যেমন: Silver | 0.03 | 30 | https://...\n   সতর্কতা: দৈনিক পুরস্কারের মোট (পুরস্কার × দিন) আপনার আসল অ্যাড আয়ের চেয়ে বেশি হলে লোকসান হবে। আগে হিসাব করুন।
১৫. অ্যাড লাইব্রেরি (শুধু owner): কন্ট্রোল সেন্টারের "অ্যাড লিংক" অংশে নাম, https লিংক ও ছোট লেখা দিন। চালু থাকা অ্যাড Home-এ "স্পন্সরড" কার্ডে এবং ওয়ার্ক পাসের অ্যাড-দেখায় ঘুরে ঘুরে আসবে। বন্ধ/মুছতে বাটন চাপুন।
১৬. বাটন নিয়ন্ত্রণ: বাটন বেছে লুকান/দেখান বা নতুন নাম দিন। জব, টাস্ক, চ্যানেল ও অ্যাডমিন ⚙ Admin ট্যাবে।
১৭. বাটনের কাজ বদল (owner): বাটন বেছে "কাজ" থেকে ধরন (স্ক্রিন খোলা / তালিকা খোলা / লিংক / অনুরোধ) ও টার্গেট দিয়ে সেভ। খালি রেখে সেভ করলে আগের কাজ ফেরে।
১১. পাওয়ার দেওয়া: ⚙ Admin → Admins ট্যাবে টিক দিন। rq=অর্ডার/প্রুফ, jb=জব/আইটেম, st=নোটিশ/লিংক, dp=ডিপোজিট।"""
_cache, _ready = {}, []


async def indexes():
    if _ready:
        return
    db = J.B.db
    for coll, key in ((db.users, "ref_by"), (db.orders, [("status", 1), ("at", -1)]), (db.orders, [("uid", 1), ("at", -1)]),
                      (db.income, [("uid", 1), ("at", -1)]), (db.deposits, "uid"), (db.subs, "uid")):
        await coll.create_index(key)
    _ready.append(1)


PALETTES = {  # premium colours, owner only
    "ferrari": {"acc": "#ef4444", "sec": "#f97316"},
    "rolls": {"acc": "#3b82f6", "sec": "#6366f1"},
    "titanium": {"acc": "#94a3b8", "sec": "#64748b"},
    "racing": {"acc": "#10b981", "sec": "#059669"},
    "champagne": {"acc": "#e0a526", "sec": "#f59e0b"},
    "porsche": {"acc": "#f59e0b", "sec": "#eab308"},
    "sapphire": {"acc": "#2563eb", "sec": "#06b6d4"},
    "purple": {"acc": "#8b5cf6", "sec": "#ec4899"},
    "orange": {"acc": "#f97316", "sec": "#ef4444"},
    "silver": {"acc": "#cbd5e1", "sec": "#94a3b8"},
    "gold": {"acc": "#d4af37", "sec": "#f59e0b"},
    "amg": {"acc": "#00d2be", "sec": "#0ea5e9"},
}


def order(x):
    return {"id": str(x["_id"]), "uid": x["uid"], "kind": x["kind"], "text": x["text"], "price": x.get("price", 0) / J.B.U,
            "status": x.get("status") or "pending"}


async def stop(u, jid, admin):
    """Cancel a member-paid job and refund the unused slots. Returns "" for other jobs."""
    db, uid = J.B.db, u["_id"]
    j = await db.jobs.find_one({"_id": J.ObjectId(str(jid)), "each": {"$exists": True}})
    if not j:
        return ""
    if j["owner"] != uid and not admin:
        return "Not allowed"
    j = await db.jobs.find_one_and_update({"_id": j["_id"], "status": {"$in": ["pending", "active", "paused"]}},
                                          {"$set": {"status": "cancelled"}})
    if not j:
        return "আগেই বন্ধ হয়েছে"
    back = j["price"] * max(j["left"], 0)
    await db.users.update_one({"_id": j["owner"]}, {"$inc": {"dep": back}})
    return f"বন্ধ হয়েছে, ফেরত ${back / J.B.U:g}"


async def post(bot, uid, d):
    B = J.B
    s = await B.S()
    kind, title, url, chat = d.get("type"), str(d.get("title", "")).strip()[:80], str(d.get("url", "")).strip()[:300], None
    try:
        reward, slots = J.money(d.get("reward")), int(d.get("slots") or 0)
        if not title or kind not in ("tg", "link") or reward < J.MIN_REWARD or not 0 < slots <= 100_000:
            return f"নাম, পুরস্কার (কমপক্ষে {B.usd(J.MIN_REWARD)}) ও সংখ্যা ঠিক করুন"
        if kind == "tg":
            c = await bot.get_chat("@" + url.rstrip("/").split("/")[-1].lstrip("@"))
            if (await bot.get_chat_member(c.id, bot.id)).status != "administrator":
                return "আগে বটকে চ্যানেলের অ্যাডমিন করুন"
            chat, url = c.id, f"https://t.me/{c.username}"
        elif not url.startswith("https://"):
            return "লিংক https:// দিয়ে শুরু হতে হবে"
    except Exception:
        return "তথ্য ঠিক নেই"
    each = round(reward * (100 + s.get("jobfee", 10)) / 100)
    cost = each * slots
    r = await B.db.users.update_one({"_id": uid, "dep": {"$gte": cost}}, {"$inc": {"dep": -cost}})
    if not r.modified_count:
        return f"ডিপোজিট ব্যালেন্স কম। লাগবে ${cost / B.U:g}"
    await B.db.jobs.insert_one({"_id": J.ObjectId(), "owner": uid, "free": False, "type": kind, "title": title, "url": url,
                                "chat": chat, "reward": reward, "price": each, "each": each, "left": slots,
                                "status": "pending", "at": B.now()})
    await J.ping_admins(bot, f"💼 New member job from {uid}", "jb")
    return "জমা হয়েছে, অনুমোদনের পর চালু হবে"


def jobrow(j):
    return {"id": str(j["_id"]), "title": j["title"], "url": j["url"], "status": j["status"], "left": j["left"],
            "reward": j["reward"] / J.B.U}


def _safe_hex(val):
    val = str(val or "").strip()
    if not val:
        return ""
    if not HEX_RE.fullmatch(val):
        raise ValueError("bad color")
    return val.lower()


def _safe_hbg(val):
    val = str(val or "").strip()
    if not val:
        return ""
    if val.startswith("https://") and len(val) <= 500:
        return val
    if len(val) <= 260_000 and IMG_DATA_RE.fullmatch(val):
        return val
    raise ValueError("bad image")


def _apply_ui_batch(ui, cfg):
    if not isinstance(cfg, dict):
        raise ValueError("bad cfg")
    out = dict(ui)
    if "mode" in cfg:
        if cfg["mode"] not in ("light", "dark"):
            raise ValueError("bad mode")
        out["mode"] = cfg["mode"]
    if "skin" in cfg:
        if cfg["skin"] not in THEMES:
            raise ValueError("bad theme")
        out["skin"] = cfg["skin"]
    if "anim" in cfg:
        if cfg["anim"] not in ("ios", "snappy", "off"):
            raise ValueError("bad anim")
        out["anim"] = cfg["anim"]
    for flag_key in ("fire", "glow", "livebg", "glass"):
        if flag_key in cfg:
            out[flag_key] = bool(cfg[flag_key])
    if "fsize" in cfg:
        fs = int(cfg["fsize"])
        if not 12 <= fs <= 20:
            raise ValueError("bad font size")
        out["fsize"] = fs
    if "fstyle" in cfg:
        if cfg["fstyle"] not in FONTS:
            raise ValueError("bad font style")
        out["fstyle"] = cfg["fstyle"]
    if "hov" in cfg:
        hov = int(cfg["hov"])
        if not 0 <= hov <= 90:
            raise ValueError("bad overlay")
        out["hov"] = hov
    if "hbg" in cfg:
        hbg = _safe_hbg(cfg["hbg"])
        if hbg:
            out["hbg"] = hbg
        else:
            out.pop("hbg", None)
    if "c" in cfg and isinstance(cfg["c"], dict):
        colors = dict(out.get("c", {}))
        for k, v in cfg["c"].items():
            if k not in COLOR_KEYS:
                raise ValueError("bad color key")
            hx = _safe_hex(v)
            if hx:
                colors[k] = hx
            else:
                colors.pop(k, None)
        out["c"] = colors
    return out


async def data(uid, s, d):
    await indexes()
    hit = _cache.get(uid)
    if not hit or J.time.time() - hit[0] > 60:
        if len(_cache) > 3000:
            _cache.clear()
        hit = _cache[uid] = (J.time.time(), await stats_of(uid, s))
    db = J.B.db
    out = {**hit[1], "orders": [order(x) async for x in db.orders.find({"uid": uid}).sort("at", -1).limit(10)]}
    out["pay"] = s.get("pay", [])
    out["ads"] = [{"id": str(x["_id"]), "title": x["title"], "text": x.get("text", ""), "url": x["url"]}
                  async for x in db.ads.find({"on": True}).limit(10)]
    out["passes"] = [{"id": str(x["_id"]), "item": x["item"], "title": x["title"], "daily": x["daily"] / J.B.U, "url": x["url"],
                      "left": max(0, (x["end"] - J.B.now()).days + 1), "done": x.get("last") == J.today()}
                     async for x in J.B.db.passes.find({"uid": uid, "end": {"$gt": J.B.now()}}).limit(20)]
    out["ui"] = s.get("ui", {})
    out["rate"] = s.get("rate", 0)
    out["jobfee"] = s.get("jobfee", 10)
    out["myjobs"] = [jobrow(x) async for x in db.jobs.find({"owner": uid, "each": {"$exists": True}}).sort("at", -1).limit(10)]
    if J.B.is_admin(uid) and (uid == J.B.OWNER_ID or uid not in s["disabled_admins"]):
        st = d.get("status") if d.get("status") in ("pending", "processing", "done", "rejected") else "pending"
        q = {"status": {"$in": ["pending", None]} if st == "pending" else st}
        page = max(0, min(int(d.get("page") or 0), 500))
        perms = J.perms_of(s, uid)
        rows = [order(x) async for x in db.orders.find(q).sort("at", -1).skip(page * 20).limit(20)] if {"rq", "dp"} & perms else []
        pend = [jobrow(x) async for x in db.jobs.find({"status": "pending", "each": {"$exists": True}}).limit(20)] if "jb" in perms else []
        out["adm"] = {"ads": [{"id": str(x["_id"]), "title": x["title"], "url": x["url"], "on": x["on"], "clicks": x.get("clicks", 0)}
                              async for x in db.ads.find().sort("at", -1).limit(50)] if uid == J.B.OWNER_ID else [],
                      "perms": sorted(perms), "own": uid == J.B.OWNER_ID, "jobs": pend, "orders": rows, "status": st, "page": page, "guide": GUIDE, "users": await db.users.estimated_document_count(),
                      "waiting": await db.orders.count_documents({"status": {"$in": ["pending", None]}})}
    return out


async def admin(bot, uid, a, d):
    B = J.B
    db, s = B.db, await B.S(True)
    own, perms = uid == B.OWNER_ID, J.perms_of(s, uid)
    if not B.is_admin(uid) or (not own and uid in s["disabled_admins"]):
        return "Not allowed"
    if a == "view":
        return ""
    try:
        if a == "order" and (own or "rq" in perms):
            new = d.get("st")
            if new not in ("processing", "done", "rejected"):
                return "ভুল অবস্থা"
            x = await db.orders.find_one_and_update(
                {"_id": J.ObjectId(d["id"]), "kind": {"$ne": "x_dep"}, "status": {"$in": ["pending", "processing", None]}},
                {"$set": {"status": new, "by": uid}})
            if not x:
                return "অর্ডারটি আগেই শেষ হয়েছে"
            if new == "rejected" and x.get("price"):
                await db.users.update_one({"_id": x["uid"]}, {"$inc": {"dep": x["price"]}})
            await B.safe_send(bot, x["uid"], f"📦 Order: {new}")
        elif a == "job" and "jb" in perms:
            if d.get("st") != "ok":
                return await stop({"_id": uid}, d["id"], True)
            x = await db.jobs.find_one_and_update({"_id": J.ObjectId(d["id"]), "status": "pending"}, {"$set": {"status": "active"}})
            if not x:
                return "আগেই দেখা হয়েছে"
            B.spawn(J.announce_job(bot, x["owner"], x["title"], x["reward"]))
        elif a == "ui":
            if not own:
                return "শুধুমাত্র Owner ডিজাইন পরিবর্তন করতে পারবেন"
            kind, key, val = d.get("kind"), str(d.get("key", ""))[:40], str(d.get("value", "")).strip()
            ui = s.get("ui", {})
            if kind == "reset":
                ui = {}
            elif kind == "batch":
                ui = _apply_ui_batch(ui, d.get("cfg"))
            elif kind == "color" and key in COLOR_KEYS:
                hx = _safe_hex(val)
                colors = dict(ui.get("c", {}))
                if hx:
                    colors[key] = hx
                else:
                    colors.pop(key, None)
                ui = {**ui, "c": colors}
            elif kind == "preset" and key in PALETTES:
                ui = {**ui, "c": {**ui.get("c", {}), **PALETTES[key]}}
            elif kind == "skin" and key in THEMES:
                ui = {**ui, "skin": key}
            elif kind == "hbg":
                hbg = _safe_hbg(val)
                ui = {k: v for k, v in ui.items() if k != "hbg"}
                if hbg:
                    ui["hbg"] = hbg
            elif kind == "style":
                ui = _apply_ui_batch(ui, {key: val})
            elif kind == "action" and key and "." not in key and not key.startswith("$"):
                typ, _, tgt = val.partition(":")
                ok = (typ == "screen" and tgt in SCREENS) or (typ == "list" and tgt in TYPES) or \
                     (typ == "link" and tgt.startswith("https://") and len(tgt) <= 400) or (typ == "req" and 3 <= len(tgt) <= 60) or not val
                if not ok:
                    return "কাজের ধরন বা টার্গেট ঠিক নয়"
                act = {k: v for k, v in ui.get("a", {}).items() if k != key}
                ui = {**ui, "a": {**act, **({key: val} if val else {})}}
            elif kind == "mode" and key in ("light", "dark"):
                ui = {**ui, "mode": key}
            elif kind == "hide" and key and "." not in key and not key.startswith("$"):
                h = [k for k in ui.get("h", []) if k != key]
                ui = {**ui, "h": h if key in ui.get("h", []) else h + [key]}
            elif kind == "label" and key and "." not in key and not key.startswith("$") and len(val) <= 30:
                lab = {k: v for k, v in ui.get("l", {}).items() if k != key}
                ui = {**ui, "l": {**lab, **({key: val} if val else {})}}
            elif kind == "tint" and key and "." not in key and not key.startswith("$"):
                hx = _safe_hex(val)
                tints = dict(ui.get("t", {}))
                if hx:
                    tints[key] = hx
                else:
                    tints.pop(key, None)
                ui = {**ui, "t": tints}
            elif kind == "icon" and key and "." not in key and not key.startswith("$") and len(val) <= 8:
                icons = dict(ui.get("i", {}))
                if val:
                    icons[key] = val
                else:
                    icons.pop(key, None)
                ui = {**ui, "i": icons}
            else:
                return "ইনপুট ঠিক নেই"
            await B.set_s(ui=ui)
        elif a == "ad" and own:
            title, url = str(d.get("title", "")).strip()[:60], str(d.get("url", "")).strip()[:400]
            if not title or not url.startswith("https://"):
                return "নাম ও https:// লিংক দিন"
            await db.ads.insert_one({"title": title, "url": url, "text": str(d.get("text", "")).strip()[:140], "on": True,
                                     "clicks": 0, "at": B.now()})
        elif a in ("adtoggle", "addel") and own:
            q = {"_id": J.ObjectId(d["id"])}
            if a == "addel":
                await db.ads.delete_one(q)
            else:
                x = await db.ads.find_one(q)
                await db.ads.update_one(q, {"$set": {"on": not x["on"]}})
        elif a == "pay" and own:
            name, detail = str(d.get("name", "")).strip()[:40], str(d.get("detail", "")).strip()[:200]
            if not name:
                return "নাম লিখুন"
            rest = [p for p in s.get("pay", []) if p["name"] != name]
            await B.set_s(pay=rest + ([{"name": name, "detail": detail}] if detail else []))
        elif a in ("dep", "depno") and "dp" in perms:
            amt = units(d.get("amount")) if a == "dep" else 0
            if a == "dep" and not amt:
                return "পরিমাণ লিখুন"
            x = await db.orders.find_one_and_update(
                {"_id": J.ObjectId(d["id"]), "kind": "x_dep", **({} if own else {"uid": {"$ne": uid}}), "status": {"$in": ["pending", None]}},
                {"$set": {"status": "done" if amt else "rejected", "by": uid}})
            if not x:
                return "আগেই দেখা হয়েছে"
            if amt:
                await dep([x["uid"], amt / B.U])
            await B.safe_send(bot, x["uid"], "✅ Deposit added" if amt else "❌ Deposit rejected")
        elif a == "item" and (own or "jb" in perms):
            await additem([d.get("type"), d.get("price"), str(d.get("title", ""))[:200]])
        elif a == "delitem" and (own or "jb" in perms):
            await db.items.delete_one({"_id": str(d.get("id"))})
        elif a == "set" and (own or ("st" in perms and d.get("key") in ("notice", "support", *LINKS))):
            key, parts = d.get("key"), str(d.get("value", "")).split()
            if key == "notice":
                await setnotice(parts)
            elif key == "gift":
                await addgift(parts)
            elif key == "spin":
                await setspin(parts)
            elif key == "target":
                await settarget(parts)
            elif key in ("gen2", "gen3"):
                await B.set_s(**{key: units(parts[0])})
            elif key in LINKS:
                await setlink([key, parts[0]])
            elif key == "support":
                await B.set_s(support=parts[0].lstrip("@"))
            elif key == "payid":
                await B.set_s(payid=str(int(parts[0])))
            elif key == "rate":
                rate = float(parts[0])
                if not 0 <= rate <= 1000:
                    return "রেট ঠিক নয়"
                await B.set_s(rate=rate)
            elif key == "jobfee":
                await B.set_s(jobfee=J.percent(parts[0]))
            elif key == "fee":
                await B.set_s(fee=J.percent(parts[0]))
            elif key == "minwd":
                await B.set_s(minwd=J.money(parts[0]))
            elif key == "checkin":
                await B.set_s(checkin=J.bonus_amount(parts[0]))
            else:
                return "অজানা সেটিং"
        else:
            return "অনুমতি নেই"
    except (ValueError, IndexError, KeyError, TypeError):
        return "ইনপুট ঠিক নেই"
    _cache.clear()
    return "✅ হয়েছে"


async def stats_of(uid, s):
    db, U, start = J.B.db, J.B.U, J.day_start()
    day = __import__("datetime").timedelta(days=1)

    def meta(x):
        if x["type"] != "pass":
            return {}
        try:
            daily, days, url = x["answer"].split(None, 2)
            return {"daily": float(daily), "days": int(days), "url": url}
        except ValueError:
            return {}

    items = [{"id": x["_id"], "type": x["type"], "title": x["title"], "price": x["price"] / U, **meta(x)}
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
    _cache.pop(uid, None)
    if a.startswith("x_a_"):
        return await admin(bot, uid, a[4:], d)
    if a == "x_pass":
        it = await B.db.items.find_one({"_id": str(d.get("id")), "type": "pass"})
        try:
            daily, days, url = it["answer"].split(None, 2)
            daily, days = units(daily), int(days)
        except (TypeError, KeyError, ValueError):
            return "প্ল্যান ঠিক নেই"
        if await B.db.passes.find_one({"uid": uid, "item": it["_id"], "end": {"$gt": B.now()}}):
            return "এই পাস আগে থেকেই চালু আছে"
        r = await B.db.users.update_one({"_id": uid, "dep": {"$gte": it["price"]}}, {"$inc": {"dep": -it["price"]}})
        if not r.modified_count:
            return "ডিপোজিট ব্যালেন্স যথেষ্ট নয়"
        await B.db.passes.insert_one({"uid": uid, "item": it["_id"], "title": it["title"], "daily": daily, "url": url,
                                      "end": B.now() + __import__("datetime").timedelta(days=days), "at": B.now()})
        return "✅ পাস চালু হয়েছে"
    if a == "x_adclick":
        try:
            await B.db.ads.update_one({"_id": J.ObjectId(str(d.get("id")))}, {"$inc": {"clicks": 1}})
        except Exception:
            pass
        return ""
    if a == "x_passclaim":
        r = await B.db.passes.find_one_and_update({"_id": J.ObjectId(str(d.get("id"))), "uid": uid, "end": {"$gt": B.now()},
                                                   "last": {"$ne": J.today()}}, {"$set": {"last": J.today()}})
        if not r:
            return "আজকের পুরস্কার নেওয়া হয়ে গেছে"
        await earned(uid, r["daily"])
        return f"✅ ${r['daily'] / U:g} যোগ হয়েছে"
    if a == "x_buy":
        it = await B.db.items.find_one({"_id": str(d.get("id")), "type": {"$in": ["service", "premium"]}})
        text = str(d.get("text", "")).strip()[:300]
        if not it or len(text) < 3:
            return "লিংক বা ইউজারনেম লিখুন"
        r = await B.db.users.update_one({"_id": uid, "dep": {"$gte": it["price"]}}, {"$inc": {"dep": -it["price"]}})
        if not r.modified_count:
            return "ডিপোজিট ব্যালেন্স যথেষ্ট নয়"
        await B.db.orders.insert_one({"uid": uid, "kind": "service", "text": f"{it['title']} — {text}", "price": it["price"],
                                      "status": "pending", "at": B.now()})
        await J.ping_admins(bot, f"🛒 New service order from {uid}")
        return "অর্ডার হয়েছে"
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
        await db.orders.insert_one({"uid": uid, "kind": a, "text": text, "status": "pending", "at": B.now()})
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
    answer = answer.replace("|", " ")
    if kind not in TYPES or not title.strip() or (kind in ("typing", "quiz", "pass") and not answer.strip()):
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
