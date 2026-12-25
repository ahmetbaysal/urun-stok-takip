"""Çift yönlü, anlık (Long-Polling) Telegram Bot komut işleyicisi (/ekle, /sil, /kural, /liste, /tara, /yardim).

Güvenlik:
- Yalnızca repo sahibinin `TELEGRAM_CHAT_ID` sohbetinden gelen komutları işler.
- Telegram Long-Polling (`timeout=25`) sayesinde kullanıcı komutu yazdığı saniyede (<1 sn) yanıt üretir.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import html
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from .models import ProductConfig, ProductRules, format_price_tl

CASIO_MODEL_PREFIXES = (
    "MTP-",
    "LTP-",
    "AE-",
    "A158",
    "A168",
    "A171",
    "A700",
    "AQ-",
    "F-91",
    "CA-53",
    "LF-20",
    "GA-",
    "GD-",
    "GM-",
    "GMA-",
    "DW-",
    "GW-",
    "EFV-",
    "EFR-",
    "EFB-",
    "MDV-",
    "MRW-",
    "WS-",
    "W-218",
)

DOMAIN_TO_SITE_KEY = {
    "ersasaat.com.tr": "ersasaat",
    "shopcasio.ersasaat.com.tr": "shopcasio",
    "akakce.com": "akakce",
    "cimri.com": "cimri",
    "trendyol.com": "trendyol",
    "hepsiburada.com": "hepsiburada",
    "amazon.com.tr": "amazon",
    "n11.com": "n11",
    "pazarama.com": "pazarama",
    "idefix.com": "idefix",
    "saatvesaat.com.tr": "saatvesaat",
    "gunduzsaat.com.tr": "gunduzsaat",
    "markasaatcilik.com": "markasaatcilik",
    "beymen.com": "beymen",
}

BOT_COMMANDS_MENU = [
    {"command": "ekle", "description": "Yeni ürün takip et (örn: /ekle Casio A168WA | fiyat:2200 | taksit:3)"},
    {"command": "sil", "description": "Ürünü takipten çıkar (örn: /sil MTP-E735D-1AV veya /sil 4)"},
    {"command": "kural", "description": "Fiyat/taksit/indirim kuralı güncelle (örn: /kural MTP-E735AR-1AV | fiyat:5500)"},
    {"command": "liste", "description": "Takip edilen ürünleri ve son stok durumlarını göster"},
    {"command": "tara", "description": "30 dk beklemeden tüm siteleri hemen şimdi tara"},
    {"command": "yardim", "description": "Komut kullanım örneklerini göster"},
]


@dataclass
class CommandEffect:
    """İşlenen bir komutun yan etkileri (anlık tarama tetikleme, config değişimi vb.)."""

    reply_html: Optional[str] = None
    config_changed: bool = False
    trigger_full_scan: bool = False
    added_or_updated_product_id: Optional[str] = None
    removed_product_id: Optional[str] = None


def slugify_id(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "urun"


def register_bot_commands_menu(bot_token: Optional[str] = None) -> bool:
    """Telegram sohbet ekranındaki '/' komut menüsünü otomatik tanımlar."""
    token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    if not token:
        return False
    api_url = f"https://api.telegram.org/bot{token}/setMyCommands"
    payload = json.dumps({"commands": BOT_COMMANDS_MENU}).encode("utf-8")
    req = urllib.request.Request(
        api_url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            body = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return bool(body.get("ok"))
    except Exception:
        return False


def fetch_pending_updates(
    token: str,
    offset: Optional[int],
    long_poll_timeout: int = 0,
) -> List[Dict[str, Any]]:
    """Telegram getUpdates çağrısı. `long_poll_timeout > 0` verildiğinde yeni mesaj gelene kadar bekler
    ve mesaj geldiği milisaniyede (<1 sn) yanıt döndürür.
    """
    params = {
        "timeout": str(max(0, int(long_poll_timeout))),
        "allowed_updates": json.dumps(["message"]),
    }
    if offset is not None:
        params["offset"] = str(offset)
    url = f"https://api.telegram.org/bot{token}/getUpdates?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=max(15, long_poll_timeout + 10)) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return data.get("result") or []
    except urllib.error.HTTPError as exc:
        if exc.code == 409:
            # Devir (relay) sırasında önceki iş kapanırken 1-2 sn çakışma olursa sakin bekle
            time.sleep(3)
        return []
    except Exception:
        return []


def acknowledge_updates(token: str, next_offset: int) -> None:
    """İşlenen mesajları Telegram kuyruğundan temizler."""
    url = f"https://api.telegram.org/bot{token}/getUpdates?offset={next_offset}&timeout=0"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            resp.read()
    except Exception:
        pass


def parse_rule_modifiers(raw_text: str) -> Tuple[str, Dict[str, Any], Dict[str, str], bool]:
    """Komut metnindeki URL'leri ve fiyat/taksit/indirim parametrelerini ayrıştırır."""
    direct_urls: Dict[str, str] = {}

    def _capture_url(match: re.Match[str]) -> str:
        u = match.group(0).rstrip(".,;)")
        host = urllib.parse.urlsplit(u).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        for dom, skey in DOMAIN_TO_SITE_KEY.items():
            if host == dom or host.endswith("." + dom):
                direct_urls[skey] = u
                break
        return " "

    text = re.sub(r"https?://\S+", _capture_url, raw_text)

    rules_patch: Dict[str, Any] = {}
    reset_rules = False

    segments = [seg.strip() for seg in text.split("|")]
    product_parts: List[str] = []

    for idx, seg in enumerate(segments):
        if not seg:
            continue
        low_seg = seg.lower()
        if low_seg in ("sifirla", "sıfırla", "sadece stok", "stok"):
            reset_rules = True
            continue

        consumed_seg = seg
        matched_any_kv = False

        for kv in re.finditer(
            r"\b(fiyat|hedef|max|taksit|indirim|oran|ref|referans|resmi|minfiyat)\s*[:=]\s*([^\s|]+)",
            seg,
            re.IGNORECASE,
        ):
            matched_any_kv = True
            k = kv.group(1).lower()
            v = kv.group(2).strip().lower().replace("%", "").replace("tl", "")
            v_num_str = v.replace(".", "").replace(",", ".") if "," in v else v
            try:
                if k in ("fiyat", "hedef", "max"):
                    rules_patch["max_price_tl"] = float(v_num_str)
                elif k == "taksit":
                    rules_patch["min_installments"] = int(float(v_num_str))
                elif k in ("indirim", "oran"):
                    rules_patch["min_discount_pct"] = float(v_num_str)
                elif k in ("ref", "referans"):
                    rules_patch["reference_price_tl"] = float(v_num_str)
                elif k == "minfiyat":
                    rules_patch["anti_fake_min_price_tl"] = float(v_num_str)
                elif k == "resmi":
                    rules_patch["official_sellers_only"] = v in ("1", "true", "evet", "e", "yes", "aktif")
            except ValueError:
                pass
            consumed_seg = consumed_seg.replace(kv.group(0), " ")

        for m_price in re.finditer(r"(?<![A-Za-z0-9-])(\d{3,7}(?:[.,]\d{1,2})?)\s*tl\b", consumed_seg, re.I):
            raw_n = m_price.group(1).replace(".", "").replace(",", ".") if "," in m_price.group(1) else m_price.group(1)
            try:
                rules_patch.setdefault("max_price_tl", float(raw_n))
                matched_any_kv = True
                consumed_seg = consumed_seg.replace(m_price.group(0), " ")
            except ValueError:
                pass

        for m_inst in re.finditer(r"\b(\d{1,2})\s*taksit\b", consumed_seg, re.I):
            val_i = int(m_inst.group(1))
            if 2 <= val_i <= 18:
                rules_patch.setdefault("min_installments", val_i)
                matched_any_kv = True
                consumed_seg = consumed_seg.replace(m_inst.group(0), " ")

        for m_disc in re.finditer(r"%\s*(\d{1,2})\s*(?:indirim)?|\b(\d{1,2})\s*%\s*indirim", consumed_seg, re.I):
            grp = m_disc.group(1) or m_disc.group(2)
            if grp:
                rules_patch.setdefault("min_discount_pct", float(grp))
                matched_any_kv = True
                consumed_seg = consumed_seg.replace(m_disc.group(0), " ")

        cleaned_piece = re.sub(r"\s+", " ", consumed_seg).strip()
        if cleaned_piece and (idx == 0 or not matched_any_kv):
            product_parts.append(cleaned_piece)

    clean_product_str = " ".join(product_parts).strip()
    return clean_product_str, rules_patch, direct_urls, reset_rules


def infer_brand_model_and_name(product_str: str) -> Tuple[str, str, str, List[str]]:
    tokens = product_str.strip().split()
    if not tokens:
        return "", "", "", []

    code_candidates = [
        t for t in tokens if re.search(r"[A-Za-z]", t) and re.search(r"\d", t) and len(t) >= 4
    ]

    upper_first = tokens[0].upper()
    if len(tokens) == 1 and any(upper_first.startswith(pref) for pref in CASIO_MODEL_PREFIXES):
        brand = "Casio"
        model_code = upper_first
        name = f"Casio {model_code}"
    elif len(tokens) >= 2:
        brand = tokens[0].capitalize() if tokens[0].islower() else tokens[0]
        if code_candidates:
            best_code = max(code_candidates, key=lambda c: ("-" in c, len(c)))
            model_code = best_code.upper() if "-" in best_code or best_code.isupper() else best_code
        else:
            model_code = " ".join(tokens[1:])
        name = product_str.strip()
        if not name.lower().startswith(brand.lower()):
            name = f"{brand} {name}"
    else:
        brand = ""
        model_code = tokens[0]
        name = tokens[0]

    aliases: List[str] = []
    up_code = model_code.upper()
    if (brand.lower() == "casio" or any(up_code.startswith(p) for p in CASIO_MODEL_PREFIXES)) and "-" in up_code:
        if not up_code.endswith("DF"):
            aliases.append(f"{up_code}DF")
        compact = re.sub(r"[^A-Z0-9]", "", up_code)
        if compact != up_code:
            aliases.append(compact)

    return brand, model_code, name, aliases


def find_product_index(raw_products: List[Dict[str, Any]], target_query: str) -> Optional[int]:
    q = target_query.strip()
    if not q:
        return None

    active_indices = [i for i, p in enumerate(raw_products) if p.get("enabled", True)]

    num_m = re.fullmatch(r"#?(\d+)", q)
    if num_m:
        pos = int(num_m.group(1)) - 1
        if 0 <= pos < len(active_indices):
            return active_indices[pos]

    q_low = q.lower()
    q_norm = re.sub(r"[^a-z0-9]", "", q_low)

    for i in active_indices:
        p = raw_products[i]
        mc = str(p.get("model_code") or "").lower()
        pid = str(p.get("id") or "").lower()
        if q_low in (mc, pid) or (q_norm and q_norm == re.sub(r"[^a-z0-9]", "", mc)):
            return i

    matches = []
    for i in active_indices:
        p = raw_products[i]
        hay = f"{p.get('model_code', '')} {p.get('name', '')} {p.get('id', '')}".lower()
        if q_low in hay:
            matches.append(i)
    if len(matches) == 1:
        return matches[0]
    return None


def build_help_message() -> str:
    return (
        "🤖 <b>Stok &amp; Fiyat Takip Botu (7/24 Anlık Mod)</b>\n\n"
        "➕ <b>Yeni Ürün Ekle (Sadece Stok):</b>\n"
        "<code>/ekle Casio MTP-1302D-2A2V</code>\n\n"
        "🎯 <b>Fiyat / Taksit / İndirim Kurallı Ekle:</b>\n"
        "<code>/ekle Casio A168WA | fiyat:2200 | taksit:3</code>\n"
        "<code>/ekle Sony WH-1000XM5 | fiyat:13500 | taksit:6 | indirim:15</code>\n\n"
        "⚙️ <b>Mevcut Ürünün Kuralını Güncelle:</b>\n"
        "<code>/kural MTP-E735AR-1AV | fiyat:5500 | taksit:6</code>\n"
        "<code>/kural MTP-E735AR-1AV | sifirla</code>\n\n"
        "🗑️ <b>Takibi Bırak / Sil:</b>\n"
        "<code>/sil MTP-E735D-1AV</code>  <i>(veya sıra no: <code>/sil 4</code>)</i>\n\n"
        "📋 <b>Takip Listesini Gör:</b>  <code>/liste</code>\n"
        "🔎 <b>Tüm Siteleri Hemen Tara:</b>  <code>/tara</code>"
    )


def build_list_message(raw_products: List[Dict[str, Any]], state_products: Dict[str, Any]) -> str:
    active = [ProductConfig.from_dict(p) for p in raw_products if p.get("enabled", True)]
    if not active:
        return "📭 Şu an aktif takip edilen ürün bulunmuyor.\nEklemek için: <code>/ekle Marka Model</code>"

    lines = [f"📋 <b>Aktif Takip Listesi ({len(active)} ürün)</b>\n"]
    for idx, prod in enumerate(active, start=1):
        st = state_products.get(prod.id) or {}
        if st.get("in_stock"):
            price_s = format_price_tl(st.get("last_seen_best_price_tl"))
            store_s = st.get("last_seen_best_store") or ""
            status_txt = f"🟢 Stokta ({price_s} - {store_s})"
        else:
            status_txt = "🔴 Tükendi"
        lines.append(
            f"<b>{idx}.</b> <code>{html.escape(prod.model_code)}</code> — {html.escape(prod.name)}\n"
            f"   └ {html.escape(status_txt)} | 🎯 {html.escape(prod.rules.summary_label())}"
        )
    lines.append("\n🗑️ Silmek için: <code>/sil MODEL</code> veya <code>/sil NUMARA</code>")
    return "\n".join(lines)


def apply_command_effect(
    text: str,
    config_data: Dict[str, Any],
    state_products: Dict[str, Any],
) -> CommandEffect:
    """Kullanıcı mesajını çözümler ve anlık yanıt + yan etkileri (`CommandEffect`) döndürür."""
    stripped = text.strip()
    if not stripped:
        return CommandEffect()

    # '/' olmadan yazılan doğal komutları da ('liste', 'yardım', 'tara', 'ekle ...', 'sil ...') tanı!
    parts = stripped.split(maxsplit=1)
    first_word = parts[0].split("@")[0].lower()
    if not first_word.startswith("/"):
        natural_map = {
            "liste": "/liste",
            "durum": "/liste",
            "yardim": "/yardim",
            "yardım": "/yardim",
            "komutlar": "/yardim",
            "tara": "/tara",
            "kontrol": "/tara",
            "ekle": "/ekle",
            "takip": "/ekle",
            "sil": "/sil",
            "cikar": "/sil",
            "çıkar": "/sil",
            "kural": "/kural",
        }
        if first_word in natural_map:
            cmd_raw = natural_map[first_word]
        else:
            return CommandEffect(
                reply_html=(
                    "💡 Komutları şu şekilde gönderebilirsiniz:\n"
                    "• <code>/liste</code> — Takip edilen ürünler\n"
                    "• <code>/ekle Marka Model</code> — Yeni ürün ekle\n"
                    "• <code>/sil MODEL</code> — Ürünü takipten çıkar\n"
                    "• <code>/tara</code> — Hemen şimdi tara\n"
                    "• <code>/yardim</code> — Detaylı örnekler"
                )
            )
    else:
        cmd_raw = first_word

    arg_text = parts[1].strip() if len(parts) > 1 else ""
    raw_products: List[Dict[str, Any]] = config_data.setdefault("products", [])

    if cmd_raw in ("/start", "/yardim", "/yardım", "/help", "/komutlar"):
        return CommandEffect(reply_html=build_help_message())

    if cmd_raw in ("/liste", "/list", "/durum"):
        return CommandEffect(reply_html=build_list_message(raw_products, state_products))

    if cmd_raw in ("/tara", "/scan", "/kontrol"):
        return CommandEffect(
            reply_html="🔎 <b>Anlık tarama başlatıldı!</b> 14 site kontrol ediliyor, birkaç saniye içinde sonuçlar güncellenecek...",
            trigger_full_scan=True,
        )

    if cmd_raw in ("/ekle", "/add", "/takip"):
        if not arg_text:
            return CommandEffect(
                reply_html=(
                    "⚠️ Lütfen eklenecek ürünü yazın.\n"
                    "Örnek: <code>/ekle Casio MTP-1302D-2A2V</code>\n"
                    "Kurallı: <code>/ekle Casio A168WA | fiyat:2200 | taksit:3</code>"
                )
            )
        clean_prod, rules_patch, direct_urls, _ = parse_rule_modifiers(arg_text)
        if not clean_prod:
            return CommandEffect(
                reply_html="⚠️ Ürün adı veya model kodu algılanamadı. Örnek: <code>/ekle Casio A168WA</code>"
            )

        brand, model_code, display_name, aliases = infer_brand_model_and_name(clean_prod)
        existing_idx = find_product_index(raw_products, model_code)

        base_rules: Dict[str, Any] = {
            "notify_on_stock": True,
            "max_price_tl": None,
            "min_discount_pct": None,
            "reference_price_tl": None,
            "min_installments": None,
            "official_sellers_only": False,
            "anti_fake_min_price_tl": None,
        }
        base_rules.update(rules_patch)

        if existing_idx is not None:
            entry = raw_products[existing_idx]
            entry["enabled"] = True
            entry.setdefault("rules", {}).update(rules_patch)
            if direct_urls:
                entry.setdefault("direct_urls", {}).update(direct_urls)
            rule_label = ProductRules.from_dict(entry["rules"]).summary_label()
            return CommandEffect(
                reply_html=(
                    f"♻️ <b>Zaten listedeydi, kuralları güncellendi:</b>\n"
                    f"📦 {html.escape(entry.get('name', model_code))} (<code>{html.escape(entry.get('model_code', ''))}</code>)\n"
                    f"🎯 Kural: {html.escape(rule_label)}\n"
                    f"🔎 Şimdi anlık taraması yapılıyor..."
                ),
                config_changed=True,
                added_or_updated_product_id=str(entry.get("id")),
            )

        prod_id = slugify_id(f"{brand}-{model_code}" if brand else model_code)
        existing_ids = {str(p.get("id")) for p in raw_products}
        if prod_id in existing_ids:
            prod_id = f"{prod_id}-aktif"

        new_entry: Dict[str, Any] = {
            "id": prod_id,
            "brand": brand,
            "model_code": model_code,
            "name": display_name,
            "enabled": True,
            "aliases": aliases,
            "direct_urls": direct_urls,
            "notes": "Telegram üzerinden anlık eklendi.",
            "rules": base_rules,
        }
        raw_products.append(new_entry)
        rule_label = ProductRules.from_dict(base_rules).summary_label()
        return CommandEffect(
            reply_html=(
                f"✅ <b>Takip listesine eklendi:</b>\n"
                f"📦 {html.escape(display_name)} (<code>{html.escape(model_code)}</code>)\n"
                f"🎯 Kural: {html.escape(rule_label)}\n"
                f"🔎 İlk taraması hemen şimdi yapılıyor..."
            ),
            config_changed=True,
            added_or_updated_product_id=prod_id,
        )

    if cmd_raw in ("/sil", "/cikar", "/çıkar", "/durdur", "/birak", "/bırak", "/remove", "/del"):
        if not arg_text:
            return CommandEffect(
                reply_html=(
                    "⚠️ Lütfen takipten çıkarılacak ürünün model kodunu veya liste numarasını yazın.\n"
                    "Örnek: <code>/sil MTP-E735D-1AV</code> veya <code>/sil 4</code>"
                )
            )
        idx = find_product_index(raw_products, arg_text)
        if idx is None:
            return CommandEffect(
                reply_html=(
                    f"❌ <code>{html.escape(arg_text)}</code> ile eşleşen aktif ürün bulunamadı.\n"
                    f"Mevcut listeyi görmek için <code>/liste</code> yazabilirsiniz."
                )
            )
        removed = raw_products.pop(idx)
        removed_id = str(removed.get("id") or "")
        state_products.pop(removed_id, None)
        return CommandEffect(
            reply_html=(
                f"🗑️ <b>Takipten çıkarıldı:</b>\n"
                f"📦 {html.escape(str(removed.get('name') or removed.get('model_code')))}"
            ),
            config_changed=True,
            removed_product_id=removed_id,
        )

    if cmd_raw in ("/kural", "/guncelle", "/güncelle", "/fiyat"):
        if not arg_text:
            return CommandEffect(
                reply_html=(
                    "⚠️ Kullanım: <code>/kural MODEL | fiyat:5500 | taksit:6</code>\n"
                    "Sadece stok moduna döndürmek için: <code>/kural MODEL | sifirla</code>"
                )
            )
        clean_prod, rules_patch, direct_urls, reset_rules = parse_rule_modifiers(arg_text)
        idx = find_product_index(raw_products, clean_prod)
        if idx is None:
            return CommandEffect(
                reply_html=(
                    f"❌ <code>{html.escape(clean_prod or arg_text)}</code> ile eşleşen ürün bulunamadı.\n"
                    f"Önce <code>/ekle</code> ile ekleyebilir veya <code>/liste</code> ile kontrol edebilirsiniz."
                )
            )
        entry = raw_products[idx]
        rules_dict = entry.setdefault("rules", {"notify_on_stock": True})
        if reset_rules:
            rules_dict["max_price_tl"] = None
            rules_dict["min_discount_pct"] = None
            rules_dict["min_installments"] = None
            rules_dict["official_sellers_only"] = False
        rules_dict.update(rules_patch)
        if direct_urls:
            entry.setdefault("direct_urls", {}).update(direct_urls)
        # Kural değiştiğinde yeni kural eşleşirse tekrar bildirebilmesi için was_qualifying bayrağını sıfırla
        pid = str(entry.get("id") or "")
        if pid in state_products:
            state_products[pid]["was_qualifying"] = False
        rule_label = ProductRules.from_dict(rules_dict).summary_label()
        return CommandEffect(
            reply_html=(
                f"⚙️ <b>Kural güncellendi:</b>\n"
                f"📦 {html.escape(str(entry.get('name')))} (<code>{html.escape(str(entry.get('model_code')))}</code>)\n"
                f"🎯 Yeni Kural: {html.escape(rule_label)}\n"
                f"🔎 Yeni kurala göre kontrol ediliyor..."
            ),
            config_changed=True,
            added_or_updated_product_id=pid,
        )

    return CommandEffect(
        reply_html="❓ Bilinmeyen komut. Kullanılabilir komutlar için <code>/yardim</code> yazabilirsiniz."
    )


def apply_single_command(
    text: str,
    config_data: Dict[str, Any],
    state_products: Dict[str, Any],
) -> Tuple[Optional[str], bool]:
    """Geriye dönük uyumlu yardımcı (birim testleri ve tek seferlik çağrılar için)."""
    eff = apply_command_effect(text, config_data, state_products)
    return eff.reply_html, eff.config_changed
