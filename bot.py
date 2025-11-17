import asyncio
import json
import os
from typing import Dict, Tuple, Set, List

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode, ChatMemberStatus
from aiogram.filters import CommandStart
from aiogram.types import (
    Message,
    CallbackQuery,
    InlineKeyboardMarkup,
    InlineKeyboardButton,
    InputMediaPhoto,
    ReplyKeyboardMarkup,
    KeyboardButton,
    WebAppInfo,
)

# ============ НАСТРОЙКИ ============

BOT_TOKEN = os.getenv("BOT_TOKEN")
WEBAPP_URL = os.getenv("WEBAPP_URL", "monster7337.github.io")

# Картинка по умолчанию, пока владелец не нажал "Изменить фото" и не прислал свою
DEFAULT_IMAGE_URL = os.getenv(
    "DEFAULT_IMAGE_URL",
    "https://via.placeholder.com/800x600.png?text=Giveaway",
)

if not BOT_TOKEN:
  raise RuntimeError("Не задан BOT_TOKEN в переменных окружения")


# ============ ИНИЦИАЛИЗАЦИЯ БОТА ============

bot = Bot(
    token=BOT_TOKEN,
    default=DefaultBotProperties(parse_mode=ParseMode.HTML),
)
dp = Dispatcher()

GiveawayKey = Tuple[int, int]  # (chat_id, message_id)

# (chat_id, message_id) -> данные розыгрыша
giveaways: Dict[GiveawayKey, Dict] = {}
# (chat_id, message_id) -> set(user_id)
participants: Dict[GiveawayKey, Set[int]] = {}
# user_id -> (chat_id, message_id) ожидаем новое фото
waiting_for_photo: Dict[int, GiveawayKey] = {}


def make_giveaway_id(chat_id: int, message_id: int) -> str:
    return f"{chat_id}:{message_id}"


def parse_giveaway_id(raw: str) -> GiveawayKey:
    chat_id_str, msg_id_str = raw.split(":")
    return int(chat_id_str), int(msg_id_str)


def build_giveaway_keyboard(owner_id: int, giveaway_id: str) -> InlineKeyboardMarkup:
    """
    giveaway_id: 'chat_id:message_id'
    owner_id: создатель розыгрыша
    """
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🖼 Изменить фото",
                    callback_data=f"change_photo:{giveaway_id}:{owner_id}",
                )
            ],
            [
                InlineKeyboardButton(
                    text="✅ Участвовать",
                    callback_data=f"participate:{giveaway_id}",
                )
            ],
        ]
    )


# ============ /start ============

@dp.message(CommandStart())
async def cmd_start(message: Message):
    kb = ReplyKeyboardMarkup(
        keyboard=[[KeyboardButton(
            text="Создать розыгрыш",
            web_app=WebAppInfo(url=WEBAPP_URL),
        )]],
        resize_keyboard=True,
    )

    await message.answer(
        "Жми кнопку <b>«Создать розыгрыш»</b>, заполни форму в WebApp.\n"
        "После нажатия «Отправить в бота» я создам пост с кнопкой «Участвовать».",
        reply_markup=kb,
    )


# ============ ПРИХОД ДАННЫХ ИЗ WEBAPP ============

@dp.message(F.web_app_data)
async def on_webapp_data(message: Message):
    """
    Ждём JSON от WebApp:
    {
      postText: string,
      title: string,
      description: string,
      endAt: string,
      channels: [ "@ch1", "@ch2" ],
      emoji2fa: bool,
      mode: "fair" | "rigged-demo",
      prizes: [ { place, prize } ],
      manualWinners: [ { place, winner } ]
    }
    """
    try:
        data = json.loads(message.web_app_data.data)
    except Exception:
        await message.answer("Не удалось прочитать данные из WebApp 😔")
        return

    post_text = (data.get("postText") or "").strip()
    if not post_text:
        post_text = "Розыгрыш"

    channels_raw = data.get("channels") or []
    channels: List[str] = []
    for ch in channels_raw:
        ch = (ch or "").strip()
        if not ch:
            continue
        # Нормализуем: если нет '@' в начале — добавим
        if not ch.startswith("@") and not ch.lstrip("-").isdigit():
            ch = "@" + ch
        channels.append(ch)

    giveaway_data = {
        "owner_id": message.from_user.id,
        "text": post_text,
        "photo": DEFAULT_IMAGE_URL,
        "channels": channels,
        "emoji2fa": bool(data.get("emoji2fa")),
        "mode": data.get("mode") or "fair",
        "prizes": data.get("prizes") or [],
        "manual_winners": data.get("manualWinners") or [],
    }

    # Сначала отправляем сообщение с фото и временной клавой
    sent_msg = await message.answer_photo(
        photo=giveaway_data["photo"],
        caption=giveaway_data["text"],
        reply_markup=build_giveaway_keyboard(
            owner_id=message.from_user.id,
            giveaway_id="temp",
        ),
    )

    key: GiveawayKey = (sent_msg.chat.id, sent_msg.message_id)
    giveaways[key] = giveaway_data
    participants[key] = set()

    # теперь знаем message_id и можем сделать нормальный giveaway_id
    giveaway_id = make_giveaway_id(*key)
    await sent_msg.edit_reply_markup(
        reply_markup=build_giveaway_keyboard(
            owner_id=message.from_user.id,
            giveaway_id=giveaway_id,
        )
    )

    await message.answer(
        "Розыгрыш создан ✅\n"
        "Пост с кнопкой «Участвовать» уже в чате.\n"
        "Через кнопку «Изменить фото» можно заменить картинку."
    )


# ============ СМЕНА ФОТО ============

@dp.callback_query(F.data.startswith("change_photo:"))
async def on_change_photo_click(callback: CallbackQuery):
    """
    Формат callback_data: change_photo:chat_id:message_id:owner_id
    """
    try:
        _, giveaway_id, owner_id_str = callback.data.split(":")
    except ValueError:
        await callback.answer("Некорректные данные кнопки 🤔", show_alert=True)
        return

    owner_id = int(owner_id_str)

    if callback.from_user.id != owner_id:
        await callback.answer("Только создатель розыгрыша может менять фото.", show_alert=True)
        return

    key = parse_giveaway_id(giveaway_id)

    if key not in giveaways:
        await callback.answer("Розыгрыш не найден 🤔", show_alert=True)
        return

    waiting_for_photo[callback.from_user.id] = key
    await callback.message.answer("Отправь новое фото одним сообщением 📷")
    await callback.answer()


@dp.message(F.photo)
async def on_new_photo(message: Message):
    user_id = message.from_user.id

    if user_id not in waiting_for_photo:
        return  # это не запрос на смену фото розыгрыша

    key = waiting_for_photo.pop(user_id)

    if key not in giveaways:
        await message.answer("Не нашёл связанный розыгрыш 🤔")
        return

    giveaway = giveaways[key]
    file_id = message.photo[-1].file_id
    giveaway["photo"] = file_id

    chat_id, msg_id = key

    try:
        await bot.edit_message_media(
            chat_id=chat_id,
            message_id=msg_id,
            media=InputMediaPhoto(
                media=file_id,
                caption=giveaway["text"],
            ),
        )
        await message.answer("Фото обновлено ✅")
    except Exception as e:
        await message.answer(f"Не удалось обновить фото: <code>{e}</code>")


# ============ ПРОВЕРКА УСЛОВИЙ И УЧАСТИЕ ============

async def check_requirements(user_id: int, giveaway: Dict) -> (bool, str):
    """
    Проверяем условия участия:
    - подписка на все указанные каналы
    - (опционально) emoji-2FA — пока заглушка, здесь можно вставить свою проверку
    """
    channels: List[str] = giveaway.get("channels") or []
    if not channels:
        # условий по каналам нет
        return True, ""

    not_ok: List[str] = []

    for ch in channels:
        try:
            member = await bot.get_chat_member(chat_id=ch, user_id=user_id)
            if member.status not in (
                ChatMemberStatus.MEMBER,
                ChatMemberStatus.ADMINISTRATOR,
                ChatMemberStatus.CREATOR,
            ):
                not_ok.append(ch)
        except Exception:
            # ошибка получения статуса — считаем условие не выполненным
            not_ok.append(ch)

    if not_ok:
        return False, "Не выполнены условия: подпишись на " + ", ".join(not_ok)
    return True, ""


@dp.callback_query(F.data.startswith("participate:"))
async def on_participate_click(callback: CallbackQuery):
    """
    Формат callback_data: participate:chat_id:message_id
    """
    try:
        _, giveaway_id = callback.data.split(":")
    except ValueError:
        await callback.answer("Некорректные данные кнопки 🤔", show_alert=True)
        return

    key = parse_giveaway_id(giveaway_id)

    if key not in giveaways:
        await callback.answer("Розыгрыш не найден 🤔", show_alert=True)
        return

    giveaway = giveaways[key]

    ok, error_msg = await check_requirements(callback.from_user.id, giveaway)
    if not ok:
        await callback.answer(error_msg, show_alert=True)
        return

    participants.setdefault(key, set())
    if callback.from_user.id in participants[key]:
        await callback.answer("Ты уже участвуешь 😉", show_alert=True)
        return

    participants[key].add(callback.from_user.id)
    await callback.answer("Ты успешно участвуешь в розыгрыше! 🎉", show_alert=True)


# ============ ЗАПУСК ============

async def main():
    print("Bot started")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
