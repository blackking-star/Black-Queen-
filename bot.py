"""
Refer Bot v6 — force-join, one-account-per-device verification (Telegram Mini App), tiered withdrawals (3 → 6 → 10),
manual Binance payout (admin approves inside the bot). Deploy: GitHub + Render. DB: MongoDB Atlas.
"""
import os, json, hmac, hashlib, time, asyncio, logging, datetime as dt
from urllib.parse import parse_qsl
from aiohttp import web
from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from motor.motor_asyncio import AsyncIOMotorClient
from telegram import (Update, InlineKeyboardButton as IB, InlineKeyboardMarkup as IM, ReplyKeyboardMarkup,
                      WebAppInfo, ReplyKeyboardRemove, BotCommand, BotCommandScopeChat, BotCommandScopeDefault)
from telegram.error import RetryAfter
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("referbot")

env = os.environ.get
BOT_TOKEN = os.environ["BOT_TOKEN"]
MONGO_URI = os.environ["MONGO_URI"]
OWNER_ID = int(env("OWNER_ID", "0") or 0)
ADMIN_IDS = {int(x) for x in env("ADMIN_IDS", "").split(",") if x.strip()} | ({OWNER_ID} if OWNER_ID else set())
BASE_URL = (env("PUBLIC_URL") or env("RENDER_EXTERNAL_URL", "")).rstrip("/")
PORT = int(env("PORT", "10000"))
WEBHOOK_SECRET = env("WEBHOOK_SECRET", "")
LOG_CHANNEL = int(env("LOG_CHANNEL_ID", "0") or 0)  # optional private channel: write-only activity log
HERE = os.path.dirname(os.path.abspath(__file__))

U = 1_000_000  # 1 USDT = 1,000,000 micro (integer math, no float errors)
DEFAULTS = {"reward": 18_000, "budget": 18 * U, "credited": 0, "paid_out": 0, "active": True,
            "tiers": [3, 6, 10], "disabled_admins": [], "budget_alerted": False}

db = AsyncIOMotorClient(MONGO_URI)["referbot"]
now = lambda: dt.datetime.now(dt.timezone.utc)
usd = lambda m: f"${m / U:,.3f}"
is_admin = lambda uid: uid in ADMIN_IDS
menu_for = lambda uid: ADMIN_MENU if uid in ADMIN_IDS else MENU  # admins/owner get the extra 📋 button

MENU = ReplyKeyboardMarkup([["🔗 রেফার লিংক", "💰 ব্যালেন্স"], ["💸 উইথড্র"]], resize_keyboard=True)
ADMIN_MENU = ReplyKeyboardMarkup([["🔗 রেফার লিংক", "💰 ব্যালেন্স"], ["💸 উইথড্র"], ["📋 উইথড্র রিপোর্ট"]], resize_keyboard=True)
MENU_WORDS = ("💰", "🔗", "💸", "📋")
NO_BONUS = "⚠️ এই অ্যাকাউন্টে রেফার বোনাস প্রযোজ্য নয়।"
WALLET_PROMPT = "👛 আপনার Binance Pay ID পাঠান (অথবা প্রোফাইলের UID)।\nBinance অ্যাপে Pay সেকশনে আপনার Pay ID দেখা যায়।"


_s_cache = {"t": 0, "v": None}  # settings are read on almost every action → keep them 10s in RAM (saves DB ops)


async def S(fresh=False):
    if fresh or _s_cache["v"] is None or time.time() - _s_cache["t"] > 10:
        _s_cache["v"] = {**DEFAULTS, **(await db.settings.find_one({"_id": "main"}) or {})}
        _s_cache["t"] = time.time()
    return _s_cache["v"]


async def set_s(**kw):
    await db.settings.update_one({"_id": "main"}, {"$set": kw}, upsert=True)
    _s_cache["t"] = 0


async def safe_send(bot, uid, text, **kw):
    for _ in range(2):
        try:
            return await bot.send_message(uid, text, **kw)
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
        except Exception:
            return None


_bg = set()


def log_event(bot, text):
    """Best-effort, write-only copy of important events into the private log channel (never read back)."""
    if LOG_CHANNEL:
        t = asyncio.create_task(safe_send(bot, LOG_CHANNEL, text))
        _bg.add(t)
        t.add_done_callback(_bg.discard)


async def notify_admins(bot, text, **kw):
    log_event(bot, text)
    for a in ADMIN_IDS:
        await safe_send(bot, a, text, **kw)


# ======================= Force join & gate =======================
class CheckError(Exception):
    pass


_ch_cache = {"t": 0, "v": []}  # channel list changes rarely → 60s in RAM, cleared on /addch /delch


async def get_channels():
    if time.time() - _ch_cache["t"] > 60:
        _ch_cache["v"] = [c async for c in db.channels.find()]
        _ch_cache["t"] = time.time()
    return _ch_cache["v"]


_joined_until = {}  # uid -> time until which "joined all channels" is trusted (saves Telegram API calls)


async def missing_channels(bot, uid, fresh=False, strict=False):
    """Channels the user has NOT joined. fresh=True skips the 60s cache.
    strict=True raises CheckError on Telegram errors instead of treating them as 'not joined'."""
    if not fresh and _joined_until.get(uid, 0) > time.time():
        return []
    miss = []
    for ch in await get_channels():
        for _ in range(2):
            try:
                m = await bot.get_chat_member(ch["_id"], uid)
                if m.status in ("left", "kicked") or (m.status == "restricted" and not m.is_member):
                    miss.append(ch)
                break
            except RetryAfter as e:
                await asyncio.sleep(e.retry_after + 1)
            except Exception as e:
                log.warning("join check failed %s: %s", ch["_id"], e)
                if strict:
                    raise CheckError(str(e))
                miss.append(ch)
                break
        else:
            if strict:
                raise CheckError("rate limit")
            miss.append(ch)
    if not miss:
        if len(_joined_until) > 50000:
            _joined_until.clear()
        _joined_until[uid] = time.time() + 60
    return miss


def join_kb(chs):
    rows = [[IB(f"📢 {c.get('title') or c['_id']}", url=c["link"])] for c in chs]
    rows.append([IB("✅ জয়েন করেছি", callback_data="check")])
    return IM(rows)


def verify_kb():
    return IM([[IB("✅ ভেরিফাই করুন", web_app=WebAppInfo(f"{BASE_URL}/verify"))]])


async def hide_menu(bot, uid):
    """Remove the 🔗/💰/💸 buttons from the user's screen (they stay on screen otherwise)."""
    m = await safe_send(bot, uid, "🔒", reply_markup=ReplyKeyboardRemove())
    if m:
        try:
            await m.delete()
        except Exception:
            pass


async def gate(bot, uid, doc, fresh=False):
    """True if user may use the bot; otherwise sends the right next step.
    The user must be a member of EVERY channel in db.channels (checked one by one)."""
    if doc.get("banned"):
        await safe_send(bot, uid, "⛔ আপনার অ্যাকাউন্ট ব্লক করা হয়েছে।")
        return False
    miss = await missing_channels(bot, uid, fresh=fresh)
    if miss:
        await hide_menu(bot, uid)  # refer / balance / withdraw buttons disappear until ALL channels are joined
        await safe_send(bot, uid, "⚠️ বট ব্যবহার করতে নিচের সব চ্যানেলে জয়েন করে ✅ চাপুন:", reply_markup=join_kb(miss))
        return False
    if not doc.get("verified"):
        await safe_send(bot, uid, "✅ চ্যানেল জয়েন সম্পন্ন!\nএখন নিচের বাটনে চাপ দিয়ে ভেরিফাই করুন:",
                        reply_markup=verify_kb())
        return False
    return True


# ======================= Money helpers (balance is derived, never stored) =======================
async def balance_of(uid):
    r = await db.referrals.aggregate([{"$match": {"referrer": uid, "status": "credited"}},
                                      {"$group": {"_id": None, "t": {"$sum": "$amount"}, "n": {"$sum": 1}}}]).to_list(1)
    return (r[0]["t"], r[0]["n"]) if r else (0, 0)


async def wd_count(uid):
    return await db.withdrawals.count_documents({"uid": uid, "status": {"$in": ["pending", "paid"]}})


def tier_need(tiers, count):
    return tiers[min(count, len(tiers) - 1)]


async def credit_referrer(bot, user):
    rid = user.get("ref_by")
    if not rid:
        return
    ref = await db.users.find_one({"_id": rid})
    if not ref or ref.get("banned") or ref.get("device_dup") or not ref.get("verified"):
        return
    s = await S()
    reward = s["reward"]
    ok = await db.settings.find_one_and_update(
        {"_id": "main", "active": True, "$expr": {"$lte": [{"$add": ["$credited", reward]}, "$budget"]}},
        {"$inc": {"credited": reward}})
    if not ok:
        if not s["budget_alerted"]:
            await set_s(budget_alerted=True)
            await notify_admins(bot, "⚠️ বাজেট শেষ বা ক্যাম্পেইন পজ। নতুন রেফার আর ক্রেডিট হচ্ছে না।")
        return
    try:  # _id = referred user → one user can NEVER be credited twice
        await db.referrals.insert_one({"_id": user["_id"], "referrer": rid, "amount": reward,
                                       "status": "credited", "at": now()})
    except DuplicateKeyError:
        await db.settings.update_one({"_id": "main"}, {"$inc": {"credited": -reward}})
        return
    await db.users.update_one({"_id": rid}, {"$inc": {"refs": 1}})
    await safe_send(bot, rid, f"🎉 নতুন রেফার ভেরিফাইড: {user['name']}\n➕ {usd(reward)} যোগ হয়েছে!")


# ======================= Verification (Mini App) — one account per device =======================
def check_init_data(init_data):
    try:
        data = dict(parse_qsl(init_data, keep_blank_values=True, strict_parsing=True))
    except ValueError:
        return None
    h = data.pop("hash", None)
    if not h:
        return None
    dcs = "\n".join(f"{k}={v}" for k, v in sorted(data.items()))
    secret = hmac.new(b"WebAppData", BOT_TOKEN.encode(), hashlib.sha256).digest()
    if not hmac.compare_digest(hmac.new(secret, dcs.encode(), hashlib.sha256).hexdigest(), h):
        return None
    if time.time() - int(data.get("auth_date", "0")) > 3600:
        return None
    return json.loads(data.get("user", "{}"))


async def claim(kind, key, uid):
    """Register key for uid (atomic). Returns the OTHER uid if key already belongs to someone else."""
    try:
        await db.devices.insert_one({"_id": f"{kind}:{key}", "uid": uid, "at": now()})
        return None
    except DuplicateKeyError:
        d = await db.devices.find_one({"_id": f"{kind}:{key}"})
        return None if d and d["uid"] == uid else (d or {}).get("uid", -1)


async def do_verify(bot, uid, lid, fp):
    doc = await db.users.find_one({"_id": uid})
    if not doc:
        return {"ok": False, "msg": "আগে বটে /start দিন।"}
    if doc.get("banned"):
        return {"ok": False, "msg": "⛔ অ্যাকাউন্ট ব্লক করা।"}
    if doc.get("verified"):
        return {"ok": True, "msg": "✅ আগেই ভেরিফাইড।"}
    if await missing_channels(bot, uid, fresh=True):
        return {"ok": False, "msg": "❌ আগে সব চ্যানেলে জয়েন করুন।"}
    owner = await claim("lid", lid, uid)          # hidden device ID → BLOCKS double accounts
    fp_match = await claim("fp", fp, uid) if fp else None   # fingerprint → only a warning, never blocks
    dup = bool(owner)
    user = await db.users.find_one_and_update(
        {"_id": uid, "verified": False},
        {"$set": {"verified": True, "verified_at": now(), "device_dup": dup, "dup_of": owner,
                  "lid": lid, "fp_flag": fp_match}})
    if not user:
        return {"ok": True, "msg": "✅ আগেই ভেরিফাইড।"}
    if dup:
        msg = NO_BONUS
        await notify_admins(bot, f"🚫 ডাবল অ্যাকাউন্ট: {uid} ({doc['name']}) — আগের অ্যাকাউন্ট {owner}\nভুল হলে: /undup {uid}")
    else:
        await credit_referrer(bot, user)
        log_event(bot, f"✅ verified: {uid} ({doc['name']}) ref_by={doc.get('ref_by')}")
        msg = "🎉 ভেরিফিকেশন সম্পন্ন! এখন রেফার করে আয় শুরু করুন।"
        if fp_match:
            await notify_admins(bot, f"👀 সন্দেহজনক (একই মডেলের ফোনও হতে পারে): {uid} ({doc['name']}) "
                                     f"মিলেছে {fp_match}-এর সাথে। বোনাস আটকানো হয়নি। দেখতে: /user {uid}")
    await safe_send(bot, uid, msg, reply_markup=menu_for(uid))
    return {"ok": not dup, "msg": msg}


async def api_verify(request):
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "msg": "bad request"}, status=400)
    user = check_init_data(str(body.get("initData", "")))
    if not user or "id" not in user:
        return web.json_response({"ok": False, "msg": "❌ যাচাই ব্যর্থ। বটের বাটন থেকে আবার খুলুন।"})
    lid, fp = str(body.get("lid", "")), str(body.get("fp", ""))
    if not (16 <= len(lid) <= 64 and lid.isalnum()):
        return web.json_response({"ok": False, "msg": "❌ ফোনের তথ্য পাওয়া যায়নি, আবার চেষ্টা করুন।"})
    if not (len(fp) == 64 and fp.isalnum()):
        fp = ""
    return web.json_response(await do_verify(request.app["ptb"].bot, int(user["id"]), lid, fp))


# ======================= Withdraw (manual Binance payment by admin) =======================
async def reject_wd(bot, wid, by, reason):
    wd = await db.withdrawals.find_one_and_update({"_id": wid, "status": "pending"},
                                                  {"$set": {"status": "rejected", "by": by, "reason": reason, "done": now()}})
    if not wd:
        return None
    await db.referrals.update_many({"wd": wid, "status": "withdrawn"}, {"$set": {"status": "credited"}, "$unset": {"wd": ""}})
    await safe_send(bot, wd["uid"], f"❌ আপনার {usd(wd['amount'])} উইথড্র বাতিল হয়েছে, টাকা ব্যালেন্সে ফেরত এসেছে।")
    return wd


async def withdraw(bot, doc):
    uid = doc["_id"]
    if doc.get("device_dup"):
        return NO_BONUS
    if not doc.get("wallet"):
        return "❌ আগে 👛 Binance Pay ID সেট করুন।"
    lock = await db.users.find_one_and_update(
        {"_id": uid, "$or": [{"wd_lock": None}, {"wd_lock": {"$lt": now() - dt.timedelta(minutes=2)}}]},
        {"$set": {"wd_lock": now()}})
    if not lock:
        return "⏳ আপনার রিকোয়েস্ট প্রসেস হচ্ছে, একটু অপেক্ষা করুন।"
    try:
        if await db.withdrawals.find_one({"uid": uid, "status": "pending"}):
            return "⏳ আপনার আগের উইথড্র রিকোয়েস্ট এখনো পেন্ডিং আছে।"
        s = await S()
        valid, revoked = [], 0
        try:
            async for r in db.referrals.find({"referrer": uid, "status": "credited"}):
                ru = await db.users.find_one({"_id": r["_id"]})
                if ru and not ru.get("banned") and not await missing_channels(bot, r["_id"], fresh=True, strict=True):
                    valid.append(r)
                else:  # referred user really left a channel / banned → reward cancelled, budget returned
                    x = await db.referrals.update_one({"_id": r["_id"], "status": "credited"}, {"$set": {"status": "revoked"}})
                    if x.modified_count:
                        await db.settings.update_one({"_id": "main"}, {"$inc": {"credited": -r["amount"]}})
                        await db.users.update_one({"_id": uid}, {"$inc": {"refs": -1}})
                        revoked += 1
        except CheckError:
            return "⏳ চ্যানেল চেক করা যায়নি, একটু পরে আবার চেষ্টা করুন।"
        note = f"\n⚠️ {revoked}টি রেফার চ্যানেল লিভ করায় বাতিল হয়েছে।" if revoked else ""
        need = tier_need(s["tiers"], await wd_count(uid))
        if len(valid) < need:
            return f"❌ টাকা তুলতে আরও {need - len(valid)} জন রেফার লাগবে।{note}"
        amount = sum(r["amount"] for r in valid)
        wid, ids = ObjectId(), [r["_id"] for r in valid]
        await db.withdrawals.insert_one({"_id": wid, "uid": uid, "amount": amount, "wallet": doc["wallet"],
                                         "refs": ids, "status": "pending", "created": now()})
        m = await db.referrals.update_many({"_id": {"$in": ids}, "status": "credited"},
                                           {"$set": {"status": "withdrawn", "wd": wid}})
        if m.modified_count != len(ids):
            await reject_wd(bot, wid, 0, "ledger mismatch")
            return "❌ একটি সমস্যা হয়েছে, আবার চেষ্টা করুন।"
        kb = IM([[IB("✅ Paid", callback_data=f"wd:ok:{wid}"), IB("❌ Reject", callback_data=f"wd:no:{wid}")]])
        await notify_admins(bot, f"💸 নতুন উইথড্র রিকোয়েস্ট\nইউজার: {doc['name']} (@{doc.get('username')})\nID: {uid}\n"
                                 f"পরিমাণ: {usd(amount)} USDT\nBinance Pay ID: {doc['wallet']}\nরেফার: {len(ids)}টি\n\n"
                                 "আগে Binance Pay দিয়ে ওই ID-তে টাকা পাঠান, তারপর ✅ Paid চাপুন।", reply_markup=kb)
        return f"✅ {usd(amount)} উইথড্র রিকোয়েস্ট পাঠানো হয়েছে। অ্যাডমিন যাচাই করে আপনার Binance Pay-তে পাঠাবেন।{note}"
    finally:
        await db.users.update_one({"_id": uid}, {"$unset": {"wd_lock": ""}})


async def on_wd(update: Update, ctx):
    q = update.callback_query
    aid = q.from_user.id
    if not is_admin(aid):
        return await q.answer("শুধু অ্যাডমিন", show_alert=True)
    if aid != OWNER_ID and aid in (await S())["disabled_admins"]:
        return await q.answer("🔒 আপনার অ্যাডমিন ক্ষমতা বন্ধ — শুধু দেখতে পারবেন।", show_alert=True)
    _, act, wid = q.data.split(":")
    wid = ObjectId(wid)
    if act == "ok":
        wd = await db.withdrawals.find_one_and_update({"_id": wid, "status": "pending"},
                                                      {"$set": {"status": "paid", "by": aid, "done": now()}})
        if wd:
            await db.settings.update_one({"_id": "main"}, {"$inc": {"paid_out": wd["amount"]}})
            await safe_send(ctx.bot, wd["uid"], f"✅ {usd(wd['amount'])} আপনার Binance-এ পাঠানো হয়েছে!")
    else:
        wd = await reject_wd(ctx.bot, wid, aid, "admin")
    if not wd:
        return await q.answer("এটা আগেই প্রসেস হয়েছে", show_alert=True)
    await q.answer("✅ হয়েছে")
    log_event(ctx.bot, f"{'✅ PAID' if act == 'ok' else '❌ REJECTED'} | user {wd['uid']} | {usd(wd['amount'])} | by {aid}")
    try:
        await q.edit_message_text(q.message.text + f"\n\n➡️ {'✅ PAID' if act == 'ok' else '❌ REJECTED'} — {q.from_user.first_name}")
    except Exception:
        pass


# ======================= User handlers =======================
async def start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    doc = await db.users.find_one({"_id": u.id})
    if not doc:
        ref = None
        if ctx.args and ctx.args[0].startswith("r") and ctx.args[0][1:].isdigit():
            rid = int(ctx.args[0][1:])
            if rid != u.id and await db.users.find_one({"_id": rid, "verified": True, "banned": False, "device_dup": False}):
                ref = rid
        doc = {"_id": u.id, "name": u.full_name, "username": u.username, "ref_by": ref, "verified": False,
               "device_dup": False, "refs": 0, "wallet": None, "banned": False, "created": now()}
        try:
            await db.users.insert_one(doc)
        except DuplicateKeyError:
            doc = await db.users.find_one({"_id": u.id})
    if await gate(ctx.bot, u.id, doc):
        await update.message.reply_text(f"👋 স্বাগতম {u.first_name}!", reply_markup=menu_for(u.id))


async def on_check(update: Update, ctx):
    q = update.callback_query
    uid = q.from_user.id
    if await missing_channels(ctx.bot, uid, fresh=True):
        return await q.answer("❌ এখনো সব চ্যানেলে জয়েন করেননি!", show_alert=True)
    await q.answer("✅")
    doc = await db.users.find_one({"_id": uid})
    if not doc:
        return await safe_send(ctx.bot, uid, "শুরু করতে /start দিন")
    if await gate(ctx.bot, uid, doc):
        await safe_send(ctx.bot, uid, "✅ সব ঠিক আছে! মেনু থেকে কাজ করুন।", reply_markup=menu_for(uid))


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    t = update.message.text.strip()
    doc = await db.users.find_one({"_id": uid})
    if not doc:
        return await update.message.reply_text("শুরু করতে /start দিন")

    if t.startswith("📋") and is_admin(uid):  # admin/owner only: withdraw report
        text, kb = await wd_report()
        return await update.message.reply_text(text, reply_markup=kb)

    live = t.startswith("💸") or bool(ctx.user_data.get("await"))  # money actions: live check; others: 60s cache
    if not await gate(ctx.bot, uid, doc, fresh=live):  # EVERY channel checked before anything else
        ctx.user_data.pop("await", None)
        return

    if ctx.user_data.get("await") and not t.startswith(MENU_WORDS):  # waiting for the user's Pay ID
        if not (t.isdigit() and 6 <= len(t) <= 15):
            return await update.message.reply_text("❌ সঠিক Binance Pay ID দিন — শুধু সংখ্যা।")
        mode = ctx.user_data.pop("await")
        await db.users.update_one({"_id": uid}, {"$set": {"wallet": t}})
        doc["wallet"] = t
        if mode == "wallet_withdraw":  # first withdraw: save ID and continue straight to the request
            return await update.message.reply_text(await withdraw(ctx.bot, doc), reply_markup=menu_for(uid))
        return await update.message.reply_text(f"✅ Pay ID সেভ হয়েছে: {t}", reply_markup=menu_for(uid))
    ctx.user_data.pop("await", None)

    s = await S()
    if t.startswith("🔗"):
        if doc.get("device_dup"):
            return await update.message.reply_text(NO_BONUS)
        await update.message.reply_text(
            f"🔗 আপনার রেফার লিংক:\nhttps://t.me/{ctx.bot.username}?start=r{uid}\n\n"
            f"প্রতি সফল রেফারে {usd(s['reward'])}।")
    elif t.startswith("💰"):
        bal, _ = await balance_of(uid)
        text = f"💰 ব্যালেন্স: {usd(bal)}\n👥 মোট রেফার: {doc.get('refs', 0)}"
        if doc.get("wallet"):
            text += f"\n👛 Pay ID: {doc['wallet']}"
        if doc.get("device_dup"):
            text += f"\n\n{NO_BONUS}"
        kb = IM([[IB("✏️ Pay ID বদলান", callback_data="chg")]]) if doc.get("wallet") else None
        await update.message.reply_text(text, reply_markup=kb)
    elif t.startswith("💸"):
        if not doc.get("wallet") and not doc.get("device_dup"):
            ctx.user_data["await"] = "wallet_withdraw"
            return await update.message.reply_text(WALLET_PROMPT)
        await update.message.reply_text(await withdraw(ctx.bot, doc))
    else:
        await update.message.reply_text("নিচের মেনু থেকে বেছে নিন।", reply_markup=menu_for(uid))


async def on_chg(update: Update, ctx):
    q = update.callback_query
    await q.answer()
    doc = await db.users.find_one({"_id": q.from_user.id})
    if not doc or not await gate(ctx.bot, q.from_user.id, doc, fresh=True):
        return
    ctx.user_data["await"] = "wallet"
    await safe_send(ctx.bot, q.from_user.id, WALLET_PROMPT)


# ======================= Admin withdraw report =======================
WD_ICON = {"pending": "⏳", "paid": "✅", "rejected": "❌"}
WD_KEY = {"p": "pending", "d": "paid", "r": "rejected"}
WD_PAGE = 8


def bd(t):
    return (t + dt.timedelta(hours=6)).strftime("%d-%m %H:%M")  # Bangladesh time


async def wd_report():
    agg = {x["_id"]: x async for x in db.withdrawals.aggregate(
        [{"$group": {"_id": "$status", "n": {"$sum": 1}, "t": {"$sum": "$amount"}}}])}
    g = lambda k: (agg.get(k, {}).get("n", 0), agg.get(k, {}).get("t", 0))
    (pn, pt), (dn, dtt), (rn, rt) = g("pending"), g("paid"), g("rejected")
    text = (f"📋 উইথড্র রিপোর্ট\n\nমোট রিকোয়েস্ট: {pn + dn + rn}টি\n"
            f"⏳ পেন্ডিং (বাকি): {pn}টি — {usd(pt)}\n"
            f"✅ পেইড (দেওয়া হয়েছে): {dn}টি — {usd(dtt)}\n"
            f"❌ বাতিল: {rn}টি — {usd(rt)}")
    kb = IM([[IB(f"⏳ পেন্ডিং ({pn})", callback_data="wl:p:0"), IB(f"✅ পেইড ({dn})", callback_data="wl:d:0")],
             [IB(f"❌ বাতিল ({rn})", callback_data="wl:r:0"), IB("📜 সব", callback_data="wl:a:0")]])
    return text, kb


async def wd_page(key, page):
    q = {} if key == "a" else {"status": WD_KEY[key]}
    total = await db.withdrawals.count_documents(q)
    pages = max(1, -(-total // WD_PAGE))
    page = min(max(page, 0), pages - 1)
    rows = await db.withdrawals.find(q).sort("created", -1).skip(page * WD_PAGE).limit(WD_PAGE).to_list(WD_PAGE)
    us = {u["_id"]: u async for u in db.users.find({"_id": {"$in": [r["uid"] for r in rows]}}, {"name": 1, "username": 1})}
    title = {"a": "📜 সব উইথড্র", "p": "⏳ পেন্ডিং উইথড্র", "d": "✅ পেইড উইথড্র", "r": "❌ বাতিল উইথড্র"}[key]
    lines = [f"{title} — মোট {total}টি (পেজ {page + 1}/{pages})\n"]
    for i, r in enumerate(rows, page * WD_PAGE + 1):
        u = us.get(r["uid"], {})
        who = f"{u.get('name', '?')}" + (f" (@{u['username']})" if u.get("username") else "")
        done = f" → {bd(r['done'])}" if r.get("done") else ""
        lines.append(f"{i}. {WD_ICON.get(r['status'], '•')} {who} | ID {r['uid']}\n"
                     f"   {usd(r['amount'])} | Pay ID: {r['wallet']}\n   {bd(r['created'])}{done}")
    if not rows:
        lines.append("কিছু নেই।")
    nav = []
    if page > 0:
        nav.append(IB("◀️ আগের", callback_data=f"wl:{key}:{page - 1}"))
    if page < pages - 1:
        nav.append(IB("পরের ▶️", callback_data=f"wl:{key}:{page + 1}"))
    kb = [nav] if nav else []
    if key == "p" and total:
        kb.append([IB("📨 বাটনসহ পাঠান (Paid/Reject)", callback_data="wl:b:0")])
    kb.append([IB("🔙 রিপোর্ট", callback_data="wl:s:0")])
    return "\n".join(lines), IM(kb)


async def on_wl(update: Update, ctx):
    q = update.callback_query
    if not is_admin(q.from_user.id):
        return await q.answer("শুধু অ্যাডমিন", show_alert=True)
    _, key, page = q.data.split(":")
    if key == "b":  # re-send every pending request with its Paid/Reject buttons
        n = 0
        async for w in db.withdrawals.find({"status": "pending"}).sort("created", 1).limit(20):
            u = await db.users.find_one({"_id": w["uid"]}) or {}
            kb = IM([[IB("✅ Paid", callback_data=f"wd:ok:{w['_id']}"), IB("❌ Reject", callback_data=f"wd:no:{w['_id']}")]])
            await safe_send(ctx.bot, q.from_user.id,
                            f"💸 পেন্ডিং উইথড্র\nইউজার: {u.get('name')} (@{u.get('username')})\nID: {w['uid']}\n"
                            f"পরিমাণ: {usd(w['amount'])} USDT\nBinance Pay ID: {w['wallet']}\nরেফার: {len(w.get('refs', []))}টি\n\n"
                            "আগে Binance Pay দিয়ে ওই ID-তে টাকা পাঠান, তারপর ✅ Paid চাপুন।", reply_markup=kb)
            n += 1
        return await q.answer(f"{n}টি পেন্ডিং পাঠানো হয়েছে" if n else "কোনো পেন্ডিং নেই", show_alert=not n)
    text, kb = await (wd_report() if key == "s" else wd_page(key, int(page)))
    await q.answer()
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except Exception:
        pass  # "message is not modified"


# ======================= Admin =======================
def admin_only(fn):  # any admin, even a disabled one → view-only commands
    async def w(update: Update, ctx):
        if update.effective_user and is_admin(update.effective_user.id):
            return await fn(update, ctx)
    return w


def admin_act(fn):  # only ENABLED admins → commands that change anything
    async def w(update: Update, ctx):
        u = update.effective_user
        if not u or not is_admin(u.id):
            return
        if u.id != OWNER_ID and u.id in (await S())["disabled_admins"]:
            return await update.message.reply_text("🔒 আপনার অ্যাডমিন ক্ষমতা বন্ধ করা আছে — শুধু দেখতে পারবেন।")
        return await fn(update, ctx)
    return w


@admin_only
async def withdraws_cmd(update, ctx):
    text, kb = await wd_report()
    await update.message.reply_text(text, reply_markup=kb)


def owner_only(fn):
    async def w(update: Update, ctx):
        if update.effective_user and OWNER_ID and update.effective_user.id == OWNER_ID:
            return await fn(update, ctx)
    return w


ADMIN_CMDS = [("admin", "অ্যাডমিন প্যানেল"), ("addch", "চ্যানেল যোগ"), ("delch", "চ্যানেল বাদ"), ("channels", "চ্যানেল লিস্ট"),
              ("stats", "পরিসংখ্যান"), ("withdraws", "উইথড্র রিপোর্ট"), ("setreward", "প্রতি রেফার"), ("setbudget", "মোট বাজেট"),
              ("settiers", "উইথড্র ধাপ"), ("undup", "আটকানো অ্যাকাউন্ট অ্যাপ্রুভ"),
              ("freedevice", "ফোন ফ্রি করা"), ("pause", "ক্যাম্পেইন বন্ধ"),
              ("resume", "ক্যাম্পেইন চালু"), ("user", "ইউজার তথ্য"), ("ban", "ব্যান"), ("unban", "আনব্যান"), ("broadcast", "সবাইকে মেসেজ")]
OWNER_CMDS = [("admins", "অ্যাডমিন লিস্ট"), ("adminoff", "অ্যাডমিন বন্ধ"), ("adminon", "অ্যাডমিন চালু")]


@admin_only
async def admin(update, ctx):
    await update.message.reply_text(
        "🛠 অ্যাডমিন প্যানেল\n"
        "/addch @username — পাবলিক চ্যানেল\n/addch -100xxxx https://t.me/+link — প্রাইভেট চ্যানেল\n"
        "/delch @username বা -100xxxx\n/channels — লিস্ট\n/stats — পরিসংখ্যান\n"
        "/setreward 0.018 | /setbudget 18\n/settiers 3,6,10\n"
        "/undup id — ভুলবশত আটকানো অ্যাকাউন্ট অ্যাপ্রুভ\n/freedevice id — ওই ইউজারের ফোন ফ্রি করা (ফোন বিক্রি/বদল হলে)\n"
        "/withdraws — উইথড্র রিপোর্ট (বা 📋 বাটন)\n/pause | /resume\n/user id | /ban id | /unban id\n/broadcast — কোনো মেসেজে রিপ্লাই করে\n"
        "👑 মালিক: /admins | /adminoff id | /adminon id\n\n"
        "💸 উইথড্র রিকোয়েস্ট এলে ✅ Paid / ❌ Reject বাটন আসবে।\n"
        "⚠️ বটকে প্রতিটি চ্যানেলে অ্যাডমিন বানাতে হবে।")


async def announce_channel(bot, ch):
    kb = IM([[IB(f"📢 {ch['title']}", url=ch["link"])], [IB("✅ জয়েন করেছি", callback_data="check")]])
    n = 0
    async for u in db.users.find({"verified": True, "banned": False}, {"_id": 1}):
        if await safe_send(bot, u["_id"], "📢 নতুন চ্যানেল যোগ হয়েছে!\nবট চালু রাখতে জয়েন করে ✅ চাপুন:", reply_markup=kb):
            n += 1
            await hide_menu(bot, u["_id"])  # buttons vanish until they join the new channel too
        await asyncio.sleep(0.05)
    await notify_admins(bot, f"📢 নতুন চ্যানেলের লিংক গেছে {n} জনের কাছে।")


@admin_act
async def addch(update, ctx):
    if not ctx.args:
        return await update.message.reply_text("ব্যবহার: /addch @username অথবা /addch -100xxx লিংক")
    chat = ctx.args[0]
    if chat.startswith("https://t.me/") and "+" not in chat:
        chat = "@" + chat.rstrip("/").split("/")[-1]
    try:
        c = await ctx.bot.get_chat(chat)
        me = await ctx.bot.get_chat_member(c.id, ctx.bot.id)
        if me.status != "administrator":
            raise ValueError("বট এই চ্যানেলে অ্যাডমিন না")
    except Exception as e:
        return await update.message.reply_text(f"❌ চ্যানেল যোগ হয়নি: {e}")
    link = ctx.args[1] if len(ctx.args) > 1 else (f"https://t.me/{c.username}" if c.username else c.invite_link)
    if not link:
        return await update.message.reply_text("❌ প্রাইভেট চ্যানেলের ইনভাইট লিংকও দিন।")
    r = await db.channels.update_one({"_id": c.id}, {"$set": {"title": c.title, "username": (c.username or "").lower(),
                                                              "link": link}}, upsert=True)
    _joined_until.clear()  # everyone must be re-checked against the new channel list
    _ch_cache["t"] = 0
    await update.message.reply_text(f"✅ যোগ হয়েছে: {c.title}")
    if r.upserted_id is not None:
        asyncio.create_task(announce_channel(ctx.bot, {"title": c.title, "link": link}))


@admin_act
async def delch(update, ctx):
    if not ctx.args:
        return await update.message.reply_text("ব্যবহার: /delch @username বা -100xxxx")
    a = ctx.args[0]
    q = {"_id": int(a)} if a.lstrip("-").isdigit() else {"username": a.lstrip("@").lower()}
    r = await db.channels.delete_one(q)
    _ch_cache["t"] = 0
    _joined_until.clear()
    await update.message.reply_text("✅ বাদ দেওয়া হয়েছে" if r.deleted_count else "❌ পাওয়া যায়নি")


@admin_only
async def list_ch(update, ctx):
    lines = []
    async for c in db.channels.find():
        try:
            m = await ctx.bot.get_chat_member(c["_id"], ctx.bot.id)
            st = "✅ বট অ্যাডমিন" if m.status == "administrator" else "❌ বট অ্যাডমিন না"
        except Exception:
            st = "❌ বট চ্যানেলে নেই"
        lines.append(f"• {c['title']} | {c['_id']} | {st}\n  {c['link']}")
    await update.message.reply_text("📢 চ্যানেল:\n" + "\n".join(lines) if lines else "কোনো চ্যানেল নেই।",
                                    disable_web_page_preview=True)


def money_setter(key, label):
    @admin_act
    async def f(update, ctx):
        try:
            v = int(round(float(ctx.args[0]) * U))
            assert v > 0
        except Exception:
            return await update.message.reply_text("❌ সঠিক সংখ্যা দিন, যেমন: 0.018")
        await set_s(**{key: v, "budget_alerted": False})
        await update.message.reply_text(f"✅ {label}: {usd(v)}")
    return f


@admin_act
async def settiers(update, ctx):
    try:
        tiers = [int(x) for x in "".join(ctx.args).split(",")]
        assert tiers and all(x > 0 for x in tiers)
    except Exception:
        return await update.message.reply_text("ব্যবহার: /settiers 3,6,10")
    await set_s(tiers=tiers)
    await update.message.reply_text(f"✅ উইথড্র ধাপ: {tiers} (শেষ ধাপ বারবার চলবে)")


@admin_act
async def pause(update, ctx):
    await set_s(active=False)
    await update.message.reply_text("⏸ ক্যাম্পেইন পজ")


@admin_act
async def resume(update, ctx):
    await set_s(active=True, budget_alerted=False)
    await update.message.reply_text("▶️ ক্যাম্পেইন চালু")


@admin_only
async def stats(update, ctx):
    s = await S(fresh=True)
    c = db.users.count_documents
    left = max(0, (s["budget"] - s["credited"]) // s["reward"])
    await update.message.reply_text(
        f"📊 Stats\nমোট ইউজার: {await c({})}\nভেরিফাইড: {await c({'verified': True})}\n"
        f"ডাবল অ্যাকাউন্ট (বোনাস নেই): {await c({'device_dup': True})}\n"
        f"সন্দেহজনক (শুধু সতর্কতা): {await c({'fp_flag': {'$ne': None}, 'device_dup': False, 'verified': True})}\n"
        f"সক্রিয় রেফার: {await db.referrals.count_documents({'status': {'$in': ['credited', 'withdrawn']}})}\n"
        f"বাতিল রেফার: {await db.referrals.count_documents({'status': 'revoked'})}\n"
        f"বাজেট: {usd(s['budget'])} | ক্রেডিট: {usd(s['credited'])}\nপেইড: {usd(s['paid_out'])}\n"
        f"আরো রেফার সম্ভব: {left}\nপেন্ডিং উইথড্র: {await db.withdrawals.count_documents({'status': 'pending'})}\n"
        f"ক্যাম্পেইন: {'চালু' if s['active'] else 'পজ'}")


@admin_only
async def user_info(update, ctx):
    try:
        uid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text("ব্যবহার: /user 123456789")
    d = await db.users.find_one({"_id": uid})
    if not d:
        return await update.message.reply_text("পাওয়া যায়নি")
    bal, n = await balance_of(uid)
    await update.message.reply_text(
        f"👤 {d['name']} (@{d.get('username')})\nভেরিফাইড: {d.get('verified')} | ডাবল: {d.get('device_dup')} (আগের: {d.get('dup_of')}) | সন্দেহ: {d.get('fp_flag')}\n"
        f"রেফার করেছে: {d.get('ref_by')}\nরেফার: {d.get('refs', 0)} | ব্যালেন্স: {usd(bal)} ({n})\n"
        f"উইথড্র: {await wd_count(uid)} বার | Pay ID: {d.get('wallet')}\nব্যান: {d.get('banned')}")


async def _ban(update, ctx, val):
    try:
        uid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text("ব্যবহার: /ban user_id")
    await db.users.update_one({"_id": uid}, {"$set": {"banned": val}})
    await update.message.reply_text(f"✅ {uid} {'ব্যান' if val else 'আনব্যান'} হয়েছে")


ban = admin_act(lambda u, c: _ban(u, c, True))
unban = admin_act(lambda u, c: _ban(u, c, False))


@admin_act
async def broadcast(update, ctx):
    src = update.message.reply_to_message
    if not src:
        return await update.message.reply_text("যে মেসেজ পাঠাতে চান সেটাতে রিপ্লাই করে /broadcast দিন।")
    await update.message.reply_text("📤 ব্রডকাস্ট শুরু...")
    ok = fail = 0
    async for x in db.users.find({"banned": False}, {"_id": 1}):
        try:
            await ctx.bot.copy_message(x["_id"], src.chat_id, src.message_id)
            ok += 1
        except RetryAfter as e:
            await asyncio.sleep(e.retry_after + 1)
            fail += 1
        except Exception:
            fail += 1
        await asyncio.sleep(0.05)
    await update.message.reply_text(f"✅ সফল: {ok} | ❌ ব্যর্থ: {fail}")


@admin_act
async def undup(update, ctx):
    """Approve a blocked double account by hand (false positive) and pay its referrer."""
    try:
        uid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text("ব্যবহার: /undup user_id")
    user = await db.users.find_one_and_update({"_id": uid, "verified": True, "device_dup": True},
                                              {"$set": {"device_dup": False, "dup_reason": "admin-ok"}})
    if not user:
        return await update.message.reply_text("❌ এমন আটকানো অ্যাকাউন্ট পাওয়া যায়নি")
    await credit_referrer(ctx.bot, user)
    await safe_send(ctx.bot, uid, "✅ আপনার অ্যাকাউন্ট অ্যাপ্রুভ হয়েছে, এখন রেফার করে আয় করতে পারবেন।", reply_markup=menu_for(uid))
    await update.message.reply_text(f"✅ {uid} অ্যাপ্রুভড (বাজেট থাকলে রেফারার বোনাস পেয়েছে)।")


@admin_act
async def freedevice(update, ctx):
    """Release the phone a user holds (e.g. phone sold) so another account can verify on it."""
    try:
        uid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text("ব্যবহার: /freedevice user_id")
    r = await db.devices.delete_many({"uid": uid})
    await update.message.reply_text(f"✅ {uid}-এর ফোন ফ্রি করা হয়েছে" if r.deleted_count else "এই ইউজারের নামে কোনো ফোন নেই")


@owner_only
async def admins_cmd(update, ctx):
    dis = set((await S())["disabled_admins"])
    lines = [f"{'👑 মালিক' if a == OWNER_ID else ('🔒 বন্ধ' if a in dis else '✅ চালু')} — {a}" for a in sorted(ADMIN_IDS)]
    await update.message.reply_text("👥 অ্যাডমিন লিস্ট:\n" + "\n".join(lines) +
                                    "\n\n/adminoff id — ক্ষমতা বন্ধ (শুধু দেখবে)\n/adminon id — আবার চালু")


async def _toggle_admin(update, ctx, off):
    try:
        aid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text(f"ব্যবহার: /admin{'off' if off else 'on'} admin_id")
    if aid not in ADMIN_IDS or aid == OWNER_ID:
        return await update.message.reply_text("❌ এই ID অ্যাডমিন লিস্টে নেই (অথবা এটা মালিক)")
    await db.settings.update_one({"_id": "main"}, {("$addToSet" if off else "$pull"): {"disabled_admins": aid}})
    _s_cache["t"] = 0
    await update.message.reply_text(f"✅ {aid} এখন {'🔒 শুধু দেখতে পারবে' if off else '✅ সব কাজ করতে পারবে'}")
    await safe_send(ctx.bot, aid, "🔒 আপনার অ্যাডমিন ক্ষমতা সাময়িক বন্ধ করা হয়েছে।" if off
                    else "✅ আপনার অ্যাডমিন ক্ষমতা আবার চালু হয়েছে।")


adminoff = owner_only(lambda u, c: _toggle_admin(u, c, True))
adminon = owner_only(lambda u, c: _toggle_admin(u, c, False))


async def on_error(update, ctx):
    log.error("Error: %s", ctx.error, exc_info=ctx.error)


# ======================= Web server (webhook + Mini App) =======================
def build_ptb():
    app = Application.builder().token(BOT_TOKEN).updater(None).concurrent_updates(128).build()
    pv = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", start, filters=pv))
    for name, fn in [("admin", admin), ("addch", addch), ("delch", delch), ("channels", list_ch),
                     ("setreward", money_setter("reward", "প্রতি রেফার")), ("setbudget", money_setter("budget", "বাজেট")),
                     ("settiers", settiers),
                     ("undup", undup), ("freedevice", freedevice),
                     ("admins", admins_cmd), ("adminoff", adminoff), ("adminon", adminon), ("pause", pause), ("resume", resume),
                     ("stats", stats), ("withdraws", withdraws_cmd), ("user", user_info), ("ban", ban), ("unban", unban)]:
        app.add_handler(CommandHandler(name, fn, filters=pv))
    app.add_handler(CommandHandler("broadcast", broadcast, filters=pv, block=False))
    app.add_handler(CallbackQueryHandler(on_check, pattern="^check$"))
    app.add_handler(CallbackQueryHandler(on_chg, pattern="^chg$"))
    app.add_handler(CallbackQueryHandler(on_wl, pattern=r"^wl:[sadprb]:\d+$"))
    app.add_handler(CallbackQueryHandler(on_wd, pattern=r"^wd:(ok|no):[0-9a-f]{24}$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & pv, on_text))
    app.add_error_handler(on_error)
    return app


async def tg_webhook(request):
    if not hmac.compare_digest(request.headers.get("X-Telegram-Bot-Api-Secret-Token", ""), WEBHOOK_SECRET):
        return web.Response(status=403)
    ptb = request.app["ptb"]
    await ptb.update_queue.put(Update.de_json(await request.json(), ptb.bot))
    return web.Response(text="ok")


async def verify_page(request):
    return web.FileResponse(os.path.join(HERE, "verify.html"), headers={"Cache-Control": "no-store"})


async def health(request):
    return web.Response(text="ok")


async def on_startup(app):
    ptb = build_ptb()
    app["ptb"] = ptb
    await ptb.initialize()
    await db.settings.update_one({"_id": "main"}, {"$setOnInsert": DEFAULTS}, upsert=True)
    await db.referrals.create_index([("referrer", 1), ("status", 1)])
    await db.referrals.create_index("wd")
    await db.withdrawals.create_index([("uid", 1), ("status", 1)])
    await db.users.create_index([("refs", -1)])
    await db.devices.create_index("uid")
    await ptb.bot.set_my_commands([BotCommand("start", "বট শুরু করুন")], scope=BotCommandScopeDefault())
    admin_cmds = [BotCommand("start", "বট শুরু করুন")] + [BotCommand(a, b) for a, b in ADMIN_CMDS]
    owner_cmds = admin_cmds + [BotCommand(a, b) for a, b in OWNER_CMDS]
    for a in ADMIN_IDS:  # admin commands visible ONLY to admins
        try:
            await ptb.bot.set_my_commands(owner_cmds if a == OWNER_ID else admin_cmds, scope=BotCommandScopeChat(a))
        except Exception as e:
            log.warning("admin menu %s: %s (admin must /start the bot once)", a, e)
    await ptb.start()
    await ptb.bot.set_webhook(f"{BASE_URL}/webhook", secret_token=WEBHOOK_SECRET, allowed_updates=Update.ALL_TYPES)
    log.info("Bot started")


async def on_cleanup(app):
    await app["ptb"].stop()
    await app["ptb"].shutdown()


def main():
    if not BASE_URL or not WEBHOOK_SECRET or not OWNER_ID:
        raise SystemExit("RENDER_EXTERNAL_URL/PUBLIC_URL, WEBHOOK_SECRET and OWNER_ID are required")
    app = web.Application(client_max_size=64 * 1024)
    app.router.add_post("/webhook", tg_webhook)
    app.router.add_get("/verify", verify_page)
    app.router.add_post("/api/verify", api_verify)
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    web.run_app(app, host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    main()
