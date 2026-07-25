import os
import re
import random
import logging
import asyncio
import tempfile
import sqlite3
from collections import defaultdict, deque
from datetime import datetime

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
ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0)

AUDD_API_TOKEN = os.getenv("AUDD_API_TOKEN") or os.getenv("AUDD_API_KEY")
HF_TOKEN = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or os.getenv("HF_API_TOKEN")

DB_PATH = os.getenv("DB_PATH", "nexora.db")

if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN is missing")

client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

logging.basicConfig(
    format="%(asctime)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
log = logging.getLogger("NEXORA")

db = sqlite3.connect(DB_PATH, check_same_thread=False)
db.row_factory = sqlite3.Row

# =========================================================
# STATE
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

# =========================================================
# DB HELPERS
# =========================================================

def now_iso():
    return datetime.utcnow().isoformat()

def current_week_key():
    w = datetime.utcnow().isocalendar()
    return f"{w.year}-W{w.week}"

def _columns(table_name: str):
    cur = db.execute(f"PRAGMA table_info({table_name})")
    return {row["name"] for row in cur.fetchall()}

def _ensure_column(table: str, column: str, ddl: str):
    cols = _columns(table)
    if column not in cols:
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
            bio TEXT,
            interests TEXT,
            photo_file_id TEXT,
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
    db.commit()

    _ensure_column("users", "language", "TEXT")
    _ensure_column("users", "language_set", "INTEGER DEFAULT 0")
    _ensure_column("users", "weekly_points", "INTEGER DEFAULT 0")
    _ensure_column("users", "weekly_key", "TEXT")
    _ensure_column("users", "dice_score", "INTEGER DEFAULT 0")
    _ensure_column("users", "dice_rolls", "INTEGER DEFAULT 0")
    _ensure_column("users", "sixes", "INTEGER DEFAULT 0")
    _ensure_column("users", "streak", "INTEGER DEFAULT 0")
    _ensure_column("users", "age", "INTEGER")
    _ensure_column("users", "bio", "TEXT")
    _ensure_column("users", "interests", "TEXT")
    _ensure_column("users", "photo_file_id", "TEXT")
    _ensure_column("users", "updated_at", "TEXT")

def get_user(user_id: int):
    cur = db.execute("SELECT * FROM users WHERE user_id=?", (user_id,))
    return cur.fetchone()

def ensure_weekly_key(user_id: int):
    row = get_user(user_id)
    if not row:
        return
    wk = current_week_key()
    if row["weekly_key"] != wk:
        db.execute(
            "UPDATE users SET weekly_points=0, weekly_key=?, updated_at=? WHERE user_id=?",
            (wk, now_iso(), user_id),
        )
        db.commit()

def normalize_weekly_scores():
    wk = current_week_key()
    db.execute(
        """
        UPDATE users
        SET weekly_points=0,
            weekly_key=?,
            updated_at=?
        WHERE weekly_key IS NULL OR weekly_key != ?
        """,
        (wk, now_iso(), wk),
    )
    db.commit()

def ensure_current_user(user_id: int, username: str, first_name: str):
    row = get_user(user_id)
    if not row:
        db.execute(
            """
            INSERT INTO users (
                user_id, username, first_name, language, language_set,
                weekly_key, created_at, updated_at
            ) VALUES (?, ?, ?, NULL, 0, ?, ?, ?)
            """,
            (user_id, username, first_name, current_week_key(), now_iso(), now_iso()),
        )
        db.commit()
    else:
        db.execute(
            """
            UPDATE users
            SET username=?, first_name=?, updated_at=?
            WHERE user_id=?
            """,
            (username, first_name, now_iso(), user_id),
        )
        db.commit()
    ensure_weekly_key(user_id)

def get_language(user_id: int):
    row = get_user(user_id)
    if not row or not row["language"]:
        return "English"
    return row["language"]

def set_language(user_id: int, language: str):
    db.execute(
        "UPDATE users SET language=?, language_set=1, updated_at=? WHERE user_id=?",
        (language, now_iso(), user_id),
    )
    db.commit()
    selected_language[user_id] = language

def set_profile_field(user_id: int, field: str, value):
    db.execute(
        f"UPDATE users SET {field}=?, updated_at=? WHERE user_id=?",
        (value, now_iso(), user_id),
    )
    db.commit()

def add_xp(user_id: int, amount: int):
    row = get_user(user_id)
    if not row:
        return
    xp = (row["xp"] or 0) + amount
    level = max(1, xp // 100 + 1)
    db.execute(
        "UPDATE users SET xp=?, level=?, updated_at=? WHERE user_id=?",
        (xp, level, now_iso(), user_id),
    )
    db.commit()

def add_dice_score(user_id: int, score_delta: int, weekly_delta: int, xp_delta: int, six_hit=False):
    row = get_user(user_id)
    if not row:
        return
    dice_score = (row["dice_score"] or 0) + score_delta
    weekly_points = (row["weekly_points"] or 0) + weekly_delta
    dice_rolls = (row["dice_rolls"] or 0) + 1
    sixes = (row["sixes"] or 0) + (1 if six_hit else 0)
    streak = (row["streak"] or 0) + 1 if six_hit else 0

    db.execute(
        """
        UPDATE users
        SET dice_score=?, weekly_points=?, dice_rolls=?, sixes=?, streak=?, updated_at=?, weekly_key=?
        WHERE user_id=?
        """,
        (dice_score, weekly_points, dice_rolls, sixes, streak, now_iso(), current_week_key(), user_id),
    )
    db.commit()
    add_xp(user_id, xp_delta)

def load_anon_state():
    anon_queue.clear()
    anon_partner.clear()
    anon_searching.clear()

    for row in db.execute("SELECT user_id FROM anon_queue ORDER BY created_at ASC").fetchall():
        uid = row["user_id"]
        anon_queue.append(uid)
        anon_searching.add(uid)

    for row in db.execute("SELECT user_id, partner_id FROM anon_pairs").fetchall():
        anon_partner[row["user_id"]] = row["partner_id"]

# =========================================================
# TRANSLATIONS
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
    },
    "Arabic": {},
    "Spanish": {},
    "French": {},
    "German": {},
    "Russian": {},
    "Turkish": {},
    "Hindi": {},
    "Chinese": {},
}

def t(user_id, key):
    lang = get_language(user_id)
    return TEXTS.get(lang, TEXTS["English"]).get(key, key)

# =========================================================
# KEYBOARDS
# =========================================================

def language_inline_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🇬🇧 English", callback_data="lang:English"),
            InlineKeyboardButton("🇮🇷 فارسی", callback_data="lang:Persian"),
        ],
        [
            InlineKeyboardButton("🇸🇦 العربية", callback_data="lang:Arabic"),
            InlineKeyboardButton("🇪🇸 Español", callback_data="lang:Spanish"),
        ],
        [
            InlineKeyboardButton("🇫🇷 Français", callback_data="lang:French"),
            InlineKeyboardButton("🇩🇪 Deutsch", callback_data="lang:German"),
        ],
        [
            InlineKeyboardButton("🇷🇺 Русский", callback_data="lang:Russian"),
            InlineKeyboardButton("🇹🇷 Türkçe", callback_data="lang:Turkish"),
        ],
        [
            InlineKeyboardButton("🇮🇳 हिन्दी", callback_data="lang:Hindi"),
            InlineKeyboardButton("🇨🇳 中文", callback_data="lang:Chinese"),
        ],
    ])

def main_inline_keyboard(user_id):
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton(t(user_id, "ai"), callback_data="menu:ai"),
            InlineKeyboardButton(t(user_id, "tools"), callback_data="menu:tools"),
        ],
        [
            InlineKeyboardButton(t(user_id, "music"), callback_data="menu:music"),
            InlineKeyboardButton(t(user_id, "movie"), callback_data="menu:movie"),
        ],
        [
            InlineKeyboardButton(t(user_id, "photo"), callback_data="menu:photo"),
            InlineKeyboardButton(t(user_id, "profile"), callback_data="menu:profile"),
        ],
        [
            InlineKeyboardButton(t(user_id, "game"), callback_data="menu:dice"),
            InlineKeyboardButton(t(user_id, "league"), callback_data="menu:league"),
        ],
        [
            InlineKeyboardButton(t(user_id, "private"), callback_data="menu:private"),
            InlineKeyboardButton(t(user_id, "anon"), callback_data="menu:anon"),
        ],
        [
            InlineKeyboardButton(t(user_id, "language"), callback_data="menu:language"),
            InlineKeyboardButton(t(user_id, "settings"), callback_data="menu:settings"),
        ],
        [
            InlineKeyboardButton(t(user_id, "about"), callback_data="menu:about"),
            InlineKeyboardButton(t(user_id, "restart"), callback_data="menu:restart"),
        ],
    ])

def profile_card_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✏️ ویرایش اطلاعات", callback_data="profile:edit")],
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
    ])

def profile_edit_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🎂 سن", callback_data="profile:age"),
            InlineKeyboardButton("📝 بیو", callback_data="profile:bio"),
        ],
        [
            InlineKeyboardButton("❤️ علایق", callback_data="profile:interests"),
            InlineKeyboardButton("🖼️ تغییر عکس", callback_data="profile:photo"),
        ],
        [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:profile")],
    ])

def submenu_back_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")]])

def ai_exit_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main"),
            InlineKeyboardButton("🛑 خروج از AI", callback_data="menu:ai"),
        ]
    ])

def photo_tools_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✨ افزایش کیفیت عکس", callback_data="photo:enhance"),
            InlineKeyboardButton("👤 عکس پروفایل", callback_data="photo:profile"),
        ],
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
    ])

def anon_make_keyboard(active=False, searching=False):
    if active or searching:
        return InlineKeyboardMarkup([
            [
                InlineKeyboardButton("⏭️ نفر بعدی", callback_data="anon:next"),
                InlineKeyboardButton("❌ پایان چت", callback_data="anon:stop"),
            ],
            [
                InlineKeyboardButton("🚨 گزارش", callback_data="anon:report"),
                InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main"),
            ],
        ])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔍 شروع جستجو", callback_data="anon:search")],
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
    ])

# =========================================================
# HELPERS
# =========================================================

PROFILE_PLACEHOLDER = "https://placehold.co/600x600/png?text=NEXORA+Profile"

INSULTS = {
    "اسکل", "پلشت", "ازگل", "مفبر", "لاشی", "کصخل",
    "احمق", "کودن", "بی شعور", "بی‌شعور",
    "idiot", "stupid", "dumb", "moron",
}

def has_insult(text):
    low = text.lower()
    return any(w in low for w in INSULTS)

async def report_insult(update, text):
    if not update or not update.effective_user:
        return
    user = update.effective_user
    db.execute(
        "INSERT INTO reports(user_id, username, message) VALUES(?,?,?)",
        (user.id, user.username or "", text),
    )
    db.commit()
    if ADMIN_ID:
        try:
            await update.get_bot().send_message(
                chat_id=ADMIN_ID,
                text=(
                    "🚨 Report\n\n"
                    f"👤 {user.first_name} (@{user.username or 'N/A'})\n"
                    f"🆔 {user.id}\n"
                    f"💬 {text}"
                ),
            )
        except Exception:
            pass

def main_text(user_id):
    lang = get_language(user_id)
    if lang == "Persian":
        return (
            "✨ سلام رفیق! 🤖🔥\n\n"
            "به NEXORA خوش اومدی.\n"
            "همه‌چیز از همین‌جا کنترل می‌شه.\n\n"
            "🤖 AI Chat\n"
            "🎬 Movie & Series\n"
            "🎵 Music\n"
            "🖼️ Photo Tools\n"
            "👤 Profile\n"
            "🎲 Dice Rush\n"
            "🏆 Weekly League\n"
            "🔒 Private Chat\n"
            "🕵️ Anonymous Chat"
        )
    return (
        "✨ Welcome to NEXORA! 🤖🔥\n\n"
        "Everything is controlled from here.\n\n"
        "🤖 AI Chat\n"
        "🎬 Movie & Series\n"
        "🎵 Music\n"
        "🖼️ Photo Tools\n"
        "👤 Profile\n"
        "🎲 Dice Rush\n"
        "🏆 Weekly League\n"
        "🔒 Private Chat\n"
        "🕵️ Anonymous Chat"
    )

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
            await context.bot.send_message(
                chat_id=q.message.chat.id,
                text=text,
                reply_markup=main_inline_keyboard(user_id),
            )
    else:
        await update.message.reply_text(text, reply_markup=main_inline_keyboard(user_id))

def profile_caption(row, user):
    age = row["age"] if row["age"] is not None else "ثبت نشده"
    bio = row["bio"] or "ثبت نشده"
    interests = row["interests"] or "ثبت نشده"
    photo_status = "دارد" if row["photo_file_id"] else "ندارد"
    weekly_points = row["weekly_points"] or 0
    return (
        f"👤 پروفایل\n\n"
        f"✨ نام: {user.first_name}\n"
        f"🔗 یوزرنیم: @{user.username or 'N/A'}\n"
        f"🆔 ID: {user.id}\n"
        f"🎂 سن: {age}\n"
        f"📝 بیو: {bio}\n"
        f"❤️ علایق: {interests}\n"
        f"🖼️ عکس: {photo_status}\n"
        f"🌍 زبان: {row['language'] or 'English'}\n\n"
        f"⭐ XP: {row['xp'] or 0}\n"
        f"🏅 Level: {row['level'] or 1}\n"
        f"🏆 Weekly: {weekly_points}\n"
        f"🎲 Score: {row['dice_score'] or 0}\n"
        f"🎯 Rolls: {row['dice_rolls'] or 0}\n"
        f"🔥 Sixes: {row['sixes'] or 0}\n"
        f"🔥 Streak: {row['streak'] or 0}"
    )

# =========================================================
# ANONYMOUS CHAT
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
    if user_id in anon_partner or user_id in anon_searching:
        return
    anon_searching.add(user_id)
    anon_queue.append(user_id)
    db.execute(
        "INSERT OR REPLACE INTO anon_queue(user_id, created_at) VALUES(?, ?)",
        (user_id, now_iso()),
    )
    db.commit()

def anon_set_pair(a: int, b: int):
    anon_partner[a] = b
    anon_partner[b] = a
    anon_remove_from_queue(a)
    anon_remove_from_queue(b)

    db.execute("DELETE FROM anon_pairs WHERE user_id IN (?, ?)", (a, b))
    db.execute(
        "INSERT OR REPLACE INTO anon_pairs(user_id, partner_id, created_at) VALUES(?, ?, ?)",
        (a, b, now_iso()),
    )
    db.execute(
        "INSERT OR REPLACE INTO anon_pairs(user_id, partner_id, created_at) VALUES(?, ?, ?)",
        (b, a, now_iso()),
    )
    db.commit()

async def anon_notify_pair(context, a: int, b: int):
    try:
        await context.bot.send_message(
            chat_id=a,
            text="✅ مچ شدی! حالا پیام‌هات ناشناس به طرف مقابل می‌رسه.",
            reply_markup=anon_make_keyboard(active=True),
            protect_content=True,
        )
    except Exception:
        pass
    try:
        await context.bot.send_message(
            chat_id=b,
            text="✅ مچ شدی! حالا پیام‌هات ناشناس به طرف مقابل می‌رسه.",
            reply_markup=anon_make_keyboard(active=True),
            protect_content=True,
        )
    except Exception:
        pass

async def anon_try_match(context):
    candidates = []
    seen = set()

    while anon_queue:
        uid = anon_queue.popleft()
        if uid in seen:
            continue
        if uid in anon_partner:
            continue
        if uid not in anon_searching:
            continue
        seen.add(uid)
        candidates.append(uid)

    while len(candidates) >= 2:
        a = candidates.pop(0)
        b = candidates.pop(0)
        if a == b:
            candidates.append(a)
            continue
        anon_set_pair(a, b)
        await anon_notify_pair(context, a, b)

    for uid in candidates:
        anon_queue.append(uid)

def anon_menu_text(user_id: int):
    if anon_in_pair(user_id):
        return (
            "🕵️ Anonymous Chat\n\n"
            "تو الان مچ شدی.\n"
            "پیام‌هات بدون اسم و آیدی برای طرف مقابل می‌ره."
        )
    if anon_queued(user_id):
        return (
            "🔍 در حال پیدا کردن نفر مناسب هستم...\n\n"
            "اگر خواستی نفر بعدی یا پایان چت را بزن."
        )
    return (
        "🕵️ Anonymous Chat\n\n"
        "پیدا کردن یک نفر برای چت ناشناس.\n"
        "هیچ نام، آیدی یا پروفایلی نمایش داده نمی‌شود."
    )

async def anonymous_menu(update, context):
    user_id = update.effective_user.id
    if anon_in_pair(user_id):
        keyboard = anon_make_keyboard(active=True)
    elif anon_queued(user_id):
        keyboard = anon_make_keyboard(searching=True)
    else:
        keyboard = anon_make_keyboard()

    text = anon_menu_text(user_id)
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    else:
        await update.message.reply_text(text, reply_markup=keyboard)

async def anon_end_chat(context, user_id: int, notify_partner=True):
    partner = anon_partner.pop(user_id, None)
    anon_remove_from_queue(user_id)

    if partner is not None:
        anon_partner.pop(partner, None)
        anon_remove_from_queue(partner)
        db.execute("DELETE FROM anon_pairs WHERE user_id IN (?, ?)", (user_id, partner))
        db.commit()

        if notify_partner:
            try:
                await context.bot.send_message(
                    chat_id=partner,
                    text="🔓 طرف مقابل چت ناشناس را ترک کرد.",
                    reply_markup=anon_make_keyboard(),
                    protect_content=True,
                )
            except Exception:
                pass
    return partner

async def anon_relay_text(update, context):
    user_id = update.effective_user.id
    if anon_in_pair(user_id):
        partner = anon_partner.get(user_id)
        if not partner:
            await anon_end_chat(context, user_id, notify_partner=False)
            return False
        try:
            await context.bot.send_message(
                chat_id=partner,
                text=update.message.text,
                protect_content=True,
            )
            await update.message.reply_text("✅ فرستاده شد.", reply_markup=anon_make_keyboard(active=True))
        except Exception:
            await update.message.reply_text("❌ ارسال پیام ممکن نشد.", reply_markup=anon_make_keyboard(active=True))
        return True

    if anon_queued(user_id):
        await update.message.reply_text(
            "🔍 هنوز در صف جستجو هستی...",
            reply_markup=anon_make_keyboard(searching=True),
        )
        return True

    return False

async def anon_relay_media(update, context):
    user_id = update.effective_user.id
    if anon_in_pair(user_id):
        partner = anon_partner.get(user_id)
        if not partner:
            await anon_end_chat(context, user_id, notify_partner=False)
            return False
        try:
            if update.message.photo:
                caption = update.message.caption or None
                await context.bot.send_photo(
                    chat_id=partner,
                    photo=update.message.photo[-1].file_id,
                    caption=caption,
                    protect_content=True,
                )
            elif update.message.voice:
                await context.bot.send_voice(
                    chat_id=partner,
                    voice=update.message.voice.file_id,
                    protect_content=True,
                )
            elif update.message.audio:
                await context.bot.send_audio(
                    chat_id=partner,
                    audio=update.message.audio.file_id,
                    protect_content=True,
                )
            elif update.message.video:
                await context.bot.send_video(
                    chat_id=partner,
                    video=update.message.video.file_id,
                    caption=update.message.caption or None,
                    protect_content=True,
                )
            await update.message.reply_text("✅ فرستاده شد.", reply_markup=anon_make_keyboard(active=True))
        except Exception:
            await update.message.reply_text("❌ ارسال این فایل ممکن نشد.", reply_markup=anon_make_keyboard(active=True))
        return True

    if anon_queued(user_id):
        await update.message.reply_text(
            "🔍 هنوز در صف جستجو هستی...",
            reply_markup=anon_make_keyboard(searching=True),
        )
        return True

    return False

# =========================================================
# AI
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
# MENU ACTIONS
# =========================================================

async def start_ai(update, context):
    user_id = update.effective_user.id
    ai_mode.add(user_id)
    if update.callback_query:
        await update.callback_query.edit_message_text(
            "🤖 AI MODE ACTIVATED!\n\nهرچی می‌خوای بپرس 😎",
            reply_markup=ai_exit_keyboard(),
        )
    else:
        await update.message.reply_text(
            "🤖 AI MODE ACTIVATED!\n\nهرچی می‌خوای بپرس 😎",
            reply_markup=ai_exit_keyboard(),
        )

async def ask_ai(update, context):
    user_id = update.effective_user.id
    text = update.message.text

    if not client:
        await update.message.reply_text("❌ GROQ_API_KEY تنظیم نشده.")
        return

    if has_insult(text):
        await report_insult(update, text)

    memory[user_id].append({"role": "user", "content": text})
    messages = [{"role": "system", "content": ai_system_prompt(user_id)}]
    messages.extend(list(memory[user_id]))

    try:
        await update.message.chat.send_action(ChatAction.TYPING)
        result = await asyncio.to_thread(
            client.chat.completions.create,
            model="llama-3.1-8b-instant",
            messages=messages,
            temperature=0.85,
            max_tokens=1400,
        )
        answer = result.choices[0].message.content or "🤖 مغزم رفت مرخصی 😂"
        memory[user_id].append({"role": "assistant", "content": answer})
        await update.message.reply_text(
            answer,
            reply_markup=ai_exit_keyboard(),
        )
    except Exception:
        log.exception("AI ERROR")
        await update.message.reply_text("❌ سرویس AI فعلاً مشکل داره.")

async def music(update, context):
    user_id = update.effective_user.id
    waiting_music.add(user_id)
    text = (
        "🎵 اسم آهنگ یا خواننده رو بفرست.\n\n"
        "یا فایل صوتی / ویس / ویدئو بفرست تا با AUDD بررسیش کنم."
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=submenu_back_keyboard())

async def movie(update, context):
    user_id = update.effective_user.id
    waiting_movie.add(user_id)
    text = "🎬 اسم فیلم یا سریال رو بفرست.\n\nفارسی یا انگلیسی فرقی نداره."
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=submenu_back_keyboard())

def clean_html(text):
    return re.sub(r"<[^>]+>", "", text or "").strip()

async def photo(update, context):
    user_id = update.effective_user.id
    text = "🖼️ Photo Tools\n\nیکی از گزینه‌ها را انتخاب کن:"
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=photo_tools_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=photo_tools_keyboard())

async def enhance_photo(update, context):
    if not HF_TOKEN:
        await update.message.reply_text("❌ HF_TOKEN تنظیم نشده.")
        return
    user_id = update.effective_user.id
    waiting_photo_enhance.add(user_id)
    text = "🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم."
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=submenu_back_keyboard())

async def photo_profile_mode(update, context):
    user_id = update.effective_user.id
    profile_edit_state[user_id] = "photo"
    text = "🖼️ عکس جدید پروفایل رو بفرست."
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=profile_edit_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=profile_edit_keyboard())

async def do_enhance_photo(update, context):
    if not HF_TOKEN:
        await update.message.reply_text("❌ HF_TOKEN تنظیم نشده.")
        return

    user_id = update.effective_user.id
    input_path = None
    output_path = None

    try:
        photo_file = update.message.photo[-1]
        telegram_file = await context.bot.get_file(photo_file.file_id)

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as temp:
            input_path = temp.name

        await telegram_file.download_to_drive(input_path)

        with open(input_path, "rb") as image_file:
            image_bytes = image_file.read()

        model_url = "https://api-inference.huggingface.co/models/caidas/swin2SR-classical-sr-x2-64"
        response = requests.post(
            model_url,
            headers={"Authorization": f"Bearer {HF_TOKEN}"},
            data=image_bytes,
            timeout=120,
        )

        if response.status_code != 200:
            await update.message.reply_text("❌ سرویس افزایش کیفیت عکس فعلاً پاسخ نداد.")
            return

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as output:
            output_path = output.name
            output.write(response.content)

        with open(output_path, "rb") as enhanced:
            await update.message.reply_photo(
                photo=enhanced,
                caption="✨ کیفیت عکس افزایش پیدا کرد.",
                reply_markup=main_inline_keyboard(user_id),
            )
    except Exception:
        log.exception("IMAGE ERROR")
        await update.message.reply_text("❌ خطا هنگام افزایش کیفیت عکس.")
    finally:
        if input_path and os.path.exists(input_path):
            os.unlink(input_path)
        if output_path and os.path.exists(output_path):
            os.unlink(output_path)

async def profile(update, context):
    user_id = update.effective_user.id
    if update.callback_query:
        await show_profile_card(update, context)
    else:
        await show_profile_card(update, context)

async def show_profile_card(update, context):
    user = update.effective_user
    user_id = user.id
    ensure_current_user(user_id, user.username or "", user.first_name or "")
    row = get_user(user_id)
    photo = row["photo_file_id"] or PROFILE_PLACEHOLDER
    caption = profile_caption(row, user)

    if update.callback_query:
        q = update.callback_query
        try:
            await q.message.delete()
        except Exception:
            pass
        await context.bot.send_photo(
            chat_id=q.message.chat.id,
            photo=photo,
            caption=caption,
            reply_markup=profile_card_keyboard(),
        )
    else:
        await context.bot.send_photo(
            chat_id=update.effective_chat.id,
            photo=photo,
            caption=caption,
            reply_markup=profile_card_keyboard(),
        )

async def send_profile_edit_menu(update, context):
    query = update.callback_query
    await query.edit_message_caption(
        caption=(
            "✏️ ویرایش اطلاعات\n\n"
            "یکی از این موارد را انتخاب کن:\n"
            "🎂 سن\n"
            "📝 بیو\n"
            "❤️ علایق\n"
            "🖼️ تغییر عکس"
        ),
        reply_markup=profile_edit_keyboard(),
    )

async def handle_profile_callback(update, context):
    query = update.callback_query
    user_id = query.from_user.id
    data = query.data

    await query.answer()

    if data == "profile:edit":
        await send_profile_edit_menu(update, context)
        return

    if data == "profile:age":
        profile_edit_state[user_id] = "age"
        await query.edit_message_caption(
            caption="🎂 سن جدیدت رو بفرست.",
            reply_markup=profile_edit_keyboard(),
        )
        return

    if data == "profile:bio":
        profile_edit_state[user_id] = "bio"
        await query.edit_message_caption(
            caption="📝 بیوی جدیدت رو بفرست.",
            reply_markup=profile_edit_keyboard(),
        )
        return

    if data == "profile:interests":
        profile_edit_state[user_id] = "interests"
        await query.edit_message_caption(
            caption="❤️ علایقت رو بفرست.",
            reply_markup=profile_edit_keyboard(),
        )
        return

    if data == "profile:photo":
        profile_edit_state[user_id] = "photo"
        await query.edit_message_text(
            "🖼️ عکس جدید پروفایل رو بفرست.",
            reply_markup=profile_edit_keyboard(),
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
            await update.message.reply_text("فقط عدد بفرست.")
            return True
        set_profile_field(user_id, "age", int(text))
        profile_edit_state.pop(user_id, None)
        await update.message.reply_text("🎂 سن ذخیره شد.")
        await show_profile_card(update, context)
        return True

    if mode == "bio":
        set_profile_field(user_id, "bio", text)
        profile_edit_state.pop(user_id, None)
        await update.message.reply_text("📝 بیو ذخیره شد.")
        await show_profile_card(update, context)
        return True

    if mode == "interests":
        set_profile_field(user_id, "interests", text)
        profile_edit_state.pop(user_id, None)
        await update.message.reply_text("❤️ علایق ذخیره شد.")
        await show_profile_card(update, context)
        return True

    return False

async def handle_profile_photo(update, context):
    user_id = update.effective_user.id
    mode = profile_edit_state.get(user_id)
    if mode != "photo":
        return False

    if not update.message.photo:
        return True

    file_id = update.message.photo[-1].file_id
    set_profile_field(user_id, "photo_file_id", file_id)
    profile_edit_state.pop(user_id, None)

    await update.message.reply_text("🖼️ عکس پروفایل ذخیره شد.")
    await show_profile_card(update, context)
    return True

async def dice_game(update, context):
    user_id = update.effective_user.id
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🎲 پرتاب تاس", callback_data="roll_dice")],
        [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
    ])
    text = (
        "🎲 DICE RUSH\n\n"
        "روی دکمه بزن و تاس رو بنداز!\n\n"
        "🎯 اگر ۶ بیاد:\n"
        "⭐ +10 امتیاز\n"
        "🏅 +25 XP\n\n"
        "بقیه عددها:\n"
        "🏅 +1 XP"
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    else:
        await update.message.reply_text(text, reply_markup=keyboard)

async def roll_dice(update, context):
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id
    ensure_current_user(user_id, query.from_user.username or "", query.from_user.first_name or "")

    try:
        dice_msg = await query.message.chat.send_dice(emoji="🎲")
        value = dice_msg.dice.value
    except Exception:
        value = random.randint(1, 6)

    if value == 6:
        add_dice_score(user_id, score_delta=10, weekly_delta=10, xp_delta=25, six_hit=True)
        text = "🎉 شیششششش!\n\n⭐ +10 امتیاز\n🏅 +25 XP\n🔥 Streak +1"
    else:
        add_dice_score(user_id, score_delta=0, weekly_delta=0, xp_delta=1, six_hit=False)
        text = f"🎲 عدد {value} اومد!\n\n🏅 +1 XP"

    await query.message.reply_text(
        text,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🎲 دوباره", callback_data="roll_dice")],
            [InlineKeyboardButton("🏆 لیگ هفتگی", callback_data="menu:league")],
            [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")],
        ]),
    )

async def league(update, context):
    normalize_weekly_scores()
    cur = db.execute("""
        SELECT username, first_name, weekly_points, level
        FROM users
        ORDER BY weekly_points DESC, xp DESC
        LIMIT 10
    """)
    rows = cur.fetchall()
    if not rows:
        text = "🏆 هنوز کسی امتیاز نگرفته."
    else:
        medals = ["🥇", "🥈", "🥉"]
        lines = ["🏆 WEEKLY LEAGUE", ""]
        for i, row in enumerate(rows):
            name = row["username"] or row["first_name"] or "Player"
            prefix = medals[i] if i < 3 else f"{i+1}."
            lines.append(f"{prefix} {name} — {row['weekly_points']} XP")
        lines += ["", "🎁 رتبه‌های اول تا سوم مشخص می‌شن."]
        text = "\n".join(lines)

    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]])
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    else:
        await update.message.reply_text(text, reply_markup=keyboard)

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
    user_id = update.effective_user.id
    text = (
        "🧠 SMART TOOLS\n\n"
        "📝 خلاصه‌سازی\n"
        "🌍 ترجمه\n"
        "💻 برنامه‌نویسی\n"
        "📚 کمک درسی\n"
        "🧮 حل مسئله\n"
        "💡 ایده‌پردازی\n"
        "✍️ نوشتن\n\n"
        "برای استفاده، AI Chat رو فعال کن."
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=submenu_back_keyboard())

async def link(update, context):
    user_id = update.effective_user.id
    text = (
        "🔗 LINK TOOLS\n\n"
        "لینک بفرست و از AI بخواه:\n\n"
        "📝 خلاصه کن\n"
        "🔎 تحلیل کن\n"
        "🌍 ترجمه کن\n"
        "📚 توضیح بده"
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=submenu_back_keyboard())

async def settings(update, context):
    user_id = update.effective_user.id
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🌍 Language", callback_data="menu:language"), InlineKeyboardButton("👤 Profile", callback_data="menu:profile")],
        [InlineKeyboardButton("🔒 Private", callback_data="menu:private"), InlineKeyboardButton("🕵️ Anonymous", callback_data="menu:anon")],
        [InlineKeyboardButton("⬅️ Main", callback_data="menu:main")],
    ])
    text = "⚙️ Settings\n\nاز اینجا زبان، پروفایل، Anonymous و Private Mode رو مدیریت کن."
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=keyboard)
    else:
        await update.message.reply_text(text, reply_markup=keyboard)

async def about(update, context):
    user_id = update.effective_user.id
    text = (
        "✨ NEXORA AI ✨\n\n"
        "🤖 Groq AI\n"
        "🎵 AUDD Music Recognition\n"
        "🖼️ Hugging Face Image Enhancement\n"
        "🎬 TVmaze Search\n"
        "🎲 Dice Rush\n"
        "🏆 Weekly League\n"
        "🕵️ Anonymous Chat\n"
        "🌍 Multi-language\n"
        "🔒 Private Mode\n"
        "👤 Profile Cards\n"
        "✏️ Editable profile info"
    )
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=submenu_back_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=submenu_back_keyboard())

async def change_language(update, context):
    text = "🌍 زبان رو انتخاب کن:"
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=language_inline_keyboard())
    else:
        await update.message.reply_text(text, reply_markup=language_inline_keyboard())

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

async def anonymous_menu(update, context):
    user_id = update.effective_user.id
    if anon_in_pair(user_id):
        kb = anon_make_keyboard(active=True)
    elif anon_queued(user_id):
        kb = anon_make_keyboard(searching=True)
    else:
        kb = anon_make_keyboard()
    text = anon_menu_text(user_id)
    if update.callback_query:
        await update.callback_query.edit_message_text(text, reply_markup=kb)
    else:
        await update.message.reply_text(text, reply_markup=kb)

# =========================================================
# SEARCH / API FEATURES
# =========================================================

async def search_music_text(update, context):
    user_id = update.effective_user.id
    query = update.message.text.strip()
    waiting_music.discard(user_id)
    await update.message.reply_text(
        f"🎵 Music Search\n\n🔎 {query}\n\nبرای تشخیص از روی فایل صوتی، فایل رو همین‌جا بفرست.",
        reply_markup=main_inline_keyboard(user_id),
    )

async def recognize_music(update, context):
    if not AUDD_API_TOKEN:
        await update.message.reply_text("❌ AUDD API تنظیم نشده.")
        return

    message = update.message
    file_id = None

    if message.audio:
        file_id = message.audio.file_id
    elif message.voice:
        file_id = message.voice.file_id
    elif message.video:
        file_id = message.video.file_id

    if not file_id:
        return

    temp_path = None
    try:
        telegram_file = await context.bot.get_file(file_id)
        with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as temp:
            temp_path = temp.name

        await telegram_file.download_to_drive(temp_path)

        with open(temp_path, "rb") as audio_file:
            response = requests.post(
                "https://api.audd.io/",
                data={
                    "api_token": AUDD_API_TOKEN,
                    "return": "apple_music,spotify",
                },
                files={"file": audio_file},
                timeout=60,
            )

        data = response.json()
        result = data.get("result")

        if not result:
            await message.reply_text("❌ نتونستم آهنگ رو تشخیص بدم 😕")
            return

        title = result.get("title", "Unknown")
        artist = result.get("artist", "Unknown")
        album = result.get("album", "Unknown")
        release_date = result.get("release_date", "Unknown")

        text = (
            f"🎵 آهنگ پیدا شد!\n\n"
            f"🎼 Title:\n{title}\n\n"
            f"👤 Artist:\n{artist}\n\n"
            f"💿 Album:\n{album}\n\n"
            f"📅 Release:\n{release_date}"
        )
        await message.reply_text(text, reply_markup=main_inline_keyboard(message.chat.id))
    except Exception:
        log.exception("AUDD ERROR")
        await message.reply_text("❌ خطا هنگام تشخیص آهنگ.")
    finally:
        if temp_path and os.path.exists(temp_path):
            os.unlink(temp_path)

async def search_movie(update, context):
    user_id = update.effective_user.id
    query = update.message.text.strip()
    waiting_movie.discard(user_id)

    try:
        search_query = query
        if client:
            try:
                tr = await asyncio.to_thread(
                    client.chat.completions.create,
                    model="llama-3.1-8b-instant",
                    messages=[
                        {
                            "role": "system",
                            "content": "Convert this movie/series title to the most likely English title. Return ONLY the title.",
                        },
                        {"role": "user", "content": query},
                    ],
                    temperature=0,
                    max_tokens=40,
                )
                translated = (tr.choices[0].message.content or "").strip()
                if translated:
                    search_query = translated
            except Exception:
                pass

        response = requests.get(
            "https://api.tvmaze.com/search/shows",
            params={"q": search_query},
            timeout=10,
        )
        results = response.json()

        if not results:
            response = requests.get(
                "https://api.tvmaze.com/search/shows",
                params={"q": query},
                timeout=10,
            )
            results = response.json()

        if not results:
            await update.message.reply_text("❌ چیزی پیدا نشد.", reply_markup=main_inline_keyboard(user_id))
            return

        show = results[0]["show"]
        name = show.get("name", "Unknown")
        rating = (show.get("rating") or {}).get("average") or "N/A"
        genres = ", ".join(show.get("genres") or []) or "N/A"
        language = show.get("language") or "N/A"
        summary = clean_html(show.get("summary") or "No summary.")
        image = (show.get("image") or {}).get("original")

        result_text = (
            f"🎬 {name}\n\n"
            f"⭐ Rating: {rating}\n"
            f"🌍 Language: {language}\n"
            f"📅 Premiered: {show.get('premiered') or 'N/A'}\n"
            f"🎭 Genres: {genres}\n\n"
            f"📝 Summary:\n{summary}"
        )

        if image:
            await update.message.reply_photo(
                photo=image,
                caption=result_text[:1024],
                reply_markup=main_inline_keyboard(user_id),
            )
        else:
            await update.message.reply_text(result_text, reply_markup=main_inline_keyboard(user_id))
    except Exception:
        log.exception("MOVIE ERROR")
        await update.message.reply_text("❌ خطا در جستجوی فیلم.", reply_markup=main_inline_keyboard(user_id))

async def photo_tools_page(update, context):
    await photo(update, context)

async def handle_photo_selection(update, context):
    user_id = update.effective_user.id
    waiting_photo_enhance.add(user_id)
    if update.callback_query:
        await update.callback_query.edit_message_text(
            "🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم.",
            reply_markup=submenu_back_keyboard(),
        )
    else:
        await update.message.reply_text(
            "🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم.",
            reply_markup=submenu_back_keyboard(),
        )

async def do_enhance_photo(update, context):
    if not HF_TOKEN:
        await update.message.reply_text("❌ HF_TOKEN تنظیم نشده.")
        return

    user_id = update.effective_user.id
    input_path = None
    output_path = None

    try:
        photo_file = update.message.photo[-1]
        telegram_file = await context.bot.get_file(photo_file.file_id)

        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as temp:
            input_path = temp.name

        await telegram_file.download_to_drive(input_path)

        with open(input_path, "rb") as image_file:
            image_bytes = image_file.read()

        model_url = "https://api-inference.huggingface.co/models/caidas/swin2SR-classical-sr-x2-64"
        response = requests.post(
            model_url,
            headers={"Authorization": f"Bearer {HF_TOKEN}"},
            data=image_bytes,
            timeout=120,
        )

        if response.status_code != 200:
            await update.message.reply_text("❌ سرویس افزایش کیفیت عکس فعلاً پاسخ نداد.")
            return

        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as output:
            output_path = output.name
            output.write(response.content)

        with open(output_path, "rb") as enhanced:
            await update.message.reply_photo(
                photo=enhanced,
                caption="✨ کیفیت عکس افزایش پیدا کرد.",
                reply_markup=main_inline_keyboard(user_id),
            )
    except Exception:
        log.exception("IMAGE ERROR")
        await update.message.reply_text("❌ خطا هنگام افزایش کیفیت عکس.")
    finally:
        if input_path and os.path.exists(input_path):
            os.unlink(input_path)
        if output_path and os.path.exists(output_path):
            os.unlink(output_path)

# =========================================================
# MAIN MENU / PROFILE
# =========================================================

async def show_profile_card(update, context):
    user = update.effective_user
    user_id = user.id
    ensure_current_user(user_id, user.username or "", user.first_name or "")
    row = get_user(user_id)
    photo = row["photo_file_id"] or PROFILE_PLACEHOLDER
    caption = profile_caption(row, user)

    if update.callback_query:
        q = update.callback_query
        try:
            await q.message.delete()
        except Exception:
            pass
        await context.bot.send_photo(
            chat_id=q.message.chat.id,
            photo=photo,
            caption=caption,
            reply_markup=profile_card_keyboard(),
        )
    else:
        await context.bot.send_photo(
            chat_id=update.effective_chat.id,
            photo=photo,
            caption=caption,
            reply_markup=profile_card_keyboard(),
        )

# =========================================================
# START / WELCOME
# =========================================================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    ensure_current_user(user.id, user.username or "", user.first_name or "")
    row = get_user(user.id)

    if not row["language_set"] or not row["language"]:
        await update.message.reply_text(
            "✨ Welcome to NEXORA! 🤖🔥\n\n🌍 Please choose your language:",
            reply_markup=language_inline_keyboard(),
        )
        return

    await show_main_menu(update, context)

async def welcome(update, context=None):
    await show_main_menu(update, context)

# =========================================================
# CALLBACK ROUTER
# =========================================================

async def callback_handler(update, context):
    query = update.callback_query
    data = query.data
    user = query.from_user
    user_id = user.id

    ensure_current_user(user_id, user.username or "", user.first_name or "")
    await query.answer()

    if data.startswith("lang:"):
        lang = data.split(":", 1)[1]
        set_language(user_id, lang)
        await query.edit_message_text(
            main_text(user_id),
            reply_markup=main_inline_keyboard(user_id),
        )
        return

    if data == "menu:main":
        await show_main_menu(update, context)
        return

    if data == "menu:ai":
        if user_id in ai_mode:
            ai_mode.discard(user_id)
            await query.edit_message_text(main_text(user_id), reply_markup=main_inline_keyboard(user_id))
        else:
            ai_mode.add(user_id)
            await query.edit_message_text("🤖 AI MODE ACTIVATED!\n\nهرچی می‌خوای بپرس 😎", reply_markup=ai_exit_keyboard())
        return

    if data == "menu:tools":
        await smart_tools(update, context)
        return

    if data == "menu:music":
        await music(update, context)
        return

    if data == "menu:movie":
        await movie(update, context)
        return

    if data == "menu:photo":
        await photo_tools_page(update, context)
        return

    if data == "menu:profile":
        await show_profile_card(update, context)
        return

    if data == "menu:dice":
        await dice_game(update, context)
        return

    if data == "menu:league":
        await league(update, context)
        return

    if data == "menu:private":
        await private_chat(update, context)
        return

    if data == "menu:anon":
        await anonymous_menu(update, context)
        return

    if data == "menu:language":
        await change_language(update, context)
        return

    if data == "menu:settings":
        await settings(update, context)
        return

    if data == "menu:about":
        await about(update, context)
        return

    if data == "menu:restart":
        await restart(update, context)
        return

    if data == "photo:enhance":
        waiting_photo_enhance.add(user_id)
        await query.edit_message_text(
            "🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم.",
            reply_markup=submenu_back_keyboard(),
        )
        return

    if data == "photo:profile":
        profile_edit_state[user_id] = "photo"
        await query.edit_message_text(
            "🖼️ عکس جدید پروفایل رو بفرست.",
            reply_markup=profile_edit_keyboard(),
        )
        return

    if data in ("profile:edit", "profile:age", "profile:bio", "profile:interests"):
        await handle_profile_callback(update, context)
        return

    # Anonymous chat
    if data == "anon:search":
        if anon_in_pair(user_id):
            await query.edit_message_text(
                "✅ تو الان در چت ناشناس هستی.",
                reply_markup=anon_make_keyboard(active=True),
            )
            return
        if not anon_queued(user_id):
            anon_add_to_queue(user_id)
        await query.edit_message_text(
            "🔍 در حال جستجوی نفر ناشناس...\n\n"
            "اگر خواستی نفر بعدی یا پایان چت را بزن.",
            reply_markup=anon_make_keyboard(searching=True),
        )
        await anon_try_match(context)
        return

    if data == "anon:stop":
        await anon_end_chat(context, user_id, notify_partner=True)
        await query.edit_message_text(
            "❌ چت ناشناس پایان یافت.",
            reply_markup=main_inline_keyboard(user_id),
        )
        return

    if data == "anon:next":
        await anon_end_chat(context, user_id, notify_partner=True)
        anon_add_to_queue(user_id)
        await query.edit_message_text(
            "⏭️ نفر بعدی...\n\n"
            "دارم یک نفر جدید پیدا می‌کنم.",
            reply_markup=anon_make_keyboard(searching=True),
        )
        await anon_try_match(context)
        return

    if data == "anon:report":
        partner = anon_partner.get(user_id)
        if partner and ADMIN_ID:
            try:
                await context.bot.send_message(
                    chat_id=ADMIN_ID,
                    text=(
                        "🚨 Anonymous Chat Report\n\n"
                        f"User: {user_id}\n"
                        f"Partner: {partner}\n"
                    ),
                )
            except Exception:
                pass
            await query.edit_message_text(
                "🚨 گزارش ثبت شد.",
                reply_markup=anon_make_keyboard(active=True),
            )
        else:
            await query.edit_message_text(
                "ℹ️ فعلاً مچی نداری که گزارشش کنی.",
                reply_markup=anon_make_keyboard(searching=anon_queued(user_id)),
            )
        return

    if data == "roll_dice":
        await roll_dice(update, context)
        return

# =========================================================
# TEXT HANDLERS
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

    if text in LANGUAGES:
        set_language(user_id, LANGUAGES[text])
        await show_main_menu(update, context)
        return

    if user_id in waiting_movie:
        await search_movie(update, context)
        return

    if user_id in waiting_music:
        await search_music_text(update, context)
        return

    if text == t(user_id, "ai"):
        await start_ai(update, context)
        return

    if text == t(user_id, "tools"):
        await smart_tools(update, context)
        return

    if text == t(user_id, "music"):
        await music(update, context)
        return

    if text == t(user_id, "movie"):
        await movie(update, context)
        return

    if text == t(user_id, "photo"):
        await photo_tools_page(update, context)
        return

    if text == t(user_id, "profile"):
        await show_profile_card(update, context)
        return

    if text == t(user_id, "game"):
        await dice_game(update, context)
        return

    if text == t(user_id, "league"):
        await league(update, context)
        return

    if text == t(user_id, "private"):
        await private_chat(update, context)
        return

    if text == t(user_id, "anon"):
        await anonymous_menu(update, context)
        return

    if text == t(user_id, "language"):
        await change_language(update, context)
        return

    if text == t(user_id, "settings"):
        await settings(update, context)
        return

    if text == t(user_id, "about"):
        await about(update, context)
        return

    if text == t(user_id, "restart"):
        await restart(update, context)
        return

    if user_id in ai_mode:
        await ask_ai(update, context)
        return

    await update.message.reply_text(
        "👇 از منوی اصلی یکی رو انتخاب کن.",
        reply_markup=main_inline_keyboard(user_id),
    )

async def handle_media(update, context):
    user = update.effective_user
    ensure_current_user(user.id, user.username or "", user.first_name or "")
    user_id = user.id

    if await handle_profile_photo(update, context):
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

    if update.message.photo and user_id in waiting_photo_enhance:
        await do_enhance_photo(update, context)
        return

# =========================================================
# ANON BUTTON ACTIONS
# =========================================================

async def anon_status_menu(update, context):
    await anonymous_menu(update, context)

# =========================================================
# RUN
# =========================================================

def main():
    init_db()
    load_anon_state()

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CallbackQueryHandler(callback_handler))
    app.add_handler(MessageHandler(filters.PHOTO | filters.AUDIO | filters.VOICE | filters.VIDEO, handle_media))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

    print("🤖 NEXORA is running...")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
