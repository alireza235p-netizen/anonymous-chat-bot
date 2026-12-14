import os
import re
import time
import html
import math
import sqlite3
import logging
import asyncio
import json
import urllib.request
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Optional, List, Dict, Tuple

from telegram import (
    Update, ReplyKeyboardMarkup, KeyboardButton,
    InlineKeyboardButton, InlineKeyboardMarkup,
    InputMediaPhoto, InputMediaVideo
)
from telegram.constants import ChatType, ParseMode
from telegram.error import TelegramError, Forbidden, BadRequest
from telegram.ext import (
    Application, CommandHandler, MessageHandler,
    CallbackQueryHandler, ContextTypes, filters,
    ConversationHandler
)

# =====================================================
# CONFIG
# =====================================================

TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {
    int(x) for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip().isdigit()
}

# کانال‌های اجباری
REQUIRED_CHANNELS = [
    {"id": "@Nexorabot1", "url": "https://t.me/Nexorabot1", "title": "کانال اصلی نکسورا"},
    {"id": "@Shvaliye_musical", "url": "https://t.me/Shvaliye_musical", "title": "شوالیه موزیکال"},
]

# برای سازگاری با کدهای قبلی
CHANNEL = "@Nexorabot1"
CHANNEL_URL = "https://t.me/Nexorabot1"
CHANNEL_ID = "@Nexorabot1"

# مالک ربات (فقط این کاربر پنل ادمین می‌بینه)
OWNER_USERNAME = "Zarivox"
OWNER_IDS = {6316281246}  # آیدی عددی مالک ربات؛ دریافت رسیدها فقط برای مالک

DB_PATH = os.getenv("DB_PATH", "nexora.db")

# پرداخت کارت‌به‌کارت؛ اعتبار الماس فقط پس از تأیید مدیر افزوده می‌شود.
PAYMENT_CARD = "6219861465892551"
PAYMENT_CARDHOLDER = "علیرضا درخشنده"
COIN_PACKAGES = {
    "320": {"coins": 320, "price": 240000, "title": "💎 ۳۲۰ الماس"},
    "540": {"coins": 540, "price": 380000, "title": "💎 ۵۴۰ الماس"},
    "1500": {"coins": 1500, "price": 560000, "title": "✨ ۱۵۰۰ الماس"},
    "2800": {"coins": 2800, "price": 800000, "title": "💎 ۲۸۰۰ الماس"},
    "6800": {"coins": 6800, "price": 1500000, "title": "👑 ۶۸۰۰ الماس VIP"},
}

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
log = logging.getLogger("NEXORA")

# استان‌های ایران
PROVINCES = [
    "آذربایجان شرقی", "آذربایجان غربی", "اردبیل", "اصفهان", "البرز",
    "ایلام", "بوشهر", "تهران", "چهارمحال و بختیاری", "خراسان جنوبی",
    "خراسان رضوی", "خراسان شمالی", "خوزستان", "زنجان", "سمنان",
    "سیستان و بلوچستان", "فارس", "قزوین", "قم", "کردستان",
    "کرمان", "کرمانشاه", "کهگیلویه و بویراحمد", "گلستان", "گیلان",
    "لرستان", "مازندران", "مرکزی", "هرمزگان", "همدان", "یزد"
]

# شهرهای اصلی هر استان
CITIES: Dict[str, List[str]] = {
    "تهران": ["تهران", "شهریار", "اسلامشهر", "ری", "پردیس", "دماوند", "فیروزکوه", "رباط‌کریم", "ورامین"],
    "اصفهان": ["اصفهان", "کاشان", "نجف‌آباد", "خمینی‌شهر", "شاهین‌شهر", "فلاورجان", "مبارکه"],
    "فارس": ["شیراز", "مرودشت", "جهرم", "فسا", "کازرون", "لار", "داراب"],
    "خراسان رضوی": ["مشهد", "نیشابور", "سبزوار", "تربت حیدریه", "قوچان", "کاشمر", "تربت جام"],
    "آذربایجان شرقی": ["تبریز", "مراغه", "مرند", "میانه", "اهر", "سراب"],
    "آذربایجان غربی": ["ارومیه", "خوی", "مهاباد", "بوکان", "میاندوآب", "سلماس"],
    "مازندران": ["ساری", "بابل", "آمل", "قائم‌شهر", "نوشهر", "چالوس", "بهشهر"],
    "گیلان": ["رشت", "انزلی", "لاهیجان", "آستارا", "رودسر", "فومن"],
    "خوزستان": ["اهواز", "آبادان", "خرمشهر", "دزفول", "ماهشهر", "اندیمشک", "بهبهان"],
    "البرز": ["کرج", "فردیس", "نظرآباد", "ساوجبلاغ", "هشتگرد", "طالقان"],
    "اردبیل": ["اردبیل", "پارس‌آباد", "مشگین‌شهر", "خلخال", "گرمی"],
    "ایلام": ["ایلام", "دهلران", "آبدانان", "ایوان", "مهران"],
    "بوشهر": ["بوشهر", "برازجان", "گناوه", "کنگان", "عسلویه"],
    "چهارمحال و بختیاری": ["شهرکرد", "بروجن", "فارسان", "لردگان", "کیان"],
    "خراسان جنوبی": ["بیرجند", "قائن", "فردوس", "طبس", "نهبندان"],
    "خراسان شمالی": ["بجنورد", "شیروان", "اسفراین", "جاجرم"],
    "زنجان": ["زنجان", "ابهر", "خرمدره", "قیدار"],
    "سمنان": ["سمنان", "شاهرود", "دامغان", "گرمسار"],
    "سیستان و بلوچستان": ["زاهدان", "چابهار", "ایرانشهر", "زابل", "سراوان"],
    "قزوین": ["قزوین", "تاکستان", "آبیک", "بوئین‌زهرا"],
    "قم": ["قم"],
    "کردستان": ["سنندج", "سقز", "بانه", "مریوان", "قروه"],
    "کرمان": ["کرمان", "رفسنجان", "سیرجان", "جیرفت", "بم"],
    "کرمانشاه": ["کرمانشاه", "اسلام‌آباد غرب", "سنقر", "کنگاور", "هرسین"],
    "کهگیلویه و بویراحمد": ["یاسوج", "دوگنبدان", "دهدشت", "لیکک"],
    "گلستان": ["گرگان", "گنبد کاووس", "علی‌آباد", "آق‌قلا", "بندر ترکمن"],
    "لرستان": ["خرم‌آباد", "بروجرد", "دورود", "الیگودرز", "کوهدشت"],
    "مرکزی": ["اراک", "ساوه", "خمین", "محلات", "دلیجان"],
    "هرمزگان": ["بندرعباس", "قشم", "کیش", "میناب", "بندر لنگه"],
    "همدان": ["همدان", "ملایر", "نهاوند", "اسدآباد", "تویسرکان"],
    "یزد": ["یزد", "میبد", "اردکان", "بافق", "مهریز"],
}


# دریافت خودکار فهرست کامل شهرها (۱۶۷۲ رکورد) و استان‌ها از داده عمومی؛
# در صورت قطع اینترنت، فهرست داخلی CITIES به‌عنوان پشتیبان استفاده می‌شود.
CITY_DATA_CACHE = Path("iran_cities_cache.json")
PROVINCE_DATA_CACHE = Path("iran_provinces_cache.json")
CITY_DATA_URL = "https://raw.githubusercontent.com/sajaddp/list-of-cities-in-Iran/main/dist/json/cities.json"
PROVINCE_DATA_URL = "https://raw.githubusercontent.com/sajaddp/list-of-cities-in-Iran/main/dist/json/provinces.json"

def load_full_city_data():
    global CITIES
    try:
        def load_or_fetch(path, url):
            if path.exists(): return json.loads(path.read_text(encoding="utf-8"))
            req=urllib.request.Request(url,headers={"User-Agent":"NEXORA-Bot/1.0"})
            with urllib.request.urlopen(req,timeout=8) as response: data=json.loads(response.read().decode("utf-8"))
            path.write_text(json.dumps(data,ensure_ascii=False),encoding="utf-8")
            return data
        provinces=load_or_fetch(PROVINCE_DATA_CACHE,PROVINCE_DATA_URL)
        cities=load_or_fetch(CITY_DATA_CACHE,CITY_DATA_URL)
        pmap={int(x["id"]):x["name"] for x in provinces}
        grouped={}
        for c in cities:
            pname=pmap.get(int(c.get("province_id",-1)))
            if pname: grouped.setdefault(pname,[]).append(c["name"])
        if grouped: CITIES={k:sorted(set(v)) for k,v in grouped.items()}
    except Exception as exc:
        log.warning("Full city dataset unavailable; using built-in fallback: %s",exc)

# =====================================================
# DATABASE
# =====================================================

def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    return con


def init_db():
    load_full_city_data()
    with db() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript("""
        CREATE TABLE IF NOT EXISTS users(
            uid INTEGER PRIMARY KEY,
            gender TEXT DEFAULT '',           -- boy / girl
            age_group TEXT DEFAULT '',
            accepted INTEGER DEFAULT 0,
            banned INTEGER DEFAULT 0,
            name TEXT DEFAULT '',
            bio TEXT DEFAULT '',
            province TEXT DEFAULT '',
            city TEXT DEFAULT '',
            lat REAL DEFAULT NULL,
            lon REAL DEFAULT NULL,
            photo_file_id TEXT DEFAULT '',
            video_file_id TEXT DEFAULT '',
            letter_id TEXT DEFAULT '',        -- شناسه حروفی
            coins INTEGER DEFAULT 0,
            profile_complete INTEGER DEFAULT 0,
            silent INTEGER DEFAULT 0,
            last_active INTEGER DEFAULT 0,
            created INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS waiting(
            uid INTEGER PRIMARY KEY,
            gender_pref TEXT DEFAULT 'any',  -- boy / girl / any
            queued INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS chats(
            uid INTEGER PRIMARY KEY,
            peer INTEGER NOT NULL,
            started INTEGER NOT NULL,
            secret INTEGER DEFAULT 1         -- 1 = محرمانه فعال
        );

        CREATE TABLE IF NOT EXISTS blocks(
            uid INTEGER NOT NULL,
            peer INTEGER NOT NULL,
            PRIMARY KEY(uid, peer)
        );

        CREATE TABLE IF NOT EXISTS friends(
            uid INTEGER NOT NULL,
            peer INTEGER NOT NULL,
            PRIMARY KEY(uid, peer)
        );

        CREATE TABLE IF NOT EXISTS requests(
            sender INTEGER NOT NULL,
            receiver INTEGER NOT NULL,
            type TEXT DEFAULT 'friend',      -- friend / chat
            PRIMARY KEY(sender, receiver, type)
        );

        CREATE TABLE IF NOT EXISTS likes(
            liker INTEGER NOT NULL,
            liked INTEGER NOT NULL,
            created INTEGER NOT NULL,
            PRIMARY KEY(liker, liked)
        );

        CREATE TABLE IF NOT EXISTS profile_views(
            viewer INTEGER NOT NULL,
            viewed INTEGER NOT NULL,
            created INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS reports(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            reporter INTEGER NOT NULL,
            reported INTEGER NOT NULL,
            reason TEXT DEFAULT '',
            status TEXT DEFAULT 'open',
            created INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ratings(
            rater INTEGER NOT NULL,
            rated INTEGER NOT NULL,
            score INTEGER NOT NULL,
            created INTEGER NOT NULL,
            PRIMARY KEY(rater, rated)
        );

        CREATE TABLE IF NOT EXISTS notify_end (
            uid INTEGER NOT NULL,
            target INTEGER NOT NULL,
            PRIMARY KEY(uid, target)
        );

        CREATE TABLE IF NOT EXISTS chat_message_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_started INTEGER NOT NULL,
            sender_uid INTEGER NOT NULL,
            recipient_uid INTEGER NOT NULL,
            recipient_message_id INTEGER NOT NULL,
            created INTEGER NOT NULL,
            ended_at INTEGER DEFAULT 0,
            UNIQUE(recipient_uid, recipient_message_id)
        );
        CREATE INDEX IF NOT EXISTS idx_chat_message_logs_session
            ON chat_message_logs(session_started, sender_uid, recipient_uid);

        CREATE TABLE IF NOT EXISTS settings(
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS explore_sessions(
            uid INTEGER PRIMARY KEY,
            gender_pref TEXT,
            province TEXT,
            remaining INTEGER DEFAULT 6,
            last_shown TEXT DEFAULT ''      -- لیست uidهای نشان‌داده‌شده
        );

        CREATE TABLE IF NOT EXISTS referral_claims(
            referred_uid INTEGER PRIMARY KEY,
            referrer_uid INTEGER NOT NULL,
            rewarded INTEGER NOT NULL DEFAULT 0,
            created INTEGER NOT NULL
        );

        CREATE TABLE IF NOT EXISTS coin_orders(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            uid INTEGER NOT NULL,
            package_key TEXT NOT NULL,
            coins INTEGER NOT NULL,
            price INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'awaiting_receipt',
            receipt_file_id TEXT DEFAULT '',
            created INTEGER NOT NULL,
            reviewed INTEGER DEFAULT 0,
            reviewer_uid INTEGER DEFAULT NULL
        );

        INSERT OR IGNORE INTO settings VALUES('maintenance', '0');
        """)


def ensure_user(uid: int):
    with db() as con:
        con.execute(
            "INSERT OR IGNORE INTO users(uid, created, last_active) VALUES(?,?,?)",
            (uid, int(time.time()), int(time.time()))
        )


def get_user(uid: int) -> Optional[sqlite3.Row]:
    with db() as con:
        return con.execute("SELECT * FROM users WHERE uid=?", (uid,)).fetchone()


def update_user(uid: int, **kwargs):
    if not kwargs:
        return
    allowed = {
        "gender", "age_group", "accepted", "banned", "name", "bio",
        "province", "city", "lat", "lon", "photo_file_id",
        "video_file_id", "letter_id", "coins", "profile_complete",
        "silent", "last_active"
    }
    invalid = set(kwargs) - allowed
    if invalid:
        raise ValueError(f"Invalid users column(s): {', '.join(sorted(invalid))}")
    cols = ", ".join(f"{k}=?" for k in kwargs)
    vals = list(kwargs.values()) + [uid]
    with db() as con:
        con.execute(f"UPDATE users SET {cols} WHERE uid=?", vals)


def spend_coins(uid: int, amount: int = 1):
    """کسر اتمی سکه؛ در صورت موجودی ناکافی None برمی‌گرداند."""
    amount = max(1, int(amount))
    with db() as con:
        cur = con.execute(
            "UPDATE users SET coins=coins-? WHERE uid=? AND coins>=?",
            (amount, uid, amount)
        )
        if cur.rowcount != 1:
            return None
        row = con.execute("SELECT coins FROM users WHERE uid=?", (uid,)).fetchone()
        return int(row["coins"] if row else 0)


async def notify_coin_charge(context: ContextTypes.DEFAULT_TYPE, uid: int, activity: str, amount: int = 1):
    remaining = spend_coins(uid, amount)
    if remaining is None:
        await context.bot.send_message(
            uid, f"💎 برای {activity} حداقل {amount} سکه لازم داری. موجودی‌ات کافی نیست؛ از بخش الماس شارژ کن."
        )
        return False
    amount_text = "یک سکه" if amount == 1 else f"{amount} سکه"
    await context.bot.send_message(
        uid, f"💎 {amount_text} در ازای {activity} ازت کم شد. موجودی فعلی: {remaining} سکه.",
        protect_content=True
    )
    return True


async def make_profile_id_link(context: ContextTypes.DEFAULT_TYPE, target_uid: int):
    target = get_user(target_uid)
    letter = (target["letter_id"] if target else "") or generate_letter_id(target_uid)
    try:
        bot = await context.bot.get_me()
        url = f"https://t.me/{bot.username}?start=profile_{letter}"
        return f'<a href="{html.escape(url, quote=True)}">{html.escape(letter)}</a>'
    except TelegramError:
        return html.escape(letter)


async def make_profile_link(context: ContextTypes.DEFAULT_TYPE, target_uid: int):
    target = get_user(target_uid)
    if not target:
        return html.escape("کاربر NEXORA")
    label = target["name"] or target["letter_id"] or "کاربر NEXORA"
    letter = target["letter_id"] or generate_letter_id(target_uid)
    try:
        bot = await context.bot.get_me()
        url = f"https://t.me/{bot.username}?start=profile_{letter}"
        return f'<a href="{html.escape(url, quote=True)}">{html.escape(label)}</a>'
    except TelegramError:
        return html.escape(label)


async def send_match_messages(context: ContextTypes.DEFAULT_TYPE, uid: int, peer: int):
    """دو پیام مستقل برای شروع چت؛ نام مخاطب لینک بازکردن پروفایل دارد."""
    linked_name = await make_profile_link(context, peer)
    peer_user = get_user(peer)
    peer_letter = html.escape((peer_user["letter_id"] if peer_user else "") or generate_letter_id(peer))
    await context.bot.send_message(
        uid,
        "🤩😉 پیدا کردم و وصل‌تون کردم!\nبه مخاطبت 👋 کن 🗣\n\n"
        "⚠️ هشدار جدی: اگر مخاطب در ابتدای چت درخواست پیوی داد، مراقب باش؛ در صورت تخلف گزارش بده.",
        protect_content=True
    )
    await context.bot.send_message(
        uid,
        f"شما به کاربر {linked_name} (شناسه {peer_letter}) وصل شدید.\n"
        "بهش سلام کن؛ اگر تخلفی صورت گرفت، می‌تونی از پروفایل کاربر به ما اطلاع بدی.",
        parse_mode=ParseMode.HTML,
        reply_markup=inline([[('👤 مشاهده پروفایل مخاطب', f'chatprofile:{peer}')]]),
        protect_content=True
    )


async def send_chat_payload(context: ContextTypes.DEFAULT_TYPE, chat_id: int, msg):
    """بازارسال همه رسانه‌های پشتیبانی‌شده به‌صورت Protected Content."""
    bot = context.bot
    caption = msg.caption or None
    common = {"chat_id": chat_id, "protect_content": True}
    if msg.photo:
        return await bot.send_photo(photo=msg.photo[-1].file_id, caption=caption, **common)
    if msg.video:
        return await bot.send_video(video=msg.video.file_id, caption=caption, **common)
    if msg.animation:
        return await bot.send_animation(animation=msg.animation.file_id, caption=caption, **common)
    if msg.document:
        return await bot.send_document(document=msg.document.file_id, caption=caption, **common)
    if msg.audio:
        return await bot.send_audio(audio=msg.audio.file_id, caption=caption, **common)
    if msg.voice:
        return await bot.send_voice(voice=msg.voice.file_id, caption=caption, **common)
    if msg.video_note:
        return await bot.send_video_note(video_note=msg.video_note.file_id, **common)
    if msg.sticker:
        return await bot.send_sticker(sticker=msg.sticker.file_id, **common)
    if msg.location:
        return await bot.send_location(latitude=msg.location.latitude, longitude=msg.location.longitude, **common)
    if msg.venue:
        return await bot.send_venue(
            latitude=msg.venue.location.latitude, longitude=msg.venue.location.longitude,
            title=msg.venue.title, address=msg.venue.address, **common
        )
    if msg.poll:
        poll = msg.poll
        kwargs = {
            "question": poll.question,
            "options": [option.text for option in poll.options],
            "is_anonymous": poll.is_anonymous,
            "type": poll.type,
            "allows_multiple_answers": poll.allows_multiple_answers,
            "protect_content": True,
        }
        if poll.type == "quiz" and poll.correct_option_id is not None:
            kwargs["correct_option_id"] = poll.correct_option_id
        if poll.explanation:
            kwargs["explanation"] = poll.explanation
        return await bot.send_poll(chat_id, **kwargs)
    if msg.dice:
        return await bot.send_dice(chat_id, emoji=msg.dice.emoji, protect_content=True)
    if msg.text:
        return await bot.send_message(chat_id, msg.text, protect_content=True)
    raise ValueError("unsupported message type")


def is_ready(uid: int) -> bool:
    u = get_user(uid)
    return bool(u and u["accepted"] and u["gender"] and u["profile_complete"] and not u["banned"])


def is_admin(uid: int, username: str = None) -> bool:
    if uid in ADMIN_IDS or uid in OWNER_IDS:
        return True
    if username and username.lower() == OWNER_USERNAME.lower():
        return True
    return False


def get_peer(uid: int) -> Optional[int]:
    with db() as con:
        r = con.execute("SELECT peer FROM chats WHERE uid=?", (uid,)).fetchone()
    return r["peer"] if r else None


def is_blocked(a: int, b: int) -> bool:
    with db() as con:
        r = con.execute("""
            SELECT 1 FROM blocks
            WHERE (uid=? AND peer=?) OR (uid=? AND peer=?)
        """, (a, b, b, a)).fetchone()
    return bool(r)


def maintenance() -> bool:
    with db() as con:
        r = con.execute("SELECT value FROM settings WHERE key='maintenance'").fetchone()
    return bool(r and r["value"] == "1")


def generate_letter_id(uid: int) -> str:
    """شناسه حروفی ساده بر اساس uid"""
    import hashlib
    h = hashlib.md5(str(uid).encode()).hexdigest()[:6].upper()
    return f"NX-{h}"


def haversine(lat1, lon1, lat2, lon2) -> float:
    """فاصله تقریبی به کیلومتر"""
    if None in (lat1, lon1, lat2, lon2):
        return -1
    R = 6371
    dlat = math.radians(lat2 - lat1)
    dlon = math.radians(lon2 - lon1)
    a = (math.sin(dlat/2)**2 +
         math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) *
         math.sin(dlon/2)**2)
    return round(R * 2 * math.asin(math.sqrt(a)), 1)


# =====================================================
# KEYBOARDS
# =====================================================

def home_keyboard(uid: int = None) -> ReplyKeyboardMarkup:
    """منوی اصلی"""
    return ReplyKeyboardMarkup(
        [
            [KeyboardButton("🎲 به یه ناشناس وصل کن!")],
            [KeyboardButton("🔎 جستجوی کاربران 🔍"), KeyboardButton("📍 افراد نزدیک")],
            [KeyboardButton("💎 الماس"), KeyboardButton("👤 پروفایل"), KeyboardButton("🤔 راهنما")],
            [KeyboardButton("📂 فعالیت من")],
            [KeyboardButton("🔗 معرفی به دوستان (الماس رایگان)")],
            [KeyboardButton("🎭 لینک ناشناس من")]
        ], resize_keyboard=True, is_persistent=True
    )


def chat_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [
                KeyboardButton("⛔ قطع اتصال"),
                KeyboardButton("👤 پروفایل مخاطب")
            ]
        ],
        resize_keyboard=True,
        is_persistent=True
    )


def after_chat_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [
            [
                KeyboardButton("🚫 بلاک و گزارش"),
                KeyboardButton("🗑 حذف چت")
            ],
            [KeyboardButton("🏠 بازگشت به منوی اصلی")]
        ],
        resize_keyboard=True
    )


def restart_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔄 راه‌اندازی مجدد", callback_data="restart")
    ]])


def gender_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("👦  پسر هستم", callback_data="gender:boy"),
            InlineKeyboardButton("👧  دختر هستم", callback_data="gender:girl")
        ]
    ])


def chat_pref_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🙇‍♀️ چت با دختر • ۱ سکه", callback_data="find:girl"),
            InlineKeyboardButton("🙇‍♂️ چت با پسر • ۱ سکه", callback_data="find:boy")
        ],
        [
            InlineKeyboardButton("🎲 چت شانسی (رایگان)", callback_data="find:any")
        ]
    ])


def inline(rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(text, callback_data=data) for text, data in row]
        for row in rows
    ])


# =====================================================
# CARD-TO-CARD COIN PAYMENTS
# =====================================================

def coin_packages_keyboard() -> InlineKeyboardMarkup:
    rows = []
    for key, package in COIN_PACKAGES.items():
        price = f"{package['price']:,}".replace(",", "٬")
        rows.append([InlineKeyboardButton(
            f"{package['title']} — {price} تومان",
            callback_data=f"buycoins:{key}"
        )])
    return InlineKeyboardMarkup(rows)


def payment_admin_keyboard(order_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ تأیید و واریز الماس", callback_data=f"payapprove:{order_id}"),
        InlineKeyboardButton("❌ رد رسید", callback_data=f"payreject:{order_id}")
    ]])


async def send_pending_payment_orders(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if user.id not in OWNER_IDS:
        await update.effective_message.reply_text("این بخش فقط برای مالک ربات است.")
        return
    with db() as con:
        orders = con.execute("""
            SELECT * FROM coin_orders
            WHERE status='receipt_submitted'
            ORDER BY created ASC LIMIT 30
        """).fetchall()
    if not orders:
        await update.effective_message.reply_text("رسید پرداختِ در انتظار بررسی وجود ندارد.")
        return
    for order in orders:
        caption = (
            f"🧾 سفارش #{order['id']}\n"
            f"کاربر: {order['uid']}\n"
            f"بسته: {order['coins']} الماس\n"
            f"مبلغ: {order['price']:,} تومان\n"
            "برای بررسی، یکی از گزینه‌ها را انتخاب کن."
        )
        if order['receipt_file_id']:
            await context.bot.send_photo(
                chat_id=user.id, photo=order['receipt_file_id'],
                caption=caption, reply_markup=payment_admin_keyboard(order['id'])
            )
        else:
            await context.bot.send_message(
                chat_id=user.id, text=caption,
                reply_markup=payment_admin_keyboard(order['id'])
            )


# =====================================================
# CHANNEL MEMBERSHIP CHECK
# =====================================================

async def check_all_memberships(bot, uid: int) -> tuple[bool, list]:
    """
    چک عضویت در همه کانال‌های اجباری.
    برمی‌گردونه: (همه عضو هستن؟, لیست کانال‌هایی که عضو نیست)
    """
    missing = []
    for ch in REQUIRED_CHANNELS:
        try:
            member = await bot.get_chat_member(chat_id=ch["id"], user_id=uid)
            if member.status not in ("member", "administrator", "creator", "restricted"):
                missing.append(ch)
        except Exception as e:
            log.error(f"Membership check error for {ch['id']} / {uid}: {e}")
            missing.append(ch)
    return (len(missing) == 0, missing)


async def is_member(bot, uid: int) -> bool:
    """برای سازگاری با کدهای قبلی"""
    ok, _ = await check_all_memberships(bot, uid)
    return ok


def join_keyboard(missing_channels=None):
    """کیبورد عضویت در کانال‌های لازم"""
    channels = missing_channels or REQUIRED_CHANNELS
    rows = []
    for ch in channels:
        rows.append([InlineKeyboardButton(f"📣 {ch['title']}", url=ch["url"])])
    rows.append([InlineKeyboardButton("✅ عضو شدم، بررسی کن", callback_data="check_join")])
    return InlineKeyboardMarkup(rows)


async def force_join(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """اگر عضو همه کانال‌ها نبود، پیام عضویت نشون می‌ده و False برمی‌گردونه"""
    uid = update.effective_user.id
    ok, missing = await check_all_memberships(context.bot, uid)
    if ok:
        return True

    text = (
        "🔒 برای استفاده از ربات باید در کانال‌های زیر عضو باشی:\n\n"
        "بعد از عضویت روی دکمه «عضو شدم، بررسی کن» بزن."
    )
    kb = join_keyboard(missing)

    try:
        if update.callback_query:
            await update.callback_query.edit_message_text(text, reply_markup=kb)
        else:
            await update.effective_message.reply_text(text, reply_markup=kb)
    except Exception as e:
        log.error(f"force_join message error: {e}")
        try:
            await context.bot.send_message(uid, text, reply_markup=kb)
        except Exception:
            pass
    return False


# =====================================================
# START & REGISTRATION
# =====================================================

RULES = """
🛡 قوانین نکسورا

۱. اطلاعات شخصی و شماره تلفن نفرست.
۲. لینک‌های ناشناس را باز نکن.
۳. مزاحمت و تهدید ممنوع است.
۴. درخواست پول و اطلاعات خصوصی را گزارش کن.
۵. هر زمان خواستی می‌توانی چت را پایان بدهی.
۶. کاربران زیر ۱۸ سال فقط با گروه سنی خودشان متصل می‌شوند.

سن کاربران خوداظهاری است و احراز هویت نمی‌شود.
نکسورا امنیت یا ناشناس‌بودن مطلق را تضمین نمی‌کند.
"""

WELCOME = f"""
✨ به **NEXORA** خوش اومدی!

اینجا می‌تونی با افراد جدید آشنا بشی و گفت‌وگوهای ناشناس داشته باشی.

📌 قابلیت‌های اصلی:
• چت ناشناس با دختر / پسر / شانسی
• اکسپلور و پیدا کردن افراد
• پروفایل کامل با عکس و لوکیشن
• سیستم الماس از طریق دعوت دوستان

📣 کانال رسمی: {CHANNEL}

از منوی پایین شروع کن 👇
"""


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != ChatType.PRIVATE:
        return

    uid = update.effective_user.id
    previous = get_user(uid)
    ensure_user(uid)
    u = get_user(uid)

    if u["banned"]:
        await update.effective_message.reply_text("دسترسی حسابت محدود شده.")
        return

    # لینک نام کاربر در پیام اتصال/پایان چت، پروفایل همان شناسه NEXORA را باز می‌کند.
    if context.args and context.args[0].startswith("profile_"):
        letter = context.args[0][8:].strip().upper()
        with db() as con:
            target = con.execute(
                "SELECT uid FROM users WHERE UPPER(letter_id)=? AND accepted=1 AND banned=0 AND profile_complete=1",
                (letter,)
            ).fetchone()
        if target and u["accepted"] and u["profile_complete"]:
            await show_profile(update, context, target_uid=target["uid"], viewer_uid=uid)
            return
        if not target:
            await update.effective_message.reply_text("پروفایل موردنظر پیدا نشد.")
            return

    if context.args and context.args[0].startswith("chat_"):
        public_id = context.args[0][5:].strip().upper()
        with db() as con:
            target = con.execute(
                "SELECT uid FROM users WHERE UPPER(letter_id)=? AND accepted=1 AND banned=0 AND profile_complete=1",
                (public_id,)
            ).fetchone()
        if not target:
            await update.effective_message.reply_text("لینک ناشناس معتبر نیست یا صاحب آن پروفایل را تکمیل نکرده است.")
            return
        other = int(target["uid"])
        if other == uid:
            await update.effective_message.reply_text("این لینک ناشناس خودته.")
            return
        if not is_ready(uid):
            await continue_user_setup(update, context)
            return
        if is_blocked(uid, other) or get_peer(uid) or get_peer(other):
            await update.effective_message.reply_text("در حال حاضر امکان درخواست اتصال وجود ندارد.")
            return
        with db() as con:
            pending = con.execute("SELECT 1 FROM requests WHERE sender=? AND receiver=? AND type='direct'", (uid, other)).fetchone()
        if pending:
            await update.effective_message.reply_text("درخواست قبلی هنوز در انتظار پاسخ است.")
            return
        if not await notify_coin_charge(context, uid, "درخواست اتصال از لینک ناشناس", 1):
            return
        with db() as con:
            con.execute("INSERT OR IGNORE INTO requests(sender,receiver,type) VALUES(?,?, 'direct')", (uid, other))
        await context.bot.send_message(
            other, "💌 یک درخواست اتصال از لینک ناشناس NEXORA داری. قبول می‌کنی؟",
            reply_markup=inline([[
                ("✅ قبول و شروع چت", f"directaccept:{uid}"),
                ("❌ رد درخواست", f"directreject:{uid}")
            ]]), protect_content=True
        )
        await update.effective_message.reply_text("✅ درخواست اتصال ارسال شد؛ منتظر پاسخ بمان.")
        return

    # لینک دعوت فقط هنگام ایجاد حساب ثبت می‌شود و در دیتابیس باقی می‌ماند.
    if not previous and context.args and context.args[0].startswith("ref_"):
        try:
            ref = int(context.args[0][4:])
            if ref != uid:
                with db() as con:
                    con.execute(
                        """INSERT OR IGNORE INTO referral_claims
                           (referred_uid, referrer_uid, rewarded, created)
                           VALUES(?,?,0,?)""",
                        (uid, ref, int(time.time()))
                    )
        except (ValueError, TypeError):
            pass

    # اجرای دوباره /start برای کاربر قبلی بدون پیام اضافه؛ اطلاعات و موجودی حفظ می‌شود.
    await continue_user_setup(update, context)


async def continue_user_setup(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ورود مجدد/ادامه ثبت‌نام بدون ساخت حساب تازه یا بازنشانی موجودی."""
    uid = update.effective_user.id
    u = get_user(uid)
    if not u:
        ensure_user(uid)
        u = get_user(uid)

    if u["banned"]:
        await update.effective_message.reply_text("دسترسی حسابت محدود شده.")
        return

    if not u["gender"]:
        await update.effective_message.reply_text(
            "سلام! 👋\nاول جنسیتت رو انتخاب کن:",
            reply_markup=gender_keyboard()
        )
        return

    if not await force_join(update, context):
        return

    u = get_user(uid)
    if not u["accepted"]:
        await update.effective_message.reply_text(
            RULES + "\n\nبرای ادامه قوانین رو تأیید کن.",
            reply_markup=inline([[("✅ پذیرش قوانین", "accept")]])
        )
        return

    update_user(uid, last_active=int(time.time()))
    await update.effective_message.reply_text(
        WELCOME,
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=home_keyboard(uid)
    )


# MATCHMAKING
# =====================================================

async def expire_waiting(uid: int, queued_at: int, context: ContextTypes.DEFAULT_TYPE):
    """پس از ۱۲۰ ثانیه، صف بی‌نتیجه را پاک و کاربر را مطلع می‌کند."""
    try:
        await asyncio.sleep(120)
        expired = False
        with db() as con:
            row = con.execute("SELECT queued FROM waiting WHERE uid=?", (uid,)).fetchone()
            active = con.execute("SELECT 1 FROM chats WHERE uid=?", (uid,)).fetchone()
            if row and int(row["queued"]) == int(queued_at) and not active:
                con.execute("DELETE FROM waiting WHERE uid=?", (uid,))
                expired = True
        if expired:
            await context.bot.send_message(
                uid, "⏳ در ۲ دقیقه مخاطبی مطابق شرایطت پیدا نشد؛ جستجو متوقف شد. هر زمان خواستی دوباره تلاش کن.",
                reply_markup=home_keyboard(uid), protect_content=True
            )
    except Exception as exc:
        log.warning("Waiting timeout failed for %s: %s", uid, exc)


async def find_partner(uid: int, context: ContextTypes.DEFAULT_TYPE, pref: str = "any"):
    if not is_ready(uid):
        return

    if get_peer(uid):
        await context.bot.send_message(uid, "تو همین الان داخل یک گفت‌وگو هستی.")
        return

    u = get_user(uid)
    cost = 0 if pref == "any" else 1

    if cost > 0:
        if not await notify_coin_charge(context, uid, f"جستجوی چت با {'دختر' if pref=='girl' else 'پسر'}", cost):
            return

    with db() as con:
        # صف‌های قدیمی‌تر از دو دقیقه منقضی می‌شوند تا کاربر به اتصال کهنه نرسد.
        con.execute("DELETE FROM waiting WHERE queued < ?", (int(time.time()) - 120,))
        con.execute("DELETE FROM waiting WHERE uid=?", (uid,))

        # پیدا کردن کاندید
        gender_filter = ""
        params = [u["gender"]]  # age_group در نسخه فعلی حذف شده، فقط gender

        if pref == "girl":
            gender_filter = "AND u.gender = 'girl'"
        elif pref == "boy":
            gender_filter = "AND u.gender = 'boy'"

        candidates = con.execute(f"""
            SELECT w.uid, w.queued
            FROM waiting w
            JOIN users u ON u.uid = w.uid
            WHERE u.accepted = 1
              AND u.banned = 0
              AND u.profile_complete = 1
              AND w.uid NOT IN (SELECT uid FROM chats)
              AND w.uid != ?
              {gender_filter}
            ORDER BY w.queued ASC
            LIMIT 20
        """, (uid,)).fetchall()

        peer = None
        for c in candidates:
            other = c["uid"]
            if is_blocked(uid, other):
                continue
            # چک کردن pref طرف مقابل
            other_wait = con.execute(
                "SELECT gender_pref FROM waiting WHERE uid=?", (other,)
            ).fetchone()
            if other_wait:
                op = other_wait["gender_pref"]
                if op == "girl" and u["gender"] != "girl":
                    continue
                if op == "boy" and u["gender"] != "boy":
                    continue
            peer = other
            break

        now = int(time.time())
        if peer:
            con.execute("DELETE FROM waiting WHERE uid IN (?,?)", (uid, peer))
            con.execute(
                "INSERT OR REPLACE INTO chats(uid, peer, started, secret) VALUES(?,?,?,1)",
                (uid, peer, now)
            )
            con.execute(
                "INSERT OR REPLACE INTO chats(uid, peer, started, secret) VALUES(?,?,?,1)",
                (peer, uid, now)
            )
        else:
            con.execute(
                "INSERT OR REPLACE INTO waiting(uid, gender_pref, queued) VALUES(?,?,?)",
                (uid, pref, now)
            )

    if peer:
        await send_match_messages(context, uid, peer)
        await send_match_messages(context, peer, uid)
        await context.bot.send_message(uid, "⏳ امکان قطع اتصال پس از ۶ ثانیه از شروع چت فعال می‌شود.", reply_markup=chat_keyboard(), protect_content=True)
        await context.bot.send_message(peer, "⏳ امکان قطع اتصال پس از ۶ ثانیه از شروع چت فعال می‌شود.", reply_markup=chat_keyboard(), protect_content=True)
        # ذخیره زمان شروع برای محدودیت ۶ ثانیه
        context.application.user_data[uid] = context.application.user_data.get(uid, {})
        context.application.user_data[peer] = context.application.user_data.get(peer, {})
        context.application.user_data[uid]["chat_start"] = now
        context.application.user_data[peer]["chat_start"] = now
    else:
        asyncio.create_task(expire_waiting(uid, now, context))
        await context.bot.send_message(
            uid,
            "۱🔎 درحال جستجوی مخاطب ناشناس شما\n🎲 جستجوی شانسی\n\n⏳ حداکثر تا ۲ دقیقه صبر کنید.",
            reply_markup=home_keyboard(uid), protect_content=True
        )


async def stop_chat(uid: int, context: ContextTypes.DEFAULT_TYPE, next_user: bool = False, force: bool = False):
    """قطع اتمی چت؛ محدودیت ۶ ثانیه از زمان ثبت‌شده در دیتابیس محاسبه می‌شود."""
    now = int(time.time())
    with db() as con:
        row = con.execute("SELECT peer, started FROM chats WHERE uid=?", (uid,)).fetchone()
        peer = row["peer"] if row else None
        started = row["started"] if row else 0
        if peer and now - started < 6 and not force:
            remaining = max(1, 6 - (now - started))
            too_early = True
        else:
            too_early = False
            if peer:
                con.execute(
                    "UPDATE chat_message_logs SET ended_at=? WHERE session_started=? AND ((sender_uid=? AND recipient_uid=?) OR (sender_uid=? AND recipient_uid=?)) AND ended_at=0",
                    (now, started, uid, peer, peer, uid)
                )
                con.execute("DELETE FROM chats WHERE (uid=? AND peer=?) OR (uid=? AND peer=?)", (uid, peer, peer, uid))
            con.execute("DELETE FROM waiting WHERE uid=?", (uid,))
    if too_early:
        await context.bot.send_message(uid, f"⏳ برای قطع اتصال باید ۶ ثانیه از شروع چت بگذرد؛ {remaining} ثانیه دیگر می‌توانی قطع کنی.")
        return False

    context.application.user_data.get(uid, {}).pop("chat_start", None)
    if peer:
        context.application.user_data.get(peer, {}).pop("chat_start", None)
        context.application.user_data[uid]["last_peer"] = peer
        context.application.user_data[peer]["last_peer"] = uid
        for recipient, counterpart in ((uid, peer), (peer, uid)):
            linked_name = await make_profile_link(context, counterpart)
            other_user = get_user(counterpart)
            other_letter = html.escape((other_user["letter_id"] if other_user else "") or generate_letter_id(counterpart))
            command_id = other_letter
            notice = (
                f"🔴 چت شما با {linked_name} (شناسه {other_letter}) تموم شد.\n\n"
                "اگر تخلفی رخ داده، می‌تونی گزارش بدی یا این کاربر رو بلاک کنی.\n\n"
                "🗑 تا ۳۰ دقیقه بعد از پایان چت می‌تونی پیام‌هایی رو که خودت فرستادی از چت طرف مقابل حذف کنی؛ دستور زیر رو بفرست:\n"
                f"<code>/delete_messages {command_id}</code>"
            )
            actions = inline([[
                ("🚫 گزارش کاربر", f"reportask:{counterpart}"),
                ("🔒 بلاک کاربر", f"blockask:{counterpart}")
            ]])
            try:
                await context.bot.send_message(
                    recipient, notice, parse_mode=ParseMode.HTML,
                    reply_markup=actions, protect_content=True
                )
                await context.bot.send_message(
                    recipient, "برای ادامه از منوی اصلی استفاده کن.",
                    reply_markup=home_keyboard(recipient), protect_content=True
                )
            except TelegramError as exc:
                log.warning("Could not send chat-end notice to %s: %s", recipient, exc)

        # اعلان برای کسانی که پایان گفت‌وگوی هر یک از دو طرف را خواسته‌اند.
        with db() as con:
            watchers = con.execute(
                "SELECT uid, target FROM notify_end WHERE target IN (?,?)", (uid, peer)
            ).fetchall()
            con.execute("DELETE FROM notify_end WHERE target IN (?,?)", (uid, peer))
        for watcher in watchers:
            try:
                target_user = get_user(watcher["target"])
                target_letter = html.escape((target_user["letter_id"] if target_user else "") or "کاربر")
                await context.bot.send_message(
                    watcher["uid"], f"🔔 گفت‌وگوی کاربر {target_letter} به پایان رسید.",
                    protect_content=True
                )
            except TelegramError:
                pass
    else:
        await context.bot.send_message(uid, "در حال حاضر گفت‌وگوی فعالی نداری.", reply_markup=home_keyboard(uid))
    if next_user:
        await find_partner(uid, context, "any")
    return True


# =====================================================
# PROFILE SYSTEM
# =====================================================

async def show_profile(update: Update, context: ContextTypes.DEFAULT_TYPE, target_uid: int = None, viewer_uid: int = None):
    """نمایش پروفایل یک کاربر"""
    if target_uid is None:
        target_uid = update.effective_user.id
    if viewer_uid is None:
        viewer_uid = update.effective_user.id

    u = get_user(target_uid)
    if not u:
        await update.effective_message.reply_text("کاربر پیدا نشد.")
        return

    # مشاهده پروفایل دیگران یک فعالیت پولی است؛ گزارش و بلاک رایگان می‌مانند.
    if viewer_uid != target_uid:
        if not await notify_coin_charge(context, viewer_uid, "مشاهده پروفایل کاربر", 1):
            return
        with db() as con:
            con.execute(
                "INSERT INTO profile_views(viewer, viewed, created) VALUES(?,?,?)",
                (viewer_uid, target_uid, int(time.time()))
            )
        try:
            viewer = get_user(viewer_uid)
            name = viewer["name"] or viewer["letter_id"] or str(viewer_uid)
            await context.bot.send_message(
                target_uid,
                f"👁 پروفایل شما توسط {html.escape(name)} مشاهده شد."
            )
        except Exception:
            pass

    # وضعیت آنلاین
    last = u["last_active"] or 0
    now = int(time.time())
    if get_peer(target_uid):
        status = "🟢 در حال چت"
    elif now - last < 600:
        status = "🟢 آنلاین (کمتر از ۱۰ دقیقه پیش)"
    elif now - last < 3600:
        status = "🟡 آخرین فعالیت کمتر از ۱ ساعت پیش"
    else:
        status = "⚪️ آفلاین"

    name = u["name"] or "....."
    bio = u["bio"] or "....."
    province = u["province"] or "....."
    city = u["city"] or "....."
    letter = u["letter_id"] or "....."
    age = u["age_group"] or "---"

    dist_text = ""
    if viewer_uid != target_uid:
        v = get_user(viewer_uid)
        if v and v["lat"] is not None and u["lat"] is not None:
            d = haversine(v["lat"], v["lon"], u["lat"], u["lon"])
            if d >= 0:
                dist_text = f"\n🏁 فاصله از شما: {d} کیلومتر"

    with db() as con:
        pos = con.execute("SELECT COUNT(*) FROM ratings WHERE rated=? AND score=1", (target_uid,)).fetchone()[0]
        neg = con.execute("SELECT COUNT(*) FROM ratings WHERE rated=? AND score=-1", (target_uid,)).fetchone()[0]
        is_blocked_by_me = bool(con.execute("SELECT 1 FROM blocks WHERE uid=? AND peer=?", (viewer_uid, target_uid)).fetchone())
        already_rated = con.execute("SELECT score FROM ratings WHERE rater=? AND rated=?", (viewer_uid, target_uid)).fetchone()
        like_count = con.execute("SELECT COUNT(*) FROM likes WHERE liked=?", (target_uid,)).fetchone()[0]
        liked_by_me = bool(con.execute("SELECT 1 FROM likes WHERE liker=? AND liked=?", (viewer_uid, target_uid)).fetchone())
    total_rates = pos + neg
    if total_rates == 0:
        rate_text = "\n⚪️ رضایت کاربران: هنوز امتیازی ثبت نشده"
    else:
        sat = round((pos / total_rates) * 100)
        if sat > 70:
            rate_text = f"\n🟢 رضایت بالا: {sat}%"
        elif sat >= 50:
            rate_text = f"\n🟡 رضایت متوسط: {sat}%"
        else:
            rate_text = f"\n🔴 رضایت کم / منفی: {sat}%"

    gender_mark = "🙋‍♂️" if u["gender"] == "boy" else "🙋‍♀️" if u["gender"] == "girl" else "🙋"
    letter_link = await make_profile_id_link(context, target_uid)
    text = f"""
{gender_mark}
👤 نام: {html.escape(name)}

👤 پروفایل NEXORA

• سن: {html.escape(str(age))}
{status}
🆔 آیدی: {letter_link}
📝 بیو: {html.escape(bio)}
🏙 {html.escape(province)} / {html.escape(city)}
{dist_text}{rate_text}
❤️‍🔥 لایک‌ها: {like_count:,}
"""

    buttons = []
    if viewer_uid != target_uid:
        block_label = "🔒 بلاک شد ✓" if is_blocked_by_me else "🔒 بلاک کردن کاربر"
        rate_pos_label = "➕ امتیاز مثبت ✓" if (already_rated and already_rated[0] == 1) else "➕ ثبت امتیاز مثبت"
        rate_neg_label = "➖ امتیاز منفی ✓" if (already_rated and already_rated[0] == -1) else "➖ ثبت امتیاز منفی"

        buttons = [
            [(f"❤️‍🔥 لایک پروفایل {'✓' if liked_by_me else ''}", f"like:{target_uid}")],
            [("🎁 خرید سکه برای کاربر", f"giftcoins:{target_uid}")],
            [
                ("📩 پیام دایرکت", f"msg:{target_uid}"),
                ("💬 درخواست چت", f"chatreq:{target_uid}")
            ],
            [
                (block_label, f"blockask:{target_uid}"),
                ("🚫 گزارش کاربر", f"reportask:{target_uid}")
            ],
            [("➕ افزودن به مخاطبین", f"addfriend:{target_uid}")],
            [("🔔 به محض اتمام چت به من اطلاع بده", f"notifyend:{target_uid}")],
            [
                (rate_neg_label, f"rate:-1:{target_uid}"),
                (rate_pos_label, f"rate:1:{target_uid}")
            ]
        ]
    else:
        if not u["profile_complete"]:
            buttons = [[("✏️ تکمیل پروفایل و دریافت ۵ الماس", "profile:start")]]
        else:
            buttons = [
                [
                    ("✏️ تغییر نام • ۱ سکه", "edit:name"),
                    ("📝 تغییر بیو • ۱ سکه", "edit:bio")
                ],
                [
                    ("🖼 تغییر عکس • ۱ سکه", "edit:photo"),
                    ("🎬 افزودن ویدیو • ۱ سکه", "edit:video")
                ],
                [("🎂 تغییر سن • ۱ سکه", "edit:age"), ("📍 تغییر موقعیت • ۱ سکه", "edit:location")],
                [("🚻 تغییر جنسیت (۱ سکه)", "edit:gender")]
            ]

    kb = inline(buttons) if buttons else None

    # ارسال عکس یا ویدیو یا پلیس‌هولدر
    msg = update.effective_message
    photo = u["photo_file_id"]
    video = u["video_file_id"]

    try:
        if video:
            await msg.reply_video(video, caption=text, parse_mode="HTML", reply_markup=kb, protect_content=True)
        elif photo:
            await msg.reply_photo(photo, caption=text, parse_mode="HTML", reply_markup=kb, protect_content=True)
        else:
            # پلیس‌هولدر متنی
            if u["gender"] == "boy":
                placeholder = "👤 تصویر پیش‌فرض پسر (بدون عکس)\n[پسر بلوند با کراوات سبز]"
            else:
                placeholder = "👤 تصویر پیش‌فرض دختر (بدون عکس)\n[دختر مو بلند صورتی]"
            await msg.reply_text(placeholder + "\n\n" + text, parse_mode="HTML", reply_markup=kb, protect_content=True)
    except Exception as e:
        log.error("show_profile error: %s", e)
        await msg.reply_text(text, parse_mode="HTML", reply_markup=kb, protect_content=True)


# مراحل تکمیل پروفایل
PROFILE_PHOTO, PROFILE_NAME, PROFILE_PROVINCE, PROFILE_CITY, PROFILE_LOCATION = range(5)


async def start_profile_completion(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    u = get_user(uid)
    if u["profile_complete"]:
        await show_profile(update, context)
        return

    context.user_data["profile_step"] = "photo"
    await update.effective_message.reply_text(
        "🖼 اول عکس پروفایلت رو بفرست (یا /skip برای رد کردن):"
    )


async def profile_photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if context.user_data.get("profile_step") != "photo":
        return

    if update.message.photo:
        file_id = update.message.photo[-1].file_id
        update_user(uid, photo_file_id=file_id)
        await update.message.reply_text("✅ عکس ذخیره شد.")
    elif update.message.text and update.message.text.strip() == "/skip":
        pass
    else:
        await update.message.reply_text("لطفاً یک عکس بفرست یا /skip بزن.")
        return

    context.user_data["profile_step"] = "name"
    await update.message.reply_text("✏️ حالا اسمت رو بنویس (۲ تا ۲۴ حرف):")


async def profile_name_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if context.user_data.get("profile_step") != "name":
        return

    text = (update.message.text or "").strip()
    if not (2 <= len(text) <= 24):
        await update.message.reply_text("اسم باید بین ۲ تا ۲۴ حرف باشه.")
        return
    if CONTACT_REGEX.search(text):
        await update.message.reply_text("اطلاعات تماس مجاز نیست.")
        return

    update_user(uid, name=text)
    context.user_data["profile_step"] = "age"
    await update.message.reply_text("🎂 چند سالته؟ فقط عدد سن رو بفرست (۹ تا ۹۹):")
    return

    # کیبورد استان‌ها
    rows = []
    for i in range(0, len(PROVINCES), 2):
        row = []
        for p in PROVINCES[i:i+2]:
            row.append(InlineKeyboardButton(p, callback_data=f"prov:{p}"))
        rows.append(row)
    await update.message.reply_text(
        "🏙 استانت رو انتخاب کن:",
        reply_markup=InlineKeyboardMarkup(rows)
    )



def city_page_markup(province: str, page: int = 0):
    cities=CITIES.get(province,[province])
    per_page=40
    batch=cities[page*per_page:(page+1)*per_page]
    rows=[]
    for i in range(0,len(batch),2):
        row=[]
        for j,c in enumerate(batch[i:i+2]):
            absolute=page*per_page+i+j
            row.append(InlineKeyboardButton(c,callback_data=f"cityidx:{absolute}"))
        rows.append(row)
    nav=[]
    if page>0: nav.append(InlineKeyboardButton("⬅️ قبلی",callback_data=f"citypage:{page-1}"))
    if (page+1)*per_page<len(cities): nav.append(InlineKeyboardButton("بعدی ➡️",callback_data=f"citypage:{page+1}"))
    if nav: rows.append(nav)
    return InlineKeyboardMarkup(rows)

async def profile_province_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not q.data.startswith("prov:"):
        return

    province = q.data[5:]
    update_user(uid, province=province)
    context.user_data["profile_step"] = "city"
    context.user_data["selected_province"] = province

    cities = CITIES.get(province, [province])
    await q.edit_message_text(
        f"🏘 شهر خودت در استان {province} رو انتخاب کن (صفحه ۱ از {(len(cities)+39)//40}):",
        reply_markup=city_page_markup(province,0)
    )


async def profile_city_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    if not (q.data.startswith("city:") or q.data.startswith("cityidx:")):
        return

    if q.data.startswith("cityidx:"):
        cities=CITIES.get(context.user_data.get("selected_province", ""), [])
        try: city=cities[int(q.data.split(":",1)[1])]
        except (ValueError,IndexError):
            await q.answer("شهر انتخاب‌شده معتبر نیست.",show_alert=True); return
    else:
        city = q.data[5:]
    update_user(uid, city=city)
    context.user_data["profile_step"] = "location"

    kb = ReplyKeyboardMarkup(
        [[KeyboardButton("📍 ارسال موقعیت مکانی", request_location=True)]],
        resize_keyboard=True,
        one_time_keyboard=True
    )
    await q.message.reply_text(
        "📍 حالا موقعیت مکانی دقیق خودت رو ارسال کن (برای محاسبه فاصله):\n"
        "روی دکمه زیر بزن و موقعیت رو Share کن.",
        reply_markup=kb
    )


async def profile_location_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if context.user_data.get("profile_step") != "location":
        return

    if not update.message.location:
        await update.message.reply_text(
            "📍 لطفاً موقعیت مکانی‌ت رو از طریق دکمه زیر ارسال کن.",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("📍 ارسال موقعیت مکانی", request_location=True)]],
                resize_keyboard=True,
                one_time_keyboard=True
            )
        )
        return

    loc = update.message.location
    letter = generate_letter_id(uid)

    # پرداخت پاداش فقط یک‌بار؛ شرط در خود SQL از پرداخت تکراری جلوگیری می‌کند.
    with db() as con:
        before = con.execute(
            "SELECT profile_complete FROM users WHERE uid=?", (uid,)
        ).fetchone()
        completed_now = bool(before and not before["profile_complete"])
        con.execute(
            """
            UPDATE users
            SET lat=?, lon=?, letter_id=?, profile_complete=1,
                coins=coins + CASE WHEN profile_complete=0 THEN 5 ELSE 0 END
            WHERE uid=?
            """,
            (loc.latitude, loc.longitude, letter, uid)
        )

    context.user_data.pop("profile_step", None)
    await update.message.reply_text(
        ("🎉 پروفایلت تکمیل شد و پاداش ۵ الماس فقط در اولین تکمیل اعمال شد.\n\n"
         if completed_now else "✅ اطلاعات پروفایلت به‌روزرسانی شد؛ پاداش تکمیل قبلاً دریافت شده است.\n\n")
        + f"🆔 شناسه حروفی تو: <code>{letter}</code>\n\n"
        + "حالا می‌تونی از منوی پایین استفاده کنی ✨",
        parse_mode="HTML",
        reply_markup=home_keyboard(uid)
    )


# =====================================================
# CONTACT REGEX
# =====================================================

CONTACT_REGEX = re.compile(
    r"https?://|www\.|t\.me/|telegram\.me/|"
    r"(?<!\w)@\w{4,}|"
    r"[\w.+-]+@[\w-]+\.[\w.-]+|"
    r"(?<!\w)\+?\d[\d\s().-]{7,}\d",
    re.I
)



async def send_result_page(uid: int, context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    ids=context.user_data.get("result_ids",[])
    page=context.user_data.get("result_page",0)
    title=context.user_data.get("result_title","نتایج جستجو")
    batch=ids[page*5:(page+1)*5]
    if not batch:
        await context.bot.send_message(chat_id,"نتیجه دیگری وجود ندارد.")
        return
    for target in batch:
        u=get_user(target)
        if not u: continue
        status="🟢 آنلاین" if int(time.time())-(u["last_active"] or 0)<600 else "⚪️ آفلاین"
        caption=(f"👤 {html.escape(u['name'] or 'کاربر نکسورا')}\n"
                 f"🆔 {html.escape(u['letter_id'] or '---')}\n"
                 f"📍 {html.escape((u['province'] or '')+' / '+(u['city'] or ''))}\n"
                 f"🎂 {html.escape(str(u['age_group'] or '---'))}  {status}")
        await context.bot.send_message(chat_id,caption,parse_mode="HTML",reply_markup=inline([[("👤 مشاهده پروفایل","viewprof:"+str(target)),("❤️ لایک","like:"+str(target))]]))
    buttons=[]
    if (page+1)*5 < len(ids): buttons.append(("➡️ مشاهده ادامه لیست","results:next"))
    buttons.append(("🗂 مشاهده به‌صورت کشویی","results:carousel"))
    buttons.append(("🔙 بازگشت به جستجوی کاربران","results:menu"))
    await context.bot.send_message(chat_id,f"{title} — صفحه {page+1}",reply_markup=inline([buttons]))

# =====================================================
# CALLBACK HANDLER (اصلی)
# =====================================================

async def callbacks(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    await q.answer()
    uid = q.from_user.id
    data = q.data
    ensure_user(uid)

    # ----- راه‌اندازی مجدد حساب قبلی -----
    if data == "restart":
        await q.edit_message_text("در حال بازیابی حساب قبلی...")
        await continue_user_setup(update, context)
        return

    # ----- انتخاب بسته الماس -----
    if data.startswith("buycoins:"):
        package_key = data.split(":", 1)[1]
        package = COIN_PACKAGES.get(package_key)
        if not package:
            await q.message.reply_text("بسته نامعتبر است.")
            return
        with db() as con:
            cur = con.execute(
                "INSERT INTO coin_orders(uid, package_key, coins, price, status, created) VALUES(?,?,?,?,?,?)",
                (uid, package_key, package["coins"], package["price"], "awaiting_receipt", int(time.time()))
            )
            order_id = cur.lastrowid
        context.user_data["pending_payment_order"] = order_id
        price = f"{package['price']:,}".replace(",", "٬")
        await q.message.reply_text(
            f"💎 سفارش شارژ الماس آماده شد!\n\n"
            f"📦 بسته: {package['title']}\n"
            f"✨ تعداد الماس: {package['coins']:,}\n"
            f"💳 مبلغ پرداخت: {price} تومان\n"
            f"🏦 شماره کارت: <code>{PAYMENT_CARD}</code>\n"
            f"👤 به نام: {PAYMENT_CARDHOLDER}\n"
            f"🧾 کد سفارش: <b>#{order_id}</b>\n\n"
            "بعد از واریز، دکمه زیر را بزن تا تصویر رسید را برای بررسی مالک ارسال کنی.",
            parse_mode=ParseMode.HTML,
            reply_markup=inline([[('📨 ارسال فیش واریزی برای بررسی', f'receiptstart:{order_id}')], [('✖️ لغو سفارش', f'paycancel:{order_id}')]])
        )
        return

    # ----- شروع ارسال فیش و لغو سفارش -----
    if data.startswith("receiptstart:"):
        order_id = int(data.split(":", 1)[1])
        with db() as con:
            order = con.execute("SELECT id FROM coin_orders WHERE id=? AND uid=? AND status='awaiting_receipt'", (order_id, uid)).fetchone()
        if not order:
            await q.answer("این سفارش فعال نیست.", show_alert=True)
            return
        context.user_data["waiting_payment_receipt"] = order_id
        await q.message.reply_text("📸 لطفاً عکس واضح رسید واریزی را ارسال کن. برای لغو /cancel را بزن.")
        return
    if data.startswith("paycancel:"):
        order_id = int(data.split(":", 1)[1])
        with db() as con:
            con.execute("UPDATE coin_orders SET status='cancelled' WHERE id=? AND uid=? AND status='awaiting_receipt'", (order_id, uid))
        context.user_data.pop("pending_payment_order", None)
        context.user_data.pop("waiting_payment_receipt", None)
        await q.edit_message_text("سفارش لغو شد.")
        return

    # ----- تأیید یا رد رسید فقط توسط مالک -----
    if data.startswith("payapprove:") or data.startswith("payreject:"):
        if uid not in OWNER_IDS:
            await q.message.reply_text("این عملیات فقط برای مالک ربات مجاز است.")
            return
        try:
            order_id = int(data.split(":", 1)[1])
        except ValueError:
            await q.message.reply_text("شناسه سفارش نامعتبر است.")
            return
        with db() as con:
            order = con.execute("SELECT * FROM coin_orders WHERE id=?", (order_id,)).fetchone()
            if not order or order["status"] != "receipt_submitted":
                await q.message.reply_text("این سفارش قبلاً بررسی شده یا وجود ندارد.")
                return
            if data.startswith("payapprove:"):
                cur=con.execute(
                    "UPDATE coin_orders SET status='approved', reviewed=?, reviewer_uid=? WHERE id=? AND status='receipt_submitted'",
                    (int(time.time()), uid, order_id)
                )
                if cur.rowcount != 1:
                    await q.answer("این سفارش هم‌زمان بررسی شده است.",show_alert=True); return
                con.execute("UPDATE users SET coins=coins+? WHERE uid=?", (order["coins"], order["uid"]))
                outcome = "approved"
            else:
                cur=con.execute(
                    "UPDATE coin_orders SET status='rejected', reviewed=?, reviewer_uid=? WHERE id=? AND status='receipt_submitted'",
                    (int(time.time()), uid, order_id)
                )
                if cur.rowcount != 1:
                    await q.answer("این سفارش هم‌زمان بررسی شده است.",show_alert=True); return
                outcome = "rejected"
        if outcome == "approved":
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n✅ تأیید شد؛ الماس‌ها واریز شدند.", reply_markup=None)
            await context.bot.send_message(order["uid"], f"✅ پرداخت سفارش #{order_id} تأیید شد و {order['coins']} الماس به حسابت اضافه شد.")
        else:
            await q.edit_message_caption(caption=(q.message.caption or "") + "\n\n❌ رسید رد شد.", reply_markup=None)
            await context.bot.send_message(order["uid"], f"❌ رسید سفارش #{order_id} تأیید نشد. اگر اشتباهی رخ داده، از کیف پول دوباره سفارش ثبت کن.")
        return

    # ----- جنسیت -----
    if data.startswith("gender:"):
        gender = data.split(":")[1]
        if gender not in ("boy", "girl"):
            return
        if context.user_data.get("editing") == "gender":
            if not await notify_coin_charge(context, uid, "تغییر جنسیت پروفایل", 1):
                return
            update_user(uid, gender=gender)
            context.user_data.pop("editing", None)
            await q.edit_message_text("✅ جنسیت پروفایلت تغییر کرد. یک سکه بابت این فعالیت کسر شد.")
            return
        update_user(uid, gender=gender)
        await q.edit_message_text("جنسیت ثبت شد ✅")

        # بعد از ثبت جنسیت، عضویت کانال رو چک کن
        if await force_join(update, context):
            # اگر از قبل عضو بود، مستقیم برو مرحله قوانین
            u = get_user(uid)
            if not u["accepted"]:
                await context.bot.send_message(
                    uid,
                    RULES + "\n\nبرای ادامه قوانین رو تأیید کن.",
                    reply_markup=inline([[("✅ پذیرش قوانین", "accept")]])
                )
            else:
                await context.bot.send_message(
                    uid, WELCOME, parse_mode=ParseMode.MARKDOWN,
                    reply_markup=home_keyboard(uid)
                )
        return

    # ----- چک عضویت -----
    if data == "check_join":
        ok, missing = await check_all_memberships(context.bot, uid)
        if ok:
            u = get_user(uid)
            if not u["accepted"]:
                await q.edit_message_text(
                    RULES + "\n\nبرای ادامه قوانین رو تأیید کن.",
                    reply_markup=inline([[("✅ پذیرش قوانین", "accept")]])
                )
            else:
                await q.edit_message_text("عضویت در همه کانال‌ها تأیید شد ✅")
                await context.bot.send_message(
                    uid, WELCOME, parse_mode=ParseMode.MARKDOWN,
                    reply_markup=home_keyboard(uid)
                )
        else:
            await q.answer(
                "هنوز در همه کانال‌ها عضو نشدی!\n"
                "ربات باید ادمین کانال‌ها باشه.",
                show_alert=True
            )
            try:
                await q.edit_message_reply_markup(reply_markup=join_keyboard(missing))
            except Exception:
                pass
        return

    # ----- پذیرش قوانین -----
    if data == "accept":
        ref_to_notify = None
        with db() as con:
            con.execute("UPDATE users SET accepted=1 WHERE uid=?", (uid,))
            claim = con.execute(
                "SELECT referrer_uid, rewarded FROM referral_claims WHERE referred_uid=?",
                (uid,)
            ).fetchone()
            if claim and not claim["rewarded"] and claim["referrer_uid"] != uid:
                con.execute(
                    "UPDATE users SET coins=coins+15 WHERE uid=?",
                    (claim["referrer_uid"],)
                )
                con.execute(
                    "UPDATE referral_claims SET rewarded=1 WHERE referred_uid=? AND rewarded=0",
                    (uid,)
                )
                ref_to_notify = claim["referrer_uid"]

        if ref_to_notify:
            try:
                await context.bot.send_message(
                    ref_to_notify, "🎉 یک نفر با لینک دعوتت عضو شد و ۱۵ الماس گرفتی!"
                )
            except TelegramError:
                log.warning("Referral reward notification failed for %s", ref_to_notify)

        await q.edit_message_text("ثبت‌نام انجام شد ✅")
        await context.bot.send_message(
            uid, WELCOME, parse_mode=ParseMode.MARKDOWN,
            reply_markup=home_keyboard(uid)
        )
        return

    # ----- پیدا کردن مخاطب -----
    if data.startswith("find:"):
        pref = data.split(":")[1]
        await q.edit_message_text("در حال جستجو...")
        await find_partner(uid, context, pref)
        return

    # ----- بازکردن پروفایل مخاطب از پیام اتصال -----
    if data.startswith("chatprofile:"):
        target = int(data.split(":", 1)[1])
        await show_profile(update, context, target_uid=target, viewer_uid=uid)
        return

    # ----- پروفایل -----
    if data == "profile:start":
        await start_profile_completion(update, context)
        return

    if data.startswith("prov:"):
        await profile_province_callback(update, context)
        return

    if data.startswith("citypage:"):
        page=int(data.split(":",1)[1]); province=context.user_data.get("selected_province","")
        cities=CITIES.get(province,[province])
        await q.edit_message_text(f"🏘 شهر خودت در استان {province} رو انتخاب کن (صفحه {page+1} از {(len(cities)+39)//40}):",reply_markup=city_page_markup(province,page))
        return
    if data.startswith("cityidx:") or data.startswith("city:"):
        await profile_city_callback(update, context)
        return

    # ----- لایک -----
    if data.startswith("like:"):
        target = int(data.split(":")[1])
        if target == uid:
            await q.answer("نمی‌تونی خودت رو لایک کنی.", show_alert=True)
            return
        with db() as con:
            already = con.execute("SELECT 1 FROM likes WHERE liker=? AND liked=?", (uid, target)).fetchone()
        if already:
            await q.answer("قبلاً این پروفایل رو لایک کردی؛ لایک تکراری ثبت نمی‌شه.", show_alert=True)
            return
        if not await notify_coin_charge(context, uid, "لایک‌کردن پروفایل", 1):
            return
        with db() as con:
            exists = con.execute(
                "SELECT 1 FROM likes WHERE liker=? AND liked=?", (uid, target)
            ).fetchone()
            if exists:
                await q.answer("این لایک قبلاً ثبت شده است.", show_alert=True)
                return
            con.execute(
                "INSERT INTO likes(liker, liked, created) VALUES(?,?,?)",
                (uid, target, int(time.time()))
            )
        viewer = get_user(uid)
        name = viewer["name"] or viewer["letter_id"] or str(uid)
        try:
            await context.bot.send_message(
                target,
                f"❤️ شما توسط {html.escape(name)} لایک شدید!\n"
                "می‌خوای باهاش مچ بشی؟",
                reply_markup=inline([
                    [("✅ قبول و شروع چت", f"match:{uid}"),
                     ("❌ رد", f"rejectlike:{uid}")]
                ])
            )
        except Exception:
            pass
        with db() as con:
            total_likes = con.execute("SELECT COUNT(*) FROM likes WHERE liked=?", (target,)).fetchone()[0]
        await q.answer(f"لایک ثبت شد ❤️ مجموع لایک‌ها: {total_likes}", show_alert=True)
        return

    # ----- مچ بعد از لایک -----
    if data.startswith("match:"):
        other = int(data.split(":")[1])
        if other == uid or is_blocked(uid, other) or get_peer(uid) or get_peer(other):
            await q.answer("در حال حاضر امکان شروع این چت وجود ندارد.", show_alert=True)
            return
        # اتصال مستقیم
        now = int(time.time())
        with db() as con:
            con.execute("DELETE FROM waiting WHERE uid IN (?,?)", (uid, other))
            con.execute(
                "INSERT OR REPLACE INTO chats(uid, peer, started, secret) VALUES(?,?,?,1)",
                (uid, other, now)
            )
            con.execute(
                "INSERT OR REPLACE INTO chats(uid, peer, started, secret) VALUES(?,?,?,1)",
                (other, uid, now)
            )
        await q.edit_message_text("مچ شدید! چت شروع شد 🟢")
        await send_match_messages(context, uid, other)
        await send_match_messages(context, other, uid)
        await context.bot.send_message(uid, "⏳ امکان قطع اتصال پس از ۶ ثانیه فعال می‌شود.", reply_markup=chat_keyboard(), protect_content=True)
        await context.bot.send_message(other, "⏳ امکان قطع اتصال پس از ۶ ثانیه فعال می‌شود.", reply_markup=chat_keyboard(), protect_content=True)
        return

    if data.startswith("rejectlike:"):
        await q.edit_message_text("رد شد.")
        return

    # ----- درخواست چت -----
    if data.startswith("chatreq:"):
        target = int(data.split(":")[1])
        if target == uid or is_blocked(uid, target) or get_peer(uid) or get_peer(target):
            await q.answer("در حال حاضر امکان ارسال درخواست به این کاربر وجود ندارد.", show_alert=True)
            return
        with db() as con:
            pending = con.execute("SELECT 1 FROM requests WHERE sender=? AND receiver=? AND type='chat'", (uid, target)).fetchone()
        if pending:
            await q.answer("درخواست قبلی هنوز در انتظار پاسخ است.", show_alert=True)
            return
        if not await notify_coin_charge(context, uid, "ارسال درخواست چت", 1):
            return
        with db() as con:
            con.execute(
                "INSERT OR IGNORE INTO requests(sender, receiver, type) VALUES(?,?,?)",
                (uid, target, "chat")
            )
        try:
            await context.bot.send_message(
                target,
                "🤝 یک نفر بهت درخواست چت داده.",
                reply_markup=inline([
                    [("✅ قبول", f"acceptchat:{uid}"),
                     ("❌ رد", f"rejectchat:{uid}")]
                ])
            )
        except Exception:
            pass
        await q.answer("درخواست ارسال شد.")
        return

    if data.startswith("acceptchat:"):
        other = int(data.split(":")[1])
        if other == uid or is_blocked(uid, other) or get_peer(uid) or get_peer(other):
            await q.answer("این درخواست دیگر قابل پذیرش نیست.", show_alert=True)
            return
        now = int(time.time())
        with db() as con:
            con.execute("DELETE FROM requests WHERE sender=? AND receiver=? AND type='chat'", (other, uid))
            con.execute(
                "INSERT OR REPLACE INTO chats(uid, peer, started, secret) VALUES(?,?,?,1)",
                (uid, other, now)
            )
            con.execute(
                "INSERT OR REPLACE INTO chats(uid, peer, started, secret) VALUES(?,?,?,1)",
                (other, uid, now)
            )
        await q.edit_message_text("درخواست قبول شد. چت شروع شد.")
        await send_match_messages(context, uid, other)
        await send_match_messages(context, other, uid)
        await context.bot.send_message(uid, "⏳ امکان قطع اتصال پس از ۶ ثانیه فعال می‌شود.", reply_markup=chat_keyboard(), protect_content=True)
        await context.bot.send_message(other, "⏳ امکان قطع اتصال پس از ۶ ثانیه فعال می‌شود.", reply_markup=chat_keyboard(), protect_content=True)
        return

    if data.startswith("rejectchat:"):
        other = int(data.split(":")[1])
        with db() as con:
            con.execute("DELETE FROM requests WHERE sender=? AND receiver=? AND type='chat'", (other, uid))
        await q.edit_message_text("درخواست رد شد.")
        try:
            await context.bot.send_message(other, "❌ طرف مقابل درخواست چت شما را رد کرد.")
        except Exception:
            pass
        return

    # ----- امتیاز -----
    if data.startswith("rate:"):
        parts = data.split(":")
        score = int(parts[1])
        target = int(parts[2])
        if target == uid:
            await q.answer("نمی‌تونی به خودت امتیاز بدی.", show_alert=True)
            return
        with db() as con:
            existing_rating = con.execute("SELECT score FROM ratings WHERE rater=? AND rated=?", (uid, target)).fetchone()
        if not existing_rating or existing_rating["score"] != score:
            if not await notify_coin_charge(context, uid, "ثبت یا تغییر امتیاز کاربر", 1):
                return
        with db() as con:
            con.execute("INSERT OR REPLACE INTO ratings(rater, rated, score, created) VALUES(?,?,?,?)",
                        (uid, target, score, int(time.time())))
        label = "مثبت ➕" if score == 1 else "منفی ➖"
        await q.answer(f"شما برای این کاربر امتیاز {label} ثبت کردید.", show_alert=True)
        return

    # ----- بلاک -----
    if data.startswith("blockask:"):
        target = int(data.split(":")[1])
        await q.answer()
        await context.bot.send_message(uid, "🔒 آیا مطمئنی می‌خوای این کاربر رو بلاک کنی؟",
            reply_markup=inline([[("✅ بله، بلاک کن", f"blockconfirm:{target}"), ("❌ انصراف", "cancel_action")]]))
        return

    if data.startswith("blockconfirm:"):
        target = int(data.split(":")[1])
        with db() as con:
            exists = con.execute("SELECT 1 FROM blocks WHERE uid=? AND peer=?", (uid, target)).fetchone()
            if exists:
                con.execute("DELETE FROM blocks WHERE uid=? AND peer=?", (uid, target))
                blocked_now = False
            else:
                con.execute("INSERT OR IGNORE INTO blocks(uid,peer) VALUES(?,?)", (uid, target))
                blocked_now = True
                con.execute("DELETE FROM waiting WHERE uid IN (?,?)", (uid, target))
                con.execute("DELETE FROM chats WHERE (uid=? AND peer=?) OR (uid=? AND peer=?)", (uid, target, target, uid))
        actor = get_user(uid); target_user = get_user(target)
        actor_id = (actor["letter_id"] if actor else "NX-??????") or "NX-??????"
        target_id = (target_user["letter_id"] if target_user else "NX-??????") or "NX-??????"
        if blocked_now:
            await q.edit_message_text(f"✅ شناسه {html.escape(target_id)} مسدود شد.")
            try:
                await context.bot.send_message(target, f"🚫 کاربر {html.escape(actor_id)} شما را مسدود کرد.")
            except TelegramError:
                pass
        else:
            await q.edit_message_text(f"✅ مسدودسازی {html.escape(target_id)} برداشته شد.")
        return

    # ----- گزارش -----
    if data.startswith("reportask:"):
        target = int(data.split(":")[1])
        await q.answer()
        await context.bot.send_message(uid, "🚫 گزارش کاربر\nچطور می‌خوای گزارش بدی؟",
            reply_markup=inline([[("📝 گزارش متنی", f"reporttext:{target}"), ("🖼 گزارش تصویری", f"reportphoto:{target}")], [("❌ انصراف", "cancel_action")]]))
        return

    if data.startswith("reporttext:"):
        target = int(data.split(":")[1])
        context.user_data["waiting_report_text"] = target
        await q.answer()
        await context.bot.send_message(uid, "📝 متن گزارش تخلف رو بنویس و ارسال کن:")
        return

    if data.startswith("reportphoto:"):
        target = int(data.split(":")[1])
        context.user_data["waiting_report_photo"] = target
        await q.answer()
        await context.bot.send_message(uid, "🖼 عکس مربوط به تخلف رو ارسال کن:")
        return

    if data == "cancel_action":
        try:
            await q.edit_message_text("لغو شد.")
        except Exception:
            await q.answer("لغو شد.")
        return

    # ----- افزودن به مخاطبین -----
    if data.startswith("addfriend:"):
        target = int(data.split(":")[1])
        with db() as con:
            exists = con.execute("SELECT 1 FROM friends WHERE uid=? AND peer=?", (uid, target)).fetchone()
        if not exists:
            if not await notify_coin_charge(context, uid, "افزودن کاربر به مخاطبین", 1):
                return
            with db() as con:
                con.execute("INSERT OR IGNORE INTO friends VALUES(?,?)", (uid, target))
        await q.answer("✅ به مخاطبین اضافه شد. از بخش «فعالیت من» می‌تونی ببینیش.", show_alert=True)
        return

    # ----- اطلاع اتمام چت -----
    if data.startswith("notifyend:"):
        target = int(data.split(":")[1])
        with db() as con:
            exists = con.execute("SELECT 1 FROM notify_end WHERE uid=? AND target=?", (uid, target)).fetchone()
        if not exists:
            if not await notify_coin_charge(context, uid, "فعال‌کردن اعلان پایان چت", 1):
                return
            with db() as con:
                con.execute("INSERT OR IGNORE INTO notify_end VALUES(?,?)", (uid, target))
        await q.answer("✅ انجام شد. به محض اتمام چت به شما اطلاع داده خواهد شد.", show_alert=True)
        return

    # ----- خرید سکه برای دیگری -----
    if data.startswith("giftcoins:"):
        target = int(data.split(":")[1])
        context.user_data["gift_target"] = target
        await q.answer()
        target_user = get_user(target)
        target_letter = (target_user["letter_id"] if target_user else "کاربر NEXORA") or "کاربر NEXORA"
        await context.bot.send_message(uid,
            f"🎁 خرید الماس برای کاربر `{target_letter}`\nبسته مورد نظرت رو انتخاب کن:",
            parse_mode="Markdown", reply_markup=coin_packages_keyboard())
        return

    # ----- پیام دایرکت -----
    if data.startswith("msg:"):
        target = int(data.split(":")[1])
        context.user_data["waiting_direct_msg"] = target
        await q.answer()
        await context.bot.send_message(uid,
            "📩 هر چیزی که می‌خوای برای این کاربر بفرستی رو ارسال کن (متن، عکس یا ویس).\nحداکثر حدود ۵۰ کلمه.\nبعد از ارسال، ۱ سکه ازت کسر می‌شه.")
        return

    # ----- ویرایش پروفایل -----
    if data.startswith("edit:"):
        field = data.split(":")[1]
        context.user_data["editing"] = field
        if field == "name":
            await q.message.reply_text("نام جدید رو بفرست (۲ تا ۲۴ حرف):")
        elif field == "bio":
            u = get_user(uid)
            if u["coins"] < 1:
                await q.answer("برای تغییر بیو ۱ سکه لازم است.", show_alert=True)
                return
            await q.message.reply_text("بیوی جدید رو بفرست (حداکثر ۱۶۰ حرف):")
        elif field == "photo":
            await q.message.reply_text("عکس جدید پروفایل رو بفرست:")
        elif field == "video":
            await q.message.reply_text("ویدیوی پروفایل رو بفرست (برای ثبت آن ۱ سکه کسر می‌شود):")
        elif field == "age":
            await q.message.reply_text("سن جدیدت را به‌صورت عددی بین ۹ تا ۹۹ بفرست:")
        elif field == "gender":
            await q.message.reply_text("جنسیت جدیدت رو انتخاب کن:", reply_markup=gender_keyboard())
        elif field == "location":
            kb = ReplyKeyboardMarkup(
                [[KeyboardButton("📍 ارسال موقعیت", request_location=True)]],
                resize_keyboard=True, one_time_keyboard=True
            )
            await q.message.reply_text("موقعیت جدید رو ارسال کن:", reply_markup=kb)
        return

    # ----- اکسپلور -----
    if data.startswith("explore:"):
        # explore:girl / explore:boy / explore:any
        pref = data.split(":")[1]
        if not await notify_coin_charge(context, uid, "شروع اکسپلور کاربران", 1):
            return

        context.user_data["explore_pref"] = pref
        context.user_data["explore_step"] = "province"
        # استان‌ها
        rows = [[InlineKeyboardButton("همه استان‌ها", callback_data="exprov:ALL")]]
        for i in range(0, len(PROVINCES), 2):
            row = []
            for p in PROVINCES[i:i+2]:
                row.append(InlineKeyboardButton(p, callback_data=f"exprov:{p}"))
            rows.append(row)
        await q.edit_message_text(
            "استان مورد نظرت رو انتخاب کن (یا همه):",
            reply_markup=InlineKeyboardMarkup(rows)
        )
        return

    # ----- جستجوی نزدیکان: فاصله سپس جنسیت -----
    if data.startswith("near:"):
        km = int(data.split(":")[1])
        context.user_data["near_km"] = km
        await q.edit_message_text(f"افراد تا فاصله {km} کیلومتری؛ چه کسانی را نشان بدهم؟", reply_markup=inline([[("👧 فقط دخترها", "neargender:girl"), ("👦 فقط پسرها", "neargender:boy")], [("👥 همه", "neargender:any")]]))
        return
    if data.startswith("neargender:"):
        pref = data.split(":",1)[1]
        km = int(context.user_data.get("near_km", 10))
        me = get_user(uid)
        if me is None or me["lat"] is None or me["lon"] is None:
            await q.edit_message_text("برای جستجوی افراد نزدیک، ابتدا از پروفایل، موقعیت مکانی‌ات را ثبت کن.")
            return
        if not await notify_coin_charge(context, uid, "جستجوی افراد نزدیک", 1):
            return
        clauses = ["accepted=1", "banned=0", "profile_complete=1", "uid!=?", "lat IS NOT NULL", "lon IS NOT NULL"]
        params = [uid]
        if pref in ("girl", "boy"):
            clauses.append("gender=?"); params.append(pref)
        with db() as con:
            candidates = con.execute("SELECT uid,lat,lon FROM users WHERE " + " AND ".join(clauses), params).fetchall()
        found=[]
        for r in candidates:
            d=haversine(me["lat"],me["lon"],r["lat"],r["lon"])
            if 0 <= d <= km and not is_blocked(uid,r["uid"]): found.append((d,r["uid"]))
        found.sort()
        context.user_data["result_ids"]=[x[1] for x in found]
        context.user_data["result_page"]=0
        context.user_data["result_title"]=f"افراد نزدیک تا {km} کیلومتر"
        await q.edit_message_text(f"📍 {len(found)} نفر پیدا شدند.")
        await send_result_page(uid, context, q.message.chat_id)
        return

    # ----- جستجوی مخاطب خاص -----
    if data == "direct:start":
        context.user_data["waiting_direct_id"] = True
        await q.message.reply_text("شناسه حروفی فرد موردنظرت را بفرست؛ مثلاً NX-ABC123")
        return
    if data.startswith("directaccept:") or data.startswith("directreject:"):
        sender=int(data.split(":",1)[1])
        if data.startswith("directaccept:") and (sender == uid or is_blocked(uid, sender) or get_peer(uid) or get_peer(sender)):
            await q.answer("این درخواست دیگر قابل پذیرش نیست.", show_alert=True)
            return
        with db() as con:
            con.execute("DELETE FROM requests WHERE sender=? AND receiver=? AND type='direct'",(sender,uid))
        if data.startswith("directaccept:"):
            now=int(time.time())
            with db() as con:
                con.execute("INSERT OR REPLACE INTO chats(uid,peer,started,secret) VALUES(?,?,?,1)",(uid,sender,now))
                con.execute("INSERT OR REPLACE INTO chats(uid,peer,started,secret) VALUES(?,?,?,1)",(sender,uid,now))
            await q.edit_message_text("درخواست پذیرفته شد؛ چت آغاز شد 💬")
            await send_match_messages(context, sender, uid)
            await send_match_messages(context, uid, sender)
            await context.bot.send_message(sender, "⏳ امکان قطع اتصال پس از ۶ ثانیه فعال می‌شود.", reply_markup=chat_keyboard(), protect_content=True)
            await context.bot.send_message(uid, "⏳ امکان قطع اتصال پس از ۶ ثانیه فعال می‌شود.", reply_markup=chat_keyboard(), protect_content=True)
        else:
            await q.edit_message_text("درخواست رد شد.")
            await context.bot.send_message(sender,"درخواست اتصال شما پذیرفته نشد.")
        return

    # ----- آمار و فهرست کاربران -----
    if data == "users:new" or data == "users:nochat":
        if not await notify_coin_charge(context, uid, "جستجوی فهرست کاربران", 1):
            return
        cutoff=int(time.time())-(48*3600 if data=="users:new" else 0)
        with db() as con:
            if data=="users:new":
                rows=con.execute("SELECT uid FROM users WHERE accepted=1 AND profile_complete=1 AND banned=0 AND created>=? AND uid!=? ORDER BY created DESC LIMIT 50",(cutoff,uid)).fetchall()
                title="کاربران تازه‌وارد در ۴۸ ساعت اخیر"
            else:
                rows=con.execute("SELECT u.uid FROM users u WHERE u.accepted=1 AND u.profile_complete=1 AND u.banned=0 AND u.uid!=? AND NOT EXISTS(SELECT 1 FROM chats c WHERE c.uid=u.uid) ORDER BY u.last_active DESC LIMIT 50",(uid,)).fetchall()
                title="کاربران بدون چت فعال"
        context.user_data["result_ids"]=[r["uid"] for r in rows]
        context.user_data["result_page"]=0
        context.user_data["result_title"]=title
        await q.edit_message_text(f"{title}: {len(rows)} نفر")
        await send_result_page(uid,context,q.message.chat_id)
        return
    if data.startswith("mystats:"):
        kind=data.split(":",1)[1]
        with db() as con:
            if kind=="likes":
                n=con.execute("SELECT COUNT(*) FROM likes WHERE liked=?",(uid,)).fetchone()[0]
                label="لایک‌هایی که دریافت کرده‌ای"
            else:
                today=datetime.now().strftime("%Y-%m-%d")
                start_day=int(datetime.now().replace(hour=0,minute=0,second=0,microsecond=0).timestamp())
                n=con.execute("SELECT COUNT(*) FROM chats WHERE uid=? AND started>=?",(uid,start_day)).fetchone()[0]
                label="شروع چت‌های امروز"
        await q.message.reply_text(f"📊 {label}: {n}")
        return
    if data in ("sameprovince", "sameage"):
        context.user_data["same_search_kind"] = data
        await q.edit_message_text("چه کسانی را نشان بدهم؟",reply_markup=inline([[("👧 فقط دخترها", "samegender:girl"),("👦 فقط پسرها", "samegender:boy")],[("👥 همه", "samegender:any")]]))
        return
    if data.startswith("samegender:"):
        pref=data.split(":",1)[1]; kind=context.user_data.get("same_search_kind","sameprovince")
        me=get_user(uid)
        col="province" if kind=="sameprovince" else "age_group"
        val=me[col] if me else ""
        title="هم‌استانی‌ها" if kind=="sameprovince" else "هم‌سن‌ها"
        if not val:
            await q.answer("ابتدا استان یا سن را در پروفایلت کامل کن.",show_alert=True); return
        if not await notify_coin_charge(context, uid, "جستجوی هم‌استانی‌ها/هم‌سن‌ها", 1):
            return
        gender_sql=""; params=[val,uid]
        if pref in ("girl","boy"):
            gender_sql="AND gender=?"; params.append(pref)
        with db() as con:
            rows=con.execute(f"SELECT uid FROM users WHERE {col}=? AND uid!=? AND accepted=1 AND profile_complete=1 AND banned=0 {gender_sql} ORDER BY last_active DESC LIMIT 50",params).fetchall()
        context.user_data["result_ids"]=[r["uid"] for r in rows]; context.user_data["result_page"]=0; context.user_data["result_title"]=title
        await q.edit_message_text(f"{title}: {len(rows)} نفر")
        await send_result_page(uid,context,q.message.chat_id)
        return

    # ----- جستجوی پیشرفته: جنسیت و بازه سن و استان -----
    if data == "adv:start":
        await q.edit_message_text("چه کسانی را می‌خواهی پیدا کنی؟",reply_markup=inline([[("👧 دخترها • ۱ سکه", "adv:girl"),("👦 پسرها • ۱ سکه", "adv:boy")],[("👥 همه • ۱ سکه", "adv:any")]]))
        return
    if data.startswith("adv:"):
        pref = data.split(":")[1]
        if not await notify_coin_charge(context, uid, "جستجوی پیشرفته کاربران", 1):
            return
        context.user_data["adv_pref"] = pref
        context.user_data["waiting_adv_age"] = True
        await q.edit_message_text("بازه سنی را به شکل نمونه بفرست: ۱۸-۲۵")
        return
    if data.startswith("advprov:"):
        prov = data[8:]
        pref = context.user_data.get("adv_pref", "any")
        age_min,age_max=context.user_data.get("adv_age",(18,99))
        gender_filter = ""
        params = [uid,age_min,age_max]
        if pref == "girl": gender_filter = "AND gender='girl'"
        elif pref == "boy": gender_filter = "AND gender='boy'"
        prov_filter = ""
        if prov != "ALL": prov_filter = "AND province=?"; params.append(prov)
        with db() as con:
            rows = con.execute(f"SELECT uid FROM users WHERE accepted=1 AND banned=0 AND profile_complete=1 AND uid!=? AND CAST(age_group AS INTEGER) BETWEEN ? AND ? {gender_filter} {prov_filter} ORDER BY last_active DESC LIMIT 50", params).fetchall()
        context.user_data["result_ids"]=[r["uid"] for r in rows]; context.user_data["result_page"]=0; context.user_data["result_title"]="نتایج جستجوی پیشرفته"
        await q.edit_message_text(f"🔍 {len(rows)} کاربر پیدا شد.")
        await send_result_page(uid,context,q.message.chat_id)
        return

    if data == "results:next":
        context.user_data["result_page"] = context.user_data.get("result_page",0)+1
        await send_result_page(uid,context,q.message.chat_id)
        return
    if data == "results:carousel":
        ids=context.user_data.get("result_ids",[]); page=context.user_data.get("result_page",0)
        ids=ids[page*5:(page+1)*5]
        for target in ids:
            await show_profile(update,context,target_uid=target,viewer_uid=uid)
        return
    if data == "results:menu":
        await q.message.reply_text("🔎 جستجوی کاربران",reply_markup=inline([[("💌 مخاطب خاص", "direct:start")],[("🏙 هم‌استانی‌ها", "sameprovince"),("🎂 هم‌سن‌ها", "sameage")],[("🔍 جستجوی پیشرفته", "adv:start")],[("🆕 کاربران جدید", "users:new"),("💬 بدون چت", "users:nochat")],[("❤️ لایک‌های من", "mystats:likes"),("📊 چت‌های امروز", "mystats:chats")]]))
        return

    # ----- جستجوی پیشرفته قدیمی (حفظ سازگاری) -----
    if data.startswith("advlegacy:"):

        pref = data.split(":")[1]
        context.user_data["adv_pref"] = pref
        rows = [[InlineKeyboardButton("همه استان‌ها", callback_data="advprov:ALL")]]
        for i in range(0, len(PROVINCES), 2):
            row = []
            for p in PROVINCES[i:i+2]:
                row.append(InlineKeyboardButton(p, callback_data=f"advprov:{p}"))
            rows.append(row)
        await q.edit_message_text(
            "استان مورد نظرت رو انتخاب کن:",
            reply_markup=InlineKeyboardMarkup(rows)
        )
        return

    if data.startswith("advprov:"):
        prov = data[8:]
        pref = context.user_data.get("adv_pref", "any")
        gender_filter = ""
        params = []
        if pref == "girl":
            gender_filter = "AND gender='girl'"
        elif pref == "boy":
            gender_filter = "AND gender='boy'"
        prov_filter = ""
        if prov != "ALL":
            prov_filter = "AND province=?"
            params.append(prov)

        with db() as con:
            rows = con.execute(f"""
                SELECT uid, name, letter_id, gender, province, city, last_active
                FROM users
                WHERE accepted=1 AND banned=0 AND profile_complete=1
                  AND uid != ?
                  {gender_filter} {prov_filter}
                ORDER BY last_active DESC LIMIT 15
            """, [uid] + params).fetchall()

        if not rows:
            await q.edit_message_text("کاربری با این فیلتر پیدا نشد.")
            return

        await q.edit_message_text(f"🔍 {len(rows)} کاربر پیدا شد:")
        for r in rows:
            status = "🟢 آنلاین" if (int(time.time()) - (r["last_active"] or 0)) < 600 else "⚪️ آفلاین"
            await context.bot.send_message(
                uid,
                f"👤 {html.escape(r['name'] or '.....')}\n"
                f"🆔 {r['letter_id'] or '.....'}\n"
                f"🏙 {r['province'] or ''} - {r['city'] or ''}\n"
                f"{status}",
                parse_mode="HTML",
                reply_markup=inline([
                    [("👤 مشاهده پروفایل", f"viewprof:{r['uid']}"),
                     ("❤️ لایک", f"like:{r['uid']}")]
                ])
            )
        return

    if data.startswith("viewprof:"):
        target = int(data.split(":")[1])
        await show_profile(update, context, target_uid=target, viewer_uid=uid)
        return

    if data.startswith("activity:"):
        kind = data.split(":")[1]
        if kind in ("friends", "likes"):
            if not await notify_coin_charge(context, uid, "مشاهده فهرست مخاطبین/لایک‌ها", 1):
                return
        with db() as con:
            if kind == "friends":
                rows = con.execute("SELECT peer FROM friends WHERE uid=? LIMIT 30", (uid,)).fetchall()
                title = "👥 مخاطبین شما"
                ids = [r["peer"] for r in rows]
            elif kind == "likes":
                rows = con.execute("SELECT liked FROM likes WHERE liker=? ORDER BY created DESC LIMIT 30", (uid,)).fetchall()
                title = "❤️ کاربرانی که لایک کردید"
                ids = [r["liked"] for r in rows]
            else:
                rows = con.execute("SELECT peer FROM blocks WHERE uid=? LIMIT 30", (uid,)).fetchall()
                title = "🔒 کاربران بلاک‌شده"
                ids = [r["peer"] for r in rows]
        if not ids:
            await q.edit_message_text(f"{title}\n\nهنوز کسی در این لیست نیست.")
            return
        await q.edit_message_text(f"{title} ({len(ids)} نفر)")
        for target in ids[:10]:
            u = get_user(target)
            if not u: continue
            name = html.escape(u["name"] or u["letter_id"] or str(target))
            await context.bot.send_message(uid, f"👤 {name}\n🆔 <code>{html.escape(u['letter_id'] or '---')}</code>",
                parse_mode="HTML", reply_markup=inline([[("👤 مشاهده پروفایل", f"viewprof:{target}")]]))
        return

    if data == "explore_more":
        if not await notify_coin_charge(context, uid, "ادامه اکسپلور کاربران", 1):
            return
        context.user_data["explore_remaining"] = 6
        await q.edit_message_text("ادامه اکسپلور فعال شد.")
        await show_next_explore(uid, context, update)
        return

    if data == "explore_stop":
        context.user_data.pop("explore_list", None)
        context.user_data.pop("explore_remaining", None)
        await q.edit_message_text("اکسپلور پایان یافت.")
        return

    if data == "explore_skip":
        await show_next_explore(uid, context, update)
        return

    if data.startswith("exprov:"):
        prov = data[7:]
        context.user_data["explore_province"] = prov
        # شروع نمایش
        await start_explore(uid, context, update)
        return


async def start_explore(uid: int, context: ContextTypes.DEFAULT_TYPE, update: Update):
    pref = context.user_data.get("explore_pref", "any")
    prov = context.user_data.get("explore_province", "ALL")

    with db() as con:
        gender_filter = ""
        if pref == "girl":
            gender_filter = "AND gender='girl'"
        elif pref == "boy":
            gender_filter = "AND gender='boy'"

        prov_filter = ""
        params = [uid]
        if prov != "ALL":
            prov_filter = "AND province=?"
            params.append(prov)

        rows = con.execute(f"""
            SELECT uid FROM users
            WHERE accepted=1 AND banned=0 AND profile_complete=1
              AND uid != ?
              {gender_filter} {prov_filter}
            ORDER BY RANDOM() LIMIT 30
        """, params).fetchall()

    shown = set()
    context.user_data["explore_list"] = [r["uid"] for r in rows]
    context.user_data["explore_index"] = 0
    context.user_data["explore_remaining"] = 6

    await show_next_explore(uid, context, update)


async def show_next_explore(uid: int, context: ContextTypes.DEFAULT_TYPE, update: Update):
    lst = context.user_data.get("explore_list", [])
    idx = context.user_data.get("explore_index", 0)
    remaining = context.user_data.get("explore_remaining", 0)

    if remaining <= 0:
        kb = inline([
            [("✅ ادامه با ۱ سکه", "explore_more"),
             ("❌ قطع", "explore_stop")]
        ])
        msg = update.effective_message if update.effective_message else update.callback_query.message
        await msg.reply_text(
            "۶ پروفایل دیدی. برای ادامه ۱ سکه دیگه لازم است.",
            reply_markup=kb
        )
        return

    if idx >= len(lst):
        await update.effective_message.reply_text("کاربر بیشتری پیدا نشد.")
        return

    target = lst[idx]
    context.user_data["explore_index"] = idx + 1
    context.user_data["explore_remaining"] = remaining - 1

    # نمایش پروفایل با دکمه‌های اکسپلور
    u = get_user(target)
    name = u["name"] or "....."
    text = f"""
🧭 اکسپلور

👤 {html.escape(name)}
🏙 {html.escape(u['province'] or '.....')} - {html.escape(u['city'] or '.....')}
📝 {html.escape(u['bio'] or '.....')}
"""
    kb = inline([
        [
            ("❤️ لایک", f"like:{target}"),
            ("🤝 درخواست چت", f"chatreq:{target}")
        ],
        [("⏭ رد کردن", "explore_skip")]
    ])

    msg = update.callback_query.message if update.callback_query else update.effective_message
    photo = u["photo_file_id"]
    try:
        if photo:
            await msg.reply_photo(photo, caption=text, parse_mode="HTML", reply_markup=kb, protect_content=True)
        else:
            gender_emoji = "🙋‍♂️" if u["gender"] == "boy" else "🙋‍♀️"
            await msg.reply_text(f"{gender_emoji}\n\n{text}", parse_mode="HTML", reply_markup=kb, protect_content=True)
    except Exception:
        await msg.reply_text(text, parse_mode="HTML", reply_markup=kb, protect_content=True)


# =====================================================
# MESSAGE HANDLER
# =====================================================

async def message_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    uid = update.effective_user.id
    text = (msg.text or "").strip()

    ensure_user(uid)
    update_user(uid, last_active=int(time.time()))

    # چک مداوم عضویت در کانال‌ها (به جز مراحل اولیه ثبت‌نام)
    u = get_user(uid)
    if u and u["accepted"] and u["gender"] and not is_admin(uid, update.effective_user.username):
        ok, missing = await check_all_memberships(context.bot, uid)
        if not ok:
            await msg.reply_text(
                "⚠️ شما از یک یا چند کانال اجباری خارج شدید!\n"
                "برای ادامه استفاده از ربات دوباره عضو شوید:",
                reply_markup=join_keyboard(missing)
            )
            return

    # دریافت گزارش متنی
    if context.user_data.get("waiting_report_text"):
        target = context.user_data.pop("waiting_report_text")
        reason = (text or "بدون توضیح")[:500]
        with db() as con:
            con.execute("INSERT INTO reports(reporter, reported, reason, created) VALUES(?,?,?,?)",
                        (uid, target, reason, int(time.time())))
        await msg.reply_text("✅ گزارش شما ارسال شد و به آن رسیدگی می‌شود.")
        report_msg = f"🚨 گزارش متنی جدید\nگزارش‌دهنده: {uid}\nمتخلف: {target}\nدلیل:\n{reason}"
        for admin_id in OWNER_IDS:
            try:
                await context.bot.send_message(admin_id, report_msg)
            except Exception:
                pass
        return

    # دریافت گزارش تصویری
    if context.user_data.get("waiting_report_photo"):
        if not msg.photo:
            await msg.reply_text("لطفاً یک عکس ارسال کن.")
            return
        target = context.user_data.pop("waiting_report_photo")
        with db() as con:
            con.execute("INSERT INTO reports(reporter, reported, reason, created) VALUES(?,?,?,?)",
                        (uid, target, "گزارش تصویری", int(time.time())))
        await msg.reply_text("✅ گزارش تصویری شما ارسال شد و به آن رسیدگی می‌شود.")
        caption = f"🚨 گزارش تصویری جدید\nگزارش‌دهنده: {uid}\nمتخلف: {target}"
        for admin_id in OWNER_IDS:
            try:
                await context.bot.send_photo(admin_id, photo=msg.photo[-1].file_id, caption=caption)
            except Exception:
                pass
        return

    # دریافت پیام دایرکت
    if context.user_data.get("waiting_direct_msg"):
        target = context.user_data.pop("waiting_direct_msg")
        content_text = text or ""
        if msg.photo:
            content_text = "[عکس]"
        elif msg.voice:
            content_text = "[ویس]"
        if len(content_text) > 200:
            await msg.reply_text("متن خیلی بلنده.")
            context.user_data["waiting_direct_msg"] = target
            return
        if not (text or msg.photo or msg.voice):
            await msg.reply_text("برای دایرکت فقط متن، عکس یا ویس بفرست.")
            context.user_data["waiting_direct_msg"] = target
            return
        if spend_coins(uid, 1) is None:
            await msg.reply_text("سکه کافی نداری. برای ارسال پیام دایرکت ۱ سکه لازم است.")
            return
        me = get_user(uid)
        my_name = me["name"] or me["letter_id"] or "کاربر NEXORA"
        try:
            if msg.photo:
                await context.bot.send_photo(
                    target, photo=msg.photo[-1].file_id,
                    caption=f"📩 پیام دایرکت از {html.escape(my_name)}", protect_content=True
                )
            elif msg.voice:
                await context.bot.send_voice(
                    target, voice=msg.voice.file_id,
                    caption=f"📩 ویس دایرکت از {html.escape(my_name)}", protect_content=True
                )
            else:
                await context.bot.send_message(
                    target,
                    f"📩 پیام دایرکت از {html.escape(my_name)}:\n\n{html.escape(content_text)}\n\nآیا می‌خوای جوابش رو بدی؟",
                    parse_mode="HTML",
                    reply_markup=inline([[ ("💬 پاسخ بده", f"msg:{uid}") ]]),
                    protect_content=True
                )
            remaining = get_user(uid)["coins"]
            await msg.reply_text(
                f"✅ پیام ارسال شد. 💎 یک سکه بابت ارسال پیام دایرکت ازت کم شد. موجودی فعلی: {remaining} سکه."
            )
        except Exception as exc:
            with db() as con:
                con.execute("UPDATE users SET coins=coins+1 WHERE uid=?", (uid,))
            log.warning("Direct message delivery failed: %s", exc)
            await msg.reply_text("ارسال ممکن نشد؛ سکه کسرشده به حسابت برگشت.")
        return

    # دریافت رسید کارت‌به‌کارت
    if context.user_data.get("waiting_payment_receipt"):
        if not msg.photo:
            await msg.reply_text("لطفاً تصویر رسید پرداخت را به‌صورت عکس ارسال کن؛ برای لغو /cancel را بزن.")
            return
        order_id = context.user_data.get("waiting_payment_receipt")
        with db() as con:
            order = con.execute(
                "SELECT * FROM coin_orders WHERE id=? AND uid=? AND status='awaiting_receipt'",
                (order_id, uid)
            ).fetchone()
            if not order:
                context.user_data.pop("waiting_payment_receipt", None)
                await msg.reply_text("این سفارش دیگر قابل ثبت نیست. از کیف پول یک سفارش جدید بساز.")
                return
            con.execute(
                "UPDATE coin_orders SET receipt_file_id=?, status='receipt_submitted' WHERE id=? AND status='awaiting_receipt'",
                (msg.photo[-1].file_id, order_id)
            )
        context.user_data.pop("waiting_payment_receipt", None)
        await msg.reply_text("✅ رسید دریافت شد و برای بررسی مدیر ارسال شد. بعد از تأیید، الماس‌ها به حسابت اضافه می‌شوند.")
        admin_caption = (
            f"🧾 رسید پرداخت جدید\nسفارش: #{order_id}\nکاربر: {uid}\n"
            f"بسته: {order['coins']} الماس\nمبلغ: {order['price']:,} تومان"
        )
        for admin_id in OWNER_IDS:
            try:
                await context.bot.send_photo(
                    chat_id=admin_id, photo=msg.photo[-1].file_id,
                    caption=admin_caption, reply_markup=payment_admin_keyboard(order_id)
                )
            except TelegramError as e:
                log.warning("Could not notify payment admin %s: %s", admin_id, e)
        return

    # دریافت سن (برای هم‌سن‌ها و جستجوی پیشرفته)
    if context.user_data.get("profile_step") == "age":
        if not text.isdigit() or not 9 <= int(text) <= 99:
            await msg.reply_text("سن را به‌صورت عددی بین ۹ تا ۹۹ بفرست.")
            return
        update_user(uid, age_group=str(int(text)))
        context.user_data["profile_step"] = "province"
        rows=[]
        for i in range(0,len(PROVINCES),2):
            rows.append([InlineKeyboardButton(x,callback_data=f"prov:{x}") for x in PROVINCES[i:i+2]])
        await msg.reply_text("🏙 حالا استان محل سکونتت را انتخاب کن:",reply_markup=InlineKeyboardMarkup(rows))
        return

    # مراحل تکمیل پروفایل
    step = context.user_data.get("profile_step")
    if step == "photo":
        await profile_photo_handler(update, context)
        return
    if step == "name":
        await profile_name_handler(update, context)
        return
    if step == "location":
        await profile_location_handler(update, context)
        return

    # ویرایش فیلدها
    field = context.user_data.get("editing")
    if field:
        if field == "name":
            if not (2 <= len(text) <= 24) or CONTACT_REGEX.search(text):
                await msg.reply_text("نام نامعتبر است.")
                return
            if not await notify_coin_charge(context, uid, "تغییر نام پروفایل", 1):
                return
            update_user(uid, name=text)
            context.user_data.pop("editing")
            await msg.reply_text("✅ نام به‌روز شد.", reply_markup=home_keyboard(uid))
            return
        if field == "bio":
            if len(text) > 160 or CONTACT_REGEX.search(text):
                await msg.reply_text("بیو نامعتبر است.")
                return
            if not await notify_coin_charge(context, uid, "تغییر بیوی پروفایل", 1):
                context.user_data.pop("editing", None)
                return
            update_user(uid, bio=text)
            context.user_data.pop("editing")
            await msg.reply_text("✅ بیو به‌روز شد.", reply_markup=home_keyboard(uid))
            return
        if field == "photo" and msg.photo:
            if not await notify_coin_charge(context, uid, "تغییر عکس پروفایل", 1):
                return
            update_user(uid, photo_file_id=msg.photo[-1].file_id)
            context.user_data.pop("editing")
            await msg.reply_text("✅ عکس به‌روز شد.", reply_markup=home_keyboard(uid))
            return
        if field == "video" and msg.video:
            if not await notify_coin_charge(context, uid, "افزودن ویدیوی پروفایل", 1):
                return
            update_user(uid, video_file_id=msg.video.file_id)
            context.user_data.pop("editing")
            await msg.reply_text("✅ ویدیو اضافه شد.", reply_markup=home_keyboard(uid))
            return
        if field == "age":
            if not text.isdigit() or not 9 <= int(text) <= 99:
                await msg.reply_text("سن باید عددی بین ۹ تا ۹۹ باشد."); return
            if not await notify_coin_charge(context, uid, "تغییر سن پروفایل", 1):
                return
            update_user(uid, age_group=str(int(text)))
            context.user_data.pop("editing",None)
            await msg.reply_text("🎂 سن پروفایلت به‌روز شد.",reply_markup=home_keyboard(uid))
            return
        if field == "location" and msg.location:
            if not await notify_coin_charge(context, uid, "به‌روزرسانی موقعیت پروفایل", 1):
                return
            update_user(uid, lat=msg.location.latitude, lon=msg.location.longitude)
            context.user_data.pop("editing")
            await msg.reply_text("✅ لوکیشن به‌روز شد.", reply_markup=home_keyboard(uid))
            return

    if context.user_data.get("waiting_name_search") and not text:
        await msg.reply_text("نام یا شناسه را وارد کن؛ مثلاً NX-ABC123. اگر اشتباهی خالی فرستادی، دوباره تلاش کن.")
        return
    if context.user_data.get("waiting_direct_id") and not text:
        await msg.reply_text("شناسه حروفی مخاطب را بفرست؛ مثلاً NX-ABC123. ورودی خالی قابل جستجو نیست.")
        return

    supported_media = any((
        msg.location, msg.photo, msg.video, msg.animation, msg.document,
        msg.audio, msg.voice, msg.video_note, msg.sticker, msg.venue, msg.poll, msg.dice, msg.contact
    ))
    if not text and not supported_media:
        await msg.reply_text("این نوع پیام در چت پشتیبانی نمی‌شود. متن، عکس، ویدیو، فایل، صدا، استیکر، موقعیت و مخاطب پشتیبانی می‌شوند.")
        return

    # روت‌های کیبورد
    routes = {
        "🐱 شروع چت ناشناس": "find",
        "🐱 به یه ناشناس وصل کن!": "find",
        "🎲 به یه ناشناس وصل کن!": "find",
        "📂 فعالیت من": "my_activity",
        "🔎 جستجو نام": "search_name",
        "پروفایل اون شخص": "search_name",
        "پروفایل آن شخص": "search_name",
        "پروفایل اون آیدی": "search_name",
        "پروفایل آن آیدی": "search_name",
        "🔍 جستجوی پیشرفته": "advanced",
        "🧭 اکسپلور": "explore",
        "✨ تکمیل پروفایل + ۵ الماس": "profile",
        "👤 پروفایل من": "profile",
        "🔗 لینک دعوت": "invite",
        "💎 الماس": "wallet",
        "👤 پروفایل": "profile",
        "🔎 جستجوی کاربران 🔍": "user_search",
        "📍 افراد نزدیک": "nearby",
        "🤔 راهنما": "help",
        "🔗 معرفی به دوستان (الماس رایگان)": "invite",
        "🎭 لینک ناشناس من": "my_link",
        "🐱 به یه ناشناس وصل کن!": "find",
        "🎲 به یه ناشناس وصل کن!": "find",
        "📂 فعالیت من": "my_activity",
        "📖 راهنما": "help",
        "🔕 حالت سکوت": "silent",
        "⛔ قطع اتصال": "stop",
        "👤 پروفایل مخاطب": "peer_profile",
        "🚫 بلاک و گزارش": "block_report",
        "🗑 حذف چت": "delete_chat",
        "🏠 بازگشت به منوی اصلی": "home",
    }

    action = routes.get(text)

    if action == "help":
        help_text = """
📖 راهنمای NEXORA

🔹 **شروع چت ناشناس**
چت شانسی رایگان است؛ جستجوی هدفمند با جنسیت مشخص ۱ سکه هزینه دارد.

🔹 **سکه**
با دعوت دوستان ۱۵ سکه می‌گیری.
تکمیل پروفایل اولیه هم ۵ سکه هدیه می‌دهد.

🔹 **هزینه فعالیت‌ها**
مشاهده پروفایل، لایک، درخواست چت، جستجوها، افزودن مخاطب، اعلان پایان چت و هر تغییر پروفایل: هرکدام ۱ سکه.
پیام‌های داخل چت پس از اتصال رایگان‌اند؛ گزارش و بلاک هم برای حفظ امنیت رایگان می‌مانند.

🔹 **اکسپلور**
شروع اکسپلور ۱ سکه است و هر ۶ پروفایل اضافه، ۱ سکه دیگر هزینه دارد.

🔹 **جستجو بر اساس نام**
اسم مورد نظرت رو بفرست تا پروفایل‌های مشابه پیدا بشه.

🔹 **چت**
بعد از اتصال دو دکمه داری:
- قطع اتصال (پس از گذشت ۶ ثانیه)
- مشاهده پروفایل مخاطب
محافظت محتوا همیشه فعاله؛ فوروارد و ذخیره‌سازی مستقیم محدود می‌شه.

سوالی داشتی به پشتیبانی پیام بده.
"""
        await msg.reply_text(help_text, reply_markup=home_keyboard(uid))
        return

    if action:
        if not is_ready(uid):
            await msg.reply_text("ابتدا /start رو بزن و مراحل ثبت‌نام رو کامل کن.")
            return

        if action == "find":
            await msg.reply_text(
                "چت با چه کسی می‌خوای؟",
                reply_markup=chat_pref_keyboard()
            )
        elif action == "my_activity":
            await msg.reply_text(
                "📂 فعالیت من\nیکی از بخش‌ها رو انتخاب کن:",
                reply_markup=inline([
                    [("👥 مخاطبین من", "activity:friends")],
                    [("❤️ لایک‌هایی که کردم", "activity:likes")],
                    [("🔒 بلاک‌شده‌ها", "activity:blocks")]
                ])
            )
        elif action == "profile":
            await show_profile(update, context)
        elif action == "wallet":
            u = get_user(uid)
            await msg.reply_text(
                f"💎 خزانه الماس NEXORA 💎\n\n✨ موجودی فعلی: {u['coins']:,} الماس\n\n"
                "برای شارژ خزانه‌ات، بسته دلخواهت را انتخاب کن 👇\n"
                "هر الماس، یک قدم برای تجربه امکانات بیشتر نکسوراست!",
                reply_markup=coin_packages_keyboard()
            )
        elif action == "invite":
            bot = await context.bot.get_me()
            link = f"https://t.me/{bot.username}?start=ref_{uid}"
            await msg.reply_text(
                f"🔗 لینک دعوت اختصاصی تو:\n{link}\n\n"
                "هر کسی با این لینک عضو بشه، ۱۵ سکه بهت تعلق می‌گیره."
            )
        elif action == "silent":
            u = get_user(uid)
            new_val = 0 if u["silent"] else 1
            update_user(uid, silent=new_val)
            await msg.reply_text(
                "وضعیت سکوت تغییر کرد." + (" (فعال)" if new_val else " (غیرفعال)"),
                reply_markup=home_keyboard(uid)
            )
        elif action == "stop":
            await stop_chat(uid, context)
        elif action == "peer_profile":
            peer = get_peer(uid)
            if not peer:
                await msg.reply_text("داخل چت نیستی.")
                return
            await show_profile(update, context, target_uid=peer, viewer_uid=uid)
        elif action == "block_report":
            peer = context.user_data.get("last_peer") or get_peer(uid)
            if not peer:
                await msg.reply_text("مخاطبی برای گزارش یا بلاک وجود ندارد.")
                return
            await msg.reply_text(
                "برای این کاربر یکی از دو عملیات را انتخاب کن:",
                reply_markup=inline([[
                    ("🚫 گزارش کاربر", f"reportask:{peer}"),
                    ("🔒 بلاک / رفع بلاک", f"blockask:{peer}")
                ]])
            )
        elif action == "delete_chat":
            peer = context.user_data.get("last_peer")
            peer_user = get_user(peer) if peer else None
            public_id = (peer_user["letter_id"] if peer_user else "") or "NX-ABC123"
            await msg.reply_text(
                f"برای حذف پیام‌هایی که خودت فرستادی، تا ۳۰ دقیقه پس از پایان چت این دستور را بفرست:\n/delete_messages {public_id}",
                reply_markup=home_keyboard(uid)
            )
        elif action == "home":
            await msg.reply_text("بازگشت به منو", reply_markup=home_keyboard(uid))
        elif action == "explore":
            await msg.reply_text(
                "🧭 اکسپلور رو شروع کنیم؟\nیکی از گزینه‌های زیر رو انتخاب کن:",
                reply_markup=inline([
                    [
                        ("👧 دختر • ۱ سکه", "explore:girl"),
                        ("👦 پسر • ۱ سکه", "explore:boy")
                    ],
                    [("👥 همه • ۱ سکه", "explore:any")]
                ])
            )
        elif action == "search_name":
            context.user_data["waiting_name_search"] = True
            await msg.reply_text("اسم مورد نظرت رو بفرست:")
        elif action == "user_search":
            await msg.reply_text("🔎 جستجوی کاربران\nیکی از روش‌های زیر را انتخاب کن:", reply_markup=inline([
                [("💌 به مخاطب خاصم وصل کن", "direct:start")],
                [("🏙 هم‌استانی‌ها", "sameprovince"), ("🎂 هم‌سن‌ها", "sameage")],
                [("🔍 جستجوی پیشرفته", "adv:start")],
                [("🆕 کاربران جدید", "users:new"), ("💬 کاربران بدون چت", "users:nochat")],
                [("❤️ آمار لایک‌های من", "mystats:likes"), ("📊 چت‌های امروز من", "mystats:chats")]
            ]))
        elif action == "nearby":
            await msg.reply_text("📍 تا چه فاصله‌ای افراد نزدیک را جستجو کنم؟", reply_markup=inline([
                [("5KM 📍", "near:5"), ("10KM 📍", "near:10")],
                [("30KM 📍", "near:30"), ("60KM 📍", "near:60")],
                [("100KM 📍", "near:100")]
            ]))
        elif action == "my_link":
            bot = await context.bot.get_me()
            public_id = (get_user(uid)["letter_id"] or generate_letter_id(uid))
            await msg.reply_text(f"🎭 لینک ناشناس من:\nhttps://t.me/{bot.username}?start=chat_{public_id}")
        elif action == "advanced":
            await msg.reply_text(
                "🔍 جستجوی پیشرفته\n\nجنسیت مورد نظرت رو انتخاب کن:",
                reply_markup=inline([
                    [
                        ("👧 دختر", "adv:girl"),
                        ("👦 پسر", "adv:boy"),
                        ("🎲 همه", "adv:any")
                    ]
                ])
            )
        return

    # دریافت شناسه برای اتصال به مخاطب خاص
    if context.user_data.get("waiting_direct_id"):
        context.user_data.pop("waiting_direct_id",None)
        key=text.strip().upper()
        with db() as con:
            target=con.execute("SELECT uid FROM users WHERE UPPER(letter_id)=? AND accepted=1 AND banned=0 AND profile_complete=1",(key,)).fetchone()
        if not target:
            await msg.reply_text("شناسه پیدا نشد؛ شناسه را مثل NX-ABC123 بررسی کن.")
            return
        other=target["uid"]
        if other==uid:
            await msg.reply_text("نمی‌توانی به خودت درخواست بدهی."); return
        if is_blocked(uid, other):
            await msg.reply_text("به دلیل مسدودسازی متقابل، امکان درخواست اتصال وجود ندارد."); return
        if not await notify_coin_charge(context, uid, "ارسال درخواست اتصال به مخاطب خاص", 1):
            return
        with db() as con:
            con.execute("INSERT OR IGNORE INTO requests(sender,receiver,type) VALUES(?,?, 'direct')",(uid,other))
        try:
            await context.bot.send_message(other,"💌 یک درخواست اتصال اختصاصی داری. قبول می‌کنی؟",reply_markup=inline([[("✅ قبول و شروع چت",f"directaccept:{uid}"),("❌ رد درخواست",f"directreject:{uid}")]]))
            await msg.reply_text("✅ درخواست اتصال برای ایشان فرستاده شد. منتظر قبول یا رد بمان.",reply_markup=home_keyboard(uid))
        except TelegramError:
            await msg.reply_text("ارسال درخواست ممکن نشد؛ احتمالاً کاربر ربات را شروع نکرده است.")
        return

    if context.user_data.get("waiting_adv_age"):
        m=re.fullmatch(r"\s*(\d{1,2})\s*[-–—تا]+\s*(\d{1,2})\s*",text)
        if not m:
            await msg.reply_text("بازه را به شکل ۱۸-۲۵ وارد کن."); return
        a,b=map(int,m.groups())
        if a<9 or b>99 or a>b:
            await msg.reply_text("بازه معتبر نیست. سن‌ها باید از ۹ تا ۹۹ و شروع کمتر از پایان باشد."); return
        context.user_data.pop("waiting_adv_age",None); context.user_data["adv_age"]=(a,b)
        rows=[[InlineKeyboardButton("همه استان‌ها",callback_data="advprov:ALL")]]
        for i in range(0,len(PROVINCES),2): rows.append([InlineKeyboardButton(x,callback_data="advprov:"+x) for x in PROVINCES[i:i+2]])
        await msg.reply_text("🏙 استان موردنظر را انتخاب کن:",reply_markup=InlineKeyboardMarkup(rows)); return

    # شناسه عمومی کاربران فقط شناسه حروفی NEXORA است؛ شناسه عددی تلگرام نمایش/جستجو نمی‌شود.
    if text.isdigit() and len(text) >= 5 and context.user_data.get("waiting_name_search"):
        await msg.reply_text("لطفاً شناسه حروفی NEXORA را وارد کن؛ مثلاً NX-ABC123.")
        return

    # جستجوی مستقیم شناسه حروفی مانند NX-ABC123
    if re.fullmatch(r"NX-[A-F0-9]{6}", text.upper()):
        with db() as con:
            target = con.execute(
                "SELECT uid FROM users WHERE UPPER(letter_id)=? AND accepted=1 AND banned=0 AND profile_complete=1",
                (text.upper(),)
            ).fetchone()
        if target:
            await show_profile(update, context, target_uid=target["uid"], viewer_uid=uid)
        else:
            await msg.reply_text("با این شناسه کاربری پیدا نشد. شناسه را بررسی کن.")
        return

    # جستجو بر اساس نام یا شناسه
    if context.user_data.get("waiting_name_search"):
        if not text:
            await msg.reply_text("نام یا شناسه حروفی را وارد کن؛ مثلاً NX-ABC123.")
            return
        context.user_data.pop("waiting_name_search")
        q = text.lower()
        with db() as con:
            rows = con.execute("""
                SELECT uid, name, letter_id, gender, province
                FROM users
                WHERE accepted=1 AND banned=0 AND profile_complete=1
                  AND (LOWER(name) LIKE ? OR letter_id LIKE ?)
                LIMIT 10
            """, (f"%{q}%", f"%{q}%")).fetchall()

        if not rows:
            await msg.reply_text("کسی با این اسم پیدا نشد.")
            return

        for r in rows:
            await show_profile(update, context, target_uid=r["uid"], viewer_uid=uid)
        return

    # اگر در چت هستیم، پیام رو فوروارد کن
    if not is_ready(uid):
        await msg.reply_text("برای شروع /start رو بزن.")
        return

    if maintenance() and not is_admin(uid):
        await msg.reply_text("ربات موقتاً در حال تعمیر است.")
        return

    content_for_filter = text or (msg.caption or "")
    if CONTACT_REGEX.search(content_for_filter):
        await msg.reply_text("🔒 ارسال شماره، آیدی، ایمیل و لینک محدود شده.")
        return

    if msg.contact:
        await msg.reply_text("🔒 ارسال کارت مخاطب و شماره تلفن در چت نکسورا مجاز نیست.")
        return

    peer = get_peer(uid)
    if not peer:
        await msg.reply_text(
            "متوجه نشدم چی گفتی. برای استفاده از ربات یکی از دکمه‌های منو رو انتخاب کن؛ "
            "اگر دنبال کاربری هستی، نام یا شناسه حروفی او را از بخش «جستجو نام» وارد کن.",
            reply_markup=home_keyboard(uid)
        )
        return

    # همه پیام‌های چت از طرف ربات به هر دو طرف با Protected Content فرستاده می‌شوند.
    # نسخه اصلی پیام کاربر بعد از موفقیت هر دو ارسال حذف می‌شود تا در تاریخچه،
    # یک نسخه محافظت‌شده باقی بماند (حذف پیام ورودی در چت خصوصی ممکن است محدودیت کلاینت داشته باشد).
    try:
        with db() as con:
            chat_row = con.execute("SELECT started FROM chats WHERE uid=? AND peer=?", (uid, peer)).fetchone()
        session_started = int(chat_row["started"]) if chat_row else int(time.time())
        sent_to_peer = await send_chat_payload(context, peer, msg)
        if getattr(sent_to_peer, "message_id", None):
            with db() as con:
                con.execute(
                    "INSERT OR IGNORE INTO chat_message_logs(session_started, sender_uid, recipient_uid, recipient_message_id, created) VALUES(?,?,?,?,?)",
                    (session_started, uid, peer, int(sent_to_peer.message_id), int(time.time()))
                )
        await send_chat_payload(context, uid, msg)
        try:
            await msg.delete()
        except TelegramError as delete_error:
            log.warning("Could not delete original chat message %s from %s: %s", msg.message_id, uid, delete_error)
    except Forbidden:
        await msg.reply_text("مخاطب ربات رو بلاک کرده. چت بسته شد.")
        await stop_chat(uid, context)
    except (TelegramError, ValueError) as e:
        log.error("Protected chat relay error: %s", e)
        await msg.reply_text("ارسال پیام محافظت‌شده ممکن نشد. پیام اصلی حذف نشد؛ دوباره امتحان کن.")


async def delete_messages_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """حذف پیام‌های فرستاده‌شده توسط کاربر از چت طرف مقابل، فقط تا ۳۰ دقیقه بعد پایان."""
    uid = update.effective_user.id
    if not context.args:
        await update.effective_message.reply_text("فرمت دستور: /delete_messages NX-ABC123")
        return
    public_id = context.args[0].strip().upper()
    if re.fullmatch(r"NX-[A-F0-9]{6}", public_id):
        letter = public_id
    elif re.fullmatch(r"NX[A-F0-9]{6}", public_id):
        letter = public_id[:2] + "-" + public_id[2:]
    else:
        await update.effective_message.reply_text("شناسه نامعتبر است؛ نمونه درست: NX-ABC123")
        return
    with db() as con:
        target = con.execute("SELECT uid FROM users WHERE UPPER(letter_id)=?", (letter,)).fetchone()
        if not target:
            await update.effective_message.reply_text("کاربر با این شناسه پیدا نشد.")
            return
        peer = int(target["uid"])
        latest_session = con.execute(
            "SELECT MAX(session_started) AS started FROM chat_message_logs WHERE sender_uid=? AND recipient_uid=? AND ended_at>0",
            (uid, peer)
        ).fetchone()
        if not latest_session or latest_session["started"] is None:
            rows = []
        else:
            rows = con.execute(
                "SELECT id, recipient_message_id, ended_at FROM chat_message_logs WHERE sender_uid=? AND recipient_uid=? AND session_started=? AND ended_at>0 ORDER BY created DESC",
                (uid, peer, latest_session["started"])
            ).fetchall()
    if not rows:
        await update.effective_message.reply_text("پیامی از گفت‌وگوی پایان‌یافته با این کاربر برای حذف پیدا نشد.")
        return
    now = int(time.time())
    latest_end = max(int(row["ended_at"]) for row in rows)
    if now - latest_end > 1800:
        await update.effective_message.reply_text("مهلت ۳۰ دقیقه‌ای حذف پیام‌ها تمام شده است.")
        return
    deleted = 0
    for row in rows:
        try:
            await context.bot.delete_message(chat_id=peer, message_id=int(row["recipient_message_id"]))
            deleted += 1
            with db() as con:
                con.execute("DELETE FROM chat_message_logs WHERE id=?", (row["id"],))
        except TelegramError as exc:
            log.warning("Could not delete relayed message %s from %s: %s", row["recipient_message_id"], peer, exc)
    await update.effective_message.reply_text(
        f"🗑 عملیات حذف انجام شد؛ {deleted} پیام از گفت‌وگوی طرف مقابل حذف شد.\n"
        "این دستور فقط پیام‌هایی را حذف می‌کند که خودت فرستاده‌ای و ربات هنوز اجازه حذف آن‌ها را دارد."
    )


# =====================================================
# ADMIN PANEL (فقط برای مالک @Zarivox)
# =====================================================

async def admin_panel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id, user.username):
        await update.message.reply_text("دسترسی نداری.")
        return

    text = """
🛠 منوی مدیریت نکسورا

/broadcast - ارسال پیام همگانی به کاربران
/stats - نمایش آمار ربات
/ban USER_ID - محدود کردن کاربر
/maintenance on|off - حالت تعمیر
/promo - ارسال پست تبلیغاتی با دکمه به کانال اصلی

از دستورات بالا استفاده کن.
"""
    await update.message.reply_text(text)


async def promo_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ارسال پست تبلیغاتی با دکمه به کانال اصلی"""
    user = update.effective_user
    if not is_admin(user.id, user.username):
        await update.message.reply_text("دسترسی نداری.")
        return

    # فقط کانال اصلی نکسورا
    channel = "@Nexorabot1"

    text = """✨ NEXORA اومد!

چت ناشناس، آشنای جدید و گفت‌وگوی امن.

🎭 چت با دختر و پسر
🧭 پیدا کردن افراد جدید
🛡️ محافظت محتوا برای جلوگیری از فوروارد و ذخیره‌سازی مستقیم

همین الان شروع کن 👇"""

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("🚀 شروع چت ناشناس", url="https://t.me/Zvoxf_bot")]
    ])

    try:
        await context.bot.send_message(
            chat_id=channel,
            text=text,
            reply_markup=keyboard
        )
        await update.message.reply_text("✅ پست تبلیغاتی با دکمه توی کانال اصلی ارسال شد.")
    except Exception as e:
        await update.message.reply_text(
            f"❌ خطا در ارسال پست:\n{e}\n\n"
            "مطمئن شو ربات ادمین کانال هست و دسترسی Post Messages داره."
        )


async def stats(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id, user.username):
        return
    with db() as con:
        total = con.execute("SELECT COUNT(*) FROM users").fetchone()[0]
        chats = con.execute("SELECT COUNT(*) FROM chats").fetchone()[0] // 2
        waiting = con.execute("SELECT COUNT(*) FROM waiting").fetchone()[0]
        reports = con.execute("SELECT COUNT(*) FROM reports WHERE status='open'").fetchone()[0]
        complete = con.execute("SELECT COUNT(*) FROM users WHERE profile_complete=1").fetchone()[0]
    await update.message.reply_text(
        f"📊 آمار ربات NEXORA\n\n"
        f"👥 کل کاربران: {total}\n"
        f"✅ پروفایل کامل: {complete}\n"
        f"💬 چت فعال: {chats}\n"
        f"🔎 صف انتظار: {waiting}\n"
        f"⚠️ گزارش باز: {reports}"
    )


async def ban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    if not is_admin(user.id, user.username):
        return

    if not context.args:
        await update.effective_message.reply_text("روش استفاده: /ban USER_ID")
        return

    try:
        target = int(context.args[0])
    except (TypeError, ValueError):
        await update.effective_message.reply_text("❌ شناسه نامعتبر است.")
        return

    target_user = get_user(target)
    if target_user is None:
        await update.eff
