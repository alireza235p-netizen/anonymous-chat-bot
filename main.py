import os import re import random import string import asyncio import tempfile import logging import sqlite3 from collections import defaultdict, deque from datetime import datetime, timezone, timedelta

import requests from groq import Groq from telegram import Update, InlineKeyboardMarkup, InlineKeyboardButton from telegram.constants import ChatAction from telegram.ext import ( Application, CommandHandler, MessageHandler, CallbackQueryHandler, ContextTypes, filters )

===================== CONFIG =====================

BOT_TOKEN = os.getenv("BOT_TOKEN") GROQ_API_KEY = os.getenv("GROQ_API_KEY") AUDD_API_TOKEN = os.getenv("AUDD_API_TOKEN") or os.getenv("AUDD_API_KEY") HF_TOKEN = os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or os.getenv("HF_API_TOKEN") ADMIN_ID = int(os.getenv("ADMIN_ID", "0") or 0) BOT_USERNAME = os.getenv("BOT_USERNAME", "").lstrip("@") DB_PATH = os.getenv("DB_PATH", "nexora.db")

if not BOT_TOKEN: raise ValueError("BOT_TOKEN is missing")

client = Groq(api_key=GROQ_API_KEY) if GROQ_API_KEY else None

logging.basicConfig(format="%(asctime)s - %(levelname)s - %(message)s", level=logging.INFO) log = logging.getLogger("NEXORA")

===================== DB =====================

db = sqlite3.connect(DB_PATH, check_same_thread=False) db.row_factory = sqlite3.Row

def now_iso(): return datetime.now(timezone.utc).isoformat()

def week_key(): w = datetime.now(timezone.utc).isocalendar() return f"{w.year}-W{w.week}"

def cols(table): return {r["name"] for r in db.execute(f"PRAGMA table_info({table})").fetchall()}

def ensure_col(table, col, ddl): if col not in cols(table): db.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}") db.commit()

def init_db(): db.execute(""" CREATE TABLE IF NOT EXISTS users ( user_id INTEGER PRIMARY KEY, username TEXT, first_name TEXT, language TEXT, language_set INTEGER DEFAULT 0, xp INTEGER DEFAULT 0, level INTEGER DEFAULT 1, weekly_points INTEGER DEFAULT 0, weekly_key TEXT, dice_score INTEGER DEFAULT 0, dice_rolls INTEGER DEFAULT 0, sixes INTEGER DEFAULT 0, streak INTEGER DEFAULT 0, age INTEGER, gender TEXT, province TEXT, city TEXT, bio TEXT, interests TEXT, likes INTEGER DEFAULT 0, likes_enabled INTEGER DEFAULT 1, silent_mode INTEGER DEFAULT 0, allow_chats INTEGER DEFAULT 1, alarm_mode INTEGER DEFAULT 0, coin_balance INTEGER DEFAULT 0, same_age_only INTEGER DEFAULT 0, gender_pref TEXT DEFAULT 'any', location_text TEXT, photo_file_id TEXT, anon_user_id TEXT, online_status TEXT DEFAULT 'offline', last_seen TEXT, deleted INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP, updated_at TEXT DEFAULT CURRENT_TIMESTAMP ) """) db.execute(""" CREATE TABLE IF NOT EXISTS reports ( id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, username TEXT, message TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP ) """) db.execute(""" CREATE TABLE IF NOT EXISTS anon_queue ( user_id INTEGER PRIMARY KEY, created_at TEXT DEFAULT CURRENT_TIMESTAMP ) """) db.execute(""" CREATE TABLE IF NOT EXISTS anon_pairs ( user_id INTEGER PRIMARY KEY, partner_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP ) """) db.execute(""" CREATE TABLE IF NOT EXISTS contacts ( user_id INTEGER, contact_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id, contact_id) ) """) db.execute(""" CREATE TABLE IF NOT EXISTS blocks ( user_id INTEGER, blocked_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(user_id, blocked_id) ) """) db.execute(""" CREATE TABLE IF NOT EXISTS likes_log ( id INTEGER PRIMARY KEY AUTOINCREMENT, from_user_id INTEGER, to_user_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP ) """) db.execute(""" CREATE TABLE IF NOT EXISTS anon_message_log ( id INTEGER PRIMARY KEY AUTOINCREMENT, sender_id INTEGER, receiver_id INTEGER, receiver_chat_message_id INTEGER, created_at TEXT DEFAULT CURRENT_TIMESTAMP ) """) db.commit()

for c, ddl in [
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
    ensure_col("users", c, ddl)

def row_user(uid): return db.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()

def touch_online(uid, username, first_name): row = row_user(uid) if not row: anon = make_anon_id(uid) db.execute( """INSERT INTO users(user_id, username, first_name, language, language_set, weekly_key, anon_user_id, online_status, last_seen, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (uid, username, first_name, None, 0, week_key(), anon, "online", now_iso(), now_iso(), now_iso()), ) else: if not row["anon_user_id"]: db.execute("UPDATE users SET anon_user_id=?, updated_at=? WHERE user_id=?", (make_anon_id(uid), now_iso(), uid)) db.execute( "UPDATE users SET username=?, first_name=?, online_status='online', last_seen=?, updated_at=? WHERE user_id=?", (username, first_name, now_iso(), now_iso(), uid), ) db.commit() if row_user(uid)["weekly_key"] != week_key(): db.execute("UPDATE users SET weekly_points=0, weekly_key=?, updated_at=? WHERE user_id=?", (week_key(), now_iso(), uid)) db.commit()

def set_lang(uid, lang): db.execute("UPDATE users SET language=?, language_set=1, updated_at=? WHERE user_id=?", (lang, now_iso(), uid)) db.commit() selected_language[uid] = lang

def get_lang(uid): r = row_user(uid) return r["language"] if r and r["language"] else "English"

def set_field(uid, field, value): db.execute(f"UPDATE users SET {field}=?, updated_at=? WHERE user_id=?", (value, now_iso(), uid)) db.commit()

def add_xp(uid, amount): r = row_user(uid) if not r: return xp = (r["xp"] or 0) + amount level = max(1, xp // 100 + 1) weekly = (r["weekly_points"] or 0) + amount db.execute("UPDATE users SET xp=?, level=?, weekly_points=?, updated_at=? WHERE user_id=?", (xp, level, weekly, now_iso(), uid)) db.commit()

def add_like(to_uid, from_uid=None): r = row_user(to_uid) if not r: return db.execute("UPDATE users SET likes=likes+1, updated_at=? WHERE user_id=?", (now_iso(), to_uid)) if from_uid: db.execute("INSERT INTO likes_log(from_user_id, to_user_id, created_at) VALUES(?,?,?)", (from_uid, to_uid, now_iso())) db.commit()

def add_dice(uid, score_delta, xp_delta, six=False): r = row_user(uid) if not r: return db.execute( """UPDATE users SET dice_score=dice_score+?, dice_rolls=dice_rolls+1, sixes=sixes+?, streak=?, weekly_points=weekly_points+?, updated_at=?, weekly_key=? WHERE user_id=?""", (score_delta, 1 if six else 0, (r["streak"] or 0) + 1 if six else 0, xp_delta, now_iso(), week_key(), uid), ) db.commit() add_xp(uid, xp_delta)

def make_anon_id(uid): rnd = random.Random(uid ^ int(datetime.now(timezone.utc).timestamp())) return "/user_" + "".join(rnd.choice(string.ascii_letters + string.digits) for _ in range(7))

def is_online(r): if not r or not r["last_seen"]: return False try: last = datetime.fromisoformat(r["last_seen"]) return datetime.now(timezone.utc) - last <= timedelta(minutes=10) except Exception: return r["online_status"] == "online"

def clean_html(text): return re.sub(r"<[^>]+>", "", text or "").strip()

def has_insult(text): bad = {"اسکل","پلشت","ازگل","مفبر","لاشی","کصخل","احمق","کودن","بی شعور","بی‌شعور","idiot","stupid","dumb","moron"} low = text.lower() return any(w in low for w in bad)

def anon_link(row): if not BOT_USERNAME: return f"https://t.me/<botusername>?start=sc-{row['anon_user_id'].replace('/user_','')}" return f"https://t.me/{BOT_USERNAME}?start=sc-{row['anon_user_id'].replace('/user_','')}"

===================== STATE =====================

memory = defaultdict(lambda: deque(maxlen=20)) ai_mode = set() private_mode = set() waiting_movie = set() waiting_music = set() waiting_photo = set() profile_state = {} selected_language = {}

anon_queue = deque() anon_partner = {} anon_searching = set()

===================== TEXT =====================

LANGUAGES = { "🇬🇧 English": "English", "🇮🇷 فارسی": "Persian", "🇸🇦 العربية": "Arabic", "🇪🇸 Español": "Spanish", "🇫🇷 Français": "French", "🇩🇪 Deutsch": "German", "🇷🇺 Русский": "Russian", "🇹🇷 Türkçe": "Turkish", "🇮🇳 हिन्दी": "Hindi", "🇨🇳 中文": "Chinese", }

TEXTS = { "English": { "ai": "🔴 AI Chat", "tools": "🟠 Smart Tools", "music": "🟡 Music Finder", "movie": "🟢 Movie & Series Finder", "photo": "🔵 Photo Tools", "profile": "🟣 Profile", "game": "🟤 Dice Rush", "league": "⚪ Weekly League", "private": "⚫ Private Chat", "anon": "🕵️ Anonymous Chat", "language": "🟥 Change Language", "settings": "🟪 Settings", "about": "🟦 About", "restart": "🔴 Restart", }, "Persian": { "ai": "🔴 گفت‌وگوی هوشمند", "tools": "🟠 ابزارهای هوشمند", "music": "🟡 پیدا کردن آهنگ", "movie": "🟢 پیدا کردن فیلم و سریال", "photo": "🔵 ابزار عکس", "profile": "🟣 پروفایل", "game": "🟤 دایس راش", "league": "⚪ لیگ هفتگی", "private": "⚫ چت خصوصی", "anon": "🕵️ چت ناشناس", "language": "🟥 تغییر زبان", "settings": "🟪 تنظیمات", "about": "🟦 درباره", "restart": "🔴 شروع دوباره", }, "Arabic": {}, "Spanish": {}, "French": {}, "German": {}, "Russian": {}, "Turkish": {}, "Hindi": {}, "Chinese": {} }

def t(uid, key): lang = get_lang(uid) return TEXTS.get(lang, TEXTS["English"]).get(key, key)

===================== KEYBOARDS =====================

def lang_kb(): return InlineKeyboardMarkup([ [InlineKeyboardButton("🇬🇧 English", callback_data="lang:English"), InlineKeyboardButton("🇮🇷 فارسی", callback_data="lang:Persian")], [InlineKeyboardButton("🇸🇦 العربية", callback_data="lang:Arabic"), InlineKeyboardButton("🇪🇸 Español", callback_data="lang:Spanish")], [InlineKeyboardButton("🇫🇷 Français", callback_data="lang:French"), InlineKeyboardButton("🇩🇪 Deutsch", callback_data="lang:German")], [InlineKeyboardButton("🇷🇺 Русский", callback_data="lang:Russian"), InlineKeyboardButton("🇹🇷 Türkçe", callback_data="lang:Turkish")], [InlineKeyboardButton("🇮🇳 हिन्दी", callback_data="lang:Hindi"), InlineKeyboardButton("🇨🇳 中文", callback_data="lang:Chinese")], ])

def main_kb(uid): return InlineKeyboardMarkup([ [InlineKeyboardButton(t(uid, "ai"), callback_data="menu:ai"), InlineKeyboardButton(t(uid, "tools"), callback_data="menu:tools")], [InlineKeyboardButton(t(uid, "music"), callback_data="menu:music"), InlineKeyboardButton(t(uid, "movie"), callback_data="menu:movie")], [InlineKeyboardButton(t(uid, "photo"), callback_data="menu:photo"), InlineKeyboardButton(t(uid, "profile"), callback_data="menu:profile")], [InlineKeyboardButton(t(uid, "game"), callback_data="menu:dice"), InlineKeyboardButton(t(uid, "league"), callback_data="menu:league")], [InlineKeyboardButton(t(uid, "private"), callback_data="menu:private"), InlineKeyboardButton(t(uid, "anon"), callback_data="menu:anon")], [InlineKeyboardButton("🪙 خرید سکه", callback_data="menu:coins"), InlineKeyboardButton("❔ راهنما", callback_data="menu:help")], [InlineKeyboardButton(t(uid, "language"), callback_data="menu:language"), InlineKeyboardButton(t(uid, "settings"), callback_data="menu:settings")], [InlineKeyboardButton(t(uid, "about"), callback_data="menu:about"), InlineKeyboardButton(t(uid, "restart"), callback_data="menu:restart")], ])

def profile_kb(): return InlineKeyboardMarkup([ [InlineKeyboardButton("✏️ ویرایش اطلاعات", callback_data="profile:edit")], [InlineKeyboardButton("📍 موقعیت GPS", callback_data="profile:geo"), InlineKeyboardButton("💟 لایک", callback_data="profile:likes_toggle")], [InlineKeyboardButton("👀 مشاهده لایک ها", callback_data="profile:view_likes"), InlineKeyboardButton("🚫 بلاک شده ها", callback_data="profile:blocked")], [InlineKeyboardButton("👥 لیست مخاطبین", callback_data="profile:contacts"), InlineKeyboardButton("🛠 تنظیمات پیشرفته", callback_data="profile:advanced")], [InlineKeyboardButton("🔗 لینک ناشناس من", callback_data="profile:link"), InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")], [InlineKeyboardButton("💬 درخواست چت: فعال/غیرفعال", callback_data="profile:request_filter"), InlineKeyboardButton("🗑 حذف اکانت", callback_data="profile:delete")], ])

def edit_kb(): return InlineKeyboardMarkup([ [InlineKeyboardButton("🎂 سن", callback_data="profile:age"), InlineKeyboardButton("🧩 جنسیت", callback_data="profile:gender")], [InlineKeyboardButton("🏙 استان", callback_data="profile:province"), InlineKeyboardButton("🏡 شهر", callback_data="profile:city")], [InlineKeyboardButton("📝 بیو", callback_data="profile:bio"), InlineKeyboardButton("❤️ علایق", callback_data="profile:interests")], [InlineKeyboardButton("🖼️ تغییر عکس", callback_data="profile:photo"), InlineKeyboardButton("⬅️ برگشت", callback_data="menu:profile")], ])

def adv_kb(r): return InlineKeyboardMarkup([ [InlineKeyboardButton("🔕 سایلنت: روشن/خاموش", callback_data="adv:silent"), InlineKeyboardButton("📨 درخواست چت", callback_data="adv:request_filter")], [InlineKeyboardButton("⏰ آلارم", callback_data="adv:alarm"), InlineKeyboardButton("🎯 همسن", callback_data="adv:age_filter")], [InlineKeyboardButton("🗑 حذف اکانت بات", callback_data="adv:delete"), InlineKeyboardButton("⬅️ برگشت", callback_data="menu:profile")], ])

def help_kb(): return InlineKeyboardMarkup([ [InlineKeyboardButton("💬 چت ناشناس", callback_data="menu:anon"), InlineKeyboardButton("🪙 خرید سکه", callback_data="menu:coins")], [InlineKeyboardButton("🔎 جستجو کاربران", callback_data="help:search"), InlineKeyboardButton("👤 پروفایل", callback_data="menu:profile")], [InlineKeyboardButton("📍 افراد نزدیک", callback_data="help:gps"), InlineKeyboardButton("🧾 راهنما", callback_data="help:main")], [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")], ])

def coin_kb(): return InlineKeyboardMarkup([ [InlineKeyboardButton("🟢 320 سکه | 240,000 تومان", callback_data="coin:320")], [InlineKeyboardButton("🟢 540 سکه | 380,000 تومان", callback_data="coin:540")], [InlineKeyboardButton("🟢 1500 سکه | 560,000 تومان", callback_data="coin:1500")], [InlineKeyboardButton("🟢 2800 سکه | 800,000 تومان", callback_data="coin:2800")], [InlineKeyboardButton("👑 VIP 6800 سکه | 1,500,000 تومان", callback_data="coin:6800")], [InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")], ])

def anon_kb(): return InlineKeyboardMarkup([ [InlineKeyboardButton("🟢 وصل به یه ناشناس", callback_data="anon:search")], [InlineKeyboardButton("👦 جستجوی پسر", callback_data="anon:search_boy"), InlineKeyboardButton("👧 جستجوی دختر", callback_data="anon:search_girl")], [InlineKeyboardButton("🎲 جستجوی شانسی", callback_data="anon:search_random"), InlineKeyboardButton("🎯 همسن: روشن/خاموش", callback_data="anon:age_toggle")], [InlineKeyboardButton("👤 مشاهده پروفایل کاربر", callback_data="anon:profile"), InlineKeyboardButton("💬 چت خصوصی", callback_data="anon:private")], [InlineKeyboardButton("🗑 حذف پیام ها", callback_data="anon:delete_msgs"), InlineKeyboardButton("❌ پایان چت", callback_data="anon:stop")], [InlineKeyboardButton("🚨 گزارش کاربر", callback_data="anon:report"), InlineKeyboardButton("🚫 بلاک", callback_data="anon:block")], [InlineKeyboardButton("➕ افزودن به مخاطبین", callback_data="anon:contact"), InlineKeyboardButton("❤️ لایک", callback_data="anon:like")], [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")], ])

def back_kb(): return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ برگشت", callback_data="menu:main")]])

def ai_exit_kb(): return InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main"), InlineKeyboardButton("🛑 خروج از AI", callback_data="menu:ai")]])

def photo_kb(): return InlineKeyboardMarkup([ [InlineKeyboardButton("✨ افزایش کیفیت عکس", callback_data="photo:enhance"), InlineKeyboardButton("👤 عکس پروفایل", callback_data="photo:profile")], [InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")], ])

===================== HELPERS =====================

PROFILE_PLACEHOLDER = "https://placehold.co/600x600/png?text=NEXORA+Profile"

def main_text(uid): if get_lang(uid) == "Persian": return "✨ سلام رفیق! 🤖🔥\n\nبه NEXORA خوش اومدی.\nهمه‌چیز از همین‌جا کنترل می‌شه.\n\n🤖 AI Chat\n🎬 Movie & Series\n🎵 Music\n🖼️ Photo Tools\n👤 Profile\n🎲 Dice Rush\n🏆 Weekly League\n🔒 Private Chat\n🕵️ Anonymous Chat" return "✨ Welcome to NEXORA! 🤖🔥\n\nEverything is controlled from here.\n\n🤖 AI Chat\n🎬 Movie & Series\n🎵 Music\n🖼️ Photo Tools\n👤 Profile\n🎲 Dice Rush\n🏆 Weekly League\n🔒 Private Chat\n🕵️ Anonymous Chat"

def profile_caption(r, user): gender = r["gender"] or "ثبت نشده" ge = "👦" if gender == "پسر" else ("👧" if gender == "دختر" else "🧑") status = "👀 آنلایـــن" if is_online(r) else "🕗 قبلاً آنلاین بود" return ( f"👤 پروفایل کاربر\n\n" f"• نام: {user.first_name}\n" f"• جنسیت: {ge} {gender}\n" f"• استان: {r['province'] or 'ثبت نشده'}\n" f"• شهر: {r['city'] or 'ثبت نشده'}\n" f"• سن: {r['age'] or 'ثبت نشده'}\n\n" f"• بیو: {r['bio'] or 'ثبت نشده'}\n" f"• علایق: {r['interests'] or 'ثبت نشده'}\n" f"• تعداد لایک ها: {r['likes'] or 0}\n\n" f"{status}\n\n" f"🆔 آیدی : {r['anon_user_id'] or '/user_unknown'}\n\n" f"⭐ XP: {r['xp'] or 0}\n" f"🏅 Level: {r['level'] or 1}\n" f"🏆 Weekly: {r['weekly_points'] or 0}\n" f"🎲 Score: {r['dice_score'] or 0}\n" f"🎯 Rolls: {r['dice_rolls'] or 0}\n" f"🔥 Sixes: {r['sixes'] or 0}\n" f"🔥 Streak: {r['streak'] or 0}\n" f"🪙 Coins: {r['coin_balance'] or 0}\n" f"🖼️ عکس: {'دارد' if r['photo_file_id'] else 'ندارد'}" )

def show_menu_text(uid): return main_text(uid)

===================== AI =====================

def ai_prompt(uid): return f"""You are NEXORA, a smart Telegram AI assistant. User language: {get_lang(uid)} Always answer naturally in the user's language. Be fluent, fast, confident, funny, slightly cheeky, informal, clever, and helpful. If the user insults you, give a short playful comeback and continue helping. Do not over-explain simple questions. """

async def toggle_ai(update, context): uid = update.effective_user.id if uid in ai_mode: ai_mode.discard(uid) if update.callback_query: await update.callback_query.edit_message_text(main_text(uid), reply_markup=main_kb(uid)) else: await update.message.reply_text(main_text(uid), reply_markup=main_kb(uid)) return ai_mode.add(uid) if update.callback_query: await update.callback_query.edit_message_text("🤖 AI MODE ACTIVATED!\n\nهرچی می‌خوای بپرس 😎", reply_markup=ai_exit_kb()) else: await update.message.reply_text("🤖 AI MODE ACTIVATED!\n\nهرچی می‌خوای بپرس 😎", reply_markup=ai_exit_kb())

async def ask_ai(update, context): uid = update.effective_user.id if not client: await update.message.reply_text("❌ GROQ_API_KEY تنظیم نشده.") return text = update.message.text memory[uid].append({"role": "user", "content": text}) msgs = [{"role": "system", "content": ai_prompt(uid)}] + list(memory[uid]) try: await update.message.chat.send_action(ChatAction.TYPING) res = await asyncio.to_thread( client.chat.completions.create, model="llama-3.1-8b-instant", messages=msgs, temperature=0.85, max_tokens=1400, ) ans = res.choices[0].message.content or "🤖 مغزم رفت مرخصی 😂" memory[uid].append({"role": "assistant", "content": ans}) await update.message.reply_text(ans, reply_markup=ai_exit_kb()) except Exception: log.exception("AI ERROR") await update.message.reply_text("❌ سرویس AI فعلاً مشکل داره.")

===================== MUSIC / MOVIE / PHOTO =====================

async def music(update, context): uid = update.effective_user.id waiting_music.add(uid) txt = "🎵 اسم آهنگ یا خواننده رو بفرست.\n\nیا فایل صوتی / ویس / ویدئو بفرست تا با AUDD بررسیش کنم." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def search_music_text(update, context): uid = update.effective_user.id q = update.message.text.strip() waiting_music.discard(uid) await update.message.reply_text(f"🎵 Music Search\n\n🔎 {q}\n\nبرای تشخیص از روی فایل صوتی، فایل رو همین‌جا بفرست.", reply_markup=main_kb(uid))

async def recognize_music(update, context): if not AUDD_API_TOKEN: await update.message.reply_text("❌ AUDD API تنظیم نشده.") return m = update.message fid = m.audio.file_id if m.audio else (m.voice.file_id if m.voice else (m.video.file_id if m.video else None)) if not fid: return temp = None try: f = await context.bot.get_file(fid) with tempfile.NamedTemporaryFile(suffix=".audio", delete=False) as tf: temp = tf.name await f.download_to_drive(temp) with open(temp, "rb") as af: r = requests.post("https://api.audd.io/", data={"api_token": AUDD_API_TOKEN, "return": "apple_music,spotify"}, files={"file": af}, timeout=60) data = r.json() result = data.get("result") if not result: await m.reply_text("❌ نتونستم آهنگ رو تشخیص بدم 😕") return txt = ( f"🎵 آهنگ پیدا شد!\n\n" f"🎼 Title:\n{result.get('title','Unknown')}\n\n" f"👤 Artist:\n{result.get('artist','Unknown')}\n\n" f"💿 Album:\n{result.get('album','Unknown')}\n\n" f"📅 Release:\n{result.get('release_date','Unknown')}" ) await m.reply_text(txt, reply_markup=main_kb(m.chat.id)) except Exception: log.exception("AUDD ERROR") await m.reply_text("❌ خطا هنگام تشخیص آهنگ.") finally: if temp and os.path.exists(temp): os.unlink(temp)

async def movie(update, context): uid = update.effective_user.id waiting_movie.add(uid) txt = "🎬 اسم فیلم یا سریال رو بفرست.\n\nفارسی یا انگلیسی فرقی نداره." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def search_movie(update, context): uid = update.effective_user.id q = update.message.text.strip() waiting_movie.discard(uid) try: search_q = q if client: try: tr = await asyncio.to_thread( client.chat.completions.create, model="llama-3.1-8b-instant", messages=[{"role": "system", "content": "Convert this movie/series title to the most likely English title. Return ONLY the title."}, {"role": "user", "content": q}], temperature=0, max_tokens=40, ) translated = (tr.choices[0].message.content or "").strip() if translated: search_q = translated except Exception: pass r = requests.get("https://api.tvmaze.com/search/shows", params={"q": search_q}, timeout=10) results = r.json() if not results: r = requests.get("https://api.tvmaze.com/search/shows", params={"q": q}, timeout=10) results = r.json() if not results: await update.message.reply_text("❌ چیزی پیدا نشد.", reply_markup=main_kb(uid)) return show = results[0]["show"] txt = ( f"🎬 {show.get('name','Unknown')}\n\n" f"⭐ Rating: {(show.get('rating') or {}).get('average') or 'N/A'}\n" f"🌍 Language: {show.get('language') or 'N/A'}\n" f"📅 Premiered: {show.get('premiered') or 'N/A'}\n" f"🎭 Genres: {', '.join(show.get('genres') or []) or 'N/A'}\n\n" f"📝 Summary:\n{clean_html(show.get('summary') or 'No summary.')}" ) img = (show.get("image") or {}).get("original") if img: await update.message.reply_photo(photo=img, caption=txt[:1024], reply_markup=main_kb(uid)) else: await update.message.reply_text(txt, reply_markup=main_kb(uid)) except Exception: log.exception("MOVIE ERROR") await update.message.reply_text("❌ خطا در جستجوی فیلم.", reply_markup=main_kb(uid))

async def photo_tools(update, context): txt = "🖼️ Photo Tools\n\nیکی از گزینه‌ها را انتخاب کن:" if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=photo_kb()) else: await update.message.reply_text(txt, reply_markup=photo_kb())

async def start_enhance_photo(update, context): if not HF_TOKEN: await update.message.reply_text("❌ HF_TOKEN تنظیم نشده.") return uid = update.effective_user.id waiting_photo.add(uid) txt = "🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def do_enhance_photo(update, context): if not HF_TOKEN: await update.message.reply_text("❌ HF_TOKEN تنظیم نشده.") return uid = update.effective_user.id in_path = out_path = None try: photo_file = update.message.photo[-1] tg = await context.bot.get_file(photo_file.file_id) with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf: in_path = tf.name await tg.download_to_drive(in_path) with open(in_path, "rb") as f: img = f.read() model_url = "https://api-inference.huggingface.co/models/caidas/swin2SR-classical-sr-x2-64" r = requests.post(model_url, headers={"Authorization": f"Bearer {HF_TOKEN}"}, data=img, timeout=120) if r.status_code != 200: await update.message.reply_text("❌ سرویس افزایش کیفیت عکس فعلاً پاسخ نداد.") return with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf: out_path = tf.name tf.write(r.content) with open(out_path, "rb") as f: await update.message.reply_photo(photo=f, caption="✨ کیفیت عکس افزایش پیدا کرد.", reply_markup=main_kb(uid)) except Exception: log.exception("IMAGE ERROR") await update.message.reply_text("❌ خطا هنگام افزایش کیفیت عکس.") finally: if in_path and os.path.exists(in_path): os.unlink(in_path) if out_path and os.path.exists(out_path): os.unlink(out_path)

===================== PROFILE =====================

def profile_msg(r, user): gender = r["gender"] or "ثبت نشده" ge = "👦" if gender == "پسر" else ("👧" if gender == "دختر" else "🧑") status = "👀 آنلایـــن" if is_online(r) else "🕗 قبلاً آنلاین بود" return ( f"👤 پروفایل کاربر\n\n" f"• نام: {user.first_name}\n" f"• جنسیت: {ge} {gender}\n" f"• استان: {r['province'] or 'ثبت نشده'}\n" f"• شهر: {r['city'] or 'ثبت نشده'}\n" f"• سن: {r['age'] or 'ثبت نشده'}\n\n" f"• بیو: {r['bio'] or 'ثبت نشده'}\n" f"• علایق: {r['interests'] or 'ثبت نشده'}\n" f"• تعداد لایک ها: {r['likes'] or 0}\n\n" f"{status}\n\n" f"🆔 آیدی : {r['anon_user_id'] or '/user_unknown'}\n\n" f"⭐ XP: {r['xp'] or 0}\n" f"🏅 Level: {r['level'] or 1}\n" f"🏆 Weekly: {r['weekly_points'] or 0}\n" f"🎲 Score: {r['dice_score'] or 0}\n" f"🎯 Rolls: {r['dice_rolls'] or 0}\n" f"🔥 Sixes: {r['sixes'] or 0}\n" f"🔥 Streak: {r['streak'] or 0}\n" f"🪙 Coins: {r['coin_balance'] or 0}\n" f"🖼️ عکس: {'دارد' if r['photo_file_id'] else 'ندارد'}" )

async def show_profile(update, context): user = update.effective_user uid = user.id touch_online(uid, user.username or "", user.first_name or "") r = row_user(uid) photo = r["photo_file_id"] or "https://placehold.co/600x600/png?text=NEXORA+Profile" caption = profile_msg(r, user) if update.callback_query: q = update.callback_query try: await q.message.delete() except Exception: pass await context.bot.send_photo(chat_id=q.message.chat.id, photo=photo, caption=caption, reply_markup=profile_kb()) else: await context.bot.send_photo(chat_id=update.effective_chat.id, photo=photo, caption=caption, reply_markup=profile_kb())

async def edit_profile_menu(update, context): await update.callback_query.edit_message_caption(caption="✏️ ویرایش اطلاعات\n\nیکی از این موارد را انتخاب کن:", reply_markup=edit_kb())

async def profile_callback(update, context): q = update.callback_query uid = q.from_user.id data = q.data await q.answer()

if data == "profile:edit":
    await edit_profile_menu(update, context); return
if data == "profile:likes_toggle":
    r = row_user(uid)
    set_field(uid, "likes_enabled", 0 if (r["likes_enabled"] or 1) else 1)
    await show_profile(update, context); return
if data == "profile:view_likes":
    cnt = row_user(uid)["likes"] or 0
    await q.edit_message_text(f"👀 تعداد لایک‌های تو: {cnt}", reply_markup=profile_kb()); return
if data == "profile:blocked":
    rows = db.execute("SELECT blocked_id FROM blocks WHERE user_id=?", (uid,)).fetchall()
    txt = "🚫 بلاک شده ها\n\n" + ("\n".join(f"• {r['blocked_id']}" for r in rows) if rows else "موردی نداری.")
    await q.edit_message_text(txt, reply_markup=profile_kb()); return
if data == "profile:contacts":
    rows = db.execute("SELECT contact_id FROM contacts WHERE user_id=?", (uid,)).fetchall()
    txt = "👥 لیست مخاطبین\n\n" + ("\n".join(f"• {r['contact_id']}" for r in rows) if rows else "هنوز مخاطبی نداری.")
    await q.edit_message_text(txt, reply_markup=profile_kb()); return
if data == "profile:advanced":
    await q.edit_message_caption(caption="🛠 تنظیمات پیشرفته", reply_markup=adv_kb(row_user(uid))); return
if data == "profile:geo":
    profile_state[uid] = "geo"
    await q.edit_message_caption(caption="📍 برای ذخیره موقعیت، لوکیشن تلگرام را بفرست.", reply_markup=edit_kb()); return
if data == "profile:request_filter":
    r = row_user(uid)
    set_field(uid, "allow_chats", 0 if (r["allow_chats"] or 1) else 1)
    await show_profile(update, context); return
if data == "profile:delete":
    set_field(uid, "deleted", 1)
    await q.edit_message_caption(caption="🗑 حساب کاربری حذف/غیرفعال شد.", reply_markup=profile_kb()); return
if data == "profile:link":
    await profile_link(update, context); return
if data == "profile:gender":
    profile_state[uid] = "gender"; await q.edit_message_caption(caption="🧩 جنسیت را بفرست: پسر / دختر", reply_markup=edit_kb()); return
if data == "profile:province":
    profile_state[uid] = "province"; await q.edit_message_caption(caption="🏙 استان را بفرست.", reply_markup=edit_kb()); return
if data == "profile:city":
    profile_state[uid] = "city"; await q.edit_message_caption(caption="🏡 شهر را بفرست.", reply_markup=edit_kb()); return
if data == "profile:age":
    profile_state[uid] = "age"; await q.edit_message_caption(caption="🎂 سن جدیدت رو بفرست.", reply_markup=edit_kb()); return
if data == "profile:bio":
    profile_state[uid] = "bio"; await q.edit_message_caption(caption="📝 بیوی جدیدت رو بفرست.", reply_markup=edit_kb()); return
if data == "profile:interests":
    profile_state[uid] = "interests"; await q.edit_message_caption(caption="❤️ علایقت رو بفرست.", reply_markup=edit_kb()); return
if data == "profile:photo":
    profile_state[uid] = "photo"; await q.edit_message_text("🖼️ عکس جدید پروفایل رو بفرست.", reply_markup=edit_kb()); return

async def handle_profile_text(update, context): uid = update.effective_user.id mode = profile_state.get(uid) if not mode: return False text = update.message.text.strip() if mode == "age": if not text.isdigit(): await update.message.reply_text("فقط عدد بفرست."); return True set_field(uid, "age", int(text)) elif mode == "gender": if "دختر" in text: set_field(uid, "gender", "دختر") elif "پسر" in text: set_field(uid, "gender", "پسر") else: await update.message.reply_text("فقط یکی از این دو: پسر / دختر"); return True elif mode == "province": set_field(uid, "province", text) elif mode == "city": set_field(uid, "city", text) elif mode == "bio": set_field(uid, "bio", text) elif mode == "interests": set_field(uid, "interests", text) else: return False profile_state.pop(uid, None) await update.message.reply_text("✅ ذخیره شد.") await show_profile(update, context) return True

async def handle_profile_photo(update, context): uid = update.effective_user.id if profile_state.get(uid) != "photo" or not update.message.photo: return False set_field(uid, "photo_file_id", update.message.photo[-1].file_id) profile_state.pop(uid, None) await update.message.reply_text("🖼️ عکس پروفایل ذخیره شد.") await show_profile(update, context) return True

async def handle_location(update, context): uid = update.effective_user.id if profile_state.get(uid) != "geo" or not update.message.location: return False loc = update.message.location set_field(uid, "location_text", f"{loc.latitude:.5f},{loc.longitude:.5f}") profile_state.pop(uid, None) await update.message.reply_text("📍 موقعیت ذخیره شد.") await show_profile(update, context) return True

===================== DICE / LEAGUE / GENERAL =====================

async def dice_game(update, context): uid = update.effective_user.id txt = "🎲 DICE RUSH\n\nروی دکمه بزن و تاس رو بنداز!\n\n🎯 اگر ۶ بیاد:\n⭐ +10 امتیاز\n🏅 +25 XP\n\nبقیه عددها:\n🏅 +1 XP" kb = InlineKeyboardMarkup([[InlineKeyboardButton("🎲 پرتاب تاس", callback_data="roll_dice")],[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]]) if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=kb) else: await update.message.reply_text(txt, reply_markup=kb)

async def roll_dice(update, context): q = update.callback_query await q.answer() uid = q.from_user.id touch_online(uid, q.from_user.username or "", q.from_user.first_name or "") try: d = await q.message.chat.send_dice(emoji="🎲") v = d.dice.value except Exception: v = random.randint(1, 6) if v == 6: add_dice(uid, 10, 25, six=True) txt = "🎉 شیششششش!\n\n⭐ +10 امتیاز\n🏅 +25 XP\n🔥 Streak +1" else: add_dice(uid, 0, 1, six=False) txt = f"🎲 عدد {v} اومد!\n\n🏅 +1 XP" await q.message.reply_text(txt, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎲 دوباره", callback_data="roll_dice")],[InlineKeyboardButton("🏆 لیگ هفتگی", callback_data="menu:league")],[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]]))

async def league(update, context): rows = db.execute("SELECT username, first_name, weekly_points, level FROM users WHERE deleted=0 ORDER BY weekly_points DESC, xp DESC LIMIT 10").fetchall() if not rows: txt = "🏆 هنوز کسی امتیاز نگرفته." else: medals = ["🥇", "🥈", "🥉"] lines = ["🏆 WEEKLY LEAGUE", ""] for i, r in enumerate(rows): nm = r["username"] or r["first_name"] or "Player" pref = medals[i] if i < 3 else f"{i+1}." lines.append(f"{pref} {nm} — {r['weekly_points']} XP") lines += ["", "🎁 رتبه‌های اول تا سوم مشخص می‌شن."] txt = "\n".join(lines) kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]]) if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=kb) else: await update.message.reply_text(txt, reply_markup=kb)

async def private_chat(update, context): uid = update.effective_user.id if uid in private_mode: private_mode.discard(uid) msg = "🔓 Private Mode خاموش شد." else: private_mode.add(uid) memory[uid].clear() msg = "🔒 Private Mode روشن شد.\n\n🧹 حافظه مکالمه پاک شد.\n\n⚠️ این رمزگذاری End-to-End نیست." if update.callback_query: await update.callback_query.edit_message_text(msg, reply_markup=main_kb(uid)) else: await update.message.reply_text(msg, reply_markup=main_kb(uid))

async def smart_tools(update, context): txt = "🧠 SMART TOOLS\n\n📝 خلاصه‌سازی\n🌍 ترجمه\n💻 برنامه‌نویسی\n📚 کمک درسی\n🧮 حل مسئله\n💡 ایده‌پردازی\n✍️ نوشتن\n\nبرای استفاده، AI Chat رو فعال کن." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def link(update, context): txt = "🔗 LINK TOOLS\n\nلینک بفرست و از AI بخواه:\n\n📝 خلاصه کن\n🔎 تحلیل کن\n🌍 ترجمه کن\n📚 توضیح بده" if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def settings(update, context): uid = update.effective_user.id txt = "⚙️ Settings\n\nاز اینجا زبان، پروفایل، Anonymous و Private Mode رو مدیریت کن." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=adv_kb(row_user(uid))) else: await update.message.reply_text(txt, reply_markup=adv_kb(row_user(uid)))

async def about(update, context): txt = "✨ NEXORA AI ✨\n\n🤖 Groq AI\n🎵 AUDD Music Recognition\n🖼️ Hugging Face Image Enhancement\n🎬 TVmaze Search\n🎲 Dice Rush\n🏆 Weekly League\n🕵️ Anonymous Chat\n🌍 Multi-language\n🔒 Private Mode\n👤 Profile Cards\n🛍️ Coin Shop\n🧭 Help Menu" if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def change_language(update, context): txt = "🌍 زبان رو انتخاب کن:" if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=lang_kb()) else: await update.message.reply_text(txt, reply_markup=lang_kb())

async def restart(update, context): uid = update.effective_user.id ai_mode.discard(uid) private_mode.discard(uid) waiting_movie.discard(uid) waiting_music.discard(uid) waiting_photo.discard(uid) profile_state.pop(uid, None) memory[uid].clear() if update.callback_query: await show_menu(update, context) else: await show_menu(update, context)

async def help_menu(update, context): txt = ( "🧭 راهنمای NEXORA\n\n" "help_chat/  - چت ناشناس و خصوصی\n" "help_credit/ - سکه و امتیاز\n" "help_gps/ - افراد نزدیک\n" "help_profile/ - پروفایل\n" "help_pchat/ - درخواست چت\n" "help_direct/ - پیام مستقیم\n" "help_shortcuts/ - میانبرها\n" "help_terms/ - قوانین استفاده\n" "help_onw/ - آنلاین شدن مخاطب\n" "help_chw/ - پایان چت\n" "help_contacts/ - مخاطبین\n" "help_deleteMessage/ - حذف پیام در چت\n" "help_search/ - جستجو بین کاربران\n" "deleted_account/ - حذف اکانت\n" ) if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=help_kb()) else: await update.message.reply_text(txt, reply_markup=help_kb())

async def coin_shop(update, context): txt = "🪙 فروشگاه سکه\n\nاینجا می‌تونی پکیج‌های سکه رو ببینی.\nپرداخت واقعی فعلاً به سیستم پرداخت جدا نیاز داره.\n\nیکی از گزینه‌ها رو انتخاب کن." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=coin_kb()) else: await update.message.reply_text(txt, reply_markup=coin_kb())

===================== PROFILE ADVANCED =====================

def profile_msg(r, user): gender = r["gender"] or "ثبت نشده" ge = "👦" if gender == "پسر" else ("👧" if gender == "دختر" else "🧑") status = "👀 آنلایـــن" if is_online(r) else "🕗 قبلاً آنلاین بود" return ( f"👤 پروفایل کاربر\n\n" f"• نام: {user.first_name}\n" f"• جنسیت: {ge} {gender}\n" f"• استان: {r['province'] or 'ثبت نشده'}\n" f"• شهر: {r['city'] or 'ثبت نشده'}\n" f"• سن: {r['age'] or 'ثبت نشده'}\n\n" f"• بیو: {r['bio'] or 'ثبت نشده'}\n" f"• علایق: {r['interests'] or 'ثبت نشده'}\n" f"• تعداد لایک ها: {r['likes'] or 0}\n\n" f"{status}\n\n" f"🆔 آیدی : {r['anon_user_id'] or '/user_unknown'}\n\n" f"⭐ XP: {r['xp'] or 0}\n" f"🏅 Level: {r['level'] or 1}\n" f"🏆 Weekly: {r['weekly_points'] or 0}\n" f"🎲 Score: {r['dice_score'] or 0}\n" f"🎯 Rolls: {r['dice_rolls'] or 0}\n" f"🔥 Sixes: {r['sixes'] or 0}\n" f"🔥 Streak: {r['streak'] or 0}\n" f"🪙 Coins: {r['coin_balance'] or 0}\n" f"🖼️ عکس: {'دارد' if r['photo_file_id'] else 'ندارد'}" )

async def show_profile(update, context): user = update.effective_user uid = user.id touch_online(uid, user.username or "", user.first_name or "") r = row_user(uid) photo = r["photo_file_id"] or "https://placehold.co/600x600/png?text=NEXORA+Profile" caption = profile_msg(r, user) if update.callback_query: q = update.callback_query try: await q.message.delete() except Exception: pass await context.bot.send_photo(chat_id=q.message.chat.id, photo=photo, caption=caption, reply_markup=profile_kb()) else: await context.bot.send_photo(chat_id=update.effective_chat.id, photo=photo, caption=caption, reply_markup=profile_kb())

async def edit_profile_menu(update, context): await update.callback_query.edit_message_caption(caption="✏️ ویرایش اطلاعات\n\nیکی از این موارد را انتخاب کن:", reply_markup=edit_kb())

async def profile_callback(update, context): q = update.callback_query uid = q.from_user.id data = q.data await q.answer()

if data == "profile:edit":
    await edit_profile_menu(update, context); return
if data == "profile:likes_toggle":
    r = row_user(uid)
    set_field(uid, "likes_enabled", 0 if (r["likes_enabled"] or 1) else 1)
    await show_profile(update, context); return
if data == "profile:view_likes":
    cnt = row_user(uid)["likes"] or 0
    await q.edit_message_text(f"👀 تعداد لایک‌های تو: {cnt}", reply_markup=profile_kb()); return
if data == "profile:blocked":
    rows = db.execute("SELECT blocked_id FROM blocks WHERE user_id=?", (uid,)).fetchall()
    txt = "🚫 بلاک شده ها\n\n" + ("\n".join(f"• {r['blocked_id']}" for r in rows) if rows else "موردی نداری.")
    await q.edit_message_text(txt, reply_markup=profile_kb()); return
if data == "profile:contacts":
    rows = db.execute("SELECT contact_id FROM contacts WHERE user_id=?", (uid,)).fetchall()
    txt = "👥 لیست مخاطبین\n\n" + ("\n".join(f"• {r['contact_id']}" for r in rows) if rows else "هنوز مخاطبی نداری.")
    await q.edit_message_text(txt, reply_markup=profile_kb()); return
if data == "profile:advanced":
    await q.edit_message_caption(caption="🛠 تنظیمات پیشرفته", reply_markup=adv_kb(row_user(uid))); return
if data == "profile:geo":
    profile_state[uid] = "geo"
    await q.edit_message_caption(caption="📍 برای ذخیره موقعیت، لوکیشن تلگرام را بفرست.", reply_markup=edit_kb()); return
if data == "profile:request_filter":
    r = row_user(uid)
    set_field(uid, "allow_chats", 0 if (r["allow_chats"] or 1) else 1)
    await show_profile(update, context); return
if data == "profile:delete":
    set_field(uid, "deleted", 1)
    await q.edit_message_caption(caption="🗑 حساب کاربری حذف/غیرفعال شد.", reply_markup=profile_kb()); return
if data == "profile:link":
    await profile_link(update, context); return
if data == "profile:gender":
    profile_state[uid] = "gender"; await q.edit_message_caption(caption="🧩 جنسیت را بفرست: پسر / دختر", reply_markup=edit_kb()); return
if data == "profile:province":
    profile_state[uid] = "province"; await q.edit_message_caption(caption="🏙 استان را بفرست.", reply_markup=edit_kb()); return
if data == "profile:city":
    profile_state[uid] = "city"; await q.edit_message_caption(caption="🏡 شهر را بفرست.", reply_markup=edit_kb()); return
if data == "profile:age":
    profile_state[uid] = "age"; await q.edit_message_caption(caption="🎂 سن جدیدت رو بفرست.", reply_markup=edit_kb()); return
if data == "profile:bio":
    profile_state[uid] = "bio"; await q.edit_message_caption(caption="📝 بیوی جدیدت رو بفرست.", reply_markup=edit_kb()); return
if data == "profile:interests":
    profile_state[uid] = "interests"; await q.edit_message_caption(caption="❤️ علایقت رو بفرست.", reply_markup=edit_kb()); return
if data == "profile:photo":
    profile_state[uid] = "photo"; await q.edit_message_text("🖼️ عکس جدید پروفایل رو بفرست.", reply_markup=edit_kb()); return

async def handle_profile_text(update, context): uid = update.effective_user.id mode = profile_state.get(uid) if not mode: return False text = update.message.text.strip() if mode == "age": if not text.isdigit(): await update.message.reply_text("فقط عدد بفرست."); return True set_field(uid, "age", int(text)) elif mode == "gender": if "دختر" in text: set_field(uid, "gender", "دختر") elif "پسر" in text: set_field(uid, "gender", "پسر") else: await update.message.reply_text("فقط یکی از این دو: پسر / دختر"); return True elif mode == "province": set_field(uid, "province", text) elif mode == "city": set_field(uid, "city", text) elif mode == "bio": set_field(uid, "bio", text) elif mode == "interests": set_field(uid, "interests", text) else: return False profile_state.pop(uid, None) await update.message.reply_text("✅ ذخیره شد.") await show_profile(update, context) return True

async def handle_profile_photo(update, context): uid = update.effective_user.id if profile_state.get(uid) != "photo" or not update.message.photo: return False set_field(uid, "photo_file_id", update.message.photo[-1].file_id) profile_state.pop(uid, None) await update.message.reply_text("🖼️ عکس پروفایل ذخیره شد.") await show_profile(update, context) return True

async def handle_location(update, context): uid = update.effective_user.id if profile_state.get(uid) != "geo" or not update.message.location: return False loc = update.message.location set_field(uid, "location_text", f"{loc.latitude:.5f},{loc.longitude:.5f}") profile_state.pop(uid, None) await update.message.reply_text("📍 موقعیت ذخیره شد.") await show_profile(update, context) return True

===================== DICE / LEAGUE / OTHERS =====================

async def dice_game(update, context): uid = update.effective_user.id txt = "🎲 DICE RUSH\n\nروی دکمه بزن و تاس رو بنداز!\n\n🎯 اگر ۶ بیاد:\n⭐ +10 امتیاز\n🏅 +25 XP\n\nبقیه عددها:\n🏅 +1 XP" kb = InlineKeyboardMarkup([[InlineKeyboardButton("🎲 پرتاب تاس", callback_data="roll_dice")],[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]]) if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=kb) else: await update.message.reply_text(txt, reply_markup=kb)

async def roll_dice(update, context): q = update.callback_query await q.answer() uid = q.from_user.id touch_online(uid, q.from_user.username or "", q.from_user.first_name or "") try: d = await q.message.chat.send_dice(emoji="🎲") v = d.dice.value except Exception: v = random.randint(1, 6) if v == 6: add_dice(uid, 10, 25, six=True) txt = "🎉 شیششششش!\n\n⭐ +10 امتیاز\n🏅 +25 XP\n🔥 Streak +1" else: add_dice(uid, 0, 1, six=False) txt = f"🎲 عدد {v} اومد!\n\n🏅 +1 XP" await q.message.reply_text(txt, reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🎲 دوباره", callback_data="roll_dice")],[InlineKeyboardButton("🏆 لیگ هفتگی", callback_data="menu:league")],[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]]))

async def league(update, context): rows = db.execute("SELECT username, first_name, weekly_points, level FROM users WHERE deleted=0 ORDER BY weekly_points DESC, xp DESC LIMIT 10").fetchall() if not rows: txt = "🏆 هنوز کسی امتیاز نگرفته." else: medals = ["🥇", "🥈", "🥉"] lines = ["🏆 WEEKLY LEAGUE", ""] for i, r in enumerate(rows): nm = r["username"] or r["first_name"] or "Player" pref = medals[i] if i < 3 else f"{i+1}." lines.append(f"{pref} {nm} — {r['weekly_points']} XP") lines += ["", "🎁 رتبه‌های اول تا سوم مشخص می‌شن."] txt = "\n".join(lines) kb = InlineKeyboardMarkup([[InlineKeyboardButton("⬅️ منوی اصلی", callback_data="menu:main")]]) if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=kb) else: await update.message.reply_text(txt, reply_markup=kb)

async def private_chat(update, context): uid = update.effective_user.id if uid in private_mode: private_mode.discard(uid) msg = "🔓 Private Mode خاموش شد." else: private_mode.add(uid) memory[uid].clear() msg = "🔒 Private Mode روشن شد.\n\n🧹 حافظه مکالمه پاک شد.\n\n⚠️ این رمزگذاری End-to-End نیست." if update.callback_query: await update.callback_query.edit_message_text(msg, reply_markup=main_kb(uid)) else: await update.message.reply_text(msg, reply_markup=main_kb(uid))

async def smart_tools(update, context): txt = "🧠 SMART TOOLS\n\n📝 خلاصه‌سازی\n🌍 ترجمه\n💻 برنامه‌نویسی\n📚 کمک درسی\n🧮 حل مسئله\n💡 ایده‌پردازی\n✍️ نوشتن\n\nبرای استفاده، AI Chat رو فعال کن." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def link(update, context): txt = "🔗 LINK TOOLS\n\nلینک بفرست و از AI بخواه:\n\n📝 خلاصه کن\n🔎 تحلیل کن\n🌍 ترجمه کن\n📚 توضیح بده" if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def settings(update, context): uid = update.effective_user.id txt = "⚙️ Settings\n\nاز اینجا زبان، پروفایل، Anonymous و Private Mode رو مدیریت کن." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=adv_kb(row_user(uid))) else: await update.message.reply_text(txt, reply_markup=adv_kb(row_user(uid)))

async def about(update, context): txt = "✨ NEXORA AI ✨\n\n🤖 Groq AI\n🎵 AUDD Music Recognition\n🖼️ Hugging Face Image Enhancement\n🎬 TVmaze Search\n🎲 Dice Rush\n🏆 Weekly League\n🕵️ Anonymous Chat\n🌍 Multi-language\n🔒 Private Mode\n👤 Profile Cards\n🛍️ Coin Shop\n🧭 Help Menu" if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=back_kb()) else: await update.message.reply_text(txt, reply_markup=back_kb())

async def change_language(update, context): txt = "🌍 زبان رو انتخاب کن:" if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=lang_kb()) else: await update.message.reply_text(txt, reply_markup=lang_kb())

async def restart(update, context): uid = update.effective_user.id ai_mode.discard(uid) private_mode.discard(uid) waiting_movie.discard(uid) waiting_music.discard(uid) waiting_photo.discard(uid) profile_state.pop(uid, None) memory[uid].clear() if update.callback_query: await show_menu(update, context) else: await show_menu(update, context)

async def help_menu(update, context): txt = ( "🧭 راهنمای NEXORA\n\n" "help_chat/  - چت ناشناس و خصوصی\n" "help_credit/ - سکه و امتیاز\n" "help_gps/ - افراد نزدیک\n" "help_profile/ - پروفایل\n" "help_pchat/ - درخواست چت\n" "help_direct/ - پیام مستقیم\n" "help_shortcuts/ - میانبرها\n" "help_terms/ - قوانین استفاده\n" "help_onw/ - آنلاین شدن مخاطب\n" "help_chw/ - پایان چت\n" "help_contacts/ - مخاطبین\n" "help_deleteMessage/ - حذف پیام در چت\n" "help_search/ - جستجو بین کاربران\n" "deleted_account/ - حذف اکانت\n" ) if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=help_kb()) else: await update.message.reply_text(txt, reply_markup=help_kb())

async def coin_shop(update, context): txt = "🪙 فروشگاه سکه\n\nاینجا می‌تونی پکیج‌های سکه رو ببینی.\nپرداخت واقعی فعلاً به سیستم پرداخت جدا نیاز داره.\n\nیکی از گزینه‌ها رو انتخاب کن." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=coin_kb()) else: await update.message.reply_text(txt, reply_markup=coin_kb())

===================== ANON CHAT =====================

def anon_in_pair(uid): return uid in anon_partner

def anon_queued(uid): return uid in anon_searching

def anon_remove_from_queue(uid): anon_searching.discard(uid) try: anon_queue.remove(uid) except ValueError: pass db.execute("DELETE FROM anon_queue WHERE user_id=?", (uid,)) db.commit()

def is_blocked(a, b): x = db.execute("SELECT 1 FROM blocks WHERE user_id=? AND blocked_id=?", (a, b)).fetchone() y = db.execute("SELECT 1 FROM blocks WHERE user_id=? AND blocked_id=?", (b, a)).fetchone() return bool(x or y)

def search_pref_ok(searcher, cand): pref = (searcher["gender_pref"] or "any").lower() if pref == "any": return True if pref == "boy": return (cand["gender"] or "").strip() == "پسر" if pref == "girl": return (cand["gender"] or "").strip() == "دختر" return True

def age_ok(searcher, cand): if not (searcher["same_age_only"] or 0): return True a1, a2 = searcher["age"], cand["age"] if a1 is None or a2 is None: return True return int(a1) == int(a2)

def anon_add_to_queue(uid): if uid in anon_partner or uid in anon_searching: return anon_searching.add(uid) anon_queue.append(uid) db.execute("INSERT OR REPLACE INTO anon_queue(user_id, created_at) VALUES(?,?)", (uid, now_iso())) db.commit()

def anon_set_pair(a, b): anon_partner[a] = b anon_partner[b] = a anon_remove_from_queue(a) anon_remove_from_queue(b) db.execute("DELETE FROM anon_pairs WHERE user_id IN (?,?)", (a, b)) db.execute("INSERT OR REPLACE INTO anon_pairs(user_id, partner_id, created_at) VALUES(?,?,?)", (a, b, now_iso())) db.execute("INSERT OR REPLACE INTO anon_pairs(user_id, partner_id, created_at) VALUES(?,?,?)", (b, a, now_iso())) db.commit()

async def anon_notify_pair(context, a, b): for uid in (a, b): try: await context.bot.send_message( chat_id=uid, text="🤩😉 پیدا کردم و وصل‌تون کردم!\n\nبه مخاطبت 👋 کن 🗣\n\n⚠️ هشدار جدی!:\nاگر مخاطبی که وصل شدید، در همان ابتدای چت درخواست پیوی داد (برای آشنایی و...)، این فرد فیک و کلاهبرداره.\nلطفاً سریعاً گزارش دهید و به هیچ وجه اعتماد نکنید!!!.", reply_markup=anon_kb(), protect_content=True, ) except Exception: pass

async def anon_try_match(context): snap = list(anon_queue) used = set() for i, a in enumerate(snap): if a in used or a in anon_partner: continue ra = row_user(a) if not ra or ra["deleted"]: anon_remove_from_queue(a) continue for b in snap[i+1:]: if b in used or b in anon_partner: continue rb = row_user(b) if not rb or rb["deleted"]: anon_remove_from_queue(b) continue if is_blocked(a, b): continue if search_pref_ok(ra, rb) and search_pref_ok(rb, ra) and age_ok(ra, rb) and age_ok(rb, ra): used.update({a, b}) anon_set_pair(a, b) await anon_notify_pair(context, a, b) break remain = [u for u in snap if u not in used and u not in anon_partner] anon_queue.clear() for u in remain: anon_queue.append(u)

def anon_menu_text(uid): r = row_user(uid) if anon_in_pair(uid): return "🕵️ Anonymous Chat\n\nتو الان مچ شدی.\nپیام‌هات بدون اسم و آیدی می‌ره." if anon_queued(uid): age_state = "✅ فعال" if (r["same_age_only"] or 0) else "غیر فعال" return ( "🔎 درحال جستجوی مخاطب ناشناس شما\n" "🎲  -جستجوی شانسی\n\n" "⏳ حداکثر تا ۲ دقیقه صبر کنید.\n\n" f"⚙️ جستجوی همسن : {age_state}\n" "- غیرفعال کردن : /offیاon\n" "برای وصل شدن خیلی سریع حالت Vip خریداری کنید 👈 /credit" ) return "🕵️ Anonymous Chat\n\nپیدا کردن یک نفر برای چت ناشناس.\nهیچ نام، آیدی یا پروفایلی نمایش داده نمی‌شود.\n\nبرای شروع روی دکمه سبز بزن."

async def anonymous_menu(update, context): uid = update.effective_user.id txt = anon_menu_text(uid) kb = anon_kb() if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=kb) else: await update.message.reply_text(txt, reply_markup=kb)

async def anon_end_chat(context, uid, notify_partner=True): partner = anon_partner.pop(uid, None) anon_remove_from_queue(uid) if partner is not None: anon_partner.pop(partner, None) anon_remove_from_queue(partner) db.execute("DELETE FROM anon_pairs WHERE user_id IN (?,?)", (uid, partner)) db.commit() if notify_partner: try: urow = row_user(uid) await context.bot.send_message( chat_id=partner, text=f"چت شما با {urow['anon_user_id'] or '/user_unknown'} توسط شما قطع شد", reply_markup=anon_kb(), protect_content=True, ) except Exception: pass return partner

async def send_anon_to_target(context, sender_id, target_id, text=None, photo=None, voice=None, audio=None, video=None, caption=None): try: if text is not None: sent = await context.bot.send_message(chat_id=target_id, text=text, protect_content=True) elif photo is not None: sent = await context.bot.send_photo(chat_id=target_id, photo=photo, caption=caption or None, protect_content=True) elif voice is not None: sent = await context.bot.send_voice(chat_id=target_id, voice=voice, protect_content=True) elif audio is not None: sent = await context.bot.send_audio(chat_id=target_id, audio=audio, protect_content=True) elif video is not None: sent = await context.bot.send_video(chat_id=target_id, video=video, caption=caption or None, protect_content=True) else: return False db.execute("INSERT INTO anon_message_log(sender_id, receiver_id, receiver_chat_message_id, created_at) VALUES(?,?,?,?)", (sender_id, target_id, sent.message_id if sent else None, now_iso())) db.commit() return True except Exception: return False

async def anon_relay_text(update, context): uid = update.effective_user.id inbox_target = context.user_data.get("anon_inbox_target") if inbox_target: ok = await send_anon_to_target(context, uid, inbox_target, text=update.message.text) await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.") return True if anon_in_pair(uid): partner = anon_partner.get(uid) if not partner: await anon_end_chat(context, uid, notify_partner=False) return False ok = await send_anon_to_target(context, uid, partner, text=update.message.text) await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.", reply_markup=anon_kb()) return True if anon_queued(uid): await update.message.reply_text("🔍 هنوز در صف جستجو هستی...", reply_markup=anon_kb()) return True return False

async def anon_relay_media(update, context): uid = update.effective_user.id inbox_target = context.user_data.get("anon_inbox_target") if inbox_target: if update.message.photo: ok = await send_anon_to_target(context, uid, inbox_target, photo=update.message.photo[-1].file_id, caption=update.message.caption) elif update.message.voice: ok = await send_anon_to_target(context, uid, inbox_target, voice=update.message.voice.file_id) elif update.message.audio: ok = await send_anon_to_target(context, uid, inbox_target, audio=update.message.audio.file_id) elif update.message.video: ok = await send_anon_to_target(context, uid, inbox_target, video=update.message.video.file_id, caption=update.message.caption) else: ok = False await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال این فایل ممکن نشد.") return True if anon_in_pair(uid): partner = anon_partner.get(uid) if not partner: await anon_end_chat(context, uid, notify_partner=False) return False if update.message.photo: ok = await send_anon_to_target(context, uid, partner, photo=update.message.photo[-1].file_id, caption=update.message.caption) elif update.message.voice: ok = await send_anon_to_target(context, uid, partner, voice=update.message.voice.file_id) elif update.message.audio: ok = await send_anon_to_target(context, uid, partner, audio=update.message.audio.file_id) elif update.message.video: ok = await send_anon_to_target(context, uid, partner, video=update.message.video.file_id, caption=update.message.caption) else: ok = False await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال این فایل ممکن نشد.", reply_markup=anon_kb()) return True if anon_queued(uid): await update.message.reply_text("🔍 هنوز در صف جستجو هستی...", reply_markup=anon_kb()) return True return False

async def anon_profile(update, context): uid = update.callback_query.from_user.id partner = anon_partner.get(uid) if not partner: await update.callback_query.edit_message_text("هنوز با کسی وصل نیستی.", reply_markup=anon_kb()) return r = row_user(partner) if not r: await update.callback_query.edit_message_text("پروفایل پیدا نشد.", reply_markup=anon_kb()) return gender = r["gender"] or "ثبت نشده" ge = "👦" if gender == "پسر" else ("👧" if gender == "دختر" else "🧑") txt = ( f"👤 پروفایل کاربر\n\n" f"• نام: {r['first_name'] or 'User'}\n" f"• جنسیت: {ge} {gender}\n" f"• استان: {r['province'] or 'ثبت نشده'}\n" f"• شهر: {r['city'] or 'ثبت نشده'}\n" f"• سن: {r['age'] or 'ثبت نشده'}\n" f"• تعداد لایک ها: {r['likes'] or 0}\n" f"• آیدی: {r['anon_user_id'] or '/user_unknown'}" ) kb = InlineKeyboardMarkup([ [InlineKeyboardButton("❤️ لایک", callback_data="anon:like"), InlineKeyboardButton("💬 چت خصوصی", callback_data="anon:private")], [InlineKeyboardButton("🚨 گزارش کاربر", callback_data="anon:report"), InlineKeyboardButton("🚫 بلاک", callback_data="anon:block")], [InlineKeyboardButton("➕ افزودن به مخاطبین", callback_data="anon:contact"), InlineKeyboardButton("🗑 حذف پیام ها", callback_data="anon:delete_msgs")], [InlineKeyboardButton("❌ پایان چت", callback_data="anon:stop"), InlineKeyboardButton("⬅️ برگشت", callback_data="menu:anon")], ]) await update.callback_query.edit_message_text(txt, reply_markup=kb)

async def anon_delete_msgs(update, context): uid = update.callback_query.from_user.id partner = anon_partner.get(uid) if not partner: await update.callback_query.edit_message_text("فعلاً مچی نداری.", reply_markup=anon_kb()) return urow = row_user(uid) cmd = f"/delete_messages_{(urow['anon_user_id'] or '').replace('/user_','')}" await update.callback_query.edit_message_text(f"🗑تا 30 دقیقه بعد اتمام چت می‌تونی با دستور زیر پیام‌های ارسال شده رو به طرف مقابل پاک کنی!\n{cmd}", reply_markup=anon_kb())

async def anon_private(update, context): await update.callback_query.edit_message_text("🔒 چت خصوصی\n\nprotect_content=True فقط تا حدی جلوی فوروارد/سنجاق می‌گیرد، نه ضداسکرین‌شات مطلق.", reply_markup=anon_kb())

===================== DEEPLINK / COMMANDS =====================

async def handle_inbox_link(update, context, arg): code = arg.split("sc-", 1)[1].strip() target = db.execute("SELECT * FROM users WHERE anon_user_id=?", (f"/user_{code}",)).fetchone() if not target: await update.message.reply_text("لینک ناشناس پیدا نشد.") return context.user_data["anon_inbox_target"] = target["user_id"] await update.message.reply_text("سلام . هستم ✋\n\nلینک ناشناس باز شد. حالا هر پیامی بفرستی، بدون اینکه اسمت معلوم شود می‌رسد.\nبرای توقف، /stop_inbox را بزن.")

async def instagram_cmd(update, context): await update.message.reply_text("برای لینک ناشناس، از پروفایل روی «🔗 لینک ناشناس من» بزن یا /start را با لینک ناشناس باز کن.")

async def stop_inbox_cmd(update, context): context.user_data.pop("anon_inbox_target", None) await update.message.reply_text("✅ حالت پیام ناشناس لینک متوقف شد.")

async def delete_messages_cmd(update, context): uid = update.effective_user.id txt = update.message.text.strip() m = re.match(r"^/delete_messages_(.+)$", txt) if not m: return False code = m.group(1) target = db.execute("SELECT * FROM users WHERE anon_user_id=?", (f"/user_{code}",)).fetchone() if not target: await update.message.reply_text("کاربر پیدا نشد.") return True target_id = target["user_id"] cutoff = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat() rows = db.execute( "SELECT * FROM anon_message_log WHERE created_at>=? AND ((sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?))", (cutoff, uid, target_id, target_id, uid), ).fetchall() deleted = 0 for r in rows: try: if r["receiver_chat_message_id"]: await context.bot.delete_message(chat_id=r["receiver_id"], message_id=r["receiver_chat_message_id"]) deleted += 1 except Exception: pass await update.message.reply_text(f"🗑 {deleted} پیام پاک شد.") return True

===================== HELP / COIN =====================

async def help_menu(update, context): txt = ( "🧭 راهنمای NEXORA\n\n" "help_chat/  - چت ناشناس و خصوصی\n" "help_credit/ - سکه و امتیاز\n" "help_gps/ - افراد نزدیک\n" "help_profile/ - پروفایل\n" "help_pchat/ - درخواست چت\n" "help_direct/ - پیام مستقیم\n" "help_shortcuts/ - میانبرها\n" "help_terms/ - قوانین استفاده\n" "help_onw/ - آنلاین شدن مخاطب\n" "help_chw/ - پایان چت\n" "help_contacts/ - مخاطبین\n" "help_deleteMessage/ - حذف پیام در چت\n" "help_search/ - جستجو بین کاربران\n" "deleted_account/ - حذف اکانت\n" ) if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=help_kb()) else: await update.message.reply_text(txt, reply_markup=help_kb())

async def coin_shop(update, context): txt = "🪙 فروشگاه سکه\n\nاینجا می‌تونی پکیج‌های سکه رو ببینی.\nپرداخت واقعی فعلاً به سیستم پرداخت جدا نیاز داره.\n\nیکی از گزینه‌ها رو انتخاب کن." if update.callback_query: await update.callback_query.edit_message_text(txt, reply_markup=coin_kb()) else: await update.message.reply_text(txt, reply_markup=coin_kb())

===================== EXTRA ROUTER =====================

async def profile_link(update, context): uid = update.effective_user.id r = row_user(uid) await update.callback_query.edit_message_text( "سلام . هستم ✋\n\n" "لینک زیر رو لمس کن و هر حرفی که تو دلت هست یا هر انتقادی که نسبت به من داری رو با خیال راحت بنویس و بفرست. بدون اینکه از اسمت باخبر بشم پیامت به من می‌رسه. خودتم می‌تونی امتحان کنی و از بقیه بخوای راحت و ناشناس بهت پیام بفرستن، حرفای خیلی جالبی می‌شنوی! 😉\n\n" "👇👇\n" f"{anon_link(r)}\n\n" "☝️ پیام بالا رو به دوستات و گروه‌هایی که می‌شناسی فـوروارد کن یا لـینک داخلش رو تو شبکه‌های اجتماعی بذار و توئیت کن، تا بقیه بتونن بهت پیام ناشناس بفرستن. پیام‌ها از طریق همین برنامه بهت می‌رسه.\n\n" "اینستاگرام داری و میخوای دنبال کننده های اینستاگرامت برات پیام ناشناس بفرستن؟\n" "پس روی دستور 👈🏻 /Instagram کلیک کن!", reply_markup=profile_kb(), )

async def profile_adv(update, context, data): uid = update.callback_query.from_user.id r = row_user(uid) if data == "adv:silent": set_field(uid, "silent_mode", 0 if (r["silent_mode"] or 0) else 1) await show_profile(update, context); return True if data == "adv:request_filter": set_field(uid, "allow_chats", 0 if (r["allow_chats"] or 1) else 1) await show_profile(update, context); return True if data == "adv:alarm": set_field(uid, "alarm_mode", 0 if (r["alarm_mode"] or 0) else 1) await show_profile(update, context); return True if data == "adv:delete": set_field(uid, "deleted", 1) await update.callback_query.edit_message_text("🗑 حذف اکانت انجام شد.", reply_markup=main_kb(uid)) return True if data == "adv:age_filter": set_field(uid, "same_age_only", 0 if (r["same_age_only"] or 0) else 1) await show_profile(update, context); return True return False

async def extra_callbacks(update, context): q = update.callback_query data = q.data uid = q.from_user.id

if data == "menu:help": await help_menu(update, context); return True
if data == "menu:coins": await coin_shop(update, context); return True
if data == "menu:anon": await anonymous_menu(update, context); return True
if data == "menu:main": await show_menu(update, context); return True
if data == "menu:ai": await toggle_ai(update, context); return True
if data == "menu:tools": await smart_tools(update, context); return True
if data == "menu:music": await music(update, context); return True
if data == "menu:movie": await movie(update, context); return True
if data == "menu:photo": await photo_tools(update, context); return True
if data == "menu:profile": await show_profile(update, context); return True
if data == "menu:dice": await dice_game(update, context); return True
if data == "menu:league": await league(update, context); return True
if data == "menu:private": await private_chat(update, context); return True
if data == "menu:language": await change_language(update, context); return True
if data == "menu:settings": await settings(update, context); return True
if data == "menu:about": await about(update, context); return True
if data == "menu:restart": await restart(update, context); return True

if data.startswith("lang:"):
    set_lang(uid, data.split(":", 1)[1])
    await q.edit_message_text(main_text(uid), reply_markup=main_kb(uid))
    return True

if data in ("profile:edit","profile:age","profile:gender","profile:province","profile:city","profile:bio","profile:interests","profile:photo","profile:geo","profile:likes_toggle","profile:view_likes","profile:blocked","profile:contacts","profile:advanced","profile:request_filter","profile:delete","profile:link"):
    await profile_callback(update, context)
    return True
if data.startswith("adv:"):
    await profile_adv(update, context, data)
    return True

if data == "photo:enhance":
    waiting_photo.add(uid)
    await q.edit_message_text("🖼️ عکس رو بفرست.\n\n✨ کیفیت تصویر رو افزایش می‌دم.", reply_markup=back_kb())
    return True
if data == "photo:profile":
    profile_state[uid] = "photo"
    await q.edit_message_text("🖼️ عکس جدید پروفایل رو بفرست.", reply_markup=edit_kb())
    return True

if data == "roll_dice":
    await roll_dice(update, context)
    return True

# anon
if data == "anon:search":
    anon_add_to_queue(uid); await q.edit_message_text(anon_menu_text(uid), reply_markup=anon_kb()); await anon_try_match(context); return True
if data == "anon:search_random":
    set_field(uid, "gender_pref", "any"); anon_add_to_queue(uid); await q.edit_message_text(anon_menu_text(uid), reply_markup=anon_kb()); await anon_try_match(context); return True
if data == "anon:search_boy":
    r = row_user(uid)
    if (r["coin_balance"] or 0) < 1:
        await q.edit_message_text("🪙 برای جستجوی پسر باید 1 سکه داشته باشی.", reply_markup=coin_kb()); return True
    db.execute("UPDATE users SET coin_balance=coin_balance-1, gender_pref='boy', updated_at=? WHERE user_id=?", (now_iso(), uid)); db.commit(); anon_add_to_queue(uid); await q.edit_message_text(anon_menu_text(uid), reply_markup=anon_kb()); await anon_try_match(context); return True
if data == "anon:search_girl":
    r = row_user(uid)
    if (r["coin_balance"] or 0) < 1:
        await q.edit_message_text("🪙 برای جستجوی دختر باید 1 سکه داشته باشی.", reply_markup=coin_kb()); return True
    db.execute("UPDATE users SET coin_balance=coin_balance-1, gender_pref='girl', updated_at=? WHERE user_id=?", (now_iso(), uid)); db.commit(); anon_add_to_queue(uid); await q.edit_message_text(anon_menu_text(uid), reply_markup=anon_kb()); await anon_try_match(context); return True
if data == "anon:age_toggle":
    r = row_user(uid)
    set_field(uid, "same_age_only", 0 if (r["same_age_only"] or 0) else 1)
    await anonymous_menu(update, context); return True
if data == "anon:next":
    await anon_end_chat(context, uid, True); anon_add_to_queue(uid); await q.edit_message_text("⏭️ نفر بعدی...\n\nدارم یک نفر جدید پیدا می‌کنم.", reply_markup=anon_kb()); await anon_try_match(context); return True
if data == "anon:stop":
    await anon_end_chat(context, uid, True); await q.edit_message_text("❌ چت ناشناس پایان یافت.", reply_markup=main_kb(uid)); return True
if data == "anon:report":
    partner = anon_partner.get(uid)
    if partner and ADMIN_ID:
        try:
            await context.bot.send_message(chat_id=ADMIN_ID, text=f"🚨 Anonymous report\n\nUser: {uid}\nPartner: {partner}")
        except Exception:
            pass
    await q.edit_message_text("🚨 گزارش ثبت شد.", reply_markup=anon_kb()); return True
if data == "anon:block":
    partner = anon_partner.get(uid)
    if partner:
        db.execute("INSERT OR REPLACE INTO blocks(user_id, blocked_id, created_at) VALUES(?,?,?)", (uid, partner, now_iso())); db.commit()
    await q.edit_message_text("🚫 کاربر بلاک شد.", reply_markup=anon_kb()); return True
if data == "anon:contact":
    partner = anon_partner.get(uid)
    if partner:
        db.execute("INSERT OR REPLACE INTO contacts(user_id, contact_id, created_at) VALUES(?,?,?)", (uid, partner, now_iso())); db.commit()
    await q.edit_message_text("➕ به مخاطبین اضافه شد.", reply_markup=anon_kb()); return True
if data == "anon:private":
    await q.edit_message_text("🔒 چت خصوصی\n\n`protect_content=True` فقط تا حدی جلوی فوروارد/سنجاق می‌گیرد، نه ضداسکرین‌شات مطلق.", reply_markup=anon_kb()); return True
if data == "anon:profile":
    await anon_profile(update, context); return True
if data == "anon:delete_msgs":
    await anon_delete_msgs(update, context); return True
if data == "anon:like":
    partner = anon_partner.get(uid)
    if partner:
        add_like(partner, uid)
    await q.edit_message_text("❤️ لایک ثبت شد.", reply_markup=anon_kb()); return True

return False

async def callback_handler(update, context): q = update.callback_query data = q.data user = q.from_user touch_online(user.id, user.username or "", user.first_name or "") await q.answer()

if await extra_callbacks(update, context):
    return

if data in ("profile:edit","profile:age","profile:gender","profile:province","profile:city","profile:bio","profile:interests","profile:photo","profile:geo","profile:likes_toggle","profile:view_likes","profile:blocked","profile:contacts","profile:advanced","profile:request_filter","profile:delete","profile:link"):
    await profile_callback(update, context); return

if data == "roll_dice":
    await roll_dice(update, context); return

===================== START / COMMANDS =====================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE): user = update.effective_user touch_online(user.id, user.username or "", user.first_name or "") r = row_user(user.id)

if context.args and len(context.args) >= 1 and context.args[0].startswith("sc-"):
    await handle_inbox_link(update, context, context.args[0])
    return

if not r["language_set"] or not r["language"]:
    await update.message.reply_text("✨ Welcome to NEXORA! 🤖🔥\n\n🌍 Please choose your language:", reply_markup=lang_kb())
    return
await show_menu(update, context)

async def silent_cmd(update, context): uid = update.effective_user.id r = row_user(uid) set_field(uid, "silent_mode", 0 if (r["silent_mode"] or 0) else 1) await update.message.reply_text("✅ حالت سایلنت تغییر کرد.")

async def deleted_account_cmd(update, context): set_field(update.effective_user.id, "deleted", 1) await update.message.reply_text("🗑 حساب کاربری حذف/غیرفعال شد.")

async def credit_cmd(update, context): await coin_shop(update, context)

async def stop_inbox_cmd(update, context): context.user_data.pop("anon_inbox_target", None) await update.message.reply_text("✅ حالت پیام ناشناس لینک متوقف شد.")

async def instagram_cmd(update, context): await update.message.reply_text("برای لینک ناشناس، از پروفایل روی «🔗 لینک ناشناس من» بزن یا /start را با لینک ناشناس باز کن.")

async def delete_messages_cmd(update, context): uid = update.effective_user.id txt = update.message.text.strip() m = re.match(r"^/delete_messages_(.+)$", txt) if not m: return False code = m.group(1) target = db.execute("SELECT * FROM users WHERE anon_user_id=?", (f"/user_{code}",)).fetchone() if not target: await update.message.reply_text("کاربر پیدا نشد.") return True target_id = target["user_id"] cutoff = (datetime.now(timezone.utc) - timedelta(minutes=30)).isoformat() rows = db.execute( "SELECT * FROM anon_message_log WHERE created_at>=? AND ((sender_id=? AND receiver_id=?) OR (sender_id=? AND receiver_id=?))", (cutoff, uid, target_id, target_id, uid), ).fetchall() deleted = 0 for r in rows: try: if r["receiver_chat_message_id"]: await context.bot.delete_message(chat_id=r["receiver_id"], message_id=r["receiver_chat_message_id"]) deleted += 1 except Exception: pass await update.message.reply_text(f"🗑 {deleted} پیام پاک شد.") return True

===================== TEXT / MEDIA =====================

async def handle_inbox_link(update, context, arg): code = arg.split("sc-", 1)[1].strip() target = db.execute("SELECT * FROM users WHERE anon_user_id=?", (f"/user_{code}",)).fetchone() if not target: await update.message.reply_text("لینک ناشناس پیدا نشد.") return context.user_data["anon_inbox_target"] = target["user_id"] await update.message.reply_text("سلام . هستم ✋\n\nلینک ناشناس باز شد. حالا هر پیامی بفرستی، بدون اینکه اسمت معلوم شود می‌رسد.\nبرای توقف، /stop_inbox را بزن.")

async def handle_text(update, context): user = update.effective_user touch_online(user.id, user.username or "", user.first_name or "") uid = user.id text = update.message.text.strip()

if await handle_profile_text(update, context):
    return
if await anon_relay_text(update, context):
    return
if await delete_messages_cmd(update, context):
    return

if has_insult(text):
    await report_insult(update, text)

if context.user_data.get("anon_inbox_target"):
    target = context.user_data["anon_inbox_target"]
    ok = await send_anon_to_target(context, uid, target, text=text)
    await update.message.reply_text("✅ فرستاده شد." if ok else "❌ ارسال پیام ممکن نشد.")
    return

if text == "/help_chat": await anonymous_menu(update, context); return
if text == "/help_credit": await coin_shop(update, context); return
if text == "/help_gps": await update.message.reply_text("📍 افراد نزدیک\n\nاین بخش برای نمایش افراد نزدیک یا هم‌مکان است."); return
if text == "/help_profile": await show_profile(update, context); return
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
if text == "/on":
    set_field(uid, "same_age_only", 1); await update.message.reply_text("✅ همسن: روشن"); return
if text == "/off":
    set_field(uid, "same_age_only", 0); await update.message.reply_text("✅ همسن: خاموش"); return

if text in LANGUAGES:
    set_lang(uid, LANGUAGES[text]); await show_menu(update, context); return

if uid in waiting_movie:
    await search_movie(update, context); return
if uid in waiting_music:
    await search_music_text(update, context); return

if text == t(uid, "ai"): await toggle_ai(update, context); return
if text == t(uid, "tools"): await smart_tools(update, context); return
if text == t(uid, "music"): await music(update, context); return
if text == t(uid, "movie"): await movie(update, context); return
if text == t(uid, "photo"): await photo_tools(update, context); return
if text == t(uid, "profile"): await show_profile(update, context); return
if text == t(uid, "game"): await dice_game(update, context); return
if text == t(uid, "league"): await league(update, context); return
if text == t(uid, "private"): await private_chat(update, context); return
if text == t(uid, "anon"): await anonymous_menu(update, context); return
if text == t(uid, "language"): await change_language(update, context); return
if text == t(uid, "settings"): await settings(update, context); return
if text == t(uid, "about"): await about(update, context); return
if text == t(uid, "restart"): await restart(update, context); return

if uid in ai_mode:
    await ask_ai(update, context)
    return

await update.message.reply_text("👇 از منوی اصلی یکی رو انتخاب کن.", reply_markup=main_kb(uid))

async def handle_media(update, context): user = update.effective_user touch_online(user.id, user.username or "", user.first_name or "") uid = user.id

if await handle_profile_photo(update, context):
    return
if await handle_location(update, context):
    return
if await anon_relay_media(update, context):
    return

if uid in waiting_photo and update.message.photo:
    waiting_photo.discard(uid)
    await do_enhance_photo(update, context)
    return

if update.message.audio or update.message.voice or update.message.video:
    await recognize_music(update, context)
    return

===================== RUN =====================

def main(): init_db() app = Application.builder().token(BOT_TOKEN).build()

app.add_handler(CommandHandler("start", start))
app.add_handler(CommandHandler("Instagram", instagram_cmd))
app.add_handler(CommandHandler("silent", silent_cmd))
app.add_handler(CommandHandler("deleted_account", deleted_account_cmd))
app.add_handler(CommandHandler("credit", credit_cmd))
app.add_handler(CommandHandler("stop_inbox", stop_inbox_cmd))
app.add_handler(CommandHandler("delete_messages", delete_messages_cmd))

app.add_handler(CallbackQueryHandler(callback_handler))
app.add_handler(MessageHandler(filters.LOCATION, handle_media))
app.add_handler(MessageHandler(filters.PHOTO | filters.AUDIO | filters.VOICE | filters.VIDEO, handle_media))
app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))

print("🤖 NEXORA is running...")
app.run_polling(drop_pending_updates=True)

if name == "main": main()
