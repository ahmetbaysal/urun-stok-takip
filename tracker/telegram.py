"""Telegram Bot bildirim modülü.

Kullanıcının isteği doğrultusunda:
- Gereksiz kalabalık içermeyen, ürün adı, fiyatı, mağazası (varsa taksit bilgisi) ve
  doğrudan satın alma linkinden oluşan TEK, SADE bir mesaj gönderir.
- Yeni kurulan botlarda Chat ID'yi tek komutla bulmak için `--get-chat-id` yardımcısını içerir.
"""

from __future__ import annotations

import html
import json
import os
from typing import Optional, Tuple
import urllib.error
import urllib.request

from .models import Offer, format_price_tl


def format_single_clean_alert(offer: Offer, reason: str = "") -> str:
    """Ürün adı, fiyatı, mağazası ve linkini içeren tek, sade Telegram mesajı üretir."""
    lines = [
        f"🟢 <b>{html.escape(offer.product_name)}</b>",
        f"💰 Fiyat: <b>{html.escape(format_price_tl(offer.price_tl))}</b>",
        f"🏪 Mağaza: {html.escape(offer.seller)}",
    ]
    if offer.installment_note:
        lines.append(f"💳 Taksit: {html.escape(offer.installment_note)}")
    if reason and reason != "Stoğa girdi":
        lines.append(f"🎯 Koşul: {html.escape(reason)}")
    if offer.verified_by_model:
        lines.append(f"🤖 Doğrulama: {html.escape(offer.verified_by_model)} ✓")
    lines.append(f"🔗 {html.escape(offer.url)}")
    return "\n".join(lines)


def resolve_latest_chat_id(token: str) -> Optional[str]:
    """TELEGRAM_CHAT_ID girilmemişse bota gelen son '/start' mesajından Chat ID'yi otomatik çeker."""
    api_url = f"https://api.telegram.org/bot{token}/getUpdates"
    try:
        with urllib.request.urlopen(api_url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        for upd in reversed(data.get("result") or []):
            msg = upd.get("message") or upd.get("channel_post") or upd.get("my_chat_member") or {}
            chat = msg.get("chat") or {}
            cid = chat.get("id")
            if cid is not None:
                return str(cid)
    except Exception:
        return None
    return None


def send_telegram_message(
    text: str,
    bot_token: Optional[str] = None,
    chat_id: Optional[str] = None,
) -> Tuple[bool, str]:
    """Telegram Bot API üzerinden HTML formatlı sade bildirim gönderir."""
    token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    target_chat = (chat_id or os.getenv("TELEGRAM_CHAT_ID") or "").strip()

    if not token:
        return False, "TELEGRAM_BOT_TOKEN tanımlı değil (bildirim atlandı)."

    if not target_chat:
        auto_cid = resolve_latest_chat_id(token)
        if auto_cid:
            print(f"AUTO_DISCOVERED_CHAT_ID={auto_cid}")
            target_chat = auto_cid
        else:
            return (
                False,
                "TELEGRAM_CHAT_ID bulunamadı ve bota henüz mesaj atılmamış. Telegram'da yeni botunuzu açıp '/start' yazın.",
            )

    api_url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps(
        {
            "chat_id": target_chat,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }
    ).encode("utf-8")

    req = urllib.request.Request(
        api_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="ignore"))
            if body.get("ok"):
                return True, "Telegram bildirimi gönderildi."
            return False, f"Telegram API yanıtı: {body}"
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="ignore")
        return False, f"Telegram HTTP {exc.code}: {err_body}"
    except Exception as exc:
        return False, f"Telegram bağlantı hatası: {exc}"


def discover_chat_id(bot_token: Optional[str] = None) -> Tuple[bool, str]:
    """Bota '/start' veya mesaj gönderildikten sonra getUpdates üzerinden Chat ID'yi otomatik bulur."""
    token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        return False, "Lütfen önce TELEGRAM_BOT_TOKEN ortam değişkenini verin."

    api_url = f"https://api.telegram.org/bot{token}/getUpdates"
    try:
        with urllib.request.urlopen(api_url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    except Exception as exc:
        return False, f"getUpdates hatası: {exc}"

    results = data.get("result") or []
    if not results:
        return (
            False,
            "Henüz bota gönderilmiş bir mesaj bulunamadı. Telegram'da botunuzu açıp '/start' yazdıktan sonra tekrar deneyin.",
        )

    lines = ["Bulunan Telegram Sohbetleri (TELEGRAM_CHAT_ID):"]
    seen = set()
    for upd in reversed(results):
        msg = upd.get("message") or upd.get("channel_post") or {}
        chat = msg.get("chat") or {}
        cid = chat.get("id")
        if cid and cid not in seen:
            seen.add(cid)
            title = chat.get("title") or chat.get("username") or chat.get("first_name") or "Sohbet"
            lines.append(f"  • Chat ID: {cid}  ({title})")
    return True, "\n".join(lines)

