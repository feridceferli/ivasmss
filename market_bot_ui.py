"""Telegram menus for private service publication and manual bank transfer receipts."""
import asyncio
import html
import re
from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CommandHandler, CallbackQueryHandler, MessageHandler, filters, ApplicationHandlerStop
from manual_topups import TopupError, parse_amount_cents


class MarketBotUI:
    def __init__(self, *, catalog, topups, backup, is_admin, is_banned,
                 services, user, load_users, save_users, quote, admins):
        self.catalog = catalog
        self.topups = topups
        self.backup = backup
        self.is_admin = is_admin
        self.is_banned = is_banned
        self.services = services
        self.user = user
        self.load_users = load_users
        self.save_users = save_users
        self.quote = quote
        self.admins = admins
        self._review_lock = asyncio.Lock()

    def register(self, app):
        app.add_handler(CommandHandler("topup", self.topup_command))
        app.add_handler(CommandHandler("setcard", self.setcard_command))
        app.add_handler(CommandHandler("setm10", self.setm10_command))
        app.add_handler(CallbackQueryHandler(self.topup_method, pattern=r"^topup:method:(card|m10)$"))
        app.add_handler(CommandHandler("setcontact", self.setcontact_command))
        app.add_handler(CommandHandler("topups", self.topups_command))
        app.add_handler(CommandHandler("market_admin", self.admin_services))
        app.add_handler(CallbackQueryHandler(
            self.callback, pattern=r"^(?:market:(?:page|service|rp|range):\d+|topup:review:(?:yes|no):[0-9a-f]{16})$"))
        # Group -1 can stop only the active top-up state, leaving all other
        # text messages for the original bot handlers in group 0.
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND,
                                       self.topup_amount_text), group=-1)
        app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL,
                                       self.topup_receipt), group=-1)

    @staticmethod
    def private(update):
        return bool(update.effective_chat and update.effective_chat.type == "private")

    async def topup_command(self, update, context, method=None, cents=None):
        uid = update.effective_user.id
        if not self.private(update) or self.is_banned(uid):
            await update.effective_message.reply_text("🔒 Bu funksiya şəxsi çatda açılır.")
            return
        details = self.topups.details()
        context.user_data.pop("manual_topup_stage", None)
        context.user_data.pop("manual_topup_cents", None)
        context.user_data.pop("manual_topup_method", None)
        if method in ("card", "m10") and details.get(method) and type(cents) is int and 100 <= cents <= 1_000_000:
            context.user_data["manual_topup_stage"] = "receipt"
            context.user_data["manual_topup_method"] = method
            context.user_data["manual_topup_cents"] = cents
            await update.effective_message.reply_text(f"💰 {cents / 100:.2f} AZN · {method}\n📷 Sadəcə ödəniş çekini şəkil və ya PDF kimi göndərin.\nLəğv üçün: CANCEL")
            return
        if method in ("card", "m10") and details.get(method):
            await self.show_topup_method(update.effective_message, context, method, details[method])
            return
        buttons = [[InlineKeyboardButton("💳 Kart", callback_data="topup:method:card"),
                    InlineKeyboardButton("📱 m10", callback_data="topup:method:m10")]]
        if details["contact"]:
            buttons.append([InlineKeyboardButton("💬 Adminlə əlaqə", url=details["contact"])])
        await update.effective_message.reply_text(
            "💳 Balans artırma — ödəniş üsulunu seçin:",
            reply_markup=InlineKeyboardMarkup(buttons))

    async def topup_method(self, update, context):
        query = update.callback_query
        await query.answer()
        if not self.private(update) or self.is_banned(update.effective_user.id):
            return
        method = query.data.rsplit(":", 1)[1]
        details = self.topups.details()
        number = details.get(method)
        if not number:
            await query.message.reply_text("⚠️ Bu ödəniş üsulu hələ aktiv deyil. Digər üsulu seçin.")
            return
        await self.show_topup_method(query.message, context, method, number)

    async def show_topup_method(self, message, context, method, number):
        context.user_data["manual_topup_stage"] = "amount"
        context.user_data["manual_topup_method"] = method
        context.user_data.pop("manual_topup_cents", None)
        label = "Kart" if method == "card" else "m10"
        await message.reply_text(
            f"💳 <b>{label} ilə ödəniş</b>\n\n"
            f"Köçürmə nömrəsi: <code>{html.escape(number)}</code>\n\n"
            "Köçürdüyünüz AZN məbləğini yazın (məsələn: 5.00).\n"
            "Sonra çeki şəkil və ya PDF kimi göndərin.\n"
            "Balans admin təsdiqindən sonra artırılacaq.\n"
            "Ləğv üçün: CANCEL", parse_mode="HTML")

    async def setm10_command(self, update, context):
        if not self.private(update) or not self.is_admin(update.effective_user.id):
            return
        if not self.backup.ready:
            await update.effective_message.reply_text("⚠️ GitHub ehtiyat nüsxəsi hazır deyil.")
            return
        try:
            self.topups.set_m10(" ".join(context.args))
        except TopupError as exc:
            await update.effective_message.reply_text("❌ " + str(exc))
            return
        await update.effective_message.reply_text("✅ m10 nömrəsi saxlanıldı. /topup ilə yoxlayın.")

    async def setcard_command(self, update, context):
        if not self.private(update) or not self.is_admin(update.effective_user.id):
            return
        if not self.backup.ready:
            await update.effective_message.reply_text("⚠️ GitHub ehtiyat nüsxəsi hazır deyil.")
            return
        try:
            self.topups.set_card(" ".join(context.args))
        except TopupError as exc:
            await update.effective_message.reply_text("❌ " + str(exc) + "\nİstifadə: /setcard 4169 0000 0000 0000")
            return
        await update.effective_message.reply_text("✅ Kart nömrəsi saxlanıldı. /topup ilə yoxlayın.")

    async def setcontact_command(self, update, context):
        if not self.private(update) or not self.is_admin(update.effective_user.id):
            return
        if not self.backup.ready:
            await update.effective_message.reply_text("⚠️ GitHub ehtiyat nüsxəsi hazır deyil.")
            return
        try:
            self.topups.set_contact(" ".join(context.args))
        except TopupError as exc:
            await update.effective_message.reply_text("❌ " + str(exc))
            return
        await update.effective_message.reply_text("✅ Admin əlaqəsi yadda saxlanıldı.")

    async def topup_amount_text(self, update, context):
        stage = context.user_data.get("manual_topup_stage")
        if not stage:
            return
        text = (update.message.text or "").strip()
        if text.upper() in ("CANCEL", "❌ CANCEL"):
            context.user_data.pop("manual_topup_stage", None)
            context.user_data.pop("manual_topup_cents", None)
            await update.message.reply_text("❌ Balans artırma müraciəti ləğv edildi.")
            raise ApplicationHandlerStop
        if stage == "amount":
            try:
                cents = parse_amount_cents(text)
            except TopupError as exc:
                await update.message.reply_text("❌ " + str(exc))
                raise ApplicationHandlerStop
            context.user_data["manual_topup_stage"] = "receipt"
            context.user_data["manual_topup_cents"] = cents
            await update.message.reply_text(
                f"💰 {cents / 100:.2f} AZN qeyd edildi.\n"
                "📷 Bank çekini şəkil kimi və ya PDF faylı olaraq göndərin.")
            raise ApplicationHandlerStop
        await update.message.reply_text("📷 Çekin şəklini və ya PDF-ni göndərin, yaxud CANCEL yazın.")
        raise ApplicationHandlerStop

    async def topup_receipt(self, update, context):
        if context.user_data.get("manual_topup_stage") != "receipt":
            return
        message = update.effective_message
        uid = update.effective_user.id
        if not self.private(update) or self.is_banned(uid):
            raise ApplicationHandlerStop
        if not self.backup.ready:
            await message.reply_text("⚠️ Məlumat bazası hələ bərpa edilməyib. Sonra yenidən yoxlayın.")
            raise ApplicationHandlerStop
        if message.photo:
            media = message.photo[-1]
            kind = "photo"
        elif (message.document and message.document.mime_type in
              ("image/jpeg", "image/png", "application/pdf")):
            media = message.document
            kind = "document"
        else:
            await message.reply_text("❌ Yalnız JPG/PNG şəkil və PDF çek qəbul edilir.")
            raise ApplicationHandlerStop
        if media.file_size and media.file_size > 5 * 1024 * 1024:
            await message.reply_text("❌ Çek 5 MB-dan böyük ola bilməz.")
            raise ApplicationHandlerStop
        try:
            ident = self.topups.submit(uid, context.user_data["manual_topup_cents"],
                                       media.file_id, kind, context.user_data.get("manual_topup_method", "card"))
        except TopupError as exc:
            await message.reply_text("❌ " + str(exc))
            raise ApplicationHandlerStop
        context.user_data.pop("manual_topup_stage", None)
        context.user_data.pop("manual_topup_cents", None)
        context.user_data.pop("manual_topup_method", None)
        notified = await self.notify_admins(context.bot, ident)
        if notified:
            await message.reply_text(
                f"✅ Çek qəbul edildi (#{ident}) və {notified} adminə göndərildi. "
                "Admin təsdiqləyənədək balansa pul əlavə edilmir.")
        else:
            await message.reply_text(
                f"⚠️ Çek saxlanıldı (#{ident}), lakin adminə Telegram bildirişi "
                "çatmadı. Sorğu silinməyib; admin /topups əmri ilə çeki görə bilər. "
                "Adminlə əlaqə saxlayın.")
        raise ApplicationHandlerStop

    async def notify_admins(self, bot, ident, admin_ids=None):
        row = self.topups.get(ident)
        if not row:
            return 0
        caption = (f"💳 Yeni balans müraciəti #{ident}\n"
                   f"👤 Telegram ID: {row['uid']}\n"
                   f"💰 {row['cents']/100:.2f} AZN\n"
                   f"Ödəniş üsulu: {row.get('method', 'card')}\n"
                   "Köçürməni bank hesabında yoxladıqdan sonra qərar verin.")
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("✅ Təsdiq", callback_data=f"topup:review:yes:{ident}"),
            InlineKeyboardButton("❌ Rədd", callback_data=f"topup:review:no:{ident}"),
        ]])
        delivered = 0
        targets = self.admins if admin_ids is None else admin_ids
        for admin_id in dict.fromkeys(int(value) for value in targets):
            try:
                if row["kind"] == "photo":
                    await bot.send_photo(chat_id=admin_id, photo=row["file_id"],
                                         caption=caption, reply_markup=keyboard)
                else:
                    await bot.send_document(chat_id=admin_id, document=row["file_id"],
                                            caption=caption, reply_markup=keyboard)
                delivered += 1
            except Exception as exc:
                # Persist the request even when an admin has not started or has blocked the bot.
                print(f"[topup] admin {admin_id} notification failed: "
                      f"{type(exc).__name__}: {exc}", flush=True)
        return delivered

    async def topups_command(self, update, context):
        if not self.private(update) or not self.is_admin(update.effective_user.id):
            return
        records = self.topups.pending()
        if not records:
            await update.effective_message.reply_text("✅ Gözləyən çek yoxdur.")
            return
        await update.effective_message.reply_text(f"💳 Gözləyən çeklər: {len(records)}. Son 10 göstərilir.")
        delivered = 0
        for ident, _ in records[-10:]:
            delivered += await self.notify_admins(context.bot, ident, [update.effective_user.id])
        if not delivered:
            await update.effective_message.reply_text(
                "⚠️ Çekləri göndərmək alınmadı. Render loglarında [topup] xətasını yoxlayın.")

    async def admin_services(self, update, context, page=0):
        if not self.private(update) or not self.is_admin(update.effective_user.id):
            return
        live = await self.services()
        entries = sorted(live)
        context.user_data["_market_service_keys"] = entries
        page = max(0, min(page, (len(entries) - 1) // 15 if entries else 0))
        rows = []
        for i in range(page * 15, min(len(entries), (page + 1) * 15)):
            name = entries[i]
            count = len(live[name])
            published = len(self.catalog.public({name: live[name]}).get(name, []))
            rows.append([InlineKeyboardButton(
                f"{name.upper()} · {published}/{count} aktiv range",
                callback_data=f"market:service:{i}")])
        nav = []
        if page > 0:
            nav.append(InlineKeyboardButton("◀️", callback_data=f"market:page:{page - 1}"))
        if (page + 1) * 15 < len(entries):
            nav.append(InlineKeyboardButton("▶️", callback_data=f"market:page:{page + 1}"))
        if nav:
            rows.append(nav)
        await update.effective_message.reply_text(
            "🔐 Admin: iVASMS xidmətlərini və range-ləri seçin.\n"
            "Yalnız aktiv etdiyiniz range-lər istifadəçiyə göstərilir.\n"
            "API siyahısı anlıq stok sayına zəmanət vermir.",
            reply_markup=InlineKeyboardMarkup(rows) if rows else None,
        )

    async def range_menu(self, query, context, page=0):
        service = context.user_data.get("_market_selected_service")
        upstream = await self.services()
        ranges = sorted(set(str(r) for r in upstream.get(service, [])))
        context.user_data["_market_range_keys"] = ranges
        page = max(0, min(page, (len(ranges) - 1) // 15 if ranges else 0))
        rows = []
        for i in range(page * 15, min(len(ranges), (page + 1) * 15)):
            rid = ranges[i]
            active = self.catalog.allowed(service, rid)
            try:
                quote = self.quote(rid)
                price = f"{quote['price']} AZN"
            except ValueError:
                price = "qiymət təyin edilməyib"
            rows.append([InlineKeyboardButton(
                ("✅" if active else "⚪") + f" {rid} · {price}",
                callback_data=f"market:range:{i}")])
        nav = []
        if page:
            nav.append(InlineKeyboardButton("◀️", callback_data=f"market:rp:{page - 1}"))
        if (page + 1) * 15 < len(ranges):
            nav.append(InlineKeyboardButton("▶️", callback_data=f"market:rp:{page + 1}"))
        if nav:
            rows.append(nav)
        await query.message.reply_text(
            "⚙️ " + html.escape(str(service or "Xidmət")) + " üçün aktiv range seçimi.\n"
            "✅ = istifadəçilərə açıq. Qiymətlər mövcud admin qiymət ayarlarından alınır.",
            reply_markup=InlineKeyboardMarkup(rows) if rows else None)

    async def callback(self, update, context):
        query = update.callback_query
        await query.answer()
        uid = update.effective_user.id
        if not self.private(update) or not self.is_admin(uid):
            await query.message.reply_text("⛔ Yalnız admin.")
            return
        data = query.data
        if data.startswith("topup:review:"):
            if not self.backup.ready:
                await query.message.reply_text("⚠️ Şəxsi məlumat arxivi hazır deyil.")
                return
            _, _, decision, ident = data.split(":")
            async with self._review_lock:
                try:
                    result = self.topups.review(ident, decision == "yes",
                                                self.load_users, self.save_users)
                except TopupError as exc:
                    await query.message.reply_text("⚠️ " + str(exc))
                    return
            await query.message.reply_text(
                f"✅ #{ident} — {result['status']}. "
                f"İstifadəçi: {result['uid']} · {result['cents']/100:.2f} AZN.")
            try:
                await context.bot.send_message(
                    int(result["uid"]),
                    (f"✅ {result['cents']/100:.2f} AZN balansınıza əlavə edildi."
                     if result["status"] == "approved"
                     else "❌ Balans artırma çekiniz təsdiqlənmədi. Adminlə əlaqə saxlayın."))
            except Exception:
                pass
            return
        if data.startswith("market:page:"):
            await self.admin_services(update, context, int(data.rsplit(":", 1)[1]))
            return
        if data.startswith("market:service:"):
            choices = context.user_data.get("_market_service_keys", [])
            index = int(data.rsplit(":", 1)[1])
            if not 0 <= index < len(choices):
                await query.message.reply_text("Siyahını /market_admin ilə yeniləyin.")
                return
            context.user_data["_market_selected_service"] = choices[index]
            await self.range_menu(query, context)
            return
        if data.startswith("market:rp:"):
            await self.range_menu(query, context, int(data.rsplit(":", 1)[1]))
            return
        if data.startswith("market:range:"):
            if not self.backup.ready:
                await query.message.reply_text("⚠️ Şəxsi məlumat arxivi hazır deyil.")
                return
            service = context.user_data.get("_market_selected_service")
            keys = context.user_data.get("_market_range_keys", [])
            index = int(data.rsplit(":", 1)[1])
            if not 0 <= index < len(keys):
                await query.message.reply_text("Range siyahısını yeniləyin.")
                return
            try:
                enabled = self.catalog.toggle(service, keys[index], await self.services())
            except ValueError:
                await query.message.reply_text("Range artıq provayder siyahısında deyil.")
                return
            await query.message.reply_text(
                ("✅ Aktiv edildi: " if enabled else "🔒 Bağlandı: ") +
                f"{service} / {keys[index]}")
