"""Çift yönlü Telegram Bot komut işleyicisi (/ekle, /sil, /kural, /liste, /yardim).

Güvenlik:
- Yalnızca repo sahibinin `TELEGRAM_CHAT_ID` sohbetinden gelen komutları işler.
- İşlenen son `update_id` değerini hem `data/state.json` içinde saklar hem de Telegram `getUpdates(offset=...)`
  ile kuyruktan düşürür; böylece aynı komut ikinci kez çalışmaz.
"""

from __future__ import annotations

import html
import json
import os
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Tuple
import urllib.parse
import urllib.request

from .models import ProductConfig, ProductRules, format_price_tl
from .telegram import send_telegram_message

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
    {"command": "sil", "description": "Ürünü takipten çıkar (örn: /sil MTP-E735D-1AV)"},
    {"command": "kural", "description": "Fiyat/taksit/indirim kuralı güncelle (örn: /kural MTP-E735AR-1AV | fiyat:5500)"},
    {"command": "liste", "description": "Takip edilen ürünleri ve durumlarını göster"},
    {"command": "yardim", "description": "Komut kullanım örneklerini göster"},
]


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


def fetch_pending_updates(token: str, offset: Optional[int]) -> List[Dict[str, Any]]:
    params = {"timeout": "0", "allowed_updates": json.dumps(["message"])}
    if offset is not None:
        params["offset"] = str(offset)
    url = f"https://api.telegram.org/bot{token}/getUpdates?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            return data.get("result") or []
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
    """Komut metnindeki URL'leri ve fiyat/taksit/indirim parametrelerini ayrıştırır.

    Döndürür: (temiz_urun_metni, kural_alanlari, direct_urls, sifirla_bayragi)
    Desteklenen esnek formatlar:
      - `Casio A168WA | fiyat:2500 | taksit:6 | indirim:20 | resmi:evet`
      - `Casio A168WA fiyat:2500 taksit:6 https://www.akakce.com/...`
      - `MTP-E735AR-1AV 5500tl 6 taksit %15 indirim`
    """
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

    # Boru (|) ile ayrılmış veya boşluklu anahtar:değer ifadelerini yakala
    segments = [seg.strip() for seg in text.split("|")]
    product_parts: List[str] = []

    for idx, seg in enumerate(segments):
        if not seg:
            continue
        low_seg = seg.lower()
        if low_seg in ("sifirla", "sıfırla", "sadece stok", "stok"):
            reset_rules = True
            continue

        # key:value eşleşmeleri (fiyat:5500, taksit:6, indirim:20, ref:7000, resmi:evet, minfiyat:1500)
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

        # Doğal dil yakalayıcılar: "5500 tl" / "5500tl", "6 taksit", "%20 indirim"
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
    """Kullanıcının yazdığı ürün adından (örn. 'Casio MTP-1302D-1A1V' veya 'iPhone 16 Pro 256GB')
    marka, model_code, görünen ad ve alias listesini çıkarır.
    """
    tokens = product_str.strip().split()
    if not tokens:
        return "", "", "", []

    # İçinde tireli veya alfanümerik belirgin model kodu var mı kontrol et (örn. MTP-E735AR-1AV, WH-1000XM5)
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
            # Son veya en spesifik model kodu adayını seç (örn: 'Casio Standart MTP-1302D-2A2V' -> 'MTP-1302D-2A2V')
            best_code = max(code_candidates, key=lambda c: ("-" in c, len(c)))
            model_code = best_code.upper() if "-" in best_code or best_code.isupper() else best_code
        else:
            # Belirgin tek kelimelik model kodu yoksa markadan sonraki kısmı arama/model anahtarı yap
            model_code = " ".join(tokens[1:])
        name = product_str.strip()
        if not name.lower().startswith(brand.lower()):
            name = f"{brand} {name}"
    else:
        brand = ""
        model_code = tokens[0]
        name = tokens[0]

    # Eğer Casio modeliyse ve DF eki yoksa alias olarak DF ekle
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
    """Aktif ürünler arasında sıra numarası ('1', '#2'), model kodu, ID veya isimle eşleşen ürünü bulur."""
    q = target_query.strip()
    if not q:
        return None

    active_indices = [i for i, p in enumerate(raw_products) if p.get("enabled", True)]

    # '#2' veya '2' gibi liste sıra numarası ile silme/güncelleme desteği
    num_m = re.fullmatch(r"#?(\d+)", q)
    if num_m:
        pos = int(num_m.group(1)) - 1
        if 0 <= pos < len(active_indices):
            return active_indices[pos]

    q_low = q.lower()
    q_norm = re.sub(r"[^a-z0-9]", "", q_low)

    # 1. Tam model_code veya id eşleşmesi
    for i in active_indices:
        p = raw_products[i]
        mc = str(p.get("model_code") or "").lower()
        pid = str(p.get("id") or "").lower()
        if q_low in (mc, pid) or (q_norm and q_norm == re.sub(r"[^a-z0-9]", "", mc)):
            return i

    # 2. Kısmi isim / model eşleşmesi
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
        "🤖 <b>Stok &amp; Fiyat Takip Botu Komutları</b>\n\n"
        "➕ <b>Yeni Ürün Ekle (Sadece Stok):</b>\n"
        "<code>/ekle Casio MTP-1302D-2A2V</code>\n\n"
        "🎯 <b>Fiyat / Taksit / İndirim Kurallı Ekle:</b>\n"
        "<code>/ekle Casio A168WA | fiyat:2200 | taksit:3</code>\n"
        "<code>/ekle Sony WH-1000XM5 | fiyat:13500 | taksit:6 | indirim:15</code>\n\n"
        "⚙️ <b>Mevcut Ürünün Kuralını Güncelle:</b>\n"
        "<code>/kural MTP-E735AR-1AV | fiyat:5500 | taksit:6</code>\n"
        "<code>/kural MTP-E735AR-1AV | sifirla</code>\n\n"
        "🗑️ <b>Takibi Bırak / Sil:</b>\n"
        "<code>/sil MTP-E735D-1AV</code>  <i>(veya listedeki numarası: <code>/sil 4</code>)</i>\n\n"
        "📋 <b>Takip Listesini Gör:</b>\n"
        "<code>/liste</code>"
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


def apply_single_command(
    text: str,
    config_data: Dict[str, Any],
    state_products: Dict[str, Any],
) -> Tuple[Optional[str], bool]:
    """Tek bir Telegram komut metnini işler.

    Döndürür: (yanit_mesaji_html_veya_None, config_degisti_mi)
    """
    stripped = text.strip()
    if not stripped:
        return None, False

    # '/komut@bot_adi argumanlar' yapısını ayır
    parts = stripped.split(maxsplit=1)
    cmd_raw = parts[0].split("@")[0].lower()
    arg_text = parts[1].strip() if len(parts) > 1 else ""

    raw_products: List[Dict[str, Any]] = config_data.setdefault("products", [])

    if cmd_raw in ("/yardim", "/help", "/komutlar"):
        return build_help_message(), False

    if cmd_raw in ("/liste", "/list", "/durum"):
        return build_list_message(raw_products, state_products), False

    if cmd_raw in ("/ekle", "/add", "/takip"):
        if not arg_text:
            return (
                "⚠️ Lütfen eklenecek ürünü yazın.\n"
                "Örnek: <code>/ekle Casio MTP-1302D-2A2V</code>\n"
                "Kurallı: <code>/ekle Casio A168WA | fiyat:2200 | taksit:3</code>",
                False,
            )
        clean_prod, rules_patch, direct_urls, _ = parse_rule_modifiers(arg_text)
        if not clean_prod:
            return "⚠️ Ürün adı veya model kodu algılanamadı. Örnek: <code>/ekle Casio A168WA</code>", False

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
            return (
                f"♻️ <b>Zaten listedeydi, kuralları güncellendi:</b>\n"
                f"📦 {html.escape(entry.get('name', model_code))} (<code>{html.escape(entry.get('model_code', ''))}</code>)\n"
                f"🎯 Kural: {html.escape(rule_label)}",
                True,
            )

        prod_id = slugify_id(f"{brand}-{model_code}" if brand else model_code)
        # Aynı ID'de pasif (enabled=false) kayıt varsa üzerine yazma, benzersiz ID ver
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
            "notes": "Telegram üzerinden eklendi.",
            "rules": base_rules,
        }
        raw_products.append(new_entry)
        rule_label = ProductRules.from_dict(base_rules).summary_label()
        return (
            f"✅ <b>Takip listesine eklendi:</b>\n"
            f"📦 {html.escape(display_name)} (<code>{html.escape(model_code)}</code>)\n"
            f"🎯 Kural: {html.escape(rule_label)}\n"
            f"🔎 İlk taraması şimdi yapılıyor...",
            True,
        )

    if cmd_raw in ("/sil", "/cikar", "/çıkar", "/durdur", "/birak", "/bırak", "/remove", "/del"):
        if not arg_text:
            return (
                "⚠️ Lütfen takipten çıkarılacak ürünün model kodunu veya liste numarasını yazın.\n"
                "Örnek: <code>/sil MTP-E735D-1AV</code> veya <code>/sil 4</code>",
                False,
            )
        idx = find_product_index(raw_products, arg_text)
        if idx is None:
            return (
                f"❌ <code>{html.escape(arg_text)}</code> ile eşleşen aktif ürün bulunamadı.\n"
                f"Mevcut listeyi görmek için <code>/liste</code> yazabilirsiniz.",
                False,
            )
        removed = raw_products.pop(idx)
        removed_id = str(removed.get("id") or "")
        state_products.pop(removed_id, None)
        return (
            f"🗑️ <b>Takipten çıkarıldı:</b>\n"
            f"📦 {html.escape(str(removed.get('name') or removed.get('model_code')))}",
            True,
        )

    if cmd_raw in ("/kural", "/guncelle", "/güncelle", "/fiyat"):
        if not arg_text:
            return (
                "⚠️ Kullanım: <code>/kural MODEL | fiyat:5500 | taksit:6</code>\n"
                "Sadece stok moduna döndürmek için: <code>/kural MODEL | sifirla</code>",
                False,
            )
        clean_prod, rules_patch, direct_urls, reset_rules = parse_rule_modifiers(arg_text)
        idx = find_product_index(raw_products, clean_prod)
        if idx is None:
            return (
                f"❌ <code>{html.escape(clean_prod or arg_text)}</code> ile eşleşen ürün bulunamadı.\n"
                f"Önce <code>/ekle</code> ile ekleyebilir veya <code>/liste</code> ile kontrol edebilirsiniz.",
                False,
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
        rule_label = ProductRules.from_dict(rules_dict).summary_label()
        return (
            f"⚙️ <b>Kural güncellendi:</b>\n"
            f"📦 {html.escape(str(entry.get('name')))} (<code>{html.escape(str(entry.get('model_code')))}</code>)\n"
            f"🎯 Yeni Kural: {html.escape(rule_label)}",
            True,
        )

    return None, False


def process_telegram_commands(
    config_path: Path,
    state: Dict[str, Any],
    dry_run: bool = False,
) -> bool:
    """Telegram kuyruğundaki bekleyen komutları okur, uygular ve onay mesajlarını gönderir.

    Döndürür: `config/products.json` dosyasında değişiklik yapıldıysa `True`.
    """
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    owner_chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    if not token or not owner_chat_id:
        return False

    if not dry_run:
        register_bot_commands_menu(token)

    last_update_id = state.get("last_telegram_update_id")
    next_offset = (int(last_update_id) + 1) if last_update_id is not None else None
    updates = fetch_pending_updates(token, next_offset)
    if not updates:
        return False

    config_data = json.loads(config_path.read_text(encoding="utf-8"))
    state_products: Dict[str, Any] = state.setdefault("products", {})

    config_changed = False
    max_uid: Optional[int] = int(last_update_id) if last_update_id is not None else None

    for upd in updates:
        uid = upd.get("update_id")
        if isinstance(uid, int):
            max_uid = uid if max_uid is None else max(max_uid, uid)

        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        sender_chat_id = str(chat.get("id") or "")

        # Güvenlik: Sadece tanımlı TELEGRAM_CHAT_ID sahibinden gelen mesajları kabul et
        if sender_chat_id != owner_chat_id:
            continue

        text = str(msg.get("text") or "").strip()
        if not text.startswith("/"):
            continue

        reply_html, mutated = apply_single_command(text, config_data, state_products)
        if mutated:
            config_changed = True
        if reply_html:
            if dry_run:
                print(f"  [DRY-RUN Komut Yanıtı]:\n{reply_html}")
            else:
                send_telegram_message(reply_html, bot_token=token, chat_id=owner_chat_id)

    if config_changed and not dry_run:
        config_path.write_text(
            json.dumps(config_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    if max_uid is not None and not dry_run:
        state["last_telegram_update_id"] = max_uid
        acknowledge_updates(token, max_uid + 1)

    return config_changed
