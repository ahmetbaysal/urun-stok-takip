"""GitHub Ana Ekran (README.md) Canlı Dashboard ve CSV Geçmiş Kayıt Üreticisi.

Ana repoda her tarama sonrası güncel tutulacak bölümler:
1. Takip Edilen Ürünlerin Anlık Stok / En İyi Fiyat / Kural Durumu
2. Hangi Ürün, Ne Zaman, Nerede, Kaç TL'ye Bulundu? (Canlı Geçmiş Tablosu + data/findings_history.csv)
3. Kontrol Edilen Siteler ve Tarama Yöntemleri / Durumları
"""

from __future__ import annotations

import csv
import os
from typing import Any, Dict, List

from .models import Offer, ProductConfig, SiteScanStatus, format_price_tl

DASHBOARD_START = "<!-- LIVE_DASHBOARD_START -->"
DASHBOARD_END = "<!-- LIVE_DASHBOARD_END -->"

CSV_HEADERS = [
    "Tarih_TR",
    "Model_Kodu",
    "Urun_Adi",
    "Platform",
    "Satici",
    "Fiyat_TL",
    "Taksit_Bilgisi",
    "Stok_Detayi",
    "Urun_Linki",
]


def append_findings_to_csv(
    csv_path: str,
    timestamp_tr: str,
    offers_by_product: Dict[str, List[Offer]],
    max_offers_per_product_per_scan: int = 3,
) -> List[Dict[str, str]]:
    """Stokta bulunan ürünleri CSV geçmişine yazar (aynı gün aynı mağaza+fiyat tekrarını şişirmeden)."""
    os.makedirs(os.path.dirname(csv_path), exist_ok=True)
    existing_rows: List[Dict[str, str]] = []
    if os.path.exists(csv_path):
        with open(csv_path, "r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            existing_rows = list(reader)

    # Son kayıtlarda aynı (Model, Satıcı, Fiyat) zaten en son satır olarak girildiyse gereksiz tekrar satırı açma;
    # ancak fiyat değiştiyse veya yeni mağazada bulunduysa yeni satır ekle!
    latest_signature_by_model_seller: Dict[str, str] = {}
    for row in existing_rows:
        sig_key = f"{row.get('Model_Kodu')}|{row.get('Satici')}"
        latest_signature_by_model_seller[sig_key] = str(row.get("Fiyat_TL") or "")

    new_rows: List[Dict[str, str]] = []
    for _, prod_offers in offers_by_product.items():
        in_stock = [o for o in prod_offers if o.in_stock]
        # Her farklı platformun (N11, İdefix, Hepsiburada, Ersa Saat, ShopCasio, Pazarama vb.) en ucuz teklifini seç
        selected_offers: List[Offer] = []
        seen_platforms = set()
        for off in in_stock:
            if off.platform not in seen_platforms:
                seen_platforms.add(off.platform)
                selected_offers.append(off)
            if len(selected_offers) >= 8:
                break

        for off in selected_offers:
            price_str = f"{off.price_tl:.2f}" if off.price_tl is not None else "Belirtilmedi"
            sig_key = f"{off.model_code}|{off.seller}"
            if latest_signature_by_model_seller.get(sig_key) == price_str:
                continue
            latest_signature_by_model_seller[sig_key] = price_str
            new_rows.append(
                {
                    "Tarih_TR": timestamp_tr,
                    "Model_Kodu": off.model_code,
                    "Urun_Adi": off.product_name,
                    "Platform": off.platform,
                    "Satici": off.seller,
                    "Fiyat_TL": price_str,
                    "Taksit_Bilgisi": off.installment_note or "—",
                    "Stok_Detayi": off.stock_note or "Stokta",
                    "Urun_Linki": off.url,
                }
            )

    all_rows = existing_rows + new_rows
    if not os.path.exists(csv_path) or new_rows:
        with open(csv_path, "w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
            writer.writeheader()
            writer.writerows(all_rows)

    return all_rows


def render_live_dashboard_markdown(
    timestamp_tr: str,
    products: List[ProductConfig],
    offers_by_product: Dict[str, List[Offer]],
    state_products: Dict[str, Any],
    site_registry: Dict[str, SiteScanStatus],
    history_rows: List[Dict[str, str]],
) -> str:
    """README.md içerisine gömülecek canlı Markdown tablolarını üretir."""
    lines: List[str] = [
        f"> 🕒 **Son Otomatik Tarama (Türkiye Saati):** `{timestamp_tr}` | 🧠 **Çift Modelli AI Doğrulama:** `GPT-4o-mini` (Planlayıcı) + `Llama-3.3-70B` (Bağımsız Hakem)",
        "",
        "### 📦 Takip Edilen Ürünler — Anlık Stok & Fiyat Durumu",
        "",
        "| Model Kodu / Sorgu | Ürün Adı | Durum | En Uygun Fiyat | Mağaza / Satıcı | Taksit | Aktif Kural | AI Doğrulama |",
        "|---|---|---|---|---|---|---|---|",
    ]

    for prod in products:
        p_offers = [o for o in offers_by_product.get(prod.id, []) if o.in_stock]
        p_state = state_products.get(prod.id, {})
        if p_offers:
            best = p_offers[0]
            status_badge = f"🟢 **STOKTA** ({len(p_offers)} teklif)"
            price_txt = f"**{format_price_tl(best.price_tl)}**"
            store_link = f"[{best.seller}]({best.url})"
            inst_txt = best.installment_note or "—"
            ai_badge = f"✅ `{best.verified_by_model}`" if best.verified_by_model else (
                f"✅ `{p_state.get('verified_by_model')}`" if p_state.get("verified_by_model") else "🛡️ Deterministik"
            )
        else:
            status_badge = "🔴 Tükendi"
            price_txt = "—"
            store_link = "—"
            inst_txt = "—"
            ai_badge = "—"

        lines.append(
            f"| `{prod.model_code}` | {prod.name} | {status_badge} | {price_txt} | {store_link} | {inst_txt} | {prod.rules.summary_label()} | {ai_badge} |"
        )

    # 2. Bulunan Stok & Fiyat Geçmişi Tablosu
    lines.extend(
        [
            "",
            "### 🧾 Hangi Ürün, Ne Zaman, Nerede, Kaç TL'ye Bulundu? (Güncel Kayıtlar)",
            "",
        ]
    )

    if not history_rows:
        lines.append("_Henüz stokta yakalanan bir ürün kaydı bulunmuyor. İlk stok tespitinde bu tablo otomatik dolacaktır._")
    else:
        lines.extend(
            [
                "| Bulunma Tarihi (TR) | Model | Ürün | Nerede (Mağaza/Satıcı) | Fiyat | Taksit | Stok | Link |",
                "|---|---|---|---|---|---|---|---|",
            ]
        )
        # En yeni kayıt en üstte olacak şekilde son 25 kaydı göster (tümü data/findings_history.csv içinde saklanır)
        for row in reversed(history_rows[-25:]):
            try:
                f_val = float(row.get("Fiyat_TL") or 0)
                p_disp = format_price_tl(f_val) if f_val > 0 else "—"
            except ValueError:
                p_disp = row.get("Fiyat_TL") or "—"
            url = row.get("Urun_Linki") or "#"
            lines.append(
                f"| `{row.get('Tarih_TR', '')}` | `{row.get('Model_Kodu', '')}` | {row.get('Urun_Adi', '')} | "
                f"**{row.get('Satici', '')}** | **{p_disp}** | {row.get('Taksit_Bilgisi', '—')} | "
                f"{row.get('Stok_Detayi', 'Stokta')} | [Ürüne Git]({url}) |"
            )
        lines.append("")
        lines.append("> 📁 Tüm geçmiş kayıtların tam arşivi repodaki [`data/findings_history.csv`](data/findings_history.csv) dosyasında otomatik güncellenir.")

    # 3. Kontrol Edilen Siteler Tablosu
    lines.extend(
        [
            "",
            "### 🌐 Kontrol Edilen Siteler ve Tarama Ağı",
            "",
            "| Site / Mağaza | Kategori | Alan Adı | Tarama Yöntemi | Son Tarama Durumu | Stok Eşleşmesi |",
            "|---|---|---|---|---|---|",
        ]
    )

    for site in site_registry.values():
        hit_txt = f"**{site.in_stock_hits} teklif**" if site.in_stock_hits > 0 else "0"
        lines.append(
            f"| **{site.name}** | {site.category} | `{site.domain}` | {site.method} | {site.status} | {hit_txt} |"
        )

    return "\n".join(lines)


def update_readme_dashboard(readme_path: str, dashboard_md: str) -> None:
    """README.md içindeki LIVE_DASHBOARD işaretleyicileri arasını günceller."""
    block = f"{DASHBOARD_START}\n{dashboard_md}\n{DASHBOARD_END}"
    if os.path.exists(readme_path):
        with open(readme_path, "r", encoding="utf-8") as f:
            content = f.read()
        if DASHBOARD_START in content and DASHBOARD_END in content:
            before = content.split(DASHBOARD_START)[0]
            after = content.split(DASHBOARD_END, 1)[1]
            updated = before + block + after
        else:
            updated = content.rstrip() + "\n\n" + block + "\n"
    else:
        updated = "# Ürün Stok & Fiyat Takip Otomasyonu\n\n" + block + "\n"

    with open(readme_path, "w", encoding="utf-8") as f:
        f.write(updated)
