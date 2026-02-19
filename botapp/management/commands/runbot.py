import os

from asgiref.sync import sync_to_async
from django.core.management.base import BaseCommand
from dotenv import load_dotenv

from telegram import (
    Update,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
    KeyboardButton,
)
from telegram.error import BadRequest
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from catalog.models import Category, Product
from django.db import transaction
from django.utils import timezone
from datetime import timedelta

from orders.models import Customer, Cart, CartItem, Order, OrderItem

load_dotenv()

OPERATOR_TG_ID = int(os.getenv("OPERATOR_TG_ID", "0") or 0)


# =========================
# КНОПКИ
# =========================

def age_keyboard():
    return InlineKeyboardMarkup([
        [
            InlineKeyboardButton("🔞 Мне 18+", callback_data="age_yes"),
            InlineKeyboardButton("❌ Мне нет 18", callback_data="age_no"),
        ]
    ])


def main_menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛍 Каталог", callback_data="catalog")],
        [InlineKeyboardButton("🛒 Корзина", callback_data="cart")],
    ])


def checkout_cancel_keyboard(back_cb: str = "cart"):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Отмена", callback_data="checkout_cancel")],
        [InlineKeyboardButton("⬅ Назад", callback_data=back_cb)],
    ])

def order_waiting_payment_keyboard(order_id: int):
    """Экран после создания заказа.
    Сейчас оплаты картой нет: пользователь подтверждает заказ, а оператор связывается с ним.
    """
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Подтвердить заказ", callback_data=f"order_confirm_{order_id}")],
        [InlineKeyboardButton("❌ Отменить заказ", callback_data=f"order_cancel_{order_id}")],
        [InlineKeyboardButton("📋 Главное меню", callback_data="back_main")],
    ])



# =========================
# УТИЛИТЫ (картинки/текст)
# =========================

def message_has_media(msg) -> bool:
    return bool(
        (getattr(msg, "photo", None))
        or (getattr(msg, "video", None))
        or (getattr(msg, "document", None))
        or (getattr(msg, "animation", None))
    )

async def safe_answer(query, text: str | None = None, show_alert: bool = False):
    """Безопасный answer: Telegram иногда ругается, если уже ответили на callback."""
    try:
        await query.answer(text=text, show_alert=show_alert)
    except Exception:
        pass



async def replace_with_text(query, text: str, reply_markup=None, parse_mode=None):
    """
    Если текущее сообщение медиа — удаляем и отправляем новое текстовое.
    Если текстовое — редактируем.
    parse_mode нужен для Markdown/HTML (например, в корзине).
    """
    msg = query.message

    if message_has_media(msg):
        new_msg = await msg.reply_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
        try:
            await msg.delete()
        except Exception:
            pass
        return new_msg

    try:
        edited = await query.edit_message_text(text=text, reply_markup=reply_markup, parse_mode=parse_mode)
        return edited
    except BadRequest:
        new_msg = await msg.reply_text(text, reply_markup=reply_markup, parse_mode=parse_mode)
        try:
            await msg.delete()
        except Exception:
            pass
        return new_msg


async def show_product_card(query, image_path: str | None, text: str, reply_markup):
    """
    Карточка товара:
    - если есть картинка → показываем фото + caption
    - если нет → просто текст
    """
    msg = query.message

    if not image_path:
        await replace_with_text(query, text, reply_markup=reply_markup)
        return

    # Если текущее сообщение уже медиа — меняем медиа
    if message_has_media(msg):
        try:
            with open(image_path, "rb") as f:
                media = InputMediaPhoto(media=f, caption=text)
                await query.edit_message_media(media=media, reply_markup=reply_markup)
            return
        except Exception:
            pass

    # Иначе отправляем новое фото и удаляем старое сообщение (чтобы чат был чистый)
    try:
        with open(image_path, "rb") as f:
            await msg.reply_photo(photo=f, caption=text, reply_markup=reply_markup)
    finally:
        try:
            await msg.delete()
        except Exception:
            pass


# =========================
# ДОСТУП К БД (async-friendly)
# =========================

@sync_to_async
def get_categories():
    return list(Category.objects.all())


@sync_to_async
def get_products_by_category(category_id: int):
    # Показываем только активные товары. Наличие (stock) покажем в интерфейсе.
    return list(Product.objects.filter(category_id=category_id, is_active=True))


@sync_to_async
def get_product(product_id: int):
    return Product.objects.get(id=product_id)


@sync_to_async
def get_product_image_path(product_id: int):
    product = Product.objects.get(id=product_id)
    img = product.images.first()  # related_name="images"
    if not img:
        return None
    return img.image.path


@sync_to_async
def add_to_cart(tg_id: int, product_id: int) -> tuple[bool, int, str]:
    """Добавить 1 шт в корзину с учётом остатка (Product.stock)."""
    customer, _ = Customer.objects.get_or_create(tg_id=tg_id)
    cart, _ = Cart.objects.get_or_create(customer=customer, defaults={"is_active": True})

    product = Product.objects.filter(id=product_id, is_active=True).first()
    if not product:
        return False, 0, "😵 Товар не найден или выключен."

    stock = getattr(product, "stock", 0)
    if stock <= 0:
        return False, 0, "⛔ Нет в наличии."

    item, created = CartItem.objects.get_or_create(
        cart=cart,
        product_id=product_id,
        defaults={"quantity": 1},
    )
    if created:
        return True, 1, "✅ Добавлено в корзину"

    # Уже есть в корзине — проверяем остаток
    if item.quantity >= stock:
        return False, item.quantity, f"⚠️ Больше нельзя. В наличии: {stock}"

    item.quantity += 1
    item.save(update_fields=["quantity"])
    return True, item.quantity, "✅ Добавлено в корзину"


@sync_to_async
def get_cart_view(tg_id: int):
    customer, _ = Customer.objects.get_or_create(tg_id=tg_id)
    cart, _ = Cart.objects.get_or_create(customer=customer, defaults={"is_active": True})

    items = list(cart.items.select_related("product").order_by("added_at"))
    total = sum(i.product.price_uzs * i.quantity for i in items)
    count_positions = len(items)
    count_units = sum(i.quantity for i in items)

    return items, total, count_positions, count_units


@sync_to_async
def clear_cart(tg_id: int):
    customer, _ = Customer.objects.get_or_create(tg_id=tg_id)
    cart, _ = Cart.objects.get_or_create(customer=customer, defaults={"is_active": True})
    cart.items.all().delete()


def _normalize_phone(raw: str) -> str | None:
    """Очень простая нормализация: оставляем цифры и ведущий +.
    Для Узбекистана обычно +998XXXXXXXXX (12-13 символов с +).
    """
    if not raw:
        return None
    s = raw.strip().replace(" ", "").replace("-", "").replace("(", "").replace(")", "")
    if s.startswith("00"):
        s = "+" + s[2:]
    if s.startswith("+"):
        digits = "+" + "".join(ch for ch in s[1:] if ch.isdigit())
    else:
        digits = "".join(ch for ch in s if ch.isdigit())
        # если ввели 998... без плюса
        if digits.startswith("998"):
            digits = "+" + digits

    # минимальная проверка
    only = digits[1:] if digits.startswith("+") else digits
    if len(only) < 9:
        return None
    return digits


@sync_to_async
def create_order_from_cart(tg_id: int, phone: str) -> tuple[bool, str, int | None]:
    """Создать заказ из текущей корзины, списать остатки, очистить корзину.

    ВАЖНО: делаем в транзакции и блокируем товары, чтобы не продать больше остатка.
    """
    customer, _ = Customer.objects.get_or_create(tg_id=tg_id)
    cart, _ = Cart.objects.get_or_create(customer=customer, defaults={"is_active": True})
    items = list(cart.items.select_related("product").all())
    if not items:
        return False, "🛒 Корзина пуста.", None

    with transaction.atomic():
        # блокируем товары
        product_ids = [it.product_id for it in items]
        products = {p.id: p for p in Product.objects.select_for_update().filter(id__in=product_ids)}

        # проверка остатков
        for it in items:
            p = products.get(it.product_id)
            if not p or not p.is_active:
                return False, f"😵 Товар «{it.product.name}» недоступен.", None
            stock = getattr(p, "stock", 0)
            if stock < it.quantity:
                return False, f"⚠️ Не хватает «{p.name}». В наличии: {stock}", None

        total = sum(it.product.price_uzs * it.quantity for it in items)

        order = Order.objects.create(
            customer=customer,
            phone=phone,
            total_uzs=total,
            status=Order.STATUS_WAITING_PAYMENT,
            waiting_payment_at=timezone.now(),
        )
        for it in items:
            p = products[it.product_id]
            OrderItem.objects.create(
                order=order,
                product=p,
                price_uzs=p.price_uzs,
                quantity=it.quantity,
            )
            # списываем остаток
            if hasattr(p, "stock"):
                p.stock = max(0, int(p.stock) - int(it.quantity))
                p.save(update_fields=["stock"])

        # чистим корзину
        cart.items.all().delete()

    return True, f"✅ Заказ #{order.id} создан!", order.id


@sync_to_async
def confirm_order_by_user(order_id: int, tg_id: int) -> tuple[bool, str]:
    """Пользователь подтверждает заказ. Оплаты картой нет — оператор свяжется сам.
    После подтверждения убираем из авто-отмены: переводим в STATUS_NEW и очищаем waiting_payment_at.
    """
    with transaction.atomic():
        order = Order.objects.select_for_update().select_related("customer").filter(id=order_id).first()
        if not order:
            return False, "Заказ не найден."
        if order.customer.tg_id != tg_id:
            return False, "Это не ваш заказ."
        if order.status == Order.STATUS_CANCELED:
            return False, "Заказ уже отменён."
        if order.status == Order.STATUS_PAID:
            return False, "Заказ уже оплачен."

        # если уже подтверждали — просто сообщим
        if order.status == Order.STATUS_NEW:
            return True, f"✅ Заказ #{order.id} уже подтверждён. Мы скоро свяжемся с вами."

        # подтверждаем: выводим из waiting_payment (чтобы авто-отмена не сработала)
        order.status = Order.STATUS_NEW
        # waiting_payment_at может быть, ставим null
        try:
            order.waiting_payment_at = None
            order.save(update_fields=["status", "waiting_payment_at"])
        except Exception:
            order.save(update_fields=["status"])

    return True, f"✅ Заказ #{order.id} подтверждён!\n\n📞 Мы свяжемся с вами в ближайшее время."


@sync_to_async
def _operator_order_payload(order_id: int) -> dict | None:
    order = (
        Order.objects
        .select_related("customer")
        .prefetch_related("items__product")
        .filter(id=order_id)
        .first()
    )
    if not order:
        return None
    items = []
    for it in order.items.all():
        name = it.product.name
        qty = it.quantity
        line_total = it.price_uzs * it.quantity
        items.append({"name": name, "qty": qty, "line_total": line_total})
    return {
        "id": order.id,
        "tg_id": order.customer.tg_id,
        "phone": order.phone,
        "total_uzs": order.total_uzs,
        "items": items,
        "status": order.status,
        "created_at": order.created_at,
    }


async def notify_operator_about_confirmed_order(context: ContextTypes.DEFAULT_TYPE, order_id: int, username: str | None = None) -> None:
    """Отправляет оператору сообщение о подтверждённом заказе (второе подтверждение)."""
    if not OPERATOR_TG_ID:
        return

    payload = await _operator_order_payload(order_id)
    if not payload:
        return

    uname = f"@{username}" if username else ""
    header = f"🛎 Подтверждён заказ #{payload['id']}"
    who = f"TG: {payload['tg_id']} {uname}".strip()
    phone = f"📞 {payload['phone']}"
    lines = [header, "", who, phone, "", "📦 Товары:"]
    for it in payload["items"]:
        lines.append(f"- {it['name']} x{it['qty']} = {it['line_total']} UZS")
    lines += ["", f"💰 Итого: {payload['total_uzs']} UZS"]
    text_msg = "\n".join(lines)

    try:
        await context.bot.send_message(chat_id=OPERATOR_TG_ID, text=text_msg)
    except Exception as e:
        # не ломаем пользовательский поток, но пишем в лог, чтобы понять причину
        try:
            print(f"[OPERATOR_NOTIFY_ERROR] chat_id={OPERATOR_TG_ID} order_id={order_id} error={e!r}")
        except Exception:
            pass
        return

@sync_to_async
def cancel_order_and_restore_stock(order_id: int, reason: str | None = None) -> tuple[bool, str]:
    """Отменяет заказ и возвращает остатки в Product.stock (если есть)."""
    with transaction.atomic():
        order = Order.objects.select_for_update().select_related("customer").filter(id=order_id).first()
        if not order:
            return False, "Заказ не найден."
        if order.status == Order.STATUS_PAID:
            return False, "Этот заказ уже оплачен."
        if order.status == Order.STATUS_CANCELED:
            return False, "Заказ уже отменён."

        # возвращаем остатки
        items = list(order.items.select_related("product").all())
        product_ids = [it.product_id for it in items]
        products = {p.id: p for p in Product.objects.select_for_update().filter(id__in=product_ids)}

        for it in items:
            p = products.get(it.product_id)
            if p and hasattr(p, "stock"):
                p.stock = int(p.stock) + int(it.quantity)
                p.save(update_fields=["stock"])

        order.status = Order.STATUS_CANCELED
        order.canceled_at = timezone.now()
        order.save(update_fields=["status", "canceled_at"])

    msg = "❌ Заказ отменён."
    if reason:
        msg += f"\n\nПричина: {reason}"
    return True, msg


@sync_to_async
def cancel_expired_waiting_orders(minutes: int = 15) -> list[tuple[int, int]]:
    """Отменяет просроченные waiting_payment заказы. Возвращает список (order_id, tg_id) для уведомления."""
    deadline = timezone.now() - timedelta(minutes=minutes)
    notified: list[tuple[int, int]] = []

    # берём кандидатов списком, затем отменяем по одному в транзакции
    order_ids = list(
        Order.objects.filter(
            status=Order.STATUS_WAITING_PAYMENT,
            waiting_payment_at__isnull=False,
            waiting_payment_at__lt=deadline,
        ).values_list("id", flat=True)
    )

    for oid in order_ids:
        with transaction.atomic():
            order = Order.objects.select_for_update().select_related("customer").filter(id=oid).first()
            if not order:
                continue
            if order.status != Order.STATUS_WAITING_PAYMENT:
                continue

            # вернуть остатки
            items = list(order.items.select_related("product").all())
            product_ids = [it.product_id for it in items]
            products = {p.id: p for p in Product.objects.select_for_update().filter(id__in=product_ids)}
            for it in items:
                p = products.get(it.product_id)
                if p and hasattr(p, "stock"):
                    p.stock = int(p.stock) + int(it.quantity)
                    p.save(update_fields=["stock"])

            order.status = Order.STATUS_CANCELED
            order.canceled_at = timezone.now()
            order.save(update_fields=["status", "canceled_at"])

            notified.append((order.id, order.customer.tg_id))

    return notified





@sync_to_async
def inc_cart_item(tg_id: int, item_id: int) -> tuple[bool, str]:
    """Увеличить количество позиции корзины на 1."""
    customer, _ = Customer.objects.get_or_create(tg_id=tg_id)
    cart, _ = Cart.objects.get_or_create(customer=customer, defaults={"is_active": True})

    item = cart.items.select_related("product").filter(id=item_id).first()
    if not item:
        return False, "Позиция не найдена."

    # Ограничение по остатку
    stock = getattr(item.product, "stock", 0)
    if stock <= 0:
        return False, "⛔ Нет в наличии"
    if item.quantity >= stock:
        return False, f"⚠️ Больше нельзя. В наличии: {stock}"

    item.quantity += 1
    item.save(update_fields=["quantity"])
    return True, "✅ Количество увеличено"


@sync_to_async
def dec_cart_item(tg_id: int, item_id: int) -> tuple[bool, str]:
    """Уменьшить количество позиции. Если станет 0 — удалить позицию."""
    customer, _ = Customer.objects.get_or_create(tg_id=tg_id)
    cart, _ = Cart.objects.get_or_create(customer=customer, defaults={"is_active": True})

    item = cart.items.select_related("product").filter(id=item_id).first()
    if not item:
        return False, "Позиция не найдена."

    if item.quantity <= 1:
        item.delete()
        return True, "🗑 Позиция удалена"
    item.quantity -= 1
    item.save(update_fields=["quantity"])
    return True, "✅ Количество уменьшено"


@sync_to_async
def remove_cart_item(tg_id: int, item_id: int) -> tuple[bool, str]:
    """Удалить позицию из корзины."""
    customer, _ = Customer.objects.get_or_create(tg_id=tg_id)
    cart, _ = Cart.objects.get_or_create(customer=customer, defaults={"is_active": True})

    item = cart.items.filter(id=item_id).first()
    if not item:
        return False, "Позиция не найдена."

    item.delete()
    return True, "🗑 Удалено"


# =========================
# РЕНДЕРЫ
# =========================

async def cart_badge_text(tg_id: int) -> str:
    items, total, count_positions, count_units = await get_cart_view(tg_id)
    if not items:
        return ""
    return f"🛒 В корзине: {count_positions} поз., {count_units} шт. • {total} UZS\n\n"


async def render_main_menu(query, tg_id: int):
    text = (await cart_badge_text(tg_id)) + "📋 Главное меню:"
    await replace_with_text(query, text, reply_markup=main_menu_keyboard())


async def render_cart(query, tg_id: int, back_cb: str = "back_main"):
    items, total, _, _ = await get_cart_view(tg_id)

    def uzs(x: int) -> str:
        return f"{x:,}".replace(",", " ")

    if not items:
        await replace_with_text(
            query,
            "🛒 Корзина пуста.\n\nДобавь что-нибудь интересненькое 😄",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🛍 Каталог", callback_data="catalog")],
                [InlineKeyboardButton("📋 Главное меню", callback_data="back_main")],
            ]),
        )
        return

    lines = ["🛒 Ваша корзина:\n"]
    for i, it in enumerate(items, start=1):
        line_total = it.product.price_uzs * it.quantity
        stock = getattr(it.product, "stock", 0)
        warn = " ⚠️" if stock > 0 and it.quantity > stock else ""
        lines.append(f"{i}. {it.product.name}")
        lines.append(f"   {uzs(it.product.price_uzs)} × {it.quantity} = {uzs(line_total)} UZS{warn}\n")

    text = "\n".join(lines) + f"\n💰 *Итого:* {uzs(total)} UZS"

    keyboard = []

    # Кнопки управления каждой позицией (➖ qty ➕ ❌)
    for it in items:
        stock = getattr(it.product, "stock", 0)
        inc_cb = f"cart_inc_{it.id}"
        if stock > 0 and it.quantity >= stock:
            inc_cb = f"noop_limit_{stock}"
        keyboard.append([
            InlineKeyboardButton("➖", callback_data=f"cart_dec_{it.id}"),
            InlineKeyboardButton(f"{it.quantity}", callback_data="noop"),
            InlineKeyboardButton("➕", callback_data=inc_cb),
            InlineKeyboardButton("❌", callback_data=f"cart_rm_{it.id}"),
        ])

    # Действия корзины (внизу)
    keyboard.append([InlineKeyboardButton("✅ Оформить заказ", callback_data="checkout")])
    keyboard.append([InlineKeyboardButton("🗑️ Очистить корзину", callback_data="cart_clear")])
    keyboard.append([InlineKeyboardButton("⬅ Назад", callback_data=back_cb)])
    keyboard.append([InlineKeyboardButton("🛍 Каталог", callback_data="catalog")])
    keyboard.append([InlineKeyboardButton("📋 Главное меню", callback_data="back_main")])

    await replace_with_text(
        query,
        text,
        reply_markup=InlineKeyboardMarkup(keyboard),
        parse_mode="Markdown",
    )


async def render_checkout_phone(query, context: ContextTypes.DEFAULT_TYPE, tg_id: int, back_cb: str):
    badge = await cart_badge_text(tg_id)
    text = (
        badge
        + "📞 *Оформление заказа*\n\n"
        + "Отправьте номер телефона для связи.\n"
        + "Пример: `+998901234567`\n\n"
        + "(Можно просто цифрами — я пойму 😉)"
    )
    msg = await replace_with_text(query, text, reply_markup=checkout_cancel_keyboard(back_cb), parse_mode="Markdown")
    if msg:
        context.user_data["checkout_msg_id"] = msg.message_id

    # ReplyKeyboard (кнопка "Отправить мой номер") нельзя поставить через edit_message.
    # Поэтому отправляем отдельное сообщение с клавиатурой контакта.
    try:
        chat_id = query.message.chat_id

        # микро-апгрейд: если такое сообщение с кнопкой уже было — удалим, чтобы не копить мусор
        old_kb_msg_id = context.user_data.pop("checkout_kb_msg_id", None)
        if old_kb_msg_id:
            try:
                await context.bot.delete_message(chat_id=chat_id, message_id=old_kb_msg_id)
            except Exception:
                pass
        kb = ReplyKeyboardMarkup(
            [[KeyboardButton("📱 Отправить мой номер", request_contact=True)]],
            resize_keyboard=True,
            one_time_keyboard=True,
        )
        kb_msg = await context.bot.send_message(
            chat_id=chat_id,
            text="📱 Отправь номер кнопкой ниже (или введи текстом) 👇",
            reply_markup=kb,
        )
        context.user_data["checkout_kb_msg_id"] = kb_msg.message_id
    except Exception:
        pass


async def _remove_reply_keyboard(context: ContextTypes.DEFAULT_TYPE, chat_id: int):
    """Убирает ReplyKeyboard, чтобы кнопка контакта не висела в чате после оформления/отмены."""
    try:
        m = await context.bot.send_message(chat_id=chat_id, text="✅", reply_markup=ReplyKeyboardRemove())
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=m.message_id)
        except Exception:
            pass
    except Exception:
        pass


async def render_checkout_confirm(query, context: ContextTypes.DEFAULT_TYPE, tg_id: int, phone: str, back_cb: str):
    items, total, count_positions, count_units = await get_cart_view(tg_id)
    if not items:
        await replace_with_text(query, "🛒 Корзина пуста.", reply_markup=main_menu_keyboard())
        return

    def uzs(x: int) -> str:
        return f"{x:,}".replace(",", " ")

    lines = ["✅ *Подтверждение заказа*", "", f"📞 Телефон: `{phone}`", "", "🛒 Корзина:"]
    for i, it in enumerate(items, start=1):
        lines.append(f"{i}. {it.product.name} — {uzs(it.product.price_uzs)} × {it.quantity} = {uzs(it.line_total)} UZS")
    lines.append("")
    lines.append(f"💰 *Итого:* {uzs(total)} UZS")
    lines.append(f"(Позиций: {count_positions}, штук: {count_units})")

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Подтвердить", callback_data="checkout_confirm")],
        [InlineKeyboardButton("✏️ Изменить телефон", callback_data="checkout")],
        [InlineKeyboardButton("❌ Отмена", callback_data="checkout_cancel")],
        [InlineKeyboardButton("⬅ Назад", callback_data=back_cb)],
    ])

    msg = await replace_with_text(query, "\n".join(lines), reply_markup=keyboard, parse_mode="Markdown")
    if msg:
        context.user_data["checkout_msg_id"] = msg.message_id


async def build_checkout_confirm_payload(tg_id: int, phone: str, back_cb: str):
    """Текст+клавиатура подтверждения (для редактирования сообщения без callback_query)."""
    items, total, count_positions, count_units = await get_cart_view(tg_id)
    if not items:
        return "🛒 Корзина пуста.", main_menu_keyboard(), None

    def uzs(x: int) -> str:
        return f"{x:,}".replace(",", " ")

    lines = ["✅ *Подтверждение заказа*", "", f"📞 Телефон: `{phone}`", "", "🛒 Корзина:"]
    for i, it in enumerate(items, start=1):
        lines.append(f"{i}. {it.product.name} — {uzs(it.product.price_uzs)} × {it.quantity} = {uzs(it.line_total)} UZS")
    lines.append("")
    lines.append(f"💰 *Итого:* {uzs(total)} UZS")
    lines.append(f"(Позиций: {count_positions}, штук: {count_units})")

    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Подтвердить", callback_data="checkout_confirm")],
        [InlineKeyboardButton("✏️ Изменить телефон", callback_data="checkout")],
        [InlineKeyboardButton("❌ Отмена", callback_data="checkout_cancel")],
        [InlineKeyboardButton("⬅ Назад", callback_data=back_cb)],
    ])

    return "\n".join(lines), keyboard, "Markdown"


# =========================
# ХЕНДЛЕРЫ
# =========================

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Добро пожаловать в adultshop 😈\n\nПодтверди возраст:",
        reply_markup=age_keyboard(),
    )


async def text_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Принимаем телефон во время оформления заказа."""
    if not update.message:
        return

    flow = context.user_data.get("flow")
    if flow != "checkout_phone":
        return

    tg_id = update.effective_user.id
    raw = update.message.text or ""
    phone = _normalize_phone(raw)
    if not phone:
        await update.message.reply_text("📞 Не похоже на номер. Пример: +998901234567")
        return

    context.user_data["checkout_phone"] = phone
    context.user_data["flow"] = "checkout_confirm"

    # пытаемся отредактировать то же сообщение (которое просило телефон)
    chat_id = update.effective_chat.id
    msg_id = context.user_data.get("checkout_msg_id")
    back_cb = context.user_data.get("cart_back", "back_main")
    text, kb, pm = await build_checkout_confirm_payload(tg_id, phone, back_cb=back_cb)

    if msg_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=text,
                reply_markup=kb,
                parse_mode=pm,
            )
        except Exception:
            await update.message.reply_text(text, reply_markup=kb, parse_mode=pm)
    else:
        await update.message.reply_text(text, reply_markup=kb, parse_mode=pm)

    # по возможности удалим сообщение с телефоном, чтобы чат был чище
    try:
        await update.message.delete()
    except Exception:
        pass

    # убираем ReplyKeyboard с кнопкой контакта
    await _remove_reply_keyboard(context, chat_id)

    # и по возможности удалим сообщение "Нажми кнопку ниже..."
    kb_msg_id = context.user_data.pop("checkout_kb_msg_id", None)
    if kb_msg_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=kb_msg_id)
        except Exception:
            pass


async def contact_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Принимаем номер телефона через кнопку Telegram 'Отправить мой номер'."""
    if not update.message or not update.message.contact:
        return

    flow = context.user_data.get("flow")
    if flow != "checkout_phone":
        return

    tg_id = update.effective_user.id
    phone = _normalize_phone(update.message.contact.phone_number or "")
    if not phone:
        await update.message.reply_text("📞 Не получилось прочитать номер. Пришли его текстом: +998901234567")
        return

    context.user_data["checkout_phone"] = phone
    context.user_data["flow"] = "checkout_confirm"

    chat_id = update.effective_chat.id
    msg_id = context.user_data.get("checkout_msg_id")
    back_cb = context.user_data.get("cart_back", "back_main")
    text, kb, pm = await build_checkout_confirm_payload(tg_id, phone, back_cb=back_cb)

    if msg_id:
        try:
            await context.bot.edit_message_text(
                chat_id=chat_id,
                message_id=msg_id,
                text=text,
                reply_markup=kb,
                parse_mode=pm,
            )
        except Exception:
            await update.message.reply_text(text, reply_markup=kb, parse_mode=pm)
    else:
        await update.message.reply_text(text, reply_markup=kb, parse_mode=pm)

    # удалим сообщение с контактом, чтобы чат был чище
    try:
        await update.message.delete()
    except Exception:
        pass

    # убираем ReplyKeyboard
    await _remove_reply_keyboard(context, chat_id)

    # удалим сообщение "Нажми кнопку ниже..."
    kb_msg_id = context.user_data.pop("checkout_kb_msg_id", None)
    if kb_msg_id:
        try:
            await context.bot.delete_message(chat_id=chat_id, message_id=kb_msg_id)
        except Exception:
            pass




async def auto_cancel_job(context: ContextTypes.DEFAULT_TYPE):
    """Каждую минуту отменяем заказы, которые 15 минут в waiting_payment."""
    expired = await cancel_expired_waiting_orders(minutes=15)
    if not expired:
        return
    for order_id, tg_id in expired:
        try:
            await context.bot.send_message(
                chat_id=tg_id,
                text=f"⏰ Заказ #{order_id} отменён: не подтверждён за 15 минут.\nОстатки возвращены на склад.",
                reply_markup=main_menu_keyboard(),
            )
        except Exception:
            pass


async def button_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    tg_id = query.from_user.id

    # 18+
    if query.data == "age_yes":
        await render_main_menu(query, tg_id)
        return

    if query.data == "age_no":
        await replace_with_text(query, "❌ Доступ запрещён.\n\nВозвращайся после 18 лет 😉")
        return

    # Главное меню
    if query.data == "back_main":
        await render_main_menu(query, tg_id)
        return

    # Каталог -> Категории
    if query.data == "catalog":
        categories = await get_categories()

        if not categories:
            badge = await cart_badge_text(tg_id)
            # Корзина внизу перед Назад (даже если категорий нет)
            await replace_with_text(
                query,
                badge + "🏷️🏷️ Категории пока не добавлены в админке.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🛒 Открыть корзину", callback_data="cart")],
                    [InlineKeyboardButton("⬅ Назад", callback_data="back_main")],
                ]),
            )
            return

        badge = await cart_badge_text(tg_id)

        keyboard = []
        # СНАЧАЛА категории
        for cat in categories:
            keyboard.append([InlineKeyboardButton(cat.name, callback_data=f"cat_{cat.id}")])

        # ПОТОМ корзина (внизу)
        keyboard.append([InlineKeyboardButton("🛒 Открыть корзину", callback_data="cart")])
        # И только потом назад
        keyboard.append([InlineKeyboardButton("⬅ Назад", callback_data="back_main")])

        await replace_with_text(
            query,
            badge + "🏷️🏷️ Выберите категорию:",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return

    # Категория -> Товары
    if query.data.startswith("cat_"):
        category_id = int(query.data.split("_", 1)[1])
        products = await get_products_by_category(category_id)

        badge = await cart_badge_text(tg_id)

        if not products:
            await replace_with_text(
                query,
                badge + "🏷️🏷️ В этой категории пока нет товаров.",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🛒 Открыть корзину", callback_data="cart")],
                    [InlineKeyboardButton("⬅ Назад к категориям", callback_data="catalog")],
                ]),
            )
            return

        keyboard = []
        # СНАЧАЛА товары
        for p in products:
            stock = getattr(p, "stock", 0)
            stock_badge = "✅" if stock > 0 else "⛔"
            keyboard.append([
                InlineKeyboardButton(
                    f"{stock_badge} {p.name} — {p.price_uzs} UZS",
                    callback_data=f"prod_{p.id}",
                )
            ])

        # ПОТОМ корзина (внизу)
        keyboard.append([InlineKeyboardButton("🛒 Открыть корзину", callback_data="cart")])
        # И только потом назад
        keyboard.append([InlineKeyboardButton("⬅ Назад к категориям", callback_data="catalog")])

        await replace_with_text(
            query,
            badge + "🏷️ Выберите товар:",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )
        return

    # Товар -> карточка товара
    if query.data.startswith("prod_"):
        product_id = int(query.data.split("_", 1)[1])

        try:
            product = await get_product(product_id)
        except Product.DoesNotExist:
            badge = await cart_badge_text(tg_id)
            await replace_with_text(
                query,
                badge + "😵 Товар не найден (возможно, удалён).",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🛒 Открыть корзину", callback_data="cart")],
                    [InlineKeyboardButton("⬅ Назад к категориям", callback_data="catalog")],
                ]),
            )
            return

        description = (product.description or "").strip() or "Описание появится чуть позже 😉"
        badge = await cart_badge_text(tg_id)

        stock = getattr(product, "stock", 0)
        stock_line = f"📦 В наличии: {stock} шт." if stock > 0 else "⛔ Нет в наличии"

        text = (
            badge
            + f"🏷️ {product.name}\n\n"
            + f"{description}\n\n"
            + f"💰 Цена: {product.price_uzs} UZS\n"
            + f"{stock_line}"
        )

        # Здесь корзина логично внутри карточки — отдельной кнопкой
        add_cb = f"add_{product.id}" if stock > 0 else "noop_outofstock"
        keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton("➕ Добавить в корзину", callback_data=add_cb)],
            [InlineKeyboardButton("🛒 Открыть корзину", callback_data=f"cart_from_prod_{product.id}")],
            [InlineKeyboardButton("⬅ Назад к товарам", callback_data=f"cat_{product.category_id}")],
            [InlineKeyboardButton("📋 Главное меню", callback_data="back_main")],
        ])

        image_path = await get_product_image_path(product.id)
        await show_product_card(query, image_path, text, keyboard)
        return

    # Корзина (обычно)
    if query.data == "cart":
        context.user_data["cart_back"] = "back_main"
        back_cb = context.user_data.get("cart_back", "back_main")
        await render_cart(query, tg_id, back_cb=back_cb)
        return

    # Корзина (из карточки товара — чтобы "назад" вернул на товар)
    if query.data.startswith("cart_from_prod_"):
        prod_id = int(query.data.split("_", 3)[3])
        back_cb = f"prod_{prod_id}"
        context.user_data["cart_back"] = back_cb
        await render_cart(query, tg_id, back_cb=back_cb)
        return

    # =========================
    # Оформление заказа
    # =========================

    if query.data == "checkout":
        # стартуем оформление: просим телефон
        items, _, _, _ = await get_cart_view(tg_id)
        if not items:
            await safe_answer(query, "🛒 Корзина пуста", show_alert=False)
            await render_cart(query, tg_id, back_cb=context.user_data.get("cart_back", "back_main"))
            return
        back_cb = context.user_data.get("cart_back", "back_main")
        context.user_data["flow"] = "checkout_phone"
        await render_checkout_phone(query, context, tg_id, back_cb=back_cb)
        await safe_answer(query)
        return

    if query.data == "checkout_cancel":
        # отмена оформления
        context.user_data.pop("flow", None)
        context.user_data.pop("checkout_phone", None)
        back_cb = context.user_data.get("cart_back", "back_main")
        await render_cart(query, tg_id, back_cb=back_cb)
        await safe_answer(query, "Ок, отменил 👍", show_alert=False)

        # убираем ReplyKeyboard и чистим сообщение с кнопкой контакта
        try:
            await _remove_reply_keyboard(context, query.message.chat_id)
        except Exception:
            pass
        kb_msg_id = context.user_data.pop("checkout_kb_msg_id", None)
        if kb_msg_id:
            try:
                await context.bot.delete_message(chat_id=query.message.chat_id, message_id=kb_msg_id)
            except Exception:
                pass
        return

    if query.data == "checkout_confirm":
        phone = context.user_data.get("checkout_phone")
        if not phone:
            # если вдруг потеряли состояние
            back_cb = context.user_data.get("cart_back", "back_main")
            context.user_data["flow"] = "checkout_phone"
            await render_checkout_phone(query, context, tg_id, back_cb=back_cb)
            await safe_answer(query, "Нужен телефон 📞", show_alert=False)
            return

        ok, msg, order_id = await create_order_from_cart(tg_id, phone)
        context.user_data.pop("flow", None)
        # phone оставим (можно переиспользовать в будущем)

        if ok:
            await replace_with_text(
                query,
                msg
                + "\n\n📦 *Ваш заказ сформирован.*\n"
                + "⏳ У вас есть *15 минут* на подтверждение.\n"
                + "Если заказ не будет подтверждён, он отменится автоматически.\n\n"
                + "Нажмите «Подтвердить заказ», и наш оператор свяжется с вами.",
                reply_markup=order_waiting_payment_keyboard(order_id),
                parse_mode="Markdown",
            )
        else:
            back_cb = context.user_data.get("cart_back", "back_main")
            await replace_with_text(query, msg, reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🛒 Вернуться в корзину", callback_data="cart")],
                [InlineKeyboardButton("⬅ Назад", callback_data=back_cb)],
            ]))

        await safe_answer(query)

        # на всякий случай уберём ReplyKeyboard
        try:
            await _remove_reply_keyboard(context, query.message.chat_id)
        except Exception:
            pass
        kb_msg_id = context.user_data.pop("checkout_kb_msg_id", None)
        if kb_msg_id:
            try:
                await context.bot.delete_message(chat_id=query.message.chat_id, message_id=kb_msg_id)
            except Exception:
                pass
        return


    
    # =========================
    # Оплата / отмена заказа (подготовка под Click/Payme)
    # =========================

    # Подтверждение заказа (без оплаты картой)
    # =========================

    if query.data.startswith("order_confirm_"):
        order_id = int(query.data.split("_", 2)[2])
        okc, msgc = await confirm_order_by_user(order_id, tg_id)
        if okc:
            # уведомляем оператора только при первом финальном подтверждении
            if "уже подтверждён" not in msgc:
                await notify_operator_about_confirmed_order(context, order_id, username=update.effective_user.username if update and update.effective_user else None)
            await replace_with_text(
                query,
                msgc,
                reply_markup=main_menu_keyboard(),
            )
        else:
            await safe_answer(query, msgc, show_alert=False)
        return

    if query.data.startswith("order_cancel_"):
        order_id = int(query.data.split("_", 2)[2])
        ok2, msg2 = await cancel_order_and_restore_stock(order_id, reason="Отменено пользователем")
        if ok2:
            await replace_with_text(query, msg2, reply_markup=main_menu_keyboard())
        else:
            await safe_answer(query, msg2, show_alert=False)
        return

# noop (кнопка-счетчик, чтобы не было "часиков")
    if query.data == "noop":
        await safe_answer(query)
        return

    # попытка добавить товар, когда stock=0
    if query.data == "noop_outofstock":
        await safe_answer(query, "⛔ Нет в наличии", show_alert=False)
        return

    # попытка увеличить выше остатка (noop_limit_5)
    if query.data.startswith("noop_limit_"):
        try:
            stock = int(query.data.split("_", 2)[2])
        except Exception:
            stock = None
        text = f"⚠️ Больше нельзя. В наличии: {stock}" if stock is not None else "⚠️ Больше нельзя"
        await safe_answer(query, text, show_alert=False)
        return

    # ➕ увеличить количество
    if query.data.startswith("cart_inc_"):
        item_id = int(query.data.split("_", 2)[2])
        ok, msg = await inc_cart_item(tg_id, item_id)
        # обновляем корзину (идеально: редактируем то же сообщение)
        back_cb = context.user_data.get("cart_back", "back_main")
        await render_cart(query, tg_id, back_cb=back_cb)
        await safe_answer(query, msg, show_alert=False)
        return

    # ➖ уменьшить количество
    if query.data.startswith("cart_dec_"):
        item_id = int(query.data.split("_", 2)[2])
        ok, msg = await dec_cart_item(tg_id, item_id)
        back_cb = context.user_data.get("cart_back", "back_main")
        await render_cart(query, tg_id, back_cb=back_cb)
        await safe_answer(query, msg, show_alert=False)
        return

    # ❌ удалить позицию
    if query.data.startswith("cart_rm_"):
        item_id = int(query.data.split("_", 2)[2])
        ok, msg = await remove_cart_item(tg_id, item_id)
        await render_cart(query, tg_id, back_cb="back_main")
        await safe_answer(query, msg, show_alert=False)
        return


    # Очистить корзину
    if query.data == "cart_clear":
        await clear_cart(tg_id)
        await replace_with_text(query, "🛒 Корзина очищена.", reply_markup=main_menu_keyboard())
        return

    # Добавить в корзину
    if query.data.startswith("add_"):
        product_id = int(query.data.split("_", 1)[1])

        ok, qty, msg = await add_to_cart(tg_id, product_id)

        # Уведомление (toast) — не засоряет чат
        if ok:
            try:
                product = await get_product(product_id)
                await safe_answer(query, f"✅ «{product.name}» добавлен в корзину (теперь {qty} шт.)", show_alert=False)
            except Exception:
                await safe_answer(query, f"✅ Товар добавлен в корзину (теперь {qty} шт.)", show_alert=False)
        else:
            await safe_answer(query, msg, show_alert=False)
            return

        # И сразу открываем корзину (чтобы не делать 3 перехода)
        back_cb = f"prod_{product_id}"
        context.user_data["cart_back"] = back_cb
        await render_cart(query, tg_id, back_cb=back_cb)
        return


class Command(BaseCommand):
    help = "Run Telegram bot"

    def handle(self, *args, **kwargs):
        token = os.getenv("TELEGRAM_BOT_TOKEN")
        if not token:
            self.stderr.write("❌ TELEGRAM_BOT_TOKEN не найден")
            return

        app = ApplicationBuilder().token(token).build()
        # авто-отмена заказов: каждые 60 сек проверяем waiting_payment старше 15 минут
        try:
            app.job_queue.run_repeating(auto_cancel_job, interval=60, first=30)
        except Exception:
            pass

        app.add_handler(CommandHandler("start", start))
        app.add_handler(MessageHandler(filters.CONTACT, contact_handler))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_handler))
        app.add_handler(CallbackQueryHandler(button_handler))

        self.stdout.write("🚀 Бот запущен...")
        app.run_polling()