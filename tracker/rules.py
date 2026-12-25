"""Akıllı Kural Motoru ve Anti-Spam Durum Hafızası (State Management).

Desteklenen birleşik (composable) kurallar:
1. Sadece stok kontrolü (`notify_on_stock: true`, diğerleri `null`) -> Ürün stoğa girdiğinde bildirir.
2. Hedef fiyat (`max_price_tl: 4500`) -> Ürün stoktaysa VE fiyatı <= 4500 TL ise bildirir.
3. İndirim yüzdesi (`min_discount_pct: 20`) -> Referans/liste veya geçmiş fiyata göre >= %20 indirim varsa bildirir.
4. Taksit şartı (`min_installments: 6`) -> Teklifte en az 6 taksit imkanı varsa bildirir (Hedef fiyatla birlikte çalışır:
   örneğin "5.500 TL altına düşsün VE en az 6 taksit yapılabilsin").
5. Sahte/replika ürün filtresi (`anti_fake_min_price_tl` veya medyanın %45'inden aşırı ucuz bilinmeyen satıcı koruması).
6. Durum hafızası (`state.json`): Aynı stok için her 30 dakikada bir tekrar mesaj atmaz; yalnızca:
   - Ürün tükenmişken yeniden stoğa girdiğinde,
   - Resmi distribütörde (Ersa Saat / ShopCasio) ilk kez stoğa girdiğinde, veya
   - Son bildirilen fiyata göre belirgin ek indirim (`re_alert_price_drop_pct`) oluştuğunda yeni bildirim gönderir.
"""

from __future__ import annotations

from dataclasses import dataclass
import statistics
from typing import Any, Dict, List, Optional, Tuple

from .models import Offer, ProductConfig, format_price_tl


@dataclass
class AlertDecision:
    """Kural motorunun bir ürün için verdiği bildirim kararı."""

    should_notify: bool
    reason: str
    best_matching_offer: Optional[Offer]
    qualifying_offers: List[Offer]
    filtered_suspicious_offers: List[Offer]


def is_suspicious_fake_offer(
    offer: Offer,
    product: ProductConfig,
    all_in_stock_prices: List[float],
) -> bool:
    """Piyasa ortalamasının anormal altında kalan sahte/replika ilanları tespit eder."""
    if offer.price_tl is None or offer.is_official:
        return False
    rules = product.rules
    if rules.anti_fake_min_price_tl is not None and offer.price_tl < rules.anti_fake_min_price_tl:
        return True

    # En az 3 fiyat noktası veya referans fiyat varsa %45 altı anormal ucuz ilanları koru
    ref = rules.reference_price_tl
    if ref is None and len(all_in_stock_prices) >= 3:
        ref = statistics.median(all_in_stock_prices)
    if ref and offer.price_tl < (ref * 0.45):
        return True
    return False


def offer_matches_rules(
    offer: Offer,
    product: ProductConfig,
    historical_ref_price: Optional[float],
) -> Tuple[bool, List[str]]:
    """Tek bir stok teklifinin kullanıcının belirlediği tüm aktif kuralları sağlayıp sağlamadığını denetler."""
    if not offer.in_stock:
        return False, []

    rules = product.rules
    reasons: List[str] = []

    if rules.official_sellers_only and not offer.is_official:
        return False, []

    # 1. Hedef fiyat kuralı (opsiyonel)
    if rules.max_price_tl is not None:
        if offer.price_tl is None or offer.price_tl > rules.max_price_tl:
            return False, []
        reasons.append(f"Hedef fiyat sağlandı (≤ {format_price_tl(rules.max_price_tl)})")

    # 2. Minimum indirim yüzdesi kuralı (opsiyonel)
    if rules.min_discount_pct is not None:
        ref_base = rules.reference_price_tl or historical_ref_price
        disc = offer.effective_discount_pct(ref_base)
        if disc is None or disc < rules.min_discount_pct:
            return False, []
        reasons.append(f"%{disc:g} indirim yakalandı")

    # 3. Minimum taksit sayısı kuralı (opsiyonel)
    if rules.min_installments is not None:
        if (offer.installments or 0) < rules.min_installments:
            return False, []
        reasons.append(f"{offer.installments} taksit uygun")

    # Hiçbir fiyat/indirim/taksit filtresi yoksa ve stok bildirimi açıksa -> Stokta olması yeterli
    if not reasons:
        if not rules.notify_on_stock:
            return False, []
        reasons.append("Stoğa girdi")

    return True, reasons


def evaluate_product_alerts(
    product: ProductConfig,
    offers: List[Offer],
    product_state: Dict[str, Any],
    timestamp_iso: str,
    force_notify: bool = False,
) -> Tuple[AlertDecision, Dict[str, Any]]:
    """Ürünün tüm tekliflerini değerlendirir, state'i günceller ve Telegram bildirim kararını döndürür."""
    in_stock_offers = [o for o in offers if o.in_stock]
    raw_prices = [o.price_tl for o in in_stock_offers if o.price_tl is not None]

    valid_in_stock: List[Offer] = []
    suspicious: List[Offer] = []
    for off in in_stock_offers:
        if is_suspicious_fake_offer(off, product, raw_prices):
            suspicious.append(off)
        else:
            valid_in_stock.append(off)

    historical_ref = product_state.get("last_seen_best_price_tl") or product_state.get("highest_price_tl")

    qualifying: List[Offer] = []
    best_reasons: List[str] = []
    for off in valid_in_stock:
        ok, r_list = offer_matches_rules(off, product, historical_ref)
        if ok:
            qualifying.append(off)
            if not best_reasons:
                best_reasons = r_list

    # En iyi eşleşen teklifi seç (fiyatı bilinen en ucuz, eşitse resmi satıcı)
    qualifying.sort(
        key=lambda o: (
            o.price_tl if o.price_tl is not None else 999_999_999.0,
            not o.is_official,
        )
    )
    best_offer = qualifying[0] if qualifying else None

    was_qualifying = bool(product_state.get("was_qualifying", False))
    prev_notified_price = product_state.get("last_notified_price_tl")
    prev_official_in_stock = bool(product_state.get("official_in_stock", False))
    now_official_in_stock = any(o.is_official for o in qualifying)

    should_notify = False
    trigger_reason = ""

    if best_offer is not None:
        if force_notify:
            should_notify = True
            trigger_reason = "Manuel bildirim testi (" + ", ".join(best_reasons) + ")"
        elif not was_qualifying:
            # Tükenmişken (veya ilk taramada) koşulu sağlayarak stoğa girdi!
            should_notify = True
            trigger_reason = ", ".join(best_reasons)
        elif now_official_in_stock and not prev_official_in_stock:
            # Daha önce pazaryerinde varken şimdi Resmi Distribütör'de (Ersa Saat / ShopCasio) stoğa girdi!
            official_best = next((o for o in qualifying if o.is_official), best_offer)
            best_offer = official_best
            should_notify = True
            trigger_reason = f"Resmi distribütör stoğuna girdi ({best_offer.platform})"
        elif (
            prev_notified_price is not None
            and best_offer.price_tl is not None
            and product.rules.re_alert_price_drop_pct > 0
        ):
            drop_pct = ((prev_notified_price - best_offer.price_tl) / prev_notified_price) * 100.0
            if drop_pct >= product.rules.re_alert_price_drop_pct:
                should_notify = True
                trigger_reason = f"Fiyat %{drop_pct:.1f} daha düştü ({format_price_tl(prev_notified_price)} → {format_price_tl(best_offer.price_tl)})"

    # Güncel ürün durumunu hazırla
    current_best_any = valid_in_stock[0] if valid_in_stock else None
    best_any_price = current_best_any.price_tl if current_best_any else None

    lowest_ever = product_state.get("lowest_price_tl")
    if best_any_price is not None:
        lowest_ever = min(lowest_ever, best_any_price) if lowest_ever is not None else best_any_price

    highest_ever = product_state.get("highest_price_tl")
    if best_any_price is not None:
        highest_ever = max(highest_ever, best_any_price) if highest_ever is not None else best_any_price

    new_state: Dict[str, Any] = {
        "product_id": product.id,
        "model_code": product.model_code,
        "name": product.name,
        "in_stock": bool(valid_in_stock),
        "was_qualifying": bool(qualifying),
        "official_in_stock": now_official_in_stock,
        "offer_count": len(valid_in_stock),
        "last_checked_at": timestamp_iso,
        "last_seen_in_stock_at": timestamp_iso if valid_in_stock else product_state.get("last_seen_in_stock_at"),
        "last_seen_best_price_tl": best_any_price if best_any_price is not None else product_state.get("last_seen_best_price_tl"),
        "last_seen_best_store": current_best_any.seller if current_best_any else product_state.get("last_seen_best_store"),
        "last_seen_best_url": current_best_any.url if current_best_any else product_state.get("last_seen_best_url"),
        "lowest_price_tl": lowest_ever,
        "highest_price_tl": highest_ever,
        "last_notified_at": timestamp_iso if should_notify else product_state.get("last_notified_at"),
        "last_notified_price_tl": (
            best_offer.price_tl if (should_notify and best_offer) else prev_notified_price
        ),
        "last_notified_store": (
            best_offer.seller if (should_notify and best_offer) else product_state.get("last_notified_store")
        ),
    }

    return (
        AlertDecision(
            should_notify=should_notify,
            reason=trigger_reason,
            best_matching_offer=best_offer,
            qualifying_offers=qualifying,
            filtered_suspicious_offers=suspicious,
        ),
        new_state,
    )
