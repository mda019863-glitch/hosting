import ast
import base64
import urllib.request
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import importlib.util
import os
import re
import json
import time
import asyncio
import sys
import signal
import shutil
import secrets
import difflib
import traceback
import subprocess
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional

from telegram import (
    CopyTextButton,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    ReplyKeyboardMarkup,
    Update,
)
from telegram import Bot
from telegram.ext import (
    Application,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    TypeHandler,
    ContextTypes,
    filters,
)

# ================= কনফিগারেশন =================
# টোকেন ও অ্যাডমিন আইডি কোডে লেখা হবে না, এনভায়রনমেন্ট ভেরিয়েবল থেকে আসবে।
BOT_TOKEN = os.environ.get("BOT_TOKEN", "9091365782:AAHkMpAX1x1P6F-YRhI-kzAO2G2HR1RYRVY")
if not BOT_TOKEN:
    raise SystemExit('❌ BOT_TOKEN সেট করা নেই। আগে: export BOT_TOKEN="তোমার_টোকেন"')

ADMIN_ID = int(os.environ.get("ADMIN_ID", "7869514350"))
PAYMENT_INFO = os.environ.get("PAYMENT_INFO", "bKash/Nagad: 01XXXXXXXXX")
SUPPORT_CONTACT = os.environ.get("SUPPORT_CONTACT", "@your_support")

BASE_DIR = Path("bot_data").resolve()  # পূর্ণ পাথ
UPLOAD_DIR = BASE_DIR / "uploads"
DB_FILE = BASE_DIR / "db.json"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

# ফ্রি প্যানেলের ডিফল্ট মান; অ্যাডমিন সেটিংসে বদলানো যায়।
TRIAL_HOURS = 12
TRIAL_BOTS = 1
# ডিফল্ট প্যাকেজ; ডেটাবেসে "plans" না থাকলে এগুলো ব্যবহার হয়।
DEFAULT_PLANS = {
    "basic": {"name": "বেসিক প্যানেল", "price": 50, "days": 30, "bots": 1},
    "pro": {"name": "প্রো প্যানেল", "price": 100, "days": 30, "bots": 3},
    "premium": {"name": "প্রিমিয়াম প্যানেল", "price": 200, "days": 30, "bots": 5},
}
MAX_CODE_SHOW = 3500

# লাইভ টাইমার: কত সেকেন্ড পরপর মেসেজ আপডেট হবে, আর কতক্ষণ পর্যন্ত চলবে
LIVE_INTERVAL = 60
LIVE_MAX_AGE = 3600

TOKEN_RE = re.compile(r"\d+:[A-Za-z0-9_-]{30,}")
TOKEN_LINE_RE = r"^(\s*[A-Za-z_]*TOKEN[A-Za-z_]*\s*=\s*).*$"

# ইউজারের কোডে আমাদের বটের টোকেন না পৌঁছায়, তাই আলাদা ছোট এনভায়রনমেন্ট
SECRET_KEYS = {"BOT_TOKEN", "ADMIN_ID", "PAYMENT_INFO", "SUPPORT_CONTACT"}
SAFE_ENV = {
    k: v for k, v in os.environ.items()
    if k not in SECRET_KEYS and "TOKEN" not in k.upper()
}
SAFE_ENV["PYTHONUNBUFFERED"] = "1"

# বট থেকেই নিজের কোড আপডেট করার জন্য
SELF_PATH = Path(__file__).resolve()
SELF_BACKUP = SELF_PATH.with_name(SELF_PATH.name + ".bak")
SELF_NEW = SELF_PATH.with_name(SELF_PATH.stem + "_new.py")
RESTART_FLAG = BASE_DIR / "restarted.flag"
restart_requested = False

# GitHub-এ আপডেট পাঠানোর সেটিংস (হোস্টিংয়ের Environment Variables থেকে আসে)
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")
GITHUB_REPO = os.environ.get("GITHUB_REPO", "mda019863-glitch/hosting")
GITHUB_BRANCH = os.environ.get("GITHUB_BRANCH", "main")
GITHUB_FILE = os.environ.get("GITHUB_FILE", "hosting_bot.py")

# চলমান প্রসেস: কী = "uid:bid"
processes: dict = {}

# লাইভ টাইমার দেখানো মেসেজ: uid -> {"chat", "msg", "bid", "ts"}
live: dict = {}

# প্রতি চ্যাটে বটের শেষ স্ক্রিন: chat_id -> message_id
screen: dict = {}
# নিচের মেনু কিবোর্ড বহনকারী মেসেজ: chat_id -> message_id
menu_msg: dict = {}


# ================= ডেটাবেস হেল্পার =================
def load_db() -> dict:
    if DB_FILE.exists():
        return json.loads(DB_FILE.read_text(encoding="utf-8"))
    return {"users": {}}


def save_db(db: dict) -> None:
    DB_FILE.parent.mkdir(parents=True, exist_ok=True)  # ফোল্ডার মুছে গেলে আবার বানাবে
    DB_FILE.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")


def get_plans(db: dict) -> dict:
    """ডেটাবেসের প্যাকেজ তালিকা; আগে থেকে না থাকলে ডিফল্ট প্যাকেজ কপি করে সেট হয়।"""
    if "plans" not in db:
        db["plans"] = {k: dict(v) for k, v in DEFAULT_PLANS.items()}
    return db["plans"]


def plan_bots(plan: dict) -> int:
    """প্যাকেজে কয়টি বট হোস্ট করা যাবে; পুরোনো প্যাকেজে সেট না থাকলে ১।"""
    return int(plan.get("bots", 1))


def get_config(db: dict) -> dict:
    """অ্যাডমিন সেটিংস (ডিপোজিট/উইথড্র সীমা, উইথড্র চালু-বন্ধ, জয়েন চ্যানেল, ফ্রি প্যানেল)।"""
    cfg = db.setdefault("config", {})
    cfg.setdefault("deposit_min", 50)
    cfg.setdefault("icons", {})  # বাটনের লেখা -> প্রিমিয়াম ইমোজি আইডি
    cfg.setdefault("deposit_enabled", True)
    cfg.setdefault("pay_numbers", {})  # মেথড -> নাম্বার
    cfg.setdefault("withdraw_enabled", True)
    cfg.setdefault("withdraw_min", 100)
    cfg.setdefault("required_channel", None)
    cfg.setdefault("ref_bonus", 20)
    cfg.setdefault("ref_percent", 5)
    cfg.setdefault("support_id", None)
    cfg.setdefault("trial_enabled", True)
    cfg.setdefault("trial_hours", TRIAL_HOURS)
    cfg.setdefault("trial_bots", TRIAL_BOTS)
    return cfg


HISTORY_LABELS = {"deposit": "ডিপোজিট", "withdraw": "উইথড্র", "referral": "রেফারেল"}


def now_str() -> str:
    return datetime.now().strftime("%d-%m-%Y %H:%M")


def get_admin_id() -> int:
    """ডেটাবেসে সেট করা অ্যাডমিন আইডি আগে নেয়, না থাকলে এনভায়রনমেন্টের আইডি।"""
    db = load_db()
    return int(db.get("config", {}).get("admin_id", ADMIN_ID))


def get_user(db: dict, uid: int) -> dict:
    u = db["users"].setdefault(str(uid), {"balance": 0, "plan": None, "expiry": None})
    u.setdefault("trial_used", False)
    u.setdefault("history", [])
    u.setdefault("verified_channel", None)
    u.setdefault("bots", {})  # bid -> বটের তথ্য
    return u


def plan_active(user: dict) -> bool:
    if not user.get("plan") or not user.get("expiry"):
        return False
    return datetime.fromisoformat(user["expiry"]) > datetime.now()


def plan_expired(user: dict) -> bool:
    """প্যানেল একসময় ছিল, কিন্তু এখন মেয়াদ শেষ।"""
    return bool(user.get("plan")) and not plan_active(user)


def has_access(uid: int, user: dict) -> bool:
    """অ্যাডমিন সবসময় পারবে; অন্যদের সক্রিয় প্যানেল লাগবে।"""
    return uid == get_admin_id() or plan_active(user)


def plan_name(user: dict) -> str:
    if user.get("plan") == "trial":
        return "ফ্রি প্যানেল"
    key = user.get("plan")
    if key:
        plans = get_plans(load_db())
        if key in plans:
            return plans[key]["name"]
        return "মুছে ফেলা প্যাকেজ"
    return "নেই"


def bot_limit(user: dict) -> int:
    """ইউজারের বর্তমান প্যানেল অনুযায়ী সর্বোচ্চ কয়টি বট; প্যানেল না থাকলে ০।"""
    if not plan_active(user):
        return 0
    db = load_db()
    if user.get("plan") == "trial":
        return int(get_config(db)["trial_bots"])
    plan = get_plans(db).get(user.get("plan"))
    return plan_bots(plan) if plan else 0


# ================= মেয়াদ ও টাইমার লেখা =================
BN_DIGITS = str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯")


def bn(n) -> str:
    return str(n).translate(BN_DIGITS)


def time_left_text(user: dict) -> str:
    """মেয়াদের বাকি সময়: যেমন '২৯ দিন ২৩ ঘন্টা ৫৯ মিনিট'।"""
    left = datetime.fromisoformat(user["expiry"]) - datetime.now()
    total_min = max(0, int(left.total_seconds() // 60))
    days, rem = divmod(total_min, 1440)
    hours, minutes = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{bn(days)} দিন")
    if days or hours:
        parts.append(f"{bn(hours)} ঘন্টা")
    parts.append(f"{bn(minutes)} মিনিট")
    return " ".join(parts)


def timer_line(uid: int, user: dict) -> str:
    """মেসেজের একদম উপরে যে লাইভ টাইমার লাইন দেখায়।"""
    if uid == get_admin_id():
        return "👑 অ্যাডমিন — সীমাহীন"
    if plan_active(user):
        return f"⏳ {plan_name(user)} — বাকি: {time_left_text(user)}"
    if plan_expired(user):
        return "⏰ প্যানেলের মেয়াদ শেষ"
    return "❌ কোনো প্যানেল নেই"


def expired_text() -> str:
    return (
        "⏰ আপনার হোস্টিং প্যানেলের মেয়াদ শেষ হয়ে গেছে।\n\n"
        "📦 হোস্টিং প্ল্যান থেকে আবার নতুন একটি প্যানেল কিনুন, তারপর বট আবার চালু করুন।"
    )


def no_panel_text(user: dict) -> str:
    if plan_expired(user):
        return expired_text()
    return "❌ আপনার কোনো প্যানেল নেই। 📦 হোস্টিং প্ল্যান থেকে প্যানেল কিনুন বা ফ্রি প্যানেল নিন।"


# ================= লাইভ টাইমার (মেসেজ নিজে নিজে আপডেট হয়) =================
def set_live(uid: int, chat_id: int, msg_id: int, bid: Optional[str]) -> None:
    live[uid] = {"chat": chat_id, "msg": msg_id, "bid": bid, "ts": time.time()}


def clear_live(uid: int, msg_id: Optional[int] = None) -> None:
    cur = live.get(uid)
    if cur and (msg_id is None or cur["msg"] == msg_id):
        live.pop(uid, None)


def render_live(uid: int, bid: Optional[str]):
    """লাইভ মেসেজে এখন যা দেখাবে (টেক্সট, বাটন)।"""
    if bid and bid in get_user(load_db(), uid)["bots"]:
        return bot_info_text(uid, bid), host_panel_markup(uid, bid)
    return bots_list_text(uid), bots_list_markup(uid)


async def refresh_live(app, uid: int) -> None:
    cur = live.get(uid)
    if not cur:
        return
    if time.time() - cur["ts"] > LIVE_MAX_AGE:
        live.pop(uid, None)
        return
    try:
        text, markup = render_live(uid, cur["bid"])
        await app.bot.edit_message_text(
            text, chat_id=cur["chat"], message_id=cur["msg"], reply_markup=markup
        )
    except Exception as e:
        if "not modified" not in str(e).lower():
            live.pop(uid, None)


async def live_refresher(app: Application):
    """প্রতি ১ মিনিটে লাইভ মেসেজগুলোর টাইমার নতুন করে বসায়।"""
    while True:
        await asyncio.sleep(LIVE_INTERVAL)
        for uid in list(live.keys()):
            await refresh_live(app, uid)
            await asyncio.sleep(0.05)


# ================= বট স্টোরেজ (একাধিক বট প্রতি ইউজারের) =================
def new_bid() -> str:
    return secrets.token_hex(3)


def pkey(uid: int, bid: str) -> str:
    return f"{uid}:{bid}"


def bot_dir(uid: int, bid: str) -> Path:
    return UPLOAD_DIR / str(uid) / bid


def script_path(uid: int, bid: str) -> Path:
    return bot_dir(uid, bid) / "main.py"


def get_bot(db: dict, uid: int, bid: str) -> Optional[dict]:
    return get_user(db, uid)["bots"].get(bid)


def bot_title(bot: dict) -> str:
    return bot.get("name") or "বট"


def set_bot(uid: int, bid: str, **fields) -> None:
    db = load_db()
    bot = get_user(db, uid)["bots"].get(bid)
    if bot is not None:
        bot.update(fields)
        save_db(db)


def add_bot(uid: int, name: str) -> str:
    db = load_db()
    bid = new_bid()
    get_user(db, uid)["bots"][bid] = {
        "name": name,
        "created": now_str(),
        "running": False,
        "pid": None,
        "blocked": False,
        "username": None,
    }
    save_db(db)
    bot_dir(uid, bid).mkdir(parents=True, exist_ok=True)
    return bid


def delete_bot(uid: int, bid: str) -> str:
    stop_proc(uid, bid)
    shutil.rmtree(bot_dir(uid, bid), ignore_errors=True)
    db = load_db()
    bot = get_user(db, uid)["bots"].pop(bid, {})
    save_db(db)
    return bot_title(bot)


def can_add_bot(uid: int) -> bool:
    if uid == get_admin_id():
        return True
    user = get_user(load_db(), uid)
    return len(user["bots"]) < bot_limit(user)


def bot_limit_text(uid: int) -> str:
    user = get_user(load_db(), uid)
    if not plan_active(user):
        return no_panel_text(user)
    return f"❌ তোমার প্যানেলে সর্বোচ্চ {bot_limit(user)}টি বট হোস্ট করা যাবে। বেশি বট লাগলে বড় প্যানেল নাও।"


def all_bots() -> list:
    """সব ইউজারের সব বট: [(uid, bid, bot, চলছে কি না)]"""
    out = []
    for uid_str, u in load_db()["users"].items():
        for bid, bot in u.get("bots", {}).items():
            out.append((int(uid_str), bid, bot, is_running(int(uid_str), bid)))
    return out


# ================= হোস্ট প্রসেস =================
def is_running(uid: int, bid: str) -> bool:
    proc = processes.get(pkey(uid, bid))
    return proc is not None and proc.poll() is None


def kill_stale(uid: int, bid: str) -> None:
    """আগের রিস্টার্টের পর বেঁচে থাকা পুরোনো প্রসেস বন্ধ করে।"""
    db = load_db()
    bot = get_user(db, uid)["bots"].get(bid)
    if not bot:
        return
    if bot.get("pid"):
        try:
            os.kill(bot["pid"], signal.SIGTERM)
        except Exception:
            pass
    bot["pid"] = None
    save_db(db)


def start_proc(uid: int, bid: str):
    """বট চালু করে (সফল কি না, বার্তা) ফেরত দেয়।"""
    if not script_path(uid, bid).exists():
        return False, "কোনো কোড নেই।"
    if is_running(uid, bid):
        return True, "বট ইতিমধ্যে চলছে।"
    kill_stale(uid, bid)
    d = bot_dir(uid, bid)
    try:
        with open(d / "output.log", "a", encoding="utf-8") as log_file:
            proc = subprocess.Popen(
                [sys.executable, "main.py"],
                cwd=d,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=SAFE_ENV,
            )
    except Exception as e:
        return False, f"বট চালু করা যায়নি: {e}"
    processes[pkey(uid, bid)] = proc
    set_bot(uid, bid, running=True, pid=proc.pid)
    return True, "চালু হয়েছে।"


def stop_proc(uid: int, bid: str) -> None:
    proc = processes.pop(pkey(uid, bid), None)
    if proc and proc.poll() is None:
        proc.terminate()
    kill_stale(uid, bid)
    set_bot(uid, bid, running=False)


def read_log_tail(uid: int, bid: str, max_chars: int = 2500) -> str:
    log_path = bot_dir(uid, bid) / "output.log"
    if not log_path.exists():
        return "(কোনো লগ নেই)"
    text = log_path.read_text(encoding="utf-8", errors="replace")
    return "লগ (শেষের অংশ):\n" + text[-max_chars:]


def extract_token_from_text(code: str) -> Optional[str]:
    match = TOKEN_RE.search(code)
    return match.group(0) if match else None


def extract_token(uid: int, bid: str) -> Optional[str]:
    path = script_path(uid, bid)
    if not path.exists():
        return None
    return extract_token_from_text(path.read_text(encoding="utf-8", errors="replace"))


# হোস্ট করা কোডের import নাম -> pip প্যাকেজ। শুধু এই পরিচিত তালিকার প্যাকেজ নিজে থেকে ইনস্টল হয়।
PIP_PACKAGES = {
    "telebot": "pyTelegramBotAPI",
    "telegram": "python-telegram-bot",
    "aiogram": "aiogram",
    "pyrogram": "pyrogram",
    "telethon": "telethon",
    "requests": "requests",
    "aiohttp": "aiohttp",
    "httpx": "httpx",
    "flask": "flask",
    "bs4": "beautifulsoup4",
    "PIL": "Pillow",
    "dotenv": "python-dotenv",
    "pymongo": "pymongo",
    "qrcode": "qrcode",
    "pytz": "pytz",
    "apscheduler": "APScheduler",
    "yt_dlp": "yt-dlp",
    "gtts": "gTTS",
}


def missing_packages(path: Path) -> list:
    """কোডের import দেখে কোন পরিচিত প্যাকেজ ইনস্টল নেই তা বের করে।"""
    tree = ast.parse(path.read_bytes())
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module.split(".")[0])
    return sorted(
        PIP_PACKAGES[n] for n in names
        if n in PIP_PACKAGES and importlib.util.find_spec(n) is None
    )


def install_packages(packages: list):
    """(সফল কি না, ভুলের লেখা) ফেরত দেয়।"""
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", *packages],
            capture_output=True, text=True, timeout=300, env=SAFE_ENV,
        )
    except Exception as e:
        return False, str(e)
    importlib.invalidate_caches()
    return result.returncode == 0, result.stderr[-800:]


async def try_start(uid: int, bid: str):
    """প্যানেল ও টোকেন যাচাই করে বট চালু করে, তারপর বেঁচে আছে কি না দেখে।"""
    user = get_user(load_db(), uid)
    if not has_access(uid, user):
        return False, no_panel_text(user)

    bot = get_bot(load_db(), uid, bid)
    if not bot:
        return False, "❌ বটটি পাওয়া যায়নি।"
    if bot.get("blocked"):
        return False, "⛔ এই বটটি অ্যাডমিন ব্লক করে রেখেছে। সাপোর্টে যোগাযোগ করো।"
    if not script_path(uid, bid).exists():
        return False, "❌ কোনো কোড নেই।"

    token = extract_token(uid, bid)
    if not token:
        return False, "❌ কোডে টোকেন পাওয়া যায়নি। 🔑 টোকেন বদলাও দিয়ে টোকেন বসাও।"

    try:
        async with Bot(token) as tg_bot:
            me = await tg_bot.get_me()
        bot_name = f"@{me.username}"
    except Exception:
        return False, (
            "❌ এই টোকেনটি টেলিগ্রাম গ্রহণ করছে না।\n"
            "BotFather থেকে সঠিক টোকেন নিয়ে 🔑 টোকেন বদলাও দিয়ে আবার বসাও।"
        )
    set_bot(uid, bid, username=bot_name)

    try:
        packages = missing_packages(script_path(uid, bid))
    except (SyntaxError, ValueError):
        return False, "❌ কোডে ভুল আছে, তাই চালু করা যায়নি।"
    if packages:
        installed, error = await asyncio.to_thread(install_packages, packages)
        if not installed:
            return False, f"❌ লাইব্রেরি ইনস্টল হয়নি: {', '.join(packages)}\n\n{error}"

    ok, info = start_proc(uid, bid)
    if ok:
        await asyncio.sleep(2)
        if not is_running(uid, bid):
            ok = False
            set_bot(uid, bid, running=False, pid=None)
            info = (
                "বট চালু হয়েছিল, কিন্তু সাথে সাথে বন্ধ হয়ে গেছে।\n\n"
                + read_log_tail(uid, bid, 1500)
            )
    if ok:
        return True, f"✅ আপনার বটটি চালু হয়ে গেছে।\nবটের নাম: {bot_name}"
    return False, f"❌ {info}"


def replace_token(uid: int, bid: str, token: str) -> bool:
    path = script_path(uid, bid)
    if not path.exists():
        return False
    code = path.read_text(encoding="utf-8")
    new_code, count = TOKEN_RE.subn(lambda m: token, code, count=1)
    if count == 0:
        new_code, count = re.subn(
            TOKEN_LINE_RE,
            lambda m: m.group(1) + repr(token),
            code,
            count=1,
            flags=re.MULTILINE,
        )
    if count == 0:
        return False
    path.write_text(new_code, encoding="utf-8")
    return True


def apply_update(uid: int, bid: str, incoming: Path) -> str:
    """হোস্টিংয়ে থাকা কোড নতুন কোড দিয়ে আপডেট করে। আগের কোড main.py.bak হিসেবে রাখে।"""
    current = script_path(uid, bid)
    old_code = current.read_text(encoding="utf-8", errors="replace") if current.exists() else ""
    new_code = incoming.read_text(encoding="utf-8", errors="replace")

    # নতুন কোডে টোকেন না থাকলে আগের টোকেনটাই বসে যায়
    old_token = extract_token_from_text(old_code)
    if old_token and not extract_token_from_text(new_code):
        replaced, count = re.subn(
            TOKEN_LINE_RE,
            lambda m: m.group(1) + repr(old_token),
            new_code,
            count=1,
            flags=re.MULTILINE,
        )
        new_code = replaced if count else f"BOT_TOKEN = {old_token!r}\n" + new_code

    added = removed = 0
    for line in difflib.unified_diff(old_code.splitlines(), new_code.splitlines(), lineterm=""):
        if line.startswith("+") and not line.startswith("+++"):
            added += 1
        elif line.startswith("-") and not line.startswith("---"):
            removed += 1

    if current.exists():
        shutil.copy(current, current.parent / "main.py.bak")
    current.write_text(new_code, encoding="utf-8")
    incoming.unlink(missing_ok=True)
    return f"+{added} / -{removed} লাইন"


# ================= বটের নিজের কোড আপডেট =================
def check_self_code(path: Path) -> Optional[str]:
    """নতুন কোড লোড হয় কি না আলাদা প্রসেসে দেখে। ঠিক থাকলে None, না হলে ভুলের লেখা।"""
    test = (
        "import runpy, sys\n"
        "ns = runpy.run_path(sys.argv[1], run_name='check')\n"
        "missing = [n for n in ('main', 'apply_self_update') if n not in ns]\n"
        "sys.exit('কোডে নেই: ' + ', '.join(missing) if missing else 0)\n"
    )
    try:
        result = subprocess.run(
            [sys.executable, "-c", test, str(path)],
            capture_output=True, text=True, timeout=30,
        )
    except subprocess.TimeoutExpired:
        return "কোড লোড হতে ৩০ সেকেন্ডের বেশি লাগছে।"
    return None if result.returncode == 0 else result.stderr[-1500:]


def apply_self_update(incoming: Path) -> None:
    """বর্তমান কোড ব্যাকআপ রেখে নতুন কোড বসায়।"""
    shutil.copy(SELF_PATH, SELF_BACKUP)
    os.replace(incoming, SELF_PATH)


def push_to_github(content: bytes) -> str:
    """নতুন কোড GitHub রিপোতে কমিট করে, ফলাফলের বার্তা ফেরত দেয়।"""
    if not GITHUB_TOKEN:
        return "⚠️ GITHUB_TOKEN সেট করা নেই, তাই GitHub-এ পাঠানো হয়নি।"
    if BOT_TOKEN.encode() in content:
        return "⚠️ কোডের ভেতরে বট টোকেন লেখা আছে, তাই GitHub-এ পাঠানো হয়নি।"
    url = f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_FILE}"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "hosting-bot",
    }
    try:
        req = urllib.request.Request(f"{url}?ref={GITHUB_BRANCH}", headers=headers)
        with urllib.request.urlopen(req, timeout=30) as res:
            sha = json.load(res)["sha"]
        body = json.dumps({
            "message": f"Update {GITHUB_FILE} from bot",
            "content": base64.b64encode(content).decode(),
            "sha": sha,
            "branch": GITHUB_BRANCH,
        }).encode()
        req = urllib.request.Request(url, data=body, headers=headers, method="PUT")
        with urllib.request.urlopen(req, timeout=30):
            pass
    except Exception as e:
        return f"❌ GitHub-এ পাঠানো যায়নি: {e}"
    return "✅ GitHub-এও আপডেট হয়েছে।"


def request_restart(app: Application) -> None:
    """বট ঠিকভাবে বন্ধ হয়ে main() থেকে আবার চালু হবে।"""
    global restart_requested
    restart_requested = True
    RESTART_FLAG.write_text("1", encoding="utf-8")
    app.stop_running()


def self_update_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("📥 বর্তমান কোড ডাউনলোড", "adm_self_get", "primary")],
        [btn("📤 নতুন কোড আপলোড", "adm_self_put", "success")],
        [btn("↩️ আগের ভার্সনে ফেরত", "adm_self_undo", "danger")],
        [btn("⬅️ অ্যাডমিন প্যানেল", "adm_panel")],
    ])


async def receive_self_update(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = message_of(update)
    doc = msg.document
    if not (doc.file_name or "").lower().endswith(".py"):
        await msg.reply_text("❌ শুধু .py ফাইল পাঠাও।", reply_markup=self_update_markup())
        return
    try:
        tg_file = await doc.get_file()
        await tg_file.download_to_drive(SELF_NEW)
        await msg.reply_text("⏳ নতুন কোড যাচাই করা হচ্ছে...")
        error = await asyncio.to_thread(check_self_code, SELF_NEW)
        if error:
            SELF_NEW.unlink(missing_ok=True)
            await msg.reply_text(
                f"❌ কোডে সমস্যা আছে, তাই আপডেট হয়নি। আগের কোডই চলছে।\n\n{error}",
                reply_markup=self_update_markup(),
            )
            return
        apply_self_update(SELF_NEW)
    except Exception as e:
        await msg.reply_text(f"❌ আপডেট করা যায়নি: {e}", reply_markup=self_update_markup())
        return
    context.user_data["state"] = None
    github = await asyncio.to_thread(push_to_github, SELF_PATH.read_bytes())
    await msg.reply_text(f"✅ কোড আপডেট হয়েছে।\n{github}\nবট রিস্টার্ট হচ্ছে...")
    request_restart(context.application)


# ================= নিচের মেনু =================
# প্রিমিয়াম ইমোজি বসানো যায় এমন বাটন (শুরুর সাধারণ ইমোজি সহ)
ICON_BUTTONS = [
    "🐍 Python কোড আপলোড", "🚀 অটো হোস্টিং", "📦 হোস্টিং প্ল্যান", "➕ ডিপোজিট", "🏧 টাকা তোলা",
    "👥 রেফারেল", "📜 হিস্টোরি", "🆘 সাপোর্ট", "🛠 অ্যাডমিন প্যানেল", "❌ বাতিল",
    "🌸 বিকাশ", "🟠 নগদ", "🔵 উপায়", "✅ সাবমিট করুন", "📤 সাবমিট করুন", "⬅️ মেনুতে ফিরে যাও",
    "👥 সদস্য তালিকা", "🤖 বট ম্যানেজ", "🎁 ফ্রি প্যানেল", "⏳ পেন্ডিং", "💳 পেমেন্ট",
    "➕ ব্যালেন্স যোগ", "🆔 আইডি বদলাও", "⚙️ সেটিংস", "📦 প্যাকেজ", "⏹ সব হোস্ট বন্ধ",
    "🧩 বটের কোড আপডেট",
]


def plain(text: str) -> str:
    """শুরুর সাধারণ ইমোজি বাদ দিয়ে বাটনের লেখা।"""
    return text.split(" ", 1)[1] if " " in text else text


def with_icon(text: str, style: Optional[str]) -> tuple:
    """প্রিমিয়াম ইমোজি সেট থাকলে সাধারণ ইমোজির জায়গায় সেটা বসায়।"""
    extra = {"style": style} if style else {}
    if text in ICON_BUTTONS:
        icon = get_config(load_db())["icons"].get(text)
        if icon:
            extra["icon_custom_emoji_id"] = icon
            text = plain(text)
    return text, extra


def kb(text: str, style: Optional[str] = None) -> KeyboardButton:
    text, extra = with_icon(text, style)
    return KeyboardButton(text, api_kwargs=extra or None)


def main_keyboard(uid: int) -> ReplyKeyboardMarkup:
    rows = [
        [kb("🐍 Python কোড আপলোড", "success")],
        [kb("🚀 অটো হোস্টিং", "success"), kb("📦 হোস্টিং প্ল্যান", "success")],
        [kb("➕ ডিপোজিট", "success"), kb("🏧 টাকা তোলা", "success")],
        [kb("👥 রেফারেল", "success"), kb("📜 হিস্টোরি", "success")],
        [kb("🆘 সাপোর্ট", "danger")],
    ]
    # অ্যাডমিন বাটন শুধু অ্যাডমিন আইডির জন্য
    if uid == get_admin_id():
        rows.append([kb("🛠 অ্যাডমিন প্যানেল", "success")])
    # resize_keyboard=False: বড় বাটন। is_persistent=False: মেসেজ বক্সে কিবোর্ড খোলা/বন্ধের আইকন থাকে।
    return ReplyKeyboardMarkup(rows, resize_keyboard=False, is_persistent=False)


CANCEL_TEXT = "❌ বাতিল"
# চ্যাটে এখন কোন কিবোর্ড আছে: chat_id -> "menu" / "cancel"
kb_mode: dict = {}


def cancel_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup([[kb(CANCEL_TEXT, "danger")]], resize_keyboard=True, is_persistent=False)


async def sync_keyboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """প্রতি আপডেটের শেষে: কোনো কাজের ভেতরে থাকলে বাতিল বাটন, না থাকলে মূল মেনু।"""
    chat, user = update.effective_chat, update.effective_user
    if not chat or not user or chat.type != "private":
        return
    busy = context.user_data.get("state") or context.user_data.get("dep")
    mode = "cancel" if busy else "menu"
    if kb_mode.get(chat.id, "menu") == mode:
        return
    old = menu_msg.pop(chat.id, None)
    if mode == "cancel":
        sent = await context.bot.send_message(chat.id, "কাজ বাদ দিতে নিচের ❌ বাতিল চাপো 👇", reply_markup=cancel_keyboard())
    else:
        sent = await context.bot.send_message(chat.id, "নিচের মেনু থেকে একটি অপশন বেছে নাও 👇", reply_markup=main_keyboard(user.id))
    menu_msg[chat.id] = sent.message_id
    kb_mode[chat.id] = mode
    await safe_delete(context, chat.id, old)


MENU_ACTIONS = {
    "🐍 Python কোড আপলোড": "upload_py",
    "🚀 অটো হোস্টিং": "hosting",
    "📦 হোস্টিং প্ল্যান": "plans",
    "➕ ডিপোজিট": "deposit",
    "🏧 টাকা তোলা": "withdraw",
    "👥 রেফারেল": "referral",
    "📜 হিস্টোরি": "history",
    "🆘 সাপোর্ট": "support",
    "🛠 অ্যাডমিন প্যানেল": "admin",
}


# ================= ইনলাইন বাটন (রঙিন) =================
def btn(text: str, callback: str, style: Optional[str] = None) -> InlineKeyboardButton:
    text, extra = with_icon(text, style)
    return InlineKeyboardButton(text, callback_data=callback, api_kwargs=extra or None)


def back_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[btn("⬅️ মেনুতে ফিরে যাও", "back")]])


def bots_back_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[btn("⬅️ বট তালিকায় ফিরে যাও", "bots")]])


def bot_back_markup(bid: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[btn("⬅️ বট প্যানেলে ফিরে যাও", f"bot_open_{bid}")]])


def bots_list_text(uid: int) -> str:
    user = get_user(load_db(), uid)
    n = len(user["bots"])
    limit = "সীমাহীন" if uid == get_admin_id() else str(bot_limit(user))
    body = "তোমার কোনো বট নেই। ➕ দিয়ে কোড আপলোড করো।" if n == 0 else "একটি বট বেছে নাও:"
    note = f"\n\n{expired_text()}" if (uid != get_admin_id() and plan_expired(user)) else ""
    return (
        f"{timer_line(uid, user)}\n\n"
        f"🚀 অটো হোস্টিং\n\n"
        f"তোমার বট: {n}/{limit}\n\n{body}{note}"
    )


def bots_list_markup(uid: int) -> InlineKeyboardMarkup:
    bots = get_user(load_db(), uid)["bots"]
    rows = [
        [btn(f"{'🟢' if is_running(uid, bid) else '🔴'} {bot_title(b)}", f"bot_open_{bid}", "primary")]
        for bid, b in bots.items()
    ]
    rows.append([btn("➕ নতুন বট আপলোড", "bot_new", "success")])
    rows.append([btn("⬅️ মেনুতে ফিরে যাও", "back")])
    return InlineKeyboardMarkup(rows)


def bot_info_text(uid: int, bid: str) -> str:
    db = load_db()
    user = get_user(db, uid)
    bot = user["bots"][bid]
    status = "🟢 চলছে" if is_running(uid, bid) else "🔴 বন্ধ"
    uname = f"\nটেলিগ্রাম: {bot['username']}" if bot.get("username") else ""
    blocked = "\nঅবস্থা: ⛔ অ্যাডমিন ব্লক করেছে" if bot.get("blocked") else ""
    note = f"\n\n{expired_text()}" if (uid != get_admin_id() and plan_expired(user)) else ""
    return (
        f"{timer_line(uid, user)}\n\n"
        f"🤖 {bot_title(bot)}{uname}\n\n"
        f"স্ট্যাটাস: {status}\n"
        f"তৈরি: {bot.get('created', '-')}{blocked}{note}"
    )


def host_panel_markup(uid: int, bid: str) -> InlineKeyboardMarkup:
    rows = [
        [btn("▶️ বট চালু", f"bot_start_{bid}", "success"), btn("⏹ বট স্টপ", f"bot_stop_{bid}", "danger")],
        [btn("📄 কোড দেখো", f"bot_code_{bid}", "primary"), btn("📜 লগ দেখো", f"bot_log_{bid}", "primary")],
        [btn("✏️ কোড এডিট", f"bot_edit_{bid}", "primary"), btn("🔄 আপডেট", f"bot_update_{bid}", "success")],
        [btn("↩️ আগের ভার্সনে ফিরো", f"bot_rollback_{bid}", "primary"), btn("🔑 টোকেন বদলাও", f"bot_token_{bid}", "primary")],
        [btn("🗑 বট ডিলিট", f"bot_del_{bid}", "danger")],
    ]
    if uid == get_admin_id():
        rows.append([btn("🆔 অ্যাডমিন আইডি বদলাও", "adm_setid", "primary")])
    rows.append([btn("⬅️ বট তালিকায় ফিরে যাও", "bots")])
    return InlineKeyboardMarkup(rows)


def plans_markup(user: dict) -> InlineKeyboardMarkup:
    db = load_db()
    cfg = get_config(db)
    rows = []
    if cfg["trial_enabled"] and not user.get("trial_used"):
        rows.append([btn(
            f"🎁 {cfg['trial_hours']} ঘন্টা ফ্রি · {cfg['trial_bots']} বট",
            "plan_trial",
            "success",
        )])
    for k, p in get_plans(db).items():
        rows.append([btn(
            f"{p['name']} - {p['price']} টাকা / {p['days']} দিন / {plan_bots(p)} বট",
            f"plan_{k}",
            "primary",
        )])
    rows.append([btn("⬅️ মেনুতে ফিরে যাও", "back")])
    return InlineKeyboardMarkup(rows)


# ================= ডিপোজিট হেল্পার =================
PAY_METHODS = {"bkash": "বিকাশ", "nagad": "নগদ", "upay": "উপায়"}
PAY_ICONS = {"bkash": "🌸", "nagad": "🟠", "upay": "🔵"}
LINE = "━━━━━━━━━━━━━━━━━━"


def active_methods(cfg: dict) -> list:
    return [m for m in PAY_METHODS if cfg["pay_numbers"].get(m)]


def deposit_methods_markup(cfg: dict) -> InlineKeyboardMarkup:
    rows = [[btn(f"{PAY_ICONS[m]} {PAY_METHODS[m]}", f"dp_m_{m}", "primary")] for m in active_methods(cfg)]
    rows.append([btn("⬅️ মেনুতে ফিরে যাও", "back")])
    return InlineKeyboardMarkup(rows)


def pay_admin_text() -> str:
    cfg = get_config(load_db())
    status = "🟢 চালু" if cfg["deposit_enabled"] else "🔴 বন্ধ"
    lines = [f"{PAY_ICONS[m]} {name}: {cfg['pay_numbers'].get(m) or 'সেট নেই'}" for m, name in PAY_METHODS.items()]
    return f"💳 পেমেন্ট সেটিংস\n\nডিপোজিট: {status}\nসর্বনিম্ন: {cfg['deposit_min']} টাকা\n\n" + "\n".join(lines)


def pay_admin_markup() -> InlineKeyboardMarkup:
    cfg = get_config(load_db())
    on = cfg["deposit_enabled"]
    rows = [[btn("🔴 ডিপোজিট বন্ধ করো" if on else "🟢 ডিপোজিট চালু করো", "adm_pay_toggle", "danger" if on else "success")]]
    for m, name in PAY_METHODS.items():
        row = [btn(f"✏️ {name} নাম্বার দাও", f"adm_pay_set_{m}", "primary")]
        if cfg["pay_numbers"].get(m):
            row.append(btn("🗑 ডিলিট", f"adm_pay_del_{m}", "danger"))
        rows.append(row)
    rows.append([btn("✏️ সর্বনিম্ন ডিপোজিট লেখো", "adm_num_deposit_min", "success")])
    rows.append([btn("⬅️ অ্যাডমিন প্যানেল", "adm_panel")])
    return InlineKeyboardMarkup(rows)


async def send_deposit_to_admin(context, target_uid: int, idx: int, entry: dict):
    """স্ক্রিনশটসহ ডিপোজিট অনুরোধ অ্যাডমিনকে পাঠায়।"""
    caption = deposit_text(entry.get("name") or str(target_uid), target_uid, entry["amount"])
    if entry.get("method"):
        caption += f"\nমেথড: {PAY_METHODS[entry['method']]} ({entry['number']})"
    markup = deposit_markup(target_uid, idx)
    admin = get_admin_id()
    if not entry.get("file_id"):
        await context.bot.send_message(admin, caption, reply_markup=markup)
    elif entry.get("file_kind") == "document":
        await context.bot.send_document(admin, entry["file_id"], caption=caption, reply_markup=markup)
    else:
        await context.bot.send_photo(admin, entry["file_id"], caption=caption, reply_markup=markup)


async def safe_delete(context, chat_id: int, msg_id):
    """পুরোনো ধাপের মেসেজ মুছে দেয়; না মুছতে পারলে চুপচাপ এগিয়ে যায়।"""
    if not msg_id:
        return
    try:
        await context.bot.delete_message(chat_id, msg_id)
    except Exception:
        pass


async def receive_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE, file_id: str, kind: str):
    dep = context.user_data.get("dep")
    if context.user_data.get("state") != "dep_shot" or not dep:
        await message_of(update).reply_text("আগে ➕ ডিপোজিট থেকে শুরু করো।")
        return
    dep["file_id"], dep["file_kind"] = file_id, kind
    chat_id = chat_id_of(update)
    await safe_delete(context, chat_id, context.user_data.pop("dep_msg", None))
    await safe_delete(context, chat_id, message_of(update).message_id)
    screen.pop(chat_id, None)
    sent = await context.bot.send_message(
        chat_id,
        f"✅ স্ক্রিনশট পাওয়া গেছে\n{LINE}\nমেথড: {PAY_METHODS[dep['method']]}\nপরিমাণ: {dep['amount']} টাকা\n{LINE}\n"
        "সব ঠিক থাকলে সাবমিট করো। ভুল হলে নতুন স্ক্রিনশট পাঠাও।",
        reply_markup=InlineKeyboardMarkup([
            [btn("📤 সাবমিট করুন", "dp_final", "success")],
            [btn("❌ বাতিল", "back", "danger")],
        ]),
    )
    screen[chat_id] = sent.message_id


async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    ch = pending_channel(uid_of(update), load_db())
    if ch:
        await message_of(update).reply_text(join_text(ch), reply_markup=join_markup(ch))
        return
    await receive_screenshot(update, context, update.message.photo[-1].file_id, "photo")


async def show_payment(context: ContextTypes.DEFAULT_TYPE, chat_id: int, amount: int, number: str):
    """পরিমাণ ঠিক হওয়ার পর নাম্বার ও সাবমিট বাটন দেখায়।"""
    dep = context.user_data["dep"]
    dep.update(amount=amount, number=number)
    context.user_data["state"] = None
    name = PAY_METHODS[dep["method"]]
    await safe_delete(context, chat_id, context.user_data.pop("dep_msg", None))
    method = dep["method"]
    icon = get_config(load_db())["icons"].get(f"{PAY_ICONS[method]} {name}")
    mark = f'<tg-emoji emoji-id="{icon}">{PAY_ICONS[method]}</tg-emoji>' if icon else "💎"
    sent = await context.bot.send_message(
        chat_id,
        f"{mark} <b>{name} পেমেন্ট</b> {mark}\n{LINE}\n"
        f"💰 পরিমাণ: <b>{amount} টাকা</b>\n"
        f"📱 নাম্বার: <code>{number}</code>\n{LINE}\n"
        f"এই নাম্বারে <b>{amount} টাকা Send Money</b> করে নিচে সাবমিট করুন।\n\n"
        "👇 নাম্বারে চাপ দিলেই কপি হয়ে যাবে",
        parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(f"📋 {number}", copy_text=CopyTextButton(number), api_kwargs={"style": "primary"})],
            [btn("✅ সাবমিট করুন", "dp_paid", "success")],
            [btn("❌ বাতিল", "back", "danger")],
        ]),
    )
    screen[chat_id] = sent.message_id


async def deposit_callback(data: str, update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    uid = query.from_user.id
    cfg = get_config(load_db())
    reply = query.message.reply_text
    if not cfg["deposit_enabled"]:
        context.user_data.clear()
        await reply("🔴 ডিপোজিট এখন বন্ধ আছে। পরে আবার চেষ্টা করো।")
        return

    if data.startswith("dp_m_"):
        method = data[len("dp_m_"):]
        if method not in active_methods(cfg):
            await reply("❌ এই মেথডটি এখন নেই।")
            return
        context.user_data["state"] = "dep_amount"
        context.user_data["dep"] = {"method": method}
        context.user_data["dep_msg"] = query.message.message_id
        await query.edit_message_text(
            f"{PAY_ICONS[method]} {PAY_METHODS[method]} ডিপোজিট\n{LINE}\n"
            f"কত টাকা ডিপোজিট করবে লিখে পাঠাও।\nসর্বনিম্ন: {cfg['deposit_min']} টাকা",
            reply_markup=back_markup(),
        )
        return

    dep = context.user_data.get("dep")
    if not dep or "amount" not in dep:
        await reply("⌛ এই অনুরোধটি আর চালু নেই। আবার ➕ ডিপোজিট চাপো।")
        return

    if data == "dp_paid":
        context.user_data["state"] = "dep_shot"
        context.user_data["dep_msg"] = query.message.message_id
        await query.edit_message_text(
            f"📸 পেমেন্টের স্ক্রিনশট\n{LINE}\nনিচের বাটনে চাপ দাও, তারপর 📎 আইকন থেকে গ্যালারি খুলে স্ক্রিনশট পাঠাও।",
            reply_markup=InlineKeyboardMarkup([
                [btn("🖼 স্ক্রিনশট দিন", "dp_shot", "primary")],
                [btn("❌ বাতিল", "back", "danger")],
            ]),
        )
    elif data == "dp_shot":
        context.user_data["state"] = "dep_shot"
        context.user_data["dep_msg"] = query.message.message_id
        await query.edit_message_text(
            "📎 নিচে মেসেজ বক্সের পাশের 📎 চাপো → গ্যালারি → স্ক্রিনশট বেছে পাঠাও।",
            reply_markup=InlineKeyboardMarkup([[btn("❌ বাতিল", "back", "danger")]]),
        )
    elif data == "dp_final":
        if "file_id" not in dep:
            await reply("❌ আগে স্ক্রিনশট পাঠাও।")
            return
        context.user_data.pop("dep")  # দুইবার সাবমিট ঠেকায়
        context.user_data["state"] = None
        db = load_db()
        history = get_user(db, uid)["history"]
        entry = dict(dep, type="deposit", status="অপেক্ষমাণ", time=now_str(), name=query.from_user.full_name)
        history.append(entry)
        save_db(db)
        await query.edit_message_text(
            f"⏳ তোমার ডিপোজিট পেন্ডিং আছে\n{LINE}\nপরিমাণ: {entry['amount']} টাকা\n"
            f"মেথড: {PAY_METHODS[entry['method']]}\n{LINE}\nঅ্যাডমিন যাচাই করে অ্যাপ্রুভ করলে ব্যালেন্সে যোগ হবে।"
        )
        try:
            await send_deposit_to_admin(context, uid, len(history) - 1, entry)
        except Exception as e:
            print("অ্যাডমিনকে ডিপোজিট পাঠানো যায়নি:", e)


def deposit_markup(target_uid: int, idx: int) -> InlineKeyboardMarkup:
    """অ্যাডমিনের জন্য ডিপোজিট বাটন: ✅ সাকসেস / ❌ বাতিল"""
    return InlineKeyboardMarkup([[
        btn("✅ সাকসেস", f"dep_ok_{target_uid}_{idx}", "success"),
        btn("❌ বাতিল", f"dep_no_{target_uid}_{idx}", "danger"),
    ]])


def deposit_text(name: str, target_uid: int, amount: int, result: str = "") -> str:
    text = f"🔔 ডিপোজিট অনুরোধ\nইউজার: {name} ({target_uid})\nপরিমাণ: {amount} টাকা"
    if result:
        text += f"\n\n{result}"
    return text


def admin_panel_markup() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [btn("👥 সদস্য তালিকা", "adm_members", "primary"), btn("🤖 বট ম্যানেজ", "adm_bots", "primary")],
        [btn("🎁 ফ্রি প্যানেল", "adm_trial", "primary"), btn("⏳ পেন্ডিং", "adm_pending", "success")],
        [btn("💳 পেমেন্ট", "adm_pay", "success"), btn("➕ ব্যালেন্স যোগ", "adm_addhelp", "success")],
        [btn("🆔 আইডি বদলাও", "adm_setid", "primary"), btn("⚙️ সেটিংস", "adm_set", "primary")],
        [btn("📦 প্যাকেজ", "adm_packages", "success"), btn("⏹ সব হোস্ট বন্ধ", "adm_stopall", "danger")],
        [btn("🧩 বটের কোড আপডেট", "adm_self", "primary"), btn("🎨 ইমোজি আইডি", "adm_icons", "primary")],
        [btn("⬅️ মেনুতে ফিরে যাও", "back")],
    ])


# ================= অ্যাডমিন: ফ্রি প্যানেল =================
def trial_text() -> str:
    cfg = get_config(load_db())
    st = "🟢 চালু" if cfg["trial_enabled"] else "🔴 বন্ধ"
    return (
        "🎁 ফ্রি প্যানেল সেটিংস\n\n"
        f"অবস্থা: {st}\n"
        f"মেয়াদ: {cfg['trial_hours']} ঘন্টা\n"
        f"বট সংখ্যা: {cfg['trial_bots']}টি\n\n"
        "মেয়াদ বাড়ালে বা কমালে এখন চালু থাকা ফ্রি প্যানেলের মেয়াদও একই পরিমাণ বাড়বে/কমবে।"
    )


def trial_markup() -> InlineKeyboardMarkup:
    cfg = get_config(load_db())
    toggle = "🔴 ফ্রি প্যানেল বন্ধ করো" if cfg["trial_enabled"] else "🟢 ফ্রি প্যানেল চালু করো"
    return InlineKeyboardMarkup([
        [btn(toggle, "adm_trial_toggle", "primary")],
        [btn("✏️ মেয়াদ (ঘন্টা)", "adm_num_trial_hours", "success"), btn("✏️ বট সংখ্যা", "adm_num_trial_bots", "success")],
        [btn("⬅️ অ্যাডমিন প্যানেলে ফিরে যাও", "adm_panel")],
    ])


# ================= অ্যাডমিন: বট ম্যানেজ =================
def admin_bots_text() -> str:
    db = load_db()
    bots = all_bots()
    owners = sum(1 for u in db["users"].values() if u.get("bots"))
    running = sum(1 for _, _, _, on in bots if on)
    blocked = sum(1 for _, _, b, _ in bots if b.get("blocked"))
    lines = [
        f"{bot_title(b)} | ইউজার {uid} | {'🟢 চলছে' if on else '🔴 বন্ধ'}"
        for uid, _, b, on in bots[:30]
    ]
    more = f"\n...আরও {len(bots) - 30}টি" if len(bots) > 30 else ""
    body = "\n".join(lines) or "কোনো বট নেই।"
    return (
        "🤖 বট ম্যানেজ\n\n"
        f"👥 মোট ইউজার: {len(db['users'])} জন\n"
        f"🧑‍💻 বট আছে এমন ইউজার: {owners} জন\n"
        f"📦 মোট হোস্ট করা বট: {len(bots)}টি\n"
        f"🟢 এখন চলছে: {running}টি\n"
        f"⛔ ব্লক করা: {blocked}টি\n\n"
        f"{body}{more}\n\n(নিচের বাটনে চাপলে বট নিয়ন্ত্রণ করতে পারবে)"
    )


def admin_bots_markup() -> InlineKeyboardMarkup:
    rows = [
        [btn(f"{'🟢' if on else '🔴'} {bot_title(b)[:22]} ({uid})", f"adm_bot_{uid}_{bid}", "primary")]
        for uid, bid, b, on in all_bots()[:30]
    ]
    rows.append([btn("⬅️ অ্যাডমিন প্যানেলে ফিরে যাও", "adm_panel")])
    return InlineKeyboardMarkup(rows)


def admin_bot_view(owner: int, bid: str):
    bot = get_user(load_db(), owner)["bots"].get(bid)
    if not bot:
        return None
    running = is_running(owner, bid)
    text = (
        f"🤖 {bot_title(bot)}\n"
        f"মালিক ইউজার আইডি: {owner}\n"
        f"স্ট্যাটাস: {'🟢 চলছে' if running else '🔴 বন্ধ'}\n"
        f"অবস্থা: {'⛔ ব্লক করা (চালু করতে পারবে না)' if bot.get('blocked') else '✅ স্বাভাবিক'}\n"
        f"টেলিগ্রাম: {bot.get('username') or 'নেই'}\n"
        f"তৈরি: {bot.get('created', '-')}"
    )
    rows = [
        [btn("⏹ বট বন্ধ করো", f"adm_bstop_{owner}_{bid}", "danger")],
        [btn(
            "🔓 আনব্লক করো" if bot.get("blocked") else "⛔ ব্লক করো (অটো বন্ধ)",
            f"adm_bblock_{owner}_{bid}",
            "primary",
        )],
        [btn("🗑 বট ডিলিট", f"adm_bdel_{owner}_{bid}", "danger")],
        [btn("⬅️ বট তালিকায় ফিরে যাও", "adm_bots")],
    ]
    return text, InlineKeyboardMarkup(rows)


def parse_owner_bid(data: str, prefix: str):
    owner, bid = data[len(prefix):].split("_", 1)
    return int(owner), bid


async def notify(context, uid: int, text: str) -> None:
    """context বা app দুটোর যেকোনোটা দিলেই চলে (দুটোতেই .bot আছে)।"""
    try:
        await context.bot.send_message(uid, text)
    except Exception:
        pass


def packages_text() -> str:
    plans = get_plans(load_db())
    lines = [
        f"• {p['name']} | {p['price']} টাকা | {p['days']} দিন | {plan_bots(p)} বট"
        for p in plans.values()
    ]
    body = "\n".join(lines) or "কোনো প্যাকেজ নেই।"
    return f"📦 হোস্টিং প্যাকেজ ম্যানেজ\n\n{body}\n\nনতুন যোগ করতে ➕ চাপো, মুছতে প্যাকেজের বাটনে চাপো।"


def packages_admin_markup() -> InlineKeyboardMarkup:
    plans = get_plans(load_db())
    rows = [
        [btn(f"🗑 {p['name']} মুছো", f"adm_delpkg_{k}", "danger")]
        for k, p in plans.items()
    ]
    rows.append([btn("➕ নতুন প্যাকেজ যোগ", "adm_addpkg", "success")])
    rows.append([btn("⬅️ অ্যাডমিন প্যানেলে ফিরে যাও", "adm_panel")])
    return InlineKeyboardMarkup(rows)


# ================= চ্যানেল জয়েন গেট =================
def pending_channel(uid: int, db: dict) -> Optional[str]:
    """ইউজারকে আগে কোন চ্যানেলে জয়েন করতে হবে; না লাগলে None।"""
    ch = get_config(db).get("required_channel")
    if not ch or uid == get_admin_id():
        return None
    if get_user(db, uid).get("verified_channel") == ch:
        return None
    return ch


async def is_channel_member(bot, channel: str, uid: int) -> bool:
    try:
        member = await bot.get_chat_member(channel, uid)
        return member.status in ("member", "administrator", "creator")
    except Exception:
        return False


def join_text(channel: str) -> str:
    return (
        f"📢 বট ব্যবহার করতে আগে আমাদের চ্যানেলে জয়েন করো: {channel}\n\n"
        "জয়েন করার পর ✅ যাচাই করো চাপো।"
    )


def join_markup(channel: str) -> InlineKeyboardMarkup:
    url = f"https://t.me/{channel.lstrip('@')}"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📢 চ্যানেলে জয়েন করো", url=url)],
        [btn("✅ জয়েন করেছি, যাচাই করো", "verify", "success")],
    ])


def support_screen() -> tuple:
    """সাপোর্ট স্ক্রিনের লেখা ও বাটন (অ্যাডমিন সেট করা আইডি, না থাকলে এনভায়রনমেন্টের)।"""
    sid = get_config(load_db()).get("support_id") or SUPPORT_CONTACT
    text = (
        "🆘 সাপোর্ট\n\n"
        "সমস্যা, প্রশ্ন বা অভিযোগ যা কিছু আছে সরাসরি সাপোর্টে জানাতে পারো।\n\n"
        f"সাপোর্ট আইডি: {sid}"
    )
    rows = []
    if sid.startswith("@"):
        rows.append([InlineKeyboardButton("📩 সাপোর্টে যোগাযোগ করো", url=f"https://t.me/{sid.lstrip('@')}")])
    rows.append([btn("⬅️ মেনুতে ফিরে যাও", "back")])
    return text, InlineKeyboardMarkup(rows)


# লিখে সেট করার সংখ্যা: কী -> (নাম, সর্বনিম্ন, সর্বোচ্চ)
NUMBER_SETTINGS = {
    "deposit_min": ("সর্বনিম্ন ডিপোজিট (টাকা)", 1, 1000000),
    "withdraw_min": ("সর্বনিম্ন উইথড্র (টাকা)", 1, 1000000),
    "ref_bonus": ("রেফার বোনাস (টাকা)", 0, 1000000),
    "ref_percent": ("রেফার কমিশন (%)", 0, 100),
    "trial_hours": ("ফ্রি প্যানেলের মেয়াদ (ঘন্টা)", 1, 8760),
    "trial_bots": ("ফ্রি প্যানেলের বট সংখ্যা", 1, 100),
}


def icons_markup() -> InlineKeyboardMarkup:
    icons = get_config(load_db())["icons"]
    # এখানে আইকন ছাড়া সাধারণ বাটন, যাতে কোনো ভুল আইডিতেও এই তালিকা খোলে
    items = [
        InlineKeyboardButton(("✅ " if name in icons else "") + name, callback_data=f"adm_icon_{i}")
        for i, name in enumerate(ICON_BUTTONS)
    ]
    rows = [items[i:i + 2] for i in range(0, len(items), 2)]
    rows.append([InlineKeyboardButton("⬅️ অ্যাডমিন প্যানেল", callback_data="adm_panel")])
    return InlineKeyboardMarkup(rows)


async def save_icon(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str):
    """অ্যাডমিনের দেওয়া ইমোজি আইডি পরীক্ষা করে সেভ করে।"""
    name = context.user_data["icon_name"]
    emoji = next((e.custom_emoji_id for e in update.message.entities if e.type == "custom_emoji"), text)
    db = load_db()
    icons = get_config(db)["icons"]
    if emoji == "0":
        icons.pop(name, None)
    else:
        if not emoji.isdecimal():
            await say(update, "❌ ইমোজি আইডি (শুধু সংখ্যা) অথবা প্রিমিয়াম ইমোজিটি পাঠাও।")
            return
        try:
            # আসলেই পাঠানো যায় কি না আগে দেখা, নইলে পুরো মেনু আটকে যেতে পারে
            await context.bot.send_message(
                chat_id_of(update), f"প্রিভিউ: {name}",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton(
                    plain(name), callback_data="bots", api_kwargs={"icon_custom_emoji_id": emoji})]]),
            )
        except Exception as e:
            await say(update, f"❌ এই আইডি বসানো যায়নি: {e}\n\nবটের মালিকের Telegram Premium লাগবে। আইডিটাও মিলিয়ে দেখো।")
            return
        icons[name] = emoji
    save_db(db)
    context.user_data["state"] = None
    await say(update, f"✅ '{name}' সেভ হয়েছে। নতুন মেনু দেখতে /start দাও।", reply_markup=icons_markup())


def settings_text() -> str:
    cfg = get_config(load_db())
    wd = "🟢 চালু" if cfg["withdraw_enabled"] else "🔴 বন্ধ"
    ch = cfg["required_channel"] or "নেই"
    return (
        "⚙️ সেটিংস\n\n"
        f"ডিপোজিট সর্বনিম্ন: {cfg['deposit_min']} টাকা\n"
        f"উইথড্র: {wd}\n"
        f"উইথড্র সর্বনিম্ন: {cfg['withdraw_min']} টাকা\n"
        f"জয়েন চ্যানেল: {ch}\n"
        f"রেফারেল বোনাস (প্রথম ডিপোজিটে): {cfg['ref_bonus']} টাকা\n"
        f"রেফারেল কমিশন (প্রতি ডিপোজিটে): {cfg['ref_percent']}%\n"
        f"সাপোর্ট আইডি: {cfg['support_id'] or 'নেই'}"
    )


def settings_markup() -> InlineKeyboardMarkup:
    cfg = get_config(load_db())
    wd_label = "🔴 উইথড্র বন্ধ করো" if cfg["withdraw_enabled"] else "🟢 উইথড্র চালু করো"
    return InlineKeyboardMarkup([
        [btn("✏️ সর্বনিম্ন ডিপোজিট", "adm_num_deposit_min", "success")],
        [btn(wd_label, "adm_wd_toggle", "primary")],
        [btn("✏️ সর্বনিম্ন উইথড্র", "adm_num_withdraw_min", "success")],
        [btn("📢 চ্যানেল সেট করো", "adm_chan_set", "primary")],
        [btn("🚫 চ্যানেল বন্ধ করো", "adm_chan_off", "danger")],
        [btn("✏️ রেফার বোনাস", "adm_num_ref_bonus", "success"), btn("✏️ রেফার কমিশন %", "adm_num_ref_percent", "success")],
        [btn("🆘 সাপোর্ট আইডি সেট করো", "adm_sup_set", "primary")],
        [btn("⬅️ অ্যাডমিন প্যানেলে ফিরে যাও", "adm_panel")],
    ])


# ================= উত্তর পাঠানোর হেল্পার =================
def uid_of(update: Update) -> int:
    """যে ইউজার কাজটি করেছে তার আইডি; মেসেজ বা বাটন যেটাই হোক।"""
    if update.effective_user:
        return update.effective_user.id
    if update.callback_query:
        return update.callback_query.from_user.id
    raise ValueError("ইউজার চেনা যাচ্ছে না")


def chat_id_of(update: Update) -> int:
    """চ্যাট আইডি। ইনবক্সে চ্যাট আইডি আর ইউজার আইডি একই, তাই এটি সবচেয়ে নিরাপদ ফলবাক।"""
    if update.effective_chat:
        return update.effective_chat.id
    return uid_of(update)


def message_of(update: Update):
    """উত্তর দেওয়ার মতো মেসেজ; বাটনের ক্ষেত্রে বাটনের মেসেজ।"""
    if update.message:
        return update.message
    if update.callback_query and update.callback_query.message:
        return update.callback_query.message
    return None


def make_send(update: Update):
    """send(text, markup, live=False, bid=None)
    live=True দিলে ওই মেসেজের উপরের টাইমার প্রতি মিনিটে নিজে নিজে বদলাবে।
    bid দিলে বটের প্যানেল, না দিলে বট তালিকা লাইভ হবে।"""
    uid = uid_of(update)
    if update.callback_query:
        q = update.callback_query

        async def send(text: str, markup=None, live: bool = False, bid: Optional[str] = None):
            try:
                await q.edit_message_text(text, reply_markup=markup)
            except Exception as e:
                if "not modified" not in str(e).lower():
                    raise
            msg = q.message
            if msg is None:
                return
            screen[msg.chat_id] = msg.message_id
            if live:
                set_live(uid, msg.chat_id, msg.message_id, bid)
            else:
                clear_live(uid, msg.message_id)
    else:
        async def send(text: str, markup=None, live: bool = False, bid: Optional[str] = None):
            m = await say(update, text, reply_markup=markup)
            if live:
                set_live(uid, m.chat_id, m.message_id, bid)
    return send


async def say(update: Update, *args, **kwargs):
    """উত্তর পাঠায় এবং পরে মোছার জন্য মনে রাখে।"""
    if isinstance(kwargs.get("reply_markup"), ReplyKeyboardMarkup):
        kwargs.pop("reply_markup")
    m = await message_of(update).reply_text(*args, **kwargs)
    screen[chat_id_of(update)] = m.message_id
    return m


# ================= অ্যাকশনসমূহ =================
async def run_action(action: str, update: Update, context: ContextTypes.DEFAULT_TYPE):
    send = make_send(update)
    uid = uid_of(update)
    db = load_db()
    user = get_user(db, uid)

    if action == "upload_py":
        if not has_access(uid, user):
            await send(no_panel_text(user), back_markup())
            return
        if not can_add_bot(uid):
            await send(bot_limit_text(uid), bots_back_markup())
            return
        context.user_data["state"] = "py"
        await send("📤 তোমার Python (.py) কোড ফাইলটি পাঠাও।", back_markup())

    elif action == "hosting":
        await send(bots_list_text(uid), bots_list_markup(uid), live=True, bid=None)

    elif action == "plans":
        await send(
            f"📦 হোস্টিং প্ল্যান\n\nতোমার ব্যালেন্স: {user['balance']} টাকা\n{timer_line(uid, user)}",
            plans_markup(user),
        )

    elif action == "deposit":
        context.user_data.pop("dep", None)
        if update.message:
            old = context.user_data.pop("dep_msg", None)
            await safe_delete(context, chat_id_of(update), old)
        cfg = get_config(load_db())
        if not cfg["deposit_enabled"]:
            await send("🔴 ডিপোজিট এখন বন্ধ আছে। পরে আবার চেষ্টা করো।")
        elif not active_methods(cfg):
            await send("⚠️ এখনো কোনো পেমেন্ট নাম্বার যোগ করা হয়নি।")
        else:
            sent = await context.bot.send_message(
                chat_id_of(update),
                f"➕ ডিপোজিট\n{LINE}\nপেমেন্ট মেথড বেছে নাও 👇",
                reply_markup=deposit_methods_markup(cfg),
            )
            context.user_data["dep_msg"] = sent.message_id
            screen[chat_id_of(update)] = sent.message_id
            if update.message:
                await safe_delete(context, chat_id_of(update), message_of(update).message_id)

    elif action == "withdraw":
        cfg = get_config(load_db())
        if not cfg["withdraw_enabled"]:
            await send("❌ উইথড্র এখন বন্ধ আছে। অ্যাডমিন চালু করলে আবার পাবে।")
        else:
            context.user_data["state"] = "withdraw"
            await send(
                f"🏧 উইথড্র\n\nতোমার ব্যালেন্স: {user['balance']} টাকা\n"
                f"সর্বনিম্ন উইথড্র: {cfg['withdraw_min']} টাকা\n\n"
                "কত টাকা তুলতে চাও, সেই সংখ্যাটি লেখো।"
            )

    elif action == "history":
        rows = user.get("history", [])[-20:]
        if not rows:
            body = "কোনো হিস্টোরি নেই।"
        else:
            lines = [
                f"{r['time']} | {HISTORY_LABELS.get(r['type'], '')} | {r['amount']} টাকা | {r['status']}"
                for r in reversed(rows)
            ]
            body = "\n".join(lines)
        await send("📜 হিস্টোরি (সর্বশেষ ২০টি)\n\n" + body)

    elif action == "support":
        text, markup = support_screen()
        await send(text, markup)

    elif action == "referral":
        db = load_db()
        cfg = get_config(db)
        link = f"https://t.me/{context.bot.username}?start={uid}"
        count = sum(1 for u in db["users"].values() if u.get("referred_by") == uid)
        earned = sum(h["amount"] for h in user.get("history", []) if h["type"] == "referral")
        await send(
            "👥 রেফারেল\n\n"
            f"তোমার রেফারেল লিংক:\n{link}\n\n"
            f"প্রথম ডিপোজিটে বোনাস: {cfg['ref_bonus']} টাকা\n"
            f"প্রতি ডিপোজিটে কমিশন: {cfg['ref_percent']}%\n\n"
            f"মোট রেফার করা ইউজার: {count} জন\n"
            f"মোট রেফারেল আয়: {earned} টাকা"
        )

    elif action == "admin":
        if uid != get_admin_id():
            await send("⛔ এই অংশ শুধু অ্যাডমিনের জন্য।")
        else:
            await send("🛠 অ্যাডমিন প্যানেল:", admin_panel_markup())


# ================= লোডিং ও চালু =================
async def drop_upload(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """ইউজারের পাঠানো ফাইল ও আগের স্ক্রিন চ্যাট থেকে সরায়।"""
    chat_id = chat_id_of(update)
    old = screen.pop(chat_id, None)
    if old:
        clear_live(uid_of(update), old)
        await safe_delete(context, chat_id, old)
    await safe_delete(context, chat_id, message_of(update).message_id)


async def cancel_upload(update: Update, context: ContextTypes.DEFAULT_TYPE, reason: str, markup=None):
    await drop_upload(update, context)
    sent = await context.bot.send_message(
        chat_id_of(update), f"❌ ফাইল বাতিল হয়েছে\n\n{reason}", reply_markup=markup
    )
    screen[chat_id_of(update)] = sent.message_id


def loading_text(percent: int) -> str:
    """প্রিমিয়াম লোডিং স্ক্রিন।"""
    filled = percent * 12 // 100
    bar = "█" * filled + "░" * (12 - filled)
    steps = [(0, "📥 ফাইল গ্রহণ"), (27, "🔍 কোড যাচাই"), (58, "⚙️ সার্ভার প্রস্তুত"), (89, "🚀 চালুর প্রস্তুতি")]
    reached = [n for n, (start, _) in enumerate(steps) if percent >= start]
    current = reached[-1]
    lines = []
    for n, (_, label) in enumerate(steps):
        mark = "✅" if n < current or percent == 100 else ("⏳" if n == current else "▫️")
        lines.append(f"{mark} {label}")
    return (
        f"💎 <b>PREMIUM UPLOAD</b> 💎\n{LINE}\n"
        f"<code>{bar}</code>  <b>{percent}%</b>\n{LINE}\n" + "\n".join(lines)
    )


async def loading_then_start(update: Update, context: ContextTypes.DEFAULT_TYPE, uid: int, bid: str, note: str = ""):
    chat_id = chat_id_of(update)
    msg = await context.bot.send_message(chat_id, loading_text(0), parse_mode="HTML")
    for percent in (12, 27, 43, 58, 74, 89, 100):
        await asyncio.sleep(0.5)
        try:
            await msg.edit_text(loading_text(percent), parse_mode="HTML")
        except Exception:
            pass
    await asyncio.sleep(0.5)

    await drop_upload(update, context)

    try:
        if is_running(uid, bid):
            stop_proc(uid, bid)
        ok, text = await try_start(uid, bid)
    except Exception as e:
        print("বট চালু করা যায়নি:", repr(e))
        ok, text = False, "❌ বট চালু করতে সমস্যা হয়েছে।"

    head = "🎉 সাকসেস!" if ok else "❌ বাতিল হয়েছে"
    extra = f"\n{note}" if note else ""
    await msg.edit_text(
        f"{head}{extra}\n\n{text}\n\n{bot_info_text(uid, bid)}"[:4000],
        reply_markup=host_panel_markup(uid, bid),
    )
    screen[chat_id] = msg.message_id
    set_live(uid, msg.chat_id, msg.message_id, bid)


# ================= কমান্ড =================
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data.clear()
    kb_mode[chat_id_of(update)] = "menu"
    uid = uid_of(update)
    db = load_db()
    if str(uid) not in db["users"]:
        ref_raw = context.args[0] if context.args else ""
        if ref_raw.isdigit() and int(ref_raw) != uid and ref_raw in db["users"]:
            get_user(db, uid)["referred_by"] = int(ref_raw)
            save_db(db)
    ch = pending_channel(uid, db)
    if ch:
        await message_of(update).reply_text(join_text(ch), reply_markup=join_markup(ch))
        return
    await message_of(update).reply_text("স্বাগতম! নিচের মেনু থেকে একটি অপশন বেছে নাও:", reply_markup=main_keyboard(uid))


async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if uid_of(update) != get_admin_id():
        await message_of(update).reply_text("⛔ এই কমান্ড শুধু অ্যাডমিনের জন্য।")
        return
    await message_of(update).reply_text("🛠 অ্যাডমিন প্যানেল:", reply_markup=admin_panel_markup())


def give_referral_reward(db: dict, target: dict, amount: int):
    """ইউজারের ডিপোজিট সফল হলে রেফারারকে বোনাস/কমিশন দেয়। (referrer_id, reward) বা None ফেরত দেয়।"""
    referrer_id = target.get("referred_by")
    if not referrer_id:
        return None
    cfg = get_config(db)
    reward = int(amount * cfg["ref_percent"] / 100)
    if not target.get("ref_bonus_given"):
        reward += cfg["ref_bonus"]
        target["ref_bonus_given"] = True
    if reward <= 0:
        return None
    referrer = get_user(db, referrer_id)
    referrer["balance"] += reward
    referrer["history"].append({"type": "referral", "amount": reward, "status": "সফল", "time": now_str()})
    return referrer_id, reward


async def addbalance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """অ্যাডমিন কমান্ড: /addbalance <user_id> <amount>"""
    if uid_of(update) != get_admin_id():
        await message_of(update).reply_text("⛔ এই কমান্ড শুধু অ্যাডমিনের জন্য।")
        return
    try:
        uid, amount = int(context.args[0]), int(context.args[1])
    except (IndexError, ValueError):
        await message_of(update).reply_text("ব্যবহার: /addbalance <user_id> <amount>")
        return
    db = load_db()
    target = get_user(db, uid)
    target["balance"] += amount
    matched = False
    for entry in reversed(target["history"]):
        if entry["type"] == "deposit" and entry["status"] == "অপেক্ষমাণ" and entry["amount"] == amount:
            entry["status"] = "সফল"
            matched = True
            break

    referral_reward = give_referral_reward(db, target, amount) if matched else None
    save_db(db)
    await message_of(update).reply_text(f"✅ {uid} এর ব্যালেন্সে {amount} টাকা যোগ হয়েছে।")
    await context.bot.send_message(uid, f"💰 তোমার অ্যাকাউন্টে {amount} টাকা যোগ হয়েছে।")
    if referral_reward:
        ref_id, reward = referral_reward
        try:
            await context.bot.send_message(ref_id, f"🎉 তোমার রেফার করা ইউজারের ডিপোজিটে তুমি {reward} টাকা রেফারেল বোনাস পেয়েছ।")
        except Exception:
            pass


# ================= ইউজারের বট-অ্যাকশন =================
async def bot_action(data: str, context: ContextTypes.DEFAULT_TYPE, uid: int, send, query):
    """data = bot_<act>_<bid>"""
    _, act, bid = data.split("_", 2)
    user = get_user(load_db(), uid)
    bot = user["bots"].get(bid)
    if not bot:
        await send("❌ বটটি পাওয়া যায়নি।", bots_back_markup())
        return
    context.user_data["bid"] = bid
    panel = host_panel_markup(uid, bid)

    if act == "open":
        await send(bot_info_text(uid, bid), panel, live=True, bid=bid)

    elif act == "start":
        if not has_access(uid, user):
            await send(no_panel_text(user), panel)
        elif not script_path(uid, bid).exists():
            await send("❌ এই বটের কোনো কোড নেই।", panel)
        else:
            ok, text = await try_start(uid, bid)
            await send((text + "\n\n" + bot_info_text(uid, bid))[:4000], panel, live=True, bid=bid)

    elif act == "stop":
        stop_proc(uid, bid)
        await send("⏹ বট বন্ধ করা হয়েছে।\n\n" + bot_info_text(uid, bid), panel, live=True, bid=bid)

    elif act == "code":
        if not script_path(uid, bid).exists():
            await send("❌ কোনো কোড নেই।", panel)
            return
        code = script_path(uid, bid).read_text(encoding="utf-8")
        shown = code[:MAX_CODE_SHOW]
        note = "\n\n(কোড বড়, তাই প্রথম অংশ দেখানো হলো।)" if len(code) > MAX_CODE_SHOW else ""
        await query.message.reply_text(f"📄 {bot_title(bot)} এর কোড:\n\n{shown}{note}")

    elif act == "log":
        status = "🟢 চলছে" if is_running(uid, bid) else "🔴 বন্ধ"
        await query.message.reply_text(f"{bot_title(bot)} | স্ট্যাটাস: {status}\n\n{read_log_tail(uid, bid, 3000)}")

    elif act == "edit":
        context.user_data["state"] = "edit"
        await send("✏️ নতুন .py ফাইলটি পাঠাও। এই বটের আগের কোড বদলে যাবে।", bot_back_markup(bid))

    elif act == "update":
        if not has_access(uid, user):
            await send(no_panel_text(user), panel)
            return
        context.user_data["state"] = "update"
        await send(
            "🔄 আপডেটের .py ফাইলটি পাঠাও।\n\n"
            "আগের কোড নিরাপদে রাখা হবে (↩️ দিয়ে ফেরত আনা যাবে)।\n"
            "নতুন কোডে টোকেন না থাকলে আগের টোকেনই বসবে।\n"
            "আপডেটের পর বট নিজে থেকে নতুনভাবে চালু হবে।",
            bot_back_markup(bid),
        )

    elif act == "rollback":
        backup = bot_dir(uid, bid) / "main.py.bak"
        if not backup.exists():
            await send("❌ আগের কোনো ভার্সন নেই।", panel)
            return
        if not has_access(uid, user):
            await send(no_panel_text(user), panel)
            return
        stop_proc(uid, bid)
        shutil.copy(backup, script_path(uid, bid))
        ok, text = await try_start(uid, bid)
        await send(
            ("↩️ আগের ভার্সনে ফিরে যাওয়া হয়েছে।\n\n" + text + "\n\n" + bot_info_text(uid, bid))[:4000],
            panel,
            live=True,
            bid=bid,
        )

    elif act == "token":
        context.user_data["state"] = "token"
        await send("🔑 এই বটের নতুন টোকেনটি লেখো।", bot_back_markup(bid))

    elif act == "del":
        await send(
            f"🗑 '{bot_title(bot)}' বটটি ডিলিট করতে চাও?\n"
            "কোড ও লগ সব মুছে যাবে, ফেরত আনা যাবে না।",
            InlineKeyboardMarkup([
                [btn("✅ হ্যাঁ, ডিলিট করো", f"bot_delok_{bid}", "danger")],
                [btn("❌ না, ফিরে যাও", f"bot_open_{bid}")],
            ]),
        )

    elif act == "delok":
        name = delete_bot(uid, bid)
        context.user_data["bid"] = None
        await send(
            f"🗑 '{name}' বটটি ডিলিট করা হয়েছে।\n\n" + bots_list_text(uid),
            bots_list_markup(uid),
            live=True,
            bid=None,
        )


# ================= ইনলাইন বাটন হ্যান্ডলার =================
async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    data = query.data
    uid = query.from_user.id
    if query.message is None:
        # পুরোনো/অ্যাক্সেস না থাকা মেসেজের বাটন: নতুন করে মেনু পাঠাও
        await context.bot.send_message(uid, "এই বাটনটি আর ব্যবহারযোগ্য নেই। নিচের মেনু থেকে আবার বেছে নাও।", reply_markup=main_keyboard(uid))
        return
    send = make_send(update)

    if data == "verify":
        db = load_db()
        ch = get_config(db).get("required_channel")
        if not ch:
            await send("✅ এখন কোনো চ্যানেল লাগবে না।")
            await query.message.reply_text("নিচের মেনু থেকে একটি অপশন বেছে নাও:", reply_markup=main_keyboard(uid))
        elif await is_channel_member(context.bot, ch, uid):
            get_user(db, uid)["verified_channel"] = ch
            save_db(db)
            await send("✅ যাচাই সফল! এখন সব অপশন ব্যবহার করতে পারবে।")
            await query.message.reply_text("নিচের মেনু থেকে একটি অপশন বেছে নাও:", reply_markup=main_keyboard(uid))
        else:
            await send(join_text(ch) + "\n\n❌ এখনো জয়েন পাওয়া যায়নি।", join_markup(ch))
        return

    if data.startswith("wd_done_"):
        if uid != get_admin_id():
            await send("⛔ এটি শুধু অ্যাডমিন করতে পারবে।")
            return
        _, _, target_uid, idx = data.split("_")
        db = load_db()
        hist = get_user(db, int(target_uid)).get("history", [])
        i = int(idx)
        if 0 <= i < len(hist):
            hist[i]["status"] = "পরিশোধ হয়েছে"
            save_db(db)
            await context.bot.send_message(int(target_uid), f"✅ তোমার {hist[i]['amount']} টাকা উইথড্র পরিশোধ হয়েছে।")
            await send("✅ উইথড্র পরিশোধ হিসেবে চিহ্নিত হয়েছে।")
        else:
            await send("❌ অনুরোধটি পাওয়া যায়নি।")
        return

    if data.startswith(("dep_ok_", "dep_no_")):
        if uid != get_admin_id():
            await query.message.reply_text("⛔ এটি শুধু অ্যাডমিন করতে পারবে।")
            return
        try:
            _, action, target_uid, idx = data.split("_")
            target_uid, idx = int(target_uid), int(idx)
        except ValueError:
            return
        msg = query.message
        if msg.photo or msg.document:
            async def send(text, markup=None):
                await query.edit_message_caption(caption=text, reply_markup=markup)
        db = load_db()
        target = get_user(db, target_uid)
        hist = target["history"]
        if not (0 <= idx < len(hist)) or hist[idx].get("type") != "deposit":
            await send("❌ ডিপোজিট অনুরোধটি পাওয়া যায়নি।")
            return
        entry = hist[idx]
        amount = entry["amount"]
        name = entry.get("name") or str(target_uid)
        if entry["status"] != "অপেক্ষমাণ":
            await send(deposit_text(name, target_uid, amount, f"ℹ️ এটি আগেই হয়ে গেছে: {entry['status']}"))
            return

        referral_reward = None
        if action == "ok":
            entry["status"] = "সফল"
            target["balance"] += amount
            referral_reward = give_referral_reward(db, target, amount)
            result = "✅ সাকসেস — ইউজারের ব্যালেন্সে যোগ হয়েছে।"
            user_msg = f"💰 তোমার {amount} টাকার ডিপোজিট সফল হয়েছে। ব্যালেন্সে যোগ হয়ে গেছে।"
        else:
            entry["status"] = "বাতিল"
            result = "❌ বাতিল — ডিপোজিট ক্যান্সেল করা হয়েছে।"
            user_msg = f"❌ তোমার {amount} টাকার ডিপোজিট অনুরোধ বাতিল করা হয়েছে। সমস্যা থাকলে সাপোর্টে যোগাযোগ করো।"
        save_db(db)

        await send(deposit_text(name, target_uid, amount, result))
        try:
            await context.bot.send_message(target_uid, user_msg)
        except Exception:
            pass
        if referral_reward:
            ref_id, reward = referral_reward
            try:
                await context.bot.send_message(ref_id, f"🎉 তোমার রেফার করা ইউজারের ডিপোজিটে তুমি {reward} টাকা রেফারেল বোনাস পেয়েছ।")
            except Exception:
                pass
        return

    if data == "adm_pay" or data.startswith("adm_pay_"):
        if uid != get_admin_id():
            await send("⛔ এটি শুধু অ্যাডমিন করতে পারবে।")
            return
        context.user_data["state"] = None
        db = load_db()
        cfg = get_config(db)
        if data == "adm_pay_toggle":
            cfg["deposit_enabled"] = not cfg["deposit_enabled"]
            save_db(db)
        elif data.startswith("adm_pay_del_"):
            cfg["pay_numbers"].pop(data[len("adm_pay_del_"):], None)
            save_db(db)
        elif data.startswith("adm_pay_set_"):
            method = data[len("adm_pay_set_"):]
            context.user_data["state"] = "pay_number"
            context.user_data["pay_method"] = method
            await send(f"✏️ {PAY_METHODS[method]} নাম্বার লেখো (১১ সংখ্যা)।", back_markup())
            return
        await send(pay_admin_text(), pay_admin_markup())
        return

    if data != "verify":
        ch = pending_channel(uid, load_db())
        if ch:
            await send(join_text(ch), join_markup(ch))
            return

    if data.startswith("dp_"):
        await deposit_callback(data, update, context)
        return

    if data == "back":
        context.user_data.clear()
        chat_id = chat_id_of(update)
        clear_live(uid, query.message.message_id)
        screen.pop(chat_id, None)
        old = menu_msg.pop(chat_id, None)
        kb_mode[chat_id] = "menu"
        # নতুন মেসেজ পাঠালে তবেই নিচের মেনু বাটন আবার নামে
        sent = await context.bot.send_message(
            chat_id, "নিচের মেনু থেকে একটি অপশন বেছে নাও 👇", reply_markup=main_keyboard(uid)
        )
        menu_msg[chat_id] = sent.message_id
        await safe_delete(context, chat_id, query.message.message_id)
        await safe_delete(context, chat_id, old)

    elif data == "bots":
        await send(bots_list_text(uid), bots_list_markup(uid), live=True, bid=None)

    elif data == "bot_new":
        user = get_user(load_db(), uid)
        if not has_access(uid, user):
            await send(no_panel_text(user), bots_back_markup())
        elif not can_add_bot(uid):
            await send(bot_limit_text(uid), bots_back_markup())
        else:
            context.user_data["state"] = "py"
            await send("📤 তোমার Python (.py) কোড ফাইলটি পাঠাও।", bots_back_markup())

    elif data.startswith("bot_"):
        await bot_action(data, context, uid, send, query)

    elif data == "plan_trial":
        db = load_db()
        cfg = get_config(db)
        user = get_user(db, uid)
        if not cfg["trial_enabled"]:
            await send("❌ ফ্রি প্যানেল এখন বন্ধ আছে।", plans_markup(user))
        elif user["trial_used"]:
            await send("❌ ফ্রি প্যানেল আগেই নেওয়া হয়েছে।", plans_markup(user))
        else:
            user["plan"] = "trial"
            user["expiry"] = (datetime.now() + timedelta(hours=cfg["trial_hours"])).isoformat()
            user["trial_used"] = True
            save_db(db)
            await send(
                f"🎁 {cfg['trial_hours']} ঘন্টা ফ্রি প্যানেল চালু হয়েছে। সর্বোচ্চ {cfg['trial_bots']}টি বট হোস্ট করতে পারবে।",
                back_markup(),
            )

    elif data.startswith("plan_"):
        key = data.split("_", 1)[1]
        db = load_db()
        plan = get_plans(db).get(key)
        user = get_user(db, uid)
        if not plan:
            await send("প্যানেলটি পাওয়া যায়নি।", back_markup())
        elif user["balance"] < plan["price"]:
            await send(
                f"❌ পর্যাপ্ত ব্যালেন্স নেই।\nপ্রয়োজন: {plan['price']} টাকা, আছে: {user['balance']} টাকা।",
                back_markup(),
            )
        else:
            user["balance"] -= plan["price"]
            user["plan"] = key
            user["expiry"] = (datetime.now() + timedelta(days=plan["days"])).isoformat()
            save_db(db)
            await send(
                f"✅ {plan['name']} কেনা হয়েছে। মেয়াদ {plan['days']} দিন, সর্বোচ্চ {plan_bots(plan)}টি বট।\n\n"
                "🚀 অটো হোস্টিং থেকে বট চালু করো।",
                back_markup(),
            )

    elif data.startswith("adm_"):
        if uid != get_admin_id():
            await send("⛔ এই অংশ শুধু অ্যাডমিনের জন্য।", back_markup())

        elif data == "adm_self":
            context.user_data["state"] = None
            await send("🧩 বটের কোড আপডেট:", self_update_markup())

        elif data == "adm_self_get":
            with open(SELF_PATH, "rb") as f:
                await context.bot.send_document(uid, f, filename=SELF_PATH.name, caption="⚠️ এই ফাইল কাউকে দিও না।")

        elif data == "adm_self_put":
            context.user_data["state"] = "self_update"
            await send("📤 পুরো নতুন কোডটি .py ফাইল হিসেবে পাঠাও।", self_update_markup())

        elif data == "adm_self_undo":
            context.user_data["state"] = None
            if not SELF_BACKUP.exists():
                await send("❌ আগের কোনো ভার্সন নেই।", self_update_markup())
            else:
                shutil.copy(SELF_BACKUP, SELF_PATH)
                github = await asyncio.to_thread(push_to_github, SELF_PATH.read_bytes())
                await send(f"↩️ আগের ভার্সন বসানো হয়েছে।\n{github}\nবট রিস্টার্ট হচ্ছে...")
                request_restart(context.application)

        elif data == "adm_members":
            db = load_db()
            lines = [
                f"{k} | {v['balance']} টাকা | {plan_name(v)} | বট: {len(v.get('bots', {}))}"
                for k, v in db["users"].items()
            ] or ["কোনো সদস্য নেই।"]
            await send("👥 সদস্য তালিকা (ID | ব্যালেন্স | প্যানেল | বট):\n\n" + "\n".join(lines[:50]), admin_panel_markup())

        elif data == "adm_bots":
            await send(admin_bots_text(), admin_bots_markup())

        elif data == "adm_trial":
            await send(trial_text(), trial_markup())

        elif data == "adm_trial_toggle":
            db = load_db()
            cfg = get_config(db)
            cfg["trial_enabled"] = not cfg["trial_enabled"]
            save_db(db)
            await send(trial_text(), trial_markup())

        elif data.startswith("adm_bot_"):
            owner, bid = parse_owner_bid(data, "adm_bot_")
            view = admin_bot_view(owner, bid)
            if view:
                await send(*view)
            else:
                await send("❌ বটটি পাওয়া যায়নি।", admin_bots_markup())

        elif data.startswith("adm_bstop_"):
            owner, bid = parse_owner_bid(data, "adm_bstop_")
            view = admin_bot_view(owner, bid)
            if not view:
                await send("❌ বটটি পাওয়া যায়নি।", admin_bots_markup())
            else:
                stop_proc(owner, bid)
                await notify(context, owner, f"⏹ অ্যাডমিন তোমার বট '{bot_title(get_user(load_db(), owner)['bots'][bid])}' বন্ধ করেছে।")
                await send(*admin_bot_view(owner, bid))

        elif data.startswith("adm_bblock_"):
            owner, bid = parse_owner_bid(data, "adm_bblock_")
            db = load_db()
            bot = get_user(db, owner)["bots"].get(bid)
            if not bot:
                await send("❌ বটটি পাওয়া যায়নি।", admin_bots_markup())
            else:
                bot["blocked"] = not bot.get("blocked")
                save_db(db)
                if bot["blocked"]:
                    stop_proc(owner, bid)
                    await notify(context, owner, f"⛔ অ্যাডমিন তোমার বট '{bot_title(bot)}' ব্লক করেছে। এটি এখন বন্ধ এবং চালু করা যাবে না।")
                else:
                    await notify(context, owner, f"🔓 অ্যাডমিন তোমার বট '{bot_title(bot)}' আনব্লক করেছে। এখন আবার চালু করতে পারবে।")
                await send("✅ আপডেট হয়েছে।\n\n" + admin_bot_view(owner, bid)[0], admin_bot_view(owner, bid)[1])

        elif data.startswith("adm_bdel_"):
            owner, bid = parse_owner_bid(data, "adm_bdel_")
            bot = get_user(load_db(), owner)["bots"].get(bid)
            if not bot:
                await send("❌ বটটি পাওয়া যায়নি।", admin_bots_markup())
            else:
                await send(
                    f"🗑 '{bot_title(bot)}' (ইউজার {owner}) বটটি ডিলিট করতে চাও?\nফেরত আনা যাবে না।",
                    InlineKeyboardMarkup([
                        [btn("✅ হ্যাঁ, ডিলিট করো", f"adm_bdelok_{owner}_{bid}", "danger")],
                        [btn("❌ না", f"adm_bot_{owner}_{bid}")],
                    ]),
                )

        elif data.startswith("adm_bdelok_"):
            owner, bid = parse_owner_bid(data, "adm_bdelok_")
            name = delete_bot(owner, bid)
            await notify(context, owner, f"🗑 অ্যাডমিন তোমার বট '{name}' ডিলিট করেছে।")
            await send(f"🗑 '{name}' বটটি ডিলিট করা হয়েছে।\n\n" + admin_bots_text(), admin_bots_markup())

        elif data == "adm_pending":
            db = load_db()
            pending = []
            for uid_str, u in db["users"].items():
                for i, h in enumerate(u.get("history", [])):
                    if h.get("type") == "deposit" and h.get("status") == "অপেক্ষমাণ":
                        pending.append((int(uid_str), i, h))
            if not pending:
                await send("✅ কোনো পেন্ডিং ডিপোজিট নেই।", admin_panel_markup())
            else:
                await send(f"⏳ {len(pending)}টি পেন্ডিং ডিপোজিট। নিচে দেখো:", admin_panel_markup())
                for t_uid, i, h in pending[:20]:
                    await send_deposit_to_admin(context, t_uid, i, h)

        elif data == "adm_setid":
            context.user_data["state"] = "admin_id"
            await send("🆔 নতুন অ্যাডমিন আইডি লেখো (শুধু সংখ্যা)।", back_markup())

        elif data == "adm_addhelp":
            await send("➕ ব্যালেন্স যোগ করতে লেখো:\n/addbalance <user_id> <amount>", admin_panel_markup())

        elif data == "adm_set":
            await send(settings_text(), settings_markup())

        elif data in ("adm_wd_toggle", "adm_chan_off"):
            db = load_db()
            cfg = get_config(db)
            if data == "adm_wd_toggle":
                cfg["withdraw_enabled"] = not cfg["withdraw_enabled"]
            else:
                cfg["required_channel"] = None
            save_db(db)
            await send(settings_text(), settings_markup())

        elif data == "adm_icons":
            context.user_data["state"] = None
            await send("🎨 কোন বাটনে প্রিমিয়াম ইমোজি বসাবে?", icons_markup())

        elif data.startswith("adm_icon_"):
            name = ICON_BUTTONS[int(data[len("adm_icon_"):])]
            context.user_data["state"] = "icon_set"
            context.user_data["icon_name"] = name
            await send(f"'{name}' এর ইমোজি আইডি পাঠাও।\nমুছতে 0 লেখো।", back_markup())

        elif data.startswith("adm_num_"):
            key = data[len("adm_num_"):]
            if key in NUMBER_SETTINGS:
                label, low, _ = NUMBER_SETTINGS[key]
                context.user_data["state"] = "num_set"
                context.user_data["num_key"] = key
                await send(f"✏️ {label} কত হবে, সংখ্যাটি লিখে পাঠাও। (সর্বনিম্ন {low})", back_markup())

        elif data == "adm_sup_set":
            context.user_data["state"] = "support_set"
            await send(
                "🆘 সাপোর্ট আইডি লেখো, যেমন @mysupport।\n"
                "ইউজার সাপোর্ট বাটনে চাপ দিলে এই আইডিতে সরাসরি যোগাযোগ করতে পারবে।",
                back_markup(),
            )

        elif data == "adm_chan_set":
            context.user_data["state"] = "channel_set"
            await send(
                "📢 জয়েন চ্যানেলের ইউজারনেম লেখো, যেমন @mychannel।\n"
                "মনে রেখো: বটকে ওই চ্যানেলের অ্যাডমিন বানাতে হবে, নইলে যাচাই হবে না।",
                back_markup(),
            )

        elif data == "adm_packages":
            await send(packages_text(), packages_admin_markup())

        elif data == "adm_panel":
            await send("🛠 অ্যাডমিন প্যানেল:", admin_panel_markup())

        elif data == "adm_addpkg":
            context.user_data["state"] = "pkg_add"
            await send(
                "➕ নতুন প্যাকেজের তথ্য এক লাইনে লেখো:\n"
                "নাম | দাম (টাকা) | মেয়াদ (দিন) | বট সংখ্যা\n\n"
                "যেমন: স্ট্যান্ডার্ড | 150 | 30 | 3",
                back_markup(),
            )

        elif data.startswith("adm_delpkg_"):
            key = data[len("adm_delpkg_"):]
            db = load_db()
            plans = get_plans(db)
            if key in plans:
                name = plans.pop(key)["name"]
                save_db(db)
                await send(f"🗑 '{name}' প্যাকেজ মুছে ফেলা হয়েছে।", packages_admin_markup())
            else:
                await send("❌ প্যাকেজটি পাওয়া যায়নি।", packages_admin_markup())

        elif data == "adm_stopall":
            stopped = 0
            for key in list(processes.keys()):
                owner, bid = key.split(":", 1)
                if is_running(int(owner), bid):
                    stop_proc(int(owner), bid)
                    stopped += 1
            await send(f"⏹ {stopped}টি বট বন্ধ করা হয়েছে।", admin_panel_markup())


# ================= ফাইল হ্যান্ডলার =================
async def document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = uid_of(update)
    state = context.user_data.get("state")

    if state == "self_update" and uid == get_admin_id():
        await receive_self_update(update, context)
        return

    ch = pending_channel(uid, load_db())
    if ch:
        await message_of(update).reply_text(join_text(ch), reply_markup=join_markup(ch))
        return

    if state == "dep_shot":
        file = update.message.document
        if (file.mime_type or "").startswith("image/"):
            await receive_screenshot(update, context, file.file_id, "document")
        else:
            await message_of(update).reply_text("❌ শুধু ছবি (স্ক্রিনশট) পাঠাও।")
        return

    if state not in ("py", "edit", "update"):
        await cancel_upload(update, context, "আগে নিচের মেনু থেকে 🐍 Python কোড আপলোড বেছে নাও।", back_markup())
        return

    db = load_db()
    user = get_user(db, uid)
    if not has_access(uid, user):
        context.user_data["state"] = None
        await cancel_upload(update, context, no_panel_text(user), back_markup())
        return

    doc = update.message.document
    if not (doc.file_name or "").lower().endswith(".py"):
        await cancel_upload(
            update, context,
            "⚠️ আপনার ফাইলটি ভুল। শুধু Python ফাইল হোস্টিং হবে।\n\n"
            "ফাইলের নামের শেষে .py লিখে সেভ করুন (যেমন: bot.py), তারপর আবার আপলোড করুন।",
            back_markup(),
        )
        return

    if state == "py":
        if not can_add_bot(uid):
            context.user_data["state"] = None
            await cancel_upload(update, context, bot_limit_text(uid), back_markup())
            return
        bid = add_bot(uid, Path(doc.file_name).stem)
    else:
        bid = context.user_data.get("bid")
        if not bid or not get_user(load_db(), uid)["bots"].get(bid):
            context.user_data["state"] = None
            await cancel_upload(update, context, "বটটি পাওয়া যায়নি। আবার বট বেছে নাও।", back_markup())
            return

    context.user_data["state"] = None
    context.user_data["bid"] = bid

    incoming = bot_dir(uid, bid) / "incoming.py"
    incoming.parent.mkdir(parents=True, exist_ok=True)
    try:
        tg_file = await doc.get_file()
        await tg_file.download_to_drive(incoming)
    except Exception as e:
        print("ফাইল ডাউনলোড হয়নি:", repr(e))
        if state == "py":
            delete_bot(uid, bid)
        await cancel_upload(update, context, "ফাইল নামানো যায়নি। আবার চেষ্টা করো।", back_markup())
        return

    # ভেতরের কোড আসলেই Python কি না (কোড চালানো হয় না, শুধু গঠন দেখা হয়)
    try:
        compile(incoming.read_bytes(), "bot.py", "exec")
    except (SyntaxError, ValueError) as e:
        line = f" (লাইন {e.lineno})" if getattr(e, "lineno", None) else ""
        if state == "py":
            delete_bot(uid, bid)
        else:
            incoming.unlink(missing_ok=True)
        context.user_data["state"] = state  # ঠিক ফাইল আবার পাঠাতে পারবে
        await cancel_upload(
            update, context,
            f"⚠️ আপনার ফাইলটি ভুল। এটা সঠিক Python কোড না, অথবা কোডে ভুল আছে{line}।\n\n"
            "সঠিক Python কোড .py নামে সেভ করে আবার পাঠান।",
            back_markup(),
        )
        return

    note = ""
    if state in ("edit", "update"):
        note = f"🔄 কোড আপডেট হয়েছে ({apply_update(uid, bid, incoming)})"
    else:
        incoming.replace(script_path(uid, bid))

    await loading_then_start(update, context, uid, bid, note)


# ================= টেক্সট হ্যান্ডলার =================
async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text.strip()
    state = context.user_data.get("state")

    ch = pending_channel(uid_of(update), load_db())
    if ch:
        await say(update, join_text(ch), reply_markup=join_markup(ch))
        return

    # প্রিমিয়াম আইকন বসানো বাটনের লেখাকে আসল লেখায় ফেরানো
    text = next((full for full in (*MENU_ACTIONS, CANCEL_TEXT) if text == plain(full)), text)

    if text == CANCEL_TEXT:
        dep_msg = context.user_data.get("dep_msg")
        context.user_data.clear()
        await safe_delete(context, chat_id_of(update), dep_msg)
        await say(update, "✅ বাতিল করা হয়েছে।")
        return

    # নিচের মেনুর বাটনে চাপ
    if text in MENU_ACTIONS:
        context.user_data["state"] = None
        await run_action(MENU_ACTIONS[text], update, context)
        return

    # অ্যাডমিন আইডি বদলানো
    if state == "admin_id":
        context.user_data["state"] = None
        kbd = main_keyboard(uid_of(update))
        if uid_of(update) != get_admin_id():
            await say(update, "⛔ এই অংশ শুধু অ্যাডমিনের জন্য।", reply_markup=kbd)
            return
        if not text.isdigit():
            await say(update, "❌ শুধু সংখ্যা লেখো।", reply_markup=kbd)
            return
        db = load_db()
        db.setdefault("config", {})["admin_id"] = int(text)
        save_db(db)
        await say(update, 
            f"✅ নতুন অ্যাডমিন আইডি সেট হয়েছে: {text}\n"
            "নতুন আইডির অ্যাকাউন্টে /start দিলে অ্যাডমিন বাটন দেখাবে।",
            reply_markup=kbd,
        )
        return

    # টোকেন বদলানো (নির্দিষ্ট বটের)
    if state == "token":
        context.user_data["state"] = None
        uid = uid_of(update)
        bid = context.user_data.get("bid")
        if not bid or not get_user(load_db(), uid)["bots"].get(bid):
            await say(update, "❌ বটটি পাওয়া যায়নি।", reply_markup=main_keyboard(uid))
            return
        if not re.match(r"^\d+:[A-Za-z0-9_-]+$", text):
            await say(update, "❌ টোকেনের ফরম্যাট ঠিক নেই। যেমন: 123456:ABC...", reply_markup=host_panel_markup(uid, bid))
            return
        if not script_path(uid, bid).exists():
            await say(update, "❌ আগে কোড আপলোড করো।", reply_markup=host_panel_markup(uid, bid))
            return
        if replace_token(uid, bid, text):
            stop_proc(uid, bid)
            _, result = await try_start(uid, bid)
            await say(update, f"✅ টোকেন বদলানো হয়েছে।\n\n{result}"[:4000], reply_markup=host_panel_markup(uid, bid))
        else:
            await say(update, "❌ কোডে টোকেনের লাইন পাওয়া যায়নি।", reply_markup=host_panel_markup(uid, bid))
        return

    # নতুন হোস্টিং প্যাকেজ যোগ (শুধু অ্যাডমিন)
    if state == "pkg_add":
        context.user_data["state"] = None
        kbd = main_keyboard(uid_of(update))
        if uid_of(update) != get_admin_id():
            await say(update, "⛔ এই অংশ শুধু অ্যাডমিনের জন্য।", reply_markup=kbd)
            return
        parts = [p.strip() for p in text.split("|")]
        valid = (
            len(parts) in (3, 4)
            and parts[0]
            and parts[1].isdigit() and int(parts[1]) > 0
            and parts[2].isdigit() and int(parts[2]) > 0
            and (len(parts) == 3 or (parts[3].isdigit() and int(parts[3]) > 0))
        )
        if not valid:
            await say(update, 
                "❌ ফরম্যাট ঠিক নেই। যেমন: স্ট্যান্ডার্ড | 150 | 30 | 3",
                reply_markup=kbd,
            )
            return
        name, price, days = parts[0], int(parts[1]), int(parts[2])
        bots = int(parts[3]) if len(parts) == 4 else 1
        db = load_db()
        plans = get_plans(db)
        key = "p" + datetime.now().strftime("%Y%m%d%H%M%S%f")
        plans[key] = {"name": name, "price": price, "days": days, "bots": bots}
        save_db(db)
        await say(update, 
            f"✅ নতুন প্যাকেজ যোগ হয়েছে: {name} ({price} টাকা / {days} দিন / {bots} বট)",
            reply_markup=kbd,
        )
        return

    # জয়েন চ্যানেল সেট (শুধু অ্যাডমিন)
    if state == "channel_set":
        context.user_data["state"] = None
        kbd = main_keyboard(uid_of(update))
        if uid_of(update) != get_admin_id():
            await say(update, "⛔ এই অংশ শুধু অ্যাডমিনের জন্য।", reply_markup=kbd)
            return
        if not re.match(r"^@[A-Za-z][A-Za-z0-9_]{4,}$", text):
            await say(update, "❌ ইউজারনেম ঠিক নেই। যেমন: @mychannel", reply_markup=kbd)
            return
        db = load_db()
        get_config(db)["required_channel"] = text
        save_db(db)
        await say(update, 
            f"✅ জয়েন চ্যানেল সেট হয়েছে: {text}\nএখন থেকে নতুন ইউজারদের আগে এই চ্যানেলে জয়েন করতে হবে।",
            reply_markup=kbd,
        )
        return

    # সাপোর্ট আইডি সেট (শুধু অ্যাডমিন)
    if state == "support_set":
        context.user_data["state"] = None
        kbd = main_keyboard(uid_of(update))
        if uid_of(update) != get_admin_id():
            await say(update, "⛔ এই অংশ শুধু অ্যাডমিনের জন্য।", reply_markup=kbd)
            return
        if not re.match(r"^@[A-Za-z][A-Za-z0-9_]{4,}$", text):
            await say(update, "❌ আইডি ঠিক নেই। যেমন: @mysupport", reply_markup=kbd)
            return
        db = load_db()
        get_config(db)["support_id"] = text
        save_db(db)
        await say(update, f"✅ সাপোর্ট আইডি সেট হয়েছে: {text}", reply_markup=kbd)
        return

    # উইথড্র অনুরোধ
    if state == "withdraw":
        context.user_data["state"] = None
        uid = uid_of(update)
        kbd = main_keyboard(uid)
        cfg = get_config(load_db())
        if not cfg["withdraw_enabled"]:
            await say(update, "❌ উইথড্র এখন বন্ধ আছে।", reply_markup=kbd)
            return
        if not text.isdigit() or int(text) <= 0:
            await say(update, "❌ শুধু একটি সঠিক সংখ্যা লেখো। যেমন: 500", reply_markup=kbd)
            return
        amount = int(text)
        db = load_db()
        user = get_user(db, uid)
        if amount < cfg["withdraw_min"]:
            await say(update, f"❌ সর্বনিম্ন উইথড্র {cfg['withdraw_min']} টাকা।", reply_markup=kbd)
            return
        if amount > user["balance"]:
            await say(update, f"❌ ব্যালেন্স যথেষ্ট নেই। আছে: {user['balance']} টাকা।", reply_markup=kbd)
            return
        user["balance"] -= amount
        user["history"].append({"type": "withdraw", "amount": amount, "status": "অপেক্ষমাণ", "time": now_str()})
        idx = len(user["history"]) - 1
        save_db(db)
        await say(update, 
            f"⏳ {amount} টাকা উইথড্রের অনুরোধ পাঠানো হয়েছে। অ্যাডমিন পরিশোধ করলে জানানো হবে।",
            reply_markup=kbd,
        )
        if get_admin_id():
            tg_user = update.effective_user
            await context.bot.send_message(
                get_admin_id(),
                f"🏧 নতুন উইথড্র অনুরোধ\nইউজার: {tg_user.full_name} ({uid})\nপরিমাণ: {amount} টাকা",
                reply_markup=InlineKeyboardMarkup([
                    [btn("✅ পরিশোধ হয়েছে", f"wd_done_{uid}_{idx}", "success")]
                ]),
            )
        return

    if state == "icon_set":
        if uid_of(update) != get_admin_id():
            context.user_data["state"] = None
            return
        await save_icon(update, context, text)
        return

    # অ্যাডমিন: লিখে দেওয়া সংখ্যা সেভ
    if state == "num_set":
        if uid_of(update) != get_admin_id():
            context.user_data["state"] = None
            return
        key = context.user_data.get("num_key")
        label, low, high = NUMBER_SETTINGS[key]
        if not text.isdecimal() or not low <= int(text) <= high:
            await say(update, f"❌ {low} থেকে {high} এর মধ্যে শুধু সংখ্যা লেখো।")
            return
        db = load_db()
        get_config(db)[key] = int(text)
        save_db(db)
        context.user_data["state"] = None
        screen_text, markup = (trial_text(), trial_markup()) if key.startswith("trial") else (settings_text(), settings_markup())
        await say(update, f"✅ {label}: {int(text)} সেভ হয়েছে।\n\n{screen_text}", reply_markup=markup)
        return

    # অ্যাডমিন: পেমেন্ট নাম্বার সেট
    if state == "pay_number":
        if uid_of(update) != get_admin_id():
            context.user_data["state"] = None
            return
        number = "".join(str(int(c)) if c.isdecimal() else c for c in text if c not in " -")
        if not re.fullmatch(r"01[0-9]{9}", number):
            await say(update, "❌ সঠিক ১১ সংখ্যার নাম্বার লেখো। যেমন: 01712345678")
            return
        db = load_db()
        get_config(db)["pay_numbers"][context.user_data["pay_method"]] = number
        save_db(db)
        context.user_data["state"] = None
        await say(update, "✅ নাম্বার সেভ হয়েছে।\n\n" + pay_admin_text(), reply_markup=pay_admin_markup())
        return

    # ডিপোজিটের পরিমাণ
    if state == "dep_amount":
        cfg = get_config(load_db())
        dep = context.user_data.get("dep")
        number = cfg["pay_numbers"].get(dep["method"]) if dep else None
        if not cfg["deposit_enabled"] or not number:
            context.user_data["state"] = None
            await say(update, "🔴 এই মুহূর্তে ডিপোজিট করা যাচ্ছে না।")
            return
        if not text.isdecimal() or int(text) < cfg["deposit_min"]:
            await say(update, f"❌ সর্বনিম্ন ডিপোজিট {cfg['deposit_min']} টাকা। সঠিক সংখ্যা লেখো।")
            return
        chat_id = chat_id_of(update)
        await safe_delete(context, chat_id, message_of(update).message_id)
        await show_payment(context, chat_id, int(text), number)
        return

    if state == "dep_shot":
        await say(update, "📸 লেখা নয়, স্ক্রিনশট (ছবি) পাঠাও।")
        return

    await say(update, "নিচের মেনু থেকে একটি অপশন বেছে নাও:", reply_markup=main_keyboard(uid_of(update)))


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """নতুন উত্তর দেওয়ার পর আগের স্ক্রিন ও ইউজারের লেখাটি মুছে দেয়।"""
    chat_id = chat_id_of(update)
    old = screen.pop(chat_id, None)
    await handle_text(update, context)
    if old and old != screen.get(chat_id):
        clear_live(uid_of(update), old)
        await safe_delete(context, chat_id, old)
    await safe_delete(context, chat_id, message_of(update).message_id)


# ================= ব্যাকগ্রাউন্ড কাজ =================
async def expiry_watcher(app: Application):
    """প্রতি ৩০ সেকেন্ডে মেয়াদ শেষ হওয়া ও হঠাৎ বন্ধ হওয়া বট সামলায়।"""
    while True:
        await asyncio.sleep(30)
        db = load_db()
        for uid_str, user in list(db["users"].items()):
            uid = int(uid_str)
            if uid == get_admin_id():
                continue
            expired = not plan_active(user)
            changed = False
            for bid, bot in list(user.get("bots", {}).items()):
                alive = is_running(uid, bid)
                if expired and (alive or bot.get("running")):
                    # মেয়াদ শেষ: বট বন্ধ করে ইউজারকে একবারই জানাবে
                    stop_proc(uid, bid)
                    changed = True
                    await notify(
                        app,
                        uid,
                        f"⏰ আপনার হোস্টিং প্যানেলের মেয়াদ শেষ হয়ে গেছে, তাই '{bot_title(bot)}' বট বন্ধ হয়ে গেছে।\n\n"
                        "📦 হোস্টিং প্ল্যান থেকে আবার নতুন একটি প্যানেল কিনুন, তারপর বট আবার চালু করুন।",
                    )
                elif bot.get("running") and not alive:
                    set_bot(uid, bid, running=False)
                    changed = True
                    await notify(app, uid, f"⚠️ '{bot_title(bot)}' বটটি হঠাৎ বন্ধ হয়ে গেছে। আবার চালু করুন।")
            if changed:
                await refresh_live(app, uid)


def migrate_legacy() -> None:
    """আগের ভার্সনের (একটি বট প্রতি ইউজার) ডেটাকে নতুন মাল্টি-বট কাঠামোতে আনে।"""
    db = load_db()
    changed = False
    for uid_str, user in db["users"].items():
        legacy_dir = UPLOAD_DIR / uid_str
        legacy_code = legacy_dir / "main.py"
        if legacy_code.exists() and not user.get("bots"):
            bid = new_bid()
            target = legacy_dir / bid
            target.mkdir(parents=True, exist_ok=True)
            shutil.move(str(legacy_code), str(target / "main.py"))
            legacy_log = legacy_dir / "output.log"
            if legacy_log.exists():
                shutil.move(str(legacy_log), str(target / "output.log"))
            user["bots"][bid] = {
                "name": "পুরোনো বট",
                "created": now_str(),
                "running": bool(user.get("running")),
                "pid": user.get("pid"),
                "blocked": False,
                "username": None,
            }
            user["running"] = False
            user["pid"] = None
            changed = True
    if changed:
        save_db(db)


async def post_init(app: Application):
    migrate_legacy()
    try:
        await app.bot.set_my_commands([("start", "মূল মেনু")])
    except Exception as e:
        print("মেনু কমান্ড সেট হয়নি:", e)
    # বট আবার চালু হলে যাদের বট চালু ছিল, মেয়াদ আছে ও ব্লক নেই, সেগুলো নিজে থেকে চালু হবে
    db = load_db()
    for uid_str, user in db["users"].items():
        uid = int(uid_str)
        for bid, bot in user.get("bots", {}).items():
            if bot.get("running") and has_access(uid, user) and not bot.get("blocked") and script_path(uid, bid).exists():
                start_proc(uid, bid)
    app.create_task(expiry_watcher(app))
    app.create_task(live_refresher(app))
    if RESTART_FLAG.exists():
        RESTART_FLAG.unlink()
        await notify(app, get_admin_id(), "✅ বট রিস্টার্ট হয়ে চালু হয়েছে।")


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    """যেকোনো ভুল টার্মিনালে ছাপে এবং অ্যাডমিনকে জানায়।"""
    err = context.error
    detail = "".join(traceback.format_exception(type(err), err, err.__traceback__))
    print("ভুল:", detail)
    try:
        # শেষের অংশে ফাইলের নাম ও লাইন নম্বর থাকে
        await context.bot.send_message(get_admin_id(), f"⚠️ বটে ভুল হয়েছে:\n{detail[-1500:]}")
    except Exception:
        pass


# ================= Render Web Service-এর জন্য পোর্ট =================
class PingHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")

    def do_HEAD(self):
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


def start_web_server() -> None:
    """PORT সেট থাকলে ছোট ওয়েব সার্ভার চালায়, নইলে কিছু করে না।"""
    port = os.environ.get("PORT")
    if port:
        server = ThreadingHTTPServer(("0.0.0.0", int(port)), PingHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()


# ================= মেইন =================
def main():
    start_web_server()
    app = Application.builder().token(BOT_TOKEN).post_init(post_init).build()

    # শুধু ইনবক্সের নতুন মেসেজ: এডিট করা মেসেজ ও চ্যানেল পোস্ট বাদ
    new_private = filters.UpdateType.MESSAGE & filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", start, filters=new_private))
    app.add_handler(CommandHandler("admin", admin_cmd, filters=new_private))
    app.add_handler(CommandHandler("addbalance", addbalance, filters=new_private))
    app.add_handler(CallbackQueryHandler(button_handler))
    app.add_handler(MessageHandler(new_private & filters.PHOTO, photo_handler))
    app.add_handler(MessageHandler(new_private & filters.Document.ALL, document_handler))
    app.add_handler(MessageHandler(new_private & filters.TEXT & ~filters.COMMAND, text_handler))

    app.add_handler(TypeHandler(Update, sync_keyboard), group=1)

    print("বট চালু হয়েছে...")
    app.add_error_handler(error_handler)
    app.run_polling(allowed_updates=Update.ALL_TYPES)

    if restart_requested:
        # হোস্ট করা বটগুলো থামাও; নতুন কোড চালু হলে সেগুলো আবার নিজে থেকে চালু হবে
        for proc in processes.values():
            proc.terminate()
        for proc in processes.values():
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        os.execv(sys.executable, [sys.executable, str(SELF_PATH), *sys.argv[1:]])


if __name__ == "__main__":
    main()
