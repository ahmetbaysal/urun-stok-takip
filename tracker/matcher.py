"""Akıllı model kodu eşleştirici.

Casio ve diğer elektronik/saat markalarında distribütör son eklerini (DF, UDF, EF, ER vb.)
otomatik tanır; ancak yakın model kodlarının (örn. MTP-E735D-1AV ile MTP-E735AR-1AV veya
MTP-E735AR-2A1V ile MTP-E735AR-2A2V) birbirine karışmasını kesin sınır (boundary) kontrolüyle engeller.
"""

from __future__ import annotations

import re
from typing import Iterable, List, Pattern

# Casio bölgesel paketleme / distribütör son ekleri (saatin kendisi birebir aynıdır)
REGIONAL_SUFFIX_PATTERN = r"(?:U?DF|E[FR]|CF|JF)?"


def build_model_regex(model_code: str, extra_aliases: Iterable[str] = ()) -> Pattern[str]:
    """Model kodu ve alternatif yazımları için yanlış-pozitif üretmeyen regex derler."""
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
        # Sol tarafta harf/rakam olmamalı, sağ tarafta sadece opsiyonel distribütör eki olabilir
        pat = rf"(?<![A-Z0-9]){joined}{REGIONAL_SUFFIX_PATTERN}(?![A-Z0-9])"
        patterns.append(pat)

    combined = "|".join(patterns)
    return re.compile(combined, re.IGNORECASE)


def matches_product_model(text: str, model_code: str, aliases: Iterable[str] = ()) -> bool:
    """Verilen ürün başlığı veya URL'in tam olarak hedef modele ait olup olmadığını doğrular."""
    if not text:
        return False
    # Outlet / teşhir / yedek kordon ilanlarını yanlışlıkla ana ürün sanmamak için filtre
    lowered = text.lower()
    excluded_keywords = ("yedek kordon", "saat kordonu", "kayış", "ekran koruyucu", "_outlet", "outlet-saat")
    if any(kw in lowered for kw in excluded_keywords):
        return False
    regex = build_model_regex(model_code, aliases)
    return bool(regex.search(text))
