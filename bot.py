import asyncio
import html
import json
import logging
import os
import re
import sqlite3
import time
from datetime import datetime
from typing import Optional

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatMemberStatus, ChatType, ParseMode
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    CallbackQuery,
    FSInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

# ==================== ТИЙКАРҒЫ САЗЛАЎЛАР ====================
BOT_TOKEN = os.getenv("BOT_TOKEN")
if not BOT_TOKEN:
    raise ValueError("BOT_TOKEN табылмады! Хостингте Переменные окружения (Environment Variables) бөлимине BOT_TOKEN қосың.")

PRIMARY_SUPER_ADMIN = "realist1995"  # @ белгисиз
DB_PATH = "tablo.db"

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher(storage=MemoryStorage())
router = Router()
dp.include_router(router)


# ==================== FSM ҲАЛАТЛАРЫ ====================
class AdminStates(StatesGroup):
    waiting_card_number = State()
    waiting_card_owner = State()
    waiting_tariff_price = State()
    waiting_add_superadmin = State()
    waiting_del_superadmin = State()
    waiting_group_msg = State()
    waiting_grant_days = State()
    waiting_broadcast_users = State()
    waiting_broadcast_groups = State()


class PaymentStates(StatesGroup):
    waiting_receipt = State()


# ==================== МАҒЛЫЎМАТЛАР БАЗАСЫ (SQLite) ====================
def db_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    conn = db_conn()
    cur = conn.cursor()

    cur.execute("""
    CREATE TABLE IF NOT EXISTS bot_config (
        key TEXT PRIMARY KEY,
        value TEXT
    )
    """)

    defaults = {
        "card_number": "9860 0101 3596 3923",
        "card_owner": "Бекимбетов Мусажалил",
        "price_1": "6000",
        "price_3": "15000",
        "price_6": "25000",
        "price_12": "40000",
        "maintenance": "0",
    }
    for k, v in defaults.items():
        cur.execute("INSERT OR IGNORE INTO bot_config (key, value) VALUES (?, ?)", (k, v))

    cur.execute("""
    CREATE TABLE IF NOT EXISTS super_admins (
        username TEXT PRIMARY KEY,
        user_id INTEGER
    )
    """)
    cur.execute("INSERT OR IGNORE INTO super_admins (username) VALUES (?)", (PRIMARY_SUPER_ADMIN.lower(),))

    cur.execute("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        full_name TEXT,
        is_blocked INTEGER DEFAULT 0,
        created_at INTEGER
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS groups (
        chat_id INTEGER PRIMARY KEY,
        title TEXT,
        tablo_active INTEGER DEFAULT 0,
        host_id INTEGER,
        host_name TEXT,
        points_per_check INTEGER DEFAULT 10,
        allow_all_admins INTEGER DEFAULT 0,
        auto_clear_on_off INTEGER DEFAULT 1,
        expires_at INTEGER DEFAULT 0,
        payer_id INTEGER,
        warned_24h INTEGER DEFAULT 0,
        expired_notified INTEGER DEFAULT 0,
        is_blocked INTEGER DEFAULT 0,
        is_vip INTEGER DEFAULT 0
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS group_members (
        chat_id INTEGER,
        user_id INTEGER,
        username TEXT,
        full_name TEXT,
        score INTEGER DEFAULT 0,
        PRIMARY KEY (chat_id, user_id)
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS scored_messages (
        chat_id INTEGER,
        message_id INTEGER,
        scored_by INTEGER,
        scored_at INTEGER,
        PRIMARY KEY (chat_id, message_id)
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS score_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER,
        admin_id INTEGER,
        admin_name TEXT,
        target_id INTEGER,
        target_name TEXT,
        delta INTEGER,
        msg_id INTEGER,
        msg_text TEXT,
        created_at INTEGER
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS tablo_backups (
        chat_id INTEGER PRIMARY KEY,
        host_id INTEGER,
        host_name TEXT,
        scores_json TEXT,
        saved_at INTEGER
    )
    """)

    cur.execute("""
    CREATE TABLE IF NOT EXISTS payments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER,
        user_id INTEGER,
        months INTEGER,
        amount INTEGER,
        status TEXT DEFAULT 'active',
        created_at INTEGER
    )
    """)

    conn.commit()
    conn.close()


# ==================== ЖӘРДЕМШИ ФУНКЦИЯЛАР ====================
def get_cfg(key: str) -> str:
    conn = db_conn()
    row = conn.execute("SELECT value FROM bot_config WHERE key=?", (key,)).fetchone()
    conn.close()
    return row["value"] if row else ""


def set_cfg(key: str, value: str):
    conn = db_conn()
    conn.execute("INSERT OR REPLACE INTO bot_config (key, value) VALUES (?, ?)", (key, str(value)))
    conn.commit()
    conn.close()


def is_super_admin(user_id: int, username: Optional[str]) -> bool:
    conn = db_conn()
    uname = (username or "").lower()
    if uname == PRIMARY_SUPER_ADMIN.lower():
        conn.execute("UPDATE super_admins SET user_id=? WHERE username=?", (user_id, uname))
        conn.commit()
        conn.close()
        return True
    row = conn.execute(
        "SELECT 1 FROM super_admins WHERE user_id=? OR (username=? AND username != '')",
        (user_id, uname),
    ).fetchone()
    if row and uname:
        conn.execute("UPDATE super_admins SET user_id=? WHERE username=?", (user_id, uname))
        conn.commit()
    conn.close()
    return row is not None


def get_super_admin_ids() -> list[int]:
    conn = db_conn()
    rows = conn.execute("SELECT user_id FROM super_admins WHERE user_id IS NOT NULL").fetchall()
    conn.close()
    return [r["user_id"] for r in rows]


def save_user(user):
    conn = db_conn()
    conn.execute(
        """
        INSERT INTO users (user_id, username, full_name, created_at)
        VALUES (?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, full_name=excluded.full_name
        """,
        (user.id, (user.username or "").lower(), user.full_name, int(time.time())),
    )
    conn.commit()
    conn.close()


def ensure_group(chat_id: int, title: str):
    conn = db_conn()
    conn.execute(
        """
        INSERT INTO groups (chat_id, title) VALUES (?, ?)
        ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title
        """,
        (chat_id, title or "Топар"),
    )
    conn.commit()
    conn.close()


def get_group(chat_id: int):
    conn = db_conn()
    row = conn.execute("SELECT * FROM groups WHERE chat_id=?", (chat_id,)).fetchone()
    conn.close()
    return row


def save_member(chat_id: int, user_id: int, username: Optional[str], full_name: str):
    conn = db_conn()
    conn.execute(
        """
        INSERT INTO group_members (chat_id, user_id, username, full_name, score)
        VALUES (?, ?, ?, ?, 0)
        ON CONFLICT(chat_id, user_id) DO UPDATE SET
            username=excluded.username,
            full_name=excluded.full_name
        """,
        (chat_id, user_id, (username or "").lower(), full_name),
    )
    conn.commit()
    conn.close()


def mention(user_id: int, name: str) -> str:
    return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'


async def is_bot_admin(chat_id: int) -> bool:
    try:
        me = await bot.get_me()
        member = await bot.get_chat_member(chat_id, me.id)
        return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
    except Exception:
        return False


async def is_chat_admin(chat_id: int, user_id: int, username: Optional[str] = None) -> bool:
    if is_super_admin(user_id, username):
        return True
    try:
        member = await bot.get_chat_member(chat_id, user_id)
        return member.status in (ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.CREATOR)
    except Exception:
        return False


def has_active_sub(group_row, user_id: int, username: Optional[str]) -> bool:
    if is_super_admin(user_id, username):
        return True
    if not group_row:
        return False
    if group_row["is_vip"]:
        return True
    return group_row["expires_at"] > int(time.time())


def format_leaderboard(chat_id: int, title: str = "📊 <b>Ҳәзирги нәтийжелер:</b>") -> tuple[str, list]:
    conn = db_conn()
    rows = conn.execute(
        "SELECT user_id, full_name, score FROM group_members WHERE chat_id=? AND score != 0 ORDER BY score DESC, full_name ASC",
        (chat_id,),
    ).fetchall()
    conn.close()

    if not rows:
        return f"{title}\n\n<i>Ҳәзирше ҳеш кимде бал жоқ.</i>", []

    lines = [title, ""]
    rank = 0
    prev_score = None
    top_winners = []
    max_score = rows[0]["score"]

    for idx, r in enumerate(rows, start=1):
        if r["score"] != prev_score:
            rank = idx
            prev_score = r["score"]
        if r["score"] == max_score and max_score > 0:
            top_winners.append(r)

        if rank == 1:
            medal = "🥇"
        elif rank == 2:
            medal = "🥈"
        elif rank == 3:
            medal = "🥉"
        else:
            medal = f"{rank}."
        lines.append(f"{medal} {mention(r['user_id'], r['full_name'])} — <b>{r['score']}</b> бал")

    return "\n".join(lines), top_winners


def add_score_db(
    chat_id: int,
    admin_id: int,
    admin_name: str,
    target_id: int,
    target_name: str,
    target_username: Optional[str],
    delta: int,
    msg_id: Optional[int] = None,
    msg_text: str = "",
) -> int:
    conn = db_conn()
    conn.execute(
        """
        INSERT INTO group_members (chat_id, user_id, username, full_name, score)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(chat_id, user_id) DO UPDATE SET
            full_name=excluded.full_name,
            username=COALESCE(NULLIF(excluded.username, ''), group_members.username),
            score=group_members.score + ?
        """,
        (chat_id, target_id, (target_username or "").lower(), target_name, delta, delta),
    )
    new_score = conn.execute(
        "SELECT score FROM group_members WHERE chat_id=? AND user_id=?", (chat_id, target_id)
    ).fetchone()["score"]

    if msg_id:
        conn.execute(
            "INSERT OR REPLACE INTO scored_messages (chat_id, message_id, scored_by, scored_at) VALUES (?, ?, ?, ?)",
            (chat_id, msg_id, admin_id, int(time.time())),
        )

    conn.execute(
        """
        INSERT INTO score_logs (chat_id, admin_id, admin_name, target_id, target_name, delta, msg_id, msg_text, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (chat_id, admin_id, admin_name, target_id, target_name, delta, msg_id or 0, msg_text[:100], int(time.time())),
    )
    conn.commit()
    conn.close()
    return new_score


PENDING_DUPES: dict[str, dict] = {}

SHORT_HELP_TEXT = (
    "📖 <b>Қысқа қолланба:</b>\n\n"
    "1. Ботты топарға қосып <b>админ</b> етиң ҳәм төлем арқалы активлестириң.\n"
    "2. <code>/on</code> — баслаў | <code>/off</code> — жуўмақлаў | <code>/top</code> — нәтийже | <code>/settings</code> — сазлаўлар.\n"
    "3. <b>Бал бериў:</b> хабарға reply етип <code>✅</code> ямаса <code>+100</code> жазың (яки <code>@username +100</code>).\n\n"
    f"📞 <i>Егер булардан да басқа сораўыңыз яки сонда да түсинбесеңиз, мениң баслығыма <b>@{PRIMARY_SUPER_ADMIN}</b> хабарлассаңыз болады.</i>"
)


# ==================== ЖЕКЕ ЧАТ: /start, /help ҲӘМ ТӨЛЕМ ====================
def main_private_kb(is_sa: bool) -> InlineKeyboardMarkup:
    buttons = [
        [InlineKeyboardButton(text="💳 Топар ушын төлем қылыў / Создырыў", callback_data="pay_start")],
        [InlineKeyboardButton(text="📖 Қысқа қолланба", callback_data="help_info")],
    ]
    if is_sa:
        buttons.append([InlineKeyboardButton(text="👑 Супер-админ панели", callback_data="sa_menu")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


@router.message(CommandStart(), F.chat.type == ChatType.PRIVATE)
async def cmd_start_private(message: Message, state: FSMContext):
    await state.clear()
    save_user(message.from_user)
    sa = is_super_admin(message.from_user.id, message.from_user.username)

    text = (
        "Ассалаўма әлейкум! Мен <b>Муса Бекимбетов</b> жаратқан <b>Супер есаплаўшы ботпан</b>.\n\n"
        "Мен топарлардағы викторина, тест ҳәм турнирлерде балларды тез, анық ҳәм әдил есаплап беремен.\n\n"
        "📌 <b>Иске қосыў ушын:</b>\n"
        "1. Мени топарыңызға қосың ҳәм <b>админ</b> етиң.\n"
        "2. Төмендеги түйме арқалы топарыңыз ушын абонентлик мүддетти активлестириң.\n"
        "3. Топарда <code>/on</code> басып ойынды баслаң!"
    )
    await message.answer(text, reply_markup=main_private_kb(sa))


@router.message(Command("help"), F.chat.type == ChatType.PRIVATE)
async def cmd_help_private(message: Message):
    await message.answer(
        SHORT_HELP_TEXT,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Бас меню", callback_data="back_main")]]
        ),
    )


@router.callback_query(F.data == "help_info")
async def cb_help(call: CallbackQuery):
    await call.message.edit_text(
        SHORT_HELP_TEXT,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Артқа", callback_data="back_main")]]
        ),
    )


@router.callback_query(F.data == "back_main")
async def cb_back_main(call: CallbackQuery, state: FSMContext):
    await state.clear()
    sa = is_super_admin(call.from_user.id, call.from_user.username)
    await call.message.edit_text("Бас меню:", reply_markup=main_private_kb(sa))


@router.callback_query(F.data == "pay_start")
async def cb_pay_start(call: CallbackQuery):
    conn = db_conn()
    groups = conn.execute("SELECT chat_id, title FROM groups WHERE is_blocked=0").fetchall()
    conn.close()

    if not groups:
        await call.answer("Бот еле ҳеш бир топарға қосылмаған. Алдын ботты топарыңызға қосып админ етиң!", show_alert=True)
        return

    kb = []
    for g in groups:
        if await is_chat_admin(g["chat_id"], call.from_user.id, call.from_user.username):
            kb.append([InlineKeyboardButton(text=f"👥 {g['title']}", callback_data=f"pay_grp:{g['chat_id']}")])

    if not kb:
        await call.answer("Сиз админ болған топар табылмады. Ботты топарыңызға қосып админ етиң!", show_alert=True)
        return

    kb.append([InlineKeyboardButton(text="⬅️ Артқа", callback_data="back_main")])
    await call.message.edit_text("💳 Қайсы топар ушын төлем қыласыз?", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@router.callback_query(F.data.startswith("pay_grp:"))
async def cb_pay_grp(call: CallbackQuery):
    chat_id = int(call.data.split(":")[1])
    p1, p3, p6, p12 = get_cfg("price_1"), get_cfg("price_3"), get_cfg("price_6"), get_cfg("price_12")
    kb = [
        [InlineKeyboardButton(text=f"1 ай — {p1} сум", callback_data=f"pay_plan:{chat_id}:1:{p1}")],
        [InlineKeyboardButton(text=f"3 ай — {p3} сум", callback_data=f"pay_plan:{chat_id}:3:{p3}")],
        [InlineKeyboardButton(text=f"6 ай — {p6} сум", callback_data=f"pay_plan:{chat_id}:6:{p6}")],
        [InlineKeyboardButton(text=f"1 жыл — {p12} сум", callback_data=f"pay_plan:{chat_id}:12:{p12}")],
        [InlineKeyboardButton(text="⬅️ Артқа", callback_data="pay_start")],
    ]
    await call.message.edit_text("📅 Тарифти таңлаң:", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@router.callback_query(F.data.startswith("pay_plan:"))
async def cb_pay_plan(call: CallbackQuery, state: FSMContext):
    _, chat_id, months, amount = call.data.split(":")
    await state.update_data(chat_id=int(chat_id), months=int(months), amount=int(amount))
    await state.set_state(PaymentStates.waiting_receipt)

    card = get_cfg("card_number")
    owner = get_cfg("card_owner")
    text = (
        f"💳 <b>Төлем мағлыўматлары:</b>\n\n"
        f"• Тариф: <b>{months} ай</b>\n"
        f"• Сумма: <b>{amount} сум</b>\n"
        f"• Карта: <code>{card}</code>\n"
        f"• Ийеси: <b>{html.escape(owner)}</b>\n\n"
        "📸 Төлем қылғаннан кейин <b>чек сүретин (скриншот)</b> усы жерге жибериң.\n"
        "<i>⚠️ Жалған чек жибергенлер блокқа түсириледи!</i>"
    )
    await call.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="❌ Бийкар етиў", callback_data="back_main")]]
        ),
    )


@router.message(PaymentStates.waiting_receipt, F.photo)
async def handle_receipt_photo(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = data["chat_id"]
    months = data["months"]
    amount = data["amount"]
    await state.clear()

    grp = get_group(chat_id)
    now = int(time.time())
    base_time = max(now, grp["expires_at"] if grp else now)
    new_exp = base_time + months * 30 * 86400

    conn = db_conn()
    conn.execute(
        """
        UPDATE groups SET expires_at=?, payer_id=?, warned_24h=0, expired_notified=0, is_blocked=0
        WHERE chat_id=?
        """,
        (new_exp, message.from_user.id, chat_id),
    )
    cur = conn.execute(
        "INSERT INTO payments (chat_id, user_id, months, amount, created_at) VALUES (?, ?, ?, ?, ?)",
        (chat_id, message.from_user.id, months, amount, now),
    )
    pay_id = cur.lastrowid
    conn.commit()
    conn.close()

    exp_str = datetime.fromtimestamp(new_exp).strftime("%d.%m.%Y %H:%M")
    await message.answer(
        f"✅ <b>Төлем қабыл етилди!</b>\n"
        f"Топар: <b>{html.escape(grp['title'])}</b>\n"
        f"Абонентлик мүддет: <b>{exp_str}</b> шекем активлестирилди."
    )

    sa_kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="❌ Мүддетти бийкар етиў", callback_data=f"sa_revoke:{chat_id}:{pay_id}")],
            [InlineKeyboardButton(text="🚫 Блоклаў (Топар+Адам)", callback_data=f"sa_block:{chat_id}:{message.from_user.id}")],
            [InlineKeyboardButton(text="✉️ Топарға хабар жазыў", callback_data=f"sa_msggrp:{chat_id}")],
        ]
    )
    caption = (
        f"🧾 <b>Жаңа төлем чеги!</b>\n"
        f"Топар: <b>{html.escape(grp['title'])}</b> (<code>{chat_id}</code>)\n"
        f"Төлеўши: {mention(message.from_user.id, message.from_user.full_name)} (@{message.from_user.username or 'жоқ'})\n"
        f"Тариф: <b>{months} ай ({amount} сум)</b>\n"
        f"Жаңа мүддет: <b>{exp_str}</b>"
    )
    for sa_id in get_super_admin_ids():
        try:
            await bot.send_photo(sa_id, message.photo[-1].file_id, caption=caption, reply_markup=sa_kb)
        except Exception:
            pass


# ==================== СУПЕР-АДМИН ПАНЕЛИ ====================
def sa_menu_kb() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💰 Төлем ҳәм Тариф сазлаўлары", callback_data="sa_billing")],
            [InlineKeyboardButton(text="👥 Топарларды басқарыў", callback_data="sa_groups")],
            [InlineKeyboardButton(text="📊 Статистика ҳәм Түсим", callback_data="sa_stats")],
            [InlineKeyboardButton(text="📢 Хабар тарқатыў (Рассылка)", callback_data="sa_broadcast")],
            [InlineKeyboardButton(text="👑 Супер-админлер", callback_data="sa_admins")],
            [InlineKeyboardButton(text="⚙️ Қосымша (Backup / Режим)", callback_data="sa_extra")],
            [InlineKeyboardButton(text="⬅️ Бас меню", callback_data="back_main")],
        ]
    )


@router.callback_query(F.data == "sa_menu")
async def cb_sa_menu(call: CallbackQuery, state: FSMContext):
    if not is_super_admin(call.from_user.id, call.from_user.username):
        return
    await state.clear()
    await call.message.edit_text("👑 <b>Супер-админ панели:</b>", reply_markup=sa_menu_kb())


@router.callback_query(F.data == "sa_billing")
async def cb_sa_billing(call: CallbackQuery):
    if not is_super_admin(call.from_user.id, call.from_user.username):
        return
    text = (
        f"💰 <b>Төлем сазлаўлары:</b>\n\n"
        f"Карта: <code>{get_cfg('card_number')}</code>\n"
        f"Ийеси: <b>{html.escape(get_cfg('card_owner'))}</b>\n"
        f"1 ай: {get_cfg('price_1')} | 3 ай: {get_cfg('price_3')}\n"
        f"6 ай: {get_cfg('price_6')} | 1 жыл: {get_cfg('price_12')}"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💳 Карта номерин өзгертиў", callback_data="sa_edit_card")],
            [InlineKeyboardButton(text="👤 Карта ийесин өзгертиў", callback_data="sa_edit_owner")],
            [
                InlineKeyboardButton(text="1 ай баҳасы", callback_data="sa_edit_p:price_1"),
                InlineKeyboardButton(text="3 ай баҳасы", callback_data="sa_edit_p:price_3"),
            ],
            [
                InlineKeyboardButton(text="6 ай баҳасы", callback_data="sa_edit_p:price_6"),
                InlineKeyboardButton(text="1 жыл баҳасы", callback_data="sa_edit_p:price_12"),
            ],
            [InlineKeyboardButton(text="⬅️ Артқа", callback_data="sa_menu")],
        ]
    )
    await call.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data == "sa_edit_card")
async def cb_sa_edit_card(call: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_card_number)
    await call.message.edit_text("Жаңа карта номерин жазың:")


@router.message(AdminStates.waiting_card_number)
async def msg_sa_card(message: Message, state: FSMContext):
    set_cfg("card_number", message.text.strip())
    await state.clear()
    await message.answer("✅ Карта номери жаңаланды!", reply_markup=sa_menu_kb())


@router.callback_query(F.data == "sa_edit_owner")
async def cb_sa_edit_owner(call: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_card_owner)
    await call.message.edit_text("Карта ийесиниң жаңа атын жазың:")


@router.message(AdminStates.waiting_card_owner)
async def msg_sa_owner(message: Message, state: FSMContext):
    set_cfg("card_owner", message.text.strip())
    await state.clear()
    await message.answer("✅ Карта ийеси жаңаланды!", reply_markup=sa_menu_kb())


@router.callback_query(F.data.startswith("sa_edit_p:"))
async def cb_sa_edit_p(call: CallbackQuery, state: FSMContext):
    key = call.data.split(":")[1]
    await state.update_data(price_key=key)
    await state.set_state(AdminStates.waiting_tariff_price)
    await call.message.edit_text("Жаңа баҳаны сан менен жазың (мысалы: 10000):")


@router.message(AdminStates.waiting_tariff_price)
async def msg_sa_price(message: Message, state: FSMContext):
    if not message.text.strip().isdigit():
        await message.answer("Тек сан жазың!")
        return
    data = await state.get_data()
    set_cfg(data["price_key"], message.text.strip())
    await state.clear()
    await message.answer("✅ Тариф баҳасы жаңаланды!", reply_markup=sa_menu_kb())


@router.callback_query(F.data == "sa_groups")
async def cb_sa_groups(call: CallbackQuery):
    if not is_super_admin(call.from_user.id, call.from_user.username):
        return
    conn = db_conn()
    rows = conn.execute("SELECT chat_id, title, is_blocked, is_vip FROM groups LIMIT 30").fetchall()
    conn.close()
    if not rows:
        await call.answer("Ҳәзирше топарлар жоқ.", show_alert=True)
        return
    kb = []
    for r in rows:
        st = "🚫" if r["is_blocked"] else ("🌟" if r["is_vip"] else "👥")
        kb.append([InlineKeyboardButton(text=f"{st} {r['title']}", callback_data=f"sa_gview:{r['chat_id']}")])
    kb.append([InlineKeyboardButton(text="⬅️ Артқа", callback_data="sa_menu")])
    await call.message.edit_text("👥 <b>Топарлар дизими:</b>", reply_markup=InlineKeyboardMarkup(inline_keyboard=kb))


@router.callback_query(F.data.startswith("sa_gview:"))
async def cb_sa_gview(call: CallbackQuery):
    chat_id = int(call.data.split(":")[1])
    g = get_group(chat_id)
    exp = datetime.fromtimestamp(g["expires_at"]).strftime("%d.%m.%Y %H:%M") if g["expires_at"] > 0 else "Жоқ"
    text = (
        f"👥 <b>{html.escape(g['title'])}</b>\n"
        f"ID: <code>{chat_id}</code>\n"
        f"Мүддет: <b>{exp}</b>\n"
        f"VIP: <b>{'Аўа' if g['is_vip'] else 'Яқ'}</b> | Блок: <b>{'Аўа' if g['is_blocked'] else 'Яқ'}</b>"
    )
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="✉️ Топарға хабар жазыў", callback_data=f"sa_msggrp:{chat_id}")],
            [InlineKeyboardButton(text="➕ Қолда күн қосыў", callback_data=f"sa_adddays:{chat_id}")],
            [InlineKeyboardButton(text="🌟 VIP қосыў/өшириў", callback_data=f"sa_togglevip:{chat_id}")],
            [InlineKeyboardButton(text="🚫 Блоклаў/Ашыў", callback_data=f"sa_toggleblk:{chat_id}")],
            [InlineKeyboardButton(text="⬅️ Артқа", callback_data="sa_groups")],
        ]
    )
    await call.message.edit_text(text, reply_markup=kb)


@router.callback_query(F.data.startswith("sa_togglevip:"))
async def cb_sa_togglevip(call: CallbackQuery):
    chat_id = int(call.data.split(":")[1])
    conn = db_conn()
    conn.execute("UPDATE groups SET is_vip = 1 - is_vip WHERE chat_id=?", (chat_id,))
    conn.commit()
    conn.close()
    await cb_sa_gview(call)


@router.callback_query(F.data.startswith("sa_toggleblk:"))
async def cb_sa_toggleblk(call: CallbackQuery):
    chat_id = int(call.data.split(":")[1])
    conn = db_conn()
    conn.execute("UPDATE groups SET is_blocked = 1 - is_blocked, tablo_active=0 WHERE chat_id=?", (chat_id,))
    conn.commit()
    conn.close()
    await cb_sa_gview(call)


@router.callback_query(F.data.startswith("sa_adddays:"))
async def cb_sa_adddays(call: CallbackQuery, state: FSMContext):
    chat_id = int(call.data.split(":")[1])
    await state.update_data(target_chat_id=chat_id)
    await state.set_state(AdminStates.waiting_grant_days)
    await call.message.edit_text("Неше күн қосасыз? (сан жазың, мысалы: 30):")


@router.message(AdminStates.waiting_grant_days)
async def msg_sa_grant_days(message: Message, state: FSMContext):
    if not message.text.strip().isdigit():
        await message.answer("Тек сан жазың!")
        return
    days = int(message.text.strip())
    data = await state.get_data()
    chat_id = data["target_chat_id"]
    await state.clear()

    g = get_group(chat_id)
    base = max(int(time.time()), g["expires_at"])
    new_exp = base + days * 86400
    conn = db_conn()
    conn.execute("UPDATE groups SET expires_at=?, warned_24h=0, expired_notified=0 WHERE chat_id=?", (new_exp, chat_id))
    conn.commit()
    conn.close()
    await message.answer(f"✅ Топарға +{days} күн қосылды!", reply_markup=sa_menu_kb())


@router.callback_query(F.data.startswith("sa_revoke:"))
async def cb_sa_revoke(call: CallbackQuery):
    if not is_super_admin(call.from_user.id, call.from_user.username):
        return
    _, chat_id, pay_id = call.data.split(":")
    conn = db_conn()
    conn.execute("UPDATE groups SET expires_at=0, tablo_active=0 WHERE chat_id=?", (int(chat_id),))
    conn.execute("UPDATE payments SET status='revoked' WHERE id=?", (int(pay_id),))
    conn.commit()
    conn.close()
    await call.answer("❌ Мүддет бийкар етилди!", show_alert=True)


@router.callback_query(F.data.startswith("sa_block:"))
async def cb_sa_block(call: CallbackQuery):
    if not is_super_admin(call.from_user.id, call.from_user.username):
        return
    _, chat_id, uid = call.data.split(":")
    conn = db_conn()
    conn.execute("UPDATE groups SET is_blocked=1, tablo_active=0, expires_at=0 WHERE chat_id=?", (int(chat_id),))
    conn.execute("UPDATE users SET is_blocked=1 WHERE user_id=?", (int(uid),))
    conn.commit()
    conn.close()
    await call.answer("🚫 Топар ҳәм пайдаланыўшы блокланды!", show_alert=True)


@router.callback_query(F.data.startswith("sa_msggrp:"))
async def cb_sa_msggrp(call: CallbackQuery, state: FSMContext):
    if not is_super_admin(call.from_user.id, call.from_user.username):
        return
    chat_id = int(call.data.split(":")[1])
    await state.update_data(target_chat_id=chat_id)
    await state.set_state(AdminStates.waiting_group_msg)
    await call.message.answer("✉️ Сол топарға боттың атынан жиберетуғын хабарыңызды жазың:")


@router.message(AdminStates.waiting_group_msg)
async def msg_sa_send_to_group(message: Message, state: FSMContext):
    data = await state.get_data()
    chat_id = data["target_chat_id"]
    await state.clear()
    try:
        await bot.send_message(chat_id, message.text)
        await message.answer("✅ Хабар топарға жиберилди!", reply_markup=sa_menu_kb())
    except Exception as e:
        await message.answer(f"❌ Жиберип болмады: {e}", reply_markup=sa_menu_kb())


@router.callback_query(F.data == "sa_stats")
async def cb_sa_stats(call: CallbackQuery):
    if not is_super_admin(call.from_user.id, call.from_user.username):
        return
    conn = db_conn()
    g_cnt = conn.execute("SELECT COUNT(*) c FROM groups").fetchone()["c"]
    u_cnt = conn.execute("SELECT COUNT(*) c FROM users").fetchone()["c"]
    rev = conn.execute("SELECT COALESCE(SUM(amount), 0) s FROM payments WHERE status='active'").fetchone()["s"]
    conn.close()
    text = (
        f"📊 <b>Бот статистикасы:</b>\n\n"
        f"• Топарлар: <b>{g_cnt}</b>\n"
        f"• Жеке пайдаланыўшылар: <b>{u_cnt}</b>\n"
        f"• Жәми түсим: <b>{rev:,} сум</b>"
    )
    await call.message.edit_text(
        text,
        reply_markup=InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="⬅️ Артқа", callback_data="sa_menu")]]
        ),
    )


@router.callback_query(F.data == "sa_broadcast")
async def cb_sa_broadcast(call: CallbackQuery):
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="👤 Барлық пайдаланыўшыларға", callback_data="sa_bc_u")],
            [InlineKeyboardButton(text="👥 Барлық топарларға", callback_data="sa_bc_g")],
            [InlineKeyboardButton(text="⬅️ Артқа", callback_data="sa_menu")],
        ]
    )
    await call.message.edit_text("📢 Қайда хабар тарқатамыз?", reply_markup=kb)


@router.callback_query(F.data == "sa_bc_u")
async def cb_bc_u(call: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_broadcast_users)
    await call.message.edit_text("Пайдаланыўшыларға жиберилетуғын хабарды жазың:")


@router.callback_query(F.data == "sa_bc_g")
async def cb_bc_g(call: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_broadcast_groups)
    await call.message.edit_text("Топарларға жиберилетуғын хабарды жазың:")


@router.message(AdminStates.waiting_broadcast_users)
async def msg_bc_u(message: Message, state: FSMContext):
    await state.clear()
    conn = db_conn()
    ids = [r["user_id"] for r in conn.execute("SELECT user_id FROM users").fetchall()]
    conn.close()
    ok = 0
    for uid in ids:
        try:
            await bot.send_message(uid, message.text)
            ok += 1
        except Exception:
            pass
    await message.answer(f"✅ {ok} пайдаланыўшыға жиберилди!", reply_markup=sa_menu_kb())


@router.message(AdminStates.waiting_broadcast_groups)
async def msg_bc_g(message: Message, state: FSMContext):
    await state.clear()
    conn = db_conn()
    ids = [r["chat_id"] for r in conn.execute("SELECT chat_id FROM groups WHERE is_blocked=0").fetchall()]
    conn.close()
    ok = 0
    for cid in ids:
        try:
            await bot.send_message(cid, message.text)
            ok += 1
        except Exception:
            pass
    await message.answer(f"✅ {ok} топарға жиберилди!", reply_markup=sa_menu_kb())


@router.callback_query(F.data == "sa_admins")
async def cb_sa_admins(call: CallbackQuery):
    conn = db_conn()
    rows = conn.execute("SELECT username FROM super_admins").fetchall()
    conn.close()
    lst = "\n".join([f"• @{r['username']}" for r in rows])
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="➕ Супер-админ қосыў", callback_data="sa_add_sa")],
            [InlineKeyboardButton(text="🗑 Супер-админ өшириў", callback_data="sa_del_sa")],
            [InlineKeyboardButton(text="⬅️ Артқа", callback_data="sa_menu")],
        ]
    )
    await call.message.edit_text(f"👑 <b>Супер-админлер:</b>\n\n{lst}", reply_markup=kb)


@router.callback_query(F.data == "sa_add_sa")
async def cb_add_sa(call: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_add_superadmin)
    await call.message.edit_text("Жаңа супер-админниң @username-ин жазың:")


@router.message(AdminStates.waiting_add_superadmin)
async def msg_add_sa(message: Message, state: FSMContext):
    uname = message.text.strip().lstrip("@").lower()
    conn = db_conn()
    conn.execute("INSERT OR IGNORE INTO super_admins (username) VALUES (?)", (uname,))
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer(f"✅ @{uname} супер-админ етип қосылды!", reply_markup=sa_menu_kb())


@router.callback_query(F.data == "sa_del_sa")
async def cb_del_sa(call: CallbackQuery, state: FSMContext):
    await state.set_state(AdminStates.waiting_del_superadmin)
    await call.message.edit_text("Өширилетуғын супер-админниң @username-ин жазың:")


@router.message(AdminStates.waiting_del_superadmin)
async def msg_del_sa(message: Message, state: FSMContext):
    uname = message.text.strip().lstrip("@").lower()
    if uname == PRIMARY_SUPER_ADMIN.lower():
        await message.answer("❌ Тийкарғы супер-админди өширип болмайды!")
        return
    conn = db_conn()
    conn.execute("DELETE FROM super_admins WHERE username=?", (uname,))
    conn.commit()
    conn.close()
    await state.clear()
    await message.answer(f"🗑 @{uname} өширилди.", reply_markup=sa_menu_kb())


@router.callback_query(F.data == "sa_extra")
async def cb_sa_extra(call: CallbackQuery):
    m = get_cfg("maintenance") == "1"
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text="💾 Базаны жүклеп алыў (Backup)", callback_data="sa_backup")],
            [InlineKeyboardButton(text=f"🛠 Техникалық үзилис: {'ҚОСЫЎЛЫ' if m else 'ӨШИРИЎЛИ'}", callback_data="sa_maint")],
            [InlineKeyboardButton(text="⬅️ Артқа", callback_data="sa_menu")],
        ]
    )
    await call.message.edit_text("⚙️ <b>Қосымша сазлаўлар:</b>", reply_markup=kb)


@router.callback_query(F.data == "sa_backup")
async def cb_sa_backup(call: CallbackQuery):
    await call.message.answer_document(FSInputFile(DB_PATH), caption="💾 Базаның резерв нусқасы (tablo.db)")


@router.callback_query(F.data == "sa_maint")
async def cb_sa_maint(call: CallbackQuery):
    cur = get_cfg("maintenance")
    set_cfg("maintenance", "0" if cur == "1" else "1")
    await cb_sa_extra(call)


# ==================== ТОПАР КОМАНДАЛАРЫ ====================
async def check_group_access(message: Message, require_admin: bool = True) -> bool:
    if message.chat.type not in (ChatType.GROUP, ChatType.SUPERGROUP):
        return False
    ensure_group(message.chat.id, message.chat.title)
    if get_cfg("maintenance") == "1" and not is_super_admin(message.from_user.id, message.from_user.username):
        await message.reply("🛠 Ботта техникалық жумыслар алып барылмақта. Бираздан кейин урынып көриң.")
        return False
    if not await is_bot_admin(message.chat.id):
        await message.reply("⚠️ Бот толық ислеўи ушын оны топарда <b>админ</b> етиўиңиз керек!")
        return False
    grp = get_group(message.chat.id)
    if grp["is_blocked"]:
        await message.reply("🚫 Бул топарда бот блокланған.")
        return False
    if require_admin and not await is_chat_admin(message.chat.id, message.from_user.id, message.from_user.username):
        return False
    return True


@router.message(Command("on"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_on(message: Message):
    if not await check_group_access(message, require_admin=True):
        return
    grp = get_group(message.chat.id)
    if not has_active_sub(grp, message.from_user.id, message.from_user.username):
        me = await bot.get_me()
        kb = InlineKeyboardMarkup(
            inline_keyboard=[[InlineKeyboardButton(text="💳 Төлем қылыў", url=f"https://t.me/{me.username}?start=pay")]]
        )
        await message.reply("⚠️ Бул топарда боттың мүддети таўсылған ямаса активлестирилмеген.", reply_markup=kb)
        return

    conn = db_conn()
    conn.execute(
        "UPDATE groups SET tablo_active=1, host_id=?, host_name=? WHERE chat_id=?",
        (message.from_user.id, message.from_user.full_name, message.chat.id),
    )
    conn.commit()
    conn.close()
    await message.reply(
        f"Ассалаўма әлейкум! Мен <b>Муса Бекимбетов</b> жаратқан <b>Супер есаплаўшы ботпан</b>.\n\n✅ <b>Табло қосылды!</b>\nБаслаўшы: {mention(message.from_user.id, message.from_user.full_name)}"
    )


@router.message(Command("off"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_off(message: Message):
    if not await check_group_access(message, require_admin=True):
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Аўа", callback_data=f"off_yes:{message.from_user.id}"),
                InlineKeyboardButton(text="❌ Яқ", callback_data=f"off_no:{message.from_user.id}"),
            ]
        ]
    )
    await message.reply("⚠️ <b>Таблоны шыннан да өширесиз бе?</b>", reply_markup=kb)


@router.callback_query(F.data.startswith("off_no:"))
async def cb_off_no(call: CallbackQuery):
    uid = int(call.data.split(":")[1])
    if call.from_user.id != uid and not await is_chat_admin(call.message.chat.id, call.from_user.id, call.from_user.username):
        await call.answer("Тек админ баса алады!", show_alert=True)
        return
    await call.message.edit_text("❌ Таблоны өшириў бийкар етилди.")


@router.callback_query(F.data.startswith("off_yes:"))
async def cb_off_yes(call: CallbackQuery):
    uid = int(call.data.split(":")[1])
    if call.from_user.id != uid and not await is_chat_admin(call.message.chat.id, call.from_user.id, call.from_user.username):
        await call.answer("Тек админ баса алады!", show_alert=True)
        return

    chat_id = call.message.chat.id
    grp = get_group(chat_id)
    text, winners = format_leaderboard(chat_id, "🏁 <b>Ойын жуўмақланды! Нәтийжелер:</b>")

    conn = db_conn()
    scores = [
        dict(r)
        for r in conn.execute(
            "SELECT user_id, username, full_name, score FROM group_members WHERE chat_id=? AND score != 0", (chat_id,)
        ).fetchall()
    ]
    conn.execute(
        "INSERT OR REPLACE INTO tablo_backups (chat_id, host_id, host_name, scores_json, saved_at) VALUES (?, ?, ?, ?, ?)",
        (chat_id, grp["host_id"], grp["host_name"], json.dumps(scores, ensure_ascii=False), int(time.time())),
    )
    conn.execute("UPDATE groups SET tablo_active=0 WHERE chat_id=?", (chat_id,))
    if grp["auto_clear_on_off"]:
        conn.execute("UPDATE group_members SET score=0 WHERE chat_id=?", (chat_id,))
        conn.execute("DELETE FROM scored_messages WHERE chat_id=?", (chat_id,))
    conn.commit()
    conn.close()

    await call.message.edit_text(text)

    if winners:
        w_mentions = ", ".join([mention(w["user_id"], w["full_name"]) for w in winners])
        w_msg = (
            f"{w_mentions} сизди турнир жеңимпазы болғаныңыз бенен қутлықлайман!\n"
            "Узақ өмир, денсаўлық тилеймен. Буннан да үлкен табысларға ерисиўиңизге тилеклес болып,\n"
            "<b>Ҳүрмет пенен Супер есаплаўшы бот</b>\n\n"
            "➖ ➖ ➖ ➖ ➖ ➖ ➖\n"
            "🥇🥇🥇🥇🥇🥇🥇🥇🥇🥇"
        )
        await bot.send_message(chat_id, w_msg)

    if grp["host_id"]:
        h_msg = (
            "🥁🥁🥁🥁🥁🥁🥁🥁🥁🥁\n"
            "➖ ➖ ➖ ➖ ➖ ➖ ➖\n\n"
            f"{mention(grp['host_id'], grp['host_name'])} әжайып турнир шөлкемлестиргениңиз ушын рахмет! "
            "Мийнет етиўден шаршамаң! Жақсы кейпият сизди ҳеш қашан тәрк етпесин!\n"
            "<b>Ҳүрмет пенен Супер есаплаўшы бот.</b>\n\n"
            "➖ ➖ ➖ ➖ ➖ ➖ ➖\n"
            "🎉🎉🎉🎉🎉🎉🎉🎉🎉🎉"
        )
        await bot.send_message(chat_id, h_msg)


@router.message(Command("restore"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_restore(message: Message):
    if not await check_group_access(message, require_admin=True):
        return
    conn = db_conn()
    b = conn.execute("SELECT * FROM tablo_backups WHERE chat_id=?", (message.chat.id,)).fetchone()
    if not b:
        conn.close()
        await message.reply("❌ Қайта тиклеў ушын сақланған табло табылмады.")
        return
    if int(time.time()) - b["saved_at"] > 86400:
        conn.close()
        await message.reply("⏳ Қайта тиклеў мүддети (24 саат) өтип кеткен.")
        return

    scores = json.loads(b["scores_json"])
    for s in scores:
        conn.execute(
            """
            INSERT INTO group_members (chat_id, user_id, username, full_name, score)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, user_id) DO UPDATE SET score=excluded.score
            """,
            (message.chat.id, s["user_id"], s["username"], s["full_name"], s["score"]),
        )
    conn.execute(
        "UPDATE groups SET tablo_active=1, host_id=?, host_name=? WHERE chat_id=?",
        (b["host_id"] or message.from_user.id, b["host_name"] or message.from_user.full_name, message.chat.id),
    )
    conn.commit()
    conn.close()
    await message.reply("♻️ <b>Табло табыслы қайта тикленди!</b> Ойынды даўам ете бересиз.")


@router.message(Command("clear"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_clear(message: Message):
    if not await check_group_access(message, require_admin=True):
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="✅ Аўа", callback_data=f"clr_yes:{message.from_user.id}"),
                InlineKeyboardButton(text="❌ Яқ", callback_data=f"clr_no:{message.from_user.id}"),
            ]
        ]
    )
    await message.reply("⚠️ <b>Барлық балларды шыннан да тазалайсыз ба?</b>", reply_markup=kb)


@router.callback_query(F.data.startswith("clr_no:"))
async def cb_clr_no(call: CallbackQuery):
    await call.message.edit_text("❌ Тазалаў бийкар етилди.")


@router.callback_query(F.data.startswith("clr_yes:"))
async def cb_clr_yes(call: CallbackQuery):
    if not await is_chat_admin(call.message.chat.id, call.from_user.id, call.from_user.username):
        await call.answer("Тек админ баса алады!", show_alert=True)
        return
    conn = db_conn()
    conn.execute("UPDATE group_members SET score=0 WHERE chat_id=?", (call.message.chat.id,))
    conn.execute("DELETE FROM scored_messages WHERE chat_id=?", (call.message.chat.id,))
    conn.commit()
    conn.close()
    await call.message.edit_text("🧹 Барлық баллар нөлленди.")


@router.message(Command("top"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_top(message: Message):
    if not await check_group_access(message, require_admin=False):
        return
    text, _ = format_leaderboard(message.chat.id)
    await message.reply(text)


@router.message(Command("recount"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_recount(message: Message):
    if not await check_group_access(message, require_admin=True):
        return
    target = message.reply_to_message.from_user if message.reply_to_message else message.from_user
    if not await is_chat_admin(message.chat.id, target.id, target.username):
        await message.reply("⚠️ Баслаўшылықты тек топар админине өткериўге болады.")
        return
    conn = db_conn()
    conn.execute("UPDATE groups SET host_id=?, host_name=? WHERE chat_id=?", (target.id, target.full_name, message.chat.id))
    conn.commit()
    conn.close()
    await message.reply(f"🔄 Баслаўшылық {mention(target.id, target.full_name)} ға өткерилди!")


@router.message(Command("status"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_status(message: Message):
    if not await check_group_access(message, require_admin=False):
        return
    g = get_group(message.chat.id)
    if g["is_vip"]:
        await message.reply("🌟 Бул топарда <b>VIP (шексиз)</b> статус бар.")
    elif g["expires_at"] > int(time.time()):
        exp = datetime.fromtimestamp(g["expires_at"]).strftime("%d.%m.%Y %H:%M")
        await message.reply(f"✅ Топардың абонентлик мүддети: <b>{exp}</b> шекем.")
    else:
        await message.reply("❌ Топардың абонентлик мүддети таўсылған.")


@router.message(Command("log"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_log(message: Message):
    if not await check_group_access(message, require_admin=True):
        return
    conn = db_conn()
    rows = conn.execute(
        "SELECT * FROM score_logs WHERE chat_id=? ORDER BY id DESC LIMIT 30", (message.chat.id,)
    ).fetchall()
    conn.close()
    if not rows:
        await message.reply("📜 Ҳәзирше ҳәрекетлер тарийхы бос.")
        return

    lines = ["📜 <b>Соңғы ҳәрекетлер тарийхы (30):</b>\n"]
    for idx, r in enumerate(rows, start=1):
        t = datetime.fromtimestamp(r["created_at"]).strftime("%H:%M")
        sign = f"+{r['delta']}" if r["delta"] > 0 else str(r["delta"])
        snippet = html.escape(r["msg_text"] or "—")
        lines.append(
            f"{idx}. <code>{t}</code> | <b>{html.escape(r['admin_name'])}</b> → "
            f"<b>{html.escape(r['target_name'])}</b> (<code>{sign}</code>) | 💬 <i>«{snippet}»</i>"
        )
    await message.reply("\n".join(lines))


# ==================== /settings (ТОПАР САЗЛАЎЛАРЫ) ====================
def settings_kb(g) -> InlineKeyboardMarkup:
    all_adm = g["allow_all_admins"] == 1
    auto_clr = g["auto_clear_on_off"] == 1
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=f"🎯 1 ✅ балы: {g['points_per_check']} (Өзгертиў)", callback_data="set_pts")],
            [InlineKeyboardButton(text=f"{'✅ ' if not all_adm else ''}Тек баслаўшы", callback_data="set_mode:0")],
            [InlineKeyboardButton(text=f"{'✅ ' if all_adm else ''}Ҳәмме админлер", callback_data="set_mode:1")],
            [InlineKeyboardButton(text=f"🧹 /off та нөллеў: {'✅ Аўа' if auto_clr else '❌ Яқ'}", callback_data="set_autoclr")],
        ]
    )


@router.message(Command("settings"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_settings(message: Message):
    if not await check_group_access(message, require_admin=True):
        return
    g = get_group(message.chat.id)
    await message.reply("⚙️ <b>Топар сазлаўлары</b>\nБалды ким бере алады?", reply_markup=settings_kb(g))


@router.callback_query(F.data.startswith("set_mode:"))
async def cb_set_mode(call: CallbackQuery):
    if not await is_chat_admin(call.message.chat.id, call.from_user.id, call.from_user.username):
        await call.answer("Тек админ өзгерте алады!", show_alert=True)
        return
    mode = int(call.data.split(":")[1])
    conn = db_conn()
    conn.execute("UPDATE groups SET allow_all_admins=? WHERE chat_id=?", (mode, call.message.chat.id))
    conn.commit()
    conn.close()
    await call.message.edit_reply_markup(reply_markup=settings_kb(get_group(call.message.chat.id)))


@router.callback_query(F.data == "set_autoclr")
async def cb_set_autoclr(call: CallbackQuery):
    if not await is_chat_admin(call.message.chat.id, call.from_user.id, call.from_user.username):
        await call.answer("Тек админ өзгерте алады!", show_alert=True)
        return
    conn = db_conn()
    conn.execute("UPDATE groups SET auto_clear_on_off = 1 - auto_clear_on_off WHERE chat_id=?", (call.message.chat.id,))
    conn.commit()
    conn.close()
    await call.message.edit_reply_markup(reply_markup=settings_kb(get_group(call.message.chat.id)))


@router.callback_query(F.data == "set_pts")
async def cb_set_pts(call: CallbackQuery):
    if not await is_chat_admin(call.message.chat.id, call.from_user.id, call.from_user.username):
        await call.answer("Тек админ өзгерте алады!", show_alert=True)
        return
    kb = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="5", callback_data="set_pval:5"),
                InlineKeyboardButton(text="10", callback_data="set_pval:10"),
                InlineKeyboardButton(text="50", callback_data="set_pval:50"),
                InlineKeyboardButton(text="100", callback_data="set_pval:100"),
            ],
            [
                InlineKeyboardButton(text="500", callback_data="set_pval:500"),
                InlineKeyboardButton(text="1000", callback_data="set_pval:1000"),
                InlineKeyboardButton(text="5000", callback_data="set_pval:5000"),
                InlineKeyboardButton(text="10000", callback_data="set_pval:10000"),
            ],
        ]
    )
    await call.message.edit_text("🎯 1 дана ✅ ушын бал муғдарын таңлаң:", reply_markup=kb)


@router.callback_query(F.data.startswith("set_pval:"))
async def cb_set_pval(call: CallbackQuery):
    if not await is_chat_admin(call.message.chat.id, call.from_user.id, call.from_user.username):
        await call.answer("Тек админ өзгерте алады!", show_alert=True)
        return
    val = int(call.data.split(":")[1])
    conn = db_conn()
    conn.execute("UPDATE groups SET points_per_check=? WHERE chat_id=?", (val, call.message.chat.id))
    conn.commit()
    conn.close()
    await call.message.edit_text("⚙️ <b>Топар сазлаўлары</b>\nБалды ким бере алады?", reply_markup=settings_kb(get_group(call.message.chat.id)))


# ==================== /addlist (БИРДЕН КӨП АДАМҒА БАЛ) ====================
@router.message(Command("addlist"), F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def cmd_addlist(message: Message):
    if not await check_group_access(message, require_admin=True):
        return
    g = get_group(message.chat.id)
    if not g["tablo_active"]:
        await message.reply("⚠️ Табло қосылмаған. Алдын /on басың.")
        return
    if not g["allow_all_admins"] and g["host_id"] != message.from_user.id:
        return

    lines = (message.text or "").splitlines()[1:]
    if not lines:
        await message.reply("Мысал:\n<code>/addlist\n@user1 +100\n@user2 +80</code>")
        return

    added = []
    conn = db_conn()
    for line in lines:
        m = re.match(r"^\s*@([A-Za-z0-9_]+)\s+([+-]\d+)\s*$", line)
        if not m:
            continue
        uname, delta = m.group(1).lower(), int(m.group(2))
        row = conn.execute(
            "SELECT user_id, full_name FROM group_members WHERE chat_id=? AND username=?", (message.chat.id, uname)
        ).fetchone()
        if row:
            new_sc = add_score_db(
                message.chat.id,
                message.from_user.id,
                message.from_user.full_name,
                row["user_id"],
                row["full_name"],
                uname,
                delta,
                msg_text="/addlist",
            )
            added.append(f"• {mention(row['user_id'], row['full_name'])}: <b>{delta:+d}</b> (жәми: {new_sc})")
    conn.close()

    if added:
        await message.reply("✅ <b>Дизим бойынша баллар қосылды:</b>\n" + "\n".join(added))
    else:
        await message.reply("❌ Дизимнен сәйкес қатнасыўшы табылмады.")


# ==================== БАЛ БЕРИЎ (✅, +100, @username +100) ====================
@router.message(F.chat.type.in_({ChatType.GROUP, ChatType.SUPERGROUP}))
async def handle_group_messages(message: Message):
    if not message.from_user or message.from_user.is_bot:
        return

    chat_id = message.chat.id
    ensure_group(chat_id, message.chat.title)
    save_member(chat_id, message.from_user.id, message.from_user.username, message.from_user.full_name)

    text = (message.text or "").strip()
    if not text:
        return

    g = get_group(chat_id)
    if not g or not g["tablo_active"] or g["is_blocked"]:
        return
    if not await is_bot_admin(chat_id):
        return
    if not has_active_sub(g, message.from_user.id, message.from_user.username):
        return

    if not await is_chat_admin(chat_id, message.from_user.id, message.from_user.username):
        return
    if not g["allow_all_admins"] and g["host_id"] != message.from_user.id:
        return

    # 1-усыл: Reply арқалы ✅ ямаса +100 / -50
    if message.reply_to_message and message.reply_to_message.from_user and not message.reply_to_message.from_user.is_bot:
        delta = 0
        if "✅" in text and text.replace("✅", "").replace(" ", "") == "":
            delta = text.count("✅") * g["points_per_check"]
        else:
            m = re.match(r"^([+-]\d+)$", text)
            if m:
                delta = int(m.group(1))

        if delta != 0:
            target = message.reply_to_message.from_user
            rep_id = message.reply_to_message.message_id
            rep_text = (
                message.reply_to_message.text
                or message.reply_to_message.caption
                or ("[Сүрет]" if message.reply_to_message.photo else "[Медиа]")
            )

            conn = db_conn()
            already = conn.execute(
                "SELECT 1 FROM scored_messages WHERE chat_id=? AND message_id=?", (chat_id, rep_id)
            ).fetchone()
            conn.close()

            if already:
                key = f"{chat_id}:{rep_id}:{message.from_user.id}"
                PENDING_DUPES[key] = {
                    "chat_id": chat_id,
                    "admin_id": message.from_user.id,
                    "admin_name": message.from_user.full_name,
                    "target_id": target.id,
                    "target_name": target.full_name,
                    "target_username": target.username,
                    "delta": delta,
                    "msg_id": rep_id,
                    "msg_text": rep_text,
                }
                kb = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [
                            InlineKeyboardButton(text="Аўа ✔️", callback_data=f"dup_yes:{key}"),
                            InlineKeyboardButton(text="Яқ ❌", callback_data=f"dup_no:{key}"),
                        ]
                    ]
                )
                await message.reply(
                    "⚠️ <b>Бул адамның усы жазған сөзине алдын бал берилди. Қайтадан бал бересиз бе?</b>",
                    reply_markup=kb,
                )
                return

            new_sc = add_score_db(
                chat_id,
                message.from_user.id,
                message.from_user.full_name,
                target.id,
                target.full_name,
                target.username,
                delta,
                msg_id=rep_id,
                msg_text=rep_text,
            )
            action = "қосылды" if delta > 0 else "шегерилди"
            await message.reply(
                f"{mention(target.id, target.full_name)} ға <b>{abs(delta)}</b> бал {action} (Жәми: <b>{new_sc}</b>)"
            )
            return

    # 2-усыл: Reply етпестен @username +100
    m_at = re.match(r"^@([A-Za-z0-9_]+)\s+([+-]\d+)$", text)
    if m_at:
        uname, delta = m_at.group(1).lower(), int(m_at.group(2))
        conn = db_conn()
        row = conn.execute(
            "SELECT user_id, full_name FROM group_members WHERE chat_id=? AND username=?", (chat_id, uname)
        ).fetchone()
        conn.close()
        if not row:
            await message.reply(f"❌ @{uname} топар базасында табылмады (ол еле топарда хабар жазбаған).")
            return
        new_sc = add_score_db(
            chat_id,
            message.from_user.id,
            message.from_user.full_name,
            row["user_id"],
            row["full_name"],
            uname,
            delta,
            msg_text=f"@{uname} {delta:+d}",
        )
        action = "қосылды" if delta > 0 else "шегерилди"
        await message.reply(
            f"{mention(row['user_id'], row['full_name'])} ға <b>{abs(delta)}</b> бал {action} (Жәми: <b>{new_sc}</b>)"
        )
        return

    # text_mention (@username-и жоқ адамлар ушын)
    if message.entities:
        for ent in message.entities:
            if ent.type == "text_mention" and ent.user:
                rest = text[ent.offset + ent.length :].strip()
                m_num = re.match(r"^([+-]\d+)$", rest)
                if m_num:
                    delta = int(m_num.group(1))
                    t = ent.user
                    new_sc = add_score_db(
                        chat_id,
                        message.from_user.id,
                        message.from_user.full_name,
                        t.id,
                        t.full_name,
                        t.username,
                        delta,
                        msg_text=f"{t.full_name} {delta:+d}",
                    )
                    action = "қосылды" if delta > 0 else "шегерилди"
                    await message.reply(
                        f"{mention(t.id, t.full_name)} ға <b>{abs(delta)}</b> бал {action} (Жәми: <b>{new_sc}</b>)"
                    )
                    return


@router.callback_query(F.data.startswith("dup_yes:"))
async def cb_dup_yes(call: CallbackQuery):
    key = call.data.split("dup_yes:")[1]
    d = PENDING_DUPES.pop(key, None)
    if not d:
        await call.answer("Мүддети өтип кеткен.", show_alert=True)
        return
    if call.from_user.id != d["admin_id"]:
        await call.answer("Тек бал бермекши болған админ баса алады!", show_alert=True)
        return
    new_sc = add_score_db(
        d["chat_id"],
        d["admin_id"],
        d["admin_name"],
        d["target_id"],
        d["target_name"],
        d["target_username"],
        d["delta"],
        msg_id=d["msg_id"],
        msg_text=d["msg_text"],
    )
    action = "қосылды" if d["delta"] > 0 else "шегерилди"
    await call.message.edit_text(
        f"✅ {mention(d['target_id'], d['target_name'])} ға <b>{abs(d['delta'])}</b> бал {action} (Жәми: <b>{new_sc}</b>)"
    )


@router.callback_query(F.data.startswith("dup_no:"))
async def cb_dup_no(call: CallbackQuery):
    key = call.data.split("dup_no:")[1]
    d = PENDING_DUPES.get(key)
    if d and call.from_user.id != d["admin_id"]:
        await call.answer("Тек бал бермекши болған админ баса алады!", show_alert=True)
        return
    PENDING_DUPES.pop(key, None)
    await call.message.delete()


# ==================== ФОНЛЫҚ ТЕКСЕРИЎ (24 СААТ АЛДЫН ҲӘМ МҮДДЕТ ПИТКЕНДЕ) ====================
async def subscription_watcher():
    me = await bot.get_me()
    pay_kb = InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text="💳 Мүддетти создырыў", url=f"https://t.me/{me.username}?start=pay")]]
    )
    while True:
        try:
            now = int(time.time())
            conn = db_conn()
            groups = conn.execute("SELECT * FROM groups WHERE is_vip=0 AND expires_at > 0 AND is_blocked=0").fetchall()
            for g in groups:
                rem = g["expires_at"] - now
                if 0 < rem <= 86400 and g["warned_24h"] == 0:
                    warn_text = (
                        "⚠️ <b>Дыққат ескертиў!</b>\n"
                        "Сизде 24 сааттан кейин таблоның жумыс ислеў мүддети таўсылады. "
                        "Егер қәлесеңиз, алдыннан төлем қылып создырып қойыў имканиятына ийесиз."
                    )
                    for target_id in set(filter(None, [g["chat_id"], g["payer_id"]])):
                        try:
                            await bot.send_message(target_id, warn_text, reply_markup=pay_kb)
                        except Exception:
                            pass
                    conn.execute("UPDATE groups SET warned_24h=1 WHERE chat_id=?", (g["chat_id"],))
                    conn.commit()

                if rem <= 0 and g["expired_notified"] == 0:
                    exp_text = (
                        f"⛔️ <b>Абонентлик мүддет таўсылды!</b>\n"
                        f"«{html.escape(g['title'])}» топарында табло автомат түрде тоқтатылды. "
                        "Жумысты даўам етиў ушын мүддетти жаңалаң."
                    )
                    for target_id in set(filter(None, [g["chat_id"], g["payer_id"]])):
                        try:
                            await bot.send_message(target_id, exp_text, reply_markup=pay_kb)
                        except Exception:
                            pass
                    conn.execute(
                        "UPDATE groups SET tablo_active=0, expired_notified=1 WHERE chat_id=?", (g["chat_id"],)
                    )
                    conn.commit()
            conn.close()
        except Exception as e:
            logger.error(f"Watcher error: {e}")
        await asyncio.sleep(300)


async def main():
    init_db()
    asyncio.create_task(subscription_watcher())
    await bot.delete_webhook(drop_pending_updates=True)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
