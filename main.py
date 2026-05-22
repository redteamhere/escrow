from __future__ import annotations

import asyncio
import json
import logging
import random
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from html import escape
from typing import Annotated

import uvicorn
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message, ReplyKeyboardMarkup, KeyboardButton
from aiogram.utils.keyboard import InlineKeyboardBuilder
from fastapi import FastAPI, Header, HTTPException, Request
from web3 import Web3

from config import Settings, get_settings
from database import Database
from payments import PaymentService
from security import SecretBox, hash_pin, verify_pin


LOGGER = logging.getLogger(__name__)

router = Router()
dispatcher = Dispatcher()
dispatcher.include_router(router)

EMOJI_POOL = ["🐶", "🍉", "🚀", "🎯", "🌟", "🍀", "🔥", "🧠", "🎧", "🍓"]

MENU_IMAGES = {
    "home": "https://via.placeholder.com/800x400?text=Main+Menu",
    "profile": "https://via.placeholder.com/800x400?text=Profile",
    "search": "https://via.placeholder.com/800x400?text=Search",
    "deals": "https://via.placeholder.com/800x400?text=Deals",
    "help": "https://via.placeholder.com/800x400?text=Help",
}


@dataclass
class Runtime:
    settings: Settings | None = None
    db: Database | None = None
    bot: Bot | None = None
    payments: PaymentService | None = None
    polling_task: asyncio.Task | None = None


runtime = Runtime()


class OnboardingStates(StatesGroup):
    waiting_for_captcha = State()
    waiting_for_pin = State()


class SearchStates(StatesGroup):
    waiting_for_query = State()


class TradeCreationStates(StatesGroup):
    # Trade creation is a linear buyer flow: description -> amount -> deadline.
    waiting_for_description = State()
    waiting_for_amount = State()
    waiting_for_deadline = State()


class TradePinStates(StatesGroup):
    # PIN is required for the two irreversible buyer actions.
    waiting_for_pin = State()


class SettingsStates(StatesGroup):
    waiting_for_new_pin = State()
    waiting_for_payout_address = State()


def settings() -> Settings:
    if runtime.settings is None:
        raise RuntimeError("Runtime settings are not initialized")
    return runtime.settings


def db() -> Database:
    if runtime.db is None:
        raise RuntimeError("Database is not initialized")
    return runtime.db


def payments() -> PaymentService:
    if runtime.payments is None:
        raise RuntimeError("Payment service is not initialized")
    return runtime.payments


def money(value: Decimal | float | int) -> str:
    amount = Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"${amount}"


def display_username(username: str | None) -> str:
    if username:
        return f"@{escape(username)}"
    return "Not set"


def parse_amount(raw_value: str) -> Decimal:
    normalized = raw_value.strip().replace(",", ".")
    amount = Decimal(normalized)
    if amount <= 0:
        raise InvalidOperation
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def validate_evm_address(address: str) -> str:
    cleaned = address.strip()
    if not Web3.is_address(cleaned):
        raise ValueError("Invalid EVM address")
    return Web3.to_checksum_address(cleaned)


def main_menu_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔍 Поиск", callback_data="menu:search")
    builder.button(text="📁 Сделки", callback_data="menu:deals")
    builder.button(text="👤 Профиль", callback_data="menu:profile")
    builder.button(text="🆘 Помощь", callback_data="menu:help")
    builder.adjust(2, 2)
    return builder.as_markup()


def main_menu_reply_keyboard() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text="🔍 Поиск"), KeyboardButton(text="📁 Сделки")],
            [KeyboardButton(text="👤 Профиль"), KeyboardButton(text="🆘 Помощь")],
        ],
        resize_keyboard=True,
        one_time_keyboard=False,
    )


def search_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔎 Поиск пользователя", callback_data="search:prompt")
    builder.button(text="🏠 Главное меню", callback_data="menu:home")
    builder.adjust(1, 1)
    return builder.as_markup()


def profile_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="👤 Мой профиль", callback_data="profile:view")
    builder.button(text="🏛️ Форумы", url=str(settings().forum_url))
    builder.button(text="⚙️ Настройки", callback_data="profile:settings")
    builder.button(text="💳 Депозит", callback_data="profile:deposit")
    builder.button(text="🏠 Главное меню", callback_data="menu:home")
    builder.adjust(1, 1, 1, 1, 1)
    return builder.as_markup()


def settings_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔐 Сменить PIN", callback_data="settings:change_pin")
    builder.button(text="💳 Указать адрес выплат", callback_data="settings:set_payout")
    builder.button(text="◀️ Назад", callback_data="profile:view")
    builder.adjust(1, 1, 1)
    return builder.as_markup()


def help_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📘 Инструкция", url=str(settings().instructions_url))
    builder.button(text="💬 Наш чат", url=str(settings().our_chat_url))
    builder.button(text="⚖️ Арбитраж", callback_data="help:arbitration")
    builder.button(text="🆘 Помощь", callback_data="help:contact")
    builder.button(text="🏠 Главное меню", callback_data="menu:home")
    builder.adjust(1, 1, 1, 1, 1)
    return builder.as_markup()


def deposit_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🔄 Обновить", callback_data="profile:deposit")
    builder.button(text="◀️ Назад", callback_data="profile:view")
    builder.adjust(1, 1)
    return builder.as_markup()


def build_deals_keyboard(trades: list[dict], user_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for trade in trades:
        role = "Buy" if int(trade["buyer_id"]) == user_id else "Sell"
        builder.button(
            text=f"#{trade['id']} {role} {trade['status']} {money(trade['amount'])}",
            callback_data=f"trade:open:{trade['id']}",
        )

    builder.button(text="🔄 Refresh", callback_data="menu:deals")
    builder.button(text="🏠 Главное меню", callback_data="menu:home")
    if trades:
        builder.adjust(*([1] * len(trades)), 2)
    else:
        builder.adjust(2)
    return builder.as_markup()


def trade_keyboard(trade: dict, viewer_telegram_id: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    trade_id = int(trade["id"])
    is_buyer = viewer_telegram_id == int(trade["buyer_telegram_id"])
    is_seller = viewer_telegram_id == int(trade["seller_telegram_id"])
    status = str(trade["status"])

    if status == "CREATED":
        if is_seller and not bool(trade["seller_accepted"]):
            builder.button(text="✅ Accept", callback_data=f"trade:accept:{trade_id}")
        if is_buyer and bool(trade["seller_accepted"]) and not bool(trade["buyer_confirmed"]):
            builder.button(text="🔐 Confirm With PIN", callback_data=f"trade:confirm:{trade_id}")
        if is_buyer and bool(trade["buyer_confirmed"]):
            builder.button(text="💸 Waiting For Deposit", callback_data=f"trade:open:{trade_id}")
        if is_buyer or is_seller:
            builder.button(text="⛔ Cancel / Dispute", callback_data=f"trade:dispute:{trade_id}")

    if status == "FUNDED":
        if is_buyer:
            builder.button(text="✅ Complete", callback_data=f"trade:complete:{trade_id}")
        if is_buyer or is_seller:
            builder.button(text="⚖️ Dispute", callback_data=f"trade:dispute:{trade_id}")

    builder.button(text="🔄 Refresh", callback_data=f"trade:open:{trade_id}")
    builder.button(text="📁 Deals", callback_data="menu:deals")
    builder.button(text="🏠 Главное меню", callback_data="menu:home")
    builder.adjust(2, 2, 1)
    return builder.as_markup()


def captcha_keyboard(options: list[str]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for index, emoji in enumerate(options):
        builder.button(text=emoji, callback_data=f"captcha:{index}")
    builder.adjust(2, 2)
    return builder.as_markup()


def format_profile(user: dict) -> str:
    payout_address = str(user.get("payout_address") or "Not set")
    return (
        "👤 <b>Profile</b>\n\n"
        f"Username: {display_username(user['username'])}\n"
        f"Telegram ID: <code>{user['telegram_id']}</code>\n"
        f"Status: {escape(str(user['status']))}\n"
        f"Rating: {Decimal(str(user['rating'])):.1f} / 5.0\n"
        f"Deposit balance: {money(user['deposit_balance'])}\n"
        f"Purchases: {int(user['purchases_count'])} / {money(user['purchases_total'])}\n"
        f"Sales: {int(user['sales_count'])} / {money(user['sales_total'])}\n"
        f"Payout address: <code>{escape(payout_address)}</code>"
    )


def format_search_result(user: dict) -> str:
    return (
        "🔎 <b>User Found</b>\n\n"
        f"Username: {display_username(user['username'])}\n"
        f"Telegram ID: <code>{user['telegram_id']}</code>\n"
        f"Status: {escape(str(user['status']))}\n"
        f"Rating: {Decimal(str(user['rating'])):.1f} / 5.0\n"
        f"Purchases: {int(user['purchases_count'])} / {money(user['purchases_total'])}\n"
        f"Sales: {int(user['sales_count'])} / {money(user['sales_total'])}\n"
        f"Payout address set: {'Yes' if user.get('payout_address') else 'No'}"
    )


def format_deals_dashboard(user: dict, stats: dict, trades: list[dict]) -> str:
    recent_deals = "\n".join(
        [f"• #{trade['id']} {trade['status']} {money(trade['amount'])}" for trade in trades[:5]]
    )
    recent_deals = recent_deals or "• No deals yet"

    return (
        "📁 <b>Deals Dashboard</b>\n\n"
        f"Total deal amount: {money(stats['total_amount'])}\n"
        f"Number of deals: {int(stats['deal_count'])}\n"
        f"Number of sales: {int(stats['sales_count'])}\n"
        f"Purchases: {int(stats['purchases_count'])}\n"
        f"Sales: {int(stats['sales_count'])}\n"
        f"Pending payments: {int(stats['pending_payments'])}\n\n"
        f"Recent deals for {display_username(user['username'])}:\n{recent_deals}"
    )


def format_trade(trade: dict) -> str:
    seller_acceptance = "Yes" if bool(trade["seller_accepted"]) else "Pending"
    buyer_confirmation = "Yes" if bool(trade["buyer_confirmed"]) else "Pending"

    lines = [
        f"🤝 <b>Escrow Deal #{trade['id']}</b>",
        "",
        f"Buyer: {display_username(trade['buyer_username'])} (<code>{trade['buyer_telegram_id']}</code>)",
        f"Seller: {display_username(trade['seller_username'])} (<code>{trade['seller_telegram_id']}</code>)",
        f"Description: {escape(str(trade['description']))}",
        f"Amount: {money(trade['amount'])} {escape(str(trade['asset_symbol']))}",
        f"Network: {escape(str(trade['network']))}",
        f"Deadline: {escape(str(trade['deadline']))}",
        f"Status: {escape(str(trade['status']))}",
        f"Seller accepted: {seller_acceptance}",
        f"Buyer confirmed: {buyer_confirmation}",
    ]

    if trade.get("deposit_address"):
        lines.append(f"Deposit address: <code>{trade['deposit_address']}</code>")
    if trade.get("deposit_tx_hash"):
        lines.append(f"Deposit tx: <code>{trade['deposit_tx_hash']}</code>")
    if trade.get("payout_address"):
        lines.append(f"Seller payout address: <code>{trade['payout_address']}</code>")
    if trade.get("payout_tx_hash"):
        lines.append(f"Payout tx: <code>{trade['payout_tx_hash']}</code>")

    if str(trade["status"]) == "FUNDED":
        lines.append("Funds are locked in escrow and ready for buyer release.")
    elif str(trade["status"]) == "RELEASING":
        lines.append("A payout transaction is being broadcast on-chain.")
    elif str(trade["status"]) == "COMPLETED":
        lines.append("Funds were released to the seller payout address.")
    elif str(trade["status"]) == "DISPUTED":
        lines.append("Trade is frozen pending admin arbitration.")

    return "\n".join(lines)


async def present(
    target: Message | CallbackQuery,
    text: str,
    reply_markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | None = None,
    *,
    answer_callback: bool = True,
) -> None:
    if isinstance(target, CallbackQuery):
        if isinstance(reply_markup, ReplyKeyboardMarkup):
            await target.message.answer(
                text,
                reply_markup=reply_markup,
                disable_web_page_preview=True,
            )
        else:
            try:
                await target.message.edit_text(
                    text,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
            except TelegramBadRequest:
                await target.message.answer(
                    text,
                    reply_markup=reply_markup,
                    disable_web_page_preview=True,
                )
        if answer_callback:
            await target.answer()
        return

    await target.answer(text, reply_markup=reply_markup, disable_web_page_preview=True)


async def present_photo(
    target: Message | CallbackQuery,
    photo_url: str,
    caption: str,
    reply_markup: InlineKeyboardMarkup | ReplyKeyboardMarkup | None = None,
    *,
    answer_callback: bool = True,
) -> None:
    if isinstance(target, CallbackQuery):
        await target.message.answer_photo(
            photo=photo_url,
            caption=caption,
            parse_mode=ParseMode.HTML,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
        if answer_callback:
            await target.answer()
        return

    await target.answer_photo(
        photo=photo_url,
        caption=caption,
        parse_mode=ParseMode.HTML,
        reply_markup=reply_markup,
        disable_web_page_preview=True,
    )


async def safe_notify(
    telegram_id: int,
    text: str,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    if runtime.bot is None:
        return
    try:
        await runtime.bot.send_message(
            telegram_id,
            text,
            reply_markup=reply_markup,
            disable_web_page_preview=True,
        )
    except (TelegramForbiddenError, TelegramBadRequest):
        LOGGER.warning("Could not notify Telegram user %s", telegram_id)


async def notify_trade_update(telegram_id: int, trade_id: int, intro_text: str) -> None:
    trade = await db().get_trade(trade_id)
    if trade is None:
        return
    await safe_notify(
        telegram_id,
        f"{intro_text}\n\n{format_trade(trade)}",
        trade_keyboard(trade, telegram_id),
    )


async def issue_captcha(
    target: Message | CallbackQuery,
    state: FSMContext,
    *,
    answer_callback: bool = True,
) -> None:
    options = random.sample(EMOJI_POOL, 4)
    target_emoji = random.choice(options)
    await state.set_state(OnboardingStates.waiting_for_captcha)
    await state.update_data(captcha_options=options, captcha_target=target_emoji)
    await present(
        target,
        f"🧩 <b>Select correct emoji</b>\n\nChoose: {target_emoji}",
        captcha_keyboard(options),
        answer_callback=answer_callback,
    )


async def ensure_user_ready(source: Message | CallbackQuery, state: FSMContext):
    user = await db().upsert_user(source.from_user.id, source.from_user.username)

    if not bool(user["captcha_passed"]):
        await issue_captcha(source, state)
        return None

    if not user["pin_hash"]:
        await state.set_state(OnboardingStates.waiting_for_pin)
        await present(
            source,
            "🔐 Create a 6-digit numeric PIN to secure your account.\n\n"
            "Example: <code>123456</code>",
        )
        return None

    return user


async def show_main_menu(target: Message | CallbackQuery, user: dict) -> None:
    await present_photo(
        target,
        MENU_IMAGES["home"],
        "🏠 <b>Главное меню</b>\n\n"
        f"Добро пожаловать, {display_username(user['username'])}.\n"
        "Пользуйтесь кнопками ниже для поиска, сделок и профиля.",
        main_menu_reply_keyboard(),
    )


@router.message(CommandStart())
async def start_command(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = await db().upsert_user(message.from_user.id, message.from_user.username)

    if not bool(user["captcha_passed"]):
        await issue_captcha(message, state)
        return

    if not user["pin_hash"]:
        await state.set_state(OnboardingStates.waiting_for_pin)
        await message.answer(
            "🔐 Create a 6-digit numeric PIN to finish registration.\n\n"
            "Example: <code>123456</code>"
        )
        return

    await show_main_menu(message, user)


@router.message(Command("cancel"))
async def cancel_command(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(message, state)
    if user is None:
        return
    await show_main_menu(message, user)


@router.callback_query(F.data.startswith("captcha:"))
async def captcha_choice(callback: CallbackQuery, state: FSMContext) -> None:
    data = await state.get_data()
    options = data.get("captcha_options", [])
    target_emoji = data.get("captcha_target")

    if not options or target_emoji is None:
        await issue_captcha(callback, state)
        return

    try:
        selected_index = int(callback.data.split(":")[-1])
        selected_emoji = options[selected_index]
    except (ValueError, IndexError):
        await callback.answer("Captcha expired. Try again.", show_alert=True)
        await issue_captcha(callback, state, answer_callback=False)
        return

    if selected_emoji != target_emoji:
        await callback.answer("Wrong emoji. Retry.", show_alert=True)
        await issue_captcha(callback, state, answer_callback=False)
        return

    await db().mark_captcha_passed(callback.from_user.id)
    user = await db().get_user_by_telegram_id(callback.from_user.id)
    await state.set_state(OnboardingStates.waiting_for_pin)

    if user and user["pin_hash"]:
        await state.clear()
        await present(
            callback,
            "✅ Captcha passed.\n\nYour account is already protected with a PIN.",
            main_menu_keyboard(),
        )
        return

    await present(
        callback,
        "✅ Captcha passed.\n\n"
        "Now create a 6-digit numeric PIN to protect confirmations and releases.",
    )


@router.message(OnboardingStates.waiting_for_pin)
async def save_registration_pin(message: Message, state: FSMContext) -> None:
    pin = (message.text or "").strip()
    if not pin.isdigit() or len(pin) != 6:
        await message.answer("Incorrect PIN format. Enter exactly 6 digits.")
        return

    await db().set_user_pin_hash(message.from_user.id, await hash_pin(pin))
    await state.clear()
    user = await db().get_user_by_telegram_id(message.from_user.id)
    if user is not None:
        await message.answer("✅ PIN saved successfully.")
        await show_main_menu(message, user)


@router.callback_query(F.data == "menu:home")
async def menu_home(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(callback, state)
    if user is None:
        return
    await show_main_menu(callback, user)


@router.callback_query(F.data == "menu:search")
async def menu_search(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    await present_photo(
        callback,
        MENU_IMAGES["search"],
        "🔍 <b>Поиск</b>\n\n"
        "Кнопка «🔎 Поиск пользователя» служит для просмотра информации о пользователе и создания сделок.\n"
        "Введите имя пользователя или ID.",
        search_keyboard(),
    )


@router.message(F.text.in_(["🔍 Search", "🔍 Поиск"]))
async def text_menu_search(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(message, state)
    if user is None:
        return

    await message.answer_photo(
        photo=MENU_IMAGES["search"],
        caption=
            "🔍 <b>Поиск</b>\n\n"
            "Кнопка «🔎 Поиск пользователя» служит для просмотра информации о пользователе и создания сделок.\n"
            "Введите имя пользователя или ID.",
        parse_mode=ParseMode.HTML,
        reply_markup=search_keyboard(),
        disable_web_page_preview=True,
    )


@router.callback_query(F.data == "search:prompt")
async def search_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    await state.set_state(SearchStates.waiting_for_query)
    await present(
        callback,
        "🔍 Send the target username or Telegram ID.\n\n"
        "Example: <code>@sellername</code> or <code>123456789</code>",
    )


@router.message(SearchStates.waiting_for_query)
async def search_user(message: Message, state: FSMContext) -> None:
    requester = await db().get_user_by_telegram_id(message.from_user.id)
    if requester is None:
        await message.answer("Profile not found. Use /start to initialize your account.")
        return

    query = (message.text or "").strip()
    target = await db().find_user(query)
    if target is None:
        await message.answer(
            "Invalid user. The seller must have started the bot before they can be found."
        )
        return

    if int(target["telegram_id"]) == message.from_user.id:
        await message.answer("You cannot create an escrow deal with yourself.")
        return

    await state.clear()
    builder = InlineKeyboardBuilder()
    builder.button(text="🤝 Start Trade", callback_data=f"trade:new:{target['id']}")
    builder.button(text="🔍 Search Again", callback_data="search:prompt")
    builder.button(text="🏠 Главное меню", callback_data="menu:home")
    builder.adjust(1, 1, 1)
    await message.answer(format_search_result(target), reply_markup=builder.as_markup())


@router.callback_query(F.data == "menu:profile")
@router.callback_query(F.data == "profile:view")
async def profile_view(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(callback, state)
    if user is None:
        return
    await present_photo(
        callback,
        MENU_IMAGES["profile"],
        format_profile(user),
        profile_keyboard(),
    )


@router.message(F.text.in_(["👤 Profile", "👤 Профиль"]))
async def text_menu_profile(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(message, state)
    if user is None:
        return
    await message.answer_photo(
        photo=MENU_IMAGES["profile"],
        caption=format_profile(user),
        parse_mode=ParseMode.HTML,
        reply_markup=profile_keyboard(),
        disable_web_page_preview=True,
    )


@router.callback_query(F.data == "profile:settings")
async def profile_settings(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    payout_address = user.get("payout_address") or "Not set"
    await present(
        callback,
        "⚙️ <b>Settings</b>\n\n"
        f"Current payout address: <code>{escape(str(payout_address))}</code>\n"
        "Set a payout address before acting as a seller.",
        settings_keyboard(),
    )


@router.callback_query(F.data == "settings:change_pin")
async def change_pin_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return
    await state.set_state(SettingsStates.waiting_for_new_pin)
    await present(
        callback,
        "🔐 Send a new 6-digit numeric PIN.\n\n"
        "This PIN will be required for buyer confirmations and buyer releases.",
    )


@router.callback_query(F.data == "settings:set_payout")
async def set_payout_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return
    await state.set_state(SettingsStates.waiting_for_payout_address)
    await present(
        callback,
        "💳 Send your seller payout address.\n\n"
        "This bot currently supports an EVM-compatible payout address on the configured network.",
    )


@router.message(SettingsStates.waiting_for_new_pin)
async def save_new_pin(message: Message, state: FSMContext) -> None:
    pin = (message.text or "").strip()
    if not pin.isdigit() or len(pin) != 6:
        await message.answer("Incorrect PIN format. Enter exactly 6 digits.")
        return

    await db().set_user_pin_hash(message.from_user.id, await hash_pin(pin))
    await state.clear()
    await message.answer("✅ PIN updated successfully.", reply_markup=profile_keyboard())


@router.message(SettingsStates.waiting_for_payout_address)
async def save_payout_address(message: Message, state: FSMContext) -> None:
    try:
        payout_address = validate_evm_address(message.text or "")
    except ValueError:
        await message.answer("Invalid payout address. Send a valid EVM wallet address.")
        return

    await db().set_user_payout_address(message.from_user.id, payout_address)
    await state.clear()
    await message.answer(
        f"✅ Payout address saved:\n<code>{payout_address}</code>",
        reply_markup=profile_keyboard(),
    )


@router.callback_query(F.data == "profile:deposit")
async def profile_deposit(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    await present(
        callback,
        "💳 <b>Deposits</b>\n\n"
        "Shared account balances are disabled in this production version.\n"
        "Each trade generates its own escrow deposit address after the buyer confirms with a PIN.",
        deposit_keyboard(),
    )


@router.callback_query(F.data == "menu:help")
async def menu_help(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    await present_photo(
        callback,
        MENU_IMAGES["help"],
        "🆘 <b>Помощь</b>\n\n"
        "Для перехода в чат, где можно задать вопросы другим пользователям, нажмите кнопку «Наш чат».\n"
        "Если вопрос не решается — выберите «Помощь» и затем администратора.",
        help_keyboard(),
    )


@router.message(F.text.in_(["🆘 Help", "🆘 Помощь"]))
async def text_menu_help(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(message, state)
    if user is None:
        return

    await message.answer_photo(
        photo=MENU_IMAGES["help"],
        caption=
            "🆘 <b>Помощь</b>\n\n"
            "Для перехода в чат, где можно задать вопросы другим пользователям, нажмите кнопку «Наш чат».\n"
            "Если вопрос не решается — выберите «Помощь» и затем администратора.",
        parse_mode=ParseMode.HTML,
        reply_markup=help_keyboard(),
        disable_web_page_preview=True,
    )


@router.callback_query(F.data == "help:arbitration")
async def help_arbitration(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return
    await present(
        callback,
        "⚖️ <b>Arbitration</b>\n\n"
        f"If a trade is frozen, the admin reviews it manually.\n"
        f"Admin ID: <code>{settings().admin_id}</code>\n"
        "Use the trade's Cancel / Dispute button to escalate an active escrow.",
        help_keyboard(),
    )


@router.callback_query(F.data == "help:contact")
async def help_contact(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return
    await present(
        callback,
        "🆘 <b>Admin Contact</b>\n\n"
        f"Primary admin ID: <code>{settings().admin_id}</code>\n"
        "You can also escalate from any active trade using the dispute button.",
        help_keyboard(),
    )


@router.callback_query(F.data == "menu:deals")
async def menu_deals(callback: CallbackQuery, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    stats = await db().get_trade_dashboard(int(user["id"]))
    trades = await db().list_user_trades(int(user["id"]))
    await present_photo(
        callback,
        MENU_IMAGES["deals"],
        format_deals_dashboard(user, stats, trades),
        build_deals_keyboard(trades, int(user["id"])),
    )


@router.message(F.text.in_(["📁 Deals", "📁 Сделки"]))
async def text_menu_deals(message: Message, state: FSMContext) -> None:
    await state.clear()
    user = await ensure_user_ready(message, state)
    if user is None:
        return

    stats = await db().get_trade_dashboard(int(user["id"]))
    trades = await db().list_user_trades(int(user["id"]))
    await message.answer_photo(
        photo=MENU_IMAGES["deals"],
        caption=format_deals_dashboard(user, stats, trades),
        parse_mode=ParseMode.HTML,
        reply_markup=build_deals_keyboard(trades, int(user["id"])),
        disable_web_page_preview=True,
    )


# Escrow workflow:
# search seller -> create trade -> seller accepts -> buyer confirms with PIN ->
# deposit webhook marks trade funded -> buyer completes with PIN or either party disputes.
@router.callback_query(F.data.startswith("trade:new:"))
async def trade_new(callback: CallbackQuery, state: FSMContext) -> None:
    buyer = await ensure_user_ready(callback, state)
    if buyer is None:
        return

    seller_id = int(callback.data.split(":")[-1])
    if seller_id == int(buyer["id"]):
        await callback.answer("You cannot create a trade with yourself.", show_alert=True)
        return

    seller = await db().get_user_by_id(seller_id)
    if seller is None:
        await callback.answer("Selected seller no longer exists.", show_alert=True)
        return

    await state.set_state(TradeCreationStates.waiting_for_description)
    await state.update_data(seller_id=seller_id)
    await present(
        callback,
        "📝 Send the trade description.\n\n"
        "Example: <code>Premium account transfer</code>",
    )


@router.message(TradeCreationStates.waiting_for_description)
async def trade_description(message: Message, state: FSMContext) -> None:
    description = (message.text or "").strip()
    if len(description) < 5:
        await message.answer("Description is too short. Add a clear trade summary.")
        return

    await state.update_data(description=description)
    await state.set_state(TradeCreationStates.waiting_for_amount)
    await message.answer(
        f"💵 Send the amount in USD.\n\n"
        f"This bot treats 1 {settings().token_symbol} as 1 USD.\n"
        "Example: <code>150.00</code>"
    )


@router.message(TradeCreationStates.waiting_for_amount)
async def trade_amount(message: Message, state: FSMContext) -> None:
    try:
        amount = parse_amount(message.text or "")
    except (InvalidOperation, ValueError):
        await message.answer("Invalid amount. Send a positive number like <code>150.00</code>.")
        return

    await state.update_data(amount=str(amount))
    await state.set_state(TradeCreationStates.waiting_for_deadline)
    await message.answer(
        "⏳ Send the deadline.\n\n"
        "Example: <code>24 hours</code> or <code>2026-04-15 18:00 UTC</code>"
    )


@router.message(TradeCreationStates.waiting_for_deadline)
async def trade_deadline(message: Message, state: FSMContext) -> None:
    deadline = (message.text or "").strip()
    if len(deadline) < 3:
        await message.answer("Deadline is too short. Send a valid deadline.")
        return

    data = await state.get_data()
    buyer = await db().get_user_by_telegram_id(message.from_user.id)
    seller = await db().get_user_by_id(int(data["seller_id"]))

    if buyer is None or seller is None:
        await state.clear()
        await message.answer("Trade could not be created. The selected user is unavailable.")
        return

    trade_id = await db().create_trade(
        int(buyer["id"]),
        int(seller["id"]),
        str(data["description"]),
        Decimal(str(data["amount"])),
        deadline,
        asset_symbol=settings().token_symbol,
        asset_contract_address=payments().checksum(settings().token_contract_address),
        asset_decimals=settings().token_decimals,
        network=settings().chain_label,
    )
    await state.clear()

    trade = await db().get_trade(trade_id)
    if trade is None:
        await message.answer("Trade was created but could not be loaded.")
        return

    await message.answer(
        "✅ Trade request created and sent to the seller.\n\n" + format_trade(trade),
        reply_markup=trade_keyboard(trade, message.from_user.id),
    )
    await safe_notify(
        int(seller["telegram_id"]),
        "📨 <b>New escrow request</b>\n\n" + format_trade(trade),
        trade_keyboard(trade, int(seller["telegram_id"])),
    )


@router.callback_query(F.data.startswith("trade:open:"))
async def trade_open(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    trade_id = int(callback.data.split(":")[-1])
    trade = await db().get_trade(trade_id)
    if trade is None:
        await callback.answer("Trade not found.", show_alert=True)
        return

    if callback.from_user.id not in {
        int(trade["buyer_telegram_id"]),
        int(trade["seller_telegram_id"]),
    }:
        await callback.answer("You do not have access to this trade.", show_alert=True)
        return

    await present(callback, format_trade(trade), trade_keyboard(trade, callback.from_user.id))


@router.callback_query(F.data.startswith("trade:accept:"))
async def trade_accept(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    trade_id = int(callback.data.split(":")[-1])
    trade = await db().get_trade(trade_id)
    if trade is None:
        await callback.answer("Trade not found.", show_alert=True)
        return

    if callback.from_user.id != int(trade["seller_telegram_id"]):
        await callback.answer("Only the seller can accept this trade.", show_alert=True)
        return

    if not trade["seller_default_payout_address"]:
        await callback.answer("Set your payout address in Settings before accepting trades.", show_alert=True)
        return

    if str(trade["status"]) != "CREATED":
        await callback.answer("This trade is no longer pending.", show_alert=True)
        return

    await db().accept_trade(trade_id)
    updated_trade = await db().get_trade(trade_id)
    await present(
        callback,
        "✅ Seller accepted the trade.\n\n" + format_trade(updated_trade),
        trade_keyboard(updated_trade, callback.from_user.id),
    )
    await notify_trade_update(
        int(updated_trade["buyer_telegram_id"]),
        trade_id,
        "✅ Seller accepted your trade.\nBuyer confirmation with PIN is now required.",
    )


@router.callback_query(F.data.startswith("trade:confirm:"))
async def trade_confirm_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    trade_id = int(callback.data.split(":")[-1])
    trade = await db().get_trade(trade_id)
    if trade is None:
        await callback.answer("Trade not found.", show_alert=True)
        return

    if callback.from_user.id != int(trade["buyer_telegram_id"]):
        await callback.answer("Only the buyer can confirm this trade.", show_alert=True)
        return

    if not bool(trade["seller_accepted"]):
        await callback.answer("Seller has not accepted yet.", show_alert=True)
        return

    await state.set_state(TradePinStates.waiting_for_pin)
    await state.update_data(pin_action="confirm_trade", trade_id=trade_id)
    await present(
        callback,
        "🔐 Enter your 6-digit PIN to confirm the trade and generate the escrow deposit address.",
    )


@router.callback_query(F.data.startswith("trade:complete:"))
async def trade_complete_prompt(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    trade_id = int(callback.data.split(":")[-1])
    trade = await db().get_trade(trade_id)
    if trade is None:
        await callback.answer("Trade not found.", show_alert=True)
        return

    if callback.from_user.id != int(trade["buyer_telegram_id"]):
        await callback.answer("Only the buyer can complete this trade.", show_alert=True)
        return

    if str(trade["status"]) != "FUNDED":
        await callback.answer("Trade is not funded yet.", show_alert=True)
        return

    await state.set_state(TradePinStates.waiting_for_pin)
    await state.update_data(pin_action="complete_trade", trade_id=trade_id)
    await present(callback, "🔐 Enter your PIN to release funds to the seller payout address.")


@router.callback_query(F.data.startswith("trade:dispute:"))
async def trade_dispute(callback: CallbackQuery, state: FSMContext) -> None:
    user = await ensure_user_ready(callback, state)
    if user is None:
        return

    trade_id = int(callback.data.split(":")[-1])
    trade = await db().get_trade(trade_id)
    if trade is None:
        await callback.answer("Trade not found.", show_alert=True)
        return

    allowed_users = {
        int(trade["buyer_telegram_id"]),
        int(trade["seller_telegram_id"]),
    }
    if callback.from_user.id not in allowed_users:
        await callback.answer("You do not have access to this trade.", show_alert=True)
        return

    if str(trade["status"]) == "COMPLETED":
        await callback.answer("Completed trades cannot be disputed.", show_alert=True)
        return

    await db().mark_trade_disputed(trade_id)
    updated_trade = await db().get_trade(trade_id)
    await present(
        callback,
        "⚖️ Trade was frozen and escalated to admin.\n\n" + format_trade(updated_trade),
        trade_keyboard(updated_trade, callback.from_user.id),
    )

    if callback.from_user.id != int(updated_trade["buyer_telegram_id"]):
        await notify_trade_update(
            int(updated_trade["buyer_telegram_id"]),
            trade_id,
            "⚖️ The trade was disputed by the counterparty and is now frozen.",
        )
    if callback.from_user.id != int(updated_trade["seller_telegram_id"]):
        await notify_trade_update(
            int(updated_trade["seller_telegram_id"]),
            trade_id,
            "⚖️ The trade was disputed by the counterparty and is now frozen.",
        )

    await safe_notify(
        settings().admin_id,
        "🚨 <b>Dispute opened</b>\n\n"
        f"Trade ID: <code>{updated_trade['id']}</code>\n"
        f"Buyer: {display_username(updated_trade['buyer_username'])} "
        f"(<code>{updated_trade['buyer_telegram_id']}</code>)\n"
        f"Seller: {display_username(updated_trade['seller_username'])} "
        f"(<code>{updated_trade['seller_telegram_id']}</code>)\n"
        f"Amount: {money(updated_trade['amount'])}\n"
        f"Status: {escape(str(updated_trade['status']))}",
    )


@router.message(TradePinStates.waiting_for_pin)
async def handle_trade_pin(message: Message, state: FSMContext) -> None:
    pin = (message.text or "").strip()
    if not pin.isdigit() or len(pin) != 6:
        await message.answer("Incorrect PIN. Enter exactly 6 digits.")
        return

    user = await db().get_user_by_telegram_id(message.from_user.id)
    if user is None or not user["pin_hash"]:
        await state.clear()
        await message.answer("Security profile missing. Use /start to reinitialize your account.")
        return

    if not await verify_pin(pin, str(user["pin_hash"])):
        await message.answer("Incorrect PIN. Try again or send /cancel.")
        return

    data = await state.get_data()
    action = data.get("pin_action")
    trade_id_raw = data.get("trade_id")
    if trade_id_raw is None:
        await state.clear()
        await message.answer("Confirmation state expired. Open the trade again and retry.")
        return

    trade_id = int(trade_id_raw)
    trade = await db().get_trade(trade_id)
    if trade is None:
        await state.clear()
        await message.answer("Trade not found.")
        return

    if action == "confirm_trade":
        if message.from_user.id != int(trade["buyer_telegram_id"]):
            await state.clear()
            await message.answer("Only the buyer can confirm this trade.")
            return

        seller_payout_address = str(
            trade.get("seller_default_payout_address") or trade.get("payout_address") or ""
        )
        if not seller_payout_address:
            await state.clear()
            await message.answer("Seller has not configured a payout address yet.")
            return

        try:
            wallet = payments().generate_trade_wallet()
            await payments().register_trade_address(wallet.address)
            await db().attach_trade_wallet(
                trade_id,
                wallet.address,
                wallet.encrypted_private_key,
                wallet.encrypted_mnemonic,
                seller_payout_address,
            )
        except Exception as error:
            LOGGER.exception("Failed to create tracked trade wallet for trade %s", trade_id)
            await state.clear()
            await message.answer(
                "Trade confirmation failed while creating the deposit wallet. "
                "Please try again or contact admin."
            )
            return

        await state.clear()
        updated_trade = await db().get_trade(trade_id)
        await message.answer(
            "✅ Trade confirmed.\n\n"
            f"Send the exact amount {money(updated_trade['amount'])} {settings().token_symbol} "
            "to this escrow wallet:\n"
            f"<code>{updated_trade['deposit_address']}</code>\n"
            f"Network: {escape(settings().chain_label)}\n\n"
            "The trade will move to FUNDED automatically after the deposit webhook confirms it.",
            reply_markup=trade_keyboard(updated_trade, message.from_user.id),
        )
        await notify_trade_update(
            int(updated_trade["seller_telegram_id"]),
            trade_id,
            "🔔 Buyer confirmed the deal. Waiting for on-chain funding.",
        )
        return

    if action == "complete_trade":
        if message.from_user.id != int(trade["buyer_telegram_id"]):
            await state.clear()
            await message.answer("Only the buyer can complete this trade.")
            return

        if str(trade["status"]) != "FUNDED":
            await state.clear()
            await message.answer("Trade is not funded, so there are no funds to release.")
            return

        if not await db().mark_trade_releasing(trade_id):
            await state.clear()
            await message.answer("Trade release is already in progress or unavailable.")
            return

        try:
            payout_tx_hash = await payments().release_trade(
                trade,
                str(trade["payout_address"]),
            )
            completed = await db().mark_trade_completed(trade_id, payout_tx_hash)
            if not completed:
                await db().reset_trade_to_funded(trade_id)
                raise RuntimeError("Trade completion did not commit")
        except Exception:
            LOGGER.exception("Failed to release on-chain payout for trade %s", trade_id)
            await db().reset_trade_to_funded(trade_id)
            await state.clear()
            await message.answer(
                "Release failed while broadcasting the on-chain payout. "
                "The trade was restored to FUNDED so it can be retried."
            )
            return

        await state.clear()
        updated_trade = await db().get_trade(trade_id)
        await message.answer(
            "✅ Trade completed. The on-chain payout was sent to the seller.\n\n"
            + format_trade(updated_trade),
            reply_markup=trade_keyboard(updated_trade, message.from_user.id),
        )
        await safe_notify(
            int(updated_trade["seller_telegram_id"]),
            "🎉 <b>Funds Released</b>\n\n"
            f"Deal #{updated_trade['id']} has been completed by the buyer.\n"
            f"Payout address: <code>{updated_trade['payout_address']}</code>\n"
            f"Payout tx: <code>{updated_trade['payout_tx_hash']}</code>",
            trade_keyboard(updated_trade, int(updated_trade["seller_telegram_id"])),
        )
        return

    await state.clear()
    await message.answer("Unknown confirmation flow. Use /start to return to the main menu.")


@router.message()
async def fallback_message(message: Message, state: FSMContext) -> None:
    user = await ensure_user_ready(message, state)
    if user is None:
        return
    await message.answer(
        "Use the inline menu below to navigate the escrow bot.",
        reply_markup=main_menu_keyboard(),
    )


async def process_funded_trade_notifications(trade_ids: list[int]) -> None:
    for trade_id in trade_ids:
        trade = await db().get_trade(trade_id)
        if trade is None:
            continue
        await safe_notify(
            int(trade["buyer_telegram_id"]),
            "💰 <b>Escrow Funded</b>\n\n"
            "The buyer deposit has been confirmed on-chain.\n\n"
            + format_trade(trade),
            trade_keyboard(trade, int(trade["buyer_telegram_id"])),
        )
        await safe_notify(
            int(trade["seller_telegram_id"]),
            "💰 <b>Escrow Funded</b>\n\n"
            "The buyer deposit has been confirmed on-chain.\n\n"
            + format_trade(trade),
            trade_keyboard(trade, int(trade["seller_telegram_id"])),
        )


@asynccontextmanager
async def lifespan(_: FastAPI):
    loaded_settings = get_settings()
    database = None
    try:
        database = Database(
            loaded_settings.database_url.get_secret_value(),
            max_pool_size=loaded_settings.max_db_pool_size,
        )
        await database.open()
        await database.init()
    except Exception as e:
        print(f"Database connection failed: {e}. Running without database.")
        database = None

    secret_box = SecretBox(loaded_settings.secret_encryption_key.get_secret_value())
    payment_service = None
    if database is not None:
        payment_service = PaymentService(loaded_settings, database, secret_box)
    
    bot = Bot(
        token=loaded_settings.bot_token.get_secret_value(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )

    runtime.settings = loaded_settings
    runtime.db = database
    runtime.payments = payment_service
    runtime.bot = bot

    if database is not None:
        await bot.delete_webhook(drop_pending_updates=True)
        runtime.polling_task = asyncio.create_task(dispatcher.start_polling(bot))
    try:
        yield
    finally:
        if runtime.polling_task is not None:
            runtime.polling_task.cancel()
            with suppress(asyncio.CancelledError):
                await runtime.polling_task
        await bot.session.close()
        if database is not None:
            await database.close()


app = FastAPI(title="Telegram Escrow Bot", lifespan=lifespan)


@app.get("/healthz")
async def healthcheck() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/webhooks/alchemy")
async def alchemy_webhook(
    request: Request,
    x_alchemy_signature: Annotated[str | None, Header(alias="X-Alchemy-Signature")] = None,
) -> dict[str, object]:
    raw_body = await request.body()
    if not await payments().validate_webhook_signature(raw_body, x_alchemy_signature):
        raise HTTPException(status_code=401, detail="Invalid webhook signature")

    payload = json.loads(raw_body.decode("utf-8"))
    funded_trade_ids = await payments().process_alchemy_payload(payload)
    if funded_trade_ids:
        await process_funded_trade_notifications(funded_trade_ids)
    return {"ok": True, "funded_trades": funded_trade_ids}


if __name__ == "__main__":
    # Fix for Windows asyncio event loop issue with psycopg
    if hasattr(asyncio, 'WindowsSelectorEventLoopPolicy'):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    loaded_settings = get_settings()
    uvicorn.run(
        "main:app",
        host=loaded_settings.app_host,
        port=loaded_settings.app_port,
        reload=False,
    )
