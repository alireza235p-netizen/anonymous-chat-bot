
import os
import re
import random
import string
import logging
import asyncio
import tempfile
import sqlite3
from math import radians, sin, cos, sqrt, atan2
from datetime import datetime, timedelta
from collections import defaultdict, deque

import requests
from groq import Groq
from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)

BOT_TOKEN = os.getenv("BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
DB_PATH = os.getenv("DB_PATH", "nexora.db")
AUDD_API_TOKEN = os.getenv("AUDD_API_TOKEN") or os.getenv("AUDD_API_KEY")
HF_TOKEN = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or os.getenv("HF_API_TOKEN")
BOT_USERNAME = os.getenv("BOT_USERNAME", "")

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing")

client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

logging.basicConfig(format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO)
log = logging.getLogger("NEXORA")

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row

memory = defaultdict(lambda: deque(maxlen=20))
ai_mode = set()
waiting_movie = set()
waiting_music = set()
waiting_photo = set()
profile_edit_state = {}
search_queue = deque()
anon_queue = deque()
anon_partner = {}
session_state = {}

PROFILE_PLACEHOLDER = "https://placehold.co/600x600/png?text=NEXORA"
INSULTS = {"اسکل", "احمق", "کودن", "idiot", "stupid", "dumb", "moron"}
COIN_PACKAGES = [(320, 240000), (540, 380000), (1500, 560000), (2800, 800000), (6800, 1500000)]

def now_iso():
    return datetime.utcnow().isoformat()

def gen_code(prefix="user", length=5):
    chars = string.ascii_letters + string.digits
    return f"{prefix}_{''.join(random.choice(chars) for _ in range(length))}"

def clean_html(text):
    return re.sub(r"<[^>]+>", "", text or "").strip()

def parse_latlon(text):
    try:
        lat, lon = [x.strip() for x in text.split(",")]
        return float(lat), float(lon)
    except Exception:
        return None

def distance_km(a, b):
    if not a or not b:
        return None
    lat1, lon1 = a
    lat2, lon2 = b
    r = 6371.0
    dlat = radians(lat2 - lat1)
    dlon = radians(lon2 - lon1)
    aa = sin(dlat / 2) ** 2 + cos(radians(lat1)) * cos(radians(lat2)) * sin(dlon / 2) ** 2
    return r * 2 * atan2(sqrt(aa), sqrt(1 - aa))

def has_insult(text):
    t = (text or "").lower()
    return any(w in t for w in INSULTS)

def _columns(table):
    return {r["name"] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}

def _ensure_column(table, column, ddl):
    if column not in _columns(table):
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        db.commit()

def init_db():
    db.execute("""
    CREATE TABLE IF NOT EXISTS users (
      user_id INTEGER PRIMARY KEY,
      username TEXT,
      first_name TEXT,
      anon_code TEXT UNIQUE,
      language TEXT DEFAULT 'Persian',
      gender TEXT,
      province TEXT,
      city TEXT,
      age INTEGER,
      bio TEXT,
      interests TEXT,
      photo_file_id TEXT,
      coins INTEGER DEFAULT 0,
      likes_enabled INTEGER DEFAULT 1,
      silent INTEGER DEFAULT 0,
      request_filter INTEGER DEFAULT 0,
      same_age INTEGER DEFAULT 0,
      gps_lat REAL,
      gps_lon REAL,
      gps_text TEXT,
      last_seen TEXT,
      deleted INTEGER DEFAULT 0,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      updated_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""
    CREATE TABLE IF NOT EXISTS likes (
      liker_id INTEGER,
      liked_id INTEGER,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(liker_id, liked_id)
    )""")
    db.execute("""
    CREATE TABLE IF NOT EXISTS contacts (
      owner_id INTEGER,
      contact_id INTEGER,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(owner_id, contact_id)
    )""")
    db.execute("""
    CREATE TABLE IF NOT EXISTS blocks (
      blocker_id INTEGER,
      blocked_id INTEGER,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      PRIMARY KEY(blocker_id, blocked_id)
    )""")
    db.execute("""
    CREATE TABLE IF NOT EXISTS reports (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      reporter_id INTEGER,
      target_id INTEGER,
      reason TEXT,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""
    CREATE TABLE IF NOT EXISTS search_queue (
      user_id INTEGER PRIMARY KEY,
      mode TEXT,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""
    CREATE TABLE IF NOT EXISTS anon_queue (
      user_id INTEGER PRIMARY KEY,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""
    CREATE TABLE IF NOT EXISTS sessions (
      session_id TEXT PRIMARY KEY,
      user_a INTEGER,
      user_b INTEGER,
      mode TEXT,
      anon INTEGER DEFAULT 0,
      active INTEGER DEFAULT 1,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP,
      ended_at TEXT
    )""")
    db.execute("""
    CREATE TABLE IF NOT EXISTS session_messages (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      session_id TEXT,
      from_id INTEGER,
      to_id INTEGER,
      telegram_message_id INTEGER,
      created_at TEXT DEFAULT CURRENT_TIMESTAMP
    )""")
    db.commit()
    for c, ddl in [
        ("anon_code", "TEXT UNIQUE"), ("language", "TEXT DEFAULT 'Persian'"), ("gender", "TEXT"),
        ("province", "TEXT"), ("city", "TEXT"), ("age", "INTEGER"), ("bio", "TEXT"),
        ("interests", "TEXT"), ("photo_file_id", "TEXT"), ("coins", "INTEGER DEFAULT 0"),
        ("likes_enabled", "INTEGER DEFAULT 1"), ("silent", "INTEGER DEFAULT 0"),
        ("request_filter", "INTEGER DEFAULT 0"), ("same_age", "INTEGER DEFAULT 0"),
        ("gps_lat", "REAL"), ("gps_lon", "REAL"), ("gps_text", "TEXT"),
        ("last_seen", "TEXT"), ("deleted", "INTEGER DEFAULT 0"), ("updated_at", "TEXT")
    ]:
        _ensure_column("users", c, ddl)

def get_user(uid):
    return db.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()

def ensure_user(uid, username, first_name):
    row = get_user(uid)
    if not row:
        code = gen_code("user", 5)
        while db.execute("SELECT 1 FROM users WHERE anon_code=?", (code,)).fetchone():
            code = gen_code("user", 5)
        db.execute("""
            INSERT INTO users(user_id, username, first_name, anon_code, language, last_seen, created_at, updated_at)
            VALUES(?,?,?,?, 'Persian', ?, ?, ?)
        """, (uid, username, first_name, code, now_iso(), now_iso(), now_iso()))
        db.commit()
    else:
        db.execute("UPDATE users SET username=?, first_name=?, last_seen=?, updated_at=? WHERE user_id=?",
                   (username, first_name, now_iso(), now_iso(), uid))
        db.commit()

def set_field(uid, field, value):
    db.execute(f"UPDATE users SET {field}=?, updated_at=? WHERE user_id=?", (value, now_iso(), uid))
    db.commit()

def add_coins(uid, amount):
    db.execute("UPDATE users SET coins=COALESCE(coins,0)+?, updated_at=? WHERE user_id=?", (amount, now_iso(), uid))
    db.commit()

def spend_coins(uid, amount):
    row = get_user(uid)
    if not row or int(row["coins"] or 0) < amount:
        return False
    db.execute("UPDATE users SET coins=coins-?, updated_at=? WHERE user_id=?", (amount, now_iso(), uid))
    db.commit()
    return True

def set_online(uid):
    set_field(uid, "last_seen", now_iso())

def is_blocked(a, b):
    return db.execute("SELECT 1 FROM blocks WHERE blocker_id=? AND blocked_id=?", (a, b)).fetchone() is not None

def block_user(a, b):
    db.execute("INSERT OR IGNORE INTO blocks(blocker_id, blocked_id) VALUES(?,?)", (a, b))
    db.commit()

def add_contact(a, b):
    db.execute("INSERT OR IGNORE INTO contacts(owner_id, contact_id) VALUES(?,?)", (a, b))
    db.commit()

def report_user(a, b, reason):
    db.execute("INSERT INTO reports(reporter_id, target_id, reason) VALUES(?,?,?)", (a, b, reason))
    db.commit()

def liked(a, b):
    return db.execute("SELECT 1 FROM likes WHERE liker_id=? AND liked_id=?", (a, b)).fetchone() is not None

def toggle_like(a, b):
    if liked(a, b):
        db.execute("DELETE FROM likes WHERE liker_id=? AND liked_id=?", (a, b))
        db.commit()
        return False
    db.execute("INSERT OR IGNORE INTO likes(liker_id, liked_id) VALUES(?,?)", (a, b))
    db.commit()
    return True

def likes_count(uid):
    return db.execute("SELECT COUNT(*) c FROM likes WHERE liked_id=?", (uid,)).fetchone()["c"]

def get_session(uid):
    sid = session_state.get(uid)
    if sid:
        return db.execute("SELECT * FROM sessions WHERE session_id=? AND active=1", (sid,)).fetchone()
    return db.execute("SELECT * FROM sessions WHERE active=1 AND (user_a=? OR user_b=?)", (uid, uid)).fetchone()

def other(session_row, uid):
    if not session_row:
        return None
    return session_row["user_b"] if session_row["user_a"] == uid else session_row["user_a"]

def create_session(a, b, mode="search", anon=0):
    sid = gen_code("sess", 8)
    db.execute("INSERT INTO sessions(session_id, user_a, user_b, mode, anon, active, created_at) VALUES(?,?,?,?,?,1,?)",
               (sid, a, b, mode, anon, now_iso()))
    db.commit()
    session_state[a] = sid
    session_state[b] = sid
    return sid

def end_session(sid):
    db.execute("UPDATE sessions SET active=0, ended_at=? WHERE session_id=?", (now_iso(), sid))
    db.commit()

def store_msg(sid, from_id, to_id, msg_id):
    db.execute("INSERT INTO session_messages(session_id, from_id, to_id, telegram_message_id, created_at) VALUES(?,?,?,?,?)",
               (sid, from_id, to_id, msg_id, now_iso()))
    db.commit()

def delete_session_msgs(sid, bot):
    rows = db.execute("SELECT telegram_message_id, to_id FROM session_messages WHERE session_id=?", (sid,)).fetchall()
    for r in rows:
        try:
            asyncio.create_task(bot.delete_message(chat_id=r["to_id"], message_id=r["telegram_message_id"]))
        except Exception:
            pass
    db.execute("DELETE FROM session_messages WHERE session_id=?", (sid,))
    db.commit()

def add_search(uid, mode):
    db.execute("INSERT OR REPLACE INTO search_queue(user_id, mode, created_at) VALUES(?,?,?)", (uid, mode, now_iso()))
    db.commit()
    if uid not in search_queue:
        search_queue.append(uid)

def remove_search(uid):
    db.execute("DELETE FROM search_queue WHERE user_id=?", (uid,))
    db.commit()
    try:
        search_queue.remove(uid)
    except ValueError:
        pass

def add_anon(uid):
    db.execute("INSERT OR REPLACE INTO anon_queue(user_id, created_at) VALUES(?,?)", (uid, now_iso()))
    db.commit()
    if uid not in anon_queue:
        anon_queue.append(uid)

def remove_anon(uid):
    db.execute("DELETE FROM anon_queue WHERE user_id=?", (uid,))
    db.commit()
    try:
        anon_queue.remove(uid)
    except ValueError:
        pass
    anon_partner.pop(uid, None)

def load_queues():
    search_queue.clear()
    anon_queue.clear()
    for r in db.execute("SELECT user_id FROM search_queue ORDER BY created_at ASC").fetchall():
        search_queue.append(r["user_id"])
    for r in db.execute("SELECT user_id FROM anon_queue ORDER BY created_at ASC").fetchall():
        anon_queue.append(r["user_id"])

def gender_label(row):
    g = (row["gender"] or "").strip()
    return "پسر🏖️" if g == "boy" else ("دختر🌷" if g == "girl" else "نامشخص")

def online_label(row):
    if not row or not row["last_seen"]:
        return "قبلا آنلاین بود"
    try:
        dt = datetime.fromisoformat(row["last_seen"])
        return "هم اکنون 👀 آنلاین" if datetime.utcnow() - dt <= timedelta(minutes=10) else "قبلا آنلاین بود"
    except Exception:
        return "قبلا آنلاین بود"

def anon_link(row):
    if not row:
        return ""
    if BOT_USERNAME:
        return f"https://t.me/{BOT_USERNAME}?start=inv_{row['anon_code']}"
    return f"/start inv_{row['anon_code']}"

def profile_text(row):
    if not row:
        return "کاربر پیدا نشد."
    return (
        f"• نام: {row['first_name'] or 'نامشخص'}\n"
        f"• جنسیت: {gender_label(row)}\n"
        f"• استان: {row['province'] or 'ثبت نشده'}\n"
        f"• شهر: {row['city'] or 'ثبت نشده'}\n"
        f"• سن: {row['age'] if row['age'] is not None else 'ثبت نشده'}\n\n"
        f"• تعداد لایک ها: {likes_count(row['user_id'])}\n"
        f"• {online_label(row)}\n"
        f"• آیدی : {row['anon_code']}\n"
        f"• سکه: {int(row['coins'] or 0):,}\n\n"
        f"• بیو: {row['bio'] or 'ثبت نشده'}\n"
        f"• علایق: {row['interests'] or 'ثبت نشده'}\n"
        f"• GPS: {row['gps_text'] or 'ثبت نشده'}\n"
    )

def main_kb(uid):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 پروفایل", callback_data="menu:profile"), InlineKeyboardButton("🔎 جستجو", callback_data="menu:search")],
        [InlineKeyboardButton("🕵️ لینک ناشناس من", callback_data="menu:anon_link"), InlineKeyboardButton("🕵️ چت ناشناس", callback_data="menu:anon")],
        [InlineKeyboardButton("🪙 سکه", callback_data="menu:coins"), InlineKeyboardButton("📚 راهنما", callback_data="menu:guide")],
        [InlineKeyboardButton("⚙️ تنظیمات پیشرفته", callback_data="menu:advanced"), InlineKeyboardButton("💬 AI", callback_data="menu:ai")],
        [InlineKeyboardButton("🔄 شروع دوباره", callback_data="menu:restart")],
    ])

def back_kb():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")]])

def coins_kb():
    rows = [[InlineKeyboardButton(f"خرید {c} سکه — {t:,} تومان", callback_data=f"coins:buy:{c}")] for c, t in COIN_PACKAGES]
    rows.append([InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")])
    return InlineKeyboardMarkup(rows)

def guide_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💳 سکه", callback_data="help:credit"), InlineKeyboardButton("📍 GPS", callback_data="help:gps")],
        [InlineKeyboardButton("👤 پروفایل", callback_data="help:profile"), InlineKeyboardButton("💬 چت خصوصی", callback_data="help:pchat")],
        [InlineKeyboardButton("📨 دایرکت", callback_data="help:direct"), InlineKeyboardButton("⌨️ میانبرها", callback_data="help:shortcuts")],
        [InlineKeyboardButton("🚫 قوانین", callback_data="help:terms"), InlineKeyboardButton("🔔 پایان چت", callback_data="help:chw")],
        [InlineKeyboardButton("👥 مخاطبین", callback_data="help:contacts"), InlineKeyboardButton("🗑 حذف پیام‌ها", callback_data="help:deleteMessage")],
        [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")],
    ])

def advanced_kb(uid):
    row = get_user(uid)
    silent = "✅ فعال" if row and int(row["silent"] or 0) else "❌ غیرفعال"
    reqf = "✅ فعال" if row and int(row["request_filter"] or 0) else "❌ غیرفعال"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"حالت سایلنت: {silent}", callback_data="adv:silent")],
        [InlineKeyboardButton(f"فیلتر درخواست چت: {reqf}", callback_data="adv:request_filter")],
        [InlineKeyboardButton("تنظیم آلارم ها", callback_data="adv:alerts")],
        [InlineKeyboardButton("ویرایش اطلاعات پروفایل", callback_data="menu:profile_edit")],
        [InlineKeyboardButton("حذف اکانت ربات", callback_data="adv:delete_account")],
        [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")],
    ])

def profile_edit_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎯 نام", callback_data="profile:set:name"), InlineKeyboardButton("🚻 جنسیت", callback_data="profile:set:gender")],
        [InlineKeyboardButton("🏞 استان", callback_data="profile:set:province"), InlineKeyboardButton("🏙 شهر", callback_data="profile:set:city")],
        [InlineKeyboardButton("🎂 سن", callback_data="profile:set:age"), InlineKeyboardButton("📝 بیو", callback_data="profile:set:bio")],
        [InlineKeyboardButton("❤️ علایق", callback_data="profile:set:interests"), InlineKeyboardButton("🖼 عکس", callback_data="profile:set:photo")],
        [InlineKeyboardButton("📍 GPS", callback_data="profile:set:gps")],
        [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:profile")],
    ])

def anon_kb(active=False, queued=False):
    if active or queued:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("⏭ نفر بعدی", callback_data="anon:next"), InlineKeyboardButton("❌ پایان چت", callback_data="anon:stop")],
            [InlineKeyboardButton("🚨 گزارش کاربر", callback_data="anon:report"), InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")],
        ])
    return InlineKeyboardMarkup([[InlineKeyboardButton("🔍 شروع جستجو", callback_data="anon:search")], [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")]])

def search_kb(uid):
    row = get_user(uid)
    same = "✅ فعال" if row and int(row["same_age"] or 0) else "❌ غیرفعال"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("جستجوی شانسی 🎲", callback_data="search:random"), InlineKeyboardButton("جستجو کاربرانی 👥", callback_data="search:any")],
        [InlineKeyboardButton("جستجوی دختر 👩", callback_data="search:girl"), InlineKeyboardButton("جستجوی پسر 👨", callback_data="search:boy")],
        [InlineKeyboardButton("جستجوی اطراف 📍", callback_data="search:nearby"), InlineKeyboardButton(f"همسن: {same}", callback_data="search:toggle_same_age")],
        [InlineKeyboardButton("وقفه/توقف جستجو", callback_data="search:stop"), InlineKeyboardButton("موقعیت GPS من", callback_data="search:gps")],
        [InlineKeyboardButton("مخاطبین", callback_data="menu:contacts"), InlineKeyboardButton("بلاک شده ها", callback_data="menu:blocked")],
        [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")],
    ])

def view_kb(viewer_id, target_id, sid=None):
    like_txt = "💔 آنلایک" if liked(viewer_id, target_id) else "❤️ لایک"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("👤 مشاهده پروفایل کاربر", callback_data=f"pv:{target_id}")],
        [InlineKeyboardButton("🔒 چت خصوصی", callback_data=f"private:{target_id}"), InlineKeyboardButton(like_txt, callback_data=f"like:{target_id}")],
        [InlineKeyboardButton("📨 درخواست چت", callback_data=f"req:{target_id}"), InlineKeyboardButton("💬 پیام دایرکت", callback_data=f"dm:{target_id}")],
        [InlineKeyboardButton("🚫 گزارش کاربر", callback_data=f"report:{target_id}"), InlineKeyboardButton("⛔ بلاک کاربر", callback_data=f"block:{target_id}")],
        [InlineKeyboardButton("➕ افزودن به مخاطبین", callback_data=f"contact:{target_id}"), InlineKeyboardButton("🗑 حذف پیام ها", callback_data=f"delmsgs:{sid or '0'}")],
        [InlineKeyboardButton("❌ پایان چت", callback_data=f"endchat:{sid or '0'}")],
        [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")],
    ])

HELP = {
    "help_credit": "💳 سکه برای شروع سریع‌تر چت، درخواست ویژه و برخی امکانات VIP استفاده می‌شود.",
    "help_gps": "📍 GPS را می‌توانی با ارسال موقعیت یا نوشتن lat,lon ثبت کنی.",
    "help_profile": "👤 پروفایل شامل نام، جنسیت، استان، شهر، سن، بیو و عکس است.",
    "help_pchat": "💬 چت خصوصی با protect_content ارسال می‌شود و تا حد ممکن خصوصی می‌ماند.",
    "help_direct": "📨 دایرکت، درخواست ارتباط مستقیم با کاربر است.",
    "help_shortcuts": "⌨️ /profile /search /anon /credit /silent /deleted_account",
    "help_terms": "🚫 قوانین: اسپم، مزاحمت، تهدید و سوءاستفاده ممنوع است.",
    "help_chw": "🔔 هنگام پایان چت، پیام پایان برای هر دو طرف نمایش داده می‌شود.",
    "help_contacts": "👥 مخاطبین، کاربرانی هستند که خودت ذخیره کرده‌ای.",
    "help_deleteMessage": "🗑 تا ۳۰ دقیقه بعد از پایان چت می‌توان پیام‌ها را حذف کرد.",
}

def session_end_text(uid):
    row = get_user(uid)
    return f"چت شما با {('/user_' + (row['anon_code'] if row else 'N/A'))} توسط شما قطع شد"

def ai_prompt(uid):
    return (
        "You are NEXORA, a smart Telegram assistant. Reply naturally in the user's language. "
        "Keep answers concise unless user asks for detail. You help with programming, tech, writing, translation, music, movies and everyday questions."
    )

async def show_main(update, context):
    user = update.effective_user
    ensure_user(user.id, user.username or "", user.first_name or "")
    set_online(user.id)
    text = (
        "🤍 به ربات ناشناس خوش اومدی!\n\n"
        "از منو می‌تونی پروفایل بسازی، جستجو کنی، چت ناشناس بری، سکه بخری و همه‌چیز رو مدیریت کنی."
    )
    if update.callback_query:
        q = update.callback_query
        try:
            await q.edit_message_text(text, reply_markup=main_kb(user.id))
        except Exception:
            await context.bot.send_message(chat_id=q.message.chat.id, text=text, reply_markup=main_kb(user.id))
    else:
        await update.message.reply_text(text, reply_markup=main_kb(user.id))

async def show_profile(update, context, target_id=None):
    viewer = update.effective_user
    ensure_user(viewer.id, viewer.username or "", viewer.first_name or "")
    set_online(viewer.id)
    target_id = target_id or viewer.id
    row = get_user(target_id)
    if not row:
        await update.effective_message.reply_text("کاربر پیدا نشد.")
        return
    photo = row["photo_file_id"] or PROFILE_PLACEHOLDER
    txt = profile_text(row)
    kb = view_kb(viewer.id, target_id, get_session(viewer.id)["session_id"] if get_session(viewer.id) else None)
    if update.callback_query:
        try:
            await update.callback_query.message.delete()
        except Exception:
            pass
        await context.bot.send_photo(chat_id=update.effective_chat.id, photo=photo, caption=txt, reply_markup=kb)
    else:
        await update.message.reply_photo(photo=photo, caption=txt, reply_markup=kb)

async def show_guide(update, context):
    txt = "📚 راهنما\n\n" + "\n".join([
        "• سکه", "• GPS", "• پروفایل", "• چت خصوصی", "• دایرکت", "• میانبرها", "• قوانین", "• مخاطبین", "• حذف پیام‌ها"
    ])
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=guide_kb())
    else:
        await update.message.reply_text(txt, reply_markup=guide_kb())

async def show_coins(update, context):
    txt = "🪙 خرید سکه\n\nبسته موردنظرت را انتخاب کن."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=coins_kb())
    else:
        await update.message.reply_text(txt, reply_markup=coins_kb())

async def show_advanced(update, context):
    txt = "⚙️ تنظیمات پیشرفته\n\nسایلنت، فیلتر درخواست چت، آلارم‌ها و حذف حساب."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=advanced_kb(update.effective_user.id))
    else:
        await update.message.reply_text(txt, reply_markup=advanced_kb(update.effective_user.id))

async def show_search(update, context):
    uid = update.effective_user.id
    row = get_user(uid)
    same = "✅ فعال" if row and int(row["same_age"] or 0) else "❌ غیرفعال"
    txt = f"🔎 درحال جستجوی مخاطب ناشناس شما\n🎲  -جستجوی شانسی\n\n⏳ حداکثر تا ۲ دقیقه صبر کنید.\n\n⚙️ جستجوی همسن : {same}"
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=search_kb(uid))
    else:
        await update.message.reply_text(txt, reply_markup=search_kb(uid))

async def show_anon(update, context):
    uid = update.effective_user.id
    txt = "🕵️ Anonymous Chat\n\n" + ("تو الان مچ شدی." if uid in anon_partner else "برای شروع جستجو، روی دکمه زیر بزن.")
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=anon_kb(active=uid in anon_partner, queued=uid in anon_queue))
    else:
        await update.message.reply_text(txt, reply_markup=anon_kb(active=uid in anon_partner, queued=uid in anon_queue))

async def start_ai(update, context):
    ai_mode.add(update.effective_user.id)
    txt = "🤖 AI MODE ACTIVATED!\n\nهرچی می‌خوای بپرس 😎"
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=back_kb())
    else:
        await update.message.reply_text(txt, reply_markup=back_kb())

async def ask_ai(update, context):
    uid = update.effective_user.id
    if not client:
        await update.message.reply_text("❌ GROQ_API_KEY تنظیم نشده.")
        return
    text = update.message.text
    memory[uid].append({"role": "user", "content": text})
    messages = [{"role": "system", "content": ai_prompt(uid)}] + list(memory[uid])
    try:
        await update.message.chat.send_action(ChatAction.TYPING)
        res = await asyncio.to_thread(
            client.chat.completions.create,
            model="llama-3.1-8b-instant",
            messages=messages,
            temperature=0.8,
            max_tokens=1200,
        )
        ans = res.choices[0].message.content or "🤖 الان یه لحظه هنگ کردم."
        memory[uid].append({"role": "assistant", "content": ans})
        await update.message.reply_text(ans, reply_markup=back_kb())
    except Exception:
        log.exception("AI ERROR")
        await update.message.reply_text("❌ خطا در AI.")

async def prompt_music(update, context):
    waiting_music.add(update.effective_user.id)
    txt = "🎵 اسم آهنگ یا خواننده رو بفرست، یا فایل صوتی/ویس بفرست."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=back_kb())
    else:
        await update.message.reply_text(txt, reply_markup=back_kb())

async def recognize_music(update, context):
    if not AUDD_API_TOKEN:
        await update.message.reply_text("❌ AUDD تنظیم نشده.")
        return
    msg = update.message
    file_id = msg.audio.file_id if msg.audio else (msg.voice.file_id if msg.voice else msg.video.file_id if msg.video else None)
    if not file_id:
        return
    temp_path = None
    try:
        tg = await context.bot.get_file(file_id)
        with tempfile.NamedTemporaryFile(suffix=".media", delete=False) as temp:
            temp_path = temp.name
        await tg.download_to_drive(temp_path)
        with open(temp_path, "rb") as f:
            response = requests.post(
                "https://api.audd.io/",
                data={"api_token": AUDD_API_TOKEN, "return": "apple_music,spotify"},
                files={"file": f},
                timeout=60,
            )
        data = response.json()
        result = data.get("result")
        if not result:
            await msg.reply_text("❌ نتونستم آهنگ رو تشخیص بدم.")
            return
        await msg.reply_text(
            f"🎵 پیدا شد!\n\n🎼 {result.get('title','Unknown')}\n👤 {result.get('artist','Unknown')}\n💿 {result.get('album','Unknown')}",
            reply_markup=main_kb(msg.chat.id),
        )
    except Exception:
        log.exception("AUDD ERROR")
        await msg.reply_text("❌ خطا در تشخیص آهنگ.")
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)

async def prompt_movie(update, context):
    waiting_movie.add(update.effective_user.id)
    txt = "🎬 اسم فیلم یا سریال رو بفرست."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=back_kb())
    else:
        await update.message.reply_text(txt, reply_markup=back_kb())

async def search_movie(update, context):
    uid = update.effective_user.id
    query = update.message.text.strip()
    waiting_movie.discard(uid)
    try:
        response = requests.get("https://api.tvmaze.com/search/shows", params={"q": query}, timeout=10)
        results = response.json()
        if not results:
            await update.message.reply_text("❌ چیزی پیدا نشد.", reply_markup=main_kb(uid))
            return
        show = results[0]["show"]
        name = show.get("name", "Unknown")
        rating = (show.get("rating") or {}).get("average") or "N/A"
        genres = ", ".join(show.get("genres") or []) or "N/A"
        summary = clean_html(show.get("summary") or "")
        img = (show.get("image") or {}).get("original")
        txt = f"🎬 {name}\n\n⭐ {rating}\n🎭 {genres}\n\n{summary}"
        if img:
            await update.message.reply_photo(photo=img, caption=txt[:1024], reply_markup=main_kb(uid))
        else:
            await update.message.reply_text(txt, reply_markup=main_kb(uid))
    except Exception:
        log.exception("MOVIE ERROR")
        await update.message.reply_text("❌ خطا در جستجوی فیلم.", reply_markup=main_kb(uid))

async def prompt_photo(update, context):
    waiting_photo.add(update.effective_user.id)
    txt = "🖼️ عکس رو بفرست تا کیفیتش بهتر بشه."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=back_kb())
    else:
        await update.message.reply_text(txt, reply_markup=back_kb())

async def enhance_photo(update, context):
    if not HF_TOKEN:
        await update.message.reply_text("❌ HF_TOKEN تنظیم نشده.")
        return
    photo = update.message.photo[-1]
    inp = out = None
    try:
        tg = await context.bot.get_file(photo.file_id)
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as temp:
            inp = temp.name
        await tg.download_to_drive(inp)
        with open(inp, "rb") as f:
            img = f.read()
        response = requests.post(
            "https://api-inference.huggingface.co/models/caidas/swin2SR-classical-sr-x2-64",
            headers={"Authorization": f"Bearer {HF_TOKEN}"},
            data=img,
            timeout=120,
        )
        if response.status_code != 200:
            await update.message.reply_text("❌ سرویس پاسخ نداد.")
            return
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp:
            out = temp.name
            temp.write(response.content)
        with open(out, "rb") as f:
            await update.message.reply_photo(photo=f, caption="✨ کیفیت عکس بهتر شد.", reply_markup=main_kb(update.effective_user.id))
    except Exception:
        log.exception("IMAGE ERROR")
        await update.message.reply_text("❌ خطا هنگام افزایش کیفیت عکس.")
    finally:
        for p in [inp, out]:
            if p and os.path.exists(p):
                os.unlink(p)

def profile_mode_hint(mode):
    return {
        "name": "نام جدیدت رو بفرست.",
        "gender": "جنسیت: boy یا girl",
        "province": "استان رو بفرست.",
        "city": "شهر رو بفرست.",
        "age": "سن رو فقط عددی بفرست.",
        "bio": "بیوی جدید رو بفرست.",
        "interests": "علایق رو بفرست.",
        "gps": "lat,lon بفرست یا موقعیت ارسال کن.",
        "photo": "عکس جدید پروفایل رو بفرست.",
    }.get(mode, "مقدار جدید را بفرست.")

async def open_profile_edit(update, context):
    txt = "✏️ ویرایش اطلاعات پروفایل\n\nیکی از موارد زیر را انتخاب کن:"
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=profile_edit_kb())
    else:
        await update.message.reply_text(txt, reply_markup=profile_edit_kb())

async def set_edit_mode(update, context, mode):
    profile_edit_state[update.effective_user.id] = mode
    txt = profile_mode_hint(mode)
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=profile_edit_kb())
    else:
        await update.message.reply_text(txt, reply_markup=profile_edit_kb())

async def apply_profile_text(update, context):
    uid = update.effective_user.id
    mode = profile_edit_state.get(uid)
    if not mode:
        return False
    text = update.message.text.strip()
    if mode == "name":
        set_field(uid, "first_name", text)
    elif mode == "gender":
        if text.lower() not in ("boy", "girl"):
            await update.message.reply_text("فقط boy یا girl.")
            return True
        set_field(uid, "gender", text.lower())
    elif mode == "province":
        set_field(uid, "province", text)
    elif mode == "city":
        set_field(uid, "city", text)
    elif mode == "age":
        if not text.isdigit():
            await update.message.reply_text("فقط عدد بفرست.")
            return True
        set_field(uid, "age", int(text))
    elif mode == "bio":
        set_field(uid, "bio", text)
    elif mode == "interests":
        set_field(uid, "interests", text)
    elif mode == "gps":
        loc = parse_latlon(text)
        if not loc:
            await update.message.reply_text("فرمت درست نیست. مثال: 35.6892,51.3890")
            return True
        set_field(uid, "gps_lat", loc[0])
        set_field(uid, "gps_lon", loc[1])
        set_field(uid, "gps_text", text)
    else:
        return False
    profile_edit_state.pop(uid, None)
    await update.message.reply_text("✅ ذخیره شد.", reply_markup=main_kb(uid))
    await show_profile(update, context, uid)
    return True

async def apply_profile_photo(update, context):
    uid = update.effective_user.id
    if profile_edit_state.get(uid) != "photo":
        return False
    if not update.message.photo:
        return True
    set_field(uid, "photo_file_id", update.message.photo[-1].file_id)
    profile_edit_state.pop(uid, None)
    await update.message.reply_text("🖼️ عکس پروفایل ذخیره شد.", reply_markup=main_kb(uid))
    await show_profile(update, context, uid)
    return True

def anon_text(uid):
    if uid in anon_partner:
        return "🕵️ Anonymous Chat\n\nتو الان مچ شدی."
    if uid in anon_queue:
        row = get_user(uid)
        same = "✅ فعال" if row and int(row["same_age"] or 0) else "❌ غیرفعال"
        return f"🔎 درحال جستجوی مخاطب ناشناس شما\n🎲  -جستجوی شانسی\n\n⏳ حداکثر تا ۲ دقیقه صبر کنید.\n\n⚙️ جستجوی همسن : {same}"
    return "🕵️ Anonymous Chat\n\nپیدا کردن یک نفر برای چت ناشناس."

async def anon_notify(context, a, b):
    for uid in (a, b):
        try:
            await context.bot.send_message(uid, "🤩😉 پیدا کردم و وصل‌تون کردم!\nبه مخاطبت 👋 کن 🗣", reply_markup=anon_kb(active=True), protect_content=True)
        except Exception:
            pass

async def anon_try_match(context):
    users = []
    while anon_queue:
        uid = anon_queue.popleft()
        if db.execute("SELECT 1 FROM anon_queue WHERE user_id=?", (uid,)).fetchone():
            users.append(uid)
    while len(users) >= 2:
        a = users.pop(0)
        b = users.pop(0)
        if a == b:
            continue
        sid = create_session(a, b, mode="anon", anon=1)
        anon_partner[a] = b
        anon_partner[b] = a
        db.execute("DELETE FROM anon_queue WHERE user_id IN (?,?)", (a, b))
        db.commit()
        await anon_notify(context, a, b)
    for uid in users:
        anon_queue.append(uid)

async def end_anon(context, uid, notify=True):
    partner = anon_partner.pop(uid, None)
    remove_anon(uid)
    if partner:
        anon_partner.pop(partner, None)
        remove_anon(partner)
        row = get_session(uid)
        if row:
            end_session(row["session_id"])
        if notify:
            try:
                await context.bot.send_message(partner, "🔓 طرف مقابل چت ناشناس را ترک کرد.", reply_markup=anon_kb(), protect_content=True)
            except Exception:
                pass

def search_matchable(a_row, b_row, mode):
    if not a_row or not b_row:
        return False
    if is_blocked(a_row["user_id"], b_row["user_id"]) or is_blocked(b_row["user_id"], a_row["user_id"]):
        return False
    if mode == "girl" and (b_row["gender"] or "") != "girl":
        return False
    if mode == "boy" and (b_row["gender"] or "") != "boy":
        return False
    if mode == "nearby":
        da = (a_row["gps_lat"], a_row["gps_lon"])
        dbb = (b_row["gps_lat"], b_row["gps_lon"])
        d = distance_km(da, dbb)
        if d is None or d > 100:
            return False
    if int(a_row["same_age"] or 0):
        if a_row["age"] is None or b_row["age"] is None:
            return False
        if abs(int(a_row["age"]) - int(b_row["age"])) > 0:
            return False
    return True

async def show_connected(context, a, b, mode="search"):
    a_row = get_user(a)
    b_row = get_user(b)
    sid = create_session(a, b, mode=mode, anon=0)
    txt = "🤩😉 پیدا کردم و وصل‌تون کردم!\nبه مخاطبت 👋 کن 🗣\n\n⚠️ هشدار جدی!\nاگر طرف مقابل در همان ابتدای چت درخواست پیوی داد، اعتماد نکن."
    for me, other_uid, other_row in [(a, b, b_row), (b, a, a_row)]:
        try:
            await context.bot.send_photo(
                me,
                photo=other_row["photo_file_id"] or PROFILE_PLACEHOLDER,
                caption=txt + "\n\n" + profile_text(other_row),
                reply_markup=view_kb(me, other_uid, sid),
                protect_content=True,
            )
        except Exception:
            await context.bot.send_message(
                me,
                text=txt + "\n\n" + profile_text(other_row),
                reply_markup=view_kb(me, other_uid, sid),
                protect_content=True,
            )

async def search_try_match(context):
    candidates = []
    while search_queue:
        uid = search_queue.popleft()
        if db.execute("SELECT 1 FROM search_queue WHERE user_id=?", (uid,)).fetchone():
            candidates.append(uid)
    i = 0
    while i < len(candidates) - 1:
        a = candidates[i]
        a_req = db.execute("SELECT mode FROM search_queue WHERE user_id=?", (a,)).fetchone()
        a_row = get_user(a)
        found = False
        for j in range(i + 1, len(candidates)):
            b = candidates[j]
            b_row = get_user(b)
            if not a_req:
                continue
            mode = a_req["mode"]
            if search_matchable(a_row, b_row, mode):
                remove_search(a)
                remove_search(b)
                await show_connected(context, a, b, mode=mode)
                candidates.pop(j)
                found = True
                break
        if not found:
            i += 1
    for uid in candidates:
        if db.execute("SELECT 1 FROM search_queue WHERE user_id=?", (uid,)).fetchone():
            search_queue.append(uid)

async def relay_message(update, context):
    uid = update.effective_user.id
    row = get_session(uid)
    if not row:
        return False
    peer = other(row, uid)
    if not peer:
        return False
    if is_blocked(peer, uid) or is_blocked(uid, peer):
        await update.message.reply_text("⛔ به خاطر بلاک، ارسال ممکن نیست.")
        return True
    try:
        if update.message.text:
            m = await context.bot.send_message(peer, update.message.text, protect_content=True)
        elif update.message.photo:
            m = await context.bot.send_photo(peer, update.message.photo[-1].file_id, caption=update.message.caption or None, protect_content=True)
        elif update.message.voice:
            m = await context.bot.send_voice(peer, update.message.voice.file_id, caption=update.message.caption or None, protect_content=True)
        elif update.message.audio:
            m = await context.bot.send_audio(peer, update.message.audio.file_id, caption=update.message.caption or None, protect_content=True)
        elif update.message.video:
            m = await context.bot.send_video(peer, update.message.video.file_id, caption=update.message.caption or None, protect_content=True)
        else:
            return False
        store_msg(row["session_id"], uid, peer, m.message_id)
        await update.message.reply_text("✅ فرستاده شد.")
        return True
    except Exception:
        log.exception("relay failed")
        await update.message.reply_text("❌ ارسال پیام ممکن نشد.")
        return True

async def toggle_silent(update, context):
    uid = update.effective_user.id
    row = get_user(uid)
    val = 0 if row and int(row["silent"] or 0) else 1
    set_field(uid, "silent", val)
    await update.callback_query.answer("تغییر کرد")
    await show_advanced(update, context)

async def toggle_request_filter(update, context):
    uid = update.effective_user.id
    row = get_user(uid)
    val = 0 if row and int(row["request_filter"] or 0) else 1
    set_field(uid, "request_filter", val)
    await update.callback_query.answer("تغییر کرد")
    await show_advanced(update, context)

async def delete_account(update, context):
    set_field(update.effective_user.id, "deleted", 1)
    await update.callback_query.edit_message_text("✅ حساب شما حذف/غیرفعال شد.", reply_markup=main_kb(update.effective_user.id))

async def buy_coins(update, context, coins):
    amount = dict(COIN_PACKAGES).get(coins)
    txt = f"🪙 درخواست خرید {coins} سکه ثبت شد.\n\nمبلغ: {amount:,} تومان\nاین نسخه پرداخت را به تایید ادمین وصل می‌کند."
    if ADMIN_ID:
        try:
            await context.bot.send_message(ADMIN_ID, f"🪙 Buy coins\nUser: {update.effective_user.id}\nCoins: {coins}\nAmount: {amount}")
        except Exception:
            pass
    await update.callback_query.edit_message_text(txt, reply_markup=coins_kb())

async def handle_location(update, context):
    uid = update.effective_user.id
    ensure_user(uid, update.effective_user.username or "", update.effective_user.first_name or "")
    set_online(uid)
    loc = update.message.location
    set_field(uid, "gps_lat", loc.latitude)
    set_field(uid, "gps_lon", loc.longitude)
    set_field(uid, "gps_text", f"{loc.latitude},{loc.longitude}")
    await update.message.reply_text("📍 موقعیت GPS ذخیره شد.", reply_markup=main_kb(uid))

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    ensure_user(user.id, user.username or "", user.first_name or "")
    set_online(user.id)
    args = context.args or []
    if args and args[0].startswith("inv_"):
        code = args[0].split("inv_", 1)[1]
        row = db.execute("SELECT * FROM users WHERE anon_code=?", (code,)).fetchone()
        if row and row["user_id"] != user.id:
            await update.message.reply_text(
                "سلام . هستم ✋\n\nلینک زیر رو لمس کن و هر حرفی که تو دلت هست یا هر انتقادی که نسبت به من داری رو با خیال راحت بنویس و بفرست. بدون اینکه از اسمت باخبر بشم پیامت به من می‌رسه. خودتم می‌تونی امتحان کنی و از بقیه بخوای راحت و ناشناس بهت پیام بفرستن، حرفای خیلی جالبی می‌شنوی! 😉\n\n👇👇\n"
                f"{anon_link(row)}\n\n"
                "☝️ پیام بالا رو به دوستات و گروه‌هایی که می‌شناسی فـوروارد کن یا لـینک داخلش رو تو شبکه‌های اجتماعی بذار و توئیت کن، تا بقیه بتونن بهت پیام ناشناس بفرستن.",
                reply_markup=main_kb(user.id),
            )
            return
    await show_main(update, context)

async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    u = q.from_user
    ensure_user(u.id, u.username or "", u.first_name or "")
    set_online(u.id)
    data = q.data

    if data == "menu:main":
        await show_main(update, context); return
    if data == "menu:profile":
        await show_profile(update, context, u.id); return
    if data == "menu:profile_edit":
        await open_profile_edit(update, context); return
    if data == "menu:guide":
        await show_guide(update, context); return
    if data == "menu:coins":
        await show_coins(update, context); return
    if data == "menu:advanced":
        await show_advanced(update, context); return
    if data == "menu:search":
        await show_search(update, context); return
    if data == "menu:anon":
        await show_anon(update, context); return
    if data == "menu:anon_link":
        row = get_user(u.id)
        txt = f"سلام . هستم ✋\n\nلینک زیر رو لمس کن و هر حرفی که تو دلت هست یا هر انتقادی که نسبت به من داری رو با خیال راحت بنویس و بفرست.\n\n👇👇\n{anon_link(row)}"
        await q.edit_message_text(txt, reply_markup=main_kb(u.id)); return
    if data == "menu:ai":
        if u.id in ai_mode:
            ai_mode.discard(u.id)
            await q.edit_message_text("🤖 AI خاموش شد.", reply_markup=main_kb(u.id))
        else:
            await start_ai(update, context)
        return
    if data == "menu:restart":
        ai_mode.discard(u.id); waiting_movie.discard(u.id); waiting_music.discard(u.id); waiting_photo.discard(u.id); profile_edit_state.pop(u.id, None); memory[u.id].clear()
        await show_main(update, context); return
    if data == "menu:contacts":
        rows = db.execute("SELECT contact_id FROM contacts WHERE owner_id=?", (u.id,)).fetchall()
        txt = "👥 مخاطبین\n\n" + ("\n".join(str(r["contact_id"]) for r in rows) if rows else "هنوز مخاطبی نداری")
        await q.edit_message_text(txt, reply_markup=main_kb(u.id)); return
    if data == "menu:blocked":
        rows = db.execute("SELECT blocked_id FROM blocks WHERE blocker_id=?", (u.id,)).fetchall()
        txt = "⛔ بلاک شده ها\n\n" + ("\n".join(str(r["blocked_id"]) for r in rows) if rows else "هنوز کسی بلاک نشده")
        await q.edit_message_text(txt, reply_markup=main_kb(u.id)); return

    if data.startswith("help:"):
        key = "help_" + data.split(":", 1)[1]
        await q.edit_message_text(HELP.get(key, "اطلاعاتی موجود نیست."), reply_markup=guide_kb()); return

    if data == "adv:silent":
        await toggle_silent(update, context); return
    if data == "adv:request_filter":
        await toggle_request_filter(update, context); return
    if data == "adv:alerts":
        await q.edit_message_text("🔔 تنظیم آلارم‌ها فعلاً از طریق تنظیمات داخلی انجام می‌شود.", reply_markup=advanced_kb(u.id)); return
    if data == "adv:delete_account":
        await q.edit_message_text("🗑 برای حذف حساب تایید کن.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("✅ تایید حذف", callback_data="delete:confirm")], [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")]])); return
    if data == "delete:confirm":
        await delete_account(update, context); return

    if data.startswith("profile:set:"):
        await set_edit_mode(update, context, data.split(":", 2)[2]); return

    if data.startswith("coins:buy:"):
        await buy_coins(update, context, int(data.split(":")[-1])); return

    if data.startswith("search:"):
        mode = data.split(":", 1)[1]
        row = get_user(u.id)
        if mode == "toggle_same_age":
            set_field(u.id, "same_age", 0 if row and int(row["same_age"] or 0) else 1)
            await show_search(update, context); return
        if mode == "stop":
            remove_search(u.id)
            await q.edit_message_text("⏹ جستجو متوقف شد.", reply_markup=search_kb(u.id)); return
        if mode == "gps":
            await q.edit_message_text("📍 موقعیت GPS خودت را به صورت lat,lon بفرست یا از location استفاده کن.", reply_markup=search_kb(u.id)); return
        add_search(u.id, mode)
        await q.edit_message_text(f"🔎 جستجوی {mode} شروع شد...", reply_markup=search_kb(u.id))
        await search_try_match(context)
        return

    if data == "anon:search":
        add_anon(u.id)
        await q.edit_message_text("🔍 در حال جستجوی مخاطب ناشناس شما...", reply_markup=anon_kb(queued=True))
        await anon_try_match(context)
        return
    if data == "anon:stop":
        await end_anon(context, u.id, True)
        await q.edit_message_text("❌ چت ناشناس پایان یافت.", reply_markup=anon_kb())
        return
    if data == "anon:next":
        await end_anon(context, u.id, True)
        add_anon(u.id)
        await q.edit_message_text("⏭ نفر بعدی...", reply_markup=anon_kb(queued=True))
        await anon_try_match(context)
        return
    if data == "anon:report":
        partner = anon_partner.get(u.id)
        if partner:
            report_user(u.id, partner, "anonymous_chat_report")
            if ADMIN_ID:
                try:
                    await context.bot.send_message(ADMIN_ID, f"🚨 Anonymous report\nReporter: {u.id}\nTarget: {partner}")
                except Exception:
                    pass
            await q.edit_message_text("🚨 گزارش ثبت شد.", reply_markup=anon_kb(active=True))
        else:
            await q.edit_message_text("فعلاً مچی نداری که گزارشش کنی.", reply_markup=anon_kb())
        return

    if data.startswith("pv:"):
        await show_profile(update, context, int(data.split(":")[-1])); return
    if data.startswith("like:"):
        target = int(data.split(":")[-1]); toggle_like(u.id, target); await show_profile(update, context, target); return
    if data.startswith("contact:"):
        add_contact(u.id, int(data.split(":")[-1])); await q.answer("به مخاطبین اضافه شد."); return
    if data.startswith("block:"):
        block_user(u.id, int(data.split(":")[-1])); await q.answer("بلاک شد."); return
    if data.startswith("report:"):
        target = int(data.split(":")[-1]); report_user(u.id, target, "profile_report"); await q.answer("گزارش ثبت شد."); return
    if data.startswith("dm:") or data.startswith("req:"):
        target = int(data.split(":")[-1])
        if get_user(target) and int(get_user(target)["request_filter"] or 0):
            await q.answer("این کاربر درخواست‌ها را بسته است.", show_alert=True)
            return
        kb = InlineKeyboardMarkup([[InlineKeyboardButton("✅ قبول", callback_data=f"direct:accept:{u.id}"), InlineKeyboardButton("❌ رد", callback_data=f"direct:decline:{u.id}")]])
        await context.bot.send_message(target, f"📨 درخواست چت از {u.id}", reply_markup=kb, protect_content=True)
        await q.answer("ارسال شد."); return
    if data.startswith("private:"):
        await q.answer("چت خصوصی فعال شد.", show_alert=False); return
    if data.startswith("delmsgs:"):
        sid = data.split(":")[-1]
        if sid != "0":
            delete_session_msgs(sid, context.bot)
            await q.answer("پیام‌ها برای حذف صف شدند.")
        return
    if data.startswith("endchat:"):
        sid = data.split(":")[-1]
        row = get_session(u.id)
        if row and row["session_id"] == sid:
            end_session(sid)
            peer = other(row, u.id)
            session_state.pop(u.id, None)
            if peer: session_state.pop(peer, None)
            if peer:
                try:
                    await context.bot.send_message(peer, session_end_text(u.id), protect_content=True)
                except Exception:
                    pass
        await q.edit_message_text("❌ چت شما قطع شد.", reply_markup=main_kb(u.id))
        return
    if data.startswith("direct:accept:"):
        requester = int(data.split(":")[-1])
        sid = create_session(requester, u.id, mode="direct")
        await context.bot.send_message(requester, f"✅ درخواست قبول شد.\n{session_end_text(u.id)}", reply_markup=view_kb(requester, u.id, sid), protect_content=True)
        await q.edit_message_text("✅ درخواست را قبول کردی.")
        return
    if data.startswith("direct:decline:"):
        requester = int(data.split(":")[-1])
        try:
            await context.bot.send_message(requester, "❌ درخواست چت رد شد.")
        except Exception:
            pass
        await q.edit_message_text("❌ درخواست را رد کردی.")
        return

async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    ensure_user(u.id, u.username or "", u.first_name or "")
    set_online(u.id)
    text = update.message.text.strip()

    if await apply_profile_text(update, context):
        return
    if await relay_message(update, context):
        return

    if has_insult(text):
        await update.message.reply_text("😏 آروم‌تر صحبت کن، حالا بگو چی می‌خوای.")

    if text in ("🇮🇷 فارسی", "🇬🇧 English"):
        set_field(u.id, "language", "Persian" if text == "🇮🇷 فارسی" else "English")
        await show_main(update, context)
        return

    if text == "/silent":
        row = get_user(u.id)
        val = 0 if row and int(row["silent"] or 0) else 1
        set_field(u.id, "silent", val)
        await update.message.reply_text(f"🔕 حالت سایلنت {'فعال' if val else 'غیرفعال'} شد.")
        return
    if text == "/credit":
        await show_coins(update, context); return
    if text == "/profile":
        await show_profile(update, context, u.id); return
    if text == "/search":
        await show_search(update, context); return
    if text == "/anon":
        await show_anon(update, context); return
    if text == "/guide":
        await show_guide(update, context); return
    if text == "/deleted_account":
        set_field(u.id, "deleted", 1)
        await update.message.reply_text("✅ حساب شما حذف/غیرفعال شد.")
        return

    if text == "🤖 AI":
        await start_ai(update, context); return
    if text == "🎵 Music":
        await prompt_music(update, context); return
    if text == "🎬 Movie":
        await prompt_movie(update, context); return
    if text == "🖼 Photo":
        await prompt_photo(update, context); return

    if u.id in ai_mode:
        await ask_ai(update, context)
        return
    if u.id in waiting_movie:
        await search_movie(update, context)
        return
    if u.id in waiting_music:
        await recognize_music(update, context)
        return

    await update.message.reply_text("👇 از منوی اصلی یکی رو انتخاب کن.", reply_markup=main_kb(u.id))

async def handle_media(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    ensure_user(u.id, u.username or "", u.first_name or "")
    set_online(u.id)

    if await apply_profile_photo(update, context):
        return
    if await relay_message(update, context):
        return
    if update.message.photo and u.id in waiting_photo:
        waiting_photo.discard(u.id)
        await enhance_photo(update, context)
        return
    if update.message.audio or update.message.voice or update.message.video:
        await recognize_music(update, context)
        return

async def handle_location(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    ensure_user(u.id, u.username or "", u.first_name or "")
    set_online(u.id)
    loc = update.message.location
    set_field(u.id, "gps_lat", loc.latitude)
    set_field(u.id, "gps_lon", loc.longitude)
    set_field(u.id, "gps_text", f"{loc.latitude},{loc.longitude}")
    await update.message.reply_text("📍 موقعیت GPS ذخیره شد.", reply_markup=main_kb(u.id))

async def cmd_profile(update, context): await show_profile(update, context, update.effective_user.id)
async def cmd_search(update, context): await show_search(update, context)
async def cmd_anon(update, context): await show_anon(update, context)
async def cmd_credit(update, context): await show_coins(update, context)
async def cmd_guide(update, context): await show_guide(update, context)
async def cmd_silent(update, context):
    uid = update.effective_user.id
    row = get_user(uid)
    set_field(uid, "silent", 0 if row and int(row["silent"] or 0) else 1)
    await update.message.reply_text("🔕 حالت سایلنت تغییر کرد.")
async def cmd_deleted_account(update, context):
    set_field(update.effective_user.id, "deleted", 1)
    await update.message.reply_text("✅ حساب شما حذف/غیرفعال شد.")

def main():
    init_db()
    load_queues()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("profile", cmd_profile))
    app.add_handler(CommandHandler("search", cmd_search))
    app.add_handler(CommandHandler("anon", cmd_anon))
    app.add_handler(CommandHandler("credit", cmd_credit))
    app.add_handler(CommandHandler("guide", cmd_guide))
    app.add_handler(CommandHandler("silent", cmd_silent))
    app.add_handler(CommandHandler("deleted_account", cmd_deleted_account))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.LOCATION, handle_location))
    app.add_handler(MessageHandler(filters.PHOTO | filters.AUDIO | filters.VOICE | filters.VIDEO, handle_media))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    print("🤖 NEXORA is running...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
