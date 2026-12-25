"""Akıllı Kural Motoru ve Anti-Spam Durum Hafızası (State Management).

Desteklenen birleşik (composable) kurallar:
1. Sadece stok kontrolü (`notify_on_stock: true`) -> Ürün stoğa girdiğinde bildirir.
2. Son N günün en düşük fiyatı (`lowest_ndays: 30`) -> Akakçe günlük fiyat tablosu + kendi 30 günlük geçmişimize göre
   yalnızca fiyat son N günün en düşük seviyesine eşit veya altına indiğinde bildirir.
3. Hedef fiyat (`max_price_tl: 4500`) -> Ürün stoktaysa VE fiyatı <= 4500 TL ise bildirir.
4. İndirim yüzdesi (`min_discount_pct: 20`) -> Referans/liste veya geçmiş fiyata göre >= %20 indirim varsa bildirir.
5. Taksit şartı (`min_installments: 6`) -> Teklifte en az 6 taksit imkanı varsa bildirir.
6. Sahte/replika ürün filtresi ve durum hafızası (`state.json`).
"""

from __future__ import annotations

from dataclasses import dataclass
import statistics
import time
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
    if offer.price_tl is None or offer.is_official:
        return False
    rules = product.rules
    if rules.anti_fake_min_price_tl is not None and offer.price_tl < rules.anti_fake_min_price_tl:
        return True

    ref = rules.reference_price_tl
    if ref is None and len(all_in_stock_prices) >= 3:
        ref = statistics.median(all_in_stock_prices)
    if ref and offer.price_tl < (ref * 0.45):
        return True
    return False


def compute_rolling_nday_low(
    price_samples: List[Dict[str, Any]],
    ndays: int,
    now_epoch: int,
) -> Optional[float]:
    """Kendi kaydettiğimiz geçmiş fiyat örneklerinden son N günün en düşük fiyatını hesaplar."""
    cutoff = now_epoch - (ndays * 86400)
    vals = [
        float(s["price"])
        for s in price_samples
        if isinstance(s, dict) and s.get("price") is not None and int(s.get("epoch", 0)) >= cutoff
    ]
    return min(vals) if vals else None


def offer_matches_rules(
    offer: Offer,
    product: ProductConfig,
    historical_ref_price: Optional[float],
    tracked_nday_low: Optional[float],
    has_prior_history: bool,
) -> Tuple[bool, List[str]]:
    """Tek bir stok teklifinin tüm aktif kuralları sağlayıp sağlamadığını denetler."""
    if not offer.in_stock:
        return False, []

    rules = product.rules
    reasons: List[str] = []

    if rules.official_sellers_only and not offer.is_official:
        return False, []

    # 1. Son N günün en düşük fiyatı kuralı (opsiyonel)
    if rules.lowest_ndays is not None:
        if offer.price_tl is None:
            return False, []
        candidates = [x for x in (offer.historical_low_tl, tracked_nday_low) if x is not None and x > 0]
        if not candidates:
            # Henüz geçmiş tablo verisi yoksa ilk gözlemi baz fiyat olarak kaydet, sahte alarm üretme
            return False, []
        # Eğer Akakçe'de sadece bugünün tek satırı varsa ve kendi geçmişimiz de yoksa henüz düşüş teyit edilemez
        if offer.historical_days_count <= 1 and not has_prior_history:
            return False, []
        nday_low = min(candidates)
        if offer.price_tl > nday_low:
            return False, []
        reasons.append(
            f"Son {rules.lowest_ndays} günün en düşük fiyatı yakalandı (≤ {format_price_tl(nday_low)})"
        )

    # 2. Hedef fiyat kuralı (opsiyonel)
    if rules.max_price_tl is not None:
        if offer.price_tl is None or offer.price_tl > rules.max_price_tl:
            return False, []
        reasons.append(f"Hedef fiyat sağlandı (≤ {format_price_tl(rules.max_price_tl)})")

    # 3. Minimum indirim yüzdesi kuralı (opsiyonel)
    if rules.min_discount_pct is not None:
        ref_base = rules.reference_price_tl or historical_ref_price
        disc = offer.effective_discount_pct(ref_base)
        if disc is None or disc < rules.min_discount_pct:
            return False, []
        reasons.append(f"%{disc:g} indirim yakalandı")

    # 4. Minimum taksit sayısı kuralı (opsiyonel)
    if rules.min_installments is not None:
        if (offer.installments or 0) < rules.min_installments:
            return False, []
        reasons.append(f"{offer.installments} taksit uygun")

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
    now_epoch = int(time.time())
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
    prev_samples: List[Dict[str, Any]] = list(product_state.get("price_samples") or [])
    ndays_window = product.rules.lowest_ndays or 30
    tracked_nday_low = compute_rolling_nday_low(prev_samples, ndays_window, now_epoch)
    has_prior_history = len(prev_samples) > 0

    qualifying: List[Offer] = []
    best_reasons: List[str] = []
    for off in valid_in_stock:
        ok, r_list = offer_matches_rules(
            off,
            product,
            historical_ref,
            tracked_nday_low=tracked_nday_low,
            has_prior_history=has_prior_history,
        )
        if ok:
            qualifying.append(off)
            if not best_reasons:
                best_reasons = r_list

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
            should_notify = True
            trigger_reason = ", ".join(best_reasons)
        elif now_official_in_stock and not prev_official_in_stock:
            official_best = next((o for o in qualifying if o.is_official), best_offer)
            best_offer = official_best
            should_notify = True
            trigger_reason = f"Resmi satıcı stoğuna girdi ({best_offer.platform})"
        elif (
            prev_notified_price is not None
            and best_offer.price_tl is not None
            and (
                (product.rules.lowest_ndays is not None and best_offer.price_tl < prev_notified_price)
                or (
                    product.rules.re_alert_price_drop_pct > 0
                    and ((prev_notified_price - best_offer.price_tl) / prev_notified_price) * 100.0
                    >= product.rules.re_alert_price_drop_pct
                )
            )
        ):
            drop_pct = ((prev_notified_price - best_offer.price_tl) / prev_notified_price) * 100.0
            should_notify = True
            trigger_reason = (
                f"Yeni dip fiyat! %{drop_pct:.1f} daha düştü "
                f"({format_price_tl(prev_notified_price)} → {format_price_tl(best_offer.price_tl)})"
            )

    current_best_any = valid_in_stock[0] if valid_in_stock else None
    best_any_price = current_best_any.price_tl if current_best_any else None

    # Güncel fiyat örneğini son 45 günlük pencereyle sakla (gün bazında en düşüğü tutarak şişmeyi önle)
    today_key = timestamp_iso.split(" ")[0]
    cutoff_45d = now_epoch - (45 * 86400)
    cleaned_samples = [
        s for s in prev_samples if isinstance(s, dict) and int(s.get("epoch", 0)) >= cutoff_45d
    ]
    if best_any_price is not None:
        if cleaned_samples and cleaned_samples[-1].get("date") == today_key:
            if best_any_price < float(cleaned_samples[-1]["price"]):
                cleaned_samples[-1]["price"] = best_any_price
                cleaned_samples[-1]["epoch"] = now_epoch
        else:
            cleaned_samples.append({"date": today_key, "epoch": now_epoch, "price": best_any_price})

    # Bilinen en düşük N-günlük fiyatı (Akakçe geçmişi + kendi kaydımız) state'e yaz
    akakce_lows = [o.historical_low_tl for o in valid_in_stock if o.historical_low_tl is not None]
    akakce_low_dates = [o.historical_low_date for o in valid_in_stock if o.historical_low_date]
    combined_low_candidates = [
        x for x in ([min(akakce_lows)] if akakce_lows else []) + ([tracked_nday_low] if tracked_nday_low else [])
        if x is not None
    ]
    known_nday_low = min(combined_low_candidates) if combined_low_candidates else best_any_price
    known_nday_low_date = akakce_low_dates[0] if akakce_low_dates else today_key

    lowest_ever = product_state.get("lowest_price_tl")
    if known_nday_low is not None:
        lowest_ever = min(lowest_ever, known_nday_low) if lowest_ever is not None else known_nday_low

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
        "historical_nday_low_tl": known_nday_low,
        "historical_nday_low_date": known_nday_low_date,
        "lowest_price_tl": lowest_ever,
        "highest_price_tl": highest_ever,
        "last_notified_at": timestamp_iso if should_notify else product_state.get("last_notified_at"),
        "last_notified_price_tl": (
            best_offer.price_tl if (should_notify and best_offer) else prev_notified_price
        ),
        "last_notified_store": (
            best_offer.seller if (should_notify and best_offer) else product_state.get("last_notified_store")
        ),
        "price_samples": cleaned_samples,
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
