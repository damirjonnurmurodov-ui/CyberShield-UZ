"""
CyberShield UZ — asosiy Telegram bot.
Kirish: faqat whitelist (users.db). Barcha harakatlar activity.log ga yoziladi.
Sozlamalar: .env orqali API_TOKEN, ADMIN_ID. Docker: DATA_DIR, SANDBOX_DIR.
"""
import asyncio
import logging
import os
import random
import re
import sqlite3
import urllib.parse
import uuid
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()
from datetime import datetime, timezone, timedelta

from aiogram import Bot, Dispatcher, F
from aiogram.filters import Command
from aiogram.types import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

from services.rate_limit import check_rate_limit

# Loyiha boshlangan vaqt (birinchi commit) — "nechi soatdan beri" hisobi uchun
_PROJECT_START = datetime(2026, 3, 17, 4, 47, 13, tzinfo=timezone(timedelta(hours=5)))


def _format_uptime_since_start() -> str:
    """Loyiha boshlangan vaqtidan hozirgacha necha kun/soat o'tganini qaytaradi."""
    uz = timezone(timedelta(hours=5))
    now = datetime.now(uz)
    delta = now - _PROJECT_START
    total_sec = max(0, int(delta.total_seconds()))
    hours = total_sec // 3600
    days = hours // 24
    hours = hours % 24
    if days > 0:
        return f"{days} kun {hours} soatdan beri dastur ustida ishlanmoqda"
    return f"{hours} soatdan beri dastur ustida ishlanmoqda"


# --- SOZLAMALAR (env dan) ---
API_TOKEN = os.getenv("BOT_TOKEN") or os.getenv("API_TOKEN", "")
ADMIN_ID = int(os.getenv("ADMIN_IDS") or os.getenv("ADMIN_ID", "0"))
DATA_DIR = Path(os.getenv("DATA_DIR", "."))
SANDBOX_DIR = os.getenv("SANDBOX_DIR")  # APK tahlil sandbox (ixtiyoriy)
UPLOAD_DIR = (Path(SANDBOX_DIR) / "uploads") if SANDBOX_DIR else (DATA_DIR / "uploads")
WEBAPP_BASE_URL = os.getenv("WEBAPP_BASE_URL", "").rstrip("/")  # WebApp hisobotlar uchun (HTTPS)
TRAP_BASE_URL = os.getenv("TRAP_BASE_URL", "").rstrip("/")

# Railway avtomatik aniqlash - bir necha variant
if not TRAP_BASE_URL:
    # Variant 1: Railway_PUBLIC_DOMAIN (eng ishonchli)
    railway_domain = os.getenv("RAILWAY_PUBLIC_DOMAIN", "")
    if railway_domain:
        TRAP_BASE_URL = f"https://{railway_domain}"
    
    # Variant 2: RAILWAY_STATIC_URL (backup)
    if not TRAP_BASE_URL:
        static_url = os.getenv("RAILWAY_STATIC_URL", "")
        if static_url:
            TRAP_BASE_URL = f"https://{static_url}"
    
    # Variant 3: RAILWAY_SERVICE_NAME + .up.railway.app (default domain)
    if not TRAP_BASE_URL:
        service_name = os.getenv("RAILWAY_SERVICE_NAME", "")
        if service_name:
            TRAP_BASE_URL = f"https://{service_name}.up.railway.app"

TRAP_PATH = (os.getenv("TRAP_PATH", "t") or "t").strip().strip("/") or "t"  # /meet/, /profile/ — haqiqiy linkga o'xshash
if not re.match(r"^[a-zA-Z0-9_-]+$", TRAP_PATH):
    TRAP_PATH = "t"

# Logging sozlamalari
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# activity.log rotatsiya (hajm cheklovi)
ACTIVITY_LOG_MAX_BYTES = int(os.getenv("ACTIVITY_LOG_MAX_BYTES", str(2 * 1024 * 1024)))  # 2 MB
ACTIVITY_LOG_BACKUP_COUNT = int(os.getenv("ACTIVITY_LOG_BACKUP_COUNT", "5"))
_activity_logger: logging.Logger | None = None

def _db_path():
    return DATA_DIR / "users.db"


def _shorten_trap_url(long_url: str) -> str:
    """Tuzoq havolasini qisqartirish (is.gd). Telegram «Перейти по ссылке?» da qisqa URL ko'rinadi."""
    try:
        import urllib.request
        enc = urllib.parse.quote(long_url, safe="")
        req = urllib.request.urlopen(
            f"https://is.gd/create.php?format=simple&url={enc}",
            timeout=5,
        )
        short = req.read().decode().strip()
        if short.startswith("https://") or short.startswith("http://"):
            return short
    except Exception as e:
        logger.debug("is.gd qisqartirish xato: %s", e)
    return long_url


def _get_guest_start_text() -> str:
    """Oddiy foydalanuvchi (staff emas) uchun /start matni."""
    return (
        "🛡️ CyberShield UZ — kiberxavfsizlik tizimi.\n\n"
        "Bu bot maxsus xodimlar uchun. Shubali havola yoki xabar bildirmoqchi bo'lsangiz, "
        "quyidagi tugmani bosing va havolani yuboring — administratorlar ko'rib chiqadi."
    )


def get_guest_keyboard() -> ReplyKeyboardMarkup:
    """Oddiy foydalanuvchi uchun klaviatura — faqat shubali havola bildirish."""
    return ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(text="📩 Shubali havola bildirish")]],
        resize_keyboard=True,
    )


def _get_start_status_text() -> str:
    """/start va Bosh sahifa da ko'rsatiladigan qisqa matn: salomlashuv + pastdagi tugmalar + funksiyalar statusi."""
    return (
        "🛡️ CyberShield UZ ga xush kelibsiz!\n\n"
        "Barcha imkoniyatlar pastdagi tugmalar orqali.\n\n"
        "✅ Hozir to'liq ishlayotgan funksiyalar: APK tahlil, Tuzoq havola, URL tekshirish, "
        "Hisobotlar, Statistika, Status, Xodim/Admin boshqaruvi. Boshqalari ham shu asosda ishlaydi.\n\n"
        "⏳ Agar biror funksiya ishlamasa, tez orada tuzatiladi."
    )


# Klaviatura tugmalari matnlari (F.text handler uchun)
_BTN_APK = "🔍 APK tahlil"
_BTN_TRAP = "🎣 Tuzoq havola"
_BTN_URL = "🔗 URL tekshirish"
_BTN_REPORTS = "📋 Hisobotlar"
_BTN_STATS = "📊 Statistika"
_BTN_STATUS = "📡 Status"
_BTN_ADD_STAFF = "👤 Xodim qo'shish"
_BTN_REMOVE_STAFF = "🗑 Xodim o'chirish"
_BTN_ADD_ADMIN = "👑 Admin qo'shish"
_BTN_REMOVE_ADMIN = "👑 Admin olib tashlash"
_BTN_USER_INFO = "🆔 Foydalanuvchi ID"
_BTN_BOSH = "🏠 Bosh sahifa"


def get_main_keyboard() -> ReplyKeyboardMarkup:
    """Bosh sahifa va /start da ko'rinadigan pastdagi klaviatura (stikerlar bilan)."""
    keyboard = [
        [KeyboardButton(text=_BTN_BOSH)],
        [KeyboardButton(text=_BTN_APK), KeyboardButton(text=_BTN_TRAP), KeyboardButton(text=_BTN_URL)],
        [KeyboardButton(text=_BTN_REPORTS), KeyboardButton(text=_BTN_STATS), KeyboardButton(text=_BTN_STATUS)],
        [KeyboardButton(text=_BTN_ADD_STAFF), KeyboardButton(text=_BTN_REMOVE_STAFF)],
        [KeyboardButton(text=_BTN_ADD_ADMIN), KeyboardButton(text=_BTN_REMOVE_ADMIN)],
        [KeyboardButton(text=_BTN_USER_INFO)],
    ]
    return ReplyKeyboardMarkup(keyboard=keyboard, resize_keyboard=True)


# Tuzoq havolasida ko'rinadigan "qiziqarli" slug uchun so'zlar (firibgar bosishi oson)
_TRAP_SLUG_WORDS = (
    "sovga", "bepul", "yutuq", "aksiya", "kupon", "top", "profil", "batafsil",
    "yangi", "tanishuv", "video", "foto", "hisob", "xabar", "yuklab", "yopiq",
    "maxfiy", "tezkor", "rasmiy", "tasdiq", "kiritish", "chiqish", "kabinet",
)


def _generate_trap_slug(conn: sqlite3.Connection) -> str:
    """Unikal, odamga tushunarli slug generatsiya (masalan sovga-42, tanishuv-777)."""
    for _ in range(20):
        word = random.choice(_TRAP_SLUG_WORDS)
        num = random.randint(10, 999)
        slug = f"{word}-{num}"
        exists = conn.execute("SELECT 1 FROM traps WHERE slug = ?", (slug,)).fetchone()
        if not exists:
            return slug
    return uuid.uuid4().hex[:10]


def _log_path():
    return DATA_DIR / "activity.log"


# Ma'lumotlar bazasini yaratish (SQLite)
def init_db():
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_db_path()))
    cursor = conn.cursor()
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS staff
                      (user_id INTEGER PRIMARY KEY, added_by INTEGER)"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS events
                      (id INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT, user_id INTEGER, detail TEXT, created_at TEXT)"""
    )
    cursor.execute(
        """CREATE TABLE IF NOT EXISTS traps
                      (trap_id TEXT PRIMARY KEY, owner_id INTEGER, slug TEXT, created_at TEXT)"""
    )
    cursor.execute(
        "CREATE TABLE IF NOT EXISTS admins (user_id INTEGER PRIMARY KEY)"
    )
    if ADMIN_ID:
        cursor.execute(
            "INSERT OR IGNORE INTO staff (user_id, added_by) VALUES (?, ?)",
            (ADMIN_ID, 0),
        )
    conn.commit()
    conn.close()


def _get_activity_logger() -> logging.Logger:
    """RotatingFileHandler bilan activity logger (bir marta yaratiladi)."""
    global _activity_logger
    if _activity_logger is not None:
        return _activity_logger
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    from logging.handlers import RotatingFileHandler
    _activity_logger = logging.getLogger("cybershield.activity")
    _activity_logger.setLevel(logging.INFO)
    handler = RotatingFileHandler(
        _log_path(),
        maxBytes=ACTIVITY_LOG_MAX_BYTES,
        backupCount=ACTIVITY_LOG_BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(message)s"))
    _activity_logger.addHandler(handler)
    _activity_logger.propagate = False
    return _activity_logger


def log_activity(user_id: int, action: str, detail: str = ""):
    """Xodim harakatini activity.log ga yozish (rotatsiya bilan)."""
    line = f"{datetime.utcnow().isoformat()}Z | user_id={user_id} | {action} | {detail}\n"
    _get_activity_logger().info(line.rstrip())


# Ruxsatni tekshirish funksiyasi
def is_staff(user_id: int) -> bool:
    conn = sqlite3.connect(str(_db_path()))
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM staff WHERE user_id = ?", (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result is not None


def is_admin(user_id: int) -> bool:
    """Asosiy admin (ADMIN_ID) yoki admins jadvalidagi user_id."""
    if user_id == ADMIN_ID:
        return True
    conn = sqlite3.connect(str(_db_path()))
    cursor = conn.cursor()
    cursor.execute("SELECT 1 FROM admins WHERE user_id = ?", (user_id,))
    result = cursor.fetchone()
    conn.close()
    return result is not None


def log_event(event_type: str, user_id: int, detail: str = ""):
    """Statistika uchun hodisa yozish."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_db_path()))
    conn.execute(
        "INSERT INTO events (type, user_id, detail, created_at) VALUES (?, ?, ?, ?)",
        (event_type, user_id, detail, datetime.utcnow().isoformat() + "Z"),
    )
    conn.commit()
    conn.close()


# Bot va Dispatcher obyektlari
bot = Bot(token=API_TOKEN)
dp = Dispatcher()


# --- HANDLERLAR ---

@dp.message(Command("start"))
async def cmd_start(message: Message):
    if not is_staff(message.from_user.id):
        await message.answer(_get_guest_start_text(), reply_markup=get_guest_keyboard())
        return
    # /start va Bosh sahifa uchun rate limit yo'q — kirish har doim ochiq
    log_activity(message.from_user.id, "cmd_start", "")
    await message.answer(_get_start_status_text(), reply_markup=get_main_keyboard())


@dp.message(F.text == _BTN_BOSH)
async def cmd_bosh_sahifa(message: Message):
    """Klaviaturadagi «Bosh sahifa» tugmasi — xuddi /start kabi. Rate limit yo'q."""
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    log_activity(message.from_user.id, "cmd_bosh_sahifa", "")
    await message.answer(_get_start_status_text(), reply_markup=get_main_keyboard())


@dp.message(F.text.in_({
    _BTN_APK, _BTN_TRAP, _BTN_URL, _BTN_REPORTS, _BTN_STATS, _BTN_STATUS,
    _BTN_ADD_STAFF, _BTN_REMOVE_STAFF, _BTN_ADD_ADMIN, _BTN_REMOVE_ADMIN,
    _BTN_USER_INFO,
}))
async def handle_menu_button(message: Message):
    """Klaviaturadagi tugmalar — mos command handler mantiqini ishga tushiradi."""
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    t = message.text
    if t == _BTN_APK:
        await cmd_scan_apk(message)
    elif t == _BTN_TRAP:
        await cmd_create_trap(message)
    elif t == _BTN_URL:
        await cmd_scan_url(message)
    elif t == _BTN_REPORTS:
        await cmd_reports(message)
    elif t == _BTN_STATS:
        await cmd_stats(message)
    elif t == _BTN_STATUS:
        await cmd_status(message)
    elif t == _BTN_ADD_STAFF:
        await cmd_add_staff(message)
    elif t == _BTN_REMOVE_STAFF:
        await cmd_remove_staff(message)
    elif t == _BTN_ADD_ADMIN:
        await cmd_add_admin(message)
    elif t == _BTN_REMOVE_ADMIN:
        await cmd_remove_admin(message)
    elif t == _BTN_USER_INFO:
        await cmd_user_info(message)


@dp.message(Command("reports"))
async def cmd_reports(message: Message):
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    log_activity(message.from_user.id, "cmd_reports", "")
    if not WEBAPP_BASE_URL:
        await message.answer("❌ WebApp sozlanmagan (WEBAPP_BASE_URL .env da belgilang).")
        return
    await message.answer(
        "📋 Hisobotlar ro'yxati — barcha APK, URL va tuzoq hisobotlari filtrlash bilan.",
        reply_markup=InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(text="📋 Hisobotlar (WebApp)", web_app={"url": f"{WEBAPP_BASE_URL}/webapp"})]
        ]),
    )


def _get_command_arg(text: str, index: int = 1) -> str | None:
    """Matndan buyruq argumentini olish (tugma matni yoki /cmd 123)."""
    parts = (text or "").strip().split()
    if len(parts) <= index:
        return None
    return parts[index].strip()


@dp.message(Command("add_staff"))
async def cmd_add_staff(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⚠️ Bu buyruq faqat Administrator uchun!")
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return

    arg = _get_command_arg(message.text)
    if not arg or not arg.lstrip("-").isdigit():
        await message.answer(
            "👤 <b>Xodim qo'shish:</b> quyidagi ko'rinishda yuboring:\n"
            "<code>/add_staff 987654321</code>\n\n"
            "Telegram ID ni @userinfobot dan olishingiz mumkin.",
            parse_mode="HTML",
        )
        return
    try:
        new_id = int(arg)
        conn = sqlite3.connect(str(_db_path()))
        cursor = conn.cursor()
        cursor.execute(
            "INSERT OR IGNORE INTO staff (user_id, added_by) VALUES (?, ?)",
            (new_id, message.from_user.id),
        )
        conn.commit()
        conn.close()
        log_activity(message.from_user.id, "add_staff", f"new_id={new_id}")
        await message.answer(f"✅ Yangi xodim (ID: {new_id}) muvaffaqiyatli qo'shildi!")
    except (IndexError, ValueError):
        await message.answer(
            "❌ ID raqam bo'lishi kerak. Masalan: <code>/add_staff 987654321</code>",
            parse_mode="HTML",
        )


@dp.message(Command("remove_staff"))
async def cmd_remove_staff(message: Message):
    if not is_admin(message.from_user.id):
        await message.answer("⚠️ Bu buyruq faqat Administrator uchun!")
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    arg = _get_command_arg(message.text)
    if not arg or not arg.lstrip("-").isdigit():
        await message.answer(
            "🗑 <b>Xodim o'chirish:</b> quyidagi ko'rinishda yuboring:\n"
            "<code>/remove_staff 987654321</code>\n\n"
            "O'chirilishi kerak bo'lgan foydalanuvchi ID sini kiriting.",
            parse_mode="HTML",
        )
        return
    try:
        remove_id = int(arg)
        if remove_id == ADMIN_ID:
            await message.answer("❌ Asosiy adminni (ADMIN_ID) o'chirish mumkin emas.")
            return
        if remove_id == message.from_user.id:
            await message.answer("❌ O'zingizni o'chira olmaysiz.")
            return
        conn = sqlite3.connect(str(_db_path()))
        cursor = conn.cursor()
        cursor.execute("DELETE FROM staff WHERE user_id = ?", (remove_id,))
        conn.commit()
        deleted = cursor.rowcount
        conn.close()
        if deleted:
            log_activity(message.from_user.id, "remove_staff", f"removed_id={remove_id}")
            await message.answer(f"✅ Xodim (ID: {remove_id}) o'chirildi.")
        else:
            await message.answer(f"❌ ID {remove_id} ro'yxatda topilmadi.")
    except (IndexError, ValueError):
        await message.answer(
            "❌ ID raqam bo'lishi kerak. Masalan: <code>/remove_staff 987654321</code>",
            parse_mode="HTML",
        )


@dp.message(Command("add_admin"))
async def cmd_add_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("⚠️ Bu buyruq faqat asosiy Administrator (ADMIN_ID) uchun!")
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    arg = _get_command_arg(message.text)
    if not arg or not arg.lstrip("-").isdigit():
        await message.answer(
            "👑 <b>Admin qo'shish:</b> quyidagi ko'rinishda yuboring:\n"
            "<code>/add_admin 987654321</code>",
            parse_mode="HTML",
        )
        return
    try:
        new_id = int(arg)
        conn = sqlite3.connect(str(_db_path()))
        cursor = conn.cursor()
        cursor.execute("INSERT OR IGNORE INTO admins (user_id) VALUES (?)", (new_id,))
        admin_added = cursor.rowcount
        cursor.execute("SELECT 1 FROM staff WHERE user_id = ?", (new_id,))
        if cursor.fetchone() is None:
            cursor.execute(
                "INSERT OR IGNORE INTO staff (user_id, added_by) VALUES (?, ?)",
                (new_id, ADMIN_ID),
            )
        conn.commit()
        conn.close()
        log_activity(message.from_user.id, "add_admin", f"new_admin_id={new_id}")
        if admin_added:
            await message.answer(f"✅ Yangi admin (ID: {new_id}) qo'shildi. Endi u xodim qo'shish/o'chirish qilishi mumkin.")
        else:
            await message.answer(f"✅ ID {new_id} allaqachon admin.")
    except (IndexError, ValueError):
        await message.answer(
            "❌ ID raqam bo'lishi kerak. Masalan: <code>/add_admin 987654321</code>",
            parse_mode="HTML",
        )


@dp.message(Command("remove_admin"))
async def cmd_remove_admin(message: Message):
    if message.from_user.id != ADMIN_ID:
        await message.answer("⚠️ Bu buyruq faqat asosiy Administrator (ADMIN_ID) uchun!")
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    arg = _get_command_arg(message.text)
    if not arg or not arg.lstrip("-").isdigit():
        await message.answer(
            "👑 <b>Admin olib tashlash:</b> quyidagi ko'rinishda yuboring:\n"
            "<code>/remove_admin 987654321</code>",
            parse_mode="HTML",
        )
        return
    try:
        remove_id = int(arg)
        if remove_id == ADMIN_ID:
            await message.answer("❌ Asosiy adminni adminlikdan olib bo'lmaydi.")
            return
        conn = sqlite3.connect(str(_db_path()))
        cursor = conn.cursor()
        cursor.execute("DELETE FROM admins WHERE user_id = ?", (remove_id,))
        conn.commit()
        deleted = cursor.rowcount
        conn.close()
        log_activity(message.from_user.id, "remove_admin", f"removed_admin_id={remove_id}")
        if deleted:
            await message.answer(f"✅ Admin (ID: {remove_id}) adminlikdan olib tashlandi. U staff da qoladi (oddiy xodim).")
        else:
            await message.answer(f"❌ ID {remove_id} adminlar ro'yxatida topilmadi.")
    except (IndexError, ValueError):
        await message.answer(
            "❌ ID raqam bo'lishi kerak. Masalan: <code>/remove_admin 987654321</code>",
            parse_mode="HTML",
        )


@dp.message(Command("status"))
async def cmd_status(message: Message):
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    lines = []
    lines.append("Bot ishlayapti.")
    lines.append("⏱ " + _format_uptime_since_start() + ".")
    lines.append(f"DATA_DIR: {DATA_DIR}")
    if _log_path().exists():
        try:
            with open(_log_path(), "r", encoding="utf-8") as f:
                tail = f.readlines()
            lines.append("Oxirgi activity: " + (tail[-1].strip() if tail else "—"))
        except Exception:
            lines.append("Oxirgi activity: (o'qish xato)")
    else:
        lines.append("Oxirgi activity: (log hali yo'q)")
    log_activity(message.from_user.id, "cmd_status", "")
    await message.answer("\n".join(lines))


@dp.message(Command("stats"))
async def cmd_stats(message: Message):
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    conn = sqlite3.connect(str(_db_path()))
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT type, count(*) FROM events WHERE created_at >= datetime('now', '-30 days') GROUP BY type"
        )
        rows = cursor.fetchall()
    except sqlite3.OperationalError:
        rows = []
    conn.close()
    if not rows:
        log_activity(message.from_user.id, "cmd_stats", "empty")
        await message.answer("📊 Statistika (30 kun): hodisa yo'q.")
        return
    log_activity(message.from_user.id, "cmd_stats", "")
    lines = ["📊 Statistika (oxirgi 30 kun):"]
    for t, c in rows:
        lines.append(f"  • {t}: {c}")
    await message.answer("\n".join(lines))


async def _get_user_info(target_id: int) -> str:
    """ID orqali foydalanuvchi haqida yig'ilgan ma'lumotlar (Telegram + DB)."""
    lines = [f"🆔 Foydalanuvchi ID: {target_id}", ""]
    try:
        chat = await bot.get_chat(target_id)
        lines.append("📱 Telegram (bot bilan aloqa qilgan bo'lsa):")
        lines.append(f"  Ism: {chat.first_name or ''} {chat.last_name or ''}".strip())
        if getattr(chat, "username", None):
            lines.append(f"  Username: @{chat.username}")
        lines.append("")
    except Exception as e:
        lines.append("📱 Telegram: (ma'lumot yo'q — foydalanuvchi botga yozmagan yoki bloklagan)")
        lines.append("")
    conn = sqlite3.connect(str(_db_path()))
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT 1 FROM staff WHERE user_id = ?", (target_id,))
        staff = cursor.fetchone() is not None
        cursor.execute("SELECT 1 FROM admins WHERE user_id = ?", (target_id,))
        admin = cursor.fetchone() is not None
        if target_id == ADMIN_ID:
            admin = True
        staff_label = "Ha" if staff else "Yo'q"
        admin_label = "Ha" if admin else "Yo'q"
        lines.append("🔐 Tizimdagi roli:")
        lines.append(f"  Xodim (staff): {staff_label}")
        lines.append(f"  Admin: {admin_label}")
        lines.append("")
        cursor.execute("SELECT COUNT(*) FROM traps WHERE owner_id = ?", (target_id,))
        trap_count = cursor.fetchone()[0]
        lines.append(f"🎣 Yaratgan tuzoqlar: {trap_count} ta")
        cursor.execute(
            "SELECT type, detail, created_at FROM events WHERE user_id = ? ORDER BY created_at DESC LIMIT 15",
            (target_id,),
        )
        events = cursor.fetchall()
        if events:
            lines.append("")
            lines.append("📋 Oxirgi harakatlar (events):")
            for etype, detail, created in events:
                short = (detail[:40] + "…") if detail and len(detail) > 40 else (detail or "")
                lines.append(f"  • {etype}: {short} ({created[:10] if created else ''})")
    finally:
        conn.close()
    return "\n".join(lines)


@dp.message(Command("user_info"))
async def cmd_user_info(message: Message):
    """ID orqali foydalanuvchi haqida ma'lumot (Telegram + staff/traps/events)."""
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    parts = (message.text or "").strip().split()
    if len(parts) < 2:
        await message.answer(
            "🆔 Foydalanuvchi ID orqali ma'lumot olish.\n\n"
            "Buyruq: /user_info [Telegram_ID]\n"
            "Misol: /user_info 123456789\n\n"
            "Ko'rsatiladi: Telegram ism/username (agar botga yozgan bo'lsa), "
            "xodim/admin roli, yaratgan tuzoqlar soni, oxirgi harakatlar."
        )
        return
    try:
        target_id = int(parts[1])
    except ValueError:
        await message.answer("❌ ID faqat raqam bo'lishi kerak (masalan 123456789).")
        return
    log_activity(message.from_user.id, "user_info", str(target_id))
    wait = await message.answer("⏳ Ma'lumot yig'ilmoqda…")
    text = await _get_user_info(target_id)
    await wait.edit_text(text)


# --- Tuzoq havola (Phase 3) ---
@dp.message(Command("create_trap"))
async def cmd_create_trap(message: Message):
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    if not TRAP_BASE_URL:
        await message.answer(
            "❌ Tuzoq havola sozlanmagan. TRAP_BASE_URL .env da belgilang.\n"
            "Keyin tuzoq serverni ishga tushiring (masalan: uvicorn trap_server.app:app --port 8080)."
        )
        return
    trap_id = uuid.uuid4().hex[:12]
    conn = sqlite3.connect(str(_db_path()))
    slug = _generate_trap_slug(conn)
    conn.execute(
        "INSERT INTO traps (trap_id, owner_id, slug, created_at) VALUES (?, ?, ?, ?)",
        (trap_id, message.from_user.id, slug, datetime.utcnow().isoformat() + "Z"),
    )
    conn.commit()
    conn.close()
    log_activity(message.from_user.id, "create_trap", trap_id)
    base = TRAP_BASE_URL.strip()
    if base and not base.startswith(("http://", "https://")):
        base = "https://" + base
    long_url = f"{base.rstrip('/')}/{TRAP_PATH}/{slug}"
    # Qisqa link: Telegram «Перейти по ссылке?» oynasida cybershield/railway o'rniga is.gd ko'rinadi
    short_url = await asyncio.to_thread(_shorten_trap_url, long_url)
    text1 = (
        "🎣 Tuzoq havola yaratildi. Firibgarga quyidagi havolani yuboring "
        "(«Tanishuvga kirish» — bosilganda tuzoq ochiladi). Keyingi xabarda havola.\n\n"
        "Firibgar bosganda IP, Geo va User-Agent sizga yuboriladi.\n\n"
        "🔗 <b>Havola vaqtincha emas:</b> firibgar boshqa odamga yuborsa ham — har kim bosganda alohida ma'lumot yig'iladi va sizga xabar keladi.\n\n"
        "💡 <b>Havolani tekshiring:</b> havolani bosing. Agar «Tanishuvga kirish» sahifasi ochilsa va sizga «Yangi firibgar tuzoqqa tushdi!» xabari kelsa — tuzoq ishlayapti."
    )
    await message.answer(text1, parse_mode="HTML", disable_web_page_preview=True)
    await message.answer(
        f"🔗 <b>Havola:</b>\n{long_url}",
        parse_mode="HTML",
    )
    await message.answer(
        "Bosish uchun:",
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="Tanishuvga kirish", url=long_url)]]
        ),
    )


# --- URL skanner (Phase 4) ---
URL_REGEX = re.compile(r"https?://[^\s]+")


@dp.message(Command("scan_url"))
async def cmd_scan_url(message: Message):
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    await message.answer(
        "🔗 Fishing tekshiruvi: tekshirish uchun havolani yuboring (https://...)\n"
        "Qisqa: /scan_url ni bosing, keyin bitta havolani matn sifatida yuboring."
    )


@dp.message(F.text)
async def handle_scan_url_text(message: Message):
    if not is_staff(message.from_user.id):
        # Oddiy foydalanuvchi — shubali havola bildirish xizmati
        text = (message.text or "").strip()
        if text == "📩 Shubali havola bildirish":
            await message.answer("Shubali havolani shu yerga yuboring (masalan https://...) — administratorlar ko'rib chiqadi.")
            return
        m = URL_REGEX.search(text)
        if m:
            url = m.group(0).rstrip(".,;:)")
            if len(url) <= 500:
                log_activity(message.from_user.id, "guest_report_url", url[:80])
                await message.answer("✅ Qabul qilindi. Bildirganingiz uchun rahmat!")
                if ADMIN_ID:
                    try:
                        await bot.send_message(
                            ADMIN_ID,
                            f"📩 Oddiy foydalanuvchi shubali havola yubordi:\n"
                            f"User ID: {message.from_user.id}\n"
                            f"Havola: {url[:300]}",
                            disable_web_page_preview=True,
                        )
                    except Exception as e:
                        logger.warning("Admin ga guest report yuborilmadi: %s", e)
            else:
                await message.answer("Havola juda uzun.")
        return
    text = (message.text or "").strip()
    m = URL_REGEX.search(text)
    if not m:
        return
    url = m.group(0).rstrip(".,;:)")
    if len(url) > 500:
        await message.answer("❌ Havola juda uzun.")
        return

    # Staff: havola APK bo'lsa (URL .apk yoki server Content-Type/Disposition) — 100 MB gacha tahlil
    def _is_apk_url_by_path(u: str) -> bool:
        u = u.lower().split("?")[0].rstrip("/")
        return u.endswith(".apk")

    def _url_serves_apk(u: str) -> bool:
        """HEAD so'rovi orqali havola APK fayl berayotganini tekshirish."""
        try:
            import requests
            r = requests.head(u, allow_redirects=True, timeout=10)
            if r.status_code != 200:
                return False
            ct = (r.headers.get("Content-Type") or "").lower()
            cd = (r.headers.get("Content-Disposition") or "").lower()
            if "vnd.android.package-archive" in ct or "application/octet-stream" in ct:
                return True
            if "attachment" in cd and ".apk" in cd:
                return True
            return False
        except Exception:
            return False

    is_apk_link = _is_apk_url_by_path(url)
    if not is_apk_link and is_staff(message.from_user.id):
        is_apk_link = await asyncio.to_thread(_url_serves_apk, url)
    if is_staff(message.from_user.id) and is_apk_link:
        if not check_rate_limit(message.from_user.id, "apk"):
            await message.answer("⚠️ APK yuklash limiti. Iltimos 5 daqiqadan keyin urinib ko'ring.")
            return
        wait = await message.answer("⏳ APK yuklanmoqda va tahlil qilinmoqda…")
        tmp_path = None
        try:
            import requests
            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            tmp_path = UPLOAD_DIR / f"apk_url_{uuid.uuid4().hex[:12]}.apk"
            max_bytes = MAX_APK_URL_SIZE_MB * 1024 * 1024

            def download_apk():
                r = requests.get(url, stream=True, timeout=60)
                r.raise_for_status()
                cl = r.headers.get("Content-Length")
                if cl and int(cl) > max_bytes:
                    raise ValueError(f"Fayl {int(cl) // (1024*1024)} MB — maksimum {MAX_APK_URL_SIZE_MB} MB.")
                size = 0
                with open(tmp_path, "wb") as f:
                    for chunk in r.iter_content(chunk_size=65536):
                        if chunk:
                            size += len(chunk)
                            if size > max_bytes:
                                raise ValueError(f"Fayl {MAX_APK_URL_SIZE_MB} MB dan katta.")
                            f.write(chunk)
                return size

            size = await asyncio.to_thread(download_apk)
            from services.apk_analyzer import analyze_apk, format_report
            report = analyze_apk(tmp_path)
            text_out = format_report(report)
            log_activity(message.from_user.id, "scan_apk", f"url:{url[:60]}")
            log_event("scan_apk", message.from_user.id, f"url:{url[:60]}")
            reply_markup = None
            if WEBAPP_BASE_URL and report.success:
                from services.report_store import save_report
                report_data = {
                    "package": report.package,
                    "dangerous_permissions": report.dangerous_permissions,
                    "bot_tokens": report.bot_tokens,
                    "chat_ids": report.chat_ids,
                    "urls": report.urls,
                }
                report_id = save_report(DATA_DIR, "apk", report_data)
                web_url = f"{WEBAPP_BASE_URL}/webapp?report={report_id}"
                reply_markup = InlineKeyboardMarkup(inline_keyboard=[
                    [InlineKeyboardButton(text="Grafik hisobot (WebApp)", web_app={"url": web_url})]
                ])
            await wait.edit_text(text_out, reply_markup=reply_markup)
        except Exception as e:
            logger.exception("APK (havola) tahlil xato")
            await wait.edit_text(f"❌ Tahlil xato: {e!s}")
            log_activity(message.from_user.id, "scan_apk_error", str(e))
        finally:
            if tmp_path and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except Exception:
                    pass
        return

    wait = await message.answer("⏳ URL tahlil qilinmoqda…")
    try:
        from services.url_scanner import scan_url, format_url_report
        report = scan_url(url)
        text_out = format_url_report(report)
        log_activity(message.from_user.id, "scan_url", url[:80])
        log_event("scan_url", message.from_user.id, url[:80])
        reply_markup_url = None
        if report.success and WEBAPP_BASE_URL:
            from services.report_store import save_report
            report_data = {
                "url": report.url,
                "domain": report.domain,
                "whois_created": report.whois_created,
                "whois_registrar": report.whois_registrar,
                "whois_country": report.whois_country,
                "http_status": report.http_status,
                "title": report.title,
                "similarity_ai": getattr(report, "similarity_ai", "") or "",
            }
            report_id = save_report(DATA_DIR, "url", report_data)
            url_webapp = f"{WEBAPP_BASE_URL}/webapp?report={report_id}"
            reply_markup_url = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Grafik hisobot (WebApp)", web_app={"url": url_webapp})]
            ])
        await wait.edit_text(text_out, reply_markup=reply_markup_url)
    except Exception as e:
        logger.exception("URL tahlil xato")
        err_msg = str(e).strip() or "Noma'lum xato"
        if "timeout" in err_msg.lower() or "timed out" in err_msg.lower():
            user_msg = "❌ Tahlil vaqti tugadi yoki tarmoq xatosi. Havolani tekshiring va qayta urinib ko'ring."
        elif "connection" in err_msg.lower() or "network" in err_msg.lower():
            user_msg = "❌ Tarmoq xatosi — havolaga ulanib bo'lmadi. Domen mavjudligini tekshiring."
        else:
            user_msg = f"❌ Tahlil xato: {err_msg[:200]}"
        await wait.edit_text(user_msg)
        log_activity(message.from_user.id, "scan_url_error", err_msg[:80])


# --- APK tahlil (Phase 2) ---
# Telegram document: 20 MB limit (Telegram API). Havola orqali: 100 MB gacha.
MAX_APK_SIZE_MB = int(os.getenv("MAX_APK_SIZE_MB", "20"))
MAX_APK_URL_SIZE_MB = int(os.getenv("MAX_APK_URL_SIZE_MB", "100"))


@dp.message(Command("scan_apk"))
async def cmd_scan_apk(message: Message):
    await bot.send_chat_action(message.chat.id, "typing")
    if not is_staff(message.from_user.id):
        await message.answer("❌ Kirish taqiqlangan! Siz maxsus xodim emassiz.", reply_markup=get_guest_keyboard())
        return
    if not check_rate_limit(message.from_user.id, "cmd"):
        await message.answer("⚠️ Juda ko'p so'rov. Iltimos biroz kuting.")
        return
    log_activity(message.from_user.id, "cmd_scan_apk", "requested")
    await message.answer(
        "🔍 APK tahlil:\n"
        "• Document: max %d MB (Telegram limiti). .apk ni «Fayl» qilib yuboring.\n"
        "• Havola: max %d MB. To'g'ridan-to'g'ri .apk yuklab olinadigan havolani yuboring.\n\n"
        "Tahlil: xavfli ruxsatnomalar, Bot Token, Chat ID, C2 URL lar." % (MAX_APK_SIZE_MB, MAX_APK_URL_SIZE_MB)
    )


@dp.message(F.document)
async def handle_apk_document(message: Message):
    if not is_staff(message.from_user.id):
        return
    doc = message.document
    if not doc.file_name or not doc.file_name.lower().endswith(".apk"):
        await message.answer(
            "📎 APK tahlil uchun faqat .apk faylni «Fayl» (document) sifatida yuboring. "
            "Avval /scan_apk ni bosing, keyin .apk ni tanlang."
        )
        return
    if not check_rate_limit(message.from_user.id, "apk"):
        await message.answer("⚠️ APK yuklash limiti. Iltimos 5 daqiqadan keyin urinib ko'ring.")
        return
    if doc.file_size and doc.file_size > MAX_APK_SIZE_MB * 1024 * 1024:
        await message.answer(f"❌ Fayl juda katta. Maksimum: {MAX_APK_SIZE_MB} MB.")
        return

    wait = await message.answer("⏳ Tahlil qilinmoqda…")
    tmp_path = None
    try:
        import uuid
        from pathlib import Path
        from services.apk_analyzer import analyze_apk, format_report

        file = await bot.get_file(doc.file_id)
        suffix = Path(doc.file_name or "file.apk").suffix or ".apk"
        UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = UPLOAD_DIR / f"apk_{uuid.uuid4().hex[:12]}{suffix}"
        await bot.download_file(file.file_path, str(tmp_path))

        report = analyze_apk(tmp_path)
        text = format_report(report)
        log_activity(message.from_user.id, "scan_apk", doc.file_name or "apk")
        log_event("scan_apk", message.from_user.id, doc.file_name or "apk")

        reply_markup = None
        if WEBAPP_BASE_URL and report.success:
            from services.report_store import save_report
            report_data = {
                "package": report.package,
                "dangerous_permissions": report.dangerous_permissions,
                "bot_tokens": report.bot_tokens,
                "chat_ids": report.chat_ids,
                "urls": report.urls,
            }
            report_id = save_report(DATA_DIR, "apk", report_data)
            url = f"{WEBAPP_BASE_URL}/webapp?report={report_id}"
            reply_markup = InlineKeyboardMarkup(inline_keyboard=[
                [InlineKeyboardButton(text="Grafik hisobot (WebApp)", web_app={"url": url})]
            ])
        await wait.edit_text(text, reply_markup=reply_markup)
    except Exception as e:
        logger.exception("APK tahlil xato")
        await wait.edit_text(f"❌ Tahlil xato: {e!s}")
        log_activity(message.from_user.id, "scan_apk_error", str(e))
    finally:
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except Exception:
                pass


def _schedule_backup():
    """Kunlik backup (har kuni 03:00 UTC)."""
    from apscheduler.schedulers.asyncio import AsyncIOScheduler
    from services.backup import send_daily_backup

    scheduler = AsyncIOScheduler()

    async def job():
        try:
            await send_daily_backup(bot, ADMIN_ID, DATA_DIR)
        except Exception as e:
            logger.exception("Backup xato: %s", e)
            try:
                await bot.send_message(
                    ADMIN_ID,
                    f"⚠️ Kunlik backup xato: {e!s}\n\nLogda batafsil ko'ring.",
                )
            except Exception as notify_err:
                logger.exception("Backup xato bildirishnomasi yuborilmadi: %s", notify_err)

    scheduler.add_job(
        job,
        trigger="cron",
        hour=int(os.getenv("BACKUP_HOUR", "3")),
        minute=int(os.getenv("BACKUP_MINUTE", "0")),
    )
    scheduler.start()
    logger.info("Kunlik backup rejalashtirildi (03:00 UTC)")


# Chap tomondagi menyu (tezkor tugmalar) — /start va asosiy buyruqlar
# Global menyu — barcha foydalanuvchilar uchun bir xil; faqat xavfsiz buyruq (taqiqlanganlar uchun maxsus menyu yo'q)
MENU_COMMANDS = [BotCommand(command="start", description="Bosh sahifa")]


async def main():
    if not API_TOKEN or not ADMIN_ID:
        logger.error("API_TOKEN va ADMIN_ID .env da to'ldirilishi shart.")
        return
    init_db()
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    _schedule_backup()
    try:
        await bot.set_my_commands(MENU_COMMANDS)
    except Exception as e:
        logger.warning("Menyu buyruqlari o'rnatilmadi: %s", e)
    logger.info("Bot ishga tushdi...")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
