import asyncio, html, json, logging, os, random
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from google import genai
from google.genai import types
from telegram import InlineKeyboardButton as B, InlineKeyboardMarkup as K
from telegram.ext import Application, CommandHandler, CallbackQueryHandler, MessageHandler, ContextTypes, filters

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
GEMINI = os.getenv("GEMINI_API_KEY", "").strip()
CHANNEL = os.getenv("CHANNEL_ID", "@testbotaminf").strip()
ADMIN = os.getenv("ADMIN_ID", "").strip()
MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
TZ = ZoneInfo(os.getenv("TIMEZONE", "Asia/Tehran"))
PROXY = os.getenv("PROXY_URL", "").strip()

STATE = ROOT / "state.json"
PATTERN = ROOT / "pattern.txt"
PHOTOS = ROOT / "photos"
PHOTOS.mkdir(exist_ok=True)

IMAGE_EXT = (".jpg", ".jpeg", ".png")

def photo_list():
    found = []
    for folder in (ROOT, PHOTOS):
        for p in folder.iterdir():
            if p.is_file() and p.suffix.lower() in IMAGE_EXT:
                found.append(p)
    return sorted(set(found))
client = None

if PROXY:
    os.environ.setdefault("HTTPS_PROXY", PROXY)
    os.environ.setdefault("HTTP_PROXY", PROXY)

def state():
    d = {
        "paused": False,
        "count": 0,
        "index": 0,
        "history": [],
        "tone": "صمیمی و حرفه‌ای",
        "times": ["12:00", "17:00"],
        "last": "هنوز پستی منتشر نشده",
        "fired": [],
    }
    if STATE.exists():
        try:
            d.update(json.loads(STATE.read_text(encoding="utf-8")))
        except Exception:
            logging.exception("خواندن state.json ناموفق بود")
    return d

def save(s):
    t = STATE.with_suffix(".tmp")
    t.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    t.replace(STATE)

def admin(uid):
    return ADMIN.isdigit() and str(uid) == ADMIN

def keyboard():
    s = state()
    return K([
        [B("📊 وضعیت ربات", callback_data="status"), B("👁 ساخت پیش‌نمایش", callback_data="preview")],
        [B("✍️ پست با موضوع", callback_data="topic"), B("📝 متن دلخواه", callback_data="manual")],
        [B("⏸ توقف زمان‌بندی" if not s["paused"] else "▶️ فعال‌سازی", callback_data="toggle")],
        [B("🕒 تنظیم ساعت‌ها", callback_data="times"), B("🎭 تغییر لحن", callback_data="tone")],
    ])

def make_text(topic):
    s = state()
    prompt = (
        "برای کانال تلگرام Caspian MTA RolePlay یک پست فارسی بنویس. فقط متن نهایی، "
        "حداکثر ۹۰۰ کاراکتر. اطلاعات یا لینک و قابلیت جدید اختراع نکن. تکراری نباشد.\n"
        f"لحن: {s['tone']}\nموضوع: {topic}\nاطلاعات معتبر:\n{PATTERN.read_text(encoding='utf-8')}\n"
        f"پست‌های قبلی:\n{chr(10).join(s['history'][-8:]) or 'ندارد'}"
    )
    r = client.models.generate_content(model=MODEL, contents=prompt)
    text = (r.text or "").strip()
    if not text:
        raise RuntimeError("پاسخ Gemini خالی بود")
    return text[:1024]

async def generate(topic):
    return await asyncio.to_thread(make_text, topic)

async def publish(bot, text):
    s = state()
    signature = '\n\n<a href="https://t.me/CaspianRolePlayMTA">🌊 CASPIAN ROLEPLAY</a>'
    safe = html.escape(text)
    full = safe + signature
    imgs = photo_list()
    logging.info("publish: imgs=%d index=%d", len(imgs), s["index"])
    if imgs:
        # Truncate the raw text safely so the caption stays under 1024 chars
        # without breaking HTML entities.
        raw = text
        while raw and len(html.escape(raw)) + len(signature) > 1024:
            raw = raw[:-1]
        caption = html.escape(raw) + signature
        try:
            with imgs[s["index"] % len(imgs)].open("rb") as f:
                await bot.send_photo(CHANNEL, photo=f, caption=caption, parse_mode="HTML")
            logging.info("publish: photo sent")
        except Exception:
            logging.exception("ارسال عکس ناموفق بود؛ ارسال متن")
            await bot.send_message(CHANNEL, full[:4096], parse_mode="HTML")
    else:
        await bot.send_message(CHANNEL, full[:4096], parse_mode="HTML")
    s["index"] += 1
    s["count"] += 1
    s["history"] = (s["history"] + [text[:200]])[-10:]
    s["last"] = datetime.now(TZ).strftime("%Y-%m-%d %H:%M")
    save(s)

async def start(u, c):
    if not admin(u.effective_user.id):
        await u.message.reply_text(
            f"دسترسی پنل فعال نیست.\nشناسه عددی شما: {u.effective_user.id}\nاین عدد را در ADMIN_ID فایل .env قرار بده."
        )
        return
    c.user_data.clear()
    await u.message.reply_text("🎛 پنل مدیریت Caspianbot\nربات محلی فعال است.", reply_markup=keyboard())

async def myid(u, c):
    await u.message.reply_text(f"شناسه عددی تلگرام شما: {u.effective_user.id}")

async def cancel(u, c):
    c.user_data.clear()
    await u.message.reply_text("عملیات لغو شد.", reply_markup=keyboard() if admin(u.effective_user.id) else None)

async def buttons(u, c):
    q = u.callback_query
    if not admin(q.from_user.id):
        await q.answer("دسترسی نداری", show_alert=True)
        return
    await q.answer()
    a = q.data
    if a == "status":
        s = state()
        await q.message.reply_text(
            f"وضعیت: {'متوقف' if s['paused'] else 'فعال'}\n"
            f"کانال: {CHANNEL}\n"
            f"انتشار موفق: {s['count']}\n"
            f"آخرین پست: {s['last']}\n"
            f"ساعت‌ها: {' '.join(s['times'])}\n"
            f"عکس‌ها: {len(photo_list())}\n"
            f"مدل: {MODEL}"
        )
    elif a == "toggle":
        s = state()
        s["paused"] = not s["paused"]
        save(s)
        await q.message.reply_text("ذخیره شد.", reply_markup=keyboard())
    elif a == "preview":
        text = await generate("معرفی کامیونیتی و دعوت به همراهی")
        c.user_data["draft"] = text
        await q.message.reply_text(
            text, reply_markup=K([[B("✅ انتشار در کانال", callback_data="publish"), B("❌ لغو", callback_data="discard")]])
        )
    elif a in ("topic", "manual", "times", "tone"):
        c.user_data["wait"] = a
        prompts = {
            "topic": "موضوع پست را بفرست:",
            "manual": "متن کامل پست را بفرست:",
            "times": "ساعت‌ها را با فاصله بفرست، مثل 12:00 17:00",
            "tone": "لحن جدید را بفرست:",
        }
        await q.message.reply_text(prompts[a] + "\n/cancel برای لغو")
    elif a == "publish":
        text = c.user_data.get("draft")
        if not text:
            await q.message.reply_text("پیش‌نمایشی وجود ندارد.")
            return
        await publish(c.bot, text)
        c.user_data.pop("draft", None)
        await q.message.reply_text("✅ پست در کانال منتشر شد.", reply_markup=keyboard())
    elif a == "discard":
        c.user_data.pop("draft", None)
        await q.message.reply_text("پیش‌نمایش حذف شد.", reply_markup=keyboard())

async def messages(u, c):
    if not admin(u.effective_user.id):
        return
    wait = c.user_data.pop("wait", None)
    value = u.message.text.strip()
    if wait in ("topic",):
        text = await generate(value)
        c.user_data["draft"] = text
        await u.message.reply_text(
            text, reply_markup=K([[B("✅ انتشار در کانال", callback_data="publish"), B("❌ لغو", callback_data="discard")]])
        )
    elif wait == "manual":
        c.user_data["draft"] = value
        await u.message.reply_text(
            value, reply_markup=K([[B("✅ انتشار در کانال", callback_data="publish"), B("❌ لغو", callback_data="discard")]])
        )
    elif wait == "times":
        try:
            from datetime import datetime as dt
            times = sorted({dt.strptime(x, "%H:%M").strftime("%H:%M") for x in value.split()})
            s = state()
            s["times"] = times
            save(s)
            await u.message.reply_text("✅ ساعت‌ها ذخیره شد.", reply_markup=keyboard())
        except ValueError:
            await u.message.reply_text("قالب ساعت اشتباه است. مثل 12:00 17:00")
    elif wait == "tone":
        s = state()
        s["tone"] = value[:100]
        save(s)
        await u.message.reply_text("✅ لحن ذخیره شد.", reply_markup=keyboard())
    else:
        await u.message.reply_text("برای نمایش پنل /start را بزن.")

async def ticker(c):
    s = state()
    now = datetime.now(TZ)
    if s["paused"]:
        return
    for slot in s["times"]:
        key = f"{now:%Y-%m-%d} {slot}"
        if key in s["fired"]:
            continue
        h, m = map(int, slot.split(":"))
        target = now.replace(hour=h, minute=m, second=0, microsecond=0)
        age = (now - target).total_seconds() / 60
        if 0 <= age <= 10:
            try:
                topic = random.choice([
                    "تبلیغ سرور و دعوت به همراهی کامیونیتی",
                    "وضعیت توسعه سرور و اخبار جدید",
                    "معرفی ویژگی‌های در حال ساخت سرور",
                    "دعوت به عضویت در کامیونیتی قبل از افتتاح",
                    "پشت صحنه توسعه Caspian MTA RolePlay",
                ])
                text = await generate(topic)
                await publish(c.bot, text)
                s = state()
                s["fired"] = (s["fired"] + [key])[-60:]
                save(s)
                if ADMIN:
                    await c.bot.send_message(ADMIN, f"✅ پست زمان‌بندی‌شده ارسال شد: {key}")
            except Exception:
                logging.exception("خطای انتشار زمان‌بندی‌شده")
                if ADMIN:
                    await c.bot.send_message(ADMIN, "❌ ارسال زمان‌بندی‌شده ناموفق بود. پنجره ربات را بررسی کن.")

async def errors(u, c):
    logging.exception("Unhandled bot error", exc_info=c.error)

def main():
    global client
    missing = []
    if not TOKEN:
        missing.append("BOT_TOKEN")
    if not GEMINI:
        missing.append("GEMINI_API_KEY")
    if not CHANNEL:
        missing.append("CHANNEL_ID")
    if missing:
        raise SystemExit("فایل .env ناقص است: " + ", ".join(missing))

    client = genai.Client(api_key=GEMINI, http_options=types.HttpOptions(timeout=60000))

    from telegram.request import HTTPXRequest
    req = HTTPXRequest(
        proxy=PROXY if PROXY else None,
        read_timeout=60,
        write_timeout=60,
        connect_timeout=60,
        media_write_timeout=120,
    )
    builder = Application.builder().token(TOKEN).request(req).get_updates_request(req)
    app = builder.build()

    private = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", start, filters=private))
    app.add_handler(CommandHandler("myid", myid, filters=private))
    app.add_handler(CommandHandler("cancel", cancel, filters=private))
    app.add_handler(CallbackQueryHandler(buttons))
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, messages))
    app.job_queue.run_repeating(ticker, interval=30, first=10)
    app.add_error_handler(errors)

    logging.info("Caspianbot started. Send /start in Telegram.")
    app.run_polling(drop_pending_updates=True)

if __name__ == "__main__":
    main()
