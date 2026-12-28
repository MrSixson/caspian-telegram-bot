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

WEEKDAY_LABELS = ["شنبه", "یکشنبه", "دوشنبه", "سه‌شنبه", "چهارشنبه", "پنجشنبه", "جمعه"]
WEEKDAY_PYTHON = [5, 6, 0, 1, 2, 3, 4]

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
        "last_key": None,
        "schedule": {"mode": "daily", "n": 1, "weekdays": [], "times": ["12:00", "17:00"], "anchor": None},
    }
    if STATE.exists():
        try:
            d.update(json.loads(STATE.read_text(encoding="utf-8")))
        except Exception:
            logging.exception("خواندن state.json ناموفق بود")
    sched = d.get("schedule")
    if not isinstance(sched, dict):
        sched = {"mode": "daily", "n": 1, "weekdays": [], "times": list(d.get("times", [])), "anchor": None}
    sf = ROOT / "schedule.json"
    if sf.exists():
        try:
            r = json.loads(sf.read_text(encoding="utf-8"))
            if isinstance(r, dict):
                sched = r
        except Exception:
            logging.exception("خواندن schedule.json ناموفق بود")
    sched.setdefault("mode", "daily")
    sched.setdefault("n", 1)
    sched.setdefault("weekdays", [])
    sched.setdefault("anchor", None)
    if not sched.get("times"):
        sched["times"] = list(d.get("times", []))
    d["schedule"] = sched
    d["times"] = list(sched["times"])
    lp = ROOT / "last_publish.json"
    if lp.exists():
        try:
            r2 = json.loads(lp.read_text(encoding="utf-8"))
            if isinstance(r2, dict) and r2.get("last_key"):
                d["last_key"] = r2["last_key"]
        except Exception:
            logging.exception("خواندن last_publish.json ناموفق بود")
    return d

def save(s):
    t = STATE.with_suffix(".tmp")
    t.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
    t.replace(STATE)

def github_push(path, obj, message):
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPO", "MrSixson/caspian-telegram-bot").strip()
    branch = os.getenv("GITHUB_BRANCH", "main").strip()
    if not token:
        return
    try:
        import base64, urllib.request
        api = f"https://api.github.com/repos/{repo}/contents/{path}"
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}
        sha = None
        try:
            req = urllib.request.Request(api + f"?ref={branch}", headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                sha = json.loads(resp.read().decode()).get("sha")
        except Exception:
            sha = None
        payload = {
            "message": message,
            "content": base64.b64encode(json.dumps(obj, ensure_ascii=False, indent=2).encode("utf-8")).decode(),
            "branch": branch,
        }
        if sha:
            payload["sha"] = sha
        req = urllib.request.Request(api, data=json.dumps(payload).encode("utf-8"), method="PUT",
                                     headers={**headers, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()
        logging.info("pushed %s to repo", path)
    except Exception:
        logging.exception("push %s ناموفق بود", path)


def should_publish_today(s, now):
    sched = s.get("schedule", {}) or {}
    mode = sched.get("mode", "daily")
    if mode == "daily":
        return True
    if mode == "everyN":
        n = int(sched.get("n", 1) or 1)
        anchor = sched.get("anchor")
        if not anchor:
            return True
        try:
            from datetime import date
            a = date.fromisoformat(anchor)
            return (now.date() - a).days % n == 0
        except Exception:
            return True
    if mode == "weekdays":
        return now.weekday() in (sched.get("weekdays") or [])
    return True


def admin(uid):
    return ADMIN.isdigit() and str(uid) == ADMIN

async def show_weekday_picker(q, c, edit=False):
    sd = c.user_data.get("sched", {})
    wds = set(sd.get("weekdays", set()) or set())
    rows = []
    for i in range(0, 7, 2):
        row = []
        for j in range(i, min(i + 2, 7)):
            py = WEEKDAY_PYTHON[j]
            mark = "✅ " if py in wds else ""
            row.append(B(f"{mark}{WEEKDAY_LABELS[j]}", callback_data=f"wd_toggle_{py}"))
        rows.append(row)
    rows.append([B("تأیید", callback_data="wd_done"), B("❌ لغو", callback_data="sched_cancel")])
    text = "📋 روزهای هفته را انتخاب کنید:"
    if edit:
        await q.message.edit_text(text, reply_markup=K(rows))
    else:
        await q.message.reply_text(text, reply_markup=K(rows))


def hour_label(h):
    ampm = "AM" if h < 12 else "PM"
    h12 = h % 12 or 12
    return f"{h12} {ampm}"

async def show_hour_picker(q, c, edit=False):
    sd = c.user_data.get("sched", {})
    ts = set(sd.get("times", set()) or set())
    rows = []
    for i in range(0, 24, 4):
        row = []
        for h in range(i, min(i + 4, 24)):
            key = f"{h:02d}:00"
            mark = "✅" if key in ts else "⬜"
            row.append(B(f"{mark} {hour_label(h)}", callback_data=f"hr_toggle_{h}"))
        rows.append(row)
    rows.append([B("همه ۲۴ ساعت", callback_data="hr_all"), B("پاک کردن", callback_data="hr_clear")])
    rows.append([B("تأیید", callback_data="hr_done"), B("❌ لغو", callback_data="sched_cancel")])
    text = "🕒 ساعت‌های انتشار را انتخاب کنید (برای AM و PM همه ۲۴ ساعت را بزنید):"
    if edit:
        await q.message.edit_text(text, reply_markup=K(rows))
    else:
        await q.message.reply_text(text, reply_markup=K(rows))


async def finalize_schedule(q, c):
    sd = c.user_data.get("sched", {}) or {}
    mode = sd.get("mode", "daily")
    n = int(sd.get("n", 1) or 1)
    anchor = sd.get("anchor")
    wds = sorted(sd.get("weekdays", set()) or set())
    ts = sorted(sd.get("times", set()) or set())
    if mode == "everyN" and not anchor:
        anchor = datetime.now(TZ).date().isoformat()
    sched = {"mode": mode, "n": n, "weekdays": wds, "times": ts, "anchor": anchor}
    s = state()
    s["schedule"] = sched
    s["times"] = ts
    save(s)
    try:
        (ROOT / "schedule.json").write_text(json.dumps(sched, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        logging.exception("نوشتن schedule.json ناموفق بود")
    github_push("schedule.json", sched, "chore: update schedule")
    c.user_data.pop("sched", None)
    if mode == "daily":
        mode_text = "هر روز"
    elif mode == "everyN":
        mode_text = f"هر {n} روز"
    else:
        labels = [WEEKDAY_LABELS[WEEKDAY_PYTHON.index(w)] for w in wds]
        mode_text = "روزهای " + "، ".join(labels)
    await q.message.reply_text(
        f"✅ زمان‌بندی ذخیره شد.\n{mode_text}\nساعت‌ها: {' '.join(ts)}",
        reply_markup=keyboard(),
    )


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
            f"زمان‌بندی: {('هر روز' if (s.get('schedule', {}).get('mode') == 'daily') else ('هر ' + str(s.get('schedule', {}).get('n', 1)) + ' روز' if (s.get('schedule', {}).get('mode') == 'everyN') else 'روزهای منتخب'))}\n"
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
    elif a in ("topic", "manual", "tone"):
        c.user_data["wait"] = a
        prompts = {
            "topic": "موضوع پست را بفرست:",
            "manual": "متن کامل پست را بفرست:",
            "tone": "لحن جدید را بفرست:",
        }
        await q.message.reply_text(prompts[a] + "\n/cancel برای لغو")
    elif a == "times":
        c.user_data["sched"] = {"mode": None, "n": 1, "weekdays": set(), "times": set(), "anchor": None}
        await q.message.reply_text(
            "📅 نوع زمان‌بندی را انتخاب کنید:",
            reply_markup=K([
                [B("هر روز", callback_data="sched_daily")],
                [B("هر ۲ روز", callback_data="sched_every2"), B("هر ۳ روز", callback_data="sched_every3")],
                [B("هر ۷ روز (هفتگی)", callback_data="sched_every7")],
                [B("انتخاب روزهای هفته", callback_data="sched_wd")],
                [B("❌ لغو", callback_data="sched_cancel")],
            ]),
        )
    elif a == "sched_cancel":
        c.user_data.pop("sched", None)
        await q.message.reply_text("لغو شد.", reply_markup=keyboard())
    elif a == "sched_daily":
        c.user_data.setdefault("sched", {})["mode"] = "daily"
        c.user_data["sched"]["n"] = 1
        await show_hour_picker(q, c)
    elif a == "sched_every2":
        c.user_data.setdefault("sched", {})["mode"] = "everyN"
        c.user_data["sched"]["n"] = 2
        c.user_data["sched"]["anchor"] = datetime.now(TZ).date().isoformat()
        await show_hour_picker(q, c)
    elif a == "sched_every3":
        c.user_data.setdefault("sched", {})["mode"] = "everyN"
        c.user_data["sched"]["n"] = 3
        c.user_data["sched"]["anchor"] = datetime.now(TZ).date().isoformat()
        await show_hour_picker(q, c)
    elif a == "sched_every7":
        c.user_data.setdefault("sched", {})["mode"] = "everyN"
        c.user_data["sched"]["n"] = 7
        c.user_data["sched"]["anchor"] = datetime.now(TZ).date().isoformat()
        await show_hour_picker(q, c)
    elif a == "sched_wd":
        c.user_data.setdefault("sched", {})["mode"] = "weekdays"
        c.user_data["sched"].setdefault("weekdays", set())
        await show_weekday_picker(q, c)
    elif a.startswith("wd_toggle_"):
        idx = int(a.split("_")[-1])
        sd = c.user_data.setdefault("sched", {})
        wds = sd.setdefault("weekdays", set())
        if idx in wds:
            wds.discard(idx)
        else:
            wds.add(idx)
        await show_weekday_picker(q, c, edit=True)
    elif a == "wd_done":
        sd = c.user_data.get("sched", {})
        if not sd.get("weekdays"):
            await q.answer("حداقل یک روز انتخاب کن", show_alert=True)
            return
        await show_hour_picker(q, c)
    elif a == "hr_all":
        sd = c.user_data.setdefault("sched", {})
        sd["times"] = {f"{h:02d}:00" for h in range(24)}
        await show_hour_picker(q, c, edit=True)
    elif a == "hr_clear":
        sd = c.user_data.setdefault("sched", {})
        sd["times"] = set()
        await show_hour_picker(q, c, edit=True)
    elif a.startswith("hr_toggle_"):
        hr = int(a.split("_")[-1])
        sd = c.user_data.setdefault("sched", {})
        ts = sd.setdefault("times", set())
        key = f"{hr:02d}:00"
        if key in ts:
            ts.discard(key)
        else:
            ts.add(key)
        await show_hour_picker(q, c, edit=True)
    elif a == "hr_done":
        sd = c.user_data.get("sched", {})
        ts = sd.get("times", set())
        if not ts:
            await q.answer("حداقل یک ساعت انتخاب کن", show_alert=True)
            return
        await finalize_schedule(q, c)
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
    if not should_publish_today(s, now):
        return
    for slot in s["times"]:
        key = f"{now:%Y-%m-%d} {slot}"
        if key == s.get("last_key") or key in s["fired"]:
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
                s["last_key"] = key
                save(s)
                github_push("last_publish.json", {"last_key": key}, "chore: update last publish")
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
