#!/usr/bin/env python3
"""Akıllı Ürün Stok, Fiyat ve Taksit Takip Otomasyonu — Ana Çalıştırıcı & 7/24 Anlık Bot.

Kullanım Örnekleri:
  python3 stock_tracker.py --daemon --duration-minutes 330 --scan-interval-minutes 30 --git-sync
  python3 stock_tracker.py                  # Tek seferlik tarama + README/CSV güncelleme
  python3 stock_tracker.py --dry-run        # Telegram mesajı göndermeden yerel test taraması
  python3 stock_tracker.py --force-notify   # Stokta olan ürünleri tekrar Telegram'a gönder
  python3 stock_tracker.py --test-telegram  # Telegram Bot bağlantısını test et
  python3 stock_tracker.py --get-chat-id    # Bota '/start' yazdıktan sonra Chat ID'nizi otomatik öğrenin
"""

from __future__ import annotations

import argparse
from datetime import datetime
import html
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Set
from zoneinfo import ZoneInfo

from tracker.ai_verifier import (
    plan_product_research_with_ai,
    verify_offers_with_secondary_model,
)
from tracker.commands import (
    NON_SKU_SPEC_RE,
    acknowledge_updates,
    apply_command_effect,
    build_list_message,
    fetch_pending_updates,
    infer_brand_model_and_name,
    parse_rule_modifiers,
    register_bot_commands_menu,
)
from tracker.dashboard import (
    append_findings_to_csv,
    render_live_dashboard_markdown,
    update_readme_dashboard,
)
from tracker.fetchers import create_site_registry, scan_product_across_sites
from tracker.models import Offer, ProductConfig, SiteScanStatus, format_price_tl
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
    return {"last_run_at": None, "last_scan_epoch": 0, "products": {}}


def save_state(state_path: Path, state: Dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def git_sync_repo(repo_dir: Path, commit_msg: str) -> None:
    """Değişen config, README ve veri dosyalarını GitHub'a anlık commit & push yapar."""
    try:
        subprocess.run(
            ["git", "config", "user.name", "github-actions[bot]"],
            cwd=repo_dir,
            check=False,
            capture_output=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "41898283+github-actions[bot]@users.noreply.github.com"],
            cwd=repo_dir,
            check=False,
            capture_output=True,
        )
        tracked_files = [
            "config/products.json",
            "README.md",
            "data/state.json",
            "data/findings_history.csv",
        ]
        existing = [f for f in tracked_files if (repo_dir / f).exists()]
        if not existing:
            return
        subprocess.run(["git", "add", *existing], cwd=repo_dir, check=True, capture_output=True)
        diff_res = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=repo_dir)
        if diff_res.returncode == 0:
            return
        subprocess.run(
            ["git", "commit", "-m", f"{commit_msg} [skip ci]"],
            cwd=repo_dir,
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "pull", "--rebase", "--autostash", "origin", "main"],
            cwd=repo_dir,
            check=False,
            capture_output=True,
        )
        push_res = subprocess.run(
            ["git", "push", "origin", "main"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
        )
        if push_res.returncode == 0:
            print(f"  🔄 GitHub güncellendi: {commit_msg}", flush=True)
        else:
            print(f"  ⚠️ Git push uyarısı: {push_res.stderr.strip()}", flush=True)
    except Exception as exc:
        print(f"  ⚠️ Git senkronizasyon hatası: {exc}", flush=True)


def rebuild_readme_from_cached_state(
    products: List[ProductConfig],
    state: Dict[str, Any],
    site_registry: Dict[str, SiteScanStatus],
    history_csv_path: Path,
    readme_path: Path,
    latest_offers_cache: Dict[str, List[Offer]],
) -> None:
    """Ürün silindiğinde veya eklendiğinde tüm siteleri beklemeden README.md tablosunu anında günceller."""
    now_tr = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M")
    state_products = state.get("products") or {}
    # Eğer cache'te teklif yoksa ama state'te stok görünüyorsa sentetik özet teklif oluştur
    merged_offers: Dict[str, List[Offer]] = {}
    for prod in products:
        if prod.id in latest_offers_cache:
            merged_offers[prod.id] = latest_offers_cache[prod.id]
        else:
            st = state_products.get(prod.id) or {}
            if st.get("in_stock") and st.get("last_seen_best_url"):
                merged_offers[prod.id] = [
                    Offer(
                        product_id=prod.id,
                        product_name=prod.name,
                        model_code=prod.model_code,
                        platform=str(st.get("last_seen_best_store") or "Mağaza"),
                        seller=str(st.get("last_seen_best_store") or "Mağaza"),
                        url=str(st.get("last_seen_best_url")),
                        in_stock=True,
                        price_tl=st.get("last_seen_best_price_tl"),
                    )
                ]
            else:
                merged_offers[prod.id] = []

    history_rows = append_findings_to_csv(
        csv_path=str(history_csv_path),
        timestamp_tr=now_tr,
        offers_by_product=merged_offers,
    )
    dashboard_md = render_live_dashboard_markdown(
        timestamp_tr=now_tr,
        products=products,
        offers_by_product=merged_offers,
        state_products=state_products,
        site_registry=site_registry,
        history_rows=history_rows,
    )
    update_readme_dashboard(str(readme_path), dashboard_md)


def execute_product_scan(
    products: List[ProductConfig],
    state: Dict[str, Any],
    history_csv_path: Path,
    readme_path: Path,
    latest_offers_cache: Dict[str, List[Offer]],
    site_registry: Dict[str, SiteScanStatus],
    target_product_ids: Optional[Set[str]] = None,
    dry_run: bool = False,
    force_notify: bool = False,
) -> Dict[str, bool]:
    """Tüm ürünleri (veya sadece yeni eklenen `target_product_ids` ürünlerini) tarar ve bildirim gönderir.

    Döndürür: `{product_id: bildirim_gonderildi_mi}`
    """
    now_tr = datetime.now(IST_TZ).strftime("%Y-%m-%d %H:%M")
    state_products: Dict[str, Any] = state.setdefault("products", {})
    notified_map: Dict[str, bool] = {}

    if target_product_ids is None:
        # Tam taramada site sayaçlarını sıfırla
        fresh_reg = create_site_registry()
        site_registry.clear()
        site_registry.update(fresh_reg)

    to_scan = [p for p in products if (target_product_ids is None or p.id in target_product_ids)]
    if not to_scan:
        rebuild_readme_from_cached_state(
            products, state, site_registry, history_csv_path, readme_path, latest_offers_cache
        )
        return notified_map

    print(
        f"[{now_tr}] Tarama başladı — {len(to_scan)} ürün kontrol ediliyor...",
        flush=True,
    )

    for idx, product in enumerate(to_scan):
        print(
            f"  -> Taranıyor: {product.name} ({product.model_code}) [{product.rules.summary_label()}]",
            flush=True,
        )
        raw_offers = scan_product_across_sites(
            product,
            site_registry,
            probe_waf_sites=(idx == 0 and target_product_ids is None),
        )

        # Model B (Bağımsız İkinci Yapay Zeka Hakemi — örn. Llama-3.3-70B-Instruct) ile sonuçların doğruluğunu denetle!
        verif_cache: Dict[str, Any] = state.setdefault("ai_verification_cache", {})
        offers, ai_rejected, verifier_model = verify_offers_with_secondary_model(
            product=product,
            offers=raw_offers,
            verification_cache=verif_cache,
        )
        if ai_rejected:
            print(
                f"     🤖 Hakem AI ({verifier_model}) {len(ai_rejected)} adet yanlış/uyumsuz ilanı eledi!",
                flush=True,
            )
        elif verifier_model and any(o.in_stock for o in offers):
            print(
                f"     🤖 Hakem AI ({verifier_model}) bulunan tekliflerin doğruluğunu onayladı ✓",
                flush=True,
            )

        latest_offers_cache[product.id] = offers
        in_stock_list = [o for o in offers if o.in_stock]
        if in_stock_list:
            best = in_stock_list[0]
            print(
                f"     🟢 STOKTA ({len(in_stock_list)} teklif) | En iyi: {format_price_tl(best.price_tl)} @ {best.seller}",
                flush=True,
            )
        else:
            print("     🔴 Stokta bulunamadı", flush=True)

        prev_prod_state = state_products.get(product.id) or {}
        decision, updated_prod_state = evaluate_product_alerts(
            product=product,
            offers=offers,
            product_state=prev_prod_state,
            timestamp_iso=now_tr,
            force_notify=force_notify,
        )
        if verifier_model:
            updated_prod_state["verified_by_model"] = verifier_model

        if decision.should_notify and decision.best_matching_offer is not None:
            msg = format_single_clean_alert(decision.best_matching_offer, decision.reason)
            if dry_run:
                print(f"     [DRY-RUN] Gönderilecek Telegram mesajı:\n{msg}\n", flush=True)
                updated_prod_state["was_qualifying"] = prev_prod_state.get("was_qualifying", False)
                updated_prod_state["last_notified_at"] = prev_prod_state.get("last_notified_at")
                updated_prod_state["last_notified_price_tl"] = prev_prod_state.get("last_notified_price_tl")
            else:
                ok, info = send_telegram_message(msg)
                print(f"     📨 Telegram: {info}", flush=True)
                notified_map[product.id] = ok
                if not ok:
                    updated_prod_state["was_qualifying"] = prev_prod_state.get("was_qualifying", False)
                    updated_prod_state["last_notified_at"] = prev_prod_state.get("last_notified_at")
                    updated_prod_state["last_notified_price_tl"] = prev_prod_state.get("last_notified_price_tl")

        state_products[product.id] = updated_prod_state

    rebuild_readme_from_cached_state(
        products, state, site_registry, history_csv_path, readme_path, latest_offers_cache
    )
    state["last_run_at"] = now_tr
    if target_product_ids is None:
        state["last_scan_epoch"] = int(time.time())
    return notified_map


def handle_incoming_updates_once(
    token: str,
    owner_chat_id: str,
    config_path: Path,
    state_path: Path,
    history_csv_path: Path,
    readme_path: Path,
    state: Dict[str, Any],
    latest_offers_cache: Dict[str, List[Offer]],
    site_registry: Dict[str, SiteScanStatus],
    long_poll_timeout: int = 0,
    dry_run: bool = False,
    git_sync: bool = False,
) -> bool:
    """Telegram'dan gelen mesajları anlık (<1 sn) okur, hemen yanıtlar ve aksiyonları çalıştırır."""
    last_uid = state.get("last_telegram_update_id")
    next_offset = (int(last_uid) + 1) if last_uid is not None else None
    updates = fetch_pending_updates(token, next_offset, long_poll_timeout=long_poll_timeout)
    if not updates:
        return False

    config_data = json.loads(config_path.read_text(encoding="utf-8"))
    state_products: Dict[str, Any] = state.setdefault("products", {})

    max_uid: Optional[int] = int(last_uid) if last_uid is not None else None
    any_config_change = False
    products_to_instant_scan: Set[str] = set()
    research_queries: List[str] = []
    removed_any = False
    requested_full_scan = False

    for upd in updates:
        uid = upd.get("update_id")
        if isinstance(uid, int):
            max_uid = uid if max_uid is None else max(max_uid, uid)

        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        sender_chat_id = str(chat.get("id") or "")
        if sender_chat_id != owner_chat_id:
            continue

        text = str(msg.get("text") or "").strip()
        if not text:
            continue

        effect = apply_command_effect(text, config_data, state_products)
        if effect.config_changed:
            any_config_change = True
        if effect.added_or_updated_product_id:
            products_to_instant_scan.add(effect.added_or_updated_product_id)
        if effect.removed_product_id:
            removed_any = True
        if effect.trigger_full_scan:
            requested_full_scan = True
        if effect.research_query:
            research_queries.append(effect.research_query)

        # 1. KULLANICIYA ANINDA (<1 SN) YANIT GÖNDER!
        if effect.reply_html:
            if dry_run:
                print(f"  [DRY-RUN Anlık Yanıt]:\n{effect.reply_html}", flush=True)
            else:
                send_telegram_message(effect.reply_html, bot_token=token, chat_id=owner_chat_id)

    if max_uid is not None and not dry_run:
        state["last_telegram_update_id"] = max_uid
        acknowledge_updates(token, max_uid + 1)

    if any_config_change and not dry_run:
        config_path.write_text(
            json.dumps(config_data, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    products = load_products(config_path)

    # 1.5. '/arastir' DERİN ARAŞTIRMA + ÇİFT MODEL DOĞRULAMA İSTEKLERİNİ ÇALIŞTIR
    for rq in research_queries:
        report_html = run_deep_research_report(rq, state)
        if dry_run:
            print(f"  [DRY-RUN Araştırma Raporu]:\n{report_html}", flush=True)
        else:
            send_telegram_message(report_html, bot_token=token, chat_id=owner_chat_id)

    # 2. YENİ EKLENEN VEYA KURALI DEĞİŞEN ÜRÜNÜ HEMEN ŞİMDİ TARA (~2-3 sn)
    if requested_full_scan:
        execute_product_scan(
            products=products,
            state=state,
            history_csv_path=history_csv_path,
            readme_path=readme_path,
            latest_offers_cache=latest_offers_cache,
            site_registry=site_registry,
            target_product_ids=None,
            dry_run=dry_run,
        )
        save_state(state_path, state)
        if not dry_run:
            raw_prods = json.loads(config_path.read_text(encoding="utf-8")).get("products") or []
            summary_msg = "✅ <b>Anlık tarama tamamlandı!</b>\n\n" + build_list_message(
                raw_prods, state.get("products") or {}
            )
            send_telegram_message(summary_msg, bot_token=token, chat_id=owner_chat_id)
        if git_sync and not dry_run:
            git_sync_repo(BASE_DIR, "chore(stok): telegram /tara komutuyla canli tablo guncellendi")

    elif products_to_instant_scan:
        notified_map = execute_product_scan(
            products=products,
            state=state,
            history_csv_path=history_csv_path,
            readme_path=readme_path,
            latest_offers_cache=latest_offers_cache,
            site_registry=site_registry,
            target_product_ids=products_to_instant_scan,
            dry_run=dry_run,
        )
        save_state(state_path, state)
        if not dry_run:
            for pid in products_to_instant_scan:
                # Eğer zaten stok bildirimi (🟢) atıldıysa ek mesaj atma; stokta yoksa veya koşul sağlanmadıysa bilgi ver
                if not notified_map.get(pid):
                    p_obj = next((p for p in products if p.id == pid), None)
                    p_st = (state.get("products") or {}).get(pid) or {}
                    if p_obj:
                        if p_st.get("in_stock"):
                            best_p = format_price_tl(p_st.get("last_seen_best_price_tl"))
                            best_s = html.escape(str(p_st.get("last_seen_best_store") or ""))
                            nday_note = ""
                            if p_obj.rules.lowest_ndays and p_st.get("historical_nday_low_tl"):
                                low_p = format_price_tl(p_st.get("historical_nday_low_tl"))
                                low_d = html.escape(str(p_st.get("historical_nday_low_date") or ""))
                                nday_note = f"\n📉 Son {p_obj.rules.lowest_ndays} günün en düşük fiyatı: <b>{low_p}</b> ({low_d})"
                            info_msg = (
                                f"ℹ️ <b>İlk kontrol sonucu ({html.escape(p_obj.name)}):</b>\n"
                                f"🟢 Şu an en uygun: <b>{best_p}</b> @ {best_s}{nday_note}\n"
                                f"🎯 Kural (<i>{html.escape(p_obj.rules.summary_label())}</i>) henüz sağlanmadığı için "
                                f"beklemede; koşul sağlandığı anda bildirim alacaksınız."
                            )
                        else:
                            info_msg = (
                                f"ℹ️ <b>İlk kontrol sonucu ({html.escape(p_obj.name)}):</b>\n"
                                f"🔴 Şu an hiçbir mağazada stokta bulunamadı. Her 30 dakikada bir otomatik taranacak "
                                f"ve stoğa girdiği anda bildirim gönderilecek."
                            )
                        send_telegram_message(info_msg, bot_token=token, chat_id=owner_chat_id)
        if git_sync and not dry_run:
            git_sync_repo(BASE_DIR, "chore(stok): telegram komutuyla urun/kural eklendi ve tarandi")

    elif removed_any:
        rebuild_readme_from_cached_state(
            products, state, site_registry, history_csv_path, readme_path, latest_offers_cache
        )
        save_state(state_path, state)
        if git_sync and not dry_run:
            git_sync_repo(BASE_DIR, "chore(stok): telegram /sil komutuyla takip listesi guncellendi")
    else:
        save_state(state_path, state)

    return True


def run_deep_research_report(raw_query: str, state: Dict[str, Any]) -> str:
    """Model A (GPT-4o-mini) ile sorguyu planlar, 16 mağazayı tarar ve Model B (Llama-3.3-70B) ile çapraz doğrular."""
    clean_prod, _, direct_urls, _ = parse_rule_modifiers(raw_query)
    target_text = clean_prod or raw_query.strip()
    brand, model_code, display_name, aliases = infer_brand_model_and_name(target_text)
    search_queries = [model_code]
    planner_used = "Deterministik"

    ai_plan = plan_product_research_with_ai(raw_query)
    if ai_plan and ai_plan.primary_query and not NON_SKU_SPEC_RE.match(ai_plan.primary_query.strip()):
        planner_used = ai_plan.planner_model or "GPT-4o-mini"
        if ai_plan.brand and not brand:
            brand = ai_plan.brand
        if ai_plan.canonical_name:
            display_name = ai_plan.canonical_name
        for qc in [model_code, ai_plan.primary_query, *ai_plan.alternative_queries]:
            q_clean = qc.strip()
            if q_clean and not NON_SKU_SPEC_RE.match(q_clean) and q_clean not in search_queries:
                search_queries.append(q_clean)

    temp_prod = ProductConfig(
        id="deep-research-temp",
        name=display_name,
        brand=brand,
        model_code=model_code,
        aliases=aliases,
        search_queries=search_queries,
        direct_urls=direct_urls,
    )
    temp_reg = create_site_registry()
    raw_offers = scan_product_across_sites(temp_prod, temp_reg, probe_waf_sites=False)
    verif_cache = state.setdefault("ai_verification_cache", {})
    verified_offers, rejected_list, judge_model = verify_offers_with_secondary_model(
        product=temp_prod,
        offers=raw_offers,
        verification_cache=verif_cache,
    )

    in_stock = [o for o in verified_offers if o.in_stock]
    judge_label = judge_model or "Deterministik Sınır Kontrolü"

    lines = [
        f"🔎 <b>Derin Araştırma Raporu: {html.escape(display_name)}</b>",
        f"🧠 Planlayıcı: <code>{html.escape(planner_used)}</code> | ⚖️ Hakem: <code>{html.escape(judge_label)}</code>",
    ]
    if rejected_list:
        lines.append(f"🛡️ <i>Hakem model {len(rejected_list)} adet uyumsuz/yanlış varyant ilanı eledi.</i>")

    if not in_stock:
        lines.append("\n🔴 Şu an taranan mağazalarda doğrulanmış stok bulunamadı.")
        lines.append(f"💡 Takibe almak için: <code>/ekle {html.escape(display_name)}</code>")
        return "\n".join(lines)

    hist_lows = [o.historical_low_tl for o in in_stock if o.historical_low_tl is not None]
    hist_dates = [o.historical_low_date for o in in_stock if o.historical_low_date]
    if hist_lows:
        d_note = f" ({hist_dates[0]})" if hist_dates else ""
        lines.append(f"📉 Son 30 Gün Dip Fiyat: <b>{html.escape(format_price_tl(min(hist_lows)))}</b>{html.escape(d_note)}")

    lines.append(f"\n🟢 <b>Doğrulanmış En Uygun {min(5, len(in_stock))} Mağaza:</b>")
    for idx, off in enumerate(in_stock[:5], start=1):
        inst_part = f" | 💳 {html.escape(off.installment_note)}" if off.installment_note else ""
        lines.append(
            f"<b>{idx}.</b> <b>{html.escape(format_price_tl(off.price_tl))}</b> — {html.escape(off.seller)}{inst_part}\n"
            f"   🔗 {html.escape(off.url)}"
        )

    lines.append(f"\n💡 Takibe eklemek için:\n<code>/ekle {html.escape(display_name)} son 30 gün en düşük fiyat</code>")
    return "\n".join(lines)


def run_daemon_loop(
    config_path: Path,
    state_path: Path,
    history_csv_path: Path,
    readme_path: Path,
    duration_minutes: float,
    scan_interval_minutes: float,
    git_sync: bool = False,
) -> int:
    """Telegram mesajlarını 7/24 anlık (<1 sn) dinlerken her 30 dakikada bir periyodik stok taraması yapar."""
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    owner_chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()

    state = load_state(state_path)
    site_registry = create_site_registry()
    latest_offers_cache: Dict[str, List[Offer]] = {}

    if token:
        register_bot_commands_menu(token)

    deadline = time.monotonic() + (duration_minutes * 60.0)
    scan_interval_sec = max(60.0, scan_interval_minutes * 60.0)

    # Önceki devir (relay) taramasından bu yana geçen süreyi kontrol et
    last_scan_epoch = float(state.get("last_scan_epoch") or 0)
    elapsed_since_last = time.time() - last_scan_epoch
    if elapsed_since_last >= (scan_interval_sec - 30):
        next_scan_mono = time.monotonic()
    else:
        next_scan_mono = time.monotonic() + (scan_interval_sec - elapsed_since_last)

    print(
        f"🚀 7/24 Anlık Telegram Dinleyici + {scan_interval_minutes:g} dk Stok Tarayıcı başlatıldı "
        f"(döngü süresi: {duration_minutes:g} dk)...",
        flush=True,
    )

    while time.monotonic() < deadline:
        # 1. Bekleyen Telegram komutu varsa anında işle
        if token and owner_chat_id:
            handle_incoming_updates_once(
                token=token,
                owner_chat_id=owner_chat_id,
                config_path=config_path,
                state_path=state_path,
                history_csv_path=history_csv_path,
                readme_path=readme_path,
                state=state,
                latest_offers_cache=latest_offers_cache,
                site_registry=site_registry,
                long_poll_timeout=0,
                git_sync=git_sync,
            )

        # 2. 30 dakikalık periyodik tarama zamanı geldiyse çalıştır
        now_mono = time.monotonic()
        if now_mono >= next_scan_mono:
            products = load_products(config_path)
            execute_product_scan(
                products=products,
                state=state,
                history_csv_path=history_csv_path,
                readme_path=readme_path,
                latest_offers_cache=latest_offers_cache,
                site_registry=site_registry,
                target_product_ids=None,
            )
            save_state(state_path, state)
            if git_sync:
                git_sync_repo(BASE_DIR, "chore(stok): canli stok tablosu ve gecmis guncellendi")
            next_scan_mono = time.monotonic() + scan_interval_sec

        # 3. Bir sonraki taramaya veya döngü bitişine kadar Telegram Long-Polling (max 25 sn bloklu, <0.5 sn tepki!)
        rem_scan = max(1.0, next_scan_mono - time.monotonic())
        rem_exit = deadline - time.monotonic()
        if rem_exit <= 1.0:
            break
        poll_sec = int(max(1.0, min(25.0, rem_scan, rem_exit)))

        if token and owner_chat_id:
            handle_incoming_updates_once(
                token=token,
                owner_chat_id=owner_chat_id,
                config_path=config_path,
                state_path=state_path,
                history_csv_path=history_csv_path,
                readme_path=readme_path,
                state=state,
                latest_offers_cache=latest_offers_cache,
                site_registry=site_registry,
                long_poll_timeout=poll_sec,
                git_sync=git_sync,
            )
        else:
            time.sleep(poll_sec)

    save_state(state_path, state)
    print("⏹️ Döngü süresi tamamlandı, sonraki iş akışına devrediliyor.", flush=True)
    return 0


def run_single_scan(
    config_path: Path,
    state_path: Path,
    history_csv_path: Path,
    readme_path: Path,
    dry_run: bool = False,
    force_notify: bool = False,
    git_sync: bool = False,
) -> int:
    token = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()
    owner_chat_id = (os.getenv("TELEGRAM_CHAT_ID") or "").strip()
    state = load_state(state_path)
    site_registry = create_site_registry()
    latest_offers_cache: Dict[str, List[Offer]] = {}

    if token and owner_chat_id and not dry_run:
        register_bot_commands_menu(token)
        handle_incoming_updates_once(
            token=token,
            owner_chat_id=owner_chat_id,
            config_path=config_path,
            state_path=state_path,
            history_csv_path=history_csv_path,
            readme_path=readme_path,
            state=state,
            latest_offers_cache=latest_offers_cache,
            site_registry=site_registry,
            long_poll_timeout=0,
            dry_run=dry_run,
            git_sync=False,
        )

    products = load_products(config_path)
    execute_product_scan(
        products=products,
        state=state,
        history_csv_path=history_csv_path,
        readme_path=readme_path,
        latest_offers_cache=latest_offers_cache,
        site_registry=site_registry,
        target_product_ids=None,
        dry_run=dry_run,
        force_notify=force_notify,
    )
    save_state(state_path, state)
    if git_sync and not dry_run:
        git_sync_repo(BASE_DIR, "chore(stok): canli stok tablosu ve gecmis guncellendi")
    return 0


def main() -> int:
    load_env_file(BASE_DIR / ".env")

    parser = argparse.ArgumentParser(description="Akıllı Ürün Stok, Fiyat ve Taksit Takip Otomasyonu")
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, help="Ürün konfigürasyon JSON yolu")
    parser.add_argument("--state", type=Path, default=DEFAULT_STATE_PATH, help="Durum hafızası JSON yolu")
    parser.add_argument("--history", type=Path, default=DEFAULT_HISTORY_CSV, help="Bulunan ürünler CSV yolu")
    parser.add_argument("--readme", type=Path, default=DEFAULT_README_PATH, help="Güncellenecek README.md yolu")
    parser.add_argument("--daemon", action="store_true", help="7/24 anlık Telegram long-polling + periyodik tarama modu")
    parser.add_argument("--duration-minutes", type=float, default=330.0, help="Daemon çalışma süresi (dk)")
    parser.add_argument("--scan-interval-minutes", type=float, default=30.0, help="Periyodik tarama aralığı (dk)")
    parser.add_argument("--git-sync", action="store_true", help="Değişiklikleri otomatik git commit & push yap")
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
            "✅ <b>Stok Takip Botu Aktif (7/24 Anlık Mod)!</b>\n"
            f"🕒 Saat: {now_tr} (TR)\n"
            "📦 Ürünleriniz her 30 dakikada bir kontrol ediliyor ve komutlarınıza anında yanıt veriliyor.\n"
            "💡 Komutlar için <code>/yardim</code> veya <code>/liste</code> yazabilirsiniz."
        )
        ok, info = send_telegram_message(test_msg)
        print(info)
        return 0 if ok else 1

    if args.daemon:
        return run_daemon_loop(
            config_path=args.config,
            state_path=args.state,
            history_csv_path=args.history,
            readme_path=args.readme,
            duration_minutes=args.duration_minutes,
            scan_interval_minutes=args.scan_interval_minutes,
            git_sync=args.git_sync,
        )

    return run_single_scan(
        config_path=args.config,
        state_path=args.state,
        history_csv_path=args.history,
        readme_path=args.readme,
        dry_run=args.dry_run,
        force_notify=args.force_notify,
        git_sync=args.git_sync,
    )


if __name__ == "__main__":
    sys.exit(main())
