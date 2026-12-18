"""
Refer Bot v7 — force-join, in-chat verification with live % progress, silent one-account-per-device check inside the Mini App,
tiered withdrawals (3 → 6 → 10), manual Binance payout. Everything (tasks, referral, wallet) lives in the Mini App.
Deploy: GitHub + Render. DB: MongoDB Atlas.
"""
import sys, jobs, panel
import os, json, hmac, hashlib, time, asyncio, logging, datetime as dt
from urllib.parse import parse_qsl
from aiohttp import web
from bson import ObjectId
from pymongo.errors import DuplicateKeyError
from motor.motor_asyncio import AsyncIOMotorClient
from telegram import (Update, InlineKeyboardButton as IB, InlineKeyboardMarkup as IM,
                      WebAppInfo, ReplyKeyboardRemove, MenuButtonWebApp, MenuButtonCommands, BotCommand, BotCommandScopeChat, BotCommandScopeDefault)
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
            "tiers": [3, 6, 10], "disabled_admins": [], "budget_alerted": False, "payid": "", "fee": 30, "minwd": 500_000,
            "notify": True, "checkin": 0, "admins": [], "perms": {}, "brand": "#2481cc", "brand_mode": "fixed", "skin": "plus", "theme_v": 2}

db = AsyncIOMotorClient(MONGO_URI)["referbot"]
now = lambda: dt.datetime.now(dt.timezone.utc)
usd = lambda m: f"${m / U:,.3f}"
is_admin = lambda uid: uid in ADMIN_IDS
task_kb = lambda: IM([[IB("💼 Task", web_app=WebAppInfo(f"{BASE_URL}/app"))]])
NO_BONUS = "⚠️ This account is not eligible for bonuses."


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


def spawn(coro):
    """Run a coroutine in the background (keeps a reference so it is not garbage-collected)."""
    t = asyncio.create_task(coro)
    _bg.add(t)
    t.add_done_callback(_bg.discard)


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
    if uid == OWNER_ID or (not fresh and _joined_until.get(uid, 0) > time.time()):
        return []  # the owner is never blocked by the join gate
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
    rows.append([IB("✅ I've joined", callback_data="check")])
    return IM(rows)


def verify_kb():
    return IM([[IB("🔐 Verify", callback_data="verify")]])


async def hide_menu(bot, uid):
    """Remove an old reply keyboard from the user's screen."""
    m = await safe_send(bot, uid, "🔒", reply_markup=ReplyKeyboardRemove())
    if m:
        try:
            await m.delete()
        except Exception:
            pass


async def clean_kb(bot, doc):
    """Users of the old version may still have the 💰/🔗/💸 keyboard on screen: remove it once, then never again."""
    if not doc.get("kb_off"):
        await hide_menu(bot, doc["_id"])
        await db.users.update_one({"_id": doc["_id"]}, {"$set": {"kb_off": True}})


async def gate(bot, uid, doc, fresh=False):
    """True if user may use the bot; otherwise sends the right next step.
    The user must be a member of EVERY channel in db.channels (checked one by one)."""
    if uid == OWNER_ID:  # the owner has no restrictions: no channels, no verify, never blocked
        return True
    if doc.get("banned"):
        await safe_send(bot, uid, "⛔ Your account is blocked.")
        return False
    miss = await missing_channels(bot, uid, fresh=fresh)
    if miss:
        await safe_send(bot, uid, "⚠️ Join all channels below, then tap ✅:", reply_markup=join_kb(miss))
        return False
    if not doc.get("verified"):
        await safe_send(bot, uid, "✅ Channels joined!\nTap Verify to continue:", reply_markup=verify_kb())
        return False
    return True


# ======================= Money helpers (balance is derived, never stored) =======================
async def balance_of(uid):
    r = await db.referrals.aggregate([{"$match": {"referrer": uid, "status": "credited"}},
                                      {"$group": {"_id": None, "t": {"$sum": "$amount"}, "n": {"$sum": 1}}}]).to_list(1)
    return (r[0]["t"], r[0]["n"]) if r else (0, 0)


async def wd_count(uid):
    return await db.withdrawals.count_documents({"uid": uid, "status": {"$in": ["pending", "paid"]}, "kind": {"$ne": "task"}})


def tier_need(tiers, count):
    return tiers[min(count, len(tiers) - 1)]


REF_VERIFIED, REF_PREMIUM = 20, 50  # free badges: 20 referrals → ✔ Verified, 50 referrals → 👑 Premium


async def milestone(bot, uid):
    """Gives the free badge a member has earned by inviting friends. A badge once earned is never taken back."""
    u = await db.users.find_one({"_id": uid}, {"refs": 1, "badge": 1, "banned": 1})
    if not u or u.get("banned"):
        return
    refs, cur = u.get("refs", 0), u.get("badge") or 0
    lvl = 2 if refs >= REF_PREMIUM else 1 if refs >= REF_VERIFIED else 0
    if lvl > cur:
        r = await db.users.update_one({"_id": uid, "$or": [{"badge": None}, {"badge": {"$lt": lvl}}]}, {"$set": {"badge": lvl}})
        if r.modified_count:
            await safe_send(bot, uid, "👑 Congratulations! You invited %d friends and won the Premium badge for free!" % REF_PREMIUM if lvl == 2
                            else "✔ Congratulations! You invited %d friends and won the Verified badge for free!" % REF_VERIFIED)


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
            await notify_admins(bot, "⚠️ Budget used up or campaign paused. New referrals are not being credited.")
        return
    try:  # _id = referred user → one user can NEVER be credited twice
        await db.referrals.insert_one({"_id": user["_id"], "referrer": rid, "amount": reward,
                                       "status": "credited", "at": now()})
    except DuplicateKeyError:
        await db.settings.update_one({"_id": "main"}, {"$inc": {"credited": -reward}})
        return
    await db.users.update_one({"_id": rid}, {"$inc": {"refs": 1}})
    await __import__("ext").upline(ref, s)
    await safe_send(bot, rid, f"🎉 New verified referral: {user['name']}\n➕ {usd(reward)} added!")
    await milestone(bot, rid)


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
    if time.time() - int(data.get("auth_date", "0")) > 86400:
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


async def register_device(bot, doc, lid, fp):
    """Silent one-account-per-device check. Runs once, the first time the Mini App is opened.
    The referrer is paid only after this check passes. Returns True if the account is fine."""
    uid = doc["_id"]
    owner = await claim("lid", lid, uid)          # hidden device ID → BLOCKS double accounts
    fp_match = await claim("fp", fp, uid) if fp else None   # fingerprint → only a warning, never blocks
    dup = bool(owner)
    user = await db.users.find_one_and_update(
        {"_id": uid, "dev_ok": {"$ne": True}},
        {"$set": {"dev_ok": True, "device_dup": dup, "dup_of": owner, "lid": lid, "fp_flag": fp_match}})
    if not user:  # another request finished first
        cur = await db.users.find_one({"_id": uid}) or {}
        return not cur.get("device_dup")
    if dup:
        await notify_admins(bot, f"🚫 Duplicate account: {uid} ({doc['name']}) — first account {owner}\nIf this is a mistake: /undup {uid}")
        return False
    await credit_referrer(bot, user)
    log_event(bot, f"✅ new member: {uid} ({doc['name']}) ref_by={doc.get('ref_by')}")
    if fp_match:
        await notify_admins(bot, f"👀 Suspicious (may just be the same phone model): {uid} ({doc['name']}) "
                                 f"matches {fp_match}. Bonus not blocked. View: /user {uid}")
    return True


VERIFY_FRAMES = [(10, "Checking your account"), (35, "Checking channel membership"), (60, "Securing your profile"),
                 (85, "Almost there")]
_verifying = set()


def bar(p):
    return "▰" * (p // 10) + "▱" * (10 - p // 10)


async def edit_msg(msg, text, kb=None):
    try:
        await msg.edit_text(text, reply_markup=kb)
    except RetryAfter as e:
        await asyncio.sleep(e.retry_after + 1)
    except Exception:
        pass  # "message is not modified" etc.


async def on_verify(update: Update, ctx):
    """🔐 Verify button: live progress inside the chat, no Mini App needed."""
    q = update.callback_query
    uid, msg = q.from_user.id, q.message
    doc = await db.users.find_one({"_id": uid})
    if not doc:
        return await q.answer("Send /start first", show_alert=True)
    if doc.get("banned"):
        return await q.answer("⛔ Your account is blocked.", show_alert=True)
    if doc.get("verified"):
        await q.answer("✅ Already verified")
        return await edit_msg(msg, "✅ You are verified.\nTap Task to start earning.", task_kb())
    if uid in _verifying:
        return await q.answer("⏳ Verifying…")
    _verifying.add(uid)
    try:
        await q.answer()
        miss = await missing_channels(ctx.bot, uid, fresh=True)
        if miss:
            return await edit_msg(msg, "⚠️ Join all channels below, then tap ✅:", join_kb(miss))
        for p, label in VERIFY_FRAMES:
            await edit_msg(msg, f"🔐 Verifying your account\n\n{bar(p)}  {p}%\n{label}…")
            await asyncio.sleep(0.8)
        await db.users.update_one({"_id": uid, "verified": False, "banned": False},
                                  {"$set": {"verified": True, "verified_at": now()}})
        await edit_msg(msg, f"✅ Verification complete\n\n{bar(100)}  100%")
        await asyncio.sleep(0.9)
        await edit_msg(msg, "🎉 You are verified!\nTap Task to start earning.", task_kb())
        log_event(ctx.bot, f"✅ verified: {uid} ({doc['name']})")
    finally:
        _verifying.discard(uid)


# ======================= Withdraw (manual Binance payment by admin) =======================
async def reject_wd(bot, wid, by, reason):
    wd = await db.withdrawals.find_one_and_update({"_id": wid, "status": "pending"},
                                                  {"$set": {"status": "rejected", "by": by, "reason": reason, "done": now()}})
    if not wd:
        return None
    if wd.get("kind") == "task":
        await db.users.update_one({"_id": wd["uid"]}, {"$inc": {"earn": wd["amount"]}})
    await db.referrals.update_many({"wd": wid, "status": "withdrawn"}, {"$set": {"status": "credited"}, "$unset": {"wd": ""}})
    await safe_send(bot, wd["uid"], f"❌ Your {usd(wd['amount'])} withdrawal was rejected. The money is back in your balance.")
    return wd


async def withdraw(bot, doc):
    uid = doc["_id"]
    owner = uid == OWNER_ID  # the owner skips every withdrawal limit
    if doc.get("device_dup") and not owner:
        return NO_BONUS
    if not doc.get("wallet"):
        return "❌ Set your 👛 Binance Pay ID first."
    lock = await db.users.find_one_and_update(
        {"_id": uid, "$or": [{"wd_lock": None}, {"wd_lock": {"$lt": now() - dt.timedelta(minutes=2)}}]},
        {"$set": {"wd_lock": now()}})
    if not lock:
        return "⏳ Your request is being processed, please wait."
    try:
        if not owner and await db.withdrawals.find_one({"uid": uid, "status": "pending", "kind": {"$ne": "task"}}):
            return "⏳ Your previous withdrawal is still pending."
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
            return "⏳ Could not check channels, please try again later."
        note = f"\n⚠️ {revoked} referral(s) cancelled because they left a channel." if revoked else ""
        need = 1 if owner else tier_need(s["tiers"], await wd_count(uid))
        if len(valid) < need:
            return f"❌ You need {need - len(valid)} more referral(s) to withdraw.{note}"
        amount = sum(r["amount"] for r in valid)
        wid, ids = ObjectId(), [r["_id"] for r in valid]
        await db.withdrawals.insert_one({"_id": wid, "uid": uid, "amount": amount, "wallet": doc["wallet"],
                                         "refs": ids, "status": "pending", "created": now()})
        m = await db.referrals.update_many({"_id": {"$in": ids}, "status": "credited"},
                                           {"$set": {"status": "withdrawn", "wd": wid}})
        if m.modified_count != len(ids):
            await reject_wd(bot, wid, 0, "ledger mismatch")
            return "❌ Something went wrong, please try again."
        await notify_admins(bot, f"💸 New withdrawal request\nUser: {doc['name']} (@{doc.get('username')})\nID: {uid}\n"
                                 f"Amount: {usd(amount)} USDT\nBinance Pay ID: {doc['wallet']}\nReferrals: {len(ids)}\n\n"
                                 "Pay it with Binance Pay, then mark it Paid in Task → Admin → Review.", reply_markup=task_kb())
        return f"✅ {usd(amount)} withdrawal requested. An admin will review it and pay your Binance Pay.{note}"
    finally:
        await db.users.update_one({"_id": uid}, {"$unset": {"wd_lock": ""}})


async def on_wd(update: Update, ctx):
    q = update.callback_query
    aid = q.from_user.id
    if not is_admin(aid):
        return await q.answer("Admins only", show_alert=True)
    if aid != OWNER_ID and aid in (await S())["disabled_admins"]:
        return await q.answer("🔒 Your admin powers are off — view only.", show_alert=True)
    _, act, wid = q.data.split(":")
    wid = ObjectId(wid)
    if act == "ok":
        wd = await db.withdrawals.find_one_and_update({"_id": wid, "status": "pending"},
                                                      {"$set": {"status": "paid", "by": aid, "done": now()}})
        if wd:
            await db.settings.update_one({"_id": "main"}, {"$inc": {"paid_out": wd["amount"]}})
            await safe_send(ctx.bot, wd["uid"], f"✅ {usd(wd['amount'])} has been sent to your Binance!")
    else:
        wd = await reject_wd(ctx.bot, wid, aid, "admin")
    if not wd:
        return await q.answer("Already processed", show_alert=True)
    await q.answer("✅ Done")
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
               "device_dup": False, "refs": 0, "wallet": None, "banned": False, "created": now(), "kb_off": True}
        try:
            await db.users.insert_one(doc)
        except DuplicateKeyError:
            doc = await db.users.find_one({"_id": u.id})
    await clean_kb(ctx.bot, doc)
    if await gate(ctx.bot, u.id, doc):
        await update.message.reply_text(f"👋 Welcome {u.first_name}!\nTap Task to start earning.", reply_markup=task_kb())


async def on_check(update: Update, ctx):
    q = update.callback_query
    uid = q.from_user.id
    if await missing_channels(ctx.bot, uid, fresh=True):
        return await q.answer("❌ You haven't joined all channels yet!", show_alert=True)
    await q.answer("✅")
    doc = await db.users.find_one({"_id": uid})
    if not doc:
        return await safe_send(ctx.bot, uid, "Send /start to begin")
    try:
        await q.message.delete()  # keep the chat clean
    except Exception:
        pass
    if await gate(ctx.bot, uid, doc):
        await safe_send(ctx.bot, uid, "✅ All set! Tap Task to continue.", reply_markup=task_kb())


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    doc = await db.users.find_one({"_id": uid})
    if not doc:
        return await update.message.reply_text("Send /start to begin")
    await clean_kb(ctx.bot, doc)  # removes the old keyboard if it is still on screen
    if await gate(ctx.bot, uid, doc):
        await update.message.reply_text("Everything is inside the app 👇", reply_markup=task_kb())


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
    text = (f"📋 Withdrawal Report\n\nTotal requests: {pn + dn + rn}\n"
            f"⏳ Pending: {pn} — {usd(pt)}\n"
            f"✅ Paid: {dn} — {usd(dtt)}\n"
            f"❌ Rejected: {rn} — {usd(rt)}")
    kb = IM([[IB(f"⏳ Pending ({pn})", callback_data="wl:p:0"), IB(f"✅ Paid ({dn})", callback_data="wl:d:0")],
             [IB(f"❌ Rejected ({rn})", callback_data="wl:r:0"), IB("📜 All", callback_data="wl:a:0")]])
    return text, kb


async def wd_page(key, page):
    q = {} if key == "a" else {"status": WD_KEY[key]}
    total = await db.withdrawals.count_documents(q)
    pages = max(1, -(-total // WD_PAGE))
    page = min(max(page, 0), pages - 1)
    rows = await db.withdrawals.find(q).sort("created", -1).skip(page * WD_PAGE).limit(WD_PAGE).to_list(WD_PAGE)
    us = {u["_id"]: u async for u in db.users.find({"_id": {"$in": [r["uid"] for r in rows]}}, {"name": 1, "username": 1})}
    title = {"a": "📜 All withdrawals", "p": "⏳ Pending", "d": "✅ Paid", "r": "❌ Rejected"}[key]
    lines = [f"{title} — total {total} (page {page + 1}/{pages})\n"]
    for i, r in enumerate(rows, page * WD_PAGE + 1):
        u = us.get(r["uid"], {})
        who = f"{u.get('name', '?')}" + (f" (@{u['username']})" if u.get("username") else "")
        done = f" → {bd(r['done'])}" if r.get("done") else ""
        lines.append(f"{i}. {WD_ICON.get(r['status'], '•')} {who} | ID {r['uid']}\n"
                     f"   {usd(r['amount'])} | Pay ID: {r['wallet']}\n   {bd(r['created'])}{done}")
    if not rows:
        lines.append("Nothing here.")
    nav = []
    if page > 0:
        nav.append(IB("◀️ Previous", callback_data=f"wl:{key}:{page - 1}"))
    if page < pages - 1:
        nav.append(IB("Next ▶️", callback_data=f"wl:{key}:{page + 1}"))
    kb = [nav] if nav else []
    if key == "p" and total:
        kb.append([IB("📨 Send with Paid/Reject buttons", callback_data="wl:b:0")])
    kb.append([IB("🔙 Report", callback_data="wl:s:0")])
    return "\n".join(lines), IM(kb)


async def on_wl(update: Update, ctx):
    q = update.callback_query
    if not is_admin(q.from_user.id):
        return await q.answer("Admins only", show_alert=True)
    _, key, page = q.data.split(":")
    if key == "b":  # re-send every pending request with its Paid/Reject buttons
        n = 0
        async for w in db.withdrawals.find({"status": "pending"}).sort("created", 1).limit(20):
            u = await db.users.find_one({"_id": w["uid"]}) or {}
            kb = IM([[IB("✅ Paid", callback_data=f"wd:ok:{w['_id']}"), IB("❌ Reject", callback_data=f"wd:no:{w['_id']}")]])
            await safe_send(ctx.bot, q.from_user.id,
                            f"💸 Pending withdrawal\nUser: {u.get('name')} (@{u.get('username')})\nID: {w['uid']}\n"
                            f"Amount: {usd(w['amount'])} USDT\nBinance Pay ID: {w['wallet']}\nType: {w.get('kind', 'referral')}\n\n"
                            "Send the money to this ID with Binance Pay first, then tap ✅ Paid.", reply_markup=kb)
            n += 1
        return await q.answer(f"{n} pending sent" if n else "Nothing pending", show_alert=not n)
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
            return await update.message.reply_text("🔒 Your admin powers are off — view only.")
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


ADMIN_CMDS = [("admin", "Admin panel"), ("addch", "Add channel"), ("delch", "Remove channel"), ("channels", "Channel list"),
              ("stats", "Statistics"), ("withdraws", "Withdrawal report"), ("setreward", "Per referral"), ("setbudget", "Total budget"),
              ("settiers", "Withdraw tiers"), ("undup", "Approve blocked account"),
              ("freedevice", "Release device"), ("pause", "Pause campaign"),
              ("resume", "Resume campaign"), ("user", "User info"), ("ban", "Ban"), ("unban", "Unban"), ("broadcast", "Message everyone")]
OWNER_CMDS = [("admins", "Admin list"), ("adminoff", "Disable admin"), ("adminon", "Enable admin"), ("setpayid", "Deposit Pay ID"), ("setfee", "Ad fee %"), ("setminwd", "Min task withdraw"),
             ("setcheckin", "Daily bonus (0 = off)"), ("setnotify", "New-job alerts on/off")]


@admin_only
async def admin(update, ctx):
    await update.message.reply_text(
        "🛠 Admin Panel\n"
        "/addch @username — public channel\n/addch -100xxxx https://t.me/+link — private channel\n"
        "/delch @username or -100xxxx\n/channels — list\n/stats — statistics\n"
        "/setreward 0.018 | /setbudget 18\n/settiers 3,6,10\n"
        "/undup id — approve a wrongly blocked account\n/freedevice id — release that user's phone\n"
        "/withdraws — withdrawal report\n/pause | /resume\n/user id | /ban id | /unban id\n/broadcast — reply to a message\n"
        "👑 Owner: /admins | /adminoff id | /adminon id | /setpayid id | /setfee 30 | /setminwd 0.5\n"
        "👑 /setcheckin 0.002 (daily bonus, 0 = off) | /setnotify on|off (new-job alerts)\n\n"
        "💼 Post jobs from the Tasks mini app.\n"
        "⚠️ The bot must be admin in every channel.")


async def announce_channel(bot, ch):
    kb = IM([[IB(f"📢 {ch['title']}", url=ch["link"])], [IB("✅ I've joined", callback_data="check")]])
    n = 0
    async for u in db.users.find({"verified": True, "banned": False}, {"_id": 1}):
        if await safe_send(bot, u["_id"], "📢 A new channel was added!\nJoin it and tap ✅ to keep using the bot:", reply_markup=kb):
            n += 1
        await asyncio.sleep(0.05)
    await notify_admins(bot, f"📢 New channel link sent to {n} users.")


@admin_act
async def addch(update, ctx):
    if not ctx.args:
        return await update.message.reply_text("Usage: /addch @username or /addch -100xxx link")
    chat = ctx.args[0]
    if chat.startswith("https://t.me/") and "+" not in chat:
        chat = "@" + chat.rstrip("/").split("/")[-1]
    try:
        c = await ctx.bot.get_chat(chat)
        me = await ctx.bot.get_chat_member(c.id, ctx.bot.id)
        if me.status != "administrator":
            raise ValueError("The bot is not an admin in this channel")
    except Exception as e:
        return await update.message.reply_text(f"❌ Channel not added: {e}")
    link = ctx.args[1] if len(ctx.args) > 1 else (f"https://t.me/{c.username}" if c.username else c.invite_link)
    if not link:
        return await update.message.reply_text("❌ Private channels need an invite link too.")
    r = await db.channels.update_one({"_id": c.id}, {"$set": {"title": c.title, "username": (c.username or "").lower(),
                                                              "link": link}}, upsert=True)
    _joined_until.clear()  # everyone must be re-checked against the new channel list
    _ch_cache["t"] = 0
    await update.message.reply_text(f"✅ Added: {c.title}")
    if r.upserted_id is not None:
        asyncio.create_task(announce_channel(ctx.bot, {"title": c.title, "link": link}))


@admin_act
async def delch(update, ctx):
    if not ctx.args:
        return await update.message.reply_text("Usage: /delch @username or -100xxxx")
    a = ctx.args[0]
    q = {"_id": int(a)} if a.lstrip("-").isdigit() else {"username": a.lstrip("@").lower()}
    r = await db.channels.delete_one(q)
    _ch_cache["t"] = 0
    _joined_until.clear()
    await update.message.reply_text("✅ Removed" if r.deleted_count else "❌ Not found")


@admin_only
async def list_ch(update, ctx):
    lines = []
    async for c in db.channels.find():
        try:
            m = await ctx.bot.get_chat_member(c["_id"], ctx.bot.id)
            st = "✅ bot is admin" if m.status == "administrator" else "❌ bot is not admin"
        except Exception:
            st = "❌ bot not in channel"
        lines.append(f"• {c['title']} | {c['_id']} | {st}\n  {c['link']}")
    await update.message.reply_text("📢 Channels:\n" + "\n".join(lines) if lines else "No channels.",
                                    disable_web_page_preview=True)


def money_setter(key, label):
    @admin_act
    async def f(update, ctx):
        try:
            v = int(round(float(ctx.args[0]) * U))
            assert v > 0
        except Exception:
            return await update.message.reply_text("❌ Send a valid number, e.g. 0.018")
        await set_s(**{key: v, "budget_alerted": False})
        await update.message.reply_text(f"✅ {label}: {usd(v)}")
    return f


@admin_act
async def settiers(update, ctx):
    try:
        tiers = [int(x) for x in "".join(ctx.args).split(",")]
        assert tiers and all(x > 0 for x in tiers)
    except Exception:
        return await update.message.reply_text("Usage: /settiers 3,6,10")
    await set_s(tiers=tiers)
    await update.message.reply_text(f"✅ Withdraw tiers: {tiers} (last one repeats)")


@admin_act
async def pause(update, ctx):
    await set_s(active=False)
    await update.message.reply_text("⏸ Campaign paused")


@admin_act
async def resume(update, ctx):
    await set_s(active=True, budget_alerted=False)
    await update.message.reply_text("▶️ Campaign resumed")


@admin_only
async def stats(update, ctx):
    s = await S(fresh=True)
    c = db.users.count_documents
    left = max(0, (s["budget"] - s["credited"]) // s["reward"])
    await update.message.reply_text(
        f"📊 Stats\nTotal users: {await c({})}\nVerified: {await c({'verified': True})}\n"
        f"Duplicate accounts: {await c({'device_dup': True})}\n"
        f"Suspicious (warning only): {await c({'fp_flag': {'$ne': None}, 'device_dup': False, 'verified': True})}\n"
        f"Active referrals: {await db.referrals.count_documents({'status': {'$in': ['credited', 'withdrawn']}})}\n"
        f"Revoked referrals: {await db.referrals.count_documents({'status': 'revoked'})}\n"
        f"Budget: {usd(s['budget'])} | Credited: {usd(s['credited'])}\nPaid: {usd(s['paid_out'])}\n"
        f"Referrals left in budget: {left}\nPending withdrawals: {await db.withdrawals.count_documents({'status': 'pending'})}\n"
        f"Campaign: {'running' if s['active'] else 'paused'}")


@admin_only
async def user_info(update, ctx):
    try:
        uid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text("Usage: /user 123456789")
    d = await db.users.find_one({"_id": uid})
    if not d:
        return await update.message.reply_text("Not found")
    bal, n = await balance_of(uid)
    await update.message.reply_text(
        f"👤 {d['name']} (@{d.get('username')})\nVerified: {d.get('verified')} | Duplicate: {d.get('device_dup')} (first: {d.get('dup_of')}) | Flag: {d.get('fp_flag')}\n"
        f"Referred by: {d.get('ref_by')}\nReferrals: {d.get('refs', 0)} | Balance: {usd(bal)} ({n})\n"
        f"Withdrawals: {await wd_count(uid)} | Pay ID: {d.get('wallet')}\nBanned: {d.get('banned')}")


async def _ban(update, ctx, val):
    try:
        uid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text("Usage: /ban user_id")
    if uid == OWNER_ID and val:
        return await update.message.reply_text("❌ The owner can never be blocked")
    await db.users.update_one({"_id": uid}, {"$set": {"banned": val}})
    await update.message.reply_text(f"✅ {uid} {'banned' if val else 'unbanned'}")


ban = admin_act(lambda u, c: _ban(u, c, True))
unban = admin_act(lambda u, c: _ban(u, c, False))


@admin_act
async def broadcast(update, ctx):
    src = update.message.reply_to_message
    if not src:
        return await update.message.reply_text("Reply to the message you want to send with /broadcast.")
    await update.message.reply_text("📤 Broadcasting...")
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
    await update.message.reply_text(f"✅ Sent: {ok} | ❌ Failed: {fail}")


@admin_act
async def undup(update, ctx):
    """Approve a blocked double account by hand (false positive) and pay its referrer."""
    try:
        uid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text("Usage: /undup user_id")
    user = await db.users.find_one_and_update({"_id": uid, "verified": True, "device_dup": True},
                                              {"$set": {"device_dup": False, "dup_reason": "admin-ok"}})
    if not user:
        return await update.message.reply_text("❌ No such blocked account")
    await credit_referrer(ctx.bot, user)
    await safe_send(ctx.bot, uid, "✅ Your account is approved. You can start earning.", reply_markup=task_kb())
    await update.message.reply_text(f"✅ {uid} approved (referrer paid if budget allows).")


@admin_act
async def freedevice(update, ctx):
    """Release the phone a user holds (e.g. phone sold) so another account can verify on it."""
    try:
        uid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text("Usage: /freedevice user_id")
    r = await db.devices.delete_many({"uid": uid})
    await update.message.reply_text(f"✅ Device released for {uid}" if r.deleted_count else "No device registered for this user")


@owner_only
async def admins_cmd(update, ctx):
    dis = set((await S())["disabled_admins"])
    lines = [f"{'👑 Owner' if a == OWNER_ID else ('🔒 Off' if a in dis else '✅ On')} — {a}" for a in sorted(ADMIN_IDS)]
    await update.message.reply_text("👥 Admins:\n" + "\n".join(lines) +
                                    "\n\n/adminoff id — view only\n/adminon id — enable again")


async def _toggle_admin(update, ctx, off):
    try:
        aid = int(ctx.args[0])
    except Exception:
        return await update.message.reply_text(f"Usage: /admin{'off' if off else 'on'} admin_id")
    if aid not in ADMIN_IDS or aid == OWNER_ID:
        return await update.message.reply_text("❌ Not in the admin list (or it is the owner)")
    await db.settings.update_one({"_id": "main"}, {("$addToSet" if off else "$pull"): {"disabled_admins": aid}})
    _s_cache["t"] = 0
    await update.message.reply_text(f"✅ {aid} is now {'🔒 view only' if off else '✅ fully enabled'}")
    await safe_send(ctx.bot, aid, "🔒 Your admin powers are temporarily off." if off
                    else "✅ Your admin powers are back on.")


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
                     ("setreward", money_setter("reward", "Per referral")), ("setbudget", money_setter("budget", "Budget")),
                     ("settiers", settiers),
                     ("undup", undup), ("freedevice", freedevice),
                     ("admins", admins_cmd), ("adminoff", adminoff), ("adminon", adminon), ("pause", pause), ("resume", resume),
                     ("stats", stats), ("withdraws", withdraws_cmd), ("user", user_info), ("ban", ban), ("unban", unban)]:
        app.add_handler(CommandHandler(name, fn, filters=pv))
    app.add_handler(CommandHandler("broadcast", broadcast, filters=pv, block=False))
    app.add_handler(CallbackQueryHandler(on_check, pattern="^check$"))
    app.add_handler(CallbackQueryHandler(on_verify, pattern="^verify$"))
    app.add_handler(CallbackQueryHandler(on_wl, pattern=r"^wl:[sadprb]:\d+$"))
    app.add_handler(CallbackQueryHandler(on_wd, pattern=r"^wd:(ok|no):[0-9a-f]{24}$"))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & pv, on_text))
    jobs.register(app)
    app.add_error_handler(on_error)
    return app


async def tg_webhook(request):
    if not hmac.compare_digest(request.headers.get("X-Telegram-Bot-Api-Secret-Token", ""), WEBHOOK_SECRET):
        return web.Response(status=403)
    ptb = request.app["ptb"]
    await ptb.update_queue.put(Update.de_json(await request.json(), ptb.bot))
    return web.Response(text="ok")


async def health(request):
    return web.Response(text="ok")


async def on_startup(app):
    ptb = build_ptb()
    app["ptb"] = ptb
    await ptb.initialize()
    await db.settings.update_one({"_id": "main"}, {"$setOnInsert": DEFAULTS}, upsert=True)
    cur = await db.settings.find_one({"_id": "main"}) or {}
    if cur.get("theme_v") != 2:  # one-time: colours now belong to the owner only (no automatic daily change)
        fix = {"theme_v": 2, "brand_mode": "fixed", "skin": cur.get("skin") or "plus"}
        if cur.get("brand", "#e0a526") == "#e0a526":
            fix["brand"] = "#2481cc"
        await db.settings.update_one({"_id": "main"}, {"$set": fix}, upsert=True)
        _s_cache["t"] = 0
    ADMIN_IDS.update(int(x) for x in (await S(True)).get("admins", []))  # admins added from the app
    await db.referrals.create_index([("referrer", 1), ("status", 1)])
    await db.referrals.create_index("wd")
    await db.withdrawals.create_index([("uid", 1), ("status", 1)])
    await db.users.create_index([("refs", -1)])
    await db.devices.create_index("uid")
    await ptb.bot.set_my_commands([BotCommand("start", "Start the bot")], scope=BotCommandScopeDefault())
    await ptb.bot.set_chat_menu_button(menu_button=MenuButtonWebApp("Task", WebAppInfo(f"{BASE_URL}/app")))
    for a in ADMIN_IDS:  # admins get the same clean bot as everyone: no command menu, everything lives in the app
        try:
            await ptb.bot.delete_my_commands(scope=BotCommandScopeChat(a))
            await ptb.bot.set_chat_menu_button(chat_id=a, menu_button=MenuButtonWebApp("Task", WebAppInfo(f"{BASE_URL}/app")))
        except Exception as e:
            log.warning("admin chat setup %s: %s", a, e)
    await ptb.start()
    await ptb.bot.set_webhook(f"{BASE_URL}/webhook", secret_token=WEBHOOK_SECRET, allowed_updates=Update.ALL_TYPES)
    log.info("Bot started")


async def on_cleanup(app):
    await app["ptb"].stop()
    await app["ptb"].shutdown()


def main():
    jobs.B = panel.B = sys.modules[__name__]
    if not BASE_URL or not WEBHOOK_SECRET or not OWNER_ID:
        raise SystemExit("RENDER_EXTERNAL_URL/PUBLIC_URL, WEBHOOK_SECRET and OWNER_ID are required")
    app = web.Application(client_max_size=2 * 1024 * 1024)
    app.router.add_post("/webhook", tg_webhook)
    jobs.routes(app)
    app.router.add_get("/", health)
    app.router.add_get("/health", health)
    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)
    web.run_app(app, host="0.0.0.0", port=PORT)


if __name__ == "__main__":
    main()
