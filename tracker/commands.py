"""Çift yönlü, anlık (Long-Polling) Telegram Bot komut işleyicisi (/ekle, /sil, /kural, /liste, /tara, /yardim)."""

from __future__ import annotations

from dataclasses import dataclass
import html
import json
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from .ai_verifier import plan_product_research_with_ai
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

# Tek başına model kodu (SKU) olarak ASLA seçilmemesi gereken donanım/birim/çip kelimeleri
NON_SKU_SPEC_RE = re.compile(
    r"^(?:"
    r"\d+(?:[.,]\d+)?(?:gb|tb|mb|kb|mah|wh|hz|ghz|mhz|inc|inç|mm|cm|kg|gr|w|v|mp|g)"
    r"|m[1-9](?:pro|max|ultra)?"
    r"|i[3579]"
    r"|rtx\d{4}|gtx\d{4}|rx\d{4}"
    r"|ddr[45]|wifi[567]|bt\d+"
    r"|4k|8k|oled|amoled|ips|fhd|qhd"
    r")$",
    re.IGNORECASE,
)

SEARCH_FILLER_WORDS = {"ram", "ssd", "hdd", "bellek", "depolama"}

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
    "troyestore.com": "troy",
    "gurgencler.com.tr": "gurgencler",
}

BOT_COMMANDS_MENU = [
    {"command": "ekle", "description": "Yeni ürün ekle (örn: /ekle Apple MacBook Pro M6 24GB 1TB | dip:30)"},
    {"command": "arastir", "description": "Derin araştırma + çift AI model doğrulaması (örn: /arastir MacBook Pro M6)"},
    {"command": "sil", "description": "Ürünü takipten çıkar (örn: /sil MTP-E735D-1AV veya /sil 4)"},
    {"command": "kural", "description": "Kural güncelle (örn: /kural 1 | fiyat:5500 | taksit:6)"},
    {"command": "liste", "description": "Takip edilen ürünleri ve son stok durumlarını göster"},
    {"command": "tara", "description": "30 dk beklemeden tüm siteleri hemen şimdi tara"},
    {"command": "yardim", "description": "Komut kullanım örneklerini göster"},
]


@dataclass
class CommandEffect:
    reply_html: Optional[str] = None
    config_changed: bool = False
    trigger_full_scan: bool = False
    added_or_updated_product_id: Optional[str] = None
    removed_product_id: Optional[str] = None
    research_query: Optional[str] = None


def slugify_id(text: str) -> str:
    table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    slug = re.sub(r"[^a-z0-9]+", "-", text.translate(table).lower()).strip("-")
    return slug[:64].strip("-") or "urun"


def register_bot_commands_menu(bot_token: Optional[str] = None) -> bool:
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
            time.sleep(3)
        return []
    except Exception:
        return []


def acknowledge_updates(token: str, next_offset: int) -> None:
    url = f"https://api.telegram.org/bot{token}/getUpdates?offset={next_offset}&timeout=0"
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            resp.read()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Doğal dil yardımcıları: "90 bin altına gelirse", "1,5 milyon", "yazim hatası düzeltme"
# ---------------------------------------------------------------------------
_MONEY_RE = re.compile(
    r"(?<![A-Za-z0-9\-])(\d{1,3}(?:\.\d{3})+|\d+(?:[.,]\d+)?)\s*(bin|k|milyon)?\s*(tl|₺|lira)?(?![A-Za-z0-9%])",
    re.IGNORECASE,
)
_PRICE_TRIGGER_AFTER = re.compile(
    r"\s*(?:(?:ve|veya|ya\s*da)\s+)?(?:alt[ıi]na|alt[ıi]nda|alt[ıi]ya|alt[ıi]|d[üu][şs]erse|d[üu][şs][üu]nce|inerse|inince|gelirse|gelince|olursa|olunca|kadar|a\s*d[üu][şs]erse)\b",
    re.IGNORECASE,
)
_PRICE_TRIGGER_BEFORE = re.compile(
    r"(?:fiyat[ıi]?|hedef|b[üu]t[çc]e|max(?:imum)?|en\s*fazla|limit)\s*[:=]?\s*$",
    re.IGNORECASE,
)
_FILLER_WORDS = {
    "fiyat", "fiyatı", "fiyati", "gelirse", "gelince", "düşerse", "duserse", "düşünce", "inerse",
    "inince", "olursa", "olunca", "altına", "altina", "altında", "altinda", "altı", "bildir",
    "haber", "ver", "bana", "söyle", "soyle", "hedef", "bütçe", "butce", "kadar", "tl", "bin",
    "lira", "iken", "yapilirsa", "yapılırsa", "yapilabilsin", "yapılabilsin", "olsun", "takip",
    "et", "zaman", "olduğunda", "oldugunda", "en", "az", "ve", "veya", "ya", "da",
}
_TYPO_VOCAB = [
    "macbook", "iphone", "ipad", "airpods", "imac", "apple", "samsung", "galaxy", "playstation",
    "xiaomi", "lenovo", "thinkpad", "huawei", "nintendo", "dyson", "logitech", "sony", "casio",
    "seiko", "citizen", "garmin", "asus", "kindle", "watch", "ultra",
]


def normalize_product_typos(text: str) -> Tuple[str, List[str]]:
    """'macboo' -> 'MacBook' gibi bariz marka/aile yazım hatalarını düzeltir."""
    import difflib

    corrections: List[str] = []
    out_tokens: List[str] = []
    for tok in text.split():
        low = tok.lower()
        if len(low) >= 5 and low.isalpha() and low not in _TYPO_VOCAB:
            m = difflib.get_close_matches(low, _TYPO_VOCAB, n=1, cutoff=0.84)
            if m:
                fixed = {"macbook": "MacBook", "iphone": "iPhone", "ipad": "iPad", "airpods": "AirPods",
                         "imac": "iMac", "playstation": "PlayStation"}.get(m[0], m[0].capitalize())
                corrections.append(f"{tok} → {fixed}")
                out_tokens.append(fixed)
                continue
        out_tokens.append(tok)
    return " ".join(out_tokens), corrections


def _money_value(num: str, unit: Optional[str]) -> Optional[float]:
    s = num.strip()
    if re.fullmatch(r"\d{1,3}(?:\.\d{3})+", s):
        value = float(s.replace(".", ""))
    else:
        value = float(s.replace(",", "."))
    u = (unit or "").lower()
    if u in ("bin", "k"):
        value *= 1_000
    elif u == "milyon":
        value *= 1_000_000
    return value if value > 0 else None


def extract_natural_rules(text: str, rules_patch: Dict[str, Any]) -> str:
    """Serbest metindeki fiyat, taksit ve indirim ifadelerini kurala çevirir; kalan metni döndürür.

    Örnekler: '90 bin altına gelirse', 'fiyat 85.000 tl altına', '1,5 milyon', 'en az 6 taksit',
    'yüzde 20 indirim', '%15 indirim'.
    """
    # Taksit: '6 taksit', '6 ay taksit', 'taksit 6'
    m_inst = re.search(r"\b(?:en\s*az\s*)?(\d{1,2})\s*(?:ay\s*)?taksit(?:li|le)?\b", text, re.I) or re.search(
        r"\btaksit(?:li)?\s*[:=]?\s*(\d{1,2})\b", text, re.I
    )
    if m_inst and 2 <= int(m_inst.group(1)) <= 18:
        rules_patch.setdefault("min_installments", int(m_inst.group(1)))
        text = text[: m_inst.start()] + " " + text[m_inst.end() :]

    # İndirim: 'yüzde 20 indirim', '%20 indirim', '20% indirim'
    m_disc = re.search(r"\by[üu]zde\s*(\d{1,2})\s*(?:indirim)?", text, re.I) or re.search(
        r"%\s*(\d{1,2})\s*(?:indirim)?|\b(\d{1,2})\s*%\s*(?:indirim)?", text, re.I
    )
    if m_disc:
        g = next((x for x in m_disc.groups() if x), None)
        if g:
            rules_patch.setdefault("min_discount_pct", float(g))
            text = text[: m_disc.start()] + " " + text[m_disc.end() :]

    # Fiyat: ilk geçerli para ifadesini bul
    if "max_price_tl" not in rules_patch:
        for m in _MONEY_RE.finditer(text):
            value = _money_value(m.group(1), m.group(2))
            if value is None:
                continue
            has_unit = bool(m.group(2) or m.group(3))
            after = _PRICE_TRIGGER_AFTER.match(text, m.end())
            before = _PRICE_TRIGGER_BEFORE.search(text[max(0, m.start() - 25) : m.start()])
            if not (after or before or (has_unit and value >= 50)):
                continue
            if not after and not before and value < 100:
                continue
            rules_patch["max_price_tl"] = value
            start = m.start()
            if before:
                start = max(0, m.start() - 25) + before.start()
            end = after.end() if after else m.end()
            text = text[:start] + " " + text[end:]
            break
    return text


def _strip_filler_words(text: str) -> str:
    kept = [w for w in re.split(r"\s+", text) if w.strip(":;,.").lower() not in _FILLER_WORDS]
    return " ".join(w.strip(":;,") for w in kept).strip()


def parse_rule_modifiers(raw_text: str) -> Tuple[str, Dict[str, Any], Dict[str, str], bool]:
    """Komut metnindeki URL'leri ve fiyat/taksit/indirim/'son 30 gün en düşük fiyat' kurallarını ayrıştırır."""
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

    # Doğal dil: "son 30 gün en düşük fiyat", "son 6 ayın en ucuz fiyatı", "en düşük fiyat", "dip fiyat"
    def _extract_ndays_phrases(s: str) -> str:
        m_days = re.search(
            r"\bson\s*(\d{1,3})\s*g[üu]n(?:[üu]n|deki|lük)?\s*(?:en\s*)?(?:d[üu][şs][üu]k|ucuz|dip)(?:\s*fiyat[ıia]?)?",
            s,
            re.IGNORECASE,
        )
        if m_days:
            rules_patch["lowest_ndays"] = max(1, int(m_days.group(1)))
            s = s[: m_days.start()] + " " + s[m_days.end() :]

        m_months = re.search(
            r"\bson\s*(\d{1,2})\s*ay(?:[ıi]n|daki|l[ıi]k)?\s*(?:en\s*)?(?:d[üu][şs][üu]k|ucuz|dip)(?:\s*fiyat[ıia]?)?",
            s,
            re.IGNORECASE,
        )
        if m_months:
            rules_patch["lowest_ndays"] = max(1, int(m_months.group(1)) * 30)
            s = s[: m_months.start()] + " " + s[m_months.end() :]

        m_generic_low = re.search(
            r"\b(?:en\s*(?:d[üu][şs][üu]k|ucuz)\s*fiyat(?:[ıia]|\s*olunca)?|dip\s*fiyat(?:a|ta)?)\b",
            s,
            re.IGNORECASE,
        )
        if m_generic_low:
            rules_patch.setdefault("lowest_ndays", 30)
            s = s[: m_generic_low.start()] + " " + s[m_generic_low.end() :]
        return s

    text = _extract_ndays_phrases(text)
    text = extract_natural_rules(text, rules_patch)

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
            r"\b(fiyat|hedef|max|taksit|indirim|oran|ref|referans|resmi|minfiyat|dip|endusuk|son)\s*[:=]\s*([^\s|]+)",
            seg,
            re.IGNORECASE,
        ):
            matched_any_kv = True
            k = kv.group(1).lower()
            v = kv.group(2).strip().lower().replace("%", "").replace("tl", "").replace("gun", "").replace("gün", "")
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
                elif k in ("dip", "endusuk", "son"):
                    rules_patch["lowest_ndays"] = max(1, int(float(v_num_str)))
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

    clean_product_str = _strip_filler_words(" ".join(product_parts).strip())
    return clean_product_str, rules_patch, direct_urls, reset_rules


def _is_true_manufacturer_sku(token: str) -> bool:
    """Bir kelimenin '24GB' veya 'M6' gibi genel donanım özelliği değil,
    gerçekten 'MTP-E735AR-1AV', 'WH-1000XM5', 'MHWU4TU/A', 'A168WA' gibi tekil üretici model kodu olduğunu doğrular.
    """
    clean = token.strip()
    if len(clean) < 5:
        return False
    if NON_SKU_SPEC_RE.match(clean):
        return False
    if not (re.search(r"[A-Za-z]", clean) and re.search(r"\d", clean)):
        return False
    # Tire veya eğik çizgi içeren alfanümerik parça kodları (örn. MTP-1302D-2A2V, WH-1000XM5, MHWU4TU/A)
    if "-" in clean or "/" in clean:
        return True
    # En az 6 karakterli, harfle başlayan üretici SKU'ları (örn. A168WA, GA2100)
    if len(clean) >= 6 and clean[0].isalpha():
        return True
    return False


def infer_brand_model_and_name(product_str: str) -> Tuple[str, str, str, List[str]]:
    """Ürün metninden marka, arama/eşleşme anahtarı (`model_code`), görünen ad ve alias çıkarır."""
    # '24 gb' -> '24GB', '1 tb' -> '1TB' normalizasyonu
    normalized_str = re.sub(
        r"\b(\d+(?:[.,]\d+)?)\s+(gb|tb|mb|mah|hz)\b",
        lambda m: f"{m.group(1)}{m.group(2).upper()}",
        product_str.strip(),
        flags=re.IGNORECASE,
    )
    tokens = normalized_str.split()
    if not tokens:
        return "", "", "", []

    upper_first = tokens[0].upper()

    # Tek kelimelik Casio kodu (örn. '/ekle MTP-1302D-2A2V')
    if len(tokens) == 1:
        if any(upper_first.startswith(pref) for pref in CASIO_MODEL_PREFIXES):
            brand = "Casio"
            model_code = upper_first
            name = f"Casio {model_code}"
        else:
            brand = ""
            model_code = tokens[0]
            name = tokens[0]
    else:
        # Bilinen ürün ailesiyle başlıyorsa markayı otomatik tamamla (örn. 'MacBook Pro...' -> Brand='Apple')
        first_low = tokens[0].lower()
        if first_low in ("macbook", "iphone", "ipad", "airpods", "imac"):
            brand = "Apple"
        else:
            brand = tokens[0].capitalize() if tokens[0].islower() else tokens[0]

        sku_tokens = [t for t in tokens if _is_true_manufacturer_sku(t)]

        # Eğer sorgu kısa (örn. 'Casio MTP-1302D-2A2V' veya 'Sony WH-1000XM5') ve net bir üretici SKU'su varsa SKU modunu kullan
        non_brand_tokens = [t for t in tokens if t.lower() != brand.lower()]
        if len(sku_tokens) == 1 and len(non_brand_tokens) <= 2:
            best_sku = sku_tokens[0]
            model_code = best_sku.upper() if ("-" in best_sku or "/" in best_sku or best_sku.isupper()) else best_sku
        else:
            # Çok kelimeli tanımlayıcı ürün (örn. 'Apple MacBook Pro M6 24GB RAM 1TB SSD'):
            # Tüm ayırt edici kelimeleri koru, yalnızca gereksiz 'Ram'/'Ssd' dolgu kelimelerini arama anahtarından çıkar
            search_tokens: List[str] = []
            if tokens[0].lower() != brand.lower():
                search_tokens.append(brand)
            for tok in tokens:
                if tok.lower() in SEARCH_FILLER_WORDS:
                    continue
                if NON_SKU_SPEC_RE.match(tok):
                    search_tokens.append(tok.upper())
                else:
                    search_tokens.append(tok)
            model_code = " ".join(search_tokens).strip()

        # Görünen adı temiz biçimlendir
        pretty_tokens: List[str] = []
        for tok in tokens:
            if tok.lower() in ("ram", "ssd", "hdd") or NON_SKU_SPEC_RE.match(tok):
                pretty_tokens.append(tok.upper())
            elif tok.islower():
                pretty_tokens.append(tok.capitalize())
            else:
                pretty_tokens.append(tok)
        name = " ".join(pretty_tokens)
        if brand and not name.lower().startswith(brand.lower()):
            name = f"{brand} {name}"

    aliases: List[str] = []
    up_code = model_code.upper()
    if " " not in model_code and (
        brand.lower() == "casio" or any(up_code.startswith(p) for p in CASIO_MODEL_PREFIXES)
    ) and "-" in up_code:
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
        "📉 <b>Son 30 Gün En Düşük Fiyat Kuralıyla Ekle:</b>\n"
        "<code>/ekle Apple MacBook Pro M6 24GB 1TB son 30 gün en düşük fiyat</code>\n\n"
        "🎯 <b>Hedef Fiyat / Taksit / İndirim Kurallı Ekle:</b>\n"
        "<code>/ekle Casio A168WA | fiyat:2200 | taksit:3</code>\n"
        "<code>/ekle Sony WH-1000XM5 | fiyat:13500 | taksit:6 | indirim:15</code>\n\n"
        "⚙️ <b>Mevcut Ürünün Kuralını Güncelle:</b>\n"
        "<code>/kural 1 | fiyat:5500 | taksit:6</code>\n"
        "<code>/kural 1 | dip:30</code>  veya  <code>/kural 1 | sifirla</code>\n\n"
        "🗑️ <b>Takibi Bırak / Sil:</b>\n"
        "<code>/sil MTP-E735D-1AV</code>  <i>(veya sıra no: <code>/sil 4</code>)</i>\n\n"
        "🧠 <b>Çift AI Modelli Derin Araştırma (Takibe Eklemeden):</b>\n"
        "<code>/arastir Apple MacBook Pro M6 24GB 1TB</code>\n\n"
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
            low_s = ""
            if prod.rules.lowest_ndays and st.get("historical_nday_low_tl"):
                low_s = f" | {prod.rules.lowest_ndays}g Dip: {format_price_tl(st.get('historical_nday_low_tl'))}"
            status_txt = f"🟢 Stokta ({price_s} - {store_s}{low_s})"
        else:
            status_txt = "🔴 Tükendi"
        lines.append(
            f"<b>{idx}.</b> {html.escape(prod.name)}\n"
            f"   └ {html.escape(status_txt)} | 🎯 {html.escape(prod.rules.summary_label())}"
        )
    lines.append("\n🗑️ Silmek için: <code>/sil NUMARA</code> veya <code>/sil MODEL</code>")
    return "\n".join(lines)


def apply_command_effect(
    text: str,
    config_data: Dict[str, Any],
    state_products: Dict[str, Any],
) -> CommandEffect:
    stripped = text.strip()
    if not stripped:
        return CommandEffect()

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
            "arastir": "/arastir",
            "araştır": "/arastir",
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
                    "• <code>/sil NUMARA</code> — Ürünü takipten çıkar\n"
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
            reply_html="🔎 <b>Anlık tarama başlatıldı!</b> 16 site kontrol ediliyor ve sonuçlar ikinci AI modelinde doğrulanıyor...",
            trigger_full_scan=True,
        )

    if cmd_raw in ("/arastir", "/araştır", "/research"):
        if not arg_text:
            return CommandEffect(
                reply_html="⚠️ Araştırılacak ürünü yazın.\nÖrnek: <code>/arastir Apple MacBook Pro M6 24GB 1TB</code>"
            )
        return CommandEffect(
            reply_html=(
                f"🧠 <b>Derin Araştırma Başlatıldı:</b> <i>{html.escape(arg_text)}</i>\n"
                f"1️⃣ Planlayıcı Model (<code>GPT-4o-mini</code>) sorgu varyantlarını çıkarıyor...\n"
                f"2️⃣ 16 mağaza &amp; fiyat geçmişi taranıyor...\n"
                f"3️⃣ Hakem Model (<code>Llama-3.3-70B</code>) sonuçların doğruluğunu denetliyor..."
            ),
            research_query=arg_text,
        )

    if cmd_raw in ("/ekle", "/add", "/takip"):
        if not arg_text:
            return CommandEffect(
                reply_html=(
                    "⚠️ Lütfen eklenecek ürünü yazın.\n"
                    "Örnek: <code>/ekle Casio MTP-1302D-2A2V</code>\n"
                    "Dip Fiyat: <code>/ekle Apple MacBook Pro M6 24GB 1TB son 30 gün en düşük fiyat</code>"
                )
            )
        clean_prod, rules_patch, direct_urls, _ = parse_rule_modifiers(arg_text)
        clean_prod, typo_fixes = normalize_product_typos(clean_prod)
        typo_note = ("\n✏️ Düzeltildi: " + ", ".join(typo_fixes)) if typo_fixes else ""
        if not clean_prod:
            return CommandEffect(
                reply_html="⚠️ Ürün adı veya model kodu algılanamadı. Örnek: <code>/ekle Casio A168WA</code>"
            )

        brand, model_code, display_name, aliases = infer_brand_model_and_name(clean_prod)

        # Model A (GPT-4o-mini) aktifse doğal dil sorgusunu derin araştırma planıyla zenginleştir
        search_queries: List[str] = [model_code]
        exclude_terms: List[str] = []
        planner_badge = typo_note
        ai_plan = plan_product_research_with_ai(arg_text)
        if ai_plan and ai_plan.primary_query and not NON_SKU_SPEC_RE.match(ai_plan.primary_query.strip()):
            if ai_plan.brand and not brand:
                brand = ai_plan.brand
            if ai_plan.canonical_name and len(ai_plan.canonical_name) >= len(model_code):
                display_name = ai_plan.canonical_name
            # Deterministik model_code zaten geçerliyse koru, AI'ın alternatif sorgularını çoklu aramaya ekle
            for q_cand in [model_code, ai_plan.primary_query, *ai_plan.alternative_queries]:
                qc = q_cand.strip()
                if qc and not NON_SKU_SPEC_RE.match(qc) and qc not in search_queries:
                    search_queries.append(qc)
            exclude_terms = ai_plan.exclude_terms
            for rk, rv in ai_plan.rules_patch.items():
                if rv is not None and rules_patch.get(rk) is None:
                    rules_patch[rk] = rv
            if ai_plan.planner_model:
                planner_badge += f"\n🧠 Planlayıcı AI: <code>{html.escape(ai_plan.planner_model)}</code> + Hakem AI doğrulaması aktif"

        existing_idx = find_product_index(raw_products, model_code)

        base_rules: Dict[str, Any] = {
            "notify_on_stock": True,
            "max_price_tl": None,
            "min_discount_pct": None,
            "reference_price_tl": None,
            "min_installments": None,
            "lowest_ndays": None,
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
            pid = str(entry.get("id") or "")
            if pid in state_products:
                state_products[pid]["was_qualifying"] = False
            rule_label = ProductRules.from_dict(entry["rules"]).summary_label()
            return CommandEffect(
                reply_html=(
                    f"♻️ <b>Zaten listedeydi, kuralları güncellendi:</b>\n"
                    f"📦 {html.escape(entry.get('name', model_code))}\n"
                    f"🔎 Arama Anahtarı: <code>{html.escape(entry.get('model_code', ''))}</code>\n"
                    f"🎯 Kural: {html.escape(rule_label)}\n"
                    f"⏳ Şimdi anlık taraması yapılıyor..."
                ),
                config_changed=True,
                added_or_updated_product_id=pid,
            )

        prod_id = slugify_id(model_code if brand.lower() in model_code.lower() else f"{brand}-{model_code}")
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
            "search_queries": search_queries,
            "exclude_terms": exclude_terms,
            "direct_urls": direct_urls,
            "notes": "Telegram üzerinden anlık eklendi.",
            "rules": base_rules,
        }
        raw_products.append(new_entry)
        rule_label = ProductRules.from_dict(base_rules).summary_label()
        return CommandEffect(
            reply_html=(
                f"✅ <b>Takip listesine eklendi:</b>\n"
                f"📦 {html.escape(display_name)}\n"
                f"🔎 Arama Anahtarı: <code>{html.escape(model_code)}</code>\n"
                f"🎯 Kural: {html.escape(rule_label)}{planner_badge}\n"
                f"⏳ İlk taraması ve çapraz model doğrulaması yapılıyor..."
            ),
            config_changed=True,
            added_or_updated_product_id=prod_id,
        )

    if cmd_raw in ("/sil", "/cikar", "/çıkar", "/durdur", "/birak", "/bırak", "/remove", "/del"):
        if not arg_text:
            return CommandEffect(
                reply_html=(
                    "⚠️ Lütfen takipten çıkarılacak ürünün liste numarasını veya model kodunu yazın.\n"
                    "Örnek: <code>/sil 4</code> veya <code>/sil MTP-E735D-1AV</code>"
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
                    "⚠️ Kullanım: <code>/kural NUMARA | fiyat:5500 | taksit:6</code>\n"
                    "Son 30 gün dip fiyat için: <code>/kural NUMARA | dip:30</code>\n"
                    "Sadece stok moduna döndürmek için: <code>/kural NUMARA | sifirla</code>"
                )
            )
        clean_prod, rules_patch, direct_urls, reset_rules = parse_rule_modifiers(arg_text)
        idx = find_product_index(raw_products, clean_prod)
        if idx is None:
            return CommandEffect(
                reply_html=(
                    f"❌ <code>{html.escape(clean_prod or arg_text)}</code> ile eşleşen ürün bulunamadı.\n"
                    f"<code>/liste</code> yazarak sıra numarasıyla (örn: <code>/kural 1 | fiyat:5000</code>) deneyebilirsiniz."
                )
            )
        entry = raw_products[idx]
        rules_dict = entry.setdefault("rules", {"notify_on_stock": True})
        if reset_rules:
            rules_dict["max_price_tl"] = None
            rules_dict["min_discount_pct"] = None
            rules_dict["min_installments"] = None
            rules_dict["lowest_ndays"] = None
            rules_dict["official_sellers_only"] = False
        rules_dict.update(rules_patch)
        if direct_urls:
            entry.setdefault("direct_urls", {}).update(direct_urls)
        pid = str(entry.get("id") or "")
        if pid in state_products:
            state_products[pid]["was_qualifying"] = False
        rule_label = ProductRules.from_dict(rules_dict).summary_label()
        return CommandEffect(
            reply_html=(
                f"⚙️ <b>Kural güncellendi:</b>\n"
                f"📦 {html.escape(str(entry.get('name')))}\n"
                f"🎯 Yeni Kural: {html.escape(rule_label)}\n"
                f"⏳ Yeni kurala göre kontrol ediliyor..."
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
    eff = apply_command_effect(text, config_data, state_products)
    return eff.reply_html, eff.config_changed
