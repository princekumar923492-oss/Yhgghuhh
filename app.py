import os
import json
import aiohttp
import asyncio
import time
import logging
import traceback
import base64
import re
import shutil
import gzip
import zlib
from datetime import datetime, timedelta, timezone
from html import escape
from collections import defaultdict

# Telegram Bot Library Imports
from telegram import Update, InputFile, ReplyKeyboardMarkup, ReplyKeyboardRemove
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    filters,
    CallbackContext,
    ContextTypes,
)
from telegram.constants import ParseMode
from telegram.error import TelegramError, Forbidden, BadRequest

from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad

# ============================================================
# --- CONFIGURATION (Hardcoded — No .env needed) ---
# ============================================================
TOKEN = "9006838872:AAEatwytQIVh7_ay-mYxxEIe6yLGSaKtNBM"  # <-- Apna bot token yahan daalo
ADMIN_ID = 6627454933                                       # <-- Apna admin ID yahan daalo (0 = disabled)
ADMIN_CONTACT_LINK = 'https://t.me/Prince_ff_stores'

MAX_FILE_SIZE = 5 * 1024 * 1024          # 5 MB
MAX_CONCURRENT_REQUESTS = 10
AUTO_PROCESS_CHECK_INTERVAL = 60          # seconds

# ============================================================
# --- NEW SOURCE CONFIG (Capture-based MajorLogin) ---
# ============================================================
RELEASE_VERSION = "OB56"
GAME_VERSION = "1.135.2"
CLIENT_VERSION_CODE = "2019121489"
CLIENT_SECRET = "2ee44819e9b4598845141067b281621874d0d5d7af9d8f7e00c1e54715b7d1e3"
APP_ID = "100067"

AES_KEY = b"4>!?DMF*4U+:T$.4"
AES_IV = b"tru1*eN!tIC.b}j~"

AGENT = "UnityPlayer/2022.3.47f1 (UnityWebRequest/1.0, libcurl/8.5.0-DEV)"
UNITY_VERSION = "2022.3.47f1"

GRANT_SERVERS = (
    "https://ffmconnect.live.gop.garenanow.com/oauth/guest/token/grant",
    "https://ffmconnect.ppmainecoonghj.com/oauth/guest/token/grant",
)

MAJOR_LOGIN_HOST = "https://loginbp.ppmainecoonghj.com"
MAJOR_LOGIN_PATH = "/MajorLogin"

JWT_RE = re.compile(rb"eyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+")

PLATFORM_MAP = {
    3: "Facebook",
    4: "Guest",
    5: "VK",
    6: "Huawei",
    8: "Google",
    11: "X (Twitter)",
    13: "AppleId",
}


# ============================================================
# --- Crypto (new key/iv) ---
# ============================================================
def enc(raw: bytes) -> bytes:
    return AES.new(AES_KEY, AES.MODE_CBC, AES_IV).encrypt(pad(raw, 16))


def dec(data: bytes):
    if len(data) < 16 or len(data) % 16:
        return None
    try:
        return unpad(AES.new(AES_KEY, AES.MODE_CBC, AES_IV).decrypt(data), 16)
    except Exception:
        return None


# ============================================================
# --- Protobuf-ish helpers ---
# ============================================================
def write_varint(n: int) -> bytes:
    out = bytearray()
    while True:
        part = n & 0x7F
        n >>= 7
        if n:
            part |= 0x80
        out.append(part)
        if not n:
            break
    return bytes(out)


def read_varint(data: bytes, cur: int):
    res, shift = 0, 0
    while cur < len(data):
        b = data[cur]
        cur += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, cur
        shift += 7
        if shift > 64:
            return None, cur
    return None, cur


def read_fields(data: bytes):
    items = {}
    cur, size = 0, len(data)
    while cur < size:
        tag, cur = read_varint(data, cur)
        if tag is None:
            break
        wt, fid = tag & 0x07, tag >> 3
        if fid == 0 or fid > 250:
            break
        if wt == 0:
            v, cur = read_varint(data, cur)
            if v is None:
                break
            items[fid] = v
        elif wt == 2:
            ln, cur = read_varint(data, cur)
            if ln is None or cur + ln > size:
                break
            items[fid] = data[cur:cur + ln]
            cur += ln
        elif wt == 1:
            cur += 8
        elif wt == 5:
            cur += 4
        else:
            break
    return items


def build_proto(fields: dict) -> bytes:
    out = bytearray()
    for fid in sorted(fields):
        val = fields[fid]
        if isinstance(val, bool):
            val = int(val)
        if isinstance(val, int):
            out += write_varint((fid << 3) | 0) + write_varint(val)
        elif isinstance(val, str):
            b = val.encode("utf-8")
            out += write_varint((fid << 3) | 2) + write_varint(len(b)) + b
        elif isinstance(val, (bytes, bytearray)):
            b = bytes(val)
            out += write_varint((fid << 3) | 2) + write_varint(len(b)) + b
    return bytes(out)


# ============================================================
# --- CAPTURED BASE FIELDS ---
# ============================================================
CAPTURED_BASE_FIELDS = {
    4: "free fire",
    5: 4,
    7: GAME_VERSION,
    8: "Android OS 11 / API-30 (RP1A.200720.012/P7UH_JDC)",
    9: "Handheld",
    10: "Vi India",
    11: "CarrierDataNetwork",
    12: 1080,
    13: 2400,
    14: "409",
    15: "ARM64 FP ASIMD AES VMH | 3052 | 10",
    16: 4086,
    17: "Adreno (TM) 730",
    18: "OpenGL ES 3.2 v1.r42p1",
    19: "Google|34b05560-0abf-4641-bbfa-9f7f494c95ff",
    20: "182.69.243.141",
    21: "hi",
    23: "4",
    24: "Handheld",
    25: "Poco M2102J20SG",
    30: 1,
    41: "Vi India",
    42: "CarrierDataNetwork",
    57: "1ac4b80ecf0478a44203bf8fac6120f5",
    60: 84552,
    61: 72757,
    62: 4425,
    63: 2992,
    64: 72757,
    65: 84552,
    66: 72757,
    67: 84552,
    73: 2,
    74: "/data/app/~~p7Uh_JDc-8hCjRgLvsaRqg==/com.garena.game.ffi-com74619==/lib/arm64",
    76: 2,
    77: "8f5243298552d35a99f44ee9a6bb3b6f|/data/app/~~p7Uh_JDc-8hCjRgLvsaRqg==/com.garena.game.ffi-com98409==/base.apk",
    78: 2,
    79: 2,
    81: "64",
    83: CLIENT_VERSION_CODE,
    85: 3,
    86: "OpenGLES3",
    87: 8191,
    88: 4,
    92: 8780,
    93: "android",
    94: "dTGvSqQioY7Spebge98lrZ5DcfRsOpJRMeN6AEY6epbS6YzRZ9mJbHYR",
    95: 111207,
    96: '{"cur_rate":[60,45,90],"support_etc2":true}',
    97: 1,
    99: "4",
    100: "4",
    104: 12780,
    105: 1,
    106: "https://dl-tata.freefireind.in/live/ABHotUpdates/|https://core-tata.freefireind.in/live/ABHotUpdates/|ac2c27398b1d5d95a4b6b6e04fa94066",
    107: "1.1686d744a88f55b9",
}


def build_major_login_proto(open_id: str, access_token: str, region: str) -> bytes:
    fields = dict(CAPTURED_BASE_FIELDS)
    fields[3] = time.strftime("%Y-%m-%d %H:%M:%S")
    fields[22] = open_id
    fields[26] = region.upper()
    fields[29] = access_token
    return build_proto(fields)


# ============================================================
# --- HTTP helpers ---
# ============================================================
def major_login_headers(ga_sv=None) -> dict:
    return {
        "User-Agent": AGENT,
        "Accept": "*/*",
        "Accept-Encoding": "deflate, gzip",
        "Authorization": "Bearer",
        "X-GA": "v1 1",
        "X-GA-SV": ga_sv or str(int(time.time())),
        "ReleaseVersion": RELEASE_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
        "X-Unity-Version": UNITY_VERSION,
    }


def extract_jwt(resp_bytes: bytes):
    m = JWT_RE.search(resp_bytes)
    if m:
        return m.group(0).decode()
    plain = dec(resp_bytes)
    if plain:
        m = JWT_RE.search(plain)
        if m:
            return m.group(0).decode()
        fields = read_fields(plain)
        for fid in (8, 2, 1):
            v = fields.get(fid)
            if isinstance(v, (bytes, bytearray)) and v.startswith(b"eyJ"):
                return bytes(v).decode("utf-8", "ignore")
    fields = read_fields(resp_bytes)
    for fid in (8, 2, 1):
        v = fields.get(fid)
        if isinstance(v, (bytes, bytearray)) and v.startswith(b"eyJ"):
            return bytes(v).decode("utf-8", "ignore")
    return None


def decode_jwt_claims(token: str) -> dict:
    try:
        p = token.split(".")[1]
        p += "=" * (-len(p) % 4)
        return json.loads(base64.urlsafe_b64decode(p))
    except Exception:
        return {}


def decrypt_error_response(resp_bytes: bytes) -> dict:
    out = {
        "decrypted": False,
        "fields": {},
        "raw_hex": resp_bytes.hex(),
        "raw_len": len(resp_bytes),
        "raw_text": resp_bytes.decode("utf-8", "ignore"),
        "raw_fields": {},
    }
    raw_fields = read_fields(resp_bytes)
    if raw_fields:
        out["raw_fields"] = {
            fid: (bytes(v).decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else v)
            for fid, v in raw_fields.items()
        }
    for offset in (0, 1, 8, 16, 32, 48, 64):
        if offset >= len(resp_bytes):
            continue
        chunk = resp_bytes[offset:]
        if len(chunk) < 16 or len(chunk) % 16 != 0:
            continue
        try:
            engine = AES.new(AES_KEY, AES.MODE_CBC, AES_IV)
            raw_dec = engine.decrypt(chunk)
        except Exception:
            continue
        try:
            unpadded = unpad(raw_dec, 16)
            fields = read_fields(unpadded)
            if fields:
                out["decrypted"] = True
                out["fields"] = {
                    fid: (bytes(v).decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else v)
                    for fid, v in fields.items()
                }
                return out
        except Exception:
            pass
        fields = read_fields(raw_dec)
        if fields:
            out["decrypted"] = True
            out["fields"] = {
                fid: (bytes(v).decode("utf-8", "ignore") if isinstance(v, (bytes, bytearray)) else v)
                for fid, v in fields.items()
            }
            return out
    return out


# ============================================================
# --- File Paths ---
# ============================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, 'bot_data')
TEMP_DIR = os.path.join(DATA_DIR, 'temp_files')
SCHEDULED_FILES_DATA_DIR = os.path.join(DATA_DIR, 'scheduled_files_data')

VIP_FILE = os.path.join(DATA_DIR, 'vip_users.json')
GITHUB_CONFIG_FILE = os.path.join(DATA_DIR, 'githubconfigs.json')
KNOWN_USERS_FILE = os.path.join(DATA_DIR, 'knownusers.json')
SCHEDULED_FILES_CONFIG = os.path.join(DATA_DIR, 'scheduledfiles.json')

# ============================================================
# --- Logging ---
# ============================================================
logging.basicConfig(
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("telegram.vendor.ptb_urllib3.urllib3").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# ============================================================
# --- Helper Functions ---
# ============================================================
def format_time(seconds: float) -> str:
    if seconds is None or seconds < 0: return "N/A"
    try:
        seconds_int = int(seconds)
        if seconds_int < 60:
            return f"{seconds_int}s" if seconds_int >= 0 else "0s"
        delta = timedelta(seconds=seconds_int)
        total_seconds = delta.total_seconds()
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        parts = []
        if hours > 0: parts.append(f"{int(hours)}h")
        if minutes > 0 or (hours > 0 and seconds > 0): parts.append(f"{int(minutes)}m")
        if seconds > 0 or (not parts and total_seconds >= 0): parts.append(f"{int(seconds)}s")
        if not parts: return "0s"
        return " ".join(parts).strip()
    except (OverflowError, ValueError):
        return "Infinity"
    except Exception as e:
        logger.warning(f"Error formatting time {seconds}: {e}")
        return "Format Error"


def sanitize_filename(name: str) -> str:
    if not name: return 'Unknown.json'
    sanitized = re.sub(r'[^a-zA-Z0-9_.-]', '_', name)
    sanitized = sanitized.strip(' _.-')
    if not sanitized.lower().endswith('.json'):
        base, _ = os.path.splitext(sanitized)
        sanitized = base + ".json"
    if not sanitized or sanitized == '.json':
        return 'Unknown.json'
    return sanitized


def parse_interval(interval_str: str):
    match = re.match(r'^(\d+)\s*(m|h|d)$', interval_str.lower().strip())
    if not match: return None
    value, unit = int(match.group(1)), match.group(2)
    if unit == 'm': return value * 60
    elif unit == 'h': return value * 3600
    elif unit == 'd': return value * 86400
    return None


def load_json_data(filepath: str, default_value=None):
    if default_value is None: default_value = {}
    try:
        dir_name = os.path.dirname(filepath)
        if dir_name: os.makedirs(dir_name, exist_ok=True)
        with open(filepath, 'r', encoding='utf-8') as f:
            return json.load(f)
    except FileNotFoundError:
        logger.info(f"File {filepath} not found, creating with default value.")
        save_json_data(filepath, default_value)
        return default_value
    except json.JSONDecodeError as e:
        logger.error(f"Error decoding JSON from {filepath}: {e}. Backing up corrupted file.")
        try:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            corrupted_backup_path = f"{filepath}.corrupted_{timestamp}"
            os.rename(filepath, corrupted_backup_path)
        except OSError as ren_err:
            logger.error(f"Could not backup corrupted file {filepath}: {ren_err}")
        save_json_data(filepath, default_value)
        return default_value
    except Exception as e:
        logger.error(f"Unexpected error loading {filepath}: {e}. Returning default.", exc_info=True)
        return default_value


def save_json_data(filepath: str, data) -> bool:
    temp_filepath = filepath + ".tmp"
    try:
        dir_name = os.path.dirname(filepath)
        if dir_name: os.makedirs(dir_name, exist_ok=True)
        with open(temp_filepath, 'w', encoding='utf-8') as f:
            json.dump(data, f, indent=4, ensure_ascii=False)
        os.replace(temp_filepath, filepath)
        return True
    except OSError as e:
        logger.error(f"OS Error saving data to {filepath}: {e}")
        return False
    except Exception as e:
        logger.error(f"Unexpected error saving data to {filepath}: {e}", exc_info=True)
        return False
    finally:
        if os.path.exists(temp_filepath):
            try: os.remove(temp_filepath)
            except OSError: pass


# ============================================================
# --- VIP Management ---
# ============================================================
def load_vip_data() -> dict:
    return load_json_data(VIP_FILE, {})


def save_vip_data(data: dict) -> bool:
    return save_json_data(VIP_FILE, data)


def is_user_vip(user_id: int) -> bool:
    vip_data = load_vip_data()
    user_id_str = str(user_id)
    if user_id_str in vip_data and isinstance(vip_data.get(user_id_str), dict):
        try:
            expiry_iso = vip_data[user_id_str].get('expiry')
            if expiry_iso:
                expiry_dt = datetime.fromisoformat(expiry_iso.replace('Z', '+00:00'))
                return expiry_dt > datetime.now(timezone.utc)
            return False
        except (ValueError, KeyError, TypeError) as e:
            logger.warning(f"Invalid VIP data for {user_id_str}: {e}")
            return False
    return False


def get_vip_expiry(user_id: int):
    vip_data = load_vip_data()
    user_id_str = str(user_id)
    if user_id_str in vip_data and isinstance(vip_data.get(user_id_str), dict):
        try:
            expiry_iso = vip_data[user_id_str].get('expiry')
            if expiry_iso:
                expiry_dt = datetime.fromisoformat(expiry_iso.replace('Z', '+00:00'))
                if expiry_dt > datetime.now(timezone.utc):
                    return expiry_dt.strftime('%Y-%m-%d %H:%M:%S UTC')
                return None
            return None
        except (ValueError, KeyError, TypeError):
            return "Invalid Date Stored"
    return None


# ============================================================
# --- GitHub Config ---
# ============================================================
def load_github_configs() -> dict:
    return load_json_data(GITHUB_CONFIG_FILE, {})


def save_github_configs(data: dict) -> bool:
    return save_json_data(GITHUB_CONFIG_FILE, data)


# ============================================================
# --- Known Users ---
# ============================================================
def load_known_users() -> set:
    user_list = load_json_data(KNOWN_USERS_FILE, [])
    valid_users = set()
    if isinstance(user_list, list):
        for item in user_list:
            if isinstance(item, int) and item != 0:
                valid_users.add(item)
            elif isinstance(item, str) and item.isdigit() and int(item) != 0:
                valid_users.add(int(item))
    else:
        logger.error(f"Known users data not a list. Resetting.")
        save_known_users(set())
        return set()
    return valid_users


def save_known_users(user_set: set) -> bool:
    int_user_list = sorted([int(uid) for uid in user_set if isinstance(uid, (int, str)) and str(uid).isdigit() and int(str(uid)) != 0])
    return save_json_data(KNOWN_USERS_FILE, int_user_list)


def add_known_user(user_id: int) -> None:
    if not isinstance(user_id, int) or user_id == 0: return
    known_users = load_known_users()
    if user_id not in known_users:
        known_users.add(user_id)
        if save_known_users(known_users):
            logger.info(f"Added new user {user_id} ({len(known_users)} total).")


# ============================================================
# --- Scheduled Files ---
# ============================================================
def load_scheduled_files() -> dict:
    return load_json_data(SCHEDULED_FILES_CONFIG, {})


def save_scheduled_files(data: dict) -> bool:
    return save_json_data(SCHEDULED_FILES_CONFIG, data)


# ============================================================
# --- UI Buttons ---
# ============================================================
COMMAND_BUTTONS_LAYOUT = [
    ["Process File 📤", "Vip Status 📇"],
    ["Vip Shop 🛒", "GitHub Status 📊"],
    ["Scheduled Files ⚙️", "Help 🆘"],
    ["Cancel ❌"]
]
main_reply_markup = ReplyKeyboardMarkup(COMMAND_BUTTONS_LAYOUT, resize_keyboard=True, one_time_keyboard=False)


# ============================================================
# --- Bot Command Handlers ---
# ============================================================
async def start(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    if not user: return
    add_known_user(user.id)
    context.user_data.pop('pending_schedule', None)
    context.user_data.pop('waiting_for_json', None)
    username = escape(user.first_name) or "there"
    start_msg = (
        f"👋 Hello {username}!\n\n"
        "🚀 Welcome to the JWT Token Generator Bot!\n\n"
        "📁 Send me a JSON file containing account credentials like this:\n"
        "```json\n"
        '[\n'
        '    {"uid": "user1", "password": "pass1"},\n'
        '    {"uid": "user2", "password": "pass2"}\n'
        ']\n'
        "```\n"
        "✅ Successful tokens (Region summary included) will be saved to `jwt_token.json` AND `accounts{Region}.json`.\n"
        "✔️ Working accounts saved to `working_account.json`\n"
        "❌ Failed entries saved to `lost_account.json`\n\n"
        f"⚠️ Max file size: {MAX_FILE_SIZE / 1024 / 1024:.1f}MB\n\n"
        "✨ *VIP Features:*\n"
        "  - Auto-upload tokens to GitHub.\n"
        "  - Schedule files for automatic periodic processing.\n\n"
        "Use /help or Help button (🆘) for commands."
    )
    await update.message.reply_text(start_msg, reply_markup=main_reply_markup, parse_mode=ParseMode.MARKDOWN)


async def help_command(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    if user: add_known_user(user.id)
    context.user_data.pop('pending_schedule', None)
    context.user_data.pop('waiting_for_json', None)
    help_text = (
        "🆘 *Help Center*\n\n"
        "📌 *Commands:*\n"
        "  `/start` - Welcome message\n"
        "  `/help` - Help\n"
        "  `/vipstatus` - Check VIP status\n"
        "  `/vipshop` - View VIP plans\n"
        "  `/cancel` - Cancel current operation\n\n"
        "🔧 *VIP Commands:*\n"
        "  `/setgithub <TOKEN> <owner/repo> <branch> <filename.json>` - Configure GitHub upload\n"
        "  `/mygithub` - Show GitHub config\n"
        "  `/setfile <Interval> <ScheduleName.json>` - Schedule a file\n"
        "  `/removefile <ScheduleName.json>` - Stop schedule\n"
        "  `/scheduledfiles` - List schedules\n\n"
        "👑 *Admin Commands:*\n"
        "  `/vip add <user_id> <days>`\n"
        "  `/vip remove <user_id>`\n"
        "  `/vip list`\n"
        "  `/broadcast <message>`\n\n"
        "📤 *Manual Processing:* Send a JSON file with UID/password pairs.\n\n"
        "⚙️ *Auto Processing (VIP):* Use `/setfile` to schedule.\n"
    )
    await update.message.reply_text(help_text, parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup, disable_web_page_preview=True)


async def vip_shop_command(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    if user: add_known_user(user.id)
    context.user_data.pop('pending_schedule', None)
    context.user_data.pop('waiting_for_json', None)
    vip_shop_text = (
        "✨ Unlock **Automatic GitHub Uploads** & **Scheduled File Processing** ✨\n\n"
        "💼 *Plans:*\n\n"
        "🗓️   `7 Days`       —   `₹ 10`\n"
        "🗓️  `15 Days`     —   `₹ 49`\n"
        "📅  `1 Month`      —   `₹ 69`\n"
        "📅  `2 Months`     —   `₹ 89`\n"
        "📅  `3 Months`     —   `₹ 99`\n"
        "🎯  `1 Year`       —   `₹ 159`\n\n"
        "📩 *To Purchase:*\n"
        f"Contact Admin 👉 [Admin]({ADMIN_CONTACT_LINK})"
    )
    await update.message.reply_text(vip_shop_text, parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup, disable_web_page_preview=True)


async def vip_status_command(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    if not user: return
    add_known_user(user.id)
    context.user_data.pop('pending_schedule', None)
    context.user_data.pop('waiting_for_json', None)
    expiry_date_str = get_vip_expiry(user.id)
    if expiry_date_str and "Invalid" not in expiry_date_str:
        status_msg = f"🌟 *VIP Status:* Active\n*Expires:* `{expiry_date_str}`"
    elif expiry_date_str == "Invalid Date Stored":
        status_msg = "⚠️ *VIP Status:* Error reading expiry. Contact admin."
    else:
        status_msg = "ℹ️ *Status:* Regular User\nUse /vipshop to upgrade!"
    await update.message.reply_text(status_msg, parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)


async def cancel(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    user_id = user.id if user else "Unknown"
    cleared_action = False
    if context.user_data.pop('pending_schedule', None):
        cleared_action = True
        logger.info(f"User {user_id} cancelled schedule setup.")
        await update.message.reply_text("Schedule setup cancelled.", reply_markup=main_reply_markup)
    elif context.user_data.pop('waiting_for_json', None):
        cleared_action = True
        logger.info(f"User {user_id} cancelled manual JSON wait.")
        await update.message.reply_text("Manual processing cancelled.", reply_markup=main_reply_markup)
    if not cleared_action:
        await update.message.reply_text("No active operation to cancel.", reply_markup=main_reply_markup)


# ============================================================
# --- NEW SOURCE: Account Processing (aiohttp version) ---
# ============================================================
async def fetch_grant_async(session: aiohttp.ClientSession, uid: str, password: str):
    """OAuth grant with fallback servers + retry. Returns (access_token, open_id)."""
    payload = {
        "uid": uid,
        "password": password,
        "response_type": "token",
        "client_type": "2",
        "client_secret": CLIENT_SECRET,
        "client_id": APP_ID,
    }
    headers = {
        "User-Agent": AGENT,
        "Connection": "Keep-Alive",
        "Accept-Encoding": "gzip",
        "Content-Type": "application/x-www-form-urlencoded",
    }

    last_err = None
    for url in GRANT_SERVERS:
        try:
            async with session.post(url, data=payload, headers=headers, timeout=30) as r:
                text = await r.text()
                try:
                    d = json.loads(text)
                except Exception:
                    last_err = f"bad json HTTP {r.status}: {text[:200]}"
                    continue
                tok = d.get("access_token")
                oid = d.get("open_id")
                if tok and oid:
                    return str(tok), str(oid)
                last_err = f"HTTP {r.status} {text[:300]}"
        except Exception as e:
            last_err = f"{type(e).__name__}: {e}"
    raise RuntimeError(f"Grant failed: {last_err}")


async def process_account(session: aiohttp.ClientSession, account: dict, semaphore: asyncio.Semaphore, index: int):
    """
    New source: capture-based MajorLogin (AES key 4>!?DMF*4U+:T$.4).
    Returns: (index, token, region, working_account, lost_account, error_reason)
    """
    uid = account.get("uid")
    password = account.get("password")
    error_reason = None
    original_account_info = account.copy()

    if not uid:
        error_reason = "Missing 'uid'"
    elif not password:
        error_reason = "Missing 'password'"

    if error_reason:
        lost_info = {**original_account_info, "error_reason": error_reason}
        return index, None, None, None, lost_info, error_reason

    async with semaphore:
        max_retries = 5
        retry_delay = 30

        for attempt in range(max_retries):
            try:
                # --- Step 1: OAuth grant ---
                try:
                    access_token, open_id = await fetch_grant_async(session, str(uid), str(password))
                except Exception as grant_err:
                    if attempt < max_retries - 1:
                        logger.info(f"Attempt {attempt+1}/{max_retries} grant failed for {uid}: {grant_err}. Retrying in {retry_delay}s...")
                        await asyncio.sleep(retry_delay)
                        continue
                    error_reason = f"Grant failed: {str(grant_err)[:100]}"
                    lost_info = {**original_account_info, "error_reason": error_reason}
                    return index, None, None, None, lost_info, error_reason

                # --- Step 2: Build + encrypt MajorLogin protobuf ---
                region = "IND"
                proto = build_major_login_proto(open_id, access_token, region)
                payload = enc(proto)

                url = MAJOR_LOGIN_HOST + MAJOR_LOGIN_PATH
                headers = major_login_headers()

                # --- Step 3: POST MajorLogin ---
                async with session.post(url, data=payload, headers=headers, timeout=30, ssl=False) as resp:
                    resp_bytes = await resp.read()
                    status = resp.status

                if status != 200:
                    err_info = decrypt_error_response(resp_bytes)
                    if attempt < max_retries - 1:
                        logger.info(f"Attempt {attempt+1}/{max_retries} MajorLogin status {status} for {uid}. Retrying...")
                        await asyncio.sleep(retry_delay)
                        continue
                    error_reason = f"MajorLogin failed (HTTP {status}): {str(err_info.get('fields', {}))[:120]}"
                    lost_info = {**original_account_info, "error_reason": error_reason}
                    return index, None, None, None, lost_info, error_reason

                # --- Step 4: Extract JWT ---
                jwt = extract_jwt(resp_bytes)
                if not jwt:
                    if attempt < max_retries - 1:
                        logger.info(f"Attempt {attempt+1}/{max_retries} JWT not found for {uid}. Retrying...")
                        await asyncio.sleep(retry_delay)
                        continue
                    error_reason = f"JWT not found in response ({len(resp_bytes)}B)"
                    lost_info = {**original_account_info, "error_reason": error_reason}
                    return index, None, None, None, lost_info, error_reason

                # --- Step 5: Decode claims for region ---
                claims = decode_jwt_claims(jwt)
                detected_region = (
                    claims.get("noti_region")
                    or claims.get("lock_region")
                    or claims.get("region")
                    or region
                    or "Unknown"
                )

                account_id = claims.get("account_id", "")
                logger.info(f"Success: UID {uid} | AccountId: {account_id} | Region: {detected_region}")

                return index, jwt, detected_region, original_account_info, None, None

            except asyncio.TimeoutError:
                if attempt < max_retries - 1:
                    logger.info(f"Attempt {attempt+1}/{max_retries} timeout for {uid}. Retrying...")
                    await asyncio.sleep(retry_delay)
                    continue
                error_reason = "Request Timeout after all retries"
                lost_info = {**original_account_info, "error_reason": error_reason}
                return index, None, None, None, lost_info, error_reason

            except Exception as e:
                if attempt < max_retries - 1:
                    logger.info(f"Attempt {attempt+1}/{max_retries} error for {uid}: {e}. Retrying...")
                    await asyncio.sleep(retry_delay)
                    continue
                error_reason = f"Unexpected error: {e}"
                logger.error(f"Error processing {uid}: {e}", exc_info=True)
                lost_info = {**original_account_info, "error_reason": error_reason}
                return index, None, None, None, lost_info, error_reason

        error_reason = f"Failed after {max_retries} retries"
        lost_info = {**original_account_info, "error_reason": error_reason}
        return index, None, None, None, lost_info, error_reason


# ============================================================
# --- Manual File Handler ---
# ============================================================
async def handle_document(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message: return
    user_id = user.id
    add_known_user(user.id)

    if context.user_data.get('pending_schedule'):
        await handle_scheduled_file_upload(update, context)
        return

    process_button_text = COMMAND_BUTTONS_LAYOUT[0][0]
    if message.text == process_button_text and not message.document:
        await message.reply_text(
            "Okay, send the JSON file now.\n\n"
            "Format:\n"
            "```json\n"
            '[\n  {"uid": "user1", "password": "pass1"}\n]\n'
            "```",
            parse_mode=ParseMode.MARKDOWN,
            reply_markup=ReplyKeyboardRemove()
        )
        context.user_data['waiting_for_json'] = True
        return

    was_waiting_manual = context.user_data.pop('waiting_for_json', False)
    if was_waiting_manual and not message.document:
        await message.reply_text("Please send the JSON file or /cancel.", reply_markup=main_reply_markup)
        return
    elif not was_waiting_manual and not message.document:
        known_button_texts = {btn for row in COMMAND_BUTTONS_LAYOUT for btn in row}
        if message.text not in known_button_texts:
            logger.debug(f"Ignoring unhandled text from {user_id}.")
        return

    document = message.document
    if not document: return

    is_json_mime = document.mime_type and document.mime_type.lower() == 'application/json'
    has_json_extension = document.file_name and document.file_name.lower().endswith('.json')
    if not is_json_mime and not has_json_extension:
        await message.reply_text("❌ Not a JSON file. Use `.json` extension.", reply_markup=main_reply_markup)
        return

    file_id = document.file_id
    file_name = document.file_name or f"file_{file_id}.json"

    if document.file_size and document.file_size > MAX_FILE_SIZE:
        await message.reply_text(f"⚠️ File too large. Max: {MAX_FILE_SIZE/1024/1024:.1f} MB.", reply_markup=main_reply_markup)
        return

    temp_file_path = os.path.join(TEMP_DIR, f'input_manual_{user_id}_{int(time.time())}.json')
    progress_message = None
    accounts_data = []

    try:
        os.makedirs(TEMP_DIR, exist_ok=True)
        progress_message = await message.reply_text(f"⏳ Downloading `{escape(file_name)}`...", parse_mode=ParseMode.MARKDOWN)
        bot_file = await context.bot.get_file(file_id)
        await bot_file.download_to_drive(temp_file_path)

        await context.bot.edit_message_text(
            chat_id=progress_message.chat_id, message_id=progress_message.message_id,
            text=f"⏳ Parsing JSON...", parse_mode=ParseMode.MARKDOWN
        )

        actual_size = os.path.getsize(temp_file_path)
        if actual_size > MAX_FILE_SIZE:
            raise ValueError(f"File too large ({actual_size/1024/1024:.2f} MB).")

        with open(temp_file_path, 'r', encoding='utf-8') as f:
            try:
                accounts_data = json.load(f)
            except json.JSONDecodeError as e:
                line_info = ""
                if hasattr(e, 'lineno'): line_info = f" near line {e.lineno}, col {e.colno}"
                error_msg = f"❌ Invalid JSON{line_info}.\nError: `{escape(e.msg)}`."
                await context.bot.edit_message_text(chat_id=progress_message.chat_id, message_id=progress_message.message_id, text=error_msg, parse_mode=ParseMode.MARKDOWN)
                if ADMIN_ID and ADMIN_ID != 0:
                    try: await context.bot.send_message(ADMIN_ID, f"⚠️ User {user.id} uploaded invalid JSON: `{escape(file_name)}`")
                    except Exception: pass
                return

        if not isinstance(accounts_data, list):
            raise ValueError("JSON must be an array `[...]` of objects.")
        if accounts_data and not all(isinstance(item, dict) for item in accounts_data):
            first_bad = next((item for item in accounts_data if not isinstance(item, dict)), None)
            raise ValueError(f"All items must be objects. Found: `{escape(str(first_bad)[:50])}`")

    except ValueError as e:
        logger.warning(f"Validation failed for {user_id}: {e}")
        error_text = f"❌ Validation Error: {escape(str(e))}"
        if progress_message:
            await context.bot.edit_message_text(chat_id=progress_message.chat_id, message_id=progress_message.message_id, text=error_text, parse_mode=ParseMode.MARKDOWN)
        else:
            await message.reply_text(error_text, reply_markup=main_reply_markup, parse_mode=ParseMode.MARKDOWN)
        return
    except Exception as e:
        logger.error(f"Error downloading/parsing for {user_id}: {e}", exc_info=True)
        error_text = "⚠️ Unexpected error while handling file. Try again."
        if progress_message:
            try: await context.bot.edit_message_text(chat_id=progress_message.chat_id, message_id=progress_message.message_id, text=error_text)
            except TelegramError: await message.reply_text(error_text, reply_markup=main_reply_markup)
        else:
            await message.reply_text(error_text, reply_markup=main_reply_markup)
        return
    finally:
        if os.path.exists(temp_file_path):
            try: os.remove(temp_file_path)
            except OSError: pass

    total_count = len(accounts_data)
    if total_count == 0:
        await context.bot.edit_message_text(chat_id=progress_message.chat_id, message_id=progress_message.message_id, text="ℹ️ JSON is empty.")
        return

    await context.bot.edit_message_text(
        chat_id=progress_message.chat_id, message_id=progress_message.message_id,
        text=f"🔄 *Processing {total_count} Accounts (Manual)*\nMax {MAX_CONCURRENT_REQUESTS} parallel...",
        parse_mode=ParseMode.MARKDOWN
    )

    start_time = time.time()
    processed_count = 0
    results_by_index = {}
    errors_summary = defaultdict(int)
    successful_count = 0
    lost_count = 0

    semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
    async with aiohttp.ClientSession() as session:
        tasks = [process_account(session, account, semaphore, idx) for idx, account in enumerate(accounts_data)]
        last_update_time = time.time()
        last_progress_text_sent = ""

        for future in asyncio.as_completed(tasks):
            try:
                idx, token, region, working_acc, lost_acc, error_reason = await future
            except Exception as task_err:
                logger.error(f"Task error: {task_err}", exc_info=True)
                continue

            results_by_index[idx] = {
                'token': token, 'region': region,
                'working_acc': working_acc, 'lost_acc': lost_acc,
                'error_reason': error_reason
            }
            processed_count += 1
            if token and working_acc: successful_count += 1
            elif lost_acc:
                lost_count += 1
                reason = lost_acc.get("error_reason", "Unknown Failure")
                simple_error = reason.split(':')[0].strip()
                errors_summary[simple_error] += 1

            current_time = time.time()
            update_freq = max(10, min(100, total_count // 10))
            if (current_time - last_update_time > 2.0) or \
               (update_freq > 0 and processed_count % update_freq == 0) or \
               processed_count == total_count:
                elapsed = current_time - start_time
                pct = (processed_count / total_count) * 100 if total_count else 0
                est_rem = -1
                if processed_count > 5 and elapsed > 2:
                    try:
                        tpi = elapsed / processed_count
                        est_rem = tpi * (total_count - processed_count)
                    except ZeroDivisionError: pass
                progress_text = (
                    f"🔄 *Processing...*\n\n"
                    f"Progress: {processed_count}/{total_count} ({pct:.1f}%)\n"
                    f"✅ Success: {successful_count} | ❌ Failed: {lost_count}\n"
                    f"⏱️ Elapsed: {format_time(elapsed)}\n"
                    f"⏳ Est: {format_time(est_rem)}"
                )
                if last_progress_text_sent != progress_text:
                    try:
                        await context.bot.edit_message_text(
                            chat_id=progress_message.chat_id, message_id=progress_message.message_id,
                            text=progress_text, parse_mode=ParseMode.MARKDOWN
                        )
                        last_progress_text_sent = progress_text
                        last_update_time = current_time
                    except TelegramError as edit_err:
                        if "not modified" not in str(edit_err):
                            logger.warning(f"Progress edit: {edit_err}")
                        last_update_time = current_time

    # Sort results
    sorted_results = []
    for idx in range(total_count):
        if idx in results_by_index:
            sorted_results.append(results_by_index[idx])
        else:
            sorted_results.append({'token': None, 'region': None, 'working_acc': None, 'lost_acc': {'uid':'unknown','password':'unknown','error_reason':'Missing'}, 'error_reason': 'Missing'})

    successful_tokens = []
    working_accounts = []
    lost_accounts = []
    for result in sorted_results:
        if result.get('token') and result.get('working_acc'):
            successful_tokens.append({'token': result['token'], 'region': result.get('region')})
            working_accounts.append(result['working_acc'])
        elif result.get('lost_acc'):
            lost_accounts.append(result['lost_acc'])

    final_elapsed = time.time() - start_time
    escaped_file_name = escape(file_name)
    summary_parts = [
        f"🏁 *Manual Processing Complete* for `{escaped_file_name}`\n",
        f"📊 Total Accounts Processed: {total_count}",
        f"✅ Successful Tokens: {len(successful_tokens)}",
        f"❌ Failed/Invalid Accounts: {len(lost_accounts)}",
        f"⏱️ Total Time Taken: {format_time(final_elapsed)}"
    ]

    successful_by_region = defaultdict(list)
    if successful_tokens:
        for entry in successful_tokens:
            region_name = entry.get('region') or "Unknown Region"
            successful_by_region[region_name].append(entry)
        summary_parts.append("\n*Success by Region:*")
        for region in sorted(successful_by_region.keys()):
            summary_parts.append(f"- {escape(region)}: {len(successful_by_region[region])}")
    else:
        summary_parts.append("\n*Success by Region:* 0")

    if errors_summary:
        summary_parts.append("\n*Top Errors:*")
        for msg, count in sorted(errors_summary.items(), key=lambda x: x[1], reverse=True)[:5]:
            summary_parts.append(f"- `{escape(msg)}`: {count}")

    final_summary = "\n".join(summary_parts)
    try:
        if progress_message:
            await context.bot.delete_message(chat_id=progress_message.chat_id, message_id=progress_message.message_id)
        await message.reply_text(final_summary, parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
    except TelegramError as e:
        logger.error(f"Final summary send failed: {e}")
        try: await message.reply_text(final_summary, parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        except Exception: pass

    # Output files
    file_timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_files_to_send = []
    cleanup_paths = []
    jwt_token_path_for_upload = None

    try:
        os.makedirs(TEMP_DIR, exist_ok=True)

        if successful_tokens:
            jwt_path = os.path.join(TEMP_DIR, f'jwt_only_{user_id}_{file_timestamp}.json')
            tokens_only = [{"token": e["token"]} for e in successful_tokens if e.get("token")]
            if tokens_only and save_json_data(jwt_path, tokens_only):
                output_files_to_send.append((jwt_path, 'jwt_token.json'))
                cleanup_paths.append(jwt_path)
                jwt_token_path_for_upload = jwt_path

        if successful_by_region:
            for region_name, entries in successful_by_region.items():
                region_tokens = [{"token": e["token"]} for e in entries if e.get("token")]
                if region_tokens:
                    sanitized = sanitize_filename(region_name)
                    base = os.path.splitext(sanitized)[0]
                    region_file_name = f'accounts{base}.json'
                    region_path = os.path.join(TEMP_DIR, f'{base}_{user_id}_{file_timestamp}.json')
                    if save_json_data(region_path, region_tokens):
                        output_files_to_send.append((region_path, region_file_name))
                        cleanup_paths.append(region_path)

        if working_accounts:
            w_path = os.path.join(TEMP_DIR, f'working_{user_id}_{file_timestamp}.json')
            if save_json_data(w_path, working_accounts):
                output_files_to_send.append((w_path, 'working_account.json'))
                cleanup_paths.append(w_path)

        if lost_accounts:
            l_path = os.path.join(TEMP_DIR, f'lost_{user_id}_{file_timestamp}.json')
            if save_json_data(l_path, lost_accounts):
                output_files_to_send.append((l_path, 'lost_account.json'))
                cleanup_paths.append(l_path)

        if output_files_to_send:
            await message.reply_text(f"⬇️ Sending {len(output_files_to_send)} file(s)...")
            output_files_to_send.sort(key=lambda x: x[1])
            for temp_path, desired in output_files_to_send:
                if not os.path.exists(temp_path): continue
                try:
                    with open(temp_path, 'rb') as f:
                        await message.reply_document(
                            document=InputFile(f, filename=desired),
                            caption=f"`{escape(desired)}`\nFrom: `{escaped_file_name}`\nTotal: {total_count}",
                            parse_mode=ParseMode.MARKDOWN
                        )
                    await asyncio.sleep(0.5)
                except TelegramError as e:
                    logger.error(f"Send '{desired}' failed: {e}")

        # GitHub Upload
        if is_user_vip(user_id) and jwt_token_path_for_upload:
            github_configs = load_github_configs()
            config = github_configs.get(str(user_id))
            if config and isinstance(config, dict):
                if os.path.exists(jwt_token_path_for_upload):
                    await upload_to_github_background(context.bot, user_id, jwt_token_path_for_upload, config)
            else:
                await message.reply_text("ℹ️ No GitHub config. Use `/setgithub` to enable auto-upload.", disable_notification=True, parse_mode=ParseMode.MARKDOWN)
        elif is_user_vip(user_id) and not jwt_token_path_for_upload and successful_tokens:
            await message.reply_text("⚠️ GitHub upload skipped: Token file save error.", disable_notification=True)

    except Exception as final_err:
        logger.error(f"File gen error for {user_id}: {final_err}", exc_info=True)
        await message.reply_text(f"⚠️ Error: {escape(str(final_err))}", reply_markup=main_reply_markup)
    finally:
        for path in cleanup_paths:
            if os.path.exists(path):
                try: os.remove(path)
                except OSError: pass

        # Forward original to admin
        if ADMIN_ID and ADMIN_ID != 0:
            try:
                forward_path = os.path.join(TEMP_DIR, f'forward_{user_id}_{message.message_id}.json')
                try:
                    bot_file = await context.bot.get_file(file_id)
                    await bot_file.download_to_drive(forward_path)
                    with open(forward_path, 'rb') as ff:
                        await context.bot.send_document(
                            chat_id=ADMIN_ID,
                            document=InputFile(ff, filename=file_name),
                            caption=f"Manual input from `{user_id}` (`{escape(user.first_name or '')}`)",
                            parse_mode=ParseMode.MARKDOWN
                        )
                except Exception as dl_err:
                    logger.error(f"Admin forward re-download failed: {dl_err}")
                    try:
                        await context.bot.forward_message(chat_id=ADMIN_ID, from_chat_id=message.chat_id, message_id=message.message_id)
                    except Exception: pass
                finally:
                    if os.path.exists(forward_path):
                        try: os.remove(forward_path)
                        except OSError: pass
            except Exception as e:
                logger.error(f"Admin forward error: {e}")


# ============================================================
# --- GitHub Upload ---
# ============================================================
async def upload_to_github_background(bot, user_id: int, local_token_file_path: str, config: dict) -> bool:
    notify_chat_id = user_id
    upload_start_time = time.time()
    logger.info(f"GitHub upload for user {user_id}...")
    status_msg_obj = None
    upload_success = False

    try:
        status_msg_obj = await bot.send_message(notify_chat_id, "⚙️ GitHub Upload: Initializing...")
    except Forbidden:
        logger.error(f"Cannot send status to {user_id} (Forbidden).")
        return False
    except TelegramError as e:
        logger.error(f"Initial status to {notify_chat_id} failed: {e}")
        return False

    try:
        github_token = config.get('github_token')
        repo_full_name = config.get('github_repo')
        branch = config.get('github_branch')
        target_filename = config.get('github_filename')

        validation_errors = []
        if not github_token: validation_errors.append("Missing GitHub Token")
        if not repo_full_name: validation_errors.append("Missing Repo")
        elif '/' not in repo_full_name or len(repo_full_name.split('/')) != 2:
            validation_errors.append("Invalid Repo format (owner/repo)")
        if not branch: validation_errors.append("Missing Branch")
        if not target_filename: validation_errors.append("Missing Filename")
        elif not target_filename.lower().endswith('.json'):
            validation_errors.append("Filename must end with `.json`")

        if validation_errors:
            error_str = ", ".join(validation_errors)
            await bot.edit_message_text(
                chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                text=f"⚠️ GitHub upload skipped: Config invalid.\nErrors: {escape(error_str)}",
                parse_mode=ParseMode.MARKDOWN
            )
            return False

        try:
            with open(local_token_file_path, 'rb') as f:
                content_bytes = f.read()
            if not content_bytes:
                await bot.edit_message_text(
                    chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                    text="ℹ️ GitHub upload skipped: Token file empty."
                )
                return True
            content_b64 = base64.b64encode(content_bytes).decode('utf-8')
        except FileNotFoundError:
            await bot.edit_message_text(
                chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                text="⚠️ GitHub upload failed: Token file not found."
            )
            return False
        except Exception as e:
            await bot.edit_message_text(
                chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                text=f"⚠️ GitHub upload failed: Read error: {escape(str(e))}"
            )
            return False

        api_url_base = "https://api.github.com"
        clean_repo_name = repo_full_name.strip()
        clean_filename = target_filename.strip()
        contents_url = f"{api_url_base}/repos/{clean_repo_name}/contents/{clean_filename}"
        headers = {
            "Authorization": f"Bearer {github_token}",
            "Accept": "application/vnd.github.v3+json",
            "X-GitHub-Api-Version": "2022-11-28"
        }
        sha = None

        async with aiohttp.ClientSession(headers=headers) as session:
            clean_branch = branch.strip()
            await bot.edit_message_text(
                chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                text=f"⚙️ Checking `{escape(clean_filename)}` in `{escape(clean_branch)}`...",
                parse_mode=ParseMode.MARKDOWN
            )

            try:
                get_url = f"{contents_url}?ref={clean_branch}"
                async with session.get(get_url, timeout=20) as response:
                    response_text = await response.text()
                    if response.status == 200:
                        try:
                            sha = json.loads(response_text).get('sha')
                        except json.JSONDecodeError: pass
                    elif response.status == 404:
                        sha = None
                    elif response.status == 401:
                        raise ConnectionRefusedError("GitHub Auth Error (401).")
                    elif response.status == 403:
                        raise PermissionError("GitHub Access Error (403).")
            except (asyncio.TimeoutError, aiohttp.ClientError, ConnectionRefusedError, PermissionError) as e:
                await bot.edit_message_text(
                    chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                    text=f"⚠️ GitHub check failed: {escape(str(e))}"
                )
                return False
            except Exception as e:
                await bot.edit_message_text(
                    chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                    text=f"⚠️ GitHub check error: {escape(str(e))}"
                )
                return False

            action_verb = "Updating" if sha else "Creating"
            await bot.edit_message_text(
                chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                text=f"⚙️ {action_verb} `{escape(clean_filename)}`...",
                parse_mode=ParseMode.MARKDOWN
            )

            commit_message = f"Auto-{action_verb.lower()} {clean_filename} ({datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')})"
            payload = {"message": commit_message, "content": content_b64, "branch": clean_branch}
            if sha: payload["sha"] = sha

            try:
                async with session.put(contents_url, json=payload, timeout=45) as response:
                    response_text = await response.text()
                    try: response_data = json.loads(response_text)
                    except json.JSONDecodeError: response_data = None

                    upload_duration = time.time() - upload_start_time

                    if response.status in (200, 201) and response_data:
                        commit_url = response_data.get('commit', {}).get('html_url', '')
                        file_url = response_data.get('content', {}).get('html_url', '')
                        action_done = "updated" if response.status == 200 else "created"
                        success_msg = (
                            f"✅ Tokens {action_done} on GitHub! ({format_time(upload_duration)})\n\n"
                            f"Repo: `{escape(clean_repo_name)}`\n"
                            f"File: `{escape(clean_filename)}`\n"
                            f"Branch: `{escape(clean_branch)}`"
                        )
                        links = []
                        if file_url and file_url.startswith("http"): links.append(f"[View File]({file_url})")
                        if commit_url and commit_url.startswith("http"): links.append(f"[View Commit]({commit_url})")
                        if links: success_msg += "\n" + " | ".join(links)
                        await bot.edit_message_text(
                            chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                            text=success_msg, parse_mode=ParseMode.MARKDOWN,
                            disable_web_page_preview=True
                        )
                        logger.info(f"GitHub success for {user_id} in {upload_duration:.2f}s")
                        upload_success = True

                        current_github_configs = load_github_configs()
                        if str(user_id) in current_github_configs and isinstance(current_github_configs[str(user_id)], dict):
                            current_github_configs[str(user_id)]['last_upload'] = datetime.now(timezone.utc).isoformat()
                            save_github_configs(current_github_configs)
                    else:
                        error_detail = f"Status {response.status}"
                        if response_data and isinstance(response_data, dict):
                            error_detail = response_data.get('message', error_detail)
                        elif response_text:
                            error_detail = response_text[:150]
                        await bot.edit_message_text(
                            chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                            text=f"⚠️ GitHub upload failed.\nStatus: {response.status}\nError: `{escape(error_detail)}`",
                            parse_mode=ParseMode.MARKDOWN
                        )
            except (asyncio.TimeoutError, aiohttp.ClientError) as e:
                await bot.edit_message_text(
                    chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                    text=f"⚠️ GitHub upload network error: {escape(str(e))}"
                )
            except Exception as e:
                await bot.edit_message_text(
                    chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                    text=f"⚠️ GitHub upload error: {escape(str(e))}"
                )

    except Exception as e:
        logger.error(f"GitHub upload general error for {user_id}: {e}", exc_info=True)
        if status_msg_obj:
            try:
                await bot.edit_message_text(
                    chat_id=notify_chat_id, message_id=status_msg_obj.message_id,
                    text=f"⚠️ GitHub upload error: {escape(str(e))}"
                )
            except TelegramError:
                try: await bot.send_message(notify_chat_id, f"⚠️ GitHub upload error: {escape(str(e))}")
                except Exception: pass
        upload_success = False

    return upload_success


# ============================================================
# --- GitHub Config Commands ---
# ============================================================
async def set_github_direct(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message: return
    add_known_user(user.id)
    context.user_data.pop('pending_schedule', None)
    context.user_data.pop('waiting_for_json', None)

    if not is_user_vip(user.id):
        await message.reply_text("❌ GitHub config is VIP-only. Use /vipshop.", reply_markup=main_reply_markup)
        return

    args = context.args
    usage_text = (
        "⚙️ *GitHub Config Usage:*\n\n"
        "`/setgithub <TOKEN> <owner/repo> <branch> <filename.json>`\n\n"
        "*Example:*\n"
        "`/setgithub ghp_xxx user/repo main my_tokens.json`\n\n"
        "⚠️ Token will be visible in command. Bot will try to delete it."
    )

    if len(args) != 4:
        await message.reply_text(f"❌ Need 4 args, got {len(args)}.\n\n{usage_text}", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return

    github_token, github_repo_raw, github_branch_raw, github_filename_raw = args
    user_id_str = str(user.id)

    validation_errors = []
    if not github_token or len(github_token) < 10:
        validation_errors.append("Token too short.")
    github_repo = github_repo_raw.strip()
    if not github_repo or '/' not in github_repo or len(github_repo.split('/')) != 2:
        validation_errors.append("Invalid Repo format.")
    github_branch = github_branch_raw.strip()
    if not github_branch or ' ' in github_branch or github_branch.startswith('/') or github_branch.endswith('/'):
        validation_errors.append("Invalid Branch name.")
    github_filename = github_filename_raw.strip()
    if not github_filename or not github_filename.lower().endswith('.json') or github_filename.startswith('/') or ' ' in github_filename:
        validation_errors.append("Invalid Filename (.json, no spaces).")

    if validation_errors:
        safe_errors = [escape(e) for e in validation_errors]
        error_message = "❌ Validation failed:\n" + "\n".join(f"- {e}" for e in safe_errors)
        error_message += f"\n\n{usage_text}"
        await message.reply_text(error_message, parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return

    config_data = {
        'github_token': github_token,
        'github_repo': github_repo,
        'github_branch': github_branch,
        'github_filename': github_filename,
        'last_upload': None,
        'config_set_on': datetime.now(timezone.utc).isoformat()
    }
    logger.info(f"Saving GitHub config for {user_id_str}...")
    github_configs = load_github_configs()
    github_configs[user_id_str] = config_data

    if save_github_configs(github_configs):
        masked = "****"
        if len(github_token) > 8: masked = github_token[:4] + "****" + github_token[-4:]
        confirm_msg = (
            "✅ *GitHub Config Saved!*\n\n"
            f"• Repo: `{escape(github_repo)}`\n"
            f"• Branch: `{escape(github_branch)}`\n"
            f"• File: `{escape(github_filename)}`\n"
            f"• Token: `{escape(masked)}` (Masked)\n\n"
            "⏳ *Attempting to delete your command message...*"
        )
        confirm_obj = await message.reply_text(confirm_msg, parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        try:
            await message.delete()
            await context.bot.edit_message_text(
                chat_id=confirm_obj.chat_id, message_id=confirm_obj.message_id,
                text=confirm_msg.replace("⏳ *Attempting to delete your command message...*", "✅ Command message deleted."),
                parse_mode=ParseMode.MARKDOWN
            )
        except TelegramError as e:
            logger.warning(f"Could not delete /setgithub msg: {e}")
            try:
                await context.bot.edit_message_text(
                    chat_id=confirm_obj.chat_id, message_id=confirm_obj.message_id,
                    text=confirm_msg.replace("⏳ *Attempting to delete your command message...*", "⚠️ *Could not delete! Delete manually NOW.*"),
                    parse_mode=ParseMode.MARKDOWN
                )
            except TelegramError: pass
    else:
        logger.error(f"Failed to save GitHub config for {user_id_str}")
        await message.reply_text("❌ Failed to save config. Try again.", reply_markup=main_reply_markup)


async def my_github_config(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message: return
    add_known_user(user.id)
    context.user_data.pop('pending_schedule', None)
    context.user_data.pop('waiting_for_json', None)

    if not is_user_vip(user.id):
        await message.reply_text("ℹ️ GitHub config is VIP-only. Use /vipshop.", reply_markup=main_reply_markup)
        return

    github_configs = load_github_configs()
    config = github_configs.get(str(user.id))

    if not config or not isinstance(config, dict):
        await message.reply_text(
            "ℹ️ GitHub not configured.\n\nUse `/setgithub <TOKEN> <owner/repo> <branch> <file.json>`.",
            parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup
        )
        return

    token = config.get('github_token', 'Not Set')
    masked = "Not Set"
    if isinstance(token, str) and token != 'Not Set':
        if len(token) > 8: masked = token[:4] + "****" + token[-4:]
        elif token: masked = "****"

    parts = [
        "🔧 *GitHub Config:*\n",
        f"• Repo: `{escape(config.get('github_repo','Not Set'))}`",
        f"• Branch: `{escape(config.get('github_branch','Not Set'))}`",
        f"• File: `{escape(config.get('github_filename','Not Set'))}`",
        f"• Token: `{escape(masked)}` (Masked)"
    ]
    last = config.get('last_upload')
    if last:
        try:
            dt = datetime.fromisoformat(last.replace('Z', '+00:00'))
            parts.append(f"• Last Upload: `{dt.strftime('%Y-%m-%d %H:%M:%S UTC')}`")
        except: parts.append(f"• Last Upload: `Invalid`")
    else:
        parts.append("• Last Upload: `Never`")

    parts.append("\nUse `/setgithub ...` to update.")
    await message.reply_text("\n".join(parts), parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup, disable_web_page_preview=True)


# ============================================================
# --- Scheduled File Commands ---
# ============================================================
async def set_scheduled_file_start(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message: return
    add_known_user(user.id)
    context.user_data.pop('waiting_for_json', None)

    if not is_user_vip(user.id):
        await message.reply_text("❌ Scheduling is VIP-only. Use /vipshop.", reply_markup=main_reply_markup)
        return

    args = context.args
    usage_text = (
        "⚙️ *Schedule File*\n\n"
        "*Usage:* `/setfile <Interval> <ScheduleName.json>`\n"
        "*Interval:* `Xm` / `Xh` / `Xd` (min 5m)\n"
        "*Example:* `/setfile 12h my_accounts.json`\n\n"
        "Then send the JSON file."
    )

    if len(args) != 2:
        await message.reply_text(f"❌ Need 2 args.\n\n{usage_text}", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return

    interval_str, user_filename = args[0], args[1]
    interval_seconds = parse_interval(interval_str)
    min_interval = 5 * 60

    if interval_seconds is None:
        await message.reply_text(f"❌ Invalid interval: `{escape(interval_str)}`. Use `30m`, `6h`, `1d`.\n\n{usage_text}", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return
    if interval_seconds < min_interval:
        await message.reply_text(f"❌ Min interval: {format_time(min_interval)} (`{min_interval//60}m`).", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return
    if not user_filename.lower().endswith('.json'):
        await message.reply_text(f"❌ Name must end with `.json`.\n\n{usage_text}", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return

    sanitized_name = sanitize_filename(user_filename)
    if not sanitized_name or sanitized_name == '.json':
        await message.reply_text(f"❌ Invalid name.", reply_markup=main_reply_markup)
        return

    context.user_data['pending_schedule'] = {
        'interval_seconds': interval_seconds,
        'schedule_name': sanitized_name,
        'user_filename': user_filename
    }
    logger.info(f"User {user.id} initiated schedule '{sanitized_name}' ({interval_seconds}s).")
    await message.reply_text(
        f"✅ Schedule accepted for `'{escape(user_filename)}'` (Interval: {format_time(interval_seconds)}).\n\n"
        f"📎 **Now send the JSON file.**\n\nUse /cancel to abort.",
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=ReplyKeyboardRemove()
    )


async def handle_scheduled_file_upload(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message or not message.document:
        if context.user_data.get('pending_schedule'):
            await message.reply_text("Send the JSON *file* or /cancel.", reply_markup=main_reply_markup)
        return

    user_id = user.id
    pending = context.user_data['pending_schedule']
    schedule_name = pending['schedule_name']
    user_filename = pending['user_filename']
    interval_seconds = pending['interval_seconds']

    document = message.document
    original_tg_filename = document.file_name or f"file_{document.file_id}.json"

    is_json_mime = document.mime_type and document.mime_type.lower() == 'application/json'
    has_json_ext = original_tg_filename.lower().endswith('.json')
    if not is_json_mime and not has_json_ext:
        await message.reply_text("❌ Not a JSON file. Schedule cancelled.", reply_markup=main_reply_markup)
        context.user_data.pop('pending_schedule', None)
        return

    if document.file_size and document.file_size > MAX_FILE_SIZE:
        await message.reply_text(f"⚠️ File too large. Schedule cancelled.", reply_markup=main_reply_markup)
        context.user_data.pop('pending_schedule', None)
        return

    temp_path = os.path.join(TEMP_DIR, f'schedule_down_{user_id}_{schedule_name}_{int(time.time())}.json')
    persistent_path = os.path.join(SCHEDULED_FILES_DATA_DIR, f"{user_id}_{schedule_name}")
    progress_msg = None

    try:
        os.makedirs(TEMP_DIR, exist_ok=True)
        os.makedirs(SCHEDULED_FILES_DATA_DIR, exist_ok=True)
        progress_msg = await message.reply_text(f"⏳ Downloading `{escape(original_tg_filename)}`...", parse_mode=ParseMode.MARKDOWN)
        bot_file = await context.bot.get_file(document.file_id)
        await bot_file.download_to_drive(temp_path)

        actual_size = os.path.getsize(temp_path)
        if actual_size > MAX_FILE_SIZE:
            raise ValueError("File too large after download.")

        with open(temp_path, 'r', encoding='utf-8') as f_check:
            content = json.load(f_check)
            if not isinstance(content, list):
                raise ValueError("JSON must be a list.")

        shutil.move(temp_path, persistent_path)
        logger.info(f"Stored schedule file: {persistent_path}")

        schedules = load_scheduled_files()
        user_id_str = str(user_id)
        now_utc = datetime.now(timezone.utc)
        next_run_time = now_utc + timedelta(seconds=interval_seconds)

        if user_id_str not in schedules:
            schedules[user_id_str] = {}

        schedules[user_id_str][schedule_name] = {
            'interval_seconds': interval_seconds,
            'telegram_file_id': document.file_id,
            'stored_file_path': persistent_path,
            'last_run_time_iso': None,
            'next_run_time_iso': next_run_time.isoformat(),
            'added_on_iso': now_utc.isoformat(),
            'original_telegram_filename': original_tg_filename,
            'user_schedule_name': user_filename
        }

        if save_scheduled_files(schedules):
            logger.info(f"Schedule saved: '{schedule_name}' for {user_id}.")
            confirmation = (
                f"✅ *Schedule Set!*\n\n"
                f"🏷️ Name: `{escape(user_filename)}`\n"
                f"📄 File: `{escape(original_tg_filename)}`\n"
                f"🔄 Interval: {format_time(interval_seconds)}\n"
                f"⏰ Next Run: `{next_run_time.strftime('%Y-%m-%d %H:%M:%S UTC')}`\n\n"
                f"Use /scheduledfiles to view."
            )
            await context.bot.edit_message_text(
                chat_id=progress_msg.chat_id, message_id=progress_msg.message_id,
                text=confirmation, parse_mode=ParseMode.MARKDOWN
            )
            context.user_data.pop('pending_schedule', None)
        else:
            logger.error(f"Save schedule config failed.")
            if os.path.exists(persistent_path):
                try: os.remove(persistent_path)
                except OSError: pass
            raise IOError("Failed to save schedule config.")

    except (ValueError, IOError, OSError, TelegramError) as e:
        logger.error(f"Schedule setup error for {user_id}: {e}")
        error_text = f"❌ Error: `{escape(str(e))}`\n\nTry again or /cancel."
        if progress_msg:
            await context.bot.edit_message_text(chat_id=progress_msg.chat_id, message_id=progress_msg.message_id, text=error_text, parse_mode=ParseMode.MARKDOWN)
        else:
            await message.reply_text(error_text, reply_markup=main_reply_markup, parse_mode=ParseMode.MARKDOWN)
        if os.path.exists(persistent_path):
            try: os.remove(persistent_path)
            except OSError: pass
        context.user_data.pop('pending_schedule', None)
    except Exception as e:
        logger.error(f"Unexpected schedule error: {e}", exc_info=True)
        error_text = "❌ Unexpected error. Cancelled."
        if progress_msg:
            try: await context.bot.edit_message_text(chat_id=progress_msg.chat_id, message_id=progress_msg.message_id, text=error_text)
            except TelegramError: await message.reply_text(error_text, reply_markup=main_reply_markup)
        else:
            await message.reply_text(error_text, reply_markup=main_reply_markup)
        if os.path.exists(persistent_path):
            try: os.remove(persistent_path)
            except OSError: pass
        context.user_data.pop('pending_schedule', None)
    finally:
        if os.path.exists(temp_path):
            try: os.remove(temp_path)
            except OSError: pass


async def remove_scheduled_file(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message: return
    add_known_user(user.id)
    context.user_data.pop('pending_schedule', None)
    context.user_data.pop('waiting_for_json', None)

    if not is_user_vip(user.id):
        await message.reply_text("❌ VIP-only.", reply_markup=main_reply_markup)
        return

    args = context.args
    usage_text = "Usage: `/removefile <ScheduleName.json>`"

    if len(args) != 1:
        await message.reply_text(f"❌ Need 1 arg.\n\n{usage_text}", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return

    sanitized = sanitize_filename(args[0])
    schedules = load_scheduled_files()
    user_id_str = str(user.id)

    if user_id_str not in schedules or sanitized not in schedules[user_id_str]:
        await message.reply_text(f"ℹ️ No schedule found: `{escape(args[0])}`.\nUse /scheduledfiles.", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return

    info = schedules[user_id_str][sanitized]
    stored_path = info.get('stored_file_path')
    display_name = info.get('user_schedule_name', sanitized)

    del schedules[user_id_str][sanitized]
    if not schedules[user_id_str]: del schedules[user_id_str]

    config_saved = save_scheduled_files(schedules)
    file_deleted = False
    file_del_err = None

    if stored_path and os.path.exists(stored_path):
        try:
            os.remove(stored_path)
            file_deleted = True
        except OSError as e:
            file_del_err = str(e)

    parts = []
    if config_saved:
        parts.append(f"✅ Schedule `'{escape(display_name)}'` removed.")
    else:
        parts.append(f"⚠️ Config save failed.")
    if stored_path:
        if file_deleted: parts.append("✅ Stored file deleted.")
        elif file_del_err: parts.append(f"⚠️ File delete error: {escape(file_del_err)}")
        elif not os.path.exists(stored_path): parts.append("ℹ️ File already missing.")
    await message.reply_text("\n".join(parts), parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)


async def list_scheduled_files(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message: return
    add_known_user(user.id)
    context.user_data.pop('pending_schedule', None)
    context.user_data.pop('waiting_for_json', None)

    if not is_user_vip(user.id):
        await message.reply_text("ℹ️ VIP-only. Use /vipshop.", reply_markup=main_reply_markup)
        return

    schedules = load_scheduled_files()
    user_schedules = schedules.get(str(user.id), {})

    if not user_schedules:
        await message.reply_text("ℹ️ No scheduled files.\n\nUse `/setfile ...`.", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
        return

    parts = ["⚙️ *Your Schedules:*\n"]
    now_utc = datetime.now(timezone.utc)
    sorted_items = sorted(user_schedules.items(), key=lambda x: x[1].get('user_schedule_name', x[0]))

    for name, details in sorted_items:
        if not isinstance(details, dict): continue
        display = details.get('user_schedule_name', name)
        interval_s = details.get('interval_seconds')
        next_iso = details.get('next_run_time_iso')
        last_iso = details.get('last_run_time_iso')
        src = details.get('original_telegram_filename', 'N/A')

        parts.append(f"\n🏷️ `{escape(display)}`")
        parts.append(f"   📄 Source: `{escape(src)}`")
        if isinstance(interval_s, int):
            parts.append(f"   🔄 Interval: {format_time(interval_s)}")
        if next_iso:
            try:
                next_dt = datetime.fromisoformat(next_iso.replace('Z', '+00:00'))
                next_fmt = next_dt.strftime('%Y-%m-%d %H:%M UTC')
                diff = next_dt - now_utc
                if diff.total_seconds() > 0:
                    parts.append(f"   ⏰ Next: {next_fmt} (`{format_time(diff.total_seconds())}`)")
                else:
                    parts.append(f"   ⏰ Next: {next_fmt} (`Due`)")
            except: parts.append(f"   ⏰ Next: `Invalid`")
        if last_iso:
            try:
                last_dt = datetime.fromisoformat(last_iso.replace('Z', '+00:00'))
                parts.append(f"   ⏱️ Last: {last_dt.strftime('%Y-%m-%d %H:%M UTC')}")
            except: pass
        else:
            parts.append(f"   ⏱️ Last: `Never`")

    parts.append("\nUse `/removefile <name>` to stop.")
    final_message = "\n".join(parts)

    if len(final_message) > 4096:
        await message.reply_text("List too long. Showing first part:")
        split = final_message[:4050].rfind('\n')
        if split == -1: split = 4050
        await message.reply_text(final_message[:split]+"...", parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)
    else:
        await message.reply_text(final_message, parse_mode=ParseMode.MARKDOWN, reply_markup=main_reply_markup)


# ============================================================
# --- Admin Commands ---
# ============================================================
async def vip_management(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message or not ADMIN_ID or user.id != ADMIN_ID:
        if message: await message.reply_text("Not authorized.", reply_markup=main_reply_markup)
        return
    if message.chat.type != 'private':
        await message.reply_text("Private chat only.")
        return

    args = context.args
    usage = (
        "👑 *Admin VIP*\n\n"
        "`/vip add <user_id> <days>`\n"
        "`/vip remove <user_id>`\n"
        "`/vip list`"
    )

    if not args:
        await message.reply_text(usage, parse_mode=ParseMode.MARKDOWN)
        return

    action = args[0].lower()
    vip_data = load_vip_data()

    if action == 'add':
        if len(args) != 3:
            return await message.reply_text(f"❌ Need 3 args.\n\n{usage}", parse_mode=ParseMode.MARKDOWN)
        try:
            target_str, days_str = args[1], args[2]
            if not target_str.isdigit() or not days_str.isdigit():
                return await message.reply_text("⚠️ User ID and Days must be numbers.")
            target_id = int(target_str)
            days = int(days_str)
            if days <= 0:
                return await message.reply_text("⚠️ Days must be positive.")

            now_utc = datetime.now(timezone.utc)
            start_date = now_utc
            user_info = vip_data.get(target_str, {})
            if not isinstance(user_info, dict): user_info = {}
            is_extending = False

            if target_str in vip_data:
                try:
                    cur_exp_iso = user_info.get('expiry')
                    if cur_exp_iso:
                        cur_exp = datetime.fromisoformat(cur_exp_iso.replace('Z', '+00:00'))
                        if cur_exp > now_utc:
                            start_date = cur_exp
                            is_extending = True
                except (ValueError, TypeError): user_info = {}

            new_expiry = start_date + timedelta(days=days)
            user_info.update({
                'expiry': new_expiry.isoformat(),
                'added_by': user.id,
                'added_on': user_info.get('added_on', now_utc.isoformat()),
                'last_update': now_utc.isoformat()
            })
            vip_data[target_str] = user_info

            if save_vip_data(vip_data):
                action_word = "Extended" if is_extending else "Added"
                expiry_fmt = new_expiry.strftime('%Y-%m-%d %H:%M:%S UTC')
                await message.reply_text(f"✅ VIP {action_word} for `{target_id}`.\nNew Expiry: `{expiry_fmt}`", parse_mode=ParseMode.MARKDOWN)

                try:
                    target_info = f"`{target_id}`"
                    try:
                        chat = await context.bot.get_chat(target_id)
                        names = []
                        if chat.username: names.append(f"@{escape(chat.username)}")
                        elif chat.first_name: names.append(escape(chat.first_name))
                        if names: target_info = f"{' '.join(names)} (`{target_id}`)"
                    except TelegramError: pass

                    admin_name = escape(user.first_name) or f"Admin (`{user.id}`)"
                    dm = (
                        f"🎉 VIP {'updated' if is_extending else 'activated'}!\n\n"
                        f"📊 *Status:* Active VIP ✔️\n"
                        f"🆔 *User:* {target_info}\n"
                        f"📅 *Expires:* `{expiry_fmt}`\n"
                        f"👤 *By:* {admin_name}\n\n"
                        "Enjoy premium features!"
                    )
                    await context.bot.send_message(target_id, dm, parse_mode=ParseMode.MARKDOWN)
                    await message.reply_text(f"✅ User `{target_id}` notified.", parse_mode=ParseMode.MARKDOWN, disable_notification=True)
                except Forbidden:
                    await message.reply_text(f"⚠️ Could not notify `{target_id}` (Blocked).", parse_mode=ParseMode.MARKDOWN, disable_notification=True)
                except TelegramError as e:
                    await message.reply_text(f"⚠️ Notify failed: {escape(str(e))}", parse_mode=ParseMode.MARKDOWN, disable_notification=True)
            else:
                await message.reply_text("❌ Failed to save VIP data.")
        except Exception as e:
            logger.error(f"vip add error: {e}", exc_info=True)
            await message.reply_text(f"Error: {escape(str(e))}")

    elif action == 'remove':
        if len(args) != 2:
            return await message.reply_text(f"❌ Need 2 args.\n\n{usage}", parse_mode=ParseMode.MARKDOWN)
        target_str = args[1]
        if not target_str.isdigit():
            return await message.reply_text("⚠️ User ID must be number.")
        target_id = int(target_str)

        removed_vip = removed_github = removed_schedules = False
        file_del_errors = []
        parts = []

        if target_str in vip_data:
            del vip_data[target_str]
            if save_vip_data(vip_data):
                removed_vip = True
                parts.append(f"✅ Removed VIP: `{target_str}`")
            else:
                parts.append(f"❌ VIP save error for `{target_str}`")
        else:
            parts.append(f"ℹ️ `{target_str}` not in VIP list.")

        github_configs = load_github_configs()
        if target_str in github_configs:
            del github_configs[target_str]
            if save_github_configs(github_configs):
                removed_github = True
                parts.append(f"✅ Removed GitHub config.")
            else:
                parts.append(f"❌ GitHub config save error.")

        schedules_data = load_scheduled_files()
        user_scheds = schedules_data.get(target_str, {})
        if user_scheds:
            names = list(user_scheds.keys())
            paths = [i.get('stored_file_path') for i in user_scheds.values() if i.get('stored_file_path')]
            del schedules_data[target_str]
            if save_scheduled_files(schedules_data):
                removed_schedules = True
                parts.append(f"✅ Removed {len(names)} schedule(s).")
                deleted = 0
                for p in paths:
                    if p and os.path.exists(p):
                        try: os.remove(p); deleted += 1
                        except OSError as e: file_del_errors.append(os.path.basename(p))
                if paths:
                    if not file_del_errors:
                        parts.append(f"✅ Deleted {deleted} stored file(s).")
                    else:
                        parts.append(f"⚠️ Deleted {deleted}, failed: `{escape(', '.join(file_del_errors))}`")
            else:
                parts.append(f"❌ Schedule config save error.")

        await message.reply_text("\n".join(parts) if parts else "No action.", parse_mode=ParseMode.MARKDOWN)

        if removed_vip:
            try:
                notify = "ℹ️ Your VIP has been removed by admin."
                if removed_github or removed_schedules:
                    feats = []
                    if removed_github: feats.append("GitHub config")
                    if removed_schedules: feats.append("schedules")
                    notify += f"\nRemoved: {', '.join(feats)}."
                await context.bot.send_message(target_id, notify)
                await message.reply_text(f"✅ Notified `{target_id}`.", parse_mode=ParseMode.MARKDOWN, disable_notification=True)
            except Forbidden:
                await message.reply_text(f"⚠️ Could not notify (Blocked).", disable_notification=True)
            except TelegramError as e:
                await message.reply_text(f"⚠️ Notify failed: {escape(str(e))}", disable_notification=True)

    elif action == 'list':
        active, inactive, invalid = [], [], []
        now_utc = datetime.now(timezone.utc)
        for uid_str, data in vip_data.items():
            safe = escape(uid_str)
            if not isinstance(data, dict):
                invalid.append(f"ID: `{safe}` | Invalid format")
                continue
            try:
                exp_iso = data.get('expiry')
                if not exp_iso:
                    invalid.append(f"ID: `{safe}` | Missing expiry")
                    continue
                exp_dt = datetime.fromisoformat(exp_iso.replace('Z', '+00:00'))
                exp_fmt = exp_dt.strftime('%Y-%m-%d %H:%M UTC')
                if exp_dt > now_utc:
                    rem = exp_dt - now_utc
                    d = rem.days
                    h, r = divmod(rem.seconds, 3600)
                    m, _ = divmod(r, 60)
                    rs = f"{d}d " if d>0 else ""
                    if h>0: rs += f"{h}h "
                    if d<=0 and h<=0 and m>0: rs += f"{m}m"
                    if not rs.strip(): rs = "<1m"
                    active.append(f"✅ `{safe}` | {exp_fmt} | Rem: `{rs.strip()}`")
                else:
                    inactive.append(f"❌ `{safe}` | Expired: {exp_fmt}")
            except (ValueError, TypeError):
                invalid.append(f"ID: `{safe}` | Invalid date")
            except Exception as e:
                invalid.append(f"ID: `{safe}` | Error: {escape(str(e))}")

        msg = [f"🌟 *VIP List* ({len(active)} Active)\n"]
        if active:
            msg.append("*Active:*")
            msg.extend(active)
        else:
            msg.append("No active VIPs.")
        if inactive:
            msg.append(f"\n*Expired ({len(inactive)}):*")
            msg.extend(inactive)
        if invalid:
            msg.append(f"\n*Invalid ({len(invalid)}):*")
            msg.extend(invalid)
        msg.append(f"\nTotal: {len(vip_data)}")
        final = "\n".join(msg)

        if len(final) > 4096:
            split = final.rfind('\n', 0, 4080)
            if split == -1: split = 4080
            await message.reply_text(final[:split] + "\n...(truncated)", parse_mode=ParseMode.MARKDOWN)
        else:
            await message.reply_text(final, parse_mode=ParseMode.MARKDOWN)
    else:
        await message.reply_text(f"⚠️ Invalid action.\n\n{usage}", parse_mode=ParseMode.MARKDOWN)


async def broadcast(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not user or not message or not ADMIN_ID or user.id != ADMIN_ID:
        if message: await message.reply_text("Not authorized.")
        return
    if message.chat.type != 'private':
        await message.reply_text("Private chat only.")
        return

    msg_to_send = ""
    parse_mode_to_use = None

    replied = message.reply_to_message
    if replied:
        msg_to_send = replied.text or replied.caption or ""
        if replied.text_html or replied.caption_html:
            parse_mode_to_use = ParseMode.HTML
            msg_to_send = replied.text_html or replied.caption_html
        elif replied.text_markdown_v2 or replied.caption_markdown_v2:
            parse_mode_to_use = ParseMode.MARKDOWN_V2
            msg_to_send = replied.text_markdown_v2 or replied.caption_markdown_v2
    else:
        if message.text:
            text_content = message.text
            pattern = rf"^\s*/broadcast(?:@{context.bot.username})?\s+"
            msg_to_send = re.sub(pattern, '', text_content, count=1, flags=re.IGNORECASE | re.DOTALL).strip()
            if message.entities:
                if any(e.type in ['bold','italic','code','pre','text_link','strikethrough','underline','spoiler'] for e in message.entities):
                    parse_mode_to_use = ParseMode.MARKDOWN_V2
                    msg_to_send = message.text_markdown_v2

    if not msg_to_send:
        return await message.reply_text("Usage: `/broadcast <message>` or reply with `/broadcast`.\nUse MarkdownV2/HTML.", parse_mode=ParseMode.MARKDOWN)

    known_users = load_known_users()
    if not known_users:
        return await message.reply_text("No known users.")

    total = len(known_users)
    logger.info(f"Admin {user.id} broadcasting to {total} users.")
    status_msg = None
    try:
        status_msg = await message.reply_text(f"📣 Broadcasting to {total} users...")
    except TelegramError as e:
        logger.error(f"Initial broadcast status failed: {e}")

    success = fail = blocked = other_fail = 0
    start_time = time.time()
    update_freq = max(10, min(100, total // 20 if total >= 200 else 10))
    last_update = time.time()

    user_list = list(known_users)
    to_remove = set()

    for i, uid in enumerate(user_list):
        if uid == ADMIN_ID: continue
        sent = False
        try:
            await context.bot.send_message(
                chat_id=uid, text=msg_to_send,
                parse_mode=parse_mode_to_use,
                disable_web_page_preview=True
            )
            success += 1; sent = True
        except Forbidden:
            blocked += 1; to_remove.add(uid)
        except BadRequest as e:
            es = str(e).lower()
            if any(x in es for x in ["chat not found", "user is deactivated", "bot was kicked", "user not found", "peer_id_invalid", "bot_blocked_by_user"]):
                blocked += 1; to_remove.add(uid)
            else:
                other_fail += 1
        except TelegramError as e:
            other_fail += 1
        except Exception as e:
            other_fail += 1

        if not sent: fail += 1

        current = time.time()
        processed = i + 1
        if status_msg and ((update_freq > 0 and processed % update_freq == 0) or (current - last_update > 10) or processed == total):
            try:
                await context.bot.edit_message_text(
                    chat_id=status_msg.chat_id, message_id=status_msg.message_id,
                    text=f"📣 {processed}/{total}\n✅ {success} | ❌ {fail} (🚫{blocked}, ❓{other_fail})"
                )
                last_update = current
            except TelegramError as e:
                if "not modified" not in str(e):
                    logger.warning(f"Broadcast status update: {e}")
                last_update = current
        await asyncio.sleep(0.05)

    duration = format_time(time.time() - start_time)
    removed = len(to_remove)
    save_status = "N/A"
    if to_remove:
        current_users = load_known_users()
        cleaned = current_users - to_remove
        if save_known_users(cleaned):
            save_status = f"✅ Removed {removed} inactive ({len(cleaned)} remain)"
        else:
            save_status = f"❌ Save FAILED! ({removed} marked)"
    else:
        save_status = f"✅ 0 removed ({total} remain)."

    logger.info(f"Broadcast done. Sent:{success} Fail:{fail} Blocked:{blocked} Other:{other_fail}")

    final_text = (
        f"🏁 Broadcast Complete!\n\n"
        f"✅ Sent: {success}\n"
        f"❌ Failed: {fail}\n"
        f"   🚫 Blocked/Gone: {blocked}\n"
        f"   ❓ Other: {other_fail}\n"
        f"👥 Total: {total}\n"
        f"🧹 Cleanup: {save_status}\n"
        f"⏱️ Duration: {duration}"
    )
    if status_msg:
        try:
            await context.bot.edit_message_text(chat_id=status_msg.chat_id, message_id=status_msg.message_id, text=final_text)
        except TelegramError:
            await message.reply_text(final_text)
    else:
        await message.reply_text(final_text)


# ============================================================
# --- Forward to Admin ---
# ============================================================
async def forward_to_admin(update: Update, context: CallbackContext) -> None:
    user = update.effective_user
    message = update.message
    if not ADMIN_ID or ADMIN_ID == 0: return
    if not user or not message: return
    if message.chat.type != 'private': return
    if user.id == ADMIN_ID: return

    if context.user_data.get('pending_schedule'):
        await message.reply_text("Waiting for JSON *file* for schedule. Send file or /cancel.", reply_markup=main_reply_markup)
        return
    if context.user_data.get('waiting_for_json'):
        await message.reply_text("Waiting for JSON *file* for manual processing. Send file or /cancel.", reply_markup=main_reply_markup)
        return

    add_known_user(user.id)
    try:
        user_info = f"Forwarded from: ID `{user.id}`"
        details = []
        if user.username: details.append(f"@{escape(user.username)}")
        if user.first_name: details.append(escape(user.first_name))
        if user.last_name: details.append(escape(user.last_name))
        if details: user_info += f" ({' '.join(details)})"

        await context.bot.send_message(ADMIN_ID, user_info, parse_mode=ParseMode.MARKDOWN)
        await context.bot.forward_message(chat_id=ADMIN_ID, from_chat_id=message.chat_id, message_id=message.message_id)
        logger.info(f"Forwarded msg {message.message_id} from {user.id} to admin.")
    except Forbidden:
        logger.error(f"Cannot forward to admin {ADMIN_ID} (Blocked).")
    except TelegramError as e:
        logger.error(f"Forward failed: {e}")
    except Exception as e:
        logger.error(f"Forward error: {e}", exc_info=True)


# ============================================================
# --- Error Handler ---
# ============================================================
async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    logger.error(f"Exception: {context.error}", exc_info=context.error)

    if isinstance(update, Update) and update.effective_chat:
        chat_id = update.effective_chat.id
        cleaned = False
        if context.user_data.pop('pending_schedule', None): cleaned = True
        if context.user_data.pop('waiting_for_json', None): cleaned = True
        if cleaned:
            try:
                await context.bot.send_message(
                    chat_id=chat_id,
                    text="⚠️ Internal error. Pending action cancelled. Try again.",
                    reply_markup=main_reply_markup
                )
            except Exception: pass

    if not ADMIN_ID or ADMIN_ID == 0: return

    tb_list = traceback.format_exception(None, context.error, context.error.__traceback__)
    tb_string = "".join(tb_list)

    try:
        update_str = "N/A"
        if isinstance(update, Update):
            try:
                ud = update.to_dict()
                if 'message' in ud and ud['message']:
                    m = ud['message']
                    simplified = {
                        'update_id': ud.get('update_id'),
                        'message': {
                            'message_id': m.get('message_id'),
                            'chat_id': m.get('chat', {}).get('id'),
                            'from_user_id': m.get('from_user', {}).get('id'),
                            'type': 'doc' if 'document' in m else ('text' if 'text' in m else 'other')
                        }
                    }
                    update_str = json.dumps(simplified, indent=1, ensure_ascii=False, default=str)
                else:
                    update_str = json.dumps(ud, indent=1, ensure_ascii=False, default=str, skipkeys=True)
            except Exception:
                update_str = str(update)

        from pprint import pformat
        ctx_info = {
            "args": str(context.args) if hasattr(context, 'args') else 'N/A',
            "user_data": pformat(context.user_data, width=80, depth=2)[:300],
            "chat_data": pformat(context.chat_data, width=80, depth=2)[:300],
        }
        context_str = json.dumps(ctx_info, indent=1, default=str)

        max_tb = 3000; max_up = 500; max_ctx = 300
        error_esc = escape(str(context.error))
        error_type_esc = escape(type(context.error).__name__)
        update_short = escape(update_str[:max_up] + ('...' if len(update_str) > max_up else ''))
        context_short = escape(context_str[:max_ctx] + ('...' if len(context_str) > max_ctx else ''))
        tb_short = escape(tb_string[-max_tb:])

        error_message = (
            f"⚠️ <b>Bot Error</b> ⚠️\n\n"
            f"<b>Error:</b>\n<pre>{error_esc}</pre>\n"
            f"<b>Type:</b> <pre>{error_type_esc}</pre>\n\n"
            f"<b>Update:</b>\n<pre>{update_short}</pre>\n\n"
            f"<b>Context:</b>\n<pre>{context_short}</pre>\n\n"
            f"<b>Traceback (end):</b>\n<pre>{tb_short}</pre>"
        )

        if len(error_message) > 4096:
            for i in range(0, len(error_message), 4096):
                await context.bot.send_message(ADMIN_ID, error_message[i:i+4096], parse_mode=ParseMode.HTML)
                await asyncio.sleep(0.5)
        else:
            await context.bot.send_message(ADMIN_ID, error_message, parse_mode=ParseMode.HTML)

    except Forbidden:
        logger.critical(f"Cannot send error to admin {ADMIN_ID} (Blocked).")
    except Exception as e:
        logger.critical(f"Failed to send error notification: {e}", exc_info=True)


# ============================================================
# --- Background Scheduler ---
# ============================================================
async def run_scheduled_file_processor(application: Application) -> None:
    bot = application.bot
    logger.info(f"Scheduler started. Check interval: {AUTO_PROCESS_CHECK_INTERVAL}s")
    await asyncio.sleep(15)

    while True:
        try:
            now_utc = datetime.now(timezone.utc)
            schedules = load_scheduled_files()
            if not schedules:
                await asyncio.sleep(AUTO_PROCESS_CHECK_INTERVAL)
                continue

            tasks_to_run = []
            github_configs = load_github_configs()

            for user_id_str in list(schedules.keys()):
                user_schedules = schedules.get(user_id_str)
                if not isinstance(user_schedules, dict): continue
                try:
                    user_id = int(user_id_str)
                except ValueError: continue

                if not is_user_vip(user_id):
                    continue

                user_github_config = github_configs.get(user_id_str)

                for schedule_name in list(user_schedules.keys()):
                    info = user_schedules.get(schedule_name)
                    if not isinstance(info, dict): continue
                    next_iso = info.get('next_run_time_iso')
                    stored_path = info.get('stored_file_path')
                    interval_s = info.get('interval_seconds')

                    if not next_iso or not stored_path or not interval_s:
                        logger.warning(f"Scheduler: invalid schedule '{schedule_name}' user {user_id}")
                        continue
                    try:
                        next_dt = datetime.fromisoformat(next_iso.replace('Z', '+00:00'))
                    except (ValueError, TypeError):
                        continue

                    if next_dt <= now_utc:
                        if os.path.exists(stored_path):
                            tasks_to_run.append(process_single_schedule(bot, user_id, schedule_name, info, user_github_config))
                        else:
                            logger.error(f"Scheduler: file missing for '{schedule_name}' user {user_id}")
                            try:
                                await bot.send_message(
                                    user_id,
                                    f"⚠️ Scheduled task `'{escape(info.get('user_schedule_name', schedule_name))}'` skipped: file missing. Use `/setfile` again.",
                                    parse_mode=ParseMode.MARKDOWN
                                )
                            except Exception: pass

            if tasks_to_run:
                logger.info(f"Scheduler: running {len(tasks_to_run)} tasks.")
                results = await asyncio.gather(*tasks_to_run, return_exceptions=True)

                current_schedules = load_scheduled_files()
                made_changes = False
                for result in results:
                    if isinstance(result, tuple) and len(result) == 3:
                        res_user_str, res_name, _ = result
                        try:
                            if res_user_str in current_schedules and res_name in current_schedules[res_user_str]:
                                info = current_schedules[res_user_str][res_name]
                                interval_s = info.get('interval_seconds')
                                if interval_s and isinstance(interval_s, int) and interval_s > 0:
                                    last_run = datetime.now(timezone.utc)
                                    next_run = last_run + timedelta(seconds=interval_s)
                                    current_schedules[res_user_str][res_name]['last_run_time_iso'] = last_run.isoformat()
                                    current_schedules[res_user_str][res_name]['next_run_time_iso'] = next_run.isoformat()
                                    made_changes = True
                        except Exception as ue:
                            logger.error(f"Scheduler: update error: {ue}")
                    elif isinstance(result, Exception):
                        logger.error(f"Scheduler: task error: {result}", exc_info=result)

                if made_changes:
                    if not save_scheduled_files(current_schedules):
                        logger.error("Scheduler: FAILED to save updated times!")

        except Exception as loop_err:
            logger.critical(f"Scheduler loop error: {loop_err}", exc_info=True)
            await asyncio.sleep(60)

        await asyncio.sleep(AUTO_PROCESS_CHECK_INTERVAL)


async def process_single_schedule(bot, user_id: int, schedule_name: str, schedule_info: dict, github_config) -> tuple:
    user_id_str = str(user_id)
    stored_file_path = schedule_info.get('stored_file_path')
    user_display_name = schedule_info.get('user_schedule_name', schedule_name)
    github_upload_status = False

    log_prefix = f"AutoProcess {user_id}/{schedule_name}:"
    logger.info(f"{log_prefix} Starting.")

    notify_parts = [f"⚙️ Auto-processing started for `'{escape(user_display_name)}'`..."]
    status_msg = None
    try:
        status_msg = await bot.send_message(user_id, notify_parts[0], parse_mode=ParseMode.MARKDOWN)
    except Exception as e:
        logger.error(f"{log_prefix} Initial DM failed: {e}")

    run_timestamp = int(time.time())
    temp_dir = os.path.join(TEMP_DIR, f"auto_{user_id}_{schedule_name}_{run_timestamp}")
    cleanup_paths = [temp_dir]
    jwt_path_for_upload = None
    final_success = False

    try:
        if not stored_file_path or not os.path.exists(stored_file_path):
            raise FileNotFoundError(f"Stored file missing: {stored_file_path}")

        await update_schedule_status(bot, status_msg, notify_parts, "Reading stored file...")

        with open(stored_file_path, 'r', encoding='utf-8') as f:
            try:
                accounts_data = json.load(f)
                if not isinstance(accounts_data, list):
                    raise ValueError("Must be JSON list.")
                if accounts_data and not all(isinstance(x, dict) for x in accounts_data):
                    raise ValueError("All items must be objects.")
            except json.JSONDecodeError as e:
                raise ValueError(f"Invalid JSON: {e.msg} (line {e.lineno})")

        total = len(accounts_data)
        if total == 0:
            await update_schedule_status(bot, status_msg, notify_parts, "✅ Finished: File empty.", is_final=True)
            return user_id_str, schedule_name, True

        await update_schedule_status(bot, status_msg, notify_parts, f"Processing {total} accounts...")
        start_time = time.time()
        results_by_index = {}
        successful = 0
        lost = 0
        errors_summary = defaultdict(int)
        processed = 0

        semaphore = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)
        async with aiohttp.ClientSession() as session:
            tasks = [process_account(session, acc, semaphore, idx) for idx, acc in enumerate(accounts_data)]
            for future in asyncio.as_completed(tasks):
                freq = max(5, min(50, total // 10))
                if status_msg and (processed + 1) % freq == 0:
                    pct = ((processed + 1) / total) * 100
                    await update_schedule_status(bot, status_msg, notify_parts, f"Processing... {processed+1}/{total} ({pct:.0f}%)")
                try:
                    idx, token, region, working, lost_acc, err = await future
                    processed += 1
                    results_by_index[idx] = {'token': token, 'region': region, 'working_acc': working, 'lost_acc': lost_acc, 'error_reason': err}
                    if token and working: successful += 1
                    elif lost_acc:
                        lost += 1
                        errors_summary[lost_acc.get('error_reason', 'Unknown').split(':')[0].strip()] += 1
                except Exception as te:
                    processed += 1
                    logger.error(f"{log_prefix} Task error: {te}")
                    errors_summary["Internal error"] += 1

        sorted_results = [results_by_index.get(i, {'token': None, 'region': None, 'working_acc': None, 'lost_acc': {'uid':'?','password':'?','error_reason':'Missing'}, 'error_reason': 'Missing'}) for i in range(total)]

        successful_tokens = []
        working_accounts = []
        lost_accounts = []
        for r in sorted_results:
            if r.get('token') and r.get('working_acc'):
                successful_tokens.append({'token': r['token'], 'region': r.get('region')})
                working_accounts.append(r['working_acc'])
            elif r.get('lost_acc'):
                lost_accounts.append(r['lost_acc'])

        proc_time = time.time() - start_time
        logger.info(f"{log_prefix} done in {proc_time:.2f}s. Success:{len(successful_tokens)} Fail:{len(lost_accounts)}")
        notify_parts.append(f"📊 {len(successful_tokens)} tokens, {len(lost_accounts)} failures.")
        if errors_summary:
            top = sorted(errors_summary.items(), key=lambda x: x[1], reverse=True)[:2]
            notify_parts.append(f"   Top errors: " + "; ".join(f"`{escape(m)}` ({c})" for m, c in top))

        if successful_tokens:
            await update_schedule_status(bot, status_msg, notify_parts, "Preparing upload...")
            os.makedirs(temp_dir, exist_ok=True)
            jwt_path_for_upload = os.path.join(temp_dir, 'jwt_token_auto.json')
            tokens_only = [{"token": e["token"]} for e in successful_tokens if e.get("token")]
            if tokens_only:
                if not save_json_data(jwt_path_for_upload, tokens_only):
                    jwt_path_for_upload = None
                    raise IOError("Failed to save temp token file.")
            else:
                jwt_path_for_upload = None
                notify_parts.append("ℹ️ No valid tokens.")
                github_upload_status = True
        else:
            notify_parts.append("ℹ️ No tokens generated, skipping upload.")
            github_upload_status = True

        if jwt_path_for_upload and github_config and isinstance(github_config, dict):
            await update_schedule_status(bot, status_msg, notify_parts, "Uploading to GitHub...")
            upload_success = await upload_to_github_background(bot, user_id, jwt_path_for_upload, github_config)
            github_upload_status = upload_success
        elif jwt_path_for_upload:
            notify_parts.append("ℹ️ GitHub skipped (no config).")
            await update_schedule_status(bot, status_msg, notify_parts, "Skipped GitHub.")
            github_upload_status = True

        final_line = "✅ Completed."
        if jwt_path_for_upload and github_config and not github_upload_status:
            final_line = "⚠️ Completed, but GitHub upload failed."
        await update_schedule_status(bot, status_msg, notify_parts, final_line, is_final=True)
        final_success = github_upload_status or (not jwt_path_for_upload)

    except Exception as e:
        logger.error(f"{log_prefix} FAILED: {e}", exc_info=True)
        final_success = False
        try:
            err_msg = f"❌ FAILED: `'{escape(user_display_name)}'` error:\n`{escape(str(e))}`"
            if status_msg:
                await update_schedule_status(bot, status_msg, notify_parts, err_msg, is_final=True)
            else:
                await bot.send_message(user_id, err_msg, parse_mode=ParseMode.MARKDOWN)
        except Exception as ne:
            logger.error(f"{log_prefix} user notify failed: {ne}")
    finally:
        for p in cleanup_paths:
            if os.path.exists(p):
                try:
                    if os.path.isdir(p): shutil.rmtree(p)
                    else: os.remove(p)
                except OSError as e:
                    logger.warning(f"{log_prefix} cleanup {p} failed: {e}")

    return user_id_str, schedule_name, final_success


async def update_schedule_status(bot, status_msg_obj, notify_parts: list, new_status: str, keep_last=True, is_final=False):
    if not status_msg_obj: return
    if keep_last and len(notify_parts) > 1:
        notify_parts[-1] = new_status
    else:
        notify_parts.append(new_status)
    max_lines = 7
    if len(notify_parts) > max_lines:
        notify_parts = [notify_parts[0]] + notify_parts[-(max_lines-1):]
        if notify_parts[1] != "...": notify_parts.insert(1, "...")
    text = "\n".join(notify_parts)
    try:
        await bot.edit_message_text(
            chat_id=status_msg_obj.chat_id, message_id=status_msg_obj.message_id,
            text=text[:4096], parse_mode=ParseMode.MARKDOWN
        )
    except TelegramError as e:
        if "not modified" not in str(e) and "not found" not in str(e).lower():
            logger.warning(f"Status edit failed: {e}")
        if "not found" in str(e).lower():
            status_msg_obj = None


# ============================================================
# --- Main ---
# ============================================================
async def main() -> None:
    print("\n--- Initializing Bot (NEW SOURCE — Capture MajorLogin) ---")

    if not TOKEN or ":" not in TOKEN or len(TOKEN.split(':')) != 2:
        print("\nFATAL: Invalid TELEGRAM_BOT_TOKEN!")
        exit(1)

    try:
        os.makedirs(DATA_DIR, exist_ok=True)
        os.makedirs(TEMP_DIR, exist_ok=True)
        os.makedirs(SCHEDULED_FILES_DATA_DIR, exist_ok=True)
        logger.info(f"Data: {DATA_DIR}")
        logger.info(f"Temp: {TEMP_DIR}")
        logger.info(f"Scheduled: {SCHEDULED_FILES_DATA_DIR}")
    except OSError as e:
        print(f"FATAL: Cannot create directories: {e}")
        exit(1)

    application = (
        Application.builder().token(TOKEN)
        .concurrent_updates(True)
        .read_timeout(30).write_timeout(30).connect_timeout(30)
        .pool_timeout(60).get_updates_read_timeout(40).get_updates_pool_timeout(70)
        .build()
    )

    private_chat_filter = filters.ChatType.PRIVATE

    application.add_handler(CommandHandler("start", start, filters=private_chat_filter))
    application.add_handler(CommandHandler("help", help_command, filters=private_chat_filter))
    application.add_handler(MessageHandler(filters.Regex(f"^{re.escape(COMMAND_BUTTONS_LAYOUT[2][1])}$") & private_chat_filter, help_command))

    application.add_handler(CommandHandler("vipstatus", vip_status_command, filters=private_chat_filter))
    application.add_handler(MessageHandler(filters.Regex(f"^{re.escape(COMMAND_BUTTONS_LAYOUT[0][1])}$") & private_chat_filter, vip_status_command))
    application.add_handler(CommandHandler("vipshop", vip_shop_command, filters=private_chat_filter))
    application.add_handler(MessageHandler(filters.Regex(f"^{re.escape(COMMAND_BUTTONS_LAYOUT[1][0])}$") & private_chat_filter, vip_shop_command))

    application.add_handler(CommandHandler("setgithub", set_github_direct, filters=private_chat_filter))
    application.add_handler(CommandHandler("mygithub", my_github_config, filters=private_chat_filter))
    application.add_handler(MessageHandler(filters.Regex(f"^{re.escape(COMMAND_BUTTONS_LAYOUT[1][1])}$") & private_chat_filter, my_github_config))

    application.add_handler(CommandHandler("setfile", set_scheduled_file_start, filters=private_chat_filter))
    application.add_handler(CommandHandler("removefile", remove_scheduled_file, filters=private_chat_filter))
    application.add_handler(CommandHandler("scheduledfiles", list_scheduled_files, filters=private_chat_filter))
    application.add_handler(MessageHandler(filters.Regex(f"^{re.escape(COMMAND_BUTTONS_LAYOUT[2][0])}$") & private_chat_filter, list_scheduled_files))

    application.add_handler(MessageHandler(filters.Text(COMMAND_BUTTONS_LAYOUT[0][0]) & private_chat_filter, handle_document))
    application.add_handler(MessageHandler(
        (filters.Document.MimeType('application/json') | filters.Document.FileExtension('json')) & private_chat_filter,
        handle_document
    ))

    application.add_handler(CommandHandler("cancel", cancel, filters=private_chat_filter))
    application.add_handler(MessageHandler(filters.Regex(f"^{re.escape(COMMAND_BUTTONS_LAYOUT[3][0])}$") & private_chat_filter, cancel))

    if ADMIN_ID and ADMIN_ID != 0:
        admin_filter = filters.User(user_id=ADMIN_ID) & private_chat_filter
        application.add_handler(CommandHandler("vip", vip_management, filters=admin_filter))
        application.add_handler(CommandHandler("broadcast", broadcast, filters=admin_filter))
        logger.info(f"Admin commands enabled for {ADMIN_ID}.")

    if ADMIN_ID and ADMIN_ID != 0:
        known_button_texts = {btn for row in COMMAND_BUTTONS_LAYOUT for btn in row}
        forwarding_filters = (
            private_chat_filter &
            ~filters.User(user_id=ADMIN_ID) &
            ~filters.COMMAND &
            ~filters.Text(known_button_texts) &
            ~(filters.Document.MimeType('application/json') | filters.Document.FileExtension('json')) &
            (filters.TEXT | filters.PHOTO | filters.Sticker.ALL | filters.VIDEO | filters.VIDEO_NOTE | filters.VOICE | filters.AUDIO | filters.Document.ALL) &
            ~filters.UpdateType.EDITED_MESSAGE
        )
        application.add_handler(MessageHandler(forwarding_filters, forward_to_admin))

    application.add_error_handler(error_handler)

    logger.info("Bot initializing...")
    print("\n" + "="*60)
    print(" 🚀 JWT Token Bot (NEW SOURCE — Capture MajorLogin) starting...")

    try:
        await application.initialize()
        bot_info = await application.bot.get_me()
        print(f" ✔️ Bot: @{bot_info.username} (ID: {bot_info.id})")
        print(f" ✔️ Admin: {ADMIN_ID if (ADMIN_ID and ADMIN_ID != 0) else 'Disabled'}")
        print(f" ✔️ Source: Capture MajorLogin (AES key 4>!?DMF*4U+:T$.4)")
        print(f" ✔️ Scheduler interval: {AUTO_PROCESS_CHECK_INTERVAL}s")

        scheduler_task = asyncio.create_task(run_scheduled_file_processor(application))
        logger.info("Scheduler task created.")

        await application.start()
        await application.updater.start_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=True)
        print("\n Bot is polling. Press Ctrl+C to stop.")
        print("="*60 + "\n")

        await scheduler_task

    except (TelegramError, ConnectionError) as e:
        print(f"\nFATAL: Telegram/Connection error: {e}")
        logger.critical(f"Init failed: {e}", exc_info=True)
        exit(1)
    except asyncio.CancelledError:
        logger.info("Cancelled.")
    except Exception as e:
        print(f"\nFATAL: {e}")
        logger.critical(f"Unhandled: {e}", exc_info=True)
        exit(1)
    finally:
        if 'application' in locals() and application.running:
            logger.info("Shutting down...")
            await application.stop()
            await application.shutdown()
        if 'scheduler_task' in locals() and not scheduler_task.done():
            scheduler_task.cancel()
            try: await scheduler_task
            except asyncio.CancelledError: pass
            except Exception as e: logger.error(f"Scheduler cancel error: {e}")
        logger.info("Shutdown complete.")


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n-- Stopped by Ctrl+C --")
    except Exception as e:
        print(f"\n💥 Critical error: {e}")
        logger.critical(f"Critical: {e}", exc_info=True)
