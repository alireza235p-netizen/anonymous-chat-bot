import os
import re
import random
import logging
import asyncio
import tempfile
import sqlite3
import string
from collections import defaultdict, deque
from datetime import datetime, timezone, timedelta

import requests
from telegram import (
    Update,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
)
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    CallbackQueryHandler,
    ContextTypes,
    filters,
)
from groq import Groq

# =========================================================
# CONFIG
# =========================================================
BOT_TOKEN = os.getenv("BOT_TOKEN")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")
AUDD_API_TOKEN = os.getenv("AUDD_API_TOKEN") or os.getenv("AUDD_API_KEY")
HF_TOKEN = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or os.getenv("HF_API_TOKEN")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)
BOT_USERNAME = os.getenv("BOT_USERNAME", "").lstrip("@")
DB_PATH = os.getenv("DB_PATH", "nexora.db")

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing")

client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

logging.basicConfig(format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO)
log = logging.getLogger("NEXORA")

# =========================================================
# DB
# =========================================================
db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def current_week_key() -> str:
    w = datetime.now(timezone.utc).isocalendar()
    return f"{w.year}-W{w.week}"

def _columns(table: str):
    return {r["name"] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}

def _ensure_column(table: str, column: str, ddl: str):
    if column not in _columns(table):
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        db.commit()

def init_db():
    db.execute("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            first_name TEXT,
            language TEXT,
            language_set INTEGER DEFAULT 0,
            xp INTEGER DEFAULT 0,
            level INTEGER DEFAULT 1,
            weekly_points INTEGER DEFAULT 0,
            weekly_key TEXT,
            dice_score INTEGER DEFAULT 0,
            dice_rolls INTEGER DEFAULT 0,
            sixes INTEGER DEFAULT 0,
            streak INTEGER DEFAULT 0,
            age INTEGER,
            gender TEXT,
            province TEXT,
            city TEXT,
            bio TEXT,
            interests TEXT,
            likes INTEGER DEFAULT 0,
            likes_enabled INTEGER DEFAULT 1,
            silent_mode INTEGER DEFAULT 0,
            allow_chats INTEGER DEFAULT 1,
            alarm_mode INTEGER DEFAULT 0,
            coin_balance INTEGER DEFAULT 0,
            same_age_only INTEGER DEFAULT 0,
            gender_pref TEXT DEFAULT 'any',
            location_text TEXT,
            photo_file_id TEXT,
            anon_user_id TEXT,
            online_status TEXT DEFAULT 'offline',
            last_seen TEXT,
            deleted INTEGER DEFAULT 0,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER,
            username TEXT,
            message TEXT,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS anon_queue (
            user_id INTEGER PRIMARY KEY,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS anon_pairs (
            user_id INTEGER PRIMARY KEY,
            partner_id INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS contacts (
            user_id INTEGER,
            contact_id INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, contact_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS blocks (
            user_id INTEGER,
            blocked_id INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(user_id, blocked_id)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS likes_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_user_id INTEGER,
            to_user_id INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS anon_message_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender_id INTEGER,
            receiver_id INTEGER,
            sender_chat_message_id INTEGER,
            receiver_chat_message_id INTEGER,
            created_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.commit()

    # migrations
    for col, ddl in [
        ("language", "TEXT"),
        ("language_set", "INTEGER DEFAULT 0"),
        ("weekly_points", "INTEGER DEFAULT 0"),
        ("weekly_key", "TEXT"),
        ("dice_score", "INTEGER DEFAULT 0"),
        ("dice_rolls", "INTEGER DEFAULT 0"),
        ("sixes", "INTEGER DEFAULT 0"),
        ("streak", "INTEGER DEFAULT 0"),
        ("age", "INTEGER"),
        ("gender", "TEXT"),
        ("province", "TEXT"),
        ("city", "TEXT"),
        ("bio", "TEXT"),
        ("interests", "TEXT"),
        ("likes", "INTEGER DEFAULT 0"),
        ("likes_enabled", "INTEGER DEFAULT 1"),
        ("silent_mode", "INTEGER DEFAULT 0"),
        ("allow_chats", "INTEGER DEFAULT 1"),
        ("alarm_mode", "INTEGER DEFAULT 0"),
        ("coin_balance", "INTEGER DEFAULT 0"),
        ("same_age_only", "INTEGER DEFAULT 0"),
        ("gender_pref", "TEXT DEFAULT 'any'"),
        ("location_text", "TEXT"),
        ("photo_file_id", "TEXT"),
        ("anon_user_id", "TEXT"),
        ("online_status", "TEXT DEFAULT 'offline'"),
        ("last_seen", "TEXT"),
        ("deleted", "INTEGER DEFAULT 0"),
        ("updated_at", "TEXT"),
    ]:
        _ensure_column("users", col, ddl)

def get_user(user_id: int):
    return db.execute("SELECT * FROM users WHERE user_id=?", (user_id,)).fetchone()

def get_language(user_id: int):
    row = get_user(user_id)
    return row["language"] if row and row["language"] else "English"

def set_language(user_id: int, language: str):
    db.execute(
        "UPDATE users SET language=?, language_set=1, updated_at=? WHERE user_id=?",
        (language, now_iso(), user_id),
    )
    db.commit()
    selected_language[user_id] = language

def set_field(user_id: int, field: str, value):
    db.execute(f"UPDATE users SET {field}=?, updated_at=? WHERE user_id=?", (value, now_iso(), user_id))
    db.commit()

def ensure_weekly_key(user_id: int):
    row = get_user(user_id)
    if row and row["weekly_key"] != current_week_key():
        db.execute("UPDATE users SET weekly_points=0, weekly_key=?, updated_at=? WHERE user_id=?",
                   (current_week_key(), now_iso(), user_id))
        db.commit()

def _make_anon_id(user_id: int) -> str:
    seed = user_id ^ int(datetime.now(timezone.utc).timestamp())
    rnd = random.Random(seed)
    return "/user_" + "".join(rnd.choice(string.ascii_letters + string.digits) for _ in range(7))

def ensure_current_user(user_id: int, username: str, first_name: str):
    row = get_user(user_id)
    if not row:
        db.execute(
            """INSERT INTO users(user_id, username, first_name, language, language_set, weekly_key, anon_user_id, online_status, last_seen, created_at, updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (user_id, username, first_name, None, 0, current_week_key(), _make_anon_id(user_id), "online", now_iso(), now_iso(), now_iso()),
        )
    else:
        if not row["anon_user_id"]:
            db.execute("UPDATE users SET anon_user_id=?, updated_at=? WHERE user_id=?", (_make_anon_id(user_id), now_iso(), user_id))
        db.execute(
            "UPDATE users SET username=?, first_name=?, online_status='online', last_seen=?, updated_at=? WHERE user_id=?",
            (username, first_name, now_iso(), now_iso(), user_id),
        )
    db.commit()
    ensure_weekly_key(user_id)

def touch_offline(user_id: int):
    db.execute("UPDATE users SET online_status='offline', last_seen=?, updated_at=? WHERE user_id=?", (now_iso(), now_iso(), user_id))
    db.commit()

def add_xp(user_id: int, amount: int):
    row = get_user(user_id)
    if not row:
        return
    xp = (row["xp"] or 0) + amount
    level = max(1, xp // 100 + 1)
    weekly_points = (row["weekly_points"] or 0) + amount
    db.execute("UPDATE users SET xp=?, level=?, weekly_points=?, updated_at=? WHERE user_id=?",
               (xp, level, weekly_points, now_iso(), user_id))
    db.commit()

def add_like(to_user_id: int, from_user_id: int | None = None):
    row = get_user(to_user_id)
    if not row:
        return
    likes = (row["likes"] or 0) + 1
    db.execute("UPDATE users SET likes=?, updated_at=? WHERE user_id=?", (likes, now_iso(), to_user_id))
    if from_user_id:
        db.execute("INSERT INTO likes_log(from_user_id, to_user_id, created_at) VALUES(?,?,?)", (from_user_id, to_user_id, now_iso()))
    db.commit()

def add_dice_score(user_id: int, score_delta: int, xp_delta: int, six_hit=False):
    row = get_user(user_id)
    if not row:
        return
    db.execute(
        """UPDATE users
           SET dice_score=?, dice_rolls=dice_rolls+1, sixes=sixes+?, streak=?, weekly_points=weekly_points+?, updated_at=?, weekly_key=?
           WHERE user_id=?""",
        (
            (row["dice_score"] or 0) + score_delta,
            1 if six_hit else 0,
            (row["streak"] or 0) + 1 if six_hit else 0,
            xp_delta,
            now_iso(),
            current_week_key(),
            user_id,
        ),
    )
    db.commit()
    add_xp(user_id, xp_delta)

# =========================================================
# GLOBAL STATE
# =========================================================
memory = defaultdict(lambda: deque(maxlen=20))
ai_mode = set()
private_mode = set()
waiting_movie = set()
waiting_music = set()
waiting_photo_enhance = set()
profile_edit_state = {}
selected_language = {}

anon_queue = deque()
anon_partner = {}
anon_searching = set()
anon_pending_inbox = {}   # context.user_data handles actual inbox target, here for state helpers
anon_recent_break = {}

# =========================================================
# LANGUAGE / TEXT
# =========================================================
LANGUAGES = {
    "🇬🇧 English": "English",
    "🇮🇷 فارسی": "Persian",
    "🇸🇦 العربية": "Arabic",
    "🇪🇸 Español": "Spanish",
    "🇫🇷 Français": "French",
    "🇩🇪 Deutsch": "German",
    "🇷🇺 Русский": "Russian",
    "🇹🇷 Türkçe": "Turkish",
    "🇮🇳 हिन्दी": "Hindi",
    "🇨🇳 中文": "Chinese",
}

TEXTS = {
    "English": {
        "ai": "🔴 AI Chat",
        "tools": "🟠 Smart Tools",
        "music": "🟡 Music Finder",
        "movie": "🟢 Movie & Series Finder",
        "photo": "🔵 Photo Tools",
        "profile": "🟣 Profile",
        "game": "🟤 Dice Rush",
        "league": "⚪ Weekly League",
        "private": "⚫ Private Chat",
        "anon": "🕵️ Anonymous Chat",
        "language": "🟥 Change Language",
        "settings": "🟪 Settings",
        "about": "🟦 About",
        "restart": "🔴 Restart",
        "help": "❔ Help",
        "coins": "🪙 Buy Coins",
    },
    "Persian": {
        "ai": "🔴 گفت‌وگوی هوشمند",
        "tools": "🟠 ابزارهای هوشمند",
        "music": "🟡 پیدا کردن آهنگ",
        "movie": "🟢 پیدا کردن فیلم و سریال",
        "photo": "🔵 ابزار عکس",
        "profile": "🟣 پروفایل",
        "game": "🟤 دایس راش",
        "league": "⚪ لیگ هفتگی",
        "private": "⚫ چت خصوصی",
        "anon": "🕵️ چت ناشناس",
        "language": "🟥 تغییر زبان",
        "settings": "🟪 تنظیمات",
        "about": "🟦 درباره",
        "restart": "🔴 شروع دوباره",
        "help": "❔ راهنما",
        "coins": "🪙 خرید سکه",
    },
    "Arabic": {}, "Spanish": {}, "French": {}, "German": {}, "Russian": {}, "Turkish": {}, "Hindi": {}, "Chinese": {}
}

def t(user_id, key):
    lang = get_language(user_id)
    return TEXTS.get(lang, TEXTS["English"]).get(key, key)

# =========================================================
# HELPERS
# =========================================================
def is_online(row):
    if not row or not row["last_seen"]:
        return False
    try:
        last = datetime.fromisoformat(row["last_seen"])
        return datetime.now(timezone.utc) - last <= timedelta(minutes=10)
    except Exception:
        return row["online_status"] == "online"

def main_text(user_id):
    if get_language(user_id) == "Persian":
        return (
            "✨ سلام رفیق! 🤖🔥\n\n"
            "به NEXORA خوش اومدی.\n"
            "همه‌چیز از همین‌جا کنترل می‌شه.\n\n"
            "🤖 AI Chat\n🎬 Movie & Series\n🎵 Music\n🖼️ Photo Tools\n👤 Profile\n🎲 Dice Rush\n🏆 Weekly League\n🔒 Private Chat\n🕵️ Anonymous Chat"
        )
    return (
        "✨ Welcome to NEXORA! 🤖🔥\n\n"
        "Everything is controlled from here.\n\n"
        "🤖 AI Chat\n🎬 Movie & Series\n🎵 Music\n🖼️ Photo Tools\n👤 Profile\n🎲 Dice Rush\n🏆 Weekly League\n🔒 Private Chat\n🕵️ Anonymous Chat"
    )

def profile_caption(row, user):
    status = "👀 آنلایـــن" if is_online(row) else "🕗 قبلاً آنلاین بود"
    gender = row["gender"] or "ثبت نشده"
    gender_emoji = "👦" if gender == "پسر" else ("👧" if gender == "دختر" else "🧑")
    return (
        f"👤 پروفایل کاربر\n\n"
        f"• نام: {user.first_name}\n"
        f"• جنسیت: {gender_emoji} {gender}\n"
        f"• استان: {row['province'] or 'ثبت نشده'}\n"
        f"• شهر: {row['city'] or 'ثبت نشده'}\n"
        f"• سن: {row['age'] or 'ثبت نشده'}\n\n"
        f"• بیو: {row['bio'] or 'ثبت نشده'}\n"
        f"• علایق: {row['interests'] or 'ثبت نشده'}\n"
        f"• تعداد لایک ها: {row['likes'] or 0}\n\n"
        f"{status}\n\n"
        f"🆔 آیدی : {row['anon_user_id'] or '/user_unknown'}\n\n"
        f"⭐ XP: {row['xp'] or 0}\n"
        f"🏅 Level: {row['level'] or 1}\n"
        f"🏆 Weekly: {row['weekly_points'] or 0}\n"
        f"🎲 Score: {row['dice_score'] or 0}\n"
        f"🎯 Rolls: {row['dice_rolls'] or 0}\n"
        f"🔥 Sixes: {row['sixes'] or 0}\n"
        f"🔥 Streak: {row['streak'] or 0}\n"
        f"🪙 Coins: {row['coin_balance'] or 0}\n"
        f"🖼️ عکس: {'دارد' if row['photo_file_id'] else 'ندارد'}"
    )

def clean_html(text):
    return re.sub(r"<[^>]+>", "", text or "").strip()

def has_insult(text):
    insults = {"اسکل","پلشت","ازگل","مفبر","لاشی","کصخل","احمق","کودن","بی شعور","بی‌شعور","idiot","stupid","dumb","moron"}
    low = text.lower()
    return any(w in low for w in insults)

def _anonymous_link(user_row):
    if not BOT_USERNAME:
        return f"t.me/<botusername>?start=sc-{user_row['anon_user_id'].replace('/user_','')}"
    return f"https://t.me/{BOT_USERNAME}?start=sc-{user_row['anon_user_id'].replace('/user_','')}"

# =========================================================
# KEYBOARDS
# =========================================================
def language_inline_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🇬🇧 English", callback_data="lang:English"), InlineKeyboardButton("🇮🇷 فارسی", callback_data="lang:Persian")],
        [InlineKeyboardButton("🇸🇦 العربية", callback_data="lang:Arabic"), InlineKeyboardButton("🇪🇸 Español", callback_data="lang:Spanish")],
        [InlineKeyboardButton("🇫🇷 Français", callback_data="lang:French"), InlineKeyboardButton("🇩🇪 Deutsch", callback_data="lang:German")],
        [InlineKeyboardButton("🇷🇺 Русский", callback_data="lang:Russian"), InlineKeyboardButton("🇹🇷 Türkçe", callback_data="lang:Turkish")],
        [InlineKeyboardButton("🇮🇳 हिन्दी", callback_data="lang:Hindi"), InlineKeyboardButton("🇨🇳 中文", callback_data="lang:Chinese")],
    ])

def main_inline_keyboard(user_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(t(user_id, "ai"), callback_data="menu:ai"), InlineKeyboardButton(t(user_id, "tools"), callback_data="menu:tools")],
        [InlineKeyboardButton(t(user_id, "music"), callback_data="menu:music"), InlineKeyboardButton(t(user_id, "movie"), callback_data="menu:movie")],
        [InlineKeyboardButton(t(user_id, "photo"), callback_data="menu:photo"), InlineKeyboardButton(t(user_id, "profile"), callback_data="menu:profile")],
        [InlineKeyboardButton(t(user_id, "game"), callback_data="menu:dice"), InlineKeyboardButton(t(user_id, "league"), callback_data="menu:league")],
        [InlineKeyboardButton(t(user_id, "private"), callback_data="menu:private"), InlineKeyboardButton(t(user_id, "anon"), callback_data="menu:anon")],
        [InlineKeyboardButton("🪙 خرید سکه", callback_data="menu:coins"), InlineKeyboardButton("❔ راهنما", callback_data="menu:help")],
        [InlineKeyboardButton(t(user_id, "language"), callback_data="menu:language"), InlineKeyboardButton(t(user_id, "settings"), callback_data="menu:settings")],
        [InlineKeyboardButton(t(user_id, "about"), callback_data="menu:about"), InlineKeyboardButton(t(user_id, "restart"), callback_data="menu:restart")],
    ])

def profile_card_keyboard(row=None):
    if row:
        like_text = "💟 لایک فعال" if (row["likes_enabled"] or 1) else "🤍 لایک غیرفعال"
        chat_text = "💬 درخواست چت: فعال" if (row["allow_chats"] or 1) else "💬 درخواست چت: غیرفعال"
    else:
        like_text = "💟 لایک"
        chat_text = "💬 درخواست چت"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ ویرایش اطلاعات", callback_data="profile:edit")],
        [InlineKeyboardButton("📍 موقعیت GPS", callback_data="profile:geo"), InlineKeyboardButton(like_text, callback_data="profile:likes_toggle")],
        [InlineKeyboardButton("👀 مشاهده لایک ها", callback_data="profile:view_likes"), InlineKeyboardButton("🚫 بلاک شده ها", callback_data="profile:blocked")],
        [InlineKeyboardButton("👥 لیست مخاطبین", callback_data="profile:contacts"), InlineKeyboardButton("🛠 تنظیمات پیشرفته", callback_data="profile:advanced")],
        [InlineKeyboardButton("🔗 لینک ناشناس من", callback_data="profile:link"), InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
        [InlineKeyboardButton(chat_text, callback_data="profile:request_filter"), InlineKeyboardButton("🗑 حذف اکانت", callback_data="profile:delete")],
    ])

def profile_edit_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎂 سن", callback_data="profile:age"), InlineKeyboardButton("🧩 جنسیت", callback_data="profile:gender")],
        [InlineKeyboardButton("🏙 استان", callback_data="profile:province"), InlineKeyboardButton("🏡 شهر", callback_data="profile:city")],
        [InlineKeyboardButton("📝 بیو", callback_data="profile:bio"), InlineKeyboardButton("❤️ علایق", callback_data="profile:interests")],
        [InlineKeyboardButton("🖼️ تغییر عکس", callback_data="profile:photo"), InlineKeyboardButton("⬅️ برگشت", callback_data="menu:profile")],
    ])

def advanced_keyboard(row):
    silent = "🔕 سایلنت: روشن" if (row["silent_mode"] or 0) else "🔔 سایلنت: خاموش"
    req = "📨 درخواست چت: روشن" if (row["allow_chats"] or 1) else "📨 درخواست چت: خاموش"
    alarm = "⏰ آلارم: روشن" if (row["alarm_mode"] or 0) else "⏰ آلارم: خاموش"
    gender_pref = row["gender_pref"] or "any"
    age = "🎯 همسن: روشن" if (row["same_age_only"] or 0) else "🎯 همسن: خاموش"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(silent, callback_data="adv:silent"), InlineKeyboardButton(req, callback_data="adv:request_filter")],
        [InlineKeyboardButton(alarm, callback_data="adv:alarm"), InlineKeyboardButton(age, callback_data="adv:age_filter")],
        [InlineKeyboardButton("🗑 حذف اکانت بات", callback_data="adv:delete"), InlineKeyboardButton("⬅️ برگشت", callback_data="menu:profile")],
    ])

def coin_shop_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🟢 320 سکه | 240,000 تومان", callback_data="coin:320")],
        [InlineKeyboardButton("🟢 540 سکه | 380,000 تومان", callback_data="coin:540")],
        [InlineKeyboardButton("🟢 1500 سکه | 560,000 تومان", callback_data="coin:1500")],
        [InlineKeyboardButton("🟢 2800 سکه | 800,000 تومان", callback_data="coin:2800")],
        [InlineKeyboardButton("👑 VIP 6800 سکه | 1,500,000 تومان", callback_data="coin:6800")],
        [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")],
    ])

def help_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("💬 چت ناشناس", callback_data="menu:anon"), InlineKeyboardButton("🪙 خرید سکه", callback_data="menu:coins")],
        [InlineKeyboardButton("🔎 جستجو کاربران", callback_data="help:search"), InlineKeyboardButton("👤 پروفایل", callback_data="menu:profile")],
        [InlineKeyboardButton("📍 افراد نزدیک", callback_data="help:gps"), InlineKeyboardButton("🧾 راهنما", callback_data="help:main")],
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
    ])

def anon_keyboard(active=False, searching=False, partner_row=None):
    top1 = InlineKeyboardButton("👤 مشاهده پروفایل کاربر", callback_data="anon:profile")
    top2 = InlineKeyboardButton("💬 چت خصوصی", callback_data="anon:private")
    mid1 = InlineKeyboardButton("🗑 حذف پیام ها", callback_data="anon:delete_msgs")
    mid2 = InlineKeyboardButton("❌ پایان چت", callback_data="anon:stop")
    low1 = InlineKeyboardButton("🚨 گزارش کاربر", callback_data="anon:report")
    low2 = InlineKeyboardButton("🚫 بلاک", callback_data="anon:block")
    low3 = InlineKeyboardButton("➕ افزودن به مخاطبین", callback_data="anon:contact")
    low4 = InlineKeyboardButton("⏭️ نفر بعدی", callback_data="anon:next")
    if searching:
        return InlineKeyboardMarkup([
            [InlineKeyboardButton("🟢 وصل به یه ناشناس", callback_data="anon:search")],
            [InlineKeyboardButton("👦 جستجوی پسر", callback_data="anon:search_boy"), InlineKeyboardButton("👧 جستجوی دختر", callback_data="anon:search_girl")],
            [InlineKeyboardButton("🎲 جستجوی شانسی", callback_data="anon:search_random"), InlineKeyboardButton("🎯 همسن: روشن/خاموش", callback_data="anon:age_toggle")],
            [low1, low2], [low3, low4],
            [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
        ])
    return InlineKeyboardMarkup([
        [top1, top2],
        [mid1, mid2],
        [low1, low2],
        [low3, low4],
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
    ])

def submenu_back_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")]])

def ai_exit_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main"), InlineKeyboardButton("🛑 خروج از AI", callback_data="menu:ai")]
    ])

def photo_tools_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✨ افزایش کیفیت عکس", callback_data="photo:enhance"), InlineKeyboardButton("👤 عکس پروفایل", callback_data="photo:profile")],
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]
    ])

# =========================================================
# AI PROMPT
# =========================================================
def ai_system_prompt(user_id):
    lang = get_language(user_id)
    return f"""
You are NEXORA, a smart Telegram AI assistant.

The user's language is:
{lang}

Always answer naturally in the user's language.

Personality:
- Fluent
- Fast
- Confident
- Funny
- Slightly cheeky
- Informal
- Clever
- Uses emojis naturally

If the user insults you, give a short playful comeback, then continue helping.

Do not over-explain simple questions.

Help with:
Programming
Education
Science
Technology
Writing
Translation
Movies
Series
Music
Creative ideas
Everyday questions
"""

# =========================================================
# MAIN UI
# =========================================================
async def show_main_menu(update, context):
    user_id = update.effective_user.id
    text = main_text(user_id)
    if update.callback_query:
        q = update.callback_query
        try:
            await q.edit_message_text(text, reply_markup=main_inline_keyboard(user_id))
        except Exception:
            try:
                await q.message.delete()
            except Exception:
                pass
            await context.bot.send_message(chat_id=q.message.chat.id, text=text, reply_markup=main_inline_keyboard(user_id))
    else:
        await update.message.reply_text(text, reply_markup=main_inline_keyboard(user_id))

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    ensure_current_user(user.id, user.username or "", user.first_name or "")
    row = get_user(user.id)

    # deep-link inbox: /start sc-XXXXXXX
    if context.args and len(context.args) >= 1 and context.args[0].startswith("sc-"):
        await handle_inbox_link(update, context, context.args[0])
        return

    if not row["language_set"] or not row["language"]:
        msg = await update.message.reply_text("✨ Welcome to NEXORA! 🤖🔥\n\n🌍 Please choose your language:", reply_markup=language_inline_keyboard())
        return
    await show_main_menu(update, context)

async def welcome(update, context=None):
    await show_main_menu(update, context)

# =========================================================
# PROFILE
# =========================================================
def is_online(row):
    if not row or not row["last_seen"]:
        return False
    try:
        last = datetime.fromisoformat(row["last_seen"])
        return datetime.now(timezone.utc) - last <= timedelta(minutes=10)
    except Exception:
        return row["online_status"] == "online"

def build_profile_menu_row(user_id):
    row = get_user(user_id)
    return profile_card_keyboard(row)

async def show_profile_card(update, context):
    user = update.effective_user
    user_id = user.id
    ensure_current_user(user_id, user.username or "", user.first_name or "")
    row = get_user(user_id)
    photo = row["photo_file_id"] or "https://placehold.co/600x600/png?text=NEXORA+Profile"
    caption = profile_caption(row, user)

    if update.callback_query:
        q = update.callback_query
        try:
            await q.message.delete()
        except Exception:
            pass
        await context.bot.send_photo(chat_id=q.message.chat.id, photo=photo, caption=caption, reply_markup=build_profile_menu_row(user_id))
    else:
        await context.bot.send_photo(chat_id=update.effective_chat.id, photo=photo, caption=caption, reply_markup=build_profile_menu_row(user_id))

async def send_profile_edit_menu(update, context):
    q = update.callback_query
    await q.edit_message_caption(
        caption="✏️ ویرایش اطلاعات\n\nیکی از این موارد را انتخاب کن:",
        reply_markup=profile_edit_keyboard(),
    )

async def handle_profile_callback(update, context):
    q = update.callback_query
    user_id = q.from_user.id
    data = q.data
    await q.answer()

    if data == "profile:edit":
        await send_profile_edit_menu(update, context); return
    if data == "profile:likes_toggle":
        row = get_user(user_id)
        val = 0 if (row["likes_enabled"] or 1) else 1
        set_field(user_id, "likes_enabled", val)
        await show_profile_card(update, context); return
    if data == "profile:view_likes":
        cnt = get_user(user_id)["likes"] or 0
        await q.edit_message_text(f"👀 تعداد لایک‌های تو: {cnt}", reply_markup=build_profile_menu_row(user_id)); return
    if data == "profile:blocked":
        rows = db.execute("SELECT blocked_id FROM blocks WHERE user_id=?", (user_id,)).fetchall()
        txt = "🚫 بلاک شده ها\n\n" + ("\n".join(f"• {r['blocked_id']}" for r in rows) if rows else "موردی نداری.")
        await q.edit_message_text(txt, reply_markup=build_profile_menu_row(user_id)); return
    if data == "profile:contacts":
        rows = db.execute("SELECT contact_id FROM contacts WHERE user_id=?", (user_id,)).fetchall()
        txt = "👥 لیست مخاطبین\n\n" + ("\n".join(f"• {r['contact_id']}" for r in rows) if rows else "هنوز مخاطبی نداری.")
        await q.edit_message_text(txt, reply_markup=build_profile_menu_row(user_id)); return
    if data == "profile:advanced":
        await q.edit_message_caption(caption="🛠 تنظیمات پیشرفته", reply_markup=advanced_keyboard(get_user(user_id))); return
    if data == "profile:geo":
        profile_edit_state[user_id] = "geo"
        await q.edit_message_caption(caption="📍 برای ذخیره موقعیت، لوکیشن تلگرام را بفرست.", reply_markup=profile_edit_keyboard()); return
    if data == "profile:photo":
        profile_edit_state[user_id] = "photo"
        await q.edit_message_caption(caption="🖼️ عکس جدید پروفایل رو بفرست.", reply_markup=profile_edit_keyboard()); return
    if data in ("profile:age","profile:gender","profile:province","profile:city","profile:bio","profile:interests"):
        profile_edit_state[user_id] = data.split(":",1)[1]
        prompts = {"age":"🎂 سن جدیدت رو بفرست.","gender":"🧩 جنسیت را بفرست: پسر یا دختر","province":"🏙 استان را بفرست.","city":"🏡 شهر را بفرست.","bio":"📝 بیوی جدیدت رو بفرست.","interests":"❤️ علایقت رو بفرست."}
        await q.edit_message_caption(caption=prompts[profile_edit_state[user_id]], reply_markup=profile_edit_keyboard()); return
    if data == "profile:request_filter":
        row = get_user(user_id)
        val = 0 if (row["allow_chats"] or 1) else 1
        set_field(user_id, "allow_chats", val)
        await show_profile_card(update, context); return
    if data == "profile:delete":
        set_field(user_id, "deleted", 1)
        await q.edit_message_caption(caption="🗑 حساب کاربری حذف/غیرفعال شد.", reply_markup=build_profile_menu_row(user_id)); return
    if data == "profile:link":
        row = get_user(user_id)
        await q.edit_message_text(
            "سلام . هستم ✋\n\n"
            "لینک زیر رو لمس کن و هر حرفی که تو دلت هست یا هر انتقادی که نسبت به من داری رو با خیال راحت بنویس و بفرست. بدون اینکه از اسمت باخبر بشم پیامت به من می‌رسه. خودتم می‌تونی امتحان کنی و از بقیه بخوای راحت و ناشناس بهت پیام بفرستن، حرفای خیلی جالبی می‌شنوی! 😉\n\n"
            "👇👇\n"
            f"{_anonymous_link(row)}\n\n"
            "☝️ پیام بالا رو به دوستات و گروه‌هایی که می‌شناسی فـوروارد کن یا لـینک داخلش رو تو شبکه‌های اجتماعی بذار و توئیت کن، تا بقیه بتونن بهت پیام ناشناس بفرستن. پیام‌ها از طریق همین برنامه بهت می‌رسه.\n\n"
            "اینستاگرام داری و میخوای دنبال کننده های اینستاگرامت برات پیام ناشناس بفرستن؟\n"
            "پس روی دستور 👈🏻 /Instagram کلیک کن!",
            reply_markup=build_profile_menu_row(user_id),
        )
        return

async def handle_profile_edit_text(update, context):
    user_id = update.effective_user.id
    mode = profile_edit_state.get(user_id)
    if not mode:
        return False
    text = update.message.text.strip()

    if mode == "age":
        if not text.isdigit():
            await update.message.reply_text("فقط عدد بفرست."); return True
        set_field(user_id, "age", int(text))
    elif mode == "gender":
        if "دختر" in text:
            set_field(user_id, "gender", "دختر")
        elif "پسر" in text:
            set_field(user_id, "gender", "پسر")
        else:
            await update.message.reply_text("فقط یکی از این دو: پسر / دختر"); return True
    elif mode == "province":
        set_field(user_id, "province", text)
    elif mode == "city":
        set_field(user_id, "city", text)
    elif mode == "bio":
        set_field(user_id, "bio", text)
    elif mode == "interests":
        set_field(user_id, "interests", text)
    else:
        return False

    profile_edit_state.pop(user_id, None)
    await update.message.reply_text("✅ ذخیره شد.")
    await show_profile_card(update, context)
    return True

async def handle_profile_photo(update, context):
    user_id = update.effective_user.id
    if profile_edit_state.get(user_id) != "photo" or not update.message.photo:
        return False
    file_id = update.message.photo[-1].file_id
    set_field(user_id, "photo_file_id", file_id)
    profile_edit_state.pop(user_id, None)
    await update.message.reply_text("🖼️ عکس پروفایل ذخیره شد.")
    await show_profile_card(update, context)
    return True

async def handle_location(update, context):
    user_id = update.effective_user.id
    if profile_edit_state.get(user_id) != "geo" or not update.message.location:
        return False
    loc = update.message.location
    set_field(user_id, "location_text", f"{loc.latitude:.5f},{loc.longitude:.5f}")
    profile_edit_state.pop(user_id, None)
    await update.message.reply_text("📍 موقعیت ذخیره شد.")
    await show_profile_card(update, context)
    return True

# =========================================================
# AI / MEDIA
# =========================================================
def ai_prompt(user_id):
    lang = get_language(user_id)
    return f"""You are NEXORA, a smart Telegram AI assistant.
User language: {lang}
Always answer naturally in the user's language.
Be fluent, fast, confident, funny, slightly cheeky, informal, clever, and helpful.
If the user insults you, give a short playful comeback and continue helping.
Do not over-explain simple questions.
"""

async def start_ai(update, context):
    user_id = update.effective_user.id
    if user_id in ai_mode:
        ai_mode.discard(user_id)
        if update.callback_query:
            await update.callback_query.edit_message_text(main_text(user_id), reply_markup=main_inline_keyboard(user_id))
        else:
            await update.message.reply_text(main_text(user_id), reply_markup=main_inline_keyboard(user_id))
        return
    ai_mode.add(user_id)
    if update.callback_query:
        await update.callback_query.edit_message_text("🤖 AI MODE ACTIVATED!\n\nهرچی می‌خوای بپرس 😎", reply_markup=ai_exit_keyboard())
    else:
        await update.message.reply_text("🤖 AI MODE ACTIVATED!\n\nهرچی می‌خوای بپرس 😎", reply_markup=ai_exit_keyboard())

async def ask_ai(update, context):
    user_id = update.effective_user.id
    text = update.message.text
    if not client:
        await update.message.reply_text("❌ GROQ_API_KEY تنظیم نشده.")
        return
    memory[user_id].append({"role":"user","content":text})
    messages = [{"role":"system","content":ai_prompt(user_id)}] + list(memory[user_id])
    try:
        await update.message.chat.send_action(ChatAction.TYPING)
        res = await asyncio.to_thread(
            client.chat.completions.create,
            model="llama-3.1-8b-instant",
            messages=messages,
            temperature=0.85,
            max_tokens=1400,
        )
        ans = res.choices[0].message.content or "🤖 مغزم رفت مرخصی 😂"
        memory[user_id].append({"role":"assistant","content":ans})
        await update.message.reply_text(ans, reply_markup=ai_exit_keyboard())
    except Exception:
        log.exception("AI ERROR")
        await update.message.reply_text("❌ سرویس AI فعلاً مشکل داره.")

async def music(update, context):
    user_id = update.effective_user.id
    waiting_music.add(user_id)
    txt = "🎵 اسم آهنگ یا خواننده رو بفرست.\n\nیا فایل صوتی / ویس / ویدئو بفرست تا با AUDD بررسیش کنم."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=submenu_back_keyboard())

async def search_music_text(update, context):
    user_id = update.effective_user.id
    q = update.message.text.strip()
    waiting_music.discard(user_id)
    await update.message.reply_text(f"🎵 Music Search\n\n🔎 {q}\n\nبرای تشخیص از روی فایل صوتی، فایل رو همین‌جا بفرست.", reply_markup=main_inline_keyboard(user_id))

async def recognize_music(update, context):
    if not AUDD_API_TOKEN:
        await update.message.reply_text("❌ AUDD API تنظیم نشده.")
        return
    msg = update.message
    file_id = msg.audio.file_id if msg.audio else (msg.voice.file_id if msg.voice else (msg.video.file_id if msg.video else None))
    if not file_id:
        return
    temp_path = None
    try:
        tg_file = await context.bot.get_file(file_id)
        with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as temp:
            temp_path = temp.name
        await tg_file.download_to_drive(temp_path)
        with open(temp_path, "rb") as f:
            r = requests.post("https://api.audd.io/", data={"api_token": AUDD_API_TOKEN, "return": "apple_music,spotify"}, files={"file": f}, timeout=60)
        data = r.json()
        result = data.get("result")
        if not result:
            await msg.reply_text("❌ نتونستم آهنگ رو تشخیص بدم 😕")
            return
        text = (
            f"🎵 آهنگ پیدا شد!\n\n"
            f"🎼 Title:\n{result.get('title','Unknown')}\n\n"
            f"👤 Artist:\n{result.get('artist','Unknown')}\n\n"
            f"💿 Album:\n{result.get('album','Unknown')}\n\n"
            f"📅 Release:\n{result.get('release_date','Unknown')}"
        )
        await msg.reply_text(text, reply_markup=main_inline_keyboard(msg.chat.id))
    except Exception:
        log.exception("AUDD ERROR")
        await msg.reply_text("❌ خطا هنگام تشخیص آهنگ.")
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)

async def movie(update, context):
    user_id = update.effective_user.id
    waiting_movie.add(user_id)
    txt = "🎬 اسم فیلم یا سریال رو بفرست.\n\nفارسی یا انگلیسی فرقی نداره."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=submenu_back_keyboard())

async def search_movie(update, context):
    user_id = update.effective_user.id
    q = update.message.text.strip()
    waiting_movie.discard(user_id)
    try:
        search_query = q
        if client:
            try:
                tr = await asyncio.to_thread(
                    client.chat.completions.create,
                    model="llama-3.1-8b-instant",
                    messages=[{"role":"system","content":"Convert this movie/series title to the most likely English title. Return ONLY the title."},{"role":"user","content":q}],
                    temperature=0,
                    max_tokens=40,
                )
                translated = (tr.choices[0].message.content or "").strip()
                if translated:
                    search_query = translated
            except Exception:
                pass
        r = requests.get("https://api.tvmaze.com/search/shows", params={"q": search_query}, timeout=10)
        results = r.json()
        if not results:
            r = requests.get("https://api.tvmaze.com/search/shows", params={"q": q}, timeout=10)
            results = r.json()
        if not results:
            await update.message.reply_text("❌ چیزی پیدا نشد.", reply_markup=main_inline_keyboard(user_id)); return
        show = results[0]["show"]
        name = show.get("name","Unknown")
        rating = (show.get("rating") or {}).get("average") or "N/A"
        genres = ", ".join(show.get("genres") or []) or "N/A"
        language = show.get("language") or "N/A"
        premiered = show.get("premiered") or "N/A"
        summary = clean_html(show.get("summary") or "No summary.")
        image = (show.get("image") or {}).get("original")
        txt = f"🎬 {name}\n\n⭐ Rating: {rating}\n🌍 Language: {language}\n📅 Premiered: {premiered}\n🎭 Genres: {genres}\n\n📝 Summary:\n{summary}"
        if image:
            await update.message.reply_photo(photo=image, caption=txt[:1024], reply_markup=main_inline_keyboard(user_id))
        else:
            await update.message.reply_text(txt, reply_markup=main_inline_keyboard(user_id))
    except Exception:
        log.exception("MOVIE ERROR")
        await update.message.reply_text("❌ خطا در جستجوی فیلم.", reply_markup=main_inline_keyboard(user_id))

async def photo(update, context):
    txt = "🖼️ Photo Tools\n\nیکی از گزینه‌ها را انتخاب کن:"
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=photo_tools_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=photo_tools_keyboard())

async def enhance_photo(update, context):
    if not HF_TOKEN:
        await update.message.reply_text("❌ HF_TOKEN تنظیم نشده.")
        return
    user_id = update.effective_user.id
    waiting_photo_enhance.add(user_id)
    txt = "🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=submenu_back_keyboard())

async def do_enhance_photo(update, context):
    if not HF_TOKEN:
        await update.message.reply_text("❌ HF_TOKEN تنظیم نشده.")
        return
    user_id = update.effective_user.id
    in_path = out_path = None
    try:
        photo_file = update.message.photo[-1]
        tg_file = await context.bot.get_file(photo_file.file_id)
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as temp:
            in_path = temp.name
        await tg_file.download_to_drive(in_path)
        with open(in_path, "rb") as f:
            img = f.read()
        model_url = "https://api-inference.huggingface.co/models/caidas/swin2SR-classical-sr-x2-64"
        r = requests.post(model_url, headers={"Authorization": f"Bearer {HF_TOKEN}"}, data=img, timeout=120)
        if r.status_code != 200:
            await update.message.reply_text("❌ سرویس افزایش کیفیت عکس فعلاً پاسخ نداد.")
            return
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as temp:
            out_path = temp.name
            temp.write(r.content)
        with open(out_path, "rb") as f:
            await update.message.reply_photo(photo=f, caption="✨ کیفیت عکس افزایش پیدا کرد.", reply_markup=main_inline_keyboard(user_id))
    except Exception:
        log.exception("IMAGE ERROR")
        await update.message.reply_text("❌ خطا هنگام افزایش کیفیت عکس.")
    finally:
        if in_path and os.path.exists(in_path):
            os.unlink(in_path)
        if out_path and os.path.exists(out_path):
            os.unlink(out_path)

# =========================================================
# DICE / LEAGUE / SETTINGS / ABOUT
# =========================================================
async def dice_game(update, context):
    txt = "🎲 DICE RUSH\n\nروی دکمه بزن و تاس رو بنداز!\n\n🎯 اگر ۶ بیاد:\n⭐ +10 امتیاز\n🏅 +25 XP\n\nبقیه عددها:\n🏅 +1 XP"
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("🎲 پرتاب تاس", callback_data="roll_dice")],[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]])
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=kb)
    else:
        await update.message.reply_text(txt, reply_markup=kb)

async def roll_dice(update, context):
    q = update.callback_query
    await q.answer()
    user_id = q.from_user.id
    ensure_current_user(user_id, q.from_user.username or "", q.from_user.first_name or "")
    try:
        dice_msg = await q.message.chat.send_dice(emoji="🎲")
        value = dice_msg.dice.value
    except Exception:
        value = random.randint(1, 6)
    if value == 6:
        add_dice_score(user_id, 10, 25, six_hit=True)
        txt = "🎉 شیششششش!\n\n⭐ +10 امتیاز\n🏅 +25 XP\n🔥 Streak +1"
    else:
        add_dice_score(user_id, 0, 1, six_hit=False)
        txt = f"🎲 عدد {value} اومد!\n\n🏅 +1 XP"
    await q.message.reply_text(txt, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎲 دوباره", callback_data="roll_dice")],[InlineKeyboardButton("🏆 لیگ هفتگی", callback_data="menu:league")],[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]]))

async def league(update, context):
    rows = db.execute("SELECT username, first_name, weekly_points, level FROM users WHERE deleted=0 ORDER BY weekly_points DESC, xp DESC LIMIT 10").fetchall()
    if not rows:
        txt = "🏆 هنوز کسی امتیاز نگرفته."
    else:
        medals = ["🥇","🥈","🥉"]
        lines = ["🏆 WEEKLY LEAGUE", ""]
        for i, r in enumerate(rows):
            nm = r["username"] or r["first_name"] or "Player"
            pref = medals[i] if i < 3 else f"{i+1}."
            lines.append(f"{pref} {nm} — {r['weekly_points']} XP")
        lines += ["", "🎁 رتبه‌های اول تا سوم مشخص می‌شن."]
        txt = "\n".join(lines)
    kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]])
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=kb)
    else:
        await update.message.reply_text(txt, reply_markup=kb)

async def private_chat(update, context):
    user_id = update.effective_user.id
    if user_id in private_mode:
        private_mode.discard(user_id)
        msg = "🔓 Private Mode خاموش شد."
    else:
        private_mode.add(user_id)
        memory[user_id].clear()
        msg = "🔒 Private Mode روشن شد.\n\n🧹 حافظه مکالمه پاک شد.\n\n⚠️ این رمزگذاری End-to-End نیست."
    if update.callback_query:
        await update.callback_query.edit_message_text(msg, reply_markup=main_inline_keyboard(user_id))
    else:
        await update.message.reply_text(msg, reply_markup=main_inline_keyboard(user_id))

async def smart_tools(update, context):
    txt = "🧠 SMART TOOLS\n\n📝 خلاصه‌سازی\n🌍 ترجمه\n💻 برنامه‌نویسی\n📚 کمک درسی\n🧮 حل مسئله\n💡 ایده‌پردازی\n✍️ نوشتن\n\nبرای استفاده، AI Chat رو فعال کن."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=submenu_back_keyboard())

async def link(update, context):
    txt = "🔗 LINK TOOLS\n\nلینک بفرست و از AI بخواه:\n\n📝 خلاصه کن\n🔎 تحلیل کن\n🌍 ترجمه کن\n📚 توضیح بده"
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=submenu_back_keyboard())

async def settings(update, context):
    user_id = update.effective_user.id
    row = get_user(user_id)
    kb = advanced_keyboard(row)
    txt = "⚙️ Settings\n\nاز اینجا زبان، پروفایل، Anonymous و Private Mode رو مدیریت کن."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=kb)
    else:
        await update.message.reply_text(txt, reply_markup=kb)

async def about(update, context):
    txt = "✨ NEXORA AI ✨\n\n🤖 Groq AI\n🎵 AUDD Music Recognition\n🖼️ Hugging Face Image Enhancement\n🎬 TVmaze Search\n🎲 Dice Rush\n🏆 Weekly League\n🕵️ Anonymous Chat\n🌍 Multi-language\n🔒 Private Mode\n👤 Profile Cards\n🛍️ Coin Shop\n🧭 Help Menu"
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=submenu_back_keyboard())

async def change_language(update, context):
    txt = "🌍 زبان رو انتخاب کن:"
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=language_inline_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=language_inline_keyboard())

async def restart(update, context):
    user_id = update.effective_user.id
    ai_mode.discard(user_id)
    private_mode.discard(user_id)
    waiting_movie.discard(user_id)
    waiting_music.discard(user_id)
    waiting_photo_enhance.discard(user_id)
    profile_edit_state.pop(user_id, None)
    memory[user_id].clear()
    if update.callback_query:
        await show_main_menu(update, context)
    else:
        await show_main_menu(update, context)

# =========================================================
# HELP / COINS
# =========================================================
async def help_menu(update, context):
    txt = (
        "🧭 راهنمای NEXORA\n\n"
        "help_chat/  - چت ناشناس و خصوصی\n"
        "help_credit/ - سکه و امتیاز\n"
        "help_gps/ - افراد نزدیک\n"
        "help_profile/ - پروفایل\n"
        "help_pchat/ - درخواست چت\n"
        "help_direct/ - پیام مستقیم\n"
        "help_shortcuts/ - میانبرها\n"
        "help_terms/ - قوانین استفاده\n"
        "help_onw/ - آنلاین شدن مخاطب\n"
        "help_chw/ - پایان چت\n"
        "help_contacts/ - مخاطبین\n"
        "help_deleteMessage/ - حذف پیام در چت\n"
        "help_search/ - جستجو بین کاربران\n"
        "deleted_account/ - حذف اکانت\n"
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=help_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=help_keyboard())

async def coin_shop(update, context):
    txt = "🪙 فروشگاه سکه\n\nاینجا می‌تونی پکیج‌های سکه رو ببینی.\nپرداخت واقعی فعلاً به سیستم پرداخت جدا نیاز داره.\n\nیکی از گزینه‌ها رو انتخاب کن."
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=coin_shop_keyboard())
    else:
        await update.message.reply_text(txt, reply_markup=coin_shop_keyboard())

async def profile_dashboard_advanced(update, context):
    user_id = update.effective_user.id
    row = get_user(user_id)
    txt = "🛠 تنظیمات پیشرفته"
    if update.callback_query:
        await update.callback_query.edit_message_caption(caption=txt, reply_markup=advanced_keyboard(row))
    else:
        await update.message.reply_text(txt, reply_markup=advanced_keyboard(row))

async def profile_link(update, context):
    user_id = update.effective_user.id
    row = get_user(user_id)
    await update.callback_query.edit_message_text(
        "سلام . هستم ✋\n\n"
        "لینک زیر رو لمس کن و هر حرفی که تو دلت هست یا هر انتقادی که نسبت به من داری رو با خیال راحت بنویس و بفرست. بدون اینکه از اسمت باخبر بشم پیامت به من می‌رسه. خودتم می‌تونی امتحان کنی و از بقیه بخوای راحت و ناشناس بهت پیام بفرستن، حرفای خیلی جالبی می‌شنوی! 😉\n\n"
        "👇👇\n"
        f"{_anonymous_link(row)}\n\n"
        "☝️ پیام بالا رو به دوستات و گروه‌هایی که می‌شناسی فـوروارد کن یا لـینک داخلش رو تو شبکه‌های اجتماعی بذار و توئیت کن، تا بقیه بتونن بهت پیام ناشناس بفرستن. پیام‌ها از طریق همین برنامه بهت می‌رسه.\n\n"
        "اینستاگرام داری و میخوای دنبال کننده های اینستاگرامت برات پیام ناشناس بفرستن؟\n"
        "پس روی دستور 👈🏻 /Instagram کلیک کن!",
        reply_markup=build_profile_menu_row(user_id),
    )

# =========================================================
# PROFILE ADVANCED ACTIONS
# =========================================================
async def handle_profile_advanced(update, context, data):
    user_id = update.callback_query.from_user.id
    row = get_user(user_id)

    if data == "adv:silent":
        set_field(user_id, "silent_mode", 0 if (row["silent_mode"] or 0) else 1)
        await show_profile_card(update, context); return True
    if data == "adv:request_filter":
        set_field(user_id, "allow_chats", 0 if (row["allow_chats"] or 1) else 1)
        await show_profile_card(update, context); return True
    if data == "adv:alarm":
        set_field(user_id, "alarm_mode", 0 if (row["alarm_mode"] or 0) else 1)
        await show_profile_card(update, context); return True
    if data == "adv:delete":
        set_field(user_id, "deleted", 1)
        await update.callback_query.edit_message_text("🗑 حساب کاربری حذف/غیرفعال شد.", reply_markup=main_inline_keyboard(user_id))
        return True
    if data == "adv:age_filter":
        set_field(user_id, "same_age_only", 0 if (row["same_age_only"] or 0) else 1)
        await show_profile_card(update, context); return True
    return False

# =========================================================
# ANON CHAT
# =========================================================
def anon_in_pair(user_id: int) -> bool:
    return user_id in anon_partner

def anon_queued(user_id: int) -> bool:
    return user_id in anon_searching

def anon_remove_from_queue(user_id: int):
    anon_searching.discard(user_id)
    try:
        anon_queue.remove(user_id)
    except ValueError:
        pass
    db.execute("DELETE FROM anon_queue WHERE user_id=?", (user_id,))
    db.commit()

def anon_add_to_queue(user_id: int):
    if user_id in anon_partner:
        return
    if not anon_queued(user_id):
        anon_searching.add(user_id)
        anon_queue.append(user_id)
        db.execute("INSERT OR REPLACE INTO anon_queue(user_id, created_at) VALUES(?,?)", (user_id, now_iso()))
        db.commit()

def anon_set_pair(a: int, b: int):
    anon_partner[a] = b
    anon_partner[b] = a
    anon_remove_from_queue(a)
    anon_remove_from_queue(b)
    db.execute("DELETE FROM anon_pairs WHERE user_id IN (?,?)", (a, b))
    db.execute("INSERT OR REPLACE INTO anon_pairs(user_id, partner_id, created_at) VALUES(?,?,?)", (a, b, now_iso()))
    db.execute("INSERT OR REPLACE INTO anon_pairs(user_id, partner_id, created_at) VALUES(?,?,?)", (b, a, now_iso()))
    db.commit()

def search_pref_ok(searcher_row, candidate_row):
    pref = (searcher_row["gender_pref"] or "any").lower()
    if pref == "any":
        return True
    if pref == "boy":
        return (candidate_row["gender"] or "").strip() == "پسر"
    if pref == "girl":
        return (candidate_row["gender"] or "").strip() == "دختر"
    return True

def age_ok(searcher_row, candidate_row):
    if not (searcher_row["same_age_only"] or 0):
        return True
    a1, a2 = searcher_row["age"], candidate_row["age"]
    if a1 is None or a2 is None:
        return True
    return int(a1) == int(a2)

async def anon_notify_pair(context, a: int, b: int):
    for uid in (a, b):
        try:
            await context.bot.send_message(
                chat_id=uid,
                text="🤩😉 پیدا کردم و وصل‌تون کردم!\n\nبه مخاطبت 👋 کن 🗣\n\n⚠️ هشدار جدی!:\nاگر مخاطبی که وصل شدید، در همان ابتدای چت درخواست پیوی داد (برای آشنایی و...)، این فرد فیک و کلاهبرداره.\nلطفاً سریعاً گزارش دهید و به هیچ وجه اعتماد نکنید!!!.",
                reply_markup=anon_keyboard(active=True),
                protect_content=True,
            )
        except Exception:
            pass

async def anon_try_match(context):
    # simple greedy matcher
    queue_snapshot = list(anon_queue)
    used = set()
    for i, a in enumerate(queue_snapshot):
        if a in used or a in anon_partner:
            continue
        ra = get_user(a)
        if not ra or ra["deleted"]:
            anon_remove_from_queue(a)
            continue
        for b in queue_snapshot[i+1:]:
            if b in used or b in anon_partner:
                continue
            rb = get_user(b)
            if not rb or rb["deleted"]:
                anon_remove_from_queue(b)
                continue
            if search_pref_ok(ra, rb) and search_pref_ok(rb, ra) and age_ok(ra, rb) and age_ok(rb, ra):
                used.update({a, b})
                anon_set_pair(a, b)
                await anon_notify_pair(context, a, b)
                break
    # rebuild queue to keep only unmatched users
    remain = [u for u in queue_snapshot if u not in used and u not in anon_partner]
    anon_queue.clear()
    for u in remain:
        anon_queue.append(u)

def anon_menu_text(user_id: int):
    row = get_user(user_id)
    if anon_in_pair(user_id):
        return (
            "🕵️ Anonymous Chat\n\n"
            "تو الان مچ شدی.\n"
            "پیام‌هات بدون اسم و آیدی می‌ره."
        )
    if anon_queued(user_id):
        age_state = "✅ فعال" if (row["same_age_only"] or 0) else "غیر فعال"
        return (
            "🔎 درحال جستجوی مخاطب ناشناس شما\n"
            "🎲  -جستجوی شانسی\n\n"
            "⏳ حداکثر تا ۲ دقیقه صبر کنید.\n\n"
            f"⚙️ جستجوی همسن : {age_state}\n"
            "- غیرفعال کردن : /offیاon\n"
            "برای وصل شدن خیلی سریع حالت Vip خریداری کنید 👈 /credit"
        )
    return (
        "🕵️ Anonymous Chat\n\n"
        "پیدا کردن یک نفر برای چت ناشناس.\n"
        "هیچ نام، آیدی یا پروفایلی نمایش داده نمی‌شود.\n\n"
        "برای شروع روی دکمه سبز بزن."
    )

async def anonymous_menu(update, context):
    user_id = update.effective_user.id
    row = get_user(user_id)
    txt = anon_menu_text(user_id)
    kb = anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))
    if update.callback_query:
        await update.callback_query.edit_message_text(txt, reply_markup=kb)
    else:
        await update.message.reply_text(txt, reply_markup=kb)

async def anon_end_chat(context, user_id: int, notify_partner=True):
    partner = anon_partner.pop(user_id, None)
    anon_remove_from_queue(user_id)
    if partner is not None:
        anon_partner.pop(partner, None)
        anon_remove_from_queue(partner)
        db.execute("DELETE FROM anon_pairs WHERE user_id IN (?,?)", (user_id, partner))
        db.commit()
        if notify_partner:
            p_row = get_user(user_id)
            try:
                await context.bot.send_message(
                    chat_id=partner,
                    text=f"چت شما با {p_row['anon_user_id'] or '/user_unknown'} توسط شما قطع شد",
                    reply_markup=anon_keyboard(),
                    protect_content=True,
                )
            except Exception:
                pass
    return partner

async def anon_pair_profile(update, context):
    user_id = update.callback_query.from_user.id
    partner = anon_partner.get(user_id)
    if not partner:
        await update.callback_query.edit_message_text("هنوز با کسی وصل نیستی.", reply_markup=anon_keyboard())
        return
    row = get_user(partner)
    if not row:
        await update.callback_query.edit_message_text("پروفایل پیدا نشد.", reply_markup=anon_keyboard())
        return
    name = row["first_name"] or "User"
    gender = row["gender"] or "ثبت نشده"
    ge = "👦" if gender == "پسر" else ("👧" if gender == "دختر" else "🧑")
    txt = (
        f"👤 پروفایل کاربر\n\n"
        f"• نام: {name}\n"
        f"• جنسیت: {ge} {gender}\n"
        f"• استان: {row['province'] or 'ثبت نشده'}\n"
        f"• شهر: {row['city'] or 'ثبت نشده'}\n"
        f"• سن: {row['age'] or 'ثبت نشده'}\n"
        f"• تعداد لایک ها: {row['likes'] or 0}\n"
        f"• آیدی: {row['anon_user_id'] or '/user_unknown'}"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("❤️ لایک", callback_data="anon:like"), InlineKeyboardButton("➕ افزودن به مخاطبین", callback_data="anon:contact")],
        [InlineKeyboardButton("🚨 گزارش کاربر", callback_data="anon:report"), InlineKeyboardButton("🚫 بلاک", callback_data="anon:block")],
        [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:anon")],
    ])
    await update.callback_query.edit_message_text(txt, reply_markup=kb)

async def anon_private(update, context):
    user_id = update.callback_query.from_user.id
    partner = anon_partner.get(user_id)
    if not partner:
        await update.callback_query.edit_message_text("فعلاً مچی نداری.", reply_markup=anon_keyboard())
        return
    await update.callback_query.edit_message_text(
        "🔒 چت خصوصی\n\n"
        "اینجا تلگرام به ما اجازه ضداسکرین‌شات کامل یا ضدفوروارد جادویی نمی‌ده.\n"
        "ولی می‌تونیم پیام‌ها را protected بفرستیم.",
        reply_markup=anon_keyboard(active=True),
    )

async def anon_handle_delete_messages(update, context):
    user_id = update.callback_query.from_user.id
    partner = anon_partner.get(user_id)
    if not partner:
        await update.callback_query.edit_message_text("فعلاً مچی نداری.", reply_markup=anon_keyboard())
        return
    urow = get_user(user_id)
    cmd = f"/delete_messages_{(urow['anon_user_id'] or '').replace('/user_','')}"
    await update.callback_query.edit_message_text(
        f"🗑تا 30 دقیقه بعد اتمام چت می‌تونی با دستور زیر پیام‌های ارسال شده رو به طرف مقابل پاک کنی!\n{cmd}",
        reply_markup=anon_keyboard(active=True),
    )

async def anon_set_search_mode(update, context, mode: str):
    user_id = update.callback_query.from_user.id
    row = get_user(user_id)
    if mode in ("boy", "girl") and (row["coin_balance"] or 0) < 1:
        await update.callback_query.edit_message_text("🪙 برای جستجوی هدفمند باید 1 سکه داشته باشی.", reply_markup=coin_shop_keyboard())
        return
    if mode in ("boy", "girl"):
        db.execute("UPDATE users SET coin_balance=coin_balance-1, gender_pref=?, updated_at=? WHERE user_id=?",
                   (mode, now_iso(), user_id))
        db.commit()
    else:
        db.execute("UPDATE users SET gender_pref='any', updated_at=? WHERE user_id=?", (now_iso(), user_id))
        db.commit()
    anon_add_to_queue(user_id)
    await update.callback_query.edit_message_text(
        "🔎 درحال جستجوی مخاطب ناشناس شما\n🎲  -جستجوی شانسی\n\n⏳ حداکثر تا ۲ دقیقه صبر کنید.\n\n⚙️ جستجوی همسن : {} \n- غیرفعال کردن : /offیاon\nبرای وصل شدن خیلی سریع حالت Vip خریداری کنید 👈 /credit".format("✅ فعال" if (get_user(user_id)["same_age_only"] or 0) else "غیر فعال"),
        reply_markup=anon_keyboard(searching=True),
    )
    await anon_try_match(context)

async def anon_pair_action(update, context, data):
    user_id = update.callback_query.from_user.id
    if data == "anon:search":
        await anon_set_search_mode(update, context, "any"); return True
    if data == "anon:search_random":
        await anon_set_search_mode(update, context, "any"); return True
    if data == "anon:search_boy":
        await anon_set_search_mode(update, context, "boy"); return True
    if data == "anon:search_girl":
        await anon_set_search_mode(update, context, "girl"); return True
    if data == "anon:age_toggle":
        row = get_user(user_id)
        set_field(user_id, "same_age_only", 0 if (row["same_age_only"] or 0) else 1)
        await anonymous_menu(update, context); return True
    if data == "anon:next":
        await anon_end_chat(context, user_id, notify_partner=True)
        anon_add_to_queue(user_id)
        await update.callback_query.edit_message_text("⏭️ نفر بعدی...\n\nدارم یک نفر جدید پیدا می‌کنم.", reply_markup=anon_keyboard(searching=True))
        await anon_try_match(context); return True
    if data == "anon:stop":
        await anon_end_chat(context, user_id, notify_partner=True)
        await update.callback_query.edit_message_text("❌ چت ناشناس پایان یافت.", reply_markup=main_inline_keyboard(user_id))
        return True
    if data == "anon:report":
        partner = anon_partner.get(user_id)
        if partner and ADMIN_ID:
            try:
                await context.bot.send_message(chat_id=ADMIN_ID, text=f"🚨 Anonymous report\n\nUser: {user_id}\nPartner: {partner}")
            except Exception:
                pass
        await update.callback_query.edit_message_text("🚨 گزارش ثبت شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return True
    if data == "anon:block":
        partner = anon_partner.get(user_id)
        if partner:
            db.execute("INSERT OR REPLACE INTO blocks(user_id, blocked_id, created_at) VALUES(?,?,?)", (user_id, partner, now_iso()))
            db.commit()
        await update.callback_query.edit_message_text("🚫 کاربر بلاک شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return True
    if data == "anon:contact":
        partner = anon_partner.get(user_id)
        if partner:
            db.execute("INSERT OR REPLACE INTO contacts(user_id, contact_id, created_at) VALUES(?,?,?)", (user_id, partner, now_iso()))
            db.commit()
        await update.callback_query.edit_message_text("➕ به مخاطبین اضافه شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return True
    if data == "anon:private":
        await anon_private(update, context); return True
    if data == "anon:profile":
        await anon_pair_profile(update, context); return True
    if data == "anon:delete_msgs":
        await anon_handle_delete_messages(update, context); return True
    if data == "anon:like":
        partner = anon_partner.get(user_id)
        if partner:
            add_like(partner, user_id)
        await update.callback_query.edit_message_text("❤️ لایک ثبت شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return True
    return False

# =========================================================
# INBOX LINK / /Instagram
# =========================================================
async def handle_inbox_link(update, context, sc_arg: str):
    code = sc_arg.split("sc-", 1)[1].strip()
    target = db.execute("SELECT * FROM users WHERE anon_user_id LIKE ?", (f"/user_{code}",)).fetchone()
    if not target:
        await update.message.reply_text("لینک ناشناس پیدا نشد.")
        return
    context.user_data["anon_inbox_target"] = target["user_id"]
    await update.message.reply_text(
        "سلام . هستم ✋\n\n"
        "لینک ناشناس باز شد. حالا هر پیامی بفرستی، بدون اینکه اسمت معلوم شود می‌رسد.\n"
        "برای توقف، /stop_inbox را بزن."
    )

async def instagram_cmd(update, context):
    await update.message.reply_text("اگر خواستی لینک ناشناس مخصوصت را از پروفایل بگیر و در اینستاگرام بگذار. /start را هم می‌توانی با لینک ناشناس استفاده کنی.")

async def stop_inbox_cmd(update, context):
    context.user_data.pop("anon_inbox_target", None)
    await update.message.reply_text("✅ حالت پیام ناشناس لینک متوقف شد.")

# =========================================================
# CALLBACK ROUTER
# =========================================================
async def callback_handler(update, context):
    q = update.callback_query
    data = q.data
    user = q.from_user
    user_id = user.id
    ensure_current_user(user_id, user.username or "", user.first_name or "")
    await q.answer()

    if data.startswith("lang:"):
        set_language(user_id, data.split(":",1)[1])
        await q.edit_message_text(main_text(user_id), reply_markup=main_inline_keyboard(user_id))
        return

    if data == "menu:main":
        await show_main_menu(update, context); return
    if data == "menu:ai":
        await start_ai(update, context); return
    if data == "menu:tools":
        await smart_tools(update, context); return
    if data == "menu:music":
        await music(update, context); return
    if data == "menu:movie":
        await movie(update, context); return
    if data == "menu:photo":
        await photo(update, context); return
    if data == "menu:profile":
        await show_profile_card(update, context); return
    if data == "menu:dice":
        await dice_game(update, context); return
    if data == "menu:league":
        await league(update, context); return
    if data == "menu:private":
        await private_chat(update, context); return
    if data == "menu:anon":
        await anonymous_menu(update, context); return
    if data == "menu:language":
        await change_language(update, context); return
    if data == "menu:settings":
        await settings(update, context); return
    if data == "menu:about":
        await about(update, context); return
    if data == "menu:restart":
        await restart(update, context); return
    if data == "menu:help":
        await help_menu(update, context); return
    if data == "menu:coins":
        await coin_shop(update, context); return

    if data in ("profile:edit","profile:age","profile:gender","profile:province","profile:city","profile:bio","profile:interests","profile:photo","profile:geo","profile:likes_toggle","profile:view_likes","profile:blocked","profile:contacts","profile:advanced","profile:request_filter","profile:delete","profile:link"):
        if data == "profile:edit":
            await send_profile_edit_menu(update, context); return
        if data == "profile:likes_toggle":
            row = get_user(user_id)
            set_field(user_id, "likes_enabled", 0 if (row["likes_enabled"] or 1) else 1)
            await show_profile_card(update, context); return
        if data == "profile:view_likes":
            cnt = get_user(user_id)["likes"] or 0
            await q.edit_message_text(f"👀 تعداد لایک‌های تو: {cnt}", reply_markup=build_profile_menu_row(user_id)); return
        if data == "profile:blocked":
            rows = db.execute("SELECT blocked_id FROM blocks WHERE user_id=?", (user_id,)).fetchall()
            txt = "🚫 بلاک شده ها\n\n" + ("\n".join(f"• {r['blocked_id']}" for r in rows) if rows else "موردی نداری.")
            await q.edit_message_text(txt, reply_markup=build_profile_menu_row(user_id)); return
        if data == "profile:contacts":
            rows = db.execute("SELECT contact_id FROM contacts WHERE user_id=?", (user_id,)).fetchall()
            txt = "👥 لیست مخاطبین\n\n" + ("\n".join(f"• {r['contact_id']}" for r in rows) if rows else "هنوز مخاطبی نداری.")
            await q.edit_message_text(txt, reply_markup=build_profile_menu_row(user_id)); return
        if data == "profile:advanced":
            await q.edit_message_caption(caption="🛠 تنظیمات پیشرفته", reply_markup=advanced_keyboard(get_user(user_id))); return
        if data == "profile:geo":
            profile_edit_state[user_id] = "geo"
            await q.edit_message_caption(caption="📍 برای ذخیره موقعیت، لوکیشن تلگرام را بفرست.", reply_markup=profile_edit_keyboard()); return
        if data == "profile:request_filter":
            row = get_user(user_id)
            set_field(user_id, "allow_chats", 0 if (row["allow_chats"] or 1) else 1)
            await show_profile_card(update, context); return
        if data == "profile:delete":
            set_field(user_id, "deleted", 1)
            await q.edit_message_caption(caption="🗑 حساب کاربری حذف/غیرفعال شد.", reply_markup=build_profile_menu_row(user_id)); return
        if data == "profile:link":
            await profile_link(update, context); return

    if data in ("profile:photo",):
        profile_edit_state[user_id] = "photo"
        await q.edit_message_text("🖼️ عکس جدید پروفایل رو بفرست.", reply_markup=profile_edit_keyboard()); return

    if data == "profile:gender":
        profile_edit_state[user_id] = "gender"
        await q.edit_message_caption(caption="🧩 جنسیت را بفرست: پسر / دختر", reply_markup=profile_edit_keyboard()); return
    if data == "profile:province":
        profile_edit_state[user_id] = "province"
        await q.edit_message_caption(caption="🏙 استان را بفرست.", reply_markup=profile_edit_keyboard()); return
    if data == "profile:city":
        profile_edit_state[user_id] = "city"
        await q.edit_message_caption(caption="🏡 شهر را بفرست.", reply_markup=profile_edit_keyboard()); return
    if data == "profile:age":
        profile_edit_state[user_id] = "age"
        await q.edit_message_caption(caption="🎂 سن جدیدت رو بفرست.", reply_markup=profile_edit_keyboard()); return
    if data == "profile:bio":
        profile_edit_state[user_id] = "bio"
        await q.edit_message_caption(caption="📝 بیوی جدیدت رو بفرست.", reply_markup=profile_edit_keyboard()); return
    if data == "profile:interests":
        profile_edit_state[user_id] = "interests"
        await q.edit_message_caption(caption="❤️ علایقت رو بفرست.", reply_markup=profile_edit_keyboard()); return

    if data in ("adv:silent","adv:request_filter","adv:alarm","adv:delete","adv:age_filter"):
        row = get_user(user_id)
        if data == "adv:silent":
            set_field(user_id, "silent_mode", 0 if (row["silent_mode"] or 0) else 1)
        elif data == "adv:request_filter":
            set_field(user_id, "allow_chats", 0 if (row["allow_chats"] or 1) else 1)
        elif data == "adv:alarm":
            set_field(user_id, "alarm_mode", 0 if (row["alarm_mode"] or 0) else 1)
        elif data == "adv:delete":
            set_field(user_id, "deleted", 1)
            await q.edit_message_text("🗑 حذف اکانت انجام شد.", reply_markup=main_inline_keyboard(user_id)); return
        elif data == "adv:age_filter":
            set_field(user_id, "same_age_only", 0 if (row["same_age_only"] or 0) else 1)
        await show_profile_card(update, context); return

    if data == "photo:enhance":
        waiting_photo_enhance.add(user_id)
        await q.edit_message_text("🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم.", reply_markup=submenu_back_keyboard()); return
    if data == "photo:profile":
        profile_edit_state[user_id] = "photo"
        await q.edit_message_text("🖼️ عکس جدید پروفایل رو بفرست.", reply_markup=profile_edit_keyboard()); return

    if data == "help:main":
        await help_menu(update, context); return
    if data == "help:search":
        await q.edit_message_text("🔎 جستجو کاربران\n\nبرای پیدا کردن کاربر یا مخاطب، از Anonymous و پروفایل استفاده کن.", reply_markup=help_keyboard()); return
    if data == "help:gps":
        await q.edit_message_text("📍 افراد نزدیک\n\nاین بخش برای نمایش افراد نزدیک یا هم‌مکان است.", reply_markup=help_keyboard()); return

    if data == "coin:320" or data == "coin:540" or data == "coin:1500" or data == "coin:2800" or data == "coin:6800":
        packs = {"320":"320 سکه | 240,000 تومان","540":"540 سکه | 380,000 تومان","1500":"1500 سکه | 560,000 تومان","2800":"2800 سکه | 800,000 تومان","6800":"6800 سکه | 1,500,000 تومان"}
        pack = data.split(":",1)[1]
        await q.edit_message_text(f"🪙 پکیج انتخاب شد:\n\n{packs.get(pack, pack)}\n\nبرای پرداخت واقعی باید درگاه یا پرداخت دستی وصل شود.", reply_markup=coin_shop_keyboard()); return

    # anon
    if data == "anon:search":
        anon_add_to_queue(user_id); await q.edit_message_text(anon_menu_text(user_id), reply_markup=anon_keyboard(searching=True)); await anon_try_match(context); return
    if data == "anon:search_random":
        set_field(user_id, "gender_pref", "any"); anon_add_to_queue(user_id); await q.edit_message_text(anon_menu_text(user_id), reply_markup=anon_keyboard(searching=True)); await anon_try_match(context); return
    if data == "anon:search_boy":
        row = get_user(user_id)
        if (row["coin_balance"] or 0) < 1:
            await q.edit_message_text("🪙 برای جستجوی پسر باید 1 سکه داشته باشی.", reply_markup=coin_shop_keyboard()); return
        db.execute("UPDATE users SET coin_balance=coin_balance-1, gender_pref='boy', updated_at=? WHERE user_id=?", (now_iso(), user_id)); db.commit()
        anon_add_to_queue(user_id); await q.edit_message_text(anon_menu_text(user_id), reply_markup=anon_keyboard(searching=True)); await anon_try_match(context); return
    if data == "anon:search_girl":
        row = get_user(user_id)
        if (row["coin_balance"] or 0) < 1:
            await q.edit_message_text("🪙 برای جستجوی دختر باید 1 سکه داشته باشی.", reply_markup=coin_shop_keyboard()); return
        db.execute("UPDATE users SET coin_balance=coin_balance-1, gender_pref='girl', updated_at=? WHERE user_id=?", (now_iso(), user_id)); db.commit()
        anon_add_to_queue(user_id); await q.edit_message_text(anon_menu_text(user_id), reply_markup=anon_keyboard(searching=True)); await anon_try_match(context); return
    if data == "anon:age_toggle":
        row = get_user(user_id)
        set_field(user_id, "same_age_only", 0 if (row["same_age_only"] or 0) else 1)
        await anonymous_menu(update, context); return
    if data == "anon:next":
        await anon_end_chat(context, user_id, notify_partner=True)
        anon_add_to_queue(user_id)
        await q.edit_message_text("⏭️ نفر بعدی...\n\nدارم یک نفر جدید پیدا می‌کنم.", reply_markup=anon_keyboard(searching=True))
        await anon_try_match(context); return
    if data == "anon:stop":
        await anon_end_chat(context, user_id, notify_partner=True)
        await q.edit_message_text("❌ چت ناشناس پایان یافت.", reply_markup=main_inline_keyboard(user_id)); return
    if data == "anon:report":
        partner = anon_partner.get(user_id)
        if partner and ADMIN_ID:
            try:
                await context.bot.send_message(chat_id=ADMIN_ID, text=f"🚨 Anonymous report\n\nUser: {user_id}\nPartner: {partner}")
            except Exception:
                pass
        await q.edit_message_text("🚨 گزارش ثبت شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return
    if data == "anon:block":
        partner = anon_partner.get(user_id)
        if partner:
            db.execute("INSERT OR REPLACE INTO blocks(user_id, blocked_id, created_at) VALUES(?,?,?)", (user_id, partner, now_iso())); db.commit()
        await q.edit_message_text("🚫 کاربر بلاک شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return
    if data == "anon:contact":
        partner = anon_partner.get(user_id)
        if partner:
            db.execute("INSERT OR REPLACE INTO contacts(user_id, contact_id, created_at) VALUES(?,?,?)", (user_id, partner, now_iso())); db.commit()
        await q.edit_message_text("➕ به مخاطبین اضافه شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return
    if data == "anon:private":
        await q.edit_message_text("🔒 چت خصوصی\n\n`protect_content=True` فقط تا حدی جلوی فوروارد/سنجاق می‌گیرد، نه ضداسکرین‌شات مطلق.", reply_markup=anon_keyboard(active=True, searching=False)); return
    if data == "anon:profile":
        await anon_pair_profile(update, context); return
    if data == "anon:delete_msgs":
        await anon_handle_delete_messages(update, context); return
    if data == "anon:like":
        partner = anon_partner.get(user_id)
        if partner:
            add_like(partner, user_id)
        await q.edit_message_text("❤️ لایک ثبت شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return

    if data == "roll_dice":
        await roll_dice(update, context); return

# =========================================================
# ANON MESSAGES / LINKS
# =========================================================
async def handle_inbox_link(update, context, sc_arg: str):
    code = sc_arg.split("sc-", 1)[1].strip()
    target = db.execute("SELECT * FROM users WHERE anon_user_id=?", (f"/user_{code}",)).fetchone()
    if not target:
        await update.message.reply_text("لینک ناشناس پیدا نشد.")
        return
    context.user_data["anon_inbox_target"] = target["user_id"]
    await update.message.reply_text(
        "سلام . هستم ✋\n\n"
        "لینک ناشناس باز شد. حالا هر پیامی بفرستی، بدون اینکه اسمت معلوم شود می‌رسد.\n"
        "برای توقف، /stop_inbox را بزن."
    )

async def instagram_cmd(update, context):
    await update.message.reply_text("برای لینک ناشناس، از پروفایل روی «🔗 لینک ناشناس من» بزن یا /start را با لینک ناشناس باز کن.")

async def stop_inbox_cmd(update, context):
    context.user_data.pop("anon_inbox_target", None)
    await update.message.reply_text("✅ حالت پیام ناشناس لینک متوقف شد.")

async def delete_messages_cmd(update, context):
    user_id = update.effective_user.id
    text = update.message.text.strip()
    m = re.match(r"^/delete_messages_(.+)$", text)
    if not m:
        return False
    code = m.group(1)
    target_row = db.execute("SELECT * FROM users WHERE anon_user_id=?", (f"/user_{code}",)).fetchone()
    if not target_row:
        await update.message.reply_text("کاربر پیدا نشد.")
        return True
    target_id = target_row["user_id"]
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    rows = db.execute(
        "SELECT * FROM anon_message_log WHERE created_at>=? AND ((sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?))",
        (cutoff, user_id, target_id, target_id, user_id),
    ).fetchall()
    deleted = 0
    for r in rows:
        try:
            if r["receiver_chat_message_id"]:
                await context.bot.delete_message(chat_id=r["receiver_id"], message_id=r["receiver_chat_message_id"])
                deleted += 1
        except Exception:
            pass
        try:
            if r["sender_chat_message_id"]:
                await context.bot.delete_message(chat_id=r["sender_id"], message_id=r["sender_chat_message_id"])
        except Exception:
            pass
    await update.message.reply_text(f"🗑 {deleted} پیام پاک شد.")
    return True

async def send_anon_to_target(context, sender_id: int, target_id: int, text: str | None = None, photo=None, voice=None, audio=None, video=None, caption=None):
    srow = get_user(sender_id)
    trow = get_user(target_id)
    if not trow or trow["deleted"]:
        return False
    msg1 = msg2 = None
    try:
        if text is not None:
            msg2 = await context.bot.send_message(chat_id=target_id, text=text, protect_content=True)
            msg1 = None
        elif photo is not None:
            msg2 = await context.bot.send_photo(chat_id=target_id, photo=photo, caption=caption or None, protect_content=True)
        elif voice is not None:
            msg2 = await context.bot.send_voice(chat_id=target_id, voice=voice, protect_content=True)
        elif audio is not None:
            msg2 = await context.bot.send_audio(chat_id=target_id, audio=audio, protect_content=True)
        elif video is not None:
            msg2 = await context.bot.send_video(chat_id=target_id, video=video, caption=caption or None, protect_content=True)
        db.execute(
            "INSERT INTO anon_message_log(sender_id, receiver_id, sender_chat_message_id, receiver_chat_message_id, created_at) VALUES(?,?,?,?,?)",
            (sender_id, target_id, None, msg2.message_id if msg2 else None, now_iso()),
        )
        db.commit()
        return True
    except Exception:
        return False

async def anon_relay_text(update, context):
    user_id = update.effective_user.id
    inbox_target = context.user_data.get("anon_inbox_target")
    if inbox_target:
        ok = await send_anon_to_target(context, user_id, inbox_target, text=update.message.text)
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.")
        return True

    if anon_in_pair(user_id):
        partner = anon_partner.get(user_id)
        if not partner:
            await anon_end_chat(context, user_id, notify_partner=False)
            return False
        ok = await send_anon_to_target(context, user_id, partner, text=update.message.text)
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.", reply_markup=anon_keyboard(active=True))
        return True

    if anon_queued(user_id):
        await update.message.reply_text("🔍 هنوز در صف جستجو هستی...", reply_markup=anon_keyboard(searching=True))
        return True
    return False

async def anon_relay_media(update, context):
    user_id = update.effective_user.id
    inbox_target = context.user_data.get("anon_inbox_target")
    if inbox_target:
        if update.message.photo:
            ok = await send_anon_to_target(context, user_id, inbox_target, photo=update.message.photo[-1].file_id, caption=update.message.caption)
        elif update.message.voice:
            ok = await send_anon_to_target(context, user_id, inbox_target, voice=update.message.voice.file_id)
        elif update.message.audio:
            ok = await send_anon_to_target(context, user_id, inbox_target, audio=update.message.audio.file_id)
        elif update.message.video:
            ok = await send_anon_to_target(context, user_id, inbox_target, video=update.message.video.file_id, caption=update.message.caption)
        else:
            ok = False
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال این فایل ممکن نشد.")
        return True

    if anon_in_pair(user_id):
        partner = anon_partner.get(user_id)
        if not partner:
            await anon_end_chat(context, user_id, notify_partner=False)
            return False
        if update.message.photo:
            ok = await send_anon_to_target(context, user_id, partner, photo=update.message.photo[-1].file_id, caption=update.message.caption)
        elif update.message.voice:
            ok = await send_anon_to_target(context, user_id, partner, voice=update.message.voice.file_id)
        elif update.message.audio:
            ok = await send_anon_to_target(context, user_id, partner, audio=update.message.audio.file_id)
        elif update.message.video:
            ok = await send_anon_to_target(context, user_id, partner, video=update.message.video.file_id, caption=update.message.caption)
        else:
            ok = False
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال این فایل ممکن نشد.", reply_markup=anon_keyboard(active=True))
        return True

    if anon_queued(user_id):
        await update.message.reply_text("🔍 هنوز در صف جستجو هستی...", reply_markup=anon_keyboard(searching=True))
        return True
    return False

async def anon_pair_profile(update, context):
    user_id = update.callback_query.from_user.id
    partner = anon_partner.get(user_id)
    if not partner:
        await update.callback_query.edit_message_text("هنوز با کسی وصل نیستی.", reply_markup=anon_keyboard())
        return
    row = get_user(partner)
    if not row:
        await update.callback_query.edit_message_text("پروفایل پیدا نشد.", reply_markup=anon_keyboard())
        return
    gender = row["gender"] or "ثبت نشده"
    ge = "👦" if gender == "پسر" else ("👧" if gender == "دختر" else "🧑")
    txt = (
        f"👤 پروفایل کاربر\n\n"
        f"• نام: {row['first_name'] or 'User'}\n"
        f"• جنسیت: {ge} {gender}\n"
        f"• استان: {row['province'] or 'ثبت نشده'}\n"
        f"• شهر: {row['city'] or 'ثبت نشده'}\n"
        f"• سن: {row['age'] or 'ثبت نشده'}\n"
        f"• تعداد لایک ها: {row['likes'] or 0}\n"
        f"• آیدی: {row['anon_user_id'] or '/user_unknown'}"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("❤️ لایک", callback_data="anon:like"), InlineKeyboardButton("💬 چت خصوصی", callback_data="anon:private")],
        [InlineKeyboardButton("🚨 گزارش کاربر", callback_data="anon:report"), InlineKeyboardButton("🚫 بلاک", callback_data="anon:block")],
        [InlineKeyboardButton("➕ افزودن به مخاطبین", callback_data="anon:contact"), InlineKeyboardButton("🗑 حذف پیام ها", callback_data="anon:delete_msgs")],
        [InlineKeyboardButton("❌ پایان چت", callback_data="anon:stop"), InlineKeyboardButton("⬅️ برگشت", callback_data="menu:anon")],
    ])
    await update.callback_query.edit_message_text(txt, reply_markup=kb)

async def anon_handle_delete_messages(update, context):
    user_id = update.callback_query.from_user.id
    partner = anon_partner.get(user_id)
    if not partner:
        await update.callback_query.edit_message_text("فعلاً مچی نداری.", reply_markup=anon_keyboard())
        return
    urow = get_user(user_id)
    cmd = f"/delete_messages_{(urow['anon_user_id'] or '').replace('/user_','')}"
    await update.callback_query.edit_message_text(
        f"🗑تا 30 دقیقه بعد اتمام چت می‌تونی با دستور زیر پیام‌های ارسال شده رو به طرف مقابل پاک کنی!\n{cmd}",
        reply_markup=anon_keyboard(active=True),
    )

async def anon_private(update, context):
    user_id = update.callback_query.from_user.id
    if not anon_in_pair(user_id):
        await update.callback_query.edit_message_text("فعلاً مچی نداری.", reply_markup=anon_keyboard())
        return
    await update.callback_query.edit_message_text(
        "🔒 چت خصوصی\n\n"
        "تلگرام ضداسکرین‌شات کامل نمی‌دهد.\n"
        "اما پیام‌ها را protected می‌فرستیم.",
        reply_markup=anon_keyboard(active=True),
    )

# =========================================================
# COMMANDS
# =========================================================
async def silent_cmd(update, context):
    user_id = update.effective_user.id
    row = get_user(user_id)
    set_field(user_id, "silent_mode", 0 if (row["silent_mode"] or 0) else 1)
    await update.message.reply_text("✅ حالت سایلنت تغییر کرد.")

async def deleted_account_cmd(update, context):
    user_id = update.effective_user.id
    set_field(user_id, "deleted", 1)
    await update.message.reply_text("🗑 حساب کاربری حذف/غیرفعال شد.")

async def credit_cmd(update, context):
    await coin_shop(update, context)

# =========================================================
# TEXT / MEDIA
# =========================================================
async def handle_text(update, context):
    user = update.effective_user
    ensure_current_user(user.id, user.username or "", user.first_name or "")
    user_id = user.id
    text = update.message.text.strip()

    if await handle_profile_edit_text(update, context):
        return
    if await anon_relay_text(update, context):
        return

    if has_insult(text):
        await report_insult(update, text)

    # inbox anonymous link
    if context.user_data.get("anon_inbox_target"):
        target_id = context.user_data["anon_inbox_target"]
        ok = await send_anon_to_target(context, user_id, target_id, text=text)
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.")
        return

    # slash-like help texts
    if text == "/help_chat": await anonymous_menu(update, context); return
    if text == "/help_credit": await coin_shop(update, context); return
    if text == "/help_gps": await update.message.reply_text("📍 افراد نزدیک\n\nاین بخش برای نمایش افراد نزدیک یا هم‌مکان است."); return
    if text == "/help_profile": await show_profile_card(update, context); return
    if text == "/help_pchat": await private_chat(update, context); return
    if text == "/help_direct": await update.message.reply_text("📩 پیام مستقیم\n\nاز Anonymous یا لینک ناشناس استفاده می‌شود."); return
    if text == "/help_shortcuts": await help_menu(update, context); return
    if text == "/help_terms": await update.message.reply_text("🚫 گزارش کاربر\n\nبرای گزارش عدم رعایت قوانین، از دکمه گزارش استفاده کن."); return
    if text == "/help_onw": await update.message.reply_text("👀 وضعیت آنلاین مخاطبین از دیتابیس خوانده می‌شود."); return
    if text == "/help_chw": await update.message.reply_text("❌ پایان چت\n\nاز دکمه پایان چت یا نفر بعدی استفاده کن."); return
    if text == "/help_contacts": await update.message.reply_text("👥 مخاطبین\n\nدر بخش پروفایل یا چت ناشناس قابل مدیریت است."); return
    if text == "/help_deleteMessage": await update.message.reply_text("🗑 حذف پیام\n\nحذف پیام‌های گذشته محدود به منطق دیتابیس و زمان‌بندی است."); return
    if text == "/help_search": await update.message.reply_text("🔎 جستجو\n\nبرای جستجوی کاربران یا مخاطب، از Anonymous و پروفایل استفاده کن."); return
    if text == "/Instagram": await instagram_cmd(update, context); return
    if text == "/stop_inbox": await stop_inbox_cmd(update, context); return
    if text == "/credit": await credit_cmd(update, context); return
    if text == "/silent": await silent_cmd(update, context); return
    if text == "/deleted_account": await deleted_account_cmd(update, context); return
    if text == "/on":
        set_field(user_id, "same_age_only", 1)
        await update.message.reply_text("✅ همسن: روشن")
        return
    if text == "/off":
        set_field(user_id, "same_age_only", 0)
        await update.message.reply_text("✅ همسن: خاموش")
        return

    if text in LANGUAGES:
        set_language(user_id, LANGUAGES[text])
        await show_main_menu(update, context)
        return

    if user_id in waiting_movie:
        await search_movie(update, context); return
    if user_id in waiting_music:
        await search_music_text(update, context); return

    # menu texts
    if text == t(user_id, "ai"): await start_ai(update, context); return
    if text == t(user_id, "tools"): await smart_tools(update, context); return
    if text == t(user_id, "music"): await music(update, context); return
    if text == t(user_id, "movie"): await movie(update, context); return
    if text == t(user_id, "photo"): await photo(update, context); return
    if text == t(user_id, "profile"): await show_profile_card(update, context); return
    if text == t(user_id, "game"): await dice_game(update, context); return
    if text == t(user_id, "league"): await league(update, context); return
    if text == t(user_id, "private"): await private_chat(update, context); return
    if text == t(user_id, "anon"): await anonymous_menu(update, context); return
    if text == t(user_id, "language"): await change_language(update, context); return
    if text == t(user_id, "settings"): await settings(update, context); return
    if text == t(user_id, "about"): await about(update, context); return
    if text == t(user_id, "restart"): await restart(update, context); return

    if user_id in ai_mode:
        await ask_ai(update, context); return

    await update.message.reply_text("👇 از منوی اصلی یکی رو انتخاب کن.", reply_markup=main_inline_keyboard(user_id))

async def handle_media(update, context):
    user = update.effective_user
    ensure_current_user(user.id, user.username or "", user.first_name or "")
    user_id = user.id

    if await handle_profile_photo(update, context):
        return
    if await handle_location(update, context):
        return
    if await anon_relay_media(update, context):
        return

    if user_id in waiting_photo_enhance and update.message.photo:
        waiting_photo_enhance.discard(user_id)
        await do_enhance_photo(update, context)
        return

    if update.message.audio or update.message.voice or update.message.video:
        if user_id in waiting_music or AUDD_API_TOKEN:
            await recognize_music(update, context)
            return

# =========================================================
# PROFILE LINK / DEEP LINK
# =========================================================
async def anon_link_cmd(update, context):
    user_id = update.effective_user.id
    row = get_user(user_id)
    await update.message.reply_text(
        "سلام . هستم ✋\n\n"
        "لینک زیر رو لمس کن و هر حرفی که تو دلت هست یا هر انتقادی که نسبت به من داری رو با خیال راحت بنویس و بفرست. بدون اینکه از اسمت باخبر بشم پیامت به من می‌رسه. خودتم می‌تونی امتحان کنی و از بقیه بخوای راحت و ناشناس بهت پیام بفرستن، حرفای خیلی جالبی می‌شنوی! 😉\n\n"
        "👇👇\n"
        f"{_anonymous_link(row)}\n\n"
        "☝️ پیام بالا رو به دوستات و گروه‌هایی که می‌شناسی فـوروارد کن یا لـینک داخلش رو تو شبکه‌های اجتماعی بذار و توئیت کن، تا بقیه بتونن بهت پیام ناشناس بفرستن. پیام‌ها از طریق همین برنامه بهت می‌رسه.\n\n"
        "اینستاگرام داری و میخوای دنبال کننده های اینستاگرامت برات پیام ناشناس بفرستن؟\n"
        "پس روی دستور 👈🏻 /Instagram کلیک کن!"
    )

async def report_insult(update, text):
    user = update.effective_user
    db.execute("INSERT INTO reports(user_id, username, message) VALUES(?,?,?)", (user.id, user.username or "", text))
    db.commit()
    if ADMIN_ID:
        try:
            await update.get_bot().send_message(chat_id=ADMIN_ID, text=f"🚨 Report\n\n👤 {user.first_name} (@{user.username or 'N/A'})\n🆔 {user.id}\n💬 {text}")
        except Exception:
            pass

# =========================================================
# CALLBACK EXTRA
# =========================================================
async def handle_extra_callbacks(update, context):
    q = update.callback_query
    data = q.data
    user_id = q.from_user.id

    if data == "menu:help":
        await help_menu(update, context); return True
    if data == "menu:coins":
        await coin_shop(update, context); return True
    if data == "menu:anon":
        await anonymous_menu(update, context); return True

    if data == "anon:search":
        anon_add_to_queue(user_id); await q.edit_message_text(anon_menu_text(user_id), reply_markup=anon_keyboard(searching=True)); await anon_try_match(context); return True
    if data == "anon:search_random":
        set_field(user_id, "gender_pref", "any"); anon_add_to_queue(user_id); await q.edit_message_text(anon_menu_text(user_id), reply_markup=anon_keyboard(searching=True)); await anon_try_match(context); return True
    if data == "anon:search_boy":
        row = get_user(user_id)
        if (row["coin_balance"] or 0) < 1:
            await q.edit_message_text("🪙 برای جستجوی پسر باید 1 سکه داشته باشی.", reply_markup=coin_shop_keyboard()); return True
        db.execute("UPDATE users SET coin_balance=coin_balance-1, gender_pref='boy', updated_at=? WHERE user_id=?", (now_iso(), user_id)); db.commit()
        anon_add_to_queue(user_id); await q.edit_message_text(anon_menu_text(user_id), reply_markup=anon_keyboard(searching=True)); await anon_try_match(context); return True
    if data == "anon:search_girl":
        row = get_user(user_id)
        if (row["coin_balance"] or 0) < 1:
            await q.edit_message_text("🪙 برای جستجوی دختر باید 1 سکه داشته باشی.", reply_markup=coin_shop_keyboard()); return True
        db.execute("UPDATE users SET coin_balance=coin_balance-1, gender_pref='girl', updated_at=? WHERE user_id=?", (now_iso(), user_id)); db.commit()
        anon_add_to_queue(user_id); await q.edit_message_text(anon_menu_text(user_id), reply_markup=anon_keyboard(searching=True)); await anon_try_match(context); return True
    if data == "anon:age_toggle":
        row = get_user(user_id)
        set_field(user_id, "same_age_only", 0 if (row["same_age_only"] or 0) else 1)
        await anonymous_menu(update, context); return True
    if data == "anon:next":
        await anon_end_chat(context, user_id, notify_partner=True)
        anon_add_to_queue(user_id)
        await q.edit_message_text("⏭️ نفر بعدی...\n\nدارم یک نفر جدید پیدا می‌کنم.", reply_markup=anon_keyboard(searching=True))
        await anon_try_match(context); return True
    if data == "anon:stop":
        await anon_end_chat(context, user_id, notify_partner=True)
        await q.edit_message_text("❌ چت ناشناس پایان یافت.", reply_markup=main_inline_keyboard(user_id)); return True
    if data == "anon:report":
        partner = anon_partner.get(user_id)
        if partner and ADMIN_ID:
            try:
                await context.bot.send_message(chat_id=ADMIN_ID, text=f"🚨 Anonymous report\n\nUser: {user_id}\nPartner: {partner}")
            except Exception:
                pass
        await q.edit_message_text("🚨 گزارش ثبت شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return True
    if data == "anon:block":
        partner = anon_partner.get(user_id)
        if partner:
            db.execute("INSERT OR REPLACE INTO blocks(user_id, blocked_id, created_at) VALUES(?,?,?)", (user_id, partner, now_iso())); db.commit()
        await q.edit_message_text("🚫 کاربر بلاک شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return True
    if data == "anon:contact":
        partner = anon_partner.get(user_id)
        if partner:
            db.execute("INSERT OR REPLACE INTO contacts(user_id, contact_id, created_at) VALUES(?,?,?)", (user_id, partner, now_iso())); db.commit()
        await q.edit_message_text("➕ به مخاطبین اضافه شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return True
    if data == "anon:private":
        await anon_private(update, context); return True
    if data == "anon:profile":
        await anon_pair_profile(update, context); return True
    if data == "anon:delete_msgs":
        await anon_handle_delete_messages(update, context); return True
    if data == "anon:like":
        partner = anon_partner.get(user_id)
        if partner:
            add_like(partner, user_id)
        await q.edit_message_text("❤️ لایک ثبت شد.", reply_markup=anon_keyboard(active=anon_in_pair(user_id), searching=anon_queued(user_id))); return True

    if data == "photo:enhance":
        waiting_photo_enhance.add(user_id)
        await q.edit_message_text("🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم.", reply_markup=submenu_back_keyboard()); return True
    if data == "photo:profile":
        profile_edit_state[user_id] = "photo"
        await q.edit_message_text("🖼️ عکس جدید پروفایل رو بفرست.", reply_markup=profile_edit_keyboard()); return True

    if data == "profile:edit":
        await send_profile_edit_menu(update, context); return True
    if data in ("profile:age","profile:gender","profile:province","profile:city","profile:bio","profile:interests","profile:photo","profile:geo","profile:likes_toggle","profile:view_likes","profile:blocked","profile:contacts","profile:advanced","profile:request_filter","profile:delete","profile:link"):
        if data == "profile:likes_toggle":
            row = get_user(user_id)
            set_field(user_id, "likes_enabled", 0 if (row["likes_enabled"] or 1) else 1)
            await show_profile_card(update, context); return True
        if data == "profile:view_likes":
            cnt = get_user(user_id)["likes"] or 0
            await q.edit_message_text(f"👀 تعداد لایک‌های تو: {cnt}", reply_markup=build_profile_menu_row(user_id)); return True
        if data == "profile:blocked":
            rows = db.execute("SELECT blocked_id FROM blocks WHERE user_id=?", (user_id,)).fetchall()
            txt = "🚫 بلاک شده ها\n\n" + ("\n".join(f"• {r['blocked_id']}" for r in rows) if rows else "موردی نداری.")
            await q.edit_message_text(txt, reply_markup=build_profile_menu_row(user_id)); return True
        if data == "profile:contacts":
            rows = db.execute("SELECT contact_id FROM contacts WHERE user_id=?", (user_id,)).fetchall()
            txt = "👥 لیست مخاطبین\n\n" + ("\n".join(f"• {r['contact_id']}" for r in rows) if rows else "هنوز مخاطبی نداری.")
            await q.edit_message_text(txt, reply_markup=build_profile_menu_row(user_id)); return True
        if data == "profile:advanced":
            await q.edit_message_caption(caption="🛠 تنظیمات پیشرفته", reply_markup=advanced_keyboard(get_user(user_id))); return True
        if data == "profile:geo":
            profile_edit_state[user_id] = "geo"
            await q.edit_message_caption(caption="📍 برای ذخیره موقعیت، لوکیشن تلگرام را بفرست.", reply_markup=profile_edit_keyboard()); return True
        if data == "profile:request_filter":
            row = get_user(user_id)
            set_field(user_id, "allow_chats", 0 if (row["allow_chats"] or 1) else 1)
            await show_profile_card(update, context); return True
        if data == "profile:delete":
            set_field(user_id, "deleted", 1)
            await q.edit_message_caption(caption="🗑 حساب کاربری حذف/غیرفعال شد.", reply_markup=build_profile_menu_row(user_id)); return True
        if data == "profile:link":
            await profile_link(update, context); return True
        if data == "profile:gender":
            profile_edit_state[user_id] = "gender"
            await q.edit_message_caption(caption="🧩 جنسیت را بفرست: پسر / دختر", reply_markup=profile_edit_keyboard()); return True
        if data == "profile:province":
            profile_edit_state[user_id] = "province"
            await q.edit_message_caption(caption="🏙 استان را بفرست.", reply_markup=profile_edit_keyboard()); return True
        if data == "profile:city":
            profile_edit_state[user_id] = "city"
            await q.edit_message_caption(caption="🏡 شهر را بفرست.", reply_markup=profile_edit_keyboard()); return True
        if data == "profile:age":
            profile_edit_state[user_id] = "age"
            await q.edit_message_caption(caption="🎂 سن جدیدت رو بفرست.", reply_markup=profile_edit_keyboard()); return True
        if data == "profile:bio":
            profile_edit_state[user_id] = "bio"
            await q.edit_message_caption(caption="📝 بیوی جدیدت رو بفرست.", reply_markup=profile_edit_keyboard()); return True
        if data == "profile:interests":
            profile_edit_state[user_id] = "interests"
            await q.edit_message_caption(caption="❤️ علایقت رو بفرست.", reply_markup=profile_edit_keyboard()); return True
    if data in ("adv:silent","adv:request_filter","adv:alarm","adv:delete","adv:age_filter"):
        row = get_user(user_id)
        if data == "adv:silent":
            set_field(user_id, "silent_mode", 0 if (row["silent_mode"] or 0) else 1)
        elif data == "adv:request_filter":
            set_field(user_id, "allow_chats", 0 if (row["allow_chats"] or 1) else 1)
        elif data == "adv:alarm":
            set_field(user_id, "alarm_mode", 0 if (row["alarm_mode"] or 0) else 1)
        elif data == "adv:delete":
            set_field(user_id, "deleted", 1)
            await q.edit_message_text("🗑 حذف اکانت انجام شد.", reply_markup=main_inline_keyboard(user_id)); return True
        elif data == "adv:age_filter":
            set_field(user_id, "same_age_only", 0 if (row["same_age_only"] or 0) else 1)
        await show_profile_card(update, context); return True

    if data.startswith("coin:"):
        packs = {"320":"320 سکه | 240,000 تومان","540":"540 سکه | 380,000 تومان","1500":"1500 سکه | 560,000 تومان","2800":"2800 سکه | 800,000 تومان","6800":"6800 سکه | 1,500,000 تومان"}
        pack = data.split(":",1)[1]
        await q.edit_message_text(f"🪙 پکیج انتخاب شد:\n\n{packs.get(pack, pack)}\n\nبرای پرداخت واقعی باید درگاه یا پرداخت دستی وصل شود.", reply_markup=coin_shop_keyboard()); return True

    if data == "help:main":
        await help_menu(update, context); return True
    if data == "help:search":
        await q.edit_message_text("🔎 جستجو کاربران\n\nبرای پیدا کردن کاربر یا مخاطب، از Anonymous و پروفایل استفاده کن.", reply_markup=help_keyboard()); return True
    if data == "help:gps":
        await q.edit_message_text("📍 افراد نزدیک\n\nاین بخش برای نمایش افراد نزدیک یا هم‌مکان است.", reply_markup=help_keyboard()); return True
    return False

async def callback_handler(update, context):
    if await handle_extra_callbacks(update, context):
        return
    q = update.callback_query
    data = q.data
    user = q.from_user
    ensure_current_user(user.id, user.username or "", user.first_name or "")
    await q.answer()

    if data.startswith("lang:"):
        set_language(user.id, data.split(":",1)[1])
        await q.edit_message_text(main_text(user.id), reply_markup=main_inline_keyboard(user.id)); return
    if data == "menu:main":
        await show_main_menu(update, context); return
    if data == "menu:ai":
        await start_ai(update, context); return
    if data == "menu:tools":
        await smart_tools(update, context); return
    if data == "menu:music":
        await music(update, context); return
    if data == "menu:movie":
        await movie(update, context); return
    if data == "menu:photo":
        await photo(update, context); return
    if data == "menu:profile":
        await show_profile_card(update, context); return
    if data == "menu:dice":
        await dice_game(update, context); return
    if data == "menu:league":
        await league(update, context); return
    if data == "menu:private":
        await private_chat(update, context); return
    if data == "menu:anon":
        await anonymous_menu(update, context); return
    if data == "menu:language":
        await change_language(update, context); return
    if data == "menu:settings":
        await settings(update, context); return
    if data == "menu:about":
        await about(update, context); return
    if data == "menu:restart":
        await restart(update, context); return
    if data == "menu:help":
        await help_menu(update, context); return
    if data == "menu:coins":
        await coin_shop(update, context); return

    if data in ("profile:edit","profile:age","profile:gender","profile:province","profile:city","profile:bio","profile:interests","profile:photo","profile:geo","profile:likes_toggle","profile:view_likes","profile:blocked","profile:contacts","profile:advanced","profile:request_filter","profile:delete","profile:link") or data.startswith("adv:"):
        await handle_profile_callback(update, context); return

    if data == "photo:enhance":
        waiting_photo_enhance.add(user.id)
        await q.edit_message_text("🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم.", reply_markup=submenu_back_keyboard()); return
    if data == "photo:profile":
        profile_edit_state[user.id] = "photo"
        await q.edit_message_text("🖼️ عکس جدید پروفایل رو بفرست.", reply_markup=profile_edit_keyboard()); return

    if data == "roll_dice":
        await roll_dice(update, context); return

# =========================================================
# ANON / TEXT / MEDIA
# =========================================================
async def profile_link(update, context):
    user_id = update.effective_user.id
    row = get_user(user_id)
    await update.callback_query.edit_message_text(
        "سلام . هستم ✋\n\n"
        "لینک زیر رو لمس کن و هر حرفی که تو دلت هست یا هر انتقادی که نسبت به من داری رو با خیال راحت بنویس و بفرست. بدون اینکه از اسمت باخبر بشم پیامت به من می‌رسه. خودتم می‌تونی امتحان کنی و از بقیه بخوای راحت و ناشناس بهت پیام بفرستن، حرفای خیلی جالبی می‌شنوی! 😉\n\n"
        "👇👇\n"
        f"{_anonymous_link(row)}\n\n"
        "☝️ پیام بالا رو به دوستات و گروه‌هایی که می‌شناسی فـوروارد کن یا لـینک داخلش رو تو شبکه‌های اجتماعی بذار و توئیت کن، تا بقیه بتونن بهت پیام ناشناس بفرستن. پیام‌ها از طریق همین برنامه بهت می‌رسه.\n\n"
        "اینستاگرام داری و میخوای دنبال کننده های اینستاگرامت برات پیام ناشناس بفرستن؟\n"
        "پس روی دستور 👈🏻 /Instagram کلیک کن!",
        reply_markup=build_profile_menu_row(user_id),
    )

async def anon_menu_handler(update, context):
    await anonymous_menu(update, context)

async def anon_pair_profile(update, context):
    user_id = update.callback_query.from_user.id
    partner = anon_partner.get(user_id)
    if not partner:
        await update.callback_query.edit_message_text("هنوز با کسی وصل نیستی.", reply_markup=anon_keyboard()); return
    row = get_user(partner)
    if not row:
        await update.callback_query.edit_message_text("پروفایل پیدا نشد.", reply_markup=anon_keyboard()); return
    gender = row["gender"] or "ثبت نشده"
    ge = "👦" if gender == "پسر" else ("👧" if gender == "دختر" else "🧑")
    txt = (
        f"👤 پروفایل کاربر\n\n"
        f"• نام: {row['first_name'] or 'User'}\n"
        f"• جنسیت: {ge} {gender}\n"
        f"• استان: {row['province'] or 'ثبت نشده'}\n"
        f"• شهر: {row['city'] or 'ثبت نشده'}\n"
        f"• سن: {row['age'] or 'ثبت نشده'}\n"
        f"• تعداد لایک ها: {row['likes'] or 0}\n"
        f"• آیدی: {row['anon_user_id'] or '/user_unknown'}"
    )
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("❤️ لایک", callback_data="anon:like"), InlineKeyboardButton("💬 چت خصوصی", callback_data="anon:private")],
        [InlineKeyboardButton("🚨 گزارش کاربر", callback_data="anon:report"), InlineKeyboardButton("🚫 بلاک", callback_data="anon:block")],
        [InlineKeyboardButton("➕ افزودن به مخاطبین", callback_data="anon:contact"), InlineKeyboardButton("🗑 حذف پیام ها", callback_data="anon:delete_msgs")],
        [InlineKeyboardButton("❌ پایان چت", callback_data="anon:stop"), InlineKeyboardButton("⬅️ برگشت", callback_data="menu:anon")],
    ])
    await update.callback_query.edit_message_text(txt, reply_markup=kb)

async def anon_private(update, context):
    await update.callback_query.edit_message_text("🔒 چت خصوصی\n\n`protect_content=True` فقط تا حدی جلوی فوروارد/سنجاق می‌گیرد، نه ضداسکرین‌شات مطلق.", reply_markup=anon_keyboard(active=True))

async def anon_handle_delete_messages(update, context):
    user_id = update.callback_query.from_user.id
    partner = anon_partner.get(user_id)
    if not partner:
        await update.callback_query.edit_message_text("فعلاً مچی نداری.", reply_markup=anon_keyboard()); return
    urow = get_user(user_id)
    cmd = f"/delete_messages_{(urow['anon_user_id'] or '').replace('/user_','')}"
    await update.callback_query.edit_message_text(
        f"🗑تا 30 دقیقه بعد اتمام چت می‌تونی با دستور زیر پیام‌های ارسال شده رو به طرف مقابل پاک کنی!\n{cmd}",
        reply_markup=anon_keyboard(active=True),
    )

async def send_anon_to_target(context, sender_id: int, target_id: int, text: str | None = None, photo=None, voice=None, audio=None, video=None, caption=None):
    try:
        if text is not None:
            sent = await context.bot.send_message(chat_id=target_id, text=text, protect_content=True)
        elif photo is not None:
            sent = await context.bot.send_photo(chat_id=target_id, photo=photo, caption=caption or None, protect_content=True)
        elif voice is not None:
            sent = await context.bot.send_voice(chat_id=target_id, voice=voice, protect_content=True)
        elif audio is not None:
            sent = await context.bot.send_audio(chat_id=target_id, audio=audio, protect_content=True)
        elif video is not None:
            sent = await context.bot.send_video(chat_id=target_id, video=video, caption=caption or None, protect_content=True)
        else:
            return False
        db.execute(
            "INSERT INTO anon_message_log(sender_id, receiver_id, sender_chat_message_id, receiver_chat_message_id, created_at) VALUES(?,?,?,?,?)",
            (sender_id, target_id, None, sent.message_id if sent else None, now_iso()),
        )
        db.commit()
        return True
    except Exception:
        return False

async def anon_end_chat(context, user_id: int, notify_partner=True):
    partner = anon_partner.pop(user_id, None)
    anon_remove_from_queue(user_id)
    if partner is not None:
        anon_partner.pop(partner, None)
        anon_remove_from_queue(partner)
        db.execute("DELETE FROM anon_pairs WHERE user_id IN (?,?)", (user_id, partner))
        db.commit()
        if notify_partner:
            p_row = get_user(user_id)
            try:
                await context.bot.send_message(
                    chat_id=partner,
                    text=f"چت شما با {p_row['anon_user_id'] or '/user_unknown'} توسط شما قطع شد",
                    reply_markup=anon_keyboard(),
                    protect_content=True,
                )
            except Exception:
                pass
    return partner

async def anon_relay_text(update, context):
    user_id = update.effective_user.id
    inbox_target = context.user_data.get("anon_inbox_target")
    if inbox_target:
        ok = await send_anon_to_target(context, user_id, inbox_target, text=update.message.text)
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.")
        return True
    if anon_in_pair(user_id):
        partner = anon_partner.get(user_id)
        if not partner:
            await anon_end_chat(context, user_id, notify_partner=False); return False
        ok = await send_anon_to_target(context, user_id, partner, text=update.message.text)
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.", reply_markup=anon_keyboard(active=True))
        return True
    if anon_queued(user_id):
        await update.message.reply_text("🔍 هنوز در صف جستجو هستی...", reply_markup=anon_keyboard(searching=True))
        return True
    return False

async def anon_relay_media(update, context):
    user_id = update.effective_user.id
    inbox_target = context.user_data.get("anon_inbox_target")
    if inbox_target:
        if update.message.photo:
            ok = await send_anon_to_target(context, user_id, inbox_target, photo=update.message.photo[-1].file_id, caption=update.message.caption)
        elif update.message.voice:
            ok = await send_anon_to_target(context, user_id, inbox_target, voice=update.message.voice.file_id)
        elif update.message.audio:
            ok = await send_anon_to_target(context, user_id, inbox_target, audio=update.message.audio.file_id)
        elif update.message.video:
            ok = await send_anon_to_target(context, user_id, inbox_target, video=update.message.video.file_id, caption=update.message.caption)
        else:
            ok = False
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال این فایل ممکن نشد.")
        return True
    if anon_in_pair(user_id):
        partner = anon_partner.get(user_id)
        if not partner:
            await anon_end_chat(context, user_id, notify_partner=False); return False
        if update.message.photo:
            ok = await send_anon_to_target(context, user_id, partner, photo=update.message.photo[-1].file_id, caption=update.message.caption)
        elif update.message.voice:
            ok = await send_anon_to_target(context, user_id, partner, voice=update.message.voice.file_id)
        elif update.message.audio:
            ok = await send_anon_to_target(context, user_id, partner, audio=update.message.audio.file_id)
        elif update.message.video:
            ok = await send_anon_to_target(context, user_id, partner, video=update.message.video.file_id, caption=update.message.caption)
        else:
            ok = False
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال این فایل ممکن نشد.", reply_markup=anon_keyboard(active=True))
        return True
    if anon_queued(user_id):
        await update.message.reply_text("🔍 هنوز در صف جستجو هستی...", reply_markup=anon_keyboard(searching=True))
        return True
    return False

async def handle_inbox_link(update, context, sc_arg: str):
    code = sc_arg.split("sc-", 1)[1].strip()
    target = db.execute("SELECT * FROM users WHERE anon_user_id=?", (f"/user_{code}",)).fetchone()
    if not target:
        await update.message.reply_text("لینک ناشناس پیدا نشد."); return
    context.user_data["anon_inbox_target"] = target["user_id"]
    await update.message.reply_text("سلام . هستم ✋\n\nلینک ناشناس باز شد. حالا هر پیامی بفرستی، بدون اینکه اسمت معلوم شود می‌رسد.\nبرای توقف، /stop_inbox را بزن.")

async def instagram_cmd(update, context):
    await update.message.reply_text("برای لینک ناشناس، از پروفایل روی «🔗 لینک ناشناس من» بزن یا /start را با لینک ناشناس باز کن.")

async def stop_inbox_cmd(update, context):
    context.user_data.pop("anon_inbox_target", None)
    await update.message.reply_text("✅ حالت پیام ناشناس لینک متوقف شد.")

async def delete_messages_cmd(update, context):
    user_id = update.effective_user.id
    text = update.message.text.strip()
    m = re.match(r"^/delete_messages_(.+)$", text)
    if not m:
        return False
    code = m.group(1)
    target_row = db.execute("SELECT * FROM users WHERE anon_user_id=?", (f"/user_{code}",)).fetchone()
    if not target_row:
        await update.message.reply_text("کاربر پیدا نشد."); return True
    target_id = target_row["user_id"]
    cutoff = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat()
    rows = db.execute(
        "SELECT * FROM anon_message_log WHERE created_at>=? AND ((sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?))",
        (cutoff, user_id, target_id, target_id, user_id),
    ).fetchall()
    deleted = 0
    for r in rows:
        try:
            if r["receiver_chat_message_id"]:
                await context.bot.delete_message(chat_id=r["receiver_id"], message_id=r["receiver_chat_message_id"])
                deleted += 1
        except Exception:
            pass
    await update.message.reply_text(f"🗑 {deleted} پیام پاک شد.")
    return True

# =========================================================
# HANDLERS
# =========================================================
async def handle_text(update, context):
    user = update.effective_user
    ensure_current_user(user.id, user.username or "", user.first_name or "")
    user_id = user.id
    text = update.message.text.strip()

    if await handle_profile_edit_text(update, context):
        return
    if await anon_relay_text(update, context):
        return
    if await delete_messages_cmd(update, context):
        return

    if has_insult(text):
        await report_insult(update, text)

    if context.user_data.get("anon_inbox_target"):
        target_id = context.user_data["anon_inbox_target"]
        ok = await send_anon_to_target(context, user_id, target_id, text=text)
        await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.")
        return

    # commands-as-text
    if text == "/help_chat": await anonymous_menu(update, context); return
    if text == "/help_credit": await coin_shop(update, context); return
    if text == "/help_gps": await update.message.reply_text("📍 افراد نزدیک\n\nاین بخش برای نمایش افراد نزدیک یا هم‌مکان است."); return
    if text == "/help_profile": await show_profile_card(update, context); return
    if text == "/help_pchat": await private_chat(update, context); return
    if text == "/help_direct": await update.message.reply_text("📩 پیام مستقیم\n\nاز Anonymous یا لینک ناشناس استفاده می‌شود."); return
    if text == "/help_shortcuts": await help_menu(update, context); return
    if text == "/help_terms": await update.message.reply_text("🚫 گزارش کاربر\n\nبرای گزارش عدم رعایت قوانین، از دکمه گزارش استفاده کن."); return
    if text == "/help_onw": await update.message.reply_text("👀 وضعیت آنلاین مخاطبین از دیتابیس خوانده می‌شود."); return
    if text == "/help_chw": await update.message.reply_text("❌ پایان چت\n\nاز دکمه پایان چت یا نفر بعدی استفاده کن."); return
    if text == "/help_contacts": await update.message.reply_text("👥 مخاطبین\n\nدر بخش پروفایل یا چت ناشناس قابل مدیریت است."); return
    if text == "/help_deleteMessage": await update.message.reply_text("🗑 حذف پیام\n\nبرای حذف پیام‌های چت ناشناس از دکمه حذف پیام ها استفاده کن."); return
    if text == "/help_search": await update.message.reply_text("🔎 جستجو\n\nبرای جستجوی کاربران یا مخاطب، از Anonymous و پروفایل استفاده کن."); return
    if text == "/Instagram": await instagram_cmd(update, context); return
    if text == "/stop_inbox": await stop_inbox_cmd(update, context); return
    if text == "/credit": await coin_shop(update, context); return
    if text == "/silent": await silent_cmd(update, context); return
    if text == "/deleted_account": await deleted_account_cmd(update, context); return
    if text == "/on": set_field(user_id, "same_age_only", 1); await update.message.reply_text("✅ همسن: روشن"); return
    if text == "/off": set_field(user_id, "same_age_only", 0); await update.message.reply_text("✅ همسن: خاموش"); return

    if text in LANGUAGES:
        set_language(user_id, LANGUAGES[text]); await show_main_menu(update, context); return

    if user_id in waiting_movie:
        await search_movie(update, context); return
    if user_id in waiting_music:
        await search_music_text(update, context); return

    if text == t(user_id, "ai"): await start_ai(update, context); return
    if text == t(user_id, "tools"): await smart_tools(update, context); return
    if text == t(user_id, "music"): await music(update, context); return
    if text == t(user_id, "movie"): await movie(update, context); return
    if text == t(user_id, "photo"): await photo(update, context); return
    if text == t(user_id, "profile"): await show_profile_card(update, context); return
    if text == t(user_id, "game"): await dice_game(update, context); return
    if text == t(user_id, "league"): await league(update, context); return
    if text == t(user_id, "private"): await private_chat(update, context); return
    if text == t(user_id, "anon"): await anonymous_menu(update, context); return
    if text == t(user_id, "language"): await change_language(update, context); return
    if text == t(user_id, "settings"): await settings(update, context); return
    if text == t(user_id, "about"): await about(update, context); return
    if text == t(user_id, "restart"): await restart(update, context); return

    if user_id in ai_mode:
        await ask_ai(update, context); return

    await update.message.reply_text("👇 از منوی اصلی یکی رو انتخاب کن.", reply_markup=main_inline_keyboard(user_id))

async def handle_media(update, context):
    user = update.effective_user
    ensure_current_user(user.id, user.username or "", user.first_name or "")
    user_id = user.id

    if await handle_profile_photo(update, context):
        return
    if await handle_location(update, context):
        return
    if await anon_relay_media(update, context):
        return

    if user_id in waiting_photo_enhance and update.message.photo:
        waiting_photo_enhance.discard(user_id)
        await do_enhance_photo(update, context); return

    if update.message.audio or update.message.voice or update.message.video:
        if user_id in waiting_music or AUDD_API_TOKEN:
            await recognize_music(update, context)
            return

# =========================================================
# GLOBAL CALLBACK ROUTER WRAPPER
# =========================================================
async def universal_callback(update, context):
    if await handle_extra_callbacks(update, context):
        return
    await callback_handler(update, context)

# =========================================================
# RUN
# =========================================================
def main():
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("Instagram", instagram_cmd))
    app.add_handler(CommandHandler("silent", silent_cmd))
    app.add_handler(CommandHandler("deleted_account", deleted_account_cmd))
    app.add_handler(CommandHandler("credit", credit_cmd))
    app.add_handler(CommandHandler("stop_inbox", stop_inbox_cmd))
    app.add_handler(CommandHandler("delete_messages", delete_messages_cmd))
    app.add_handler(CallbackQueryHandler(universal_callback))
    app.add_handler(MessageHandler(filters.LOCATION, handle_media))
    app.add_handler(MessageHandler(filters.PHOTO | filters.AUDIO | filters.VOICE | filters.VIDEO, handle_media))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    print("🤖 NEXORA is running...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
