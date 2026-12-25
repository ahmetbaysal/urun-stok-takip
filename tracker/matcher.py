"""Akıllı model kodu ve çok kelimeli ürün başlığı eşleştirici.

İki farklı ürün tipini yüksek doğrulukla eşleştirir:
1. Tekil Model/SKU Kodu (örn. `MTP-E735AR-1AV`, `WH-1000XM5`, `MHWU4TU/A`):
   - Casio distribütör eklerini (`DF`, `UDF`, `EF`, `ER`) tanır; yakın kodları (`D-1AV` vs `AR-1AV`) kesin sınırla ayırır.
2. Çok Kelimeli Tanımlayıcı Ürün Arama Sorgusu (örn. `Apple MacBook Pro M6 24GB 1TB`, `iPhone 16 Pro 256GB`):
   - Tüm temel model/özellik kelimelerinin (`MacBook`, `Pro`, `M6`, `24 GB` / `24GB`, `1 TB` / `1TB`) aynı ilanda
     yer almasını zorunlu kılar.
   - `24GB` gibi tek bir donanım birimi yüzünden Lenovo/Asus gibi farklı marka ürünlerin eşleşmesini kesin olarak engeller.
   - Kılıf, ekran koruyucu, adaptör, kordon ve outlet ilanlarını otomatik filtreler.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Pattern

REGIONAL_SUFFIX_PATTERN = r"(?:U?DF|E[FR]|CF|JF)?"

ACCESSORY_KEYWORDS = (
    "yedek kordon",
    "saat kordonu",
    "kayış",
    "ekran koruyucu",
    "notebook-ekran-koruyucu",
    "koruyucu film",
    "kırılmaz cam",
    "kılıf",
    "kilif",
    "taşıma çantası",
    "laptop çantası",
    "sticker",
    "kaplama",
    "klavye koruyucu",
    "_outlet",
    "outlet-saat",
)

# Çok kelimeli aramalarda başlıkta yazılmayabilen dolgu kelimeler
OPTIONAL_FILLER_TOKENS = {
    "ram",
    "ssd",
    "hdd",
    "bellek",
    "depolama",
    "hafıza",
    "hafiza",
    "laptop",
    "notebook",
    "bilgisayar",
    "kol",
    "saati",
    "saat",
    "erkek",
    "kadın",
    "kadin",
}

# Alt ürün ailesi zaten markayı kesin belirliyorsa (örn. 'MacBook' -> 'Apple'),
# bazı siteler başlıkta 'Apple' yazmayıp sadece 'MacBook Pro M6...' yazdığı için markayı örtük doğrular
APPLE_SUBFAMILIES = {"macbook", "iphone", "ipad", "airpods", "imac", "mac"}

RIVAL_TECH_BRANDS = {
    "lenovo",
    "asus",
    "acer",
    "dell",
    "hp",
    "msi",
    "monster",
    "casper",
    "huawei",
    "xiaomi",
    "oppo",
    "vivo",
    "realme",
    "honor",
    "exper",
    "gigabyte",
    "razer",
    "toshiba",
}

UNIT_TOKEN_RE = re.compile(
    r"^(\d+(?:[.,]\d+)?)(gb|tb|mb|mah|hz|ghz|mhz|inc|inç|mm|cm|w)$",
    re.IGNORECASE,
)


def is_descriptive_query(model_code: str) -> bool:
    """Model kodu boşluk içeriyorsa çok kelimeli ürün tanımıdır (örn. 'Apple MacBook Pro M6 24GB 1TB')."""
    return " " in model_code.strip()


def build_model_regex(model_code: str, extra_aliases: Iterable[str] = ()) -> Pattern[str]:
    """Tekil SKU / model kodu ve alternatif yazımları için sınır korumalı regex derler."""
    candidates: List[str] = [model_code.strip()]
    for alias in extra_aliases:
        if alias and alias.strip():
            candidates.append(alias.strip())

    patterns: List[str] = []
    for code in candidates:
        tokens = [re.escape(tok) for tok in re.split(r"[\s\-_]+", code.upper()) if tok]
        if not tokens:
            continue
        joined = r"[\s\-_]*".join(tokens)
        pat = rf"(?<![A-Z0-9]){joined}{REGIONAL_SUFFIX_PATTERN}(?![A-Z0-9])"
        patterns.append(pat)

    combined = "|".join(patterns)
    return re.compile(combined, re.IGNORECASE)


def _normalize_turkish_ascii(text: str) -> str:
    table = str.maketrans("çğıöşüÇĞİÖŞÜ", "cgiosuCGIOSU")
    return text.translate(table).lower()


def _matches_descriptive_tokens(text: str, query: str) -> bool:
    """Çok kelimeli ürün sorgusundaki tüm zorunlu kelimelerin ve birimlerin metinde geçtiğini doğrular."""
    norm_text = _normalize_turkish_ascii(text)
    norm_query = _normalize_turkish_ascii(query)

    # '24 gb' gibi ayrı yazılmış birimleri sorgu içinde '24gb' olarak birleştir
    norm_query = re.sub(
        r"\b(\d+(?:[.,]\d+)?)\s+(gb|tb|mb|mah|hz|ghz|mhz|inc)\b",
        r"\1\2",
        norm_query,
    )

    raw_tokens = [t for t in re.split(r"[\s,;]+", norm_query) if t]
    if not raw_tokens:
        return False

    has_apple_family = any(t in APPLE_SUBFAMILIES for t in raw_tokens)
    wants_apple = ("apple" in raw_tokens) or has_apple_family

    # Kullanıcı Apple/MacBook/iPhone istediyse rakip marka geçen ilanları (örn. Lenovo, Asus, HP) anında reddet!
    if wants_apple:
        for rival in RIVAL_TECH_BRANDS:
            if re.search(rf"(?<![a-z0-9]){re.escape(rival)}(?![a-z0-9])", norm_text):
                return False

    # '... uyumlu kılıf/koruyucu' tarzı yan sanayi aksesuar ilanlarını reddet
    if "uyumlu" not in raw_tokens and re.search(r"\buyumlu\b", norm_text):
        return False

    required_checks = 0
    for tok in raw_tokens:
        if tok in OPTIONAL_FILLER_TOKENS:
            continue
        if tok == "apple" and has_apple_family:
            # 'MacBook' veya 'iPhone' eşleşmesi Apple markasını zaten garanti eder
            continue

        required_checks += 1
        unit_m = UNIT_TOKEN_RE.match(tok)
        if unit_m:
            num_part = re.escape(unit_m.group(1).replace(",", "."))
            unit_part = re.escape(unit_m.group(2))
            # Hem '24GB', hem '24 GB', hem de URL içindeki '24-gb' yazımını yakala ('124GB' yakalamaz!)
            pat = rf"(?<![a-z0-9]){num_part}[\s\-_]*{unit_part}(?![a-z0-9])"
            if not re.search(pat, norm_text):
                return False
        else:
            escaped = re.escape(tok)
            pat = rf"(?<![a-z0-9]){escaped}(?![a-z0-9])"
            if not re.search(pat, norm_text):
                return False

    return required_checks > 0


def matches_product_model(text: str, model_code: str, aliases: Iterable[str] = ()) -> bool:
    """Verilen ürün başlığı veya URL'in tam olarak hedef ürüne ait olup olmadığını doğrular."""
    if not text or not model_code:
        return False

    lowered = text.lower()
    query_low = model_code.lower()
    for kw in ACCESSORY_KEYWORDS:
        if kw in lowered and kw not in query_low:
            return False

    if is_descriptive_query(model_code):
        if _matches_descriptive_tokens(text, model_code):
            return True
        return any(_matches_descriptive_tokens(text, al) for al in aliases if al)

    regex = build_model_regex(model_code, aliases)
    return bool(regex.search(text))
