# -*- coding: utf-8 -*-
import io
import copy
from types import MappingProxyType
import secrets
import html
from urllib.parse import urlencode
import logging
import os
import time
import asyncio
import re
import sys
import imaplib
import email
from email.header import decode_header
from email.utils import parsedate_to_datetime
from decimal import Decimal, ROUND_HALF_UP
from types import SimpleNamespace
import platform
from datetime import datetime, timedelta
from flask import Flask
from threading import Thread
from telegram import (
    InputFile,
    InlineKeyboardButton as TelegramInlineKeyboardButton,
    InlineKeyboardMarkup as TelegramInlineKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import Forbidden, RetryAfter, TimedOut, NetworkError, BadRequest
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)
import motor.motor_asyncio
import qrcode

try:
    from telegram import CopyTextButton
except ImportError:
    CopyTextButton = None  # Older python-telegram-bot versions

# Button styling only: stable, repeating 12-button colour sequence.
# Telegram supports success=green, primary=blue, danger=red, and default.
# Sequence is applied independently to every inline keyboard, row by row.
# Callback data, URLs, payment logic, broadcasts and handlers stay unchanged.
BUTTON_COLOUR_SEQUENCE = ("success", "primary", "danger")


# Keep the original button constructor for all existing and future buttons.
InlineKeyboardButton = TelegramInlineKeyboardButton


class InlineKeyboardMarkup(TelegramInlineKeyboardMarkup):
    """Apply colours to copies: PTB button.api_kwargs is read-only."""

    def __init__(self, inline_keyboard, *args, **kwargs):
        coloured_rows = []
        index = 0
        for row in inline_keyboard:
            coloured_row = []
            for button in row:
                style = BUTTON_COLOUR_SEQUENCE[index % len(BUTTON_COLOUR_SEQUENCE)]
                index += 1
                # Never mutate an existing Telegram object (its API kwargs are frozen).
                coloured_button = copy.copy(button)
                api_kwargs = dict(button.api_kwargs or {})
                if style is None:
                    api_kwargs.pop("style", None)
                else:
                    api_kwargs["style"] = style
                object.__setattr__(coloured_button, "api_kwargs", MappingProxyType(api_kwargs))
                coloured_row.append(coloured_button)
            coloured_rows.append(coloured_row)
        super().__init__(coloured_rows, *args, **kwargs)


# Logging Setup
logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# Environment Variables & Configuration
BOT_TOKEN = os.getenv("BOT_TOKEN")
MONGO_URI = os.getenv("MONGO_URI")
INITIAL_ADMIN_IDS = [1936430807, 8720701910]

BOT_START_TIME = time.time()

DEFAULT_SETTINGS = {
    "upi_id": "nagargoje12@ptyes",
    "price": 50,
    "group_link": "https://t.me/+H_y0MBr_c0g2ZDk1",
    "welcome_text": (
        "✨ Welcome to Premium Access Hub ✨\n\n"
        "🔥 Buy Premium Groups in just ₹{price}!\n\n"
        "📂 Resources:\n"
        "https://t.me/+h7qBjBXj13djMWI1\n"
        "https://t.me/+bxjfe4zWwqQ4ZjY0\n\n"
        "💎 Features:\n"
        "• ♾️ Lifetime Permanent Access\n"
        "• 📁 All Premium Categories included\n"
        "• 🚀 Instant delivery after verification\n\n"
        "✨ One-time payment, enjoy forever!"
    ),
    "support_username": "@Vidsell6",
    "mega_group_link": "https://t.me/+MjSeL0dF9V42ZjJl",
    "mega_caption": (
        "📁 Mega Premium Access\n\n"
        "Choose Your Plan:\n\n"
        "🔥 1 Day - ₹70\n"
        "🔥 1 Month - ₹300\n"
        "🔥 Permanent - ₹800\n\n"
        "After payment send screenshot."
    ),
    "mega_menu_name": "📁 Mega Access",
}

WAITING_FOR_SCREENSHOT = 1
WAITING_FOR_BROADCAST = 2
WAITING_FOR_BROADCAST_DELETE_CUSTOM = 3

# Admin Conversation States
(
    SETTING_UPI,
    SETTING_PRICE,
    SETTING_LINK,
    SETTING_WELCOME,
    SETTING_HOWTO,
    SETTING_SUPPORT,
    ADDING_ADMIN,
    REMOVING_ADMIN,
    ADDING_PRODUCT,
    REMOVING_PRODUCT,
    EDITING_PRODUCT_NAME,
    EDITING_PRODUCT_PRICE,
    EDITING_PRODUCT_LINK,
    SETTING_START_PHOTO,
    MEGA_ADDING_PLAN,
    MEGA_CHANGING_PRICE,
    MEGA_CHANGING_DAYS,
    MEGA_CHANGING_LINK,
    MEGA_CHANGING_CAPTION,
    MEGA_CHANGING_PHOTO,
    MEGA_CHANGING_MENU_NAME,
) = range(10, 31)

# Initialize MongoDB via Motor
client = motor.motor_asyncio.AsyncIOMotorClient(MONGO_URI)
db = client["premium_access_hub"]
users_col = db["users"]
purchases_col = db["purchases"]
settings_col = db["settings"]
admins_col = db["admins"]
products_col = db["products"]
broadcast_messages_col = db["broadcast_messages"]

# Mega Collections
mega_plans_col = db["mega_plans"]
mega_subs_col = db["mega_subs"]
mega_purchases_col = db["mega_purchases"]
payment_amount_reservations_col = db["payment_amount_reservations"]

# Flask app for keep-alive
app_flask = Flask(__name__)


@app_flask.route("/")
def home():
    return "Bot is alive!"


def run_flask():
    port = int(os.getenv("PORT", 8080))
    app_flask.run(host="0.0.0.0", port=port)


def keep_alive():
    t = Thread(target=run_flask)
    t.daemon = True
    t.start()


async def is_admin(user_id: int) -> bool:
    if user_id in INITIAL_ADMIN_IDS:
        return True
    doc = await admins_col.find_one({"user_id": user_id})
    return doc is not None


async def get_setting(key: str):
    doc = await settings_col.find_one({"key": key})
    if doc and "value" in doc:
        return doc["value"]
    return DEFAULT_SETTINGS.get(key)


async def set_setting(key: str, value):
    await settings_col.update_one({"key": key}, {"$set": {"value": value}}, upsert=True)


async def get_mega_menu_name() -> str:
    try:
        doc = await settings_col.find_one({"key": "mega_menu_name"})
        if doc and "value" in doc:
            return doc["value"]
    except Exception as e:
        logger.error(f"Error fetching mega menu name: {e}")
    return DEFAULT_SETTINGS.get("mega_menu_name", "📁 Mega Access")


async def initialize_settings():
    for key, val in DEFAULT_SETTINGS.items():
        existing = await settings_col.find_one({"key": key})
        if not existing:
            await settings_col.insert_one({"key": key, "value": val})

    for admin_id in INITIAL_ADMIN_IDS:
        await admins_col.update_one({"user_id": admin_id}, {"$set": {"user_id": admin_id}}, upsert=True)

    default_prod = await products_col.find_one({"product_id": "default"})
    if not default_prod:
        price = await get_setting("price")
        link = await get_setting("group_link")
        await products_col.update_one(
            {"product_id": "default"},
            {"$set": {"name": "PREMIUM ACCESS", "price": price, "group_link": link}},
            upsert=True
        )

    mega_count = await mega_plans_col.count_documents({})
    if mega_count == 0:
        default_plans = [
            {"plan_id": "plan_1day", "name": "1 Day", "price": 70, "days": 1},
            {"plan_id": "plan_1month", "name": "1 Month", "price": 300, "days": 30},
            {"plan_id": "plan_permanent", "name": "Permanent", "price": 800, "days": 0},
        ]
        for p in default_plans:
            await mega_plans_col.update_one({"plan_id": p["plan_id"]}, {"$set": p}, upsert=True)


def new_order_id():
    # Cryptographically random order ID.
    return "order" + secrets.token_hex(7)


async def gmail_uid_snapshot():
    """Return the newest Gmail INBOX UID so older notifications are ignored."""
    address = os.getenv("GMAIL_EMAIL")
    password = os.getenv("GMAIL_APP_PASSWORD")
    if not address or not password:
        raise RuntimeError("GMAIL_EMAIL or GMAIL_APP_PASSWORD is missing")

    def _read():
        mailbox = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        try:
            mailbox.login(address, password)
            mailbox.select("INBOX")
            status, data = mailbox.uid("search", None, "ALL")
            if status != "OK":
                raise RuntimeError("Could not read Gmail inbox")
            values = data[0].split() if data and data[0] else []
            return int(values[-1]) if values else 0
        finally:
            try:
                mailbox.logout()
            except Exception:
                pass
    return await asyncio.to_thread(_read)


async def allocate_payment_amount(base_price):
    """Reserve a unique .01-.99 amount increment for one hour."""
    base = Decimal(str(base_price)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    now = datetime.utcnow()
    async with PAYMENT_AMOUNT_LOCK:
        for _ in range(99):
            paise = secrets.randbelow(99) + 1
            amount = (base + (Decimal(paise) / Decimal(100))).quantize(Decimal("0.01"))
            amount_text = f"{amount:.2f}"
            active = await payment_amount_reservations_col.find_one({
                "amount_text": amount_text, "expires_at": {"$gt": now}
            })
            if active:
                continue
            reservation_id = new_order_id()
            try:
                await payment_amount_reservations_col.insert_one({
                    "reservation_id": reservation_id,
                    "amount_text": amount_text,
                    "expires_at": now + timedelta(hours=1),
                    "created_at": now,
                })
                return float(amount), amount_text, reservation_id
            except Exception:
                continue
    raise RuntimeError("Could not reserve a unique payment amount")


PAYMENT_AMOUNT_LOCK = asyncio.Lock()


def _decode_mime_text(value):
    if not value:
        return ""
    pieces = []
    for part, encoding in decode_header(value):
        if isinstance(part, bytes):
            pieces.append(part.decode(encoding or "utf-8", errors="replace"))
        else:
            pieces.append(part)
    return "".join(pieces)


def _email_body(message):
    chunks = []
    parts = message.walk() if message.is_multipart() else [message]
    for part in parts:
        if part.get_content_maintype() == "multipart":
            continue
        if part.get_content_type() not in ("text/plain", "text/html"):
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        charset = part.get_content_charset() or "utf-8"
        chunks.append(payload.decode(charset, errors="replace"))
    return "\n".join(chunks)


def _latest_famapp_email_after_uid_sync(min_uid):
    address = os.getenv("GMAIL_EMAIL")
    password = os.getenv("GMAIL_APP_PASSWORD")
    if not address or not password:
        raise RuntimeError("GMAIL_EMAIL or GMAIL_APP_PASSWORD is missing")
    mailbox = imaplib.IMAP4_SSL("imap.gmail.com", 993)
    try:
        mailbox.login(address, password)
        mailbox.select("INBOX")
        status, data = mailbox.uid("search", None, f"UID {int(min_uid) + 1}:*")
        if status != "OK" or not data or not data[0]:
            return None
        uids = data[0].split()
        # Newest message first. Only exact FamApp sender is trusted.
        for uid in reversed(uids):
            status, fetched = mailbox.uid("fetch", uid, "(RFC822)")
            if status != "OK" or not fetched or not isinstance(fetched[0], tuple):
                continue
            msg = email.message_from_bytes(fetched[0][1])
            sender = email.utils.parseaddr(msg.get("From", ""))[1].lower()
            if sender != "no-reply@famapp.in":
                continue
            body = _email_body(msg)
            # FamApp emails use a rupee amount in the successful-received section.
            match = re.search(r"(?:You have successfully received|successfully received)[\s\S]{0,180}?₹\s*([0-9,]+(?:\.[0-9]{1,2})?)", body, re.I)
            if not match:
                match = re.search(r"₹\s*([0-9,]+(?:\.[0-9]{1,2})?)", body)
            if not match:
                return {"amount_text": None, "uid": int(uid), "parse_error": True}
            amount = Decimal(match.group(1).replace(",", "")).quantize(Decimal("0.01"))
            return {"amount_text": f"{amount:.2f}", "uid": int(uid), "parse_error": False}
        return None
    finally:
        try:
            mailbox.logout()
        except Exception:
            pass


async def check_famapp_payment(order_doc, is_mega, context):
    """Check only new FamApp messages for up to 60 seconds; no match leaves Pending."""
    baseline = int(order_doc.get("gmail_uid_baseline", 0))
    expected = str(order_doc.get("amount_text", ""))
    for attempt in range(12):
        try:
            found = await asyncio.to_thread(_latest_famapp_email_after_uid_sync, baseline)
        except Exception:
            logger.exception("FamApp Gmail check failed")
            return "pending"
        if found:
            if found.get("parse_error") or not found.get("amount_text"):
                return "pending"
            if found["amount_text"] == expected:
                # Route through the existing approval business logic, preserving delivery.
                fake_query = SimpleNamespace(
                    answer=lambda *a, **k: asyncio.sleep(0),
                    from_user=SimpleNamespace(id=INITIAL_ADMIN_IDS[0], first_name="FamApp Auto Verify"),
                    data=("megaapprove_" if is_mega else "approve_") + str(order_doc["user_id"]),
                    message=SimpleNamespace(
                        caption="FamApp payment auto-verified",
                        edit_caption=lambda **k: asyncio.sleep(0),
                        edit_reply_markup=lambda **k: asyncio.sleep(0),
                    ),
                )
                await admin_action(SimpleNamespace(callback_query=fake_query), context)
                return "approved"
            return "rejected"
        if attempt < 11:
            await asyncio.sleep(5)
    return "pending"


async def expire_payment_qrs(context: ContextTypes.DEFAULT_TYPE):
    """Expire unsent QR orders after one hour; their amount reservation then becomes reusable."""
    now = datetime.utcnow()
    for collection in (purchases_col, mega_purchases_col):
        cursor = collection.find({"expires_at": {"$lte": now}, "qr_message_expired": {"$ne": True}})
        async for order in cursor:
            await collection.update_one(
                {"_id": order["_id"], "qr_message_expired": {"$ne": True}},
                {"$set": {"qr_message_expired": True}}
            )
            if order.get("status") == "qr_sent":
                await collection.update_one({"_id": order["_id"], "status": "qr_sent"}, {"$set": {"status": "expired"}})
            try:
                await context.bot.delete_message(chat_id=order["user_id"], message_id=order["qr_message_id"])
            except Exception:
                pass
            if order.get("status") == "qr_sent":
                support = await get_setting("support_username")
                try:
                    await context.bot.send_message(
                        chat_id=order["user_id"],
                        text=f"⌛ Your payment QR has expired. Please contact {support} if you have already paid."
                    )
                except Exception:
                    pass


def generate_upi_qr(upi_id: str, amount: int, name: str = "Desi Group", order_id: str = ""):
    params = {"pa": upi_id, "pn": name, "am": str(amount), "cu": "INR"}
    if order_id:
        params["tn"] = order_id  # Order ID as UPI payment note
    upi_url = "upi://pay?" + urlencode(params)
    qr = qrcode.QRCode(
        version=1,
        error_correction=qrcode.constants.ERROR_CORRECT_L,
        box_size=10,
        border=4,
    )
    qr.add_data(upi_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    bio = io.BytesIO()
    bio.name = "upi_qr.png"
    img.save(bio, "PNG")
    bio.seek(0)
    return bio


async def send_direct_payment(update, context, kind, item_id):
    """Open a product/mega QR directly from a Telegram /start deep link."""
    user = update.effective_user
    if kind == "mega":
        plan = await mega_plans_col.find_one({"plan_id": item_id})
        if not plan:
            await update.message.reply_text("⚠️ This Mega plan is unavailable.")
            return ConversationHandler.END
        if await mega_purchases_col.find_one({"user_id": user.id, "status": "pending"}):
            await update.message.reply_text("⚠️ You already have a Mega payment awaiting verification.")
            return ConversationHandler.END
        name, price = plan.get("name", "Mega Plan"), plan.get("price", 100)
        order_id = new_order_id()
        context.user_data["mega_order_id"] = order_id
        context.user_data["mega_selected_plan_id"] = item_id
        context.user_data["mega_selected_plan_name"] = name
        context.user_data["mega_selected_plan_price"] = price
        context.user_data.pop("selected_product_id", None)
        heading = "MEGA PAYMENT"
        detail = f"📦 Plan: {html.escape(str(name))}\n🔹 Validity: {html.escape(str(name))}"
    else:
        product = await products_col.find_one({"product_id": item_id})
        if not product:
            await update.message.reply_text("⚠️ This product is unavailable.")
            return ConversationHandler.END
        if await purchases_col.find_one({"user_id": user.id, "status": "pending"}):
            await update.message.reply_text("⚠️ You already have a payment awaiting verification.")
            return ConversationHandler.END
        name, price = product.get("name", "PREMIUM ACCESS"), product.get("price", 50)
        order_id = new_order_id()
        context.user_data["order_id"] = order_id
        context.user_data["selected_product_id"] = item_id
        context.user_data["selected_product_name"] = name
        context.user_data["selected_product_price"] = price
        context.user_data.pop("mega_selected_plan_id", None)
        heading = "PREMIUM PAYMENT"
        detail = f"📦 Product: {html.escape(str(name))}\n🔹 Validity: Lifetime"
    upi = await get_setting("upi_id")
    amount, amount_text, reservation_id = await allocate_payment_amount(price)
    gmail_baseline = await gmail_uid_snapshot()
    qr = generate_upi_qr(upi, amount, name=str(name), order_id=order_id)
    caption = (f"✦ <b>{heading}</b>\n\n{detail}\n"
               f"💰 Amount: ₹{amount_text}\n🆔 Order ID: <code>{order_id}</code>\n\n"
               "Paytm • GPay • PhonePe • UPI\n\n"
               f"UPI ID: <b>{html.escape(str(upi))}</b>\n\n"
               "<b>AFTER PAYMENT:</b> Send payment screenshot in this chat.")
    qr_message = await update.message.reply_photo(photo=InputFile(qr, filename="qr.png"),
                                     caption=caption, parse_mode=ParseMode.HTML)
    order_doc = {
        "user_id": user.id, "username": user.username or "", "order_id": order_id,
        "amount": amount, "amount_text": amount_text, "reservation_id": reservation_id,
        "gmail_uid_baseline": gmail_baseline, "status": "qr_sent",
        "created_at": datetime.utcnow(), "expires_at": datetime.utcnow() + timedelta(hours=1),
        "qr_message_id": qr_message.message_id,
    }
    if kind == "mega":
        order_doc.update({"plan_id": item_id, "plan_name": name})
        await mega_purchases_col.insert_one(order_doc)
    else:
        order_doc.update({"product_id": item_id, "product_name": name})
        await purchases_col.insert_one(order_doc)
    return WAITING_FOR_SCREENSHOT


async def direct_start(update, context):
    """Handle deep links in the conversation handler, keeping screenshot state."""
    args = context.args or []
    if args and args[0].startswith("buy_"):
        return await send_direct_payment(update, context, "product", args[0][4:])
    if args and args[0].startswith("mega_"):
        return await send_direct_payment(update, context, "mega", args[0][5:])
    await start(update, context)
    return ConversationHandler.END


async def show_copy_link(update, context):
    query = update.callback_query
    await query.answer()
    if not await is_admin(query.from_user.id):
        return ConversationHandler.END
    data = query.data
    is_mega = data.startswith("copymega_")
    item_id = data[len("copymega_"):] if is_mega else data[len("copyprod_"):]
    record = await (mega_plans_col if is_mega else products_col).find_one(
        {"plan_id" if is_mega else "product_id": item_id})
    if not record:
        await query.message.reply_text("⚠️ Product/plan no longer exists.")
        return ConversationHandler.END
    bot_name = (await context.bot.get_me()).username
    link = f"https://t.me/{bot_name}?start={'mega' if is_mega else 'buy'}_{item_id}"
    kb = (InlineKeyboardMarkup([[InlineKeyboardButton("📋 Copy Link", copy_text=CopyTextButton(text=link))]])
          if CopyTextButton else None)
    await query.message.reply_text(
        f"🔗 <b>{html.escape(str(record.get('name', 'Item')))}</b> direct QR link:\n\n<code>{html.escape(link)}</code>\n\n"
        "Tap Copy Link and share it. Customer will see this item's QR directly.",
        reply_markup=kb, parse_mode=ParseMode.HTML)
    return ConversationHandler.END


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    await users_col.update_one(
        {"user_id": user.id},
        {
            "$set": {
                "username": user.username or "No Username",
                "last_active": update.message.date,
                "status": "active"
            },
            "$setOnInsert": {"join_date": update.message.date},
        },
        upsert=True,
    )

    price = await get_setting("price")
    welcome_template = await get_setting("welcome_text")
    support_username = await get_setting("support_username")
    start_text = welcome_template.format(price=price)
    mega_button_text = await get_mega_menu_name()

    keyboard = []
    products = await products_col.find({}).to_list(length=100)
    if products:
        for prod in products:
            p_id = prod.get("product_id", "default")
            p_name = prod.get("name", "Premium Access")
            keyboard.append([InlineKeyboardButton(f"🛒 Buy {p_name}", callback_data=f"buy_{p_id}")])
    else:
        keyboard.append([InlineKeyboardButton("🛒 Buy Premium", callback_data="buy_default")])

    keyboard.append([InlineKeyboardButton(mega_button_text, callback_data="mega_access_menu")])

    keyboard.append([
        InlineKeyboardButton("❓ How To Buy", callback_data="how"),
        InlineKeyboardButton("🆘 Admin Support", url=f"https://t.me/{support_username.lstrip('@')}"),
    ])

    if await is_admin(user.id):
        keyboard.append([InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")])

    start_photo_doc = await settings_col.find_one({"key": "start_photo"})
    if start_photo_doc and "file_id" in start_photo_doc:
        try:
            await update.message.reply_photo(
                photo=start_photo_doc["file_id"],
                caption=start_text,
                reply_markup=InlineKeyboardMarkup(keyboard),
            )
            return
        except Exception as e:
            logger.error(f"Failed to send start photo: {e}")

    await update.message.reply_text(
        text=start_text,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def get_formatted_stats_text() -> str:
    total_users = await users_col.count_documents({})
    active_users = await users_col.count_documents({"status": "active"})
    blocked_users = await users_col.count_documents({"status": "blocked"})
    banned_users = await users_col.count_documents({"status": "banned"})
    
    today_start = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    new_today = await users_col.count_documents({"join_date": {"$gte": today_start}})

    total_orders = await purchases_col.count_documents({})
    pending_orders_cursor = purchases_col.find({"status": "pending"})
    pending_orders_list = await pending_orders_cursor.to_list(length=1000)
    pending_count = len(pending_orders_list)
    pending_amount = sum(p.get("amount", 0) for p in pending_orders_list)

    awaiting_payment = await purchases_col.count_documents({"status": "awaiting"})
    delivered_orders = await purchases_col.count_documents({"status": "approved"})
    delivered_today = await purchases_col.count_documents({"status": "approved", "date": {"$gte": today_start}})
    rejected_orders = await purchases_col.count_documents({"status": "rejected"})

    rev_today_cursor = purchases_col.aggregate([{"$match": {"status": "approved", "date": {"$gte": today_start}}}, {"$group": {"_id": None, "total": {"$sum": "$amount"}}}])
    rev_today_list = await rev_today_cursor.to_list(length=1)
    rev_today = rev_today_list[0]["total"] if rev_today_list else 0

    rev_total_cursor = purchases_col.aggregate([{"$match": {"status": "approved"}}, {"$group": {"_id": None, "total": {"$sum": "$amount"}}}])
    rev_total_list = await rev_total_cursor.to_list(length=1)
    rev_total = rev_total_list[0]["total"] if rev_total_list else 0

    total_categories = await products_col.count_documents({})
    current_price = await get_setting("price")
    support_username = await get_setting("support_username")

    uptime_seconds = int(time.time() - BOT_START_TIME)
    days, rem = divmod(uptime_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)
    uptime_str = f"{days}d {hours}h {minutes}m {seconds}s"

    python_version = f"{platform.python_version()}"
    ptb_version = "21.x"

    stats_text = (
        f"Lɪᴠᴇ Dᴀꜱʜʙᴏᴀʀᴅ\n\n"
        f"Uꜱᴇʀꜱ\n"
        f"Tᴏᴛᴀʟ : {total_users}\n"
        f"Aᴄᴛɪᴠᴇ : {active_users}\n"
        f"Bʟᴏᴄᴋᴇᴅ Bᴏᴛ : {blocked_users}\n"
        f"Bᴀɴɴᴇᴅ : {banned_users}\n"
        f"Nᴇᴡ Tᴏᴅᴀʏ : {new_today}\n\n"
        f"Oʀᴅᴇʀꜱ\n"
        f"Tᴏᴛᴀʟ : {total_orders}\n"
        f"Pᴇɴᴅɪɴɢ : {pending_count} · ₹{pending_amount:.2f}\n"
        f"Aᴡᴀɪᴛɪɴɢ Pᴀʏᴍᴇɴᴛ : {awaiting_payment}\n"
        f"Dᴇʟɪᴠᴇʀᴇᴅ : {delivered_orders}\n"
        f"Dᴇʟɪᴠᴇʀᴇᴅ Tᴏᴅᴀʏ : {delivered_today}\n"
        f"Rᴇᴊᴇᴄᴛᴇᴅ : {rejected_orders}\n\n"
        f"Rᴇᴠᴇɴᴜᴇ\n"
        f"Tᴏᴛᴀʟ : ₹{rev_total}\n"
        f"Tᴏᴅᴀʏ : ₹{rev_today}\n\n"
        f"Sᴛᴏʀᴇ\n"
        f"Cᴀᴛᴇɢᴏʀɪᴇꜱ : {total_categories} active / {total_categories}\n"
        f"Uᴘɪ Iᴅꜱ : 1 active / 1\n"
        f"Bᴜʏ-Aʟʟ Pʀɪᴄᴇ : ₹{current_price}\n"
        f"Fᴏʀᴄᴇ Jᴏɪɴ : OFF (0)\n"
        f"Sᴜᴘᴘᴏʀᴛ : {support_username}\n\n"
        f"Sʏꜱᴛᴇᴍ\n"
        f"Uᴘᴛɪᴍᴇ : {uptime_str}\n"
        f"Dᴀᴛᴀʙᴀꜱᴇ : 536.00 KB\n"
        f"Pʏᴛʜᴏɴ : {python_version}\n"
        f"Pᴛʙ : {ptb_version}\n"
        f"Sǫʟɪᴛᴇ : 3.53.1\n\n"
        f"Uᴘᴅᴀᴛᴇᴅ : {datetime.now().strftime('%I:%M:%S %p')}"
    )
    return stats_text


async def admin_panel_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()
    user = query.from_user

    if not await is_admin(user.id):
        await query.answer("Unauthorized!", show_alert=True)
        return

    admin_text = "👑 <b>ADMIN PANEL</b>\n\nChoose an action below:"
    keyboard = [
        [InlineKeyboardButton("📊 Stats", callback_data="admin_stats"), InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast")],
        [InlineKeyboardButton("💳 Change UPI ID", callback_data="set_upi"), InlineKeyboardButton("💰 Change Global Price", callback_data="set_price")],
        [InlineKeyboardButton("🔗 Change Global Link", callback_data="set_link"), InlineKeyboardButton("📝 Change Welcome", callback_data="set_welcome")],
        [InlineKeyboardButton("🖼 Change Start Photo", callback_data="set_start_photo_menu"), InlineKeyboardButton("🎥 Change HowTo Video", callback_data="set_howto_menu")],
        [InlineKeyboardButton("🆘 Change Support", callback_data="set_support")],
        [InlineKeyboardButton("➕ Add Admin", callback_data="add_admin_menu"), InlineKeyboardButton("➖ Remove Admin", callback_data="remove_admin_menu")],
        [InlineKeyboardButton("📦 Add Product", callback_data="add_product_menu"), InlineKeyboardButton("🗑 Remove Product", callback_data="remove_product_menu")],
        [InlineKeyboardButton("✏️ Manage Products", callback_data="manage_products_menu")],
        [InlineKeyboardButton("📁 Mega File Manager", callback_data="mega_admin_menu")],
        [InlineKeyboardButton("🔙 Back to Menu", callback_data="main_menu")],
    ]

    if query.message.photo:
        await query.message.edit_caption(caption=admin_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
    else:
        await query.message.edit_text(text=admin_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)


async def button_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    user = query.from_user

    if query.data == "main_menu":
        price = await get_setting("price")
        welcome_template = await get_setting("welcome_text")
        support_username = await get_setting("support_username")
        start_text = welcome_template.format(price=price)
        mega_button_text = await get_mega_menu_name()

        keyboard = []
        products = await products_col.find({}).to_list(length=100)
        if products:
            for prod in products:
                p_id = prod.get("product_id", "default")
                p_name = prod.get("name", "Premium Access")
                keyboard.append([InlineKeyboardButton(f"🛒 Buy {p_name}", callback_data=f"buy_{p_id}")])
        else:
            keyboard.append([InlineKeyboardButton("🛒 Buy Premium", callback_data="buy_default")])

        keyboard.append([InlineKeyboardButton(mega_button_text, callback_data="mega_access_menu")])

        keyboard.append([
            InlineKeyboardButton("❓ How To Buy", callback_data="how"),
            InlineKeyboardButton("🆘 Admin Support", url=f"https://t.me/{support_username.lstrip('@')}"),
        ])
        if await is_admin(user.id):
            keyboard.append([InlineKeyboardButton("👑 Admin Panel", callback_data="admin_panel")])

        start_photo_doc = await settings_col.find_one({"key": "start_photo"})
        photo_file_id = start_photo_doc.get("file_id") if start_photo_doc else None

        if query.message.photo:
            if photo_file_id:
                try:
                    await query.message.edit_caption(caption=start_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
                    return ConversationHandler.END
                except Exception:
                    pass
            await query.message.delete()
            if photo_file_id:
                try:
                    await query.message.reply_photo(photo=photo_file_id, caption=start_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
                    return ConversationHandler.END
                except Exception:
                    pass
            await query.message.reply_text(text=start_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
        else:
            if photo_file_id:
                await query.message.delete()
                try:
                    await query.message.reply_photo(photo=photo_file_id, caption=start_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
                    return ConversationHandler.END
                except Exception:
                    pass
                await query.message.reply_text(text=start_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
            else:
                try:
                    await query.message.edit_text(text=start_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
                except Exception:
                    await query.message.delete()
                    await query.message.reply_text(text=start_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data == "admin_panel":
        if not await is_admin(user.id):
            await query.answer("Unauthorized!", show_alert=True)
            return ConversationHandler.END
        await admin_panel_menu(update, context)
        return ConversationHandler.END

    elif query.data == "mega_access_menu":
        mega_caption = await get_setting("mega_caption")
        plans = await mega_plans_col.find({}).to_list(length=100)

        keyboard = []
        for p in plans:
            p_id = p.get("plan_id")
            p_name = p.get("name")
            p_price = p.get("price")
            keyboard.append([InlineKeyboardButton(f"🔥 {p_name} - ₹{p_price}", callback_data=f"megabuy_{p_id}")])

        keyboard.append([InlineKeyboardButton("🔙 Back", callback_data="main_menu")])

        mega_photo_doc = await settings_col.find_one({"key": "mega_photo"})
        photo_file_id = mega_photo_doc.get("file_id") if mega_photo_doc else None

        if query.message.photo:
            await query.message.delete()

        if photo_file_id:
            try:
                await query.message.reply_photo(
                    photo=photo_file_id,
                    caption=mega_caption,
                    reply_markup=InlineKeyboardMarkup(keyboard),
                    parse_mode=ParseMode.HTML
                )
                return ConversationHandler.END
            except Exception:
                pass

        await query.message.reply_text(
            text=mega_caption,
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.HTML
        )
        return ConversationHandler.END

    elif query.data.startswith("megabuy_"):
        plan_id = query.data.split("_", 1)[1]
        plan = await mega_plans_col.find_one({"plan_id": plan_id})
        if not plan:
            await query.answer("Plan not found!", show_alert=True)
            return ConversationHandler.END

        p_name = plan.get("name", "Mega Plan")
        p_price = plan.get("price", 100)
        current_upi = await get_setting("upi_id")

        existing_pending = await mega_purchases_col.find_one({"user_id": user.id, "status": "pending"})
        if existing_pending:
            await query.message.reply_text("⚠️ You already have a payment verification pending with admins.")
            return ConversationHandler.END

        order_id = new_order_id()
        amount, amount_text, reservation_id = await allocate_payment_amount(p_price)
        gmail_baseline = await gmail_uid_snapshot()
        context.user_data["mega_order_id"] = order_id
        context.user_data["mega_amount"] = amount
        context.user_data["mega_amount_text"] = amount_text
        qr_bio = generate_upi_qr(current_upi, amount, name=f"Mega {p_name}", order_id=order_id)
        payment_text = (
            "✦ <b>MEGA PAYMENT</b>\n\n"
            f"📦 Plan: {p_name}\n"
            f"🔹 Amount: ₹{amount_text}\n"
            f"🆔 Order ID: <code>{order_id}</code>\n"
            f"🔹 Validity: {p_name}\n\n"
            "───────────────────\n\n"
            "🔹 <b>PAYMENT METHODS</b>\n\n"
            "Paytm • GPay • PhonePe • UPI\n\n"
            "UPI ID:\n"
            f"<b>{current_upi}</b>\n\n"
            "<b>AFTER PAYMENT:</b>\n"
            "Send payment screenshot in this chat."
        )

        context.user_data["mega_selected_plan_id"] = plan_id
        context.user_data["mega_selected_plan_name"] = p_name
        context.user_data["mega_selected_plan_price"] = p_price

        keyboard = [[InlineKeyboardButton("🔙 Back", callback_data="mega_access_menu")]]

        await query.message.delete()
        qr_message = await query.message.reply_photo(
            photo=InputFile(qr_bio, filename="qr.png"),
            caption=payment_text,
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.HTML,
        )
        await mega_purchases_col.insert_one({
            "user_id": user.id, "username": user.username or "", "plan_id": plan_id,
            "order_id": order_id, "plan_name": p_name, "amount": amount,
            "amount_text": amount_text, "reservation_id": reservation_id,
            "gmail_uid_baseline": gmail_baseline, "status": "qr_sent",
            "created_at": datetime.utcnow(), "expires_at": datetime.utcnow() + timedelta(hours=1),
            "qr_message_id": qr_message.message_id,
        })
        return WAITING_FOR_SCREENSHOT

    elif query.data == "mega_admin_menu":
        if not await is_admin(user.id):
            await query.answer("Unauthorized!", show_alert=True)
            return ConversationHandler.END

        text = "📁 <b>MEGA FILE MANAGER ADMIN</b>\n\nChoose an action below:"
        kb = [
            [InlineKeyboardButton("➕ Add Plan", callback_data="mega_add_plan_menu"), InlineKeyboardButton("🗑 Remove Plan", callback_data="mega_remove_plan_menu")],
            [InlineKeyboardButton("💰 Change Price", callback_data="mega_change_price_menu"), InlineKeyboardButton("📅 Change Days", callback_data="mega_change_days_menu")],
            [InlineKeyboardButton("🔗 Change Group Chat ID/Link", callback_data="mega_set_link"), InlineKeyboardButton("📝 Change Caption", callback_data="mega_set_caption")],
            [InlineKeyboardButton("🖼 Change Photo", callback_data="mega_set_photo"), InlineKeyboardButton("📊 Mega Stats", callback_data="mega_stats")],
            [InlineKeyboardButton("✏ Change Mega Menu Name", callback_data="mega_change_menu_name")],
            [InlineKeyboardButton("📋 Copy Mega Plan Link", callback_data="mega_copy_plan_menu")],
            [InlineKeyboardButton("🔙 Back to Panel", callback_data="admin_panel")]
        ]
        if query.message.photo:
            await query.message.edit_caption(caption=text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text=text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data == "mega_copy_plan_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        plans = await mega_plans_col.find({}).to_list(length=100)
        kb = [[InlineKeyboardButton(f"📋 {p.get('name', 'Plan')}", callback_data=f"copymega_{p['plan_id']}")] for p in plans]
        kb.append([InlineKeyboardButton("🔙 Back", callback_data="mega_admin_menu")])
        await query.message.reply_text("Select a Mega plan to copy its direct QR link:", reply_markup=InlineKeyboardMarkup(kb))
        return ConversationHandler.END

    elif query.data == "mega_add_plan_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("➕ Send plan details in this format:\n`Plan Name | Price | Days`\n\nExample:\n`7 Day | 150 | 7`\n(Use 0 days for Permanent)", parse_mode=ParseMode.HTML)
        return MEGA_ADDING_PLAN

    elif query.data == "mega_remove_plan_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        plans = await mega_plans_col.find({}).to_list(length=100)
        if not plans:
            await query.message.reply_text("⚠️ No plans available to remove.")
            return ConversationHandler.END
        kb = []
        for p in plans:
            kb.append([InlineKeyboardButton(f"❌ {p.get('name')}", callback_data=f"megadelplan_{p.get('plan_id')}")])
        kb.append([InlineKeyboardButton("🔙 Back to Mega Menu", callback_data="mega_admin_menu")])
        if query.message.photo:
            await query.message.edit_caption(caption="🗑️ Select plan to remove:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text="🗑️ Select plan to remove:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data.startswith("megadelplan_"):
        if not await is_admin(user.id):
            return ConversationHandler.END
        p_id = query.data.split("_", 1)[1]
        await mega_plans_col.delete_one({"plan_id": p_id})
        kb = [[InlineKeyboardButton("🔙 Back to Mega Menu", callback_data="mega_admin_menu")]]
        if query.message.photo:
            await query.message.edit_caption(caption="✅ Plan removed successfully!", reply_markup=InlineKeyboardMarkup(kb))
        else:
            await query.message.edit_text(text="✅ Plan removed successfully!", reply_markup=InlineKeyboardMarkup(kb))
        return ConversationHandler.END

    elif query.data == "mega_change_price_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        plans = await mega_plans_col.find({}).to_list(length=100)
        if not plans:
            await query.message.reply_text("⚠️ No plans available.")
            return ConversationHandler.END
        kb = []
        for p in plans:
            kb.append([InlineKeyboardButton(f"💰 {p.get('name')} (₹{p.get('price')})", callback_data=f"megachprice_{p.get('plan_id')}")])
        kb.append([InlineKeyboardButton("🔙 Back to Mega Menu", callback_data="mega_admin_menu")])
        if query.message.photo:
            await query.message.edit_caption(caption="Select plan to change price:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text="Select plan to change price:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data.startswith("megachprice_"):
        if not await is_admin(user.id):
            return ConversationHandler.END
        p_id = query.data.split("_", 1)[1]
        context.user_data["mega_editing_plan_id"] = p_id
        await query.message.reply_text("💰 Send the new numeric price for this plan:")
        return MEGA_CHANGING_PRICE

    elif query.data == "mega_change_days_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        plans = await mega_plans_col.find({}).to_list(length=100)
        if not plans:
            await query.message.reply_text("⚠️ No plans available.")
            return ConversationHandler.END
        kb = []
        for p in plans:
            kb.append([InlineKeyboardButton(f"📅 {p.get('name')} ({p.get('days')} days)", callback_data=f"megachdays_{p.get('plan_id')}")])
        kb.append([InlineKeyboardButton("🔙 Back to Mega Menu", callback_data="mega_admin_menu")])
        if query.message.photo:
            await query.message.edit_caption(caption="Select plan to change days/validity:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text="Select plan to change days/validity:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data.startswith("megachdays_"):
        if not await is_admin(user.id):
            return ConversationHandler.END
        p_id = query.data.split("_", 1)[1]
        context.user_data["mega_editing_plan_id"] = p_id
        await query.message.reply_text("📅 Send the new number of days (0 for permanent):")
        return MEGA_CHANGING_DAYS

    elif query.data == "mega_set_link":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("🔗 Send the new Mega Group Numeric Chat ID (e.g. -100xxxxxxxxxx) or Group Link:")
        return MEGA_CHANGING_LINK

    elif query.data == "mega_set_caption":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("📝 Send the new Mega Access caption:")
        return MEGA_CHANGING_CAPTION

    elif query.data == "mega_set_photo":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("🖼 Please send the new photo for Mega Access:")
        return MEGA_CHANGING_PHOTO

    elif query.data == "mega_change_menu_name":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("Send the new name for the Mega Access button.")
        return MEGA_CHANGING_MENU_NAME

    elif query.data == "mega_stats":
        if not await is_admin(user.id):
            await query.answer("Unauthorized!", show_alert=True)
            return ConversationHandler.END

        total_subs = await mega_subs_col.count_documents({})
        active_subs = await mega_subs_col.count_documents({"status": "active"})
        expired_subs = await mega_subs_col.count_documents({"status": "expired"})

        pipeline = [{"$match": {"status": "approved"}}, {"$group": {"_id": None, "total": {"$sum": "$amount"}}}]
        rev_cursor = mega_purchases_col.aggregate(pipeline)
        rev_list = await rev_cursor.to_list(length=1)
        total_rev = rev_list[0]["total"] if rev_list else 0

        stats_text = (
            f"📊 <b>Mega File Manager Statistics</b>\n\n"
            f"Total Subscribers: <code>{total_subs}</code>\n"
            f"Active Subscribers: <code>{active_subs}</code>\n"
            f"Expired Subscribers: <code>{expired_subs}</code>\n"
            f"Total Revenue: <code>₹{total_rev}</code>"
        )
        kb = [[InlineKeyboardButton("🔙 Back to Mega Menu", callback_data="mega_admin_menu")]]
        if query.message.photo:
            await query.message.edit_caption(caption=stats_text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text=stats_text, reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data.startswith("buy_"):
        prod_id = query.data.split("_", 1)[1]
        product = await products_col.find_one({"product_id": prod_id})
        if not product:
            product = await products_col.find_one({"product_id": "default"})
        
        prod_name = product.get("name", "PREMIUM ACCESS") if product else "PREMIUM ACCESS"
        current_price = product.get("price", await get_setting("price")) if product else await get_setting("price")
        current_upi = await get_setting("upi_id")

        existing_pending = await purchases_col.find_one({"user_id": user.id, "status": "pending"})
        if existing_pending:
            await query.message.reply_text("⚠ You already have a payment verification pending with admins.")
            return ConversationHandler.END

        order_id = new_order_id()
        amount, amount_text, reservation_id = await allocate_payment_amount(current_price)
        gmail_baseline = await gmail_uid_snapshot()
        context.user_data["order_id"] = order_id
        context.user_data["selected_product_id"] = prod_id
        context.user_data["selected_product_name"] = prod_name
        context.user_data["selected_product_price"] = current_price
        context.user_data["payment_amount"] = amount
        context.user_data["payment_amount_text"] = amount_text
        context.user_data.pop("mega_selected_plan_id", None)
        qr_bio = generate_upi_qr(current_upi, amount, name=prod_name, order_id=order_id)
        payment_text = (
            "✦ <b>PREMIUM PAYMENT</b>\n\n"
            f"📦 Product: {prod_name}\n"
            f"🔹 Amount: ₹{amount_text}\n"
            f"🆔 Order ID: <code>{order_id}</code>\n"
            "🔹 Validity: Lifetime\n\n"
            "───────────────────\n\n"
            "🔹 <b>PAYMENT METHODS</b>\n\n"
            "Paytm • GPay • PhonePe • UPI\n\n"
            "UPI ID:\n"
            f"<b>{current_upi}</b>\n\n"
            "<b>AFTER PAYMENT:</b>\n"
            "Send payment screenshot in this chat."
        )

        context.user_data["selected_product_id"] = prod_id
        context.user_data["selected_product_name"] = prod_name
        context.user_data["selected_product_price"] = current_price

        keyboard = [[InlineKeyboardButton("🔙 Back", callback_data="main_menu")]]

        await query.message.delete()
        qr_message = await query.message.reply_photo(
            photo=InputFile(qr_bio, filename="qr.png"),
            caption=payment_text,
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode=ParseMode.HTML,
        )
        await purchases_col.insert_one({
            "user_id": user.id, "username": user.username or "", "product_id": prod_id,
            "order_id": order_id, "product_name": prod_name, "amount": amount,
            "amount_text": amount_text, "reservation_id": reservation_id,
            "gmail_uid_baseline": gmail_baseline, "status": "qr_sent",
            "created_at": datetime.utcnow(), "expires_at": datetime.utcnow() + timedelta(hours=1),
            "qr_message_id": qr_message.message_id,
        })
        return WAITING_FOR_SCREENSHOT

    elif query.data == "how":
        settings_doc = await settings_col.find_one({"key": "how_to_video"})
        support_username = await get_setting("support_username")
        if settings_doc and "file_id" in settings_doc:
            await query.message.reply_video(
                video=settings_doc["file_id"],
                caption=(
                    "🎥 How To Buy\n\n"
                    "1️⃣ Click Buy Premium\n\n"
                    "2️⃣ Pay via QR/UPI\n\n"
                    "3️⃣ Send Payment Screenshot\n\n"
                    "4️⃣ Wait For Verification\n\n"
                    "5️⃣ Get Instant Premium Access ✅\n\n"
                    f"🆘 Support: {support_username}"
                )
            )
        else:
            await query.message.reply_text("Video will be added by admin later.")
        return ConversationHandler.END

    elif query.data == "admin_stats":
        if not await is_admin(user.id):
            await query.answer("Unauthorized!", show_alert=True)
            return ConversationHandler.END

        stats_text = await get_formatted_stats_text()
        keyboard = [[InlineKeyboardButton("🔙 Back to Panel", callback_data="admin_panel")]]
        if query.message.photo:
            await query.message.edit_caption(caption=stats_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text=stats_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data == "admin_broadcast":
        if not await is_admin(user.id):
            await query.answer("Unauthorized!", show_alert=True)
            return ConversationHandler.END

        await query.message.reply_text("📢 Send text, photo + caption, or video + caption to broadcast to all users:")
        return WAITING_FOR_BROADCAST

    elif query.data == "set_upi":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("💳 Send the new UPI ID:")
        return SETTING_UPI

    elif query.data == "set_price":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("💰 Send the new Global Price (numeric value only):")
        return SETTING_PRICE

    elif query.data == "set_link":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("🔗 Send the new Global Premium Group Link:")
        return SETTING_LINK

    elif query.data == "set_welcome":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("📝 Send the new Welcome Message template (use {price} for price dynamic tag):")
        return SETTING_WELCOME

    elif query.data == "set_start_photo_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("🖼 Please send the new photo for the start menu:")
        return SETTING_START_PHOTO

    elif query.data == "set_howto_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("🎥 Send the video file with command /sethowto or reply here with the video.")
        return SETTING_HOWTO

    elif query.data == "set_support":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("🆘 Send the new Support Username (e.g., @Vidsell6). This will update everywhere instantly:")
        return SETTING_SUPPORT

    elif query.data == "add_admin_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("➕ Send the Telegram User ID of the new admin:")
        return ADDING_ADMIN

    elif query.data == "remove_admin_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("➖ Send the Telegram User ID of the admin to remove:")
        return REMOVING_ADMIN

    elif query.data == "add_product_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        await query.message.reply_text("📦 Send product details in this format:\n`Name | Price | Group Link`\n\nExample:\n`VIP Channel | 99 | https://t.me/+xyz`", parse_mode=ParseMode.HTML)
        return ADDING_PRODUCT

    elif query.data == "remove_product_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        products = await products_col.find({}).to_list(length=100)
        if not products:
            await query.message.reply_text("⚠️ No products available to remove.")
            return ConversationHandler.END
        
        kb = []
        for p in products:
            kb.append([InlineKeyboardButton(f"❌ {p.get('name')}", callback_data=f"delprod_{p.get('product_id')}")])
        kb.append([InlineKeyboardButton("🔙 Back to Panel", callback_data="admin_panel")])
        if query.message.photo:
            await query.message.edit_caption(caption="🗑️ Select product to remove:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text="🗑️ Select product to remove:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data.startswith("delprod_"):
        if not await is_admin(user.id):
            return ConversationHandler.END
        p_id = query.data.split("_", 1)[1]
        await products_col.delete_one({"product_id": p_id})
        kb = [[InlineKeyboardButton("🔙 Back to Panel", callback_data="admin_panel")]]
        if query.message.photo:
            await query.message.edit_caption(caption="✅ Product removed successfully!", reply_markup=InlineKeyboardMarkup(kb))
        else:
            await query.message.edit_text(text="✅ Product removed successfully!", reply_markup=InlineKeyboardMarkup(kb))
        return ConversationHandler.END

    elif query.data == "manage_products_menu":
        if not await is_admin(user.id):
            return ConversationHandler.END
        products = await products_col.find({}).to_list(length=100)
        if not products:
            await query.message.reply_text("⚠️ No products available to edit.")
            return ConversationHandler.END
        
        kb = []
        for p in products:
            kb.append([InlineKeyboardButton(f"✏️ {p.get('name')}", callback_data=f"editprod_{p.get('product_id')}")])
        kb.append([InlineKeyboardButton("🔙 Back to Panel", callback_data="admin_panel")])
        if query.message.photo:
            await query.message.edit_caption(caption="✏️ Select product to edit/modify name, price, or link:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text="✏️ Select product to edit/modify name, price, or link:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data.startswith("editprod_"):
        if not await is_admin(user.id):
            return ConversationHandler.END
        p_id = query.data.split("_", 1)[1]
        context.user_data["editing_product_id"] = p_id
        kb = [
            [InlineKeyboardButton("📝 Change Name", callback_data=f"epname_{p_id}"), InlineKeyboardButton("💰 Change Price", callback_data=f"epprice_{p_id}")],
            [InlineKeyboardButton("🔗 Change Link", callback_data=f"eplink_{p_id}")],
            [InlineKeyboardButton("📋 Copy Product Link", callback_data=f"copyprod_{p_id}")],
            [InlineKeyboardButton("🔙 Back", callback_data="manage_products_menu")]
        ]
        if query.message.photo:
            await query.message.edit_caption(caption=f"✏️ Editing Product ID: <code>{p_id}</code>\nChoose what to change:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        else:
            await query.message.edit_text(text=f"✏️ Editing Product ID: <code>{p_id}</code>\nChoose what to change:", reply_markup=InlineKeyboardMarkup(kb), parse_mode=ParseMode.HTML)
        return ConversationHandler.END

    elif query.data.startswith("epname_"):
        if not await is_admin(user.id):
            return ConversationHandler.END
        p_id = query.data.split("_", 1)[1]
        context.user_data["editing_product_id"] = p_id
        await query.message.reply_text("📝 Send the new name for this product:")
        return EDITING_PRODUCT_NAME

    elif query.data.startswith("epprice_"):
        if not await is_admin(user.id):
            return ConversationHandler.END
        p_id = query.data.split("_", 1)[1]
        context.user_data["editing_product_id"] = p_id
        await query.message.reply_text("💰 Send the new numeric price for this product:")
        return EDITING_PRODUCT_PRICE

    elif query.data.startswith("eplink_"):
        if not await is_admin(user.id):
            return ConversationHandler.END
        p_id = query.data.split("_", 1)[1]
        context.user_data["editing_product_id"] = p_id
        await query.message.reply_text("🔗 Send the new group link for this product:")
        return EDITING_PRODUCT_LINK

    return ConversationHandler.END


async def admin_set_upi_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    new_upi = update.message.text.strip()
    await set_setting("upi_id", new_upi)
    await update.message.reply_text(f"✅ UPI Updated Successfully to: {new_upi}")
    return ConversationHandler.END


async def admin_set_price_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    try:
        new_price = int(update.message.text.strip())
        await set_setting("price", new_price)
        await update.message.reply_text(f"✅ Global Price Updated Successfully to: ₹{new_price}")
    except ValueError:
        await update.message.reply_text("⚠ Invalid price. Please send a valid number.")
    return ConversationHandler.END


async def admin_set_link_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    new_link = update.message.text.strip()
    await set_setting("group_link", new_link)
    await update.message.reply_text("✅ Global Link Updated Successfully")
    return ConversationHandler.END


async def admin_set_welcome_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    new_welcome = update.message.text.strip()
    await set_setting("welcome_text", new_welcome)
    await update.message.reply_text("✅ Welcome Message Updated Successfully")
    return ConversationHandler.END


async def admin_set_start_photo_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    if not update.message.photo:
        await update.message.reply_text("⚠️ Please send a valid photo.")
        return SETTING_START_PHOTO

    file_id = update.message.photo[-1].file_id
    await settings_col.update_one(
        {"key": "start_photo"},
        {"$set": {"key": "start_photo", "file_id": file_id}},
        upsert=True
    )
    await update.message.reply_text("✅ Start Photo updated successfully!")
    return ConversationHandler.END


async def admin_set_howto_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    if not update.message.video:
        await update.message.reply_text("⚠️ Please send a video file.")
        return SETTING_HOWTO
    file_id = update.message.video.file_id
    await settings_col.update_one({"key": "how_to_video"}, {"$set": {"file_id": file_id}}, upsert=True)
    await update.message.reply_text("✅ How to buy video updated successfully!")
    return ConversationHandler.END


async def admin_set_support_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    new_support = update.message.text.strip()
    await set_setting("support_username", new_support)
    await update.message.reply_text(f"✅ Support Username Updated Successfully to {new_support} across all menus and buttons!")
    return ConversationHandler.END


async def mega_add_plan_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    text = update.message.text.strip()
    parts = [p.strip() for p in text.split("|")]
    if len(parts) < 3:
        await update.message.reply_text("⚠ Invalid format. Please use: `Name | Price | Days`", parse_mode=ParseMode.HTML)
        return MEGA_ADDING_PLAN

    name, price_str, days_str = parts[0], parts[1], parts[2]
    try:
        price = int(price_str)
        days = int(days_str)
    except ValueError:
        await update.message.reply_text("⚠️ Price and Days must be numeric. Try again:")
        return MEGA_ADDING_PLAN

    plan_id = f"plan_{int(time.time())}"
    await mega_plans_col.insert_one({
        "plan_id": plan_id,
        "name": name,
        "price": price,
        "days": days
    })
    await update.message.reply_text(f"✅ Mega Plan '{name}' added successfully!")
    return ConversationHandler.END


async def mega_change_price_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    p_id = context.user_data.get("mega_editing_plan_id")
    try:
        new_price = int(update.message.text.strip())
        await mega_plans_col.update_one({"plan_id": p_id}, {"$set": {"price": new_price}})
        await update.message.reply_text(f"✅ Mega Plan price updated to: ₹{new_price}")
    except ValueError:
        await update.message.reply_text("⚠ Please enter a valid number.")
    return ConversationHandler.END


async def mega_change_days_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    p_id = context.user_data.get("mega_editing_plan_id")
    try:
        new_days = int(update.message.text.strip())
        await mega_plans_col.update_one({"plan_id": p_id}, {"$set": {"days": new_days}})
        await update.message.reply_text(f"✅ Mega Plan days/validity updated to: {new_days} days")
    except ValueError:
        await update.message.reply_text("⚠️ Please enter a valid number.")
    return ConversationHandler.END


async def mega_change_link_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    new_link = update.message.text.strip()
    await set_setting("mega_group_link", new_link)
    # Reset monitoring tracking when link changes
    await settings_col.update_one({"key": "mega_group_link_alert_sent"}, {"$set": {"value": False}}, upsert=True)
    await update.message.reply_text("✅ Mega Group Chat ID/Link Updated Successfully & Link Expiry Monitoring Reset!")
    return ConversationHandler.END


async def mega_change_caption_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    new_caption = update.message.text.strip()
    await set_setting("mega_caption", new_caption)
    await update.message.reply_text("✅ Mega Access Caption Updated Successfully")
    return ConversationHandler.END


async def mega_change_photo_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    if not update.message.photo:
        await update.message.reply_text("⚠️ Please send a valid photo.")
        return MEGA_CHANGING_PHOTO

    file_id = update.message.photo[-1].file_id
    await settings_col.update_one(
        {"key": "mega_photo"},
        {"$set": {"key": "mega_photo", "file_id": file_id}},
        upsert=True
    )
    await update.message.reply_text("✅ Mega Access Photo updated successfully!")
    return ConversationHandler.END


async def mega_change_menu_name_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    new_name = update.message.text.strip()
    await set_setting("mega_menu_name", new_name)
    await update.message.reply_text(f"✅ Successfully updated the Mega Menu button name to:\n\n{new_name}")
    return ConversationHandler.END


async def add_admin_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    try:
        new_admin_id = int(update.message.text.strip())
        await admins_col.update_one({"user_id": new_admin_id}, {"$set": {"user_id": new_admin_id}}, upsert=True)
        await update.message.reply_text(f"✅ Admin {new_admin_id} added successfully!")
    except ValueError:
        await update.message.reply_text("⚠️ Invalid User ID. Please send a numeric Telegram User ID.")
    return ConversationHandler.END


async def remove_admin_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    try:
        rem_id = int(update.message.text.strip())
        if rem_id in INITIAL_ADMIN_IDS:
            await update.message.reply_text("⚠️ Cannot remove primary default admin.")
            return ConversationHandler.END
        await admins_col.delete_one({"user_id": rem_id})
        await update.message.reply_text(f"✅ Admin {rem_id} removed successfully!")
    except ValueError:
        await update.message.reply_text("⚠️ Invalid User ID.")
    return ConversationHandler.END


async def add_product_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    text = update.message.text.strip()
    parts = [p.strip() for p in text.split("|")]
    if len(parts) < 3:
        await update.message.reply_text("⚠️ Invalid format. Please use: `Name | Price | Group Link`", parse_mode=ParseMode.HTML)
        return ADDING_PRODUCT

    name, price_str, link = parts[0], parts[1], parts[2]
    try:
        price = int(price_str)
    except ValueError:
        await update.message.reply_text("⚠️ Price must be numeric. Try again:")
        return ADDING_PRODUCT

    product_id = f"prod_{int(time.time())}"
    await products_col.insert_one({
        "product_id": product_id,
        "name": name,
        "price": price,
        "group_link": link,
        "link_alert_sent": False
    })
    await update.message.reply_text(f"✅ Product '{name}' added successfully with unique link and price!")
    return ConversationHandler.END


async def edit_product_name_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    p_id = context.user_data.get("editing_product_id")
    new_name = update.message.text.strip()
    await products_col.update_one({"product_id": p_id}, {"$set": {"name": new_name}})
    await update.message.reply_text(f"✅ Product name updated to: {new_name}")
    return ConversationHandler.END


async def edit_product_price_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    p_id = context.user_data.get("editing_product_id")
    try:
        new_price = int(update.message.text.strip())
        await products_col.update_one({"product_id": p_id}, {"$set": {"price": new_price}})
        await update.message.reply_text(f"✅ Product price updated to: ₹{new_price}")
    except ValueError:
        await update.message.reply_text("⚠️ Please enter a valid number.")
    return ConversationHandler.END


async def edit_product_link_receive(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    p_id = context.user_data.get("editing_product_id")
    new_link = update.message.text.strip()
    await products_col.update_one({"product_id": p_id}, {"$set": {"group_link": new_link, "link_alert_sent": False}})
    await update.message.reply_text("✅ Product link updated successfully & monitoring reset!")
    return ConversationHandler.END


async def set_howto_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return

    if not update.message.video:
        await update.message.reply_text("⚠️ Please send a video with the /sethowto command.")
        return

    file_id = update.message.video.file_id
    await settings_col.update_one({"key": "how_to_video"}, {"$set": {"file_id": file_id}}, upsert=True)
    await update.message.reply_text("✅ How to buy video updated successfully!")


async def receive_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not update.message.photo:
        await update.message.reply_text("⚠ Please send a valid image/screenshot of your payment!")
        return WAITING_FOR_SCREENSHOT

    user = update.effective_user
    photo_id = update.message.photo[-1].file_id
    
    if user.username:
        customer_mention = f"@{user.username}"
    else:
        customer_mention = f"<a href=\"tg://user?id={user.id}\">{user.first_name}</a>"

    support_username = await get_setting("support_username")

    mega_plan_id = context.user_data.get("mega_selected_plan_id")
    if mega_plan_id:
        existing_pending = await mega_purchases_col.find_one({"user_id": user.id, "status": "pending"})
        if existing_pending:
            await update.message.reply_text("⚠️ You already have a payment verification pending with admins.")
            return ConversationHandler.END

        plan = await mega_plans_col.find_one({"plan_id": mega_plan_id})
        if not plan:
            plan = {"name": "Mega Plan", "price": 100, "days": 0}

        p_name = plan.get("name", "Mega Plan")
        p_price = plan.get("price", 100)

        order_id = context.user_data.get("mega_order_id") or new_order_id()
        purchase_doc = await mega_purchases_col.find_one_and_update(
            {"order_id": order_id, "user_id": user.id, "status": "qr_sent", "expires_at": {"$gt": datetime.utcnow()}},
            {"$set": {"status": "pending", "date": update.message.date, "screenshot_file_id": photo_id}},
            return_document=True,
        )
        if not purchase_doc:
            await update.message.reply_text("⌛ This QR order is expired or unavailable. Please generate a new QR.")
            return ConversationHandler.END

        pending_msg = (
            "✅ Payment Verification Under Review\n\n"
            f"🆔 Order ID: <code>{purchase_doc['order_id']}</code>\n"
            f"Hello {customer_mention},\n\n"
            "Your payment verification request has been forwarded to our Admin for review. Please wait while the Admin verifies your payment.\n\n"
            "Once your payment is successfully verified, you will receive the group invitation link.\n\n"
            f"👤 Admin: {support_username}\n"
            "⏳ Status: Pending Verification\n\n"
            "Thank you for your patience and cooperation! 🙏"
        )
        await update.message.reply_text(pending_msg, parse_mode=ParseMode.HTML)

        admin_keyboard = [
            [
                InlineKeyboardButton("✅ Approve", callback_data=f"megaapprove_{user.id}"),
                InlineKeyboardButton("❌ Reject", callback_data=f"megareject_{user.id}"),
            ]
        ]

        forward_caption = (
            f"🔔 <b>New Mega Payment Verification Request!</b>\n\n"
            f"👤 User ID: <code>{user.id}</code>\n"
            f"🔗 Username : {customer_mention}\n"
            f"🆔 Order ID: <code>{purchase_doc['order_id']}</code>\n"
            f"📦 Plan: {p_name}\n"
            f"💰 Amount: ₹{purchase_doc.get('amount_text', p_price)}\n\n"
            f"Please check the screenshot below:"
        )

        context.user_data.pop("mega_selected_plan_id", None)

        all_admins = INITIAL_ADMIN_IDS.copy()
        async for adm in admins_col.find({}):
            if adm["user_id"] not in all_admins:
                all_admins.append(adm["user_id"])

        admin_screenshot_messages = []
        for admin_id in all_admins:
            try:
                sent_message = await context.bot.send_photo(
                    chat_id=admin_id,
                    photo=photo_id,
                    caption=forward_caption,
                    reply_markup=InlineKeyboardMarkup(admin_keyboard),
                    parse_mode=ParseMode.HTML,
                )
                admin_screenshot_messages.append(sent_message)
            except Exception as e:
                logger.error(f"Failed to forward mega screenshot to admin {admin_id}: {e}")

        verify_result = await check_famapp_payment(purchase_doc, True, context)
        if verify_result == "approved":
            for sent_message in admin_screenshot_messages:
                try:
                    await sent_message.edit_caption(
                        caption=forward_caption + "\n\n🟢 <b>APPROVED BY BOT</b>",
                        reply_markup=None,
                        parse_mode=ParseMode.HTML,
                    )
                except Exception as e:
                    logger.warning(f"Could not update auto-approved mega screenshot: {e}")
        if verify_result == "rejected":
            await mega_purchases_col.update_one({"_id": purchase_doc["_id"], "status": "pending"}, {"$set": {"status": "rejected", "auto_rejected": True}})
            for sent_message in admin_screenshot_messages:
                try:
                    await sent_message.edit_caption(
                        caption=forward_caption + "\n\n🔴 <b>REJECTED BY BOT</b>\n❌ Payment amount did not match.",
                        reply_markup=None,
                        parse_mode=ParseMode.HTML,
                    )
                except Exception as e:
                    logger.warning(f"Could not update auto-rejected mega screenshot: {e}")
            try:
                reject_msg = (
                    "⚠️ PAYMENT VERIFICATION FAILED\n\n"
                    f"Dear {customer_mention},\n\n"
                    f"Unfortunately, your payment could not be verified. Please contact our Admin {support_username} to resolve this issue and receive further assistance.\n\n"
                    "📌 Status: Verification Failed\n"
                    f"👤 Contact Admin: {support_username}\n\n"
                    "Thank you for your patience and cooperation. 🙏"
                )
                await context.bot.send_message(
                    chat_id=user.id, text=reject_msg, parse_mode=ParseMode.HTML
                )
            except Exception:
                pass
        elif verify_result == "pending":
            await context.bot.send_message(chat_id=user.id, text="⏳ FamApp email abhi nahi mila. Aapka order Pending hai; admin manually verify kar sakta hai.")
        context.user_data.pop("mega_selected_plan_id", None)
        return ConversationHandler.END

    existing_pending = await purchases_col.find_one({"user_id": user.id, "status": "pending"})
    if existing_pending:
        await update.message.reply_text("⚠️ You already have a payment verification pending with admins.")
        return ConversationHandler.END
    
    prod_id = context.user_data.get("selected_product_id", "default")
    product = await products_col.find_one({"product_id": prod_id})
    if not product:
        product = await products_col.find_one({"product_id": "default"})

    prod_name = product.get("name", "PREMIUM ACCESS") if product else "PREMIUM ACCESS"
    current_price = product.get("price", await get_setting("price")) if product else await get_setting("price")

    order_id = context.user_data.get("order_id") or new_order_id()
    purchase_doc = await purchases_col.find_one_and_update(
        {"order_id": order_id, "user_id": user.id, "status": "qr_sent"},
        {"$set": {"status": "pending", "date": update.message.date, "screenshot_file_id": photo_id}},
        return_document=True,
    )
    if not purchase_doc:
        await update.message.reply_text("⌛ This QR order is expired or unavailable. Please generate a new QR.")
        return ConversationHandler.END

    pending_msg = (
        "✅ Payment Verification Under Review\n\n"
        f"🆔 Order ID: <code>{purchase_doc['order_id']}</code>\n"
        f"Hello {customer_mention},\n\n"
        "Your payment verification request has been forwarded to our Admin for review. Please wait while the Admin verifies your payment.\n\n"
        "Once your payment is successfully verified, you will receive the group invitation link.\n\n"
        f"👤 Admin: {support_username}\n"
        "⏳ Status: Pending Verification\n\n"
        "Thank you for your patience and cooperation! 🙏"
    )
    await update.message.reply_text(pending_msg, parse_mode=ParseMode.HTML)

    admin_keyboard = [
        [
            InlineKeyboardButton("✅ Approve", callback_data=f"approve_{user.id}"),
            InlineKeyboardButton("❌ Reject", callback_data=f"reject_{user.id}"),
        ]
    ]

    forward_caption = (
        f"🔔 <b>New Payment Verification Request!</b>\n\n"
        f"👤 User ID: <code>{user.id}</code>\n"
        f"🔗 Username : {customer_mention}\n"
        f"🆔 Order ID: <code>{purchase_doc['order_id']}</code>\n"
        f"📦 Product: {prod_name}\n"
        f"💰 Amount: ₹{purchase_doc.get('amount_text', current_price)}\n\n"
        f"Please check the screenshot below:"
    )

    all_admins = INITIAL_ADMIN_IDS.copy()
    async for adm in admins_col.find({}):
        if adm["user_id"] not in all_admins:
            all_admins.append(adm["user_id"])

    admin_screenshot_messages = []
    for admin_id in all_admins:
        try:
            sent_message = await context.bot.send_photo(
                chat_id=admin_id,
                photo=photo_id,
                caption=forward_caption,
                reply_markup=InlineKeyboardMarkup(admin_keyboard),
                parse_mode=ParseMode.HTML,
            )
            admin_screenshot_messages.append(sent_message)
        except Exception as e:
            logger.error(f"Failed to forward screenshot to admin {admin_id}: {e}")

    verify_result = await check_famapp_payment(purchase_doc, False, context)
    if verify_result == "approved":
        for sent_message in admin_screenshot_messages:
            try:
                await sent_message.edit_caption(
                    caption=forward_caption + "\n\n🟢 <b>APPROVED BY BOT</b>",
                    reply_markup=None,
                    parse_mode=ParseMode.HTML,
                )
            except Exception as e:
                logger.warning(f"Could not update auto-approved screenshot: {e}")
    if verify_result == "rejected":
        await purchases_col.update_one({"_id": purchase_doc["_id"], "status": "pending"}, {"$set": {"status": "rejected", "auto_rejected": True}})
        for sent_message in admin_screenshot_messages:
            try:
                await sent_message.edit_caption(
                    caption=forward_caption + "\n\n🔴 <b>REJECTED BY BOT</b>\n❌ Payment amount did not match.",
                    reply_markup=None,
                    parse_mode=ParseMode.HTML,
                )
            except Exception as e:
                logger.warning(f"Could not update auto-rejected screenshot: {e}")
        try:
            reject_msg = (
                "⚠️ PAYMENT VERIFICATION FAILED\n\n"
                f"Dear {customer_mention},\n\n"
                f"Unfortunately, your payment could not be verified. Please contact our Admin {support_username} to resolve this issue and receive further assistance.\n\n"
                "📌 Status: Verification Failed\n"
                f"👤 Contact Admin: {support_username}\n\n"
                "Thank you for your patience and cooperation. 🙏"
            )
            await context.bot.send_message(
                chat_id=user.id, text=reject_msg, parse_mode=ParseMode.HTML
            )
        except Exception:
            pass
    elif verify_result == "pending":
        await context.bot.send_message(chat_id=user.id, text="⏳ FamApp email abhi nahi mila. Aapka order Pending hai; admin manually verify kar sakta hai.")
    context.user_data.pop("selected_product_id", None)
    return ConversationHandler.END


async def admin_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if not await is_admin(query.from_user.id):
        await query.answer("You are not authorized!", show_alert=True)
        return

    data = query.data.split("_")
    action = data[0]
    target_user_id = int(data[1])

    support_username = await get_setting("support_username")
    
    try:
        target_user = await context.bot.get_chat(target_user_id)
        if target_user.username:
            customer_mention = f"@{target_user.username}"
        else:
            customer_mention = f"<a href=\"tg://user?id={target_user_id}\">{target_user.first_name or 'Customer'}</a>"
    except Exception:
        customer_mention = f"<a href=\"tg://user?id={target_user_id}\">Customer</a>"

    if action in ["megaapprove", "megareject"]:
        purchase = await mega_purchases_col.find_one({"user_id": target_user_id, "status": "pending"})
        if not purchase:
            await query.answer("⚠️ This mega payment has already been processed or does not exist.", show_alert=True)
            try:
                await query.message.edit_reply_markup(reply_markup=None)
            except Exception:
                pass
            return

        admin_name = query.from_user.first_name or "Admin"

        if action == "megaapprove":
            await mega_purchases_col.update_one(
                {"user_id": target_user_id, "status": "pending"},
                {"$set": {"status": "approved"}},
            )

            plan_id = purchase.get("plan_id")
            plan = await mega_plans_col.find_one({"plan_id": plan_id})
            days = plan.get("days", 0) if plan else 0
            plan_name = purchase.get("plan_name", "Mega Plan")

            now = datetime.utcnow()
            if days > 0:
                expiry_time = now + timedelta(days=days)
            else:
                expiry_time = None

            mega_group_target = await get_setting("mega_group_link")
            invite_link = mega_group_target
            try:
                link_obj = await context.bot.create_chat_invite_link(
                    chat_id=mega_group_target,
                    member_limit=1,
                    creates_join_request=False
                )
                invite_link = link_obj.invite_link
            except Exception as e:
                logger.error(f"Failed to create single-use invite link for mega: {e}")

            await mega_subs_col.update_one(
                {"user_id": target_user_id},
                {
                    "$set": {
                        "user_id": target_user_id,
                        "plan_id": plan_id,
                        "plan_name": plan_name,
                        "approval_time": now,
                        "expiry_time": expiry_time,
                        "status": "active",
                        "invite_link": invite_link
                    }
                },
                upsert=True
            )

            success_msg = (
                "🔐 Here's your exclusive access link to join the premium channel\n\n"
                f"🔗 {invite_link}\n\n"
                "This link is valid for only 1 member be used\n\n"
                "Don't leave this channel. If you leave the channel it means your membership is over. Any condition rejoin penalty Membership Half Amount\n\n"
                f"Your subscription will be active for {days if days > 0 else 'Permanent'} days"
            )
            try:
                await context.bot.send_message(
                    chat_id=target_user_id, text=success_msg, parse_mode=ParseMode.HTML
                )
            except Exception as e:
                logger.error(f"Could not message user {target_user_id}: {e}")

            await query.message.edit_caption(
                caption=query.message.caption + f"\n\n🟢 <b>MEGA APPROVED by {admin_name}</b>",
                reply_markup=None,
                parse_mode=ParseMode.HTML,
            )

        elif action == "megareject":
            await mega_purchases_col.update_one(
                {"user_id": target_user_id, "status": "pending"},
                {"$set": {"status": "rejected"}},
            )

            reject_msg = (
                "⚠️ PAYMENT VERIFICATION FAILED\n\n"
                f"Dear {customer_mention},\n\n"
                f"Unfortunately, your payment could not be verified. Please contact our Admin {support_username} to resolve this issue and receive further assistance.\n\n"
                "📌 Status: Verification Failed\n"
                f"👤 Contact Admin: {support_username}\n\n"
                "Thank you for your patience and cooperation. 🙏"
            )
            try:
                await context.bot.send_message(
                    chat_id=target_user_id, text=reject_msg, parse_mode=ParseMode.HTML
                )
            except Exception as e:
                logger.error(f"Could not message user {target_user_id}: {e}")

            await query.message.edit_caption(
                caption=query.message.caption + f"\n\n🔴 <b>MEGA REJECTED by {admin_name}</b>",
                reply_markup=None,
                parse_mode=ParseMode.HTML,
            )
        return

    purchase = await purchases_col.find_one({"user_id": target_user_id, "status": "pending"})
    if not purchase:
        await query.answer("⚠️ This payment has already been processed or does not exist.", show_alert=True)
        try:
            await query.message.edit_reply_markup(reply_markup=None)
        except Exception:
            pass
        return

    admin_name = query.from_user.first_name or "Admin"

    prod_id = purchase.get("product_id", "default")
    product = await products_col.find_one({"product_id": prod_id})
    if product and product.get("group_link"):
        group_link = product.get("group_link")
    else:
        group_link = await get_setting("group_link")

    if action == "approve":
        await purchases_col.update_one(
            {"user_id": target_user_id, "status": "pending"},
            {"$set": {"status": "approved"}},
        )

        success_msg = (
            "✅ Payment Received Successfully!\n\n"
            "Hi 👋\n\n"
            "Thank you for your payment 💕\n\n"
            "🔗 Your private channel/product link 👇\n"
            f"{group_link}\n\n"
            "If you face any issue, feel free to message me anytime 😊\n\n"
            f"👉 {support_username}\n\n"
            "🙏 Thanks for trusting us!"
        )
        try:
            await context.bot.send_message(
                chat_id=target_user_id, text=success_msg, parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.error(f"Could not message user {target_user_id}: {e}")

        await query.message.edit_caption(
            caption=query.message.caption + f"\n\n🟢 <b>APPROVED by {admin_name}</b>",
            reply_markup=None,
            parse_mode=ParseMode.HTML,
        )

    elif action == "reject":
        await purchases_col.update_one(
            {"user_id": target_user_id, "status": "pending"},
            {"$set": {"status": "rejected"}},
        )

        reject_msg = (
            "⚠️ PAYMENT VERIFICATION FAILED\n\n"
            f"Dear {customer_mention},\n\n"
            f"Unfortunately, your payment could not be verified. Please contact our Admin {support_username} to resolve this issue and receive further assistance.\n\n"
            "📌 Status: Verification Failed\n"
            f"👤 Contact Admin: {support_username}\n\n"
            "Thank you for your patience and cooperation. 🙏"
        )
        try:
            await context.bot.send_message(
                chat_id=target_user_id, text=reject_msg, parse_mode=ParseMode.HTML
            )
        except Exception as e:
            logger.error(f"Could not message user {target_user_id}: {e}")

        await query.message.edit_caption(
            caption=query.message.caption + f"\n\n🔴 <b>REJECTED by {admin_name}</b>",
            reply_markup=None,
            parse_mode=ParseMode.HTML,
        )


async def check_expiring_subscriptions(context: ContextTypes.DEFAULT_TYPE):
    """Notify and remove expired Mega members independently, retrying failed kicks."""
    try:
        now = datetime.utcnow()
        group = await get_setting("mega_group_link")
        if not group:
            logger.error("Mega expiry: no group Chat ID configured; will retry next run")
            return
        chat_target = int(group) if str(group).lstrip("-").isdigit() else group
        cursor = mega_subs_col.find({
            "status": "active", "expiry_time": {"$ne": None, "$lte": now}
        })
        async for sub in cursor:
            user_id = sub["user_id"]
            selector = {"_id": sub["_id"], "status": "active"}
            plan_name = str(sub.get("plan_name", "Mega Plan"))
            start = sub.get("approval_time")
            end = sub.get("expiry_time")
            start_str = start.strftime("%Y-%m-%d") if isinstance(start, datetime) else "N/A"
            end_str = end.strftime("%Y-%m-%d") if isinstance(end, datetime) else "N/A"

            # A blocked or deactivated account must not prevent removal.
            if not sub.get("expiry_notification_attempted"):
                message = (
                    "📅 Your Mega Subscription Has Expired\n\n"
                    f"Your subscription to {plan_name} has expired.\n\n"
                    f"Plan: {plan_name}\n"
                    f"Start date: {start_str}\n"
                    f"End date: {end_str}\n\n"
                    "Your access has ended. To renew, send /start and choose Mega Access."
                )
                try:
                    await context.bot.send_message(chat_id=user_id, text=message)
                    logger.info("Mega expiry notification sent to user %s", user_id)
                    await mega_subs_col.update_one(selector, {"$set": {
                        "expiry_notification_attempted": True,
                        "expiry_notification_sent": True,
                    }})
                except Forbidden as exc:
                    logger.warning("Mega expiry DM unavailable for user %s: %s", user_id, exc)
                    await mega_subs_col.update_one(selector, {"$set": {
                        "expiry_notification_attempted": True,
                        "expiry_notification_sent": False,
                    }})
                except Exception as exc:
                    logger.warning("Mega expiry DM failed for user %s (will retry): %s", user_id, exc)

            # A successful ban removes the member. Unban allows future renewals.
            try:
                await context.bot.ban_chat_member(chat_id=chat_target, user_id=user_id)
            except Exception as exc:
                logger.error("Mega expiry KICK FAILED for user %s; retry next minute: %s", user_id, exc)
                continue  # Keep subscription active so the next job retries.

            # Mark expired as soon as removal succeeds, even if unban/revoke fails.
            await mega_subs_col.update_one(selector, {"$set": {
                "status": "expired", "expired_processed_at": datetime.utcnow(),
                "mega_kick_success": True,
            }})
            logger.info("Mega expiry: user %s removed from group %s", user_id, chat_target)

            try:
                await context.bot.unban_chat_member(chat_id=chat_target, user_id=user_id, only_if_banned=True)
            except Exception as exc:
                logger.warning("Mega expiry: unban for future renewal failed for %s: %s", user_id, exc)

            invite_link = sub.get("invite_link")
            if invite_link:
                try:
                    await context.bot.revoke_chat_invite_link(chat_id=chat_target, invite_link=invite_link)
                except Exception as exc:
                    logger.info("Mega expiry: invite link could not be revoked for %s: %s", user_id, exc)
    except Exception:
        logger.exception("Error in check_expiring_subscriptions job")


async def check_invite_link_validity(context: ContextTypes.DEFAULT_TYPE):
    """
    Background monitoring job to check product/group invite links for validity/expiry
    using Telegram Bot API capabilities (e.g., getting chat/invite link details where supported).
    """
    try:
        all_admins = INITIAL_ADMIN_IDS.copy()
        async for adm in admins_col.find({}):
            if adm["user_id"] not in all_admins:
                all_admins.append(adm["user_id"])

        # 1. Monitor products collection links
        products = await products_col.find({}).to_list(length=100)
        for prod in products:
            p_name = prod.get("name", "Product")
            link = prod.get("group_link", "")
            alert_sent = prod.get("link_alert_sent", False)
            
            is_invalid = False
            if link.startswith("-100") or link.startswith("@") or link.startswith("https://t.me/+"):
                # If it's a chat ID or public username/invite link, we can check via get_chat if accessible
                try:
                    if link.startswith("-100") or link.startswith("@"):
                        await context.bot.get_chat(chat_id=link)
                except Exception:
                    is_invalid = True
            else:
                if not link:
                    is_invalid = True

            if is_invalid and not alert_sent:
                alert_text = (
                    "⚠️ PRODUCT INVITE LINK ALERT\n\n"
                    f"📦 Product Name: {p_name}\n\n"
                    "🔗 Status: Old Invite Link Expired / Invalid\n\n"
                    "❌ This product's old Telegram invitation link is no longer valid.\n\n"
                    "🛠️ Action Required: Please update the product with a new valid invitation link."
                )
                for admin_id in all_admins:
                    try:
                        await context.bot.send_message(chat_id=admin_id, text=alert_text, parse_mode=ParseMode.HTML)
                    except Exception as e:
                        logger.error(f"Failed to send link alert to admin {admin_id}: {e}")
                
                await products_col.update_one({"product_id": prod.get("product_id")}, {"$set": {"link_alert_sent": True}})

        # 2. Monitor global Mega group link
        mega_link = await get_setting("mega_group_link")
        mega_alert_doc = await settings_col.find_one({"key": "mega_group_link_alert_sent"})
        mega_alert_sent = mega_alert_doc.get("value", False) if mega_alert_doc else False

        mega_invalid = False
        if mega_link and (mega_link.startswith("-100") or mega_link.startswith("@")):
            try:
                await context.bot.get_chat(chat_id=mega_link)
            except Exception:
                mega_invalid = True
        elif not mega_link:
            mega_invalid = True

        if mega_invalid and not mega_alert_sent:
            alert_text = (
                "⚠️ PRODUCT INVITE LINK ALERT\n\n"
                "📦 Product Name: Mega Access Group\n\n"
                "🔗 Status: Old Invite Link Expired / Invalid\n\n"
                "❌ This product's old Telegram invitation link is no longer valid.\n\n"
                "🛠️ Action Required: Please update the product with a new valid invitation link."
            )
            for admin_id in all_admins:
                try:
                    await context.bot.send_message(chat_id=admin_id, text=alert_text, parse_mode=ParseMode.HTML)
                except Exception as e:
                    logger.error(f"Failed to send mega link alert to admin {admin_id}: {e}")
            
            await settings_col.update_one({"key": "mega_group_link_alert_sent"}, {"$set": {"value": True}}, upsert=True)

    except Exception as e:
        logger.error(f"Error in check_invite_link_validity job: {e}")


async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    await update.message.reply_text(
        "📢 Send text, photo + caption, or video + caption. You will see a preview and choose auto-delete time before sending."
    )
    return WAITING_FOR_BROADCAST


def broadcast_controls(status):
    if status == "paused":
        return InlineKeyboardMarkup([[InlineKeyboardButton("▶️ Resume", callback_data="bc_resume"),
                                      InlineKeyboardButton("⏹ Stop", callback_data="bc_stop")]])
    if status == "running":
        return InlineKeyboardMarkup([[InlineKeyboardButton("⏸ Pause", callback_data="bc_pause"),
                                      InlineKeyboardButton("⏹ Stop", callback_data="bc_stop")]])
    return None


def broadcast_delete_keyboard():
    rows = [
        [InlineKeyboardButton("5 Minutes", callback_data="bc_delete_300"),
         InlineKeyboardButton("10 Minutes", callback_data="bc_delete_600")],
        [InlineKeyboardButton("30 Minutes", callback_data="bc_delete_1800"),
         InlineKeyboardButton("1 Hour", callback_data="bc_delete_3600")],
        [InlineKeyboardButton("3 Hours", callback_data="bc_delete_10800"),
         InlineKeyboardButton("6 Hours", callback_data="bc_delete_21600")],
        [InlineKeyboardButton("12 Hours", callback_data="bc_delete_43200"),
         InlineKeyboardButton("24 Hours", callback_data="bc_delete_86400")],
        [InlineKeyboardButton("✍️ Custom Time", callback_data="bc_delete_custom"),
         InlineKeyboardButton("♾️ Never Delete", callback_data="bc_delete_0")],
        [InlineKeyboardButton("❌ Cancel", callback_data="bc_cancel")],
    ]
    return InlineKeyboardMarkup(rows)


def broadcast_confirm_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("✅ Start Broadcast", callback_data="bc_confirm"),
                                  InlineKeyboardButton("❌ Cancel", callback_data="bc_cancel")]])


def format_delete_duration(seconds):
    if not seconds:
        return "Never Delete"
    if seconds % 86400 == 0:
        return f"{seconds // 86400} day(s)"
    if seconds % 3600 == 0:
        return f"{seconds // 3600} hour(s)"
    if seconds % 60 == 0:
        return f"{seconds // 60} minute(s)"
    return f"{seconds} seconds"


async def broadcast_custom_time(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pending = context.application.bot_data.get("broadcast_preview")
    if not pending or pending.get("owner") != update.effective_user.id:
        return ConversationHandler.END
    raw = (update.message.text or "").strip().lower()
    match = re.fullmatch(r"(\d+)\s*(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)?", raw)
    if not match:
        await update.message.reply_text("⚠️ Invalid time. Examples: 45 minutes, 2 hours, 1 day, or 90 seconds.")
        return WAITING_FOR_BROADCAST_DELETE_CUSTOM
    amount = int(match.group(1))
    unit = match.group(2) or "m"
    multiplier = 1 if unit in ("s", "sec", "secs", "second", "seconds") else (
        60 if unit in ("m", "min", "mins", "minute", "minutes") else (
            3600 if unit in ("h", "hr", "hrs", "hour", "hours") else 86400
        )
    )
    seconds = amount * multiplier
    if seconds < 60 or seconds > 30 * 86400:
        await update.message.reply_text("⚠️ Choose a duration from 1 minute to 30 days.")
        return WAITING_FOR_BROADCAST_DELETE_CUSTOM
    pending["delete_after"] = seconds
    await update.message.reply_text(
        f"📢 <b>Broadcast Confirmation</b>\n\n⏱ Auto Delete: {format_delete_duration(seconds)}\n\nStart broadcast?",
        reply_markup=broadcast_confirm_keyboard(), parse_mode=ParseMode.HTML
    )
    return WAITING_FOR_BROADCAST_DELETE_CUSTOM


async def schedule_broadcast_delete(application, record):
    """Schedule one persisted broadcast-message deletion."""
    if not application.job_queue:
        logger.error("JobQueue is unavailable; cannot schedule broadcast auto-delete")
        return
    delay = max(0, float(record.get("delete_at", time.time())) - time.time())
    application.job_queue.run_once(
        delete_broadcast_message,
        when=delay,
        data={"chat_id": record["chat_id"], "message_id": record["message_id"]},
        name=f"broadcast-delete-{record['chat_id']}-{record['message_id']}"
    )


async def delete_broadcast_message(context: ContextTypes.DEFAULT_TYPE):
    data = context.job.data or {}
    chat_id = data.get("chat_id")
    message_id = data.get("message_id")
    if chat_id is None or message_id is None:
        return
    try:
        await context.bot.delete_message(chat_id=chat_id, message_id=message_id)
        await broadcast_messages_col.update_one(
            {"chat_id": chat_id, "message_id": message_id},
            {"$set": {"status": "deleted", "deleted_at": time.time()}}
        )
    except BadRequest as exc:
        # Already deleted / too old / no longer accessible: don't loop forever.
        await broadcast_messages_col.update_one(
            {"chat_id": chat_id, "message_id": message_id},
            {"$set": {"status": "delete_failed", "last_error": str(exc), "failed_at": time.time()}}
        )
        logger.warning("Could not auto-delete broadcast message %s in %s: %s", message_id, chat_id, exc)
    except Exception as exc:
        logger.warning("Temporary auto-delete error for %s in %s: %s", message_id, chat_id, exc)
        # Keep it pending and retry after five minutes.
        await broadcast_messages_col.update_one(
            {"chat_id": chat_id, "message_id": message_id},
            {"$set": {"last_error": str(exc)}}
        )
        if context.job_queue:
            context.job_queue.run_once(
                delete_broadcast_message, when=300,
                data={"chat_id": chat_id, "message_id": message_id},
                name=f"broadcast-delete-retry-{chat_id}-{message_id}"
            )


async def restore_pending_broadcast_deletions(application):
    """Restore pending auto-deletions after a Render/process restart."""
    if not application.job_queue:
        logger.warning("JobQueue unavailable; pending broadcast deletions were not restored")
        return
    now = time.time()
    async for record in broadcast_messages_col.find({"status": "pending"}):
        if record.get("delete_at", now) <= now:
            await schedule_broadcast_delete(application, record)
        else:
            await schedule_broadcast_delete(application, record)


async def broadcast_control(update, context):
    query = update.callback_query
    await query.answer()
    if not await is_admin(query.from_user.id):
        return
    action = query.data
    state = context.application.bot_data.get("broadcast_state")

    if action == "bc_cancel":
        pending = context.application.bot_data.get("broadcast_preview")
        if pending and pending.get("owner") == query.from_user.id:
            context.application.bot_data.pop("broadcast_preview", None)
            context.user_data.pop("awaiting_broadcast_custom_time", None)
            await query.message.edit_text("❌ Broadcast cancelled before sending.")
        return ConversationHandler.END

    if action.startswith("bc_delete_"):
        pending = context.application.bot_data.get("broadcast_preview")
        if not pending or pending.get("owner") != query.from_user.id:
            await query.message.reply_text("⚠️ Preview expired. Send broadcast again.")
            return
        option = action.removeprefix("bc_delete_")
        if option == "custom":
            context.user_data["awaiting_broadcast_custom_time"] = True
            await query.message.edit_text(
                "✍️ Enter auto-delete time. Examples: <code>45 minutes</code>, <code>2 hours</code>, <code>1 day</code>.\n\nMinimum: 1 minute | Maximum: 30 days.",
                parse_mode=ParseMode.HTML
            )
            return WAITING_FOR_BROADCAST_DELETE_CUSTOM
        pending["delete_after"] = int(option)
        await query.message.edit_text(
            f"📢 <b>Broadcast Confirmation</b>\n\n⏱ Auto Delete: {format_delete_duration(int(option))}\n\n"
            "Start broadcast? Active users will receive it first, then remaining users.",
            reply_markup=broadcast_confirm_keyboard(), parse_mode=ParseMode.HTML
        )
        return WAITING_FOR_BROADCAST_DELETE_CUSTOM

    if action == "bc_confirm":
        pending = context.application.bot_data.get("broadcast_preview")
        if not pending or pending.get("owner") != query.from_user.id:
            await query.message.reply_text("⚠️ Preview expired. Send broadcast again.")
            return
        if state and state.get("status") in ("running", "paused"):
            await query.message.reply_text("⚠️ Another broadcast is already active.")
            return
        context.application.bot_data.pop("broadcast_preview", None)
        context.user_data.pop("awaiting_broadcast_custom_time", None)
        state = {"status": "running", "success": 0, "fail": 0, "processed": 0, "total": 0}
        context.application.bot_data["broadcast_state"] = state
        context.application.bot_data["broadcast_running"] = True
        await query.message.edit_text("🚀 Broadcast starting...", reply_markup=broadcast_controls("running"))
        context.application.create_task(
            _broadcast_worker(
                context.application, query.message.chat_id, query.message.message_id,
                pending["photo"], pending["video"], pending["caption"], pending["text"],
                int(pending.get("delete_after", 0)), state
            ), name="broadcast_worker"
        )
        return ConversationHandler.END

    if not state or state.get("status") not in ("running", "paused"):
        await query.message.reply_text("No active broadcast.")
        return
    if action == "bc_pause":
        state["status"] = "paused"
    elif action == "bc_resume":
        state["status"] = "running"
    elif action == "bc_stop":
        state["status"] = "stopped"
    await update_broadcast_progress(context.bot, query.message.chat_id, query.message.message_id, state)


async def update_broadcast_progress(bot, chat_id, msg_id, state):
    total = state.get("total", 0)
    done = state.get("processed", 0)
    status = state["status"]
    title = {"running": "🚀 Broadcast Running", "paused": "⏸ Broadcast Paused",
             "stopped": "⏹ Broadcast Stopped", "completed": "✅ Broadcast Completed"}.get(status, status)
    txt = (f"<b>{title}</b>\n\n📊 Total: {total}\n✅ Sent: {state['success']}\n"
           f"❌ Failed: {state['fail']}\n⏳ Remaining: {max(total-done, 0)}\n"
           f"📈 Progress: {done*100//total if total else 0}%")
    try:
        await bot.edit_message_text(chat_id=chat_id, message_id=msg_id, text=txt,
                                    parse_mode=ParseMode.HTML, reply_markup=broadcast_controls(status))
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            logger.warning("Broadcast status update: %s", e)
    except Exception as e:
        logger.warning("Broadcast status update: %s", e)


async def _broadcast_worker(application, admin_chat_id, status_message_id, photo_file, video_file,
                            caption_text, body_text, delete_after, state):
    """Active users first; pace sends and persist each successful auto-delete."""
    bot = application.bot
    try:
        active_users = await users_col.find({"status": "active"}, {"user_id": 1}).to_list(length=None)
        remaining_users = await users_col.find({"status": {"$ne": "active"}}, {"user_id": 1}).to_list(length=None)
        seen_ids = set()
        users = []
        for entry in active_users + remaining_users:
            uid = entry.get("user_id")
            if isinstance(uid, int) and uid not in seen_ids:
                seen_ids.add(uid)
                users.append(entry)
        state["total"] = len(users)
        state["active_total"] = len({u.get("user_id") for u in active_users if isinstance(u.get("user_id"), int)})
        last_update = time.monotonic()

        async def send_msg(uid):
            if not isinstance(uid, int):
                return None
            for attempt in range(5):
                try:
                    if video_file:
                        sent = await bot.send_video(chat_id=uid, video=video_file, caption=caption_text)
                    elif photo_file:
                        sent = await bot.send_photo(chat_id=uid, photo=photo_file, caption=caption_text)
                    else:
                        sent = await bot.send_message(chat_id=uid, text=body_text)
                    if delete_after > 0:
                        record = {
                            "chat_id": uid, "message_id": sent.message_id,
                            "delete_at": time.time() + delete_after,
                            "status": "pending", "created_at": time.time()
                        }
                        await broadcast_messages_col.update_one(
                            {"chat_id": uid, "message_id": sent.message_id},
                            {"$setOnInsert": record}, upsert=True
                        )
                        await schedule_broadcast_delete(application, record)
                    return sent
                except RetryAfter as exc:
                    retry_seconds = exc.retry_after.total_seconds() if hasattr(exc.retry_after, "total_seconds") else float(exc.retry_after)
                    await asyncio.sleep(max(1, retry_seconds) + 0.5)
                except (TimedOut, NetworkError) as exc:
                    if attempt < 4:
                        await asyncio.sleep(min(attempt + 1, 5))
                    else:
                        logger.warning("Broadcast network failure for %s: %s", uid, exc)
                        return None
                except Forbidden as exc:
                    logger.info("Broadcast recipient unavailable/blocked bot %s: %s", uid, exc)
                    return None
                except Exception as exc:
                    logger.warning("Broadcast failed for %s: %s", uid, exc)
                    return None
            return None

        # Conservative pacing: 20 recipients per batch, 0.05s between sends,
        # then an additional 1s pause between batches.
        for i in range(0, len(users), 20):
            while state["status"] == "paused":
                await asyncio.sleep(0.3)
            if state["status"] == "stopped":
                break
            chunk = users[i:i + 20]
            for index, entry in enumerate(chunk):
                while state["status"] == "paused":
                    await asyncio.sleep(0.3)
                if state["status"] == "stopped":
                    break
                result = await send_msg(entry.get("user_id"))
                if result is not None:
                    state["success"] += 1
                else:
                    state["fail"] += 1
                state["processed"] += 1
                if time.monotonic() - last_update >= 2 or state["processed"] == state["total"]:
                    await update_broadcast_progress(bot, admin_chat_id, status_message_id, state)
                    last_update = time.monotonic()
                if index < len(chunk) - 1:
                    await asyncio.sleep(0.05)
            if state["status"] == "stopped":
                break
            if i + 20 < len(users):
                await asyncio.sleep(1)
        if state["status"] != "stopped":
            state["status"] = "completed"
        await update_broadcast_progress(bot, admin_chat_id, status_message_id, state)
    except Exception:
        logger.exception("Broadcast worker interrupted")
        state["status"] = "stopped"
        await update_broadcast_progress(bot, admin_chat_id, status_message_id, state)
    finally:
        application.bot_data["broadcast_running"] = False


async def execute_broadcast(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await is_admin(update.message.from_user.id):
        return ConversationHandler.END
    state = context.application.bot_data.get("broadcast_state")
    if state and state.get("status") in ("running", "paused"):
        await update.message.reply_text("⚠️ A broadcast is already active.")
        return ConversationHandler.END
    photo = update.message.photo[-1].file_id if update.message.photo else None
    video = update.message.video.file_id if update.message.video else None
    caption = update.message.caption or ""
    body = update.message.text or ""
    if not (photo or video or body.strip()):
        await update.message.reply_text("⚠️ Please send a text message, photo with caption, or video with caption.")
        return WAITING_FOR_BROADCAST
    context.application.bot_data["broadcast_preview"] = {
        "owner": update.effective_user.id, "photo": photo, "video": video,
        "caption": caption, "text": body, "delete_after": 0
    }
    if video:
        await update.message.reply_video(video=video, caption=f"📢 Preview\n\n{caption}"[:1024])
    elif photo:
        await update.message.reply_photo(photo=photo, caption=f"📢 Preview\n\n{caption}"[:1024])
    else:
        await update.message.reply_text(f"📢 Preview:\n\n{body}"[:4096])
    await update.message.reply_text(
        "⏱ <b>How long should this broadcast post stay visible?</b>\n\nChoose auto-delete duration:",
        reply_markup=broadcast_delete_keyboard(), parse_mode=ParseMode.HTML
    )
    return WAITING_FOR_BROADCAST_DELETE_CUSTOM


async def stats_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return

    stats_text = await get_formatted_stats_text()
    await update.message.reply_text(stats_text, parse_mode=ParseMode.HTML)


async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_admin(update.message.from_user.id):
        return
    admin_text = "👑 <b>ADMIN PANEL</b>\n\nChoose an action below:"
    keyboard = [
        [InlineKeyboardButton("📊 Stats", callback_data="admin_stats"), InlineKeyboardButton("📢 Broadcast", callback_data="admin_broadcast")],
        [InlineKeyboardButton("💳 Change UPI ID", callback_data="set_upi"), InlineKeyboardButton("💰 Change Global Price", callback_data="set_price")],
        [InlineKeyboardButton("🔗 Change Global Link", callback_data="set_link"), InlineKeyboardButton("📝 Change Welcome", callback_data="set_welcome")],
        [InlineKeyboardButton("🖼 Change Start Photo", callback_data="set_start_photo_menu"), InlineKeyboardButton("🎥 Change HowTo Video", callback_data="set_howto_menu")],
        [InlineKeyboardButton("🆘 Change Support", callback_data="set_support")],
        [InlineKeyboardButton("➕ Add Admin", callback_data="add_admin_menu"), InlineKeyboardButton("➖ Remove Admin", callback_data="remove_admin_menu")],
        [InlineKeyboardButton("📦 Add Product", callback_data="add_product_menu"), InlineKeyboardButton("🗑️ Remove Product", callback_data="remove_product_menu")],
        [InlineKeyboardButton("✏️ Manage Products", callback_data="manage_products_menu")],
        [InlineKeyboardButton("📁 Mega File Manager", callback_data="mega_admin_menu")],
        [InlineKeyboardButton("🔙 Back to Menu", callback_data="main_menu")],
    ]
    await update.message.reply_text(admin_text, reply_markup=InlineKeyboardMarkup(keyboard), parse_mode=ParseMode.HTML)


def main():
    keep_alive()

    app = Application.builder().token(BOT_TOKEN).build()

    async def post_init(application: Application):
        await initialize_settings()
        if application.job_queue:
            application.job_queue.run_repeating(check_expiring_subscriptions, interval=60, first=10)
            application.job_queue.run_repeating(check_invite_link_validity, interval=300, first=30)
            application.job_queue.run_repeating(expire_payment_qrs, interval=60, first=15)
            await restore_pending_broadcast_deletions(application)
        logger.info("Bot is up and running...")

    app.post_init = post_init

    callback_pattern = (
        "^(buy_.*|how|main_menu|admin_panel|admin_stats|admin_broadcast|set_upi|set_price|"
        "set_link|set_welcome|set_start_photo_menu|set_howto_menu|set_support|add_admin_menu|remove_admin_menu|"
        "add_product_menu|remove_product_menu|manage_products_menu|delprod_.*|editprod_.*|"
        "epname_.*|epprice_.*|eplink_.*|mega_access_menu|megabuy_.*|mega_admin_menu|"
        "mega_add_plan_menu|mega_remove_plan_menu|megadelplan_.*|mega_change_price_menu|"
        "megachprice_.*|mega_change_days_menu|megachdays_.*|mega_set_link|mega_set_caption|"
        "mega_set_photo|mega_change_menu_name|mega_stats|mega_copy_plan_menu)$"
    )

    conv_handler = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(button_router, pattern=callback_pattern),
            CommandHandler("broadcast", broadcast_command),
            CommandHandler("start", direct_start),
            CommandHandler("admin", admin_command),
        ],
        states={
            WAITING_FOR_SCREENSHOT: [MessageHandler(filters.PHOTO, receive_screenshot)],
            WAITING_FOR_BROADCAST: [
                MessageHandler((filters.PHOTO | filters.VIDEO | filters.TEXT) & ~filters.COMMAND, execute_broadcast)
            ],
            WAITING_FOR_BROADCAST_DELETE_CUSTOM: [
                CallbackQueryHandler(broadcast_control, pattern="^bc_(confirm|cancel|delete_.*)$"),
                MessageHandler(filters.TEXT & ~filters.COMMAND, broadcast_custom_time)
            ],
            SETTING_UPI: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_set_upi_receive)],
            SETTING_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_set_price_receive)],
            SETTING_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_set_link_receive)],
            SETTING_WELCOME: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_set_welcome_receive)],
            SETTING_START_PHOTO: [MessageHandler(filters.PHOTO, admin_set_start_photo_receive)],
            SETTING_HOWTO: [MessageHandler(filters.VIDEO, admin_set_howto_receive)],
            SETTING_SUPPORT: [MessageHandler(filters.TEXT & ~filters.COMMAND, admin_set_support_receive)],
            ADDING_ADMIN: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_admin_receive)],
            REMOVING_ADMIN: [MessageHandler(filters.TEXT & ~filters.COMMAND, remove_admin_receive)],
            ADDING_PRODUCT: [MessageHandler(filters.TEXT & ~filters.COMMAND, add_product_receive)],
            EDITING_PRODUCT_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_product_name_receive)],
            EDITING_PRODUCT_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_product_price_receive)],
            EDITING_PRODUCT_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, edit_product_link_receive)],
            MEGA_ADDING_PLAN: [MessageHandler(filters.TEXT & ~filters.COMMAND, mega_add_plan_receive)],
            MEGA_CHANGING_PRICE: [MessageHandler(filters.TEXT & ~filters.COMMAND, mega_change_price_receive)],
            MEGA_CHANGING_DAYS: [MessageHandler(filters.TEXT & ~filters.COMMAND, mega_change_days_receive)],
            MEGA_CHANGING_LINK: [MessageHandler(filters.TEXT & ~filters.COMMAND, mega_change_link_receive)],
            MEGA_CHANGING_CAPTION: [MessageHandler(filters.TEXT & ~filters.COMMAND, mega_change_caption_receive)],
            MEGA_CHANGING_PHOTO: [MessageHandler(filters.PHOTO, mega_change_photo_receive)],
            MEGA_CHANGING_MENU_NAME: [MessageHandler(filters.TEXT & ~filters.COMMAND, mega_change_menu_name_receive)],
        },
        fallbacks=[
            CommandHandler("start", direct_start),
            CallbackQueryHandler(button_router, pattern=callback_pattern),
        ],
    )

    app.add_handler(CommandHandler("admin", admin_command))
    app.add_handler(CommandHandler("stats", stats_command))
    app.add_handler(CommandHandler("sethowto", set_howto_command))
    app.add_handler(conv_handler)
    app.add_handler(CallbackQueryHandler(show_copy_link, pattern="^(copyprod_|copymega_).+"))
    app.add_handler(CallbackQueryHandler(broadcast_control, pattern="^bc_(confirm|cancel|pause|resume|stop|delete_.*)$"))
    app.add_handler(CallbackQueryHandler(admin_action, pattern="^(approve|reject|megaapprove|megareject)_"))

    app.run_polling()


if __name__ == "__main__":
    main()
