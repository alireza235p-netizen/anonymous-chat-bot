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
relay_notified = set()  # برای جلوگیری از اسپم «فرستاده شد»

PROFILE_PLACEHOLDER = "https://placehold.co/600x600/png?text=NEXORA"
INSULTS = {"اسکل", "احمق", "کودن", "idiot", "stupid", "dumb", "moron"}
COIN_PACKAGES = [(320, 240000), (540, 380000), (1500, 560000), (2800, 800000), (6800, 1500000)]

ALLOWED_FIELDS = {
    "first_name", "gender", "province", "city", "age", "bio", "interests",
    "photo_file_id", "coins", "likes_enabled", "silent", "request_filter",
    "same_age", "gps_lat", "gps_lon", "gps_text", "last_seen", "deleted",
    "language", "updated_at"
}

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

def is_deleted(uid):
    row = get_user(uid)
    return bool(row and int(row["deleted"] or 0) == 1)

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
    if field not in ALLOWED_FIELDS:
        log.warning(f"Attempt to set invalid field: {field}")
        return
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
    if is_deleted(user.id):
        await update.effective_message.reply_text("❌ حساب
