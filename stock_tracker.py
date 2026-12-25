#!/usr/bin/env python3
"""Akıllı Ürün Stok, Fiyat ve Taksit Takip Otomasyonu — Ana Çalıştırıcı.

Kullanım Örnekleri:
  python3 stock_tracker.py                  # Normal tarama + README/CSV güncelleme + yeni stok varsa Telegram
  python3 stock_tracker.py --dry-run        # Telegram mesajı göndermeden tarama ve README/CSV güncelleme
  python3 stock_tracker.py --force-notify   # Stokta olan ürünleri daha önce bildirilmiş olsa bile Telegram'a gönder
  python3 stock_tracker.py --test-telegram  # Telegram Bot bağlantısını test et
  python3 stock_tracker.py --get-chat-id    # Bota '/start' yazdıktan sonra Chat ID'nizi otomatik öğrenin
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import sys
from typing import Any, Dict, List
from zoneinfo import ZoneInfo

from tracker.commands import process_telegram_commands, register_bot_commands_menu
from tracker.dashboard import (
    append_findings_to_csv,
    render_live_dashboard_markdown,
    update_readme_dashboard,
)
from tracker.fetchers import create_site_registry, scan_product_across_sites
from tracker.models import Offer, ProductConfig, format_price_tl
from tracker.rules import evaluate_product_alerts
from tracker.telegram import (
    discover_chat_id,
    format_single_clean_alert,
    send_telegram_message,
)

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config" / "products.json"
DEFAULT_STATE_PATH = BASE_DIR / "data" / "state.json"
DEFAULT_HISTORY_CSV = BASE_DIR / "data" / "findings_history.csv"
DEFAULT_README_PATH = BASE_DIR / "README.md"
IST_TZ = ZoneInfo("Europe/Istanbul")


def load_env_file(env_path: Path) -> None:
    """Yerel geliştirmede varsa .env dosyasındaki değişkenleri yükler."""
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


def load_products(config_path: Path) -> List[ProductConfig]:
    data = json.loads(config_path.read_text(encoding="utf-8"))
    raw_products = data.get("products") or []
    products = [ProductConfig.from_dict(item) for item in raw_products]
    return [p for p in products if p.enabled]


def load_state(state_path: Path) -> Dict[str, Any]:
    if state_path.exists():
        try:
            return json.loads(state_path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"last_run_at": None, "products": {}}


def save_state(state_path: Path, state: Dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def run_scan(
    config_path: Path,
    state_path: Path,
    history_csv_path: Path,
    readme_path: Path,
    dry_run: bool = False,
    force_notify: bool = False,
) -> int:
    now_tr = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M")
    state = load_state(state_path)

    # Önce Telegram'dan gelen /ekle, /sil, /kural, /liste komutlarını işle
    if process_telegram_commands(config_path=config_path, state=state, dry_run=dry_run):
        print("  📲 Telegram komutlarıyla config/products.json güncellendi.")

    products = load_products(config_path)
    state_products: Dict[str, Any] = state.get("products") or {}
    if not products:
        print("Aktif takip edilen ürün bulunamadı (config/products.json).")
        state["last_run_at"] = now_tr
        save_state(state_path, state)
        return 0
    site_registry = create_site_registry()
    offers_by_product: Dict[str, List[Offer]] = {}

    print(f"[{now_tr}] Tarama başladı — {len(products)} aktif ürün, {len(site_registry)} site kontrol ediliyor...")

    for idx, product in enumerate(products):
        print(f"  -> Taranıyor: {product.name} ({product.model_code}) [{product.rules.summary_label()}]")
        offers = scan_product_across_sites(
            product,
            site_registry,
            probe_waf_sites=(idx == 0),
        )
        offers_by_product[product.id] = offers
        in_stock_list = [o for o in offers if o.in_stock]
        if in_stock_list:
            best = in_stock_list[0]
            print(
                f"     🟢 STOKTA ({len(in_stock_list)} teklif) | En iyi: {format_price_tl(best.price_tl)} @ {best.seller}"
            )
        else:
            print("     🔴 Stokta bulunamadı")

        prev_prod_state = state_products.get(product.id) or {}
        decision, updated_prod_state = evaluate_product_alerts(
            product=product,
            offers=offers,
            product_state=prev_prod_state,
            timestamp_iso=now_tr,
            force_notify=force_notify,
        )

        if decision.filtered_suspicious_offers:
            print(
                f"     🛡️ {len(decision.filtered_suspicious_offers)} adet şüpheli/anormal ucuz ilan sahte korumasıyla elendi."
            )

        if decision.should_notify and decision.best_matching_offer is not None:
            msg = format_single_clean_alert(decision.best_matching_offer, decision.reason)
            if dry_run:
                print(f"     [DRY-RUN] Gönderilecek Telegram mesajı:\n{msg}\n")
                # Dry-run modunda gerçek bildirim atılmadığı için bildirim bayrağını kilitleme
                updated_prod_state["was_qualifying"] = prev_prod_state.get("was_qualifying", False)
                updated_prod_state["last_notified_at"] = prev_prod_state.get("last_notified_at")
                updated_prod_state["last_notified_price_tl"] = prev_prod_state.get("last_notified_price_tl")
            else:
                ok, info = send_telegram_message(msg)
                print(f"     📨 Telegram: {info}")
                if not ok:
                    # Telegram secret henüz ayarlanmadıysa state'te bildirilmiş sayma ki secret eklenince ilk çalışmada atsın!
                    updated_prod_state["was_qualifying"] = prev_prod_state.get("was_qualifying", False)
                    updated_prod_state["last_notified_at"] = prev_prod_state.get("last_notified_at")
                    updated_prod_state["last_notified_price_tl"] = prev_prod_state.get("last_notified_price_tl")

        state_products[product.id] = updated_prod_state

    # CSV geçmişini ve README.md canlı ekranını güncelle
    history_rows = append_findings_to_csv(
        csv_path=str(history_csv_path),
        timestamp_tr=now_tr,
        offers_by_product=offers_by_product,
    )
    dashboard_md = render_live_dashboard_markdown(
        timestamp_tr=now_tr,
        products=products,
        offers_by_product=offers_by_product,
        state_products=state_products,
        site_registry=site_registry,
        history_rows=history_rows,
    )
    update_readme_dashboard(str(readme_path), dashboard_md)

    state["last_run_at"] = now_tr
    state["products"] = state_products
    save_state(state_path, state)

    print(f"[{now_tr}] Tarama tamamlandı. README.md ve data/findings_history.csv güncellendi.")
    return 0


def main() -> int:
    load_env_file(BASE_DIR / ".env")

    parser = argparse.ArgumentParser(description="Akıllı Ürün Stok, Fiyat ve Taksit Takip Otomasyonu")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Ürün konfigürasyon JSON yolu")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH, help="Durum hafızası JSON yolu")
    parser.add_argument("--history", type=Path, default=DEFAULT_HISTORY_CSV, help="Bulunan ürünler CSV yolu")
    parser.add_argument("--readme", type=Path, default=DEFAULT_README_PATH, help="Güncellenecek README.md yolu")
    parser.add_argument("--dry-run", action="store_true", help="Telegram mesajı atmadan tarama ve tablo güncellemesi yap")
    parser.add_argument("--force-notify", action="store_true", help="Stoktaki ürünleri daha önce bildirilmiş olsa da gönder")
    parser.add_argument("--test-telegram", action="store_true", help="Telegram bağlantısını tek bir test mesajıyla doğrula")
    parser.add_argument("--get-chat-id", action="store_true", help="Telegram botunuza yazdığınız mesajdan Chat ID bulun")
    args = parser.parse_args()

    if args.get_chat_id:
        ok, info = discover_chat_id()
        print(info)
        return 0 if ok else 1

    if args.test_telegram:
        register_bot_commands_menu()
        now_tr = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M")
        test_msg = (
            "✅ <b>Stok Takip Botu Aktif!</b>\n"
            f"🕒 Saat: {now_tr} (TR)\n"
            "📦 Ürünleriniz her 30 dakikada bir kontrol ediliyor.\n"
            "💡 Komutlar için <code>/yardim</code> veya <code>/liste</code> yazabilirsiniz."
        )
        ok, info = send_telegram_message(test_msg)
        print(info)
        return 0 if ok else 1

    return run_scan(
        config_path=args.config,
        state_path=args.state,
        history_csv_path=args.history,
        readme_path=args.readme,
        dry_run=args.dry_run,
        force_notify=args.force_notify,
    )


if __name__ == "__main__":
    sys.exit(main())
