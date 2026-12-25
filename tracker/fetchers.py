"""Çok katmanlı site tarayıcıları (Resmi Distribütörler, Fiyat Karşılaştırma Siteleri ve Pazaryerleri).

Güvenlik ve Etik İlkeler:
- Yalnızca standart HTTP istekleri ve resmi Schema.org (JSON-LD Product / AggregateOffer) verileri okunur.
- CAPTCHA / Cloudflare Turnstile / WAF koruması arkasındaki sitelerde hiçbir engel aşma (bypass) girişimi yapılmaz;
  bunun yerine durum şeffafça kaydedilir ve ilgili pazaryerlerinin (Trendyol, Hepsiburada, N11, İdefix vb.)
  Akakçe üzerindeki resmi ürün beslemeleri üzerinden gerçek zamanlı fiyat, stok, taksit ve doğrudan mağaza linkleri alınır.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
import html as html_lib
import json
import re
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.parse
import urllib.request

from .matcher import matches_product_model
from .models import Offer, ProductConfig, SiteScanStatus

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
    "Accept-Language": "tr-TR,tr;q=0.9,en-US;q=0.7,en;q=0.6",
}

OFFICIAL_PLATFORM_KEYWORDS = (
    "ersa saat",
    "shopcasio",
    "casio",
    "saat & saat",
    "saatvesaat",
    "gündüz saat",
    "konyalı saat",
    "troy e-store",
    "troyestore",
    "pozitif teknoloji",
    "gürgençler",
    "mediamarkt",
    "teknosa",
    "vatan",
    "apple",
)

NON_WATCH_CATEGORY_KEYWORDS = (
    "macbook",
    "iphone",
    "ipad",
    "airpods",
    "imac",
    "laptop",
    "notebook",
    "bilgisayar",
    "ekran kartı",
    "rtx",
    "playstation",
    "ps5",
    "xbox",
    "kulaklık",
    "monitör",
    "televizyon",
    "telefon",
    "galaxy",
    "dyson",
)


def create_site_registry() -> Dict[str, SiteScanStatus]:
    """Ana ekranda (README.md) listelenecek tüm kontrol edilen siteler."""
    sites = [
        SiteScanStatus(
            key="ersasaat",
            name="Ersa Saat (Casio Türkiye Resmi Distribütörü)",
            category="Resmi Distribütör",
            domain="ersasaat.com.tr",
            method="Doğrudan Ürün & Arama + JSON-LD",
        ),
        SiteScanStatus(
            key="shopcasio",
            name="ShopCasio (Casio Resmi Online Mağaza)",
            category="Resmi Mağaza",
            domain="shopcasio.ersasaat.com.tr",
            method="Doğrudan Ürün & Arama + JSON-LD",
        ),
        SiteScanStatus(
            key="akakce",
            name="Akakçe",
            category="Fiyat Karşılaştırma",
            domain="akakce.com",
            method="Doğrudan Arama + AggregateOffer + Taksit Tablosu",
        ),
        SiteScanStatus(
            key="cimri",
            name="Cimri",
            category="Fiyat Karşılaştırma",
            domain="cimri.com",
            method="Doğrudan HTTP / JSON-LD Kontrolü",
        ),
        SiteScanStatus(
            key="trendyol",
            name="Trendyol",
            category="E-Ticaret Pazaryeri",
            domain="trendyol.com",
            method="Doğrudan HTTP + Akakçe Resmi Mağaza Beslemesi",
        ),
        SiteScanStatus(
            key="hepsiburada",
            name="Hepsiburada",
            category="E-Ticaret Pazaryeri",
            domain="hepsiburada.com",
            method="Doğrudan HTTP + Akakçe Resmi Mağaza Beslemesi",
        ),
        SiteScanStatus(
            key="amazon",
            name="Amazon.com.tr",
            category="E-Ticaret Pazaryeri",
            domain="amazon.com.tr",
            method="Doğrudan Arama & ASIN Kontrolü + Akakçe Beslemesi",
        ),
        SiteScanStatus(
            key="n11",
            name="N11",
            category="E-Ticaret Pazaryeri",
            domain="n11.com",
            method="Doğrudan HTTP + Akakçe Resmi Mağaza Beslemesi",
        ),
        SiteScanStatus(
            key="pazarama",
            name="Pazarama",
            category="E-Ticaret Pazaryeri",
            domain="pazarama.com",
            method="Doğrudan Arama + JSON-LD + Akakçe Beslemesi",
        ),
        SiteScanStatus(
            key="idefix",
            name="İdefix",
            category="E-Ticaret Pazaryeri",
            domain="idefix.com",
            method="Doğrudan Ürün JSON-LD + Akakçe Beslemesi",
        ),
        SiteScanStatus(
            key="saatvesaat",
            name="Saat & Saat",
            category="Yetkili Saat Mağazası",
            domain="saatvesaat.com.tr",
            method="Doğrudan Katalog Araması + JSON-LD",
        ),
        SiteScanStatus(
            key="gunduzsaat",
            name="Gündüz Saat",
            category="Yetkili Saat Bayisi",
            domain="gunduzsaat.com.tr",
            method="Doğrudan Mağaza Taraması",
        ),
        SiteScanStatus(
            key="markasaatcilik",
            name="Marka Saatçilik",
            category="Yetkili Saat Bayisi",
            domain="markasaatcilik.com",
            method="Doğrudan Arama + JSON-LD",
        ),
        SiteScanStatus(
            key="beymen",
            name="Beymen",
            category="Lüks & Resmi Perakende",
            domain="beymen.com",
            method="Doğrudan Arama Kontrolü",
        ),
        SiteScanStatus(
            key="troy",
            name="Troy (Apple Premium Partner)",
            category="Apple Yetkili Satıcı",
            domain="troyestore.com",
            method="Doğrudan Arama + JSON-LD + Akakçe Beslemesi",
        ),
        SiteScanStatus(
            key="gurgencler",
            name="Gürgençler (Apple Premium Partner)",
            category="Apple Yetkili Satıcı",
            domain="gurgencler.com.tr",
            method="Doğrudan Katalog Araması + JSON-LD",
        ),
    ]
    return {s.key: s for s in sites}


def http_get(url: str, timeout: int = 12) -> Tuple[int, str, str]:
    """Standart HTTP GET isteği yapar. (status_code, body, error_note) döndürür."""
    req = urllib.request.Request(url, headers=DEFAULT_HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            text = raw.decode("utf-8", errors="ignore")
            return resp.status, text, ""
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read(8192).decode("utf-8", errors="ignore")
        except Exception:
            pass
        return exc.code, body, f"HTTP {exc.code}"
    except Exception as exc:
        return 0, "", str(exc)


def parse_turkish_float(raw: Any) -> Optional[float]:
    """'5.669,10 TL' veya '7266.55' gibi değerleri float'a çevirir."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if val > 0 else None
    s = str(raw).strip()
    s = re.sub(r"[^\d.,]", "", s)
    if not s:
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) in (1, 2):
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    try:
        val = float(s)
        return val if val > 0 else None
    except ValueError:
        return None


def extract_jsonld_objects(html_text: str) -> List[Dict[str, Any]]:
    """HTML içerisindeki tüm application/ld+json bloklarını ayrıştırır."""
    results: List[Dict[str, Any]] = []
    blocks = re.findall(
        r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
        html_text,
        re.IGNORECASE | re.DOTALL,
    )
    for block in blocks:
        cleaned = block.strip()
        if not cleaned:
            continue
        try:
            parsed = json.loads(cleaned, strict=False)
        except Exception:
            continue
        if isinstance(parsed, dict):
            if "@graph" in parsed and isinstance(parsed["@graph"], list):
                results.extend(x for x in parsed["@graph"] if isinstance(x, dict))
            else:
                results.append(parsed)
        elif isinstance(parsed, list):
            results.extend(x for x in parsed if isinstance(x, dict))
    return results


def parse_max_installments(html_text: str) -> Tuple[Optional[int], str]:
    """Metin içerisindeki taksit bilgilerini ('Peşin fiyatına 6 taksit', '12 taksit' vb.) yakalar."""
    pesin_matches = [
        int(x)
        for x in re.findall(r"peşin fiyatına\s*(\d+)\s*taksit", html_text, re.IGNORECASE)
        if 2 <= int(x) <= 18
    ]
    if pesin_matches:
        best = max(pesin_matches)
        return best, f"Peşin fiyatına {best} taksit"

    generic_matches = [
        int(x)
        for x in re.findall(r"(\d+)\s*taksit", html_text, re.IGNORECASE)
        if 2 <= int(x) <= 18
    ]
    if generic_matches:
        best = max(generic_matches)
        return best, f"{best} taksit seçeneği"
    return None, ""


def _parse_ersa_family_product(
    product: ProductConfig,
    url: str,
    platform_name: str,
    site_status: SiteScanStatus,
) -> Optional[Offer]:
    """Ersa Saat ve ShopCasio ürün sayfalarındaki Schema.org Product + stok butonunu doğrular."""
    st, html_text, err = http_get(url)
    site_status.checked_count += 1
    if st != 200 or not html_text:
        if site_status.status == "Bekliyor":
            site_status.status = f"⚠️ Erişim Hatası ({err or st})"
        return None

    site_status.status = "✅ Aktif (Doğrudan Tarandı)"
    ld_objects = extract_jsonld_objects(html_text)
    prod_obj = next((o for o in ld_objects if o.get("@type") == "Product"), None)
    if not prod_obj:
        return None

    title = html_lib.unescape(str(prod_obj.get("name") or ""))
    prod_id_code = str(prod_obj.get("productid") or "")
    if not (
        matches_product_model(title, product.model_code, product.aliases)
        or matches_product_model(prod_id_code, product.model_code, product.aliases)
        or matches_product_model(url, product.model_code, product.aliases)
    ):
        return None

    offers_raw = prod_obj.get("offers") or {}
    if isinstance(offers_raw, list):
        offers_raw = offers_raw[0] if offers_raw else {}

    avail_str = str(offers_raw.get("availability") or "")
    has_gelince = bool(re.search(r"Gelince\s+Haber\s+Ver", html_text, re.IGNORECASE))
    in_stock = ("InStock" in avail_str) and not has_gelince

    price = parse_turkish_float(offers_raw.get("price"))
    inst_count, inst_note = parse_max_installments(html_text)
    if in_stock:
        site_status.in_stock_hits += 1

    return Offer(
        product_id=product.id,
        product_name=product.name,
        model_code=product.model_code,
        platform=platform_name,
        seller=f"{platform_name} (Resmi Distribütör)",
        url=url,
        in_stock=in_stock,
        price_tl=price,
        installments=inst_count,
        installment_note=inst_note,
        stock_note="Stokta" if in_stock else "Tükendi (Gelince Haber Ver)",
        is_official=True,
        source_channel="Doğrudan Resmi Distribütör",
        title_on_site=title or product.name,
    )


def scan_ersa_or_shopcasio(
    product: ProductConfig,
    base_url: str,
    site_key: str,
    platform_name: str,
    registry: Dict[str, SiteScanStatus],
) -> List[Offer]:
    """Ersa Saat veya ShopCasio üzerinde hem doğrudan URL hem de arama sonuçlarını kontrol eder."""
    site_status = registry[site_key]
    direct_url = product.direct_urls.get(site_key)
    candidate_urls: List[str] = []
    if direct_url:
        candidate_urls.append(direct_url)
    else:
        search_url = f"{base_url}/arama-sonuclari/{urllib.parse.quote(product.model_code)}"
        st, s_html, err = http_get(search_url)
        site_status.checked_count += 1
        if st == 200 and s_html:
            site_status.status = "✅ Aktif (Doğrudan Tarandı)"
            rel_links = sorted(
                set(re.findall(r'href=["\'](/[^"\']+kol-saati[^"\']*)["\']', s_html, re.IGNORECASE))
            )
            for rel in rel_links:
                if matches_product_model(rel, product.model_code, product.aliases):
                    candidate_urls.append(base_url.rstrip("/") + rel)
        elif site_status.status == "Bekliyor":
            site_status.status = f"⚠️ {err or st}"

    offers: List[Offer] = []
    for u in candidate_urls[:2]:
        off = _parse_ersa_family_product(product, u, platform_name, site_status)
        if off:
            offers.append(off)
    return offers


def _map_platform_key_from_seller(seller_name: str, offer_url: str) -> Tuple[str, Optional[str]]:
    """Akakçe satıcı bilgisinden ('n11/novasaat', 'troy e-store' vb.) platform adını çıkarır."""
    low = f"{seller_name} {offer_url}".lower()
    mapping = [
        ("trendyol", "Trendyol", "trendyol"),
        ("hepsiburada", "Hepsiburada", "hepsiburada"),
        ("n11", "N11", "n11"),
        ("amazon", "Amazon.com.tr", "amazon"),
        ("idefix", "İdefix", "idefix"),
        ("pazarama", "Pazarama", "pazarama"),
        ("ersasaat", "Ersa Saat", "ersasaat"),
        ("ersa saat", "Ersa Saat", "ersasaat"),
        ("shopcasio", "ShopCasio", "shopcasio"),
        ("saatvesaat", "Saat & Saat", "saatvesaat"),
        ("beymen", "Beymen", "beymen"),
        ("troyestore", "Troy (Apple Yetkili)", "troy"),
        ("troy e-store", "Troy (Apple Yetkili)", "troy"),
        ("pozitif teknoloji", "Pozitif Teknoloji", None),
        ("pt.com.tr", "Pozitif Teknoloji", None),
        ("gürgençler", "Gürgençler", "gurgencler"),
        ("gurgencler", "Gürgençler", "gurgencler"),
        ("mediamarkt", "MediaMarkt", None),
        ("teknosa", "Teknosa", None),
        ("vatanbilgisayar", "Vatan Bilgisayar", None),
        ("ciceksepeti", "Çiçeksepeti", None),
        ("çiçeksepeti", "Çiçeksepeti", None),
        ("pttavm", "PttAVM", None),
    ]
    for needle, label, reg_key in mapping:
        if needle in low:
            return label, reg_key
    base = seller_name.split("/")[0].strip() if seller_name else "Akakçe Mağazası"
    return base or "Akakçe Mağazası", None


def parse_akakce_historical_low(
    html_text: str,
    ndays: int = 30,
) -> Tuple[Optional[float], str, int]:
    """Akakçe ürün sayfasındaki `graph_table` günlük fiyat tablosundan son N günün en düşük fiyatını çıkarır."""
    gt = re.search(r'<table[^>]*class=["\']graph_table["\'][^>]*>(.*?)</table>', html_text, re.I | re.S)
    if not gt:
        return None, "", 0

    rows = re.findall(
        r"<tr>\s*<td>(\d{2}\.\d{2}\.\d{4})</td>\s*<td><span[^>]*>(.*?)</span></td>",
        gt.group(1),
        re.IGNORECASE | re.DOTALL,
    )
    parsed_points: List[Tuple[datetime, float]] = []
    for d_str, p_html in rows:
        try:
            dt = datetime.strptime(d_str, "%d.%m.%Y")
        except ValueError:
            continue
        clean_p = parse_turkish_float(re.sub(r"<[^>]+>", "", p_html))
        if clean_p is not None and clean_p > 0:
            parsed_points.append((dt, clean_p))

    if not parsed_points:
        return None, "", 0

    latest_dt = max(pt[0] for pt in parsed_points)
    cutoff_dt = latest_dt - timedelta(days=max(1, ndays))
    window_points = [pt for pt in parsed_points if pt[0] >= cutoff_dt]
    if not window_points:
        window_points = parsed_points

    best_dt, best_low = min(window_points, key=lambda pt: pt[1])
    return best_low, best_dt.strftime("%Y-%m-%d"), len(window_points)


def scan_akakce(product: ProductConfig, registry: Dict[str, SiteScanStatus]) -> List[Offer]:
    """Akakçe üzerinden ürün sayfasını ve tüm alt pazaryeri tekliflerini (fiyat, stok, taksit, direkt link) çeker."""
    ak_status = registry["akakce"]
    candidate_pages: List[str] = []

    if product.direct_urls.get("akakce"):
        candidate_pages.append(product.direct_urls["akakce"])

    # Model kodu + AI tarafından üretilen alternatif arama sorguları ile çoklu Akakçe taraması
    queries_to_run: List[str] = []
    for cand_q in [product.model_code, *product.search_queries]:
        cq = cand_q.strip()
        if cq and cq not in queries_to_run:
            queries_to_run.append(cq)

    for raw_q in queries_to_run[:2]:
        q = urllib.parse.quote(raw_q)
        st, s_html, err = http_get(f"https://www.akakce.com/arama/?q={q}")
        ak_status.checked_count += 1
        if st == 200 and s_html:
            ak_status.status = "✅ Aktif (Çoklu Sorgu & Varyant Taraması)"
            hrefs = sorted(set(re.findall(r'href=["\'](/[^"\']+\.html)["\']', s_html, re.IGNORECASE)))
            for h in hrefs:
                if matches_product_model(h, product.model_code, product.aliases):
                    full = "https://www.akakce.com" + h
                    if full not in candidate_pages:
                        candidate_pages.append(full)
            for li in re.findall(r"<li[^>]*data-pr=[^>]*>.*?</li>", s_html, re.IGNORECASE | re.DOTALL):
                title_m = re.findall(r'title=["\']([^"\']+)["\']', li, re.IGNORECASE)
                href_m = re.findall(r'href=["\'](/[^"\']+\.html)["\']', li, re.IGNORECASE)
                if href_m and any(matches_product_model(t, product.model_code, product.aliases) for t in title_m):
                    full = "https://www.akakce.com" + href_m[0]
                    if full not in candidate_pages:
                        candidate_pages.append(full)
        elif ak_status.status == "Bekliyor":
            ak_status.status = f"⚠️ {err or st}"
        if len(candidate_pages) >= 3:
            break

    offers: List[Offer] = []
    visited_pages = set()
    idx_page = 0
    while idx_page < len(candidate_pages) and len(visited_pages) < 3:
        page_url = candidate_pages[idx_page]
        idx_page += 1
        if page_url in visited_pages:
            continue
        visited_pages.add(page_url)

        pst, p_html, _ = http_get(page_url)
        ak_status.checked_count += 1
        if pst != 200 or not p_html:
            continue

        # ProductGroup sayfasında eşleşen alt renk/kod varyantlarını (hasVariant) da kuyruğa ekle!
        for ld_var in extract_jsonld_objects(p_html):
            if ld_var.get("@type") == "ProductGroup" and isinstance(ld_var.get("hasVariant"), list):
                for v_item in ld_var["hasVariant"]:
                    if not isinstance(v_item, dict):
                        continue
                    v_name = html_lib.unescape(str(v_item.get("name") or ""))
                    v_url = str(v_item.get("url") or "")
                    if v_url and v_url not in candidate_pages and matches_product_model(
                        f"{v_name} {v_url}", product.model_code, product.aliases
                    ):
                        candidate_pages.append(v_url)

        # Akakçe günlük fiyat geçmişi tablosundan son N günün en düşük fiyatını çıkar
        hist_low_tl, hist_low_date, hist_days_count = parse_akakce_historical_low(
            p_html, ndays=product.rules.lowest_ndays or 30
        )

        # #PL listesindeki satır bazlı taksit ve stok adedi bilgilerini çıkar
        pl_rows: List[Tuple[Optional[int], str, str]] = []
        pl_block = re.search(r'<ul[^>]*id=["\']PL["\'][^>]*>(.*?)</ul>', p_html, re.IGNORECASE | re.DOTALL)
        if pl_block:
            for li_html in re.findall(r"<li[^>]*>(.*?)</li>", pl_block.group(1), re.IGNORECASE | re.DOTALL):
                inst_c, inst_n = parse_max_installments(li_html)
                stock_m = re.findall(r"Stokta\s*[^<]+", li_html, re.IGNORECASE)
                stock_txt = re.sub(r"\s+", " ", stock_m[0]).strip() if stock_m else "Stokta"
                pl_rows.append((inst_c, inst_n, stock_txt))

        for ld in extract_jsonld_objects(p_html):
            if ld.get("@type") not in ("Product", "ProductGroup"):
                continue
            ld_name = html_lib.unescape(str(ld.get("name") or ""))
            if not (
                matches_product_model(ld_name, product.model_code, product.aliases)
                or matches_product_model(page_url, product.model_code, product.aliases)
            ):
                continue

            agg = ld.get("offers")
            raw_list: List[Dict[str, Any]] = []
            if isinstance(agg, dict):
                if isinstance(agg.get("offers"), list):
                    raw_list = agg["offers"]
                elif agg.get("@type") == "Offer":
                    raw_list = [agg]
            elif isinstance(agg, list):
                raw_list = agg

            page_level_inst, page_level_inst_note = parse_max_installments(str(ld.get("description") or ""))

            for idx, item in enumerate(raw_list):
                if not isinstance(item, dict):
                    continue
                avail = str(item.get("availability") or "")
                in_stock = "InStock" in avail
                price = parse_turkish_float(item.get("price"))
                seller_info = item.get("seller")
                seller_name = (
                    str(seller_info.get("name") or "")
                    if isinstance(seller_info, dict)
                    else str(seller_info or "Akakçe Satıcısı")
                )
                direct_merchant_url = str(item.get("url") or page_url)
                platform_label, mapped_key = _map_platform_key_from_seller(seller_name, direct_merchant_url)

                inst_count, inst_note, stock_txt = (None, "", "Stokta")
                if idx < len(pl_rows):
                    inst_count, inst_note, stock_txt = pl_rows[idx]
                if inst_count is None and page_level_inst is not None:
                    # Sayfa genelinde belirtilen maksimum taksit notunu bilgi olarak tut
                    inst_note = inst_note or f"12 taksite kadar (vade farklı/kart bazlı)"

                is_off = any(k in seller_name.lower() for k in OFFICIAL_PLATFORM_KEYWORDS)

                if in_stock:
                    ak_status.in_stock_hits += 1
                    if mapped_key and mapped_key in registry:
                        sub_site = registry[mapped_key]
                        sub_site.in_stock_hits += 1
                        if "Doğrudan" not in sub_site.status:
                            sub_site.status = "✅ Aktif (Akakçe Resmi Beslemesi)"

                offers.append(
                    Offer(
                        product_id=product.id,
                        product_name=product.name,
                        model_code=product.model_code,
                        platform=platform_label,
                        seller=seller_name or platform_label,
                        url=direct_merchant_url,
                        in_stock=in_stock,
                        price_tl=price,
                        installments=inst_count,
                        installment_note=inst_note,
                        stock_note=stock_txt if in_stock else "Stokta Yok",
                        is_official=is_off,
                        source_channel="Akakçe Pazaryeri Beslemesi",
                        title_on_site=ld_name,
                        historical_low_tl=hist_low_tl,
                        historical_low_date=hist_low_date,
                        historical_days_count=hist_days_count,
                    )
                )
    return offers


def scan_amazon_tr(product: ProductConfig, registry: Dict[str, SiteScanStatus]) -> List[Offer]:
    """Amazon.com.tr üzerinde doğrudan arama ve varsa doğrudan ASIN/ürün linki kontrolü yapar."""
    amz_status = registry["amazon"]
    offers: List[Offer] = []

    direct_url = product.direct_urls.get("amazon")
    if direct_url:
        st, p_html, err = http_get(direct_url)
        amz_status.checked_count += 1
        if st == 200 and p_html:
            amz_status.status = "✅ Aktif (Doğrudan Tarandı)"
            title_m = re.findall(r'<span[^>]*id=["\']productTitle["\'][^>]*>(.*?)</span>', p_html, re.I | re.S)
            title = html_lib.unescape(title_m[0]).strip() if title_m else product.name
            unavail = bool(
                re.search(r"Şu anda mevcut değil|Currently unavailable", p_html, re.IGNORECASE)
            )
            has_add_cart = bool(re.search(r'id=["\']add-to-cart-button["\']', p_html, re.IGNORECASE))
            in_stock = has_add_cart and not unavail

            price: Optional[float] = None
            core_div = re.search(
                r'id=["\'](?:corePriceDisplay_desktop_feature_div|corePrice_feature_div|apex_desktop)["\'][^>]*>(.*?)</div>\s*</div>',
                p_html,
                re.IGNORECASE | re.DOTALL,
            )
            if in_stock and core_div:
                offscreen = re.findall(r'class=["\']a-offscreen["\'][^>]*>([^<]+)<', core_div.group(1))
                if offscreen:
                    price = parse_turkish_float(offscreen[0])

            inst_c, inst_n = parse_max_installments(p_html) if in_stock else (None, "")
            if in_stock:
                amz_status.in_stock_hits += 1
            offers.append(
                Offer(
                    product_id=product.id,
                    product_name=product.name,
                    model_code=product.model_code,
                    platform="Amazon.com.tr",
                    seller="Amazon.com.tr",
                    url=direct_url,
                    in_stock=in_stock,
                    price_tl=price,
                    installments=inst_c,
                    installment_note=inst_n,
                    stock_note="Stokta" if in_stock else "Şu anda mevcut değil",
                    is_official=True,
                    source_channel="Doğrudan Amazon.com.tr",
                    title_on_site=title,
                )
            )
            return offers

    # Arama sayfası kontrolü
    search_url = f"https://www.amazon.com.tr/s?k={urllib.parse.quote(product.model_code)}"
    st, s_html, err = http_get(search_url)
    amz_status.checked_count += 1
    if st != 200 or not s_html:
        if amz_status.status == "Bekliyor":
            amz_status.status = f"⚠️ {err or st}"
        return offers

    amz_status.status = "✅ Aktif (Doğrudan Tarandı)"
    seen_asins = set()
    for m in re.finditer(r'data-asin=["\']([A-Z0-9]{10})["\']', s_html):
        asin = m.group(1)
        if asin in seen_asins:
            continue
        chunk = s_html[m.start() : m.start() + 5500]
        # DİKKAT: Amazon linklerindeki '&keywords=MTP-E735...' izleme parametresinin yanlış eşleşme
        # üretmemesi için yalnızca kartın görünür <h2> başlık metnini kontrol et!
        h2_matches = re.findall(r"<h2[^>]*>(.*?)</h2>", chunk, re.IGNORECASE | re.DOTALL)
        visible_title = " ".join(
            html_lib.unescape(re.sub(r"<[^>]+>", " ", h)) for h in h2_matches
        ).strip()
        if not matches_product_model(visible_title, product.model_code, product.aliases):
            continue
        seen_asins.add(asin)
        whole = re.findall(r'a-price-whole["\'][^>]*>([^<]+)<', chunk)
        frac = re.findall(r'a-price-fraction["\'][^>]*>([^<]+)<', chunk)
        price = None
        if whole:
            raw_p = whole[0].strip() + ("," + frac[0].strip() if frac else "")
            price = parse_turkish_float(raw_p)
        if price is None or price <= 0:
            continue

        # Ürün detay sayfasından (#productTitle ve add-to-cart-button) ikincil doğrulama yap
        dp_url = f"https://www.amazon.com.tr/dp/{asin}"
        pst, p_html, _ = http_get(dp_url)
        if pst == 200 and p_html:
            unavail = bool(re.search(r"Şu anda mevcut değil|Currently unavailable", p_html, re.I))
            has_cart = bool(re.search(r'id=["\']add-to-cart-button["\']', p_html, re.I))
            if unavail or not has_cart:
                continue

        amz_status.in_stock_hits += 1
        offers.append(
            Offer(
                product_id=product.id,
                product_name=product.name,
                model_code=product.model_code,
                platform="Amazon.com.tr",
                seller="Amazon.com.tr",
                url=dp_url,
                in_stock=True,
                price_tl=price,
                stock_note="Stokta",
                is_official=True,
                source_channel="Doğrudan Amazon.com.tr",
                title_on_site=visible_title or f"{product.name} ({asin})",
            )
        )
    return offers


def scan_pazarama(product: ProductConfig, registry: Dict[str, SiteScanStatus]) -> List[Offer]:
    """Pazarama üzerinde doğrudan arama ve Schema.org Product JSON-LD okur."""
    paz_status = registry["pazarama"]
    offers: List[Offer] = []

    candidate_urls: List[str] = []
    if product.direct_urls.get("pazarama"):
        candidate_urls.append(product.direct_urls["pazarama"])
    else:
        s_url = f"https://www.pazarama.com/arama?q={urllib.parse.quote(product.model_code)}"
        st, s_html, err = http_get(s_url)
        paz_status.checked_count += 1
        if st == 200 and s_html:
            paz_status.status = "✅ Aktif (Doğrudan Tarandı)"
            links = sorted(set(re.findall(r'href=["\'](/[^"\']+-p-\d+)["\']', s_html, re.IGNORECASE)))
            for rel in links:
                if matches_product_model(rel, product.model_code, product.aliases):
                    candidate_urls.append("https://www.pazarama.com" + rel)
        elif paz_status.status == "Bekliyor":
            paz_status.status = f"⚠️ {err or st}"

    for u in candidate_urls[:2]:
        st, p_html, _ = http_get(u)
        paz_status.checked_count += 1
        if st != 200 or not p_html:
            continue
        paz_status.status = "✅ Aktif (Doğrudan Tarandı)"
        for ld in extract_jsonld_objects(p_html):
            if ld.get("@type") != "Product":
                continue
            name = html_lib.unescape(str(ld.get("name") or ""))
            if not matches_product_model(name, product.model_code, product.aliases):
                continue
            off = ld.get("offers") or {}
            if isinstance(off, list):
                off = off[0] if off else {}
            in_stock = "InStock" in str(off.get("availability") or "")
            price = parse_turkish_float(off.get("price"))
            seller = str(off.get("seller") or "Pazarama")
            inst_c, inst_n = parse_max_installments(p_html)
            if in_stock:
                paz_status.in_stock_hits += 1
            offers.append(
                Offer(
                    product_id=product.id,
                    product_name=product.name,
                    model_code=product.model_code,
                    platform="Pazarama",
                    seller=f"Pazarama/{seller}" if seller != "Pazarama" else "Pazarama",
                    url=str(ld.get("url") or u),
                    in_stock=in_stock,
                    price_tl=price,
                    installments=inst_c,
                    installment_note=inst_n,
                    stock_note="Stokta" if in_stock else "Tükendi",
                    source_channel="Doğrudan Pazarama",
                    title_on_site=name,
                )
            )
    return offers


def scan_generic_jsonld_site(
    product: ProductConfig,
    site_key: str,
    platform_name: str,
    search_url: str,
    registry: Dict[str, SiteScanStatus],
    is_official_store: bool = False,
    covered_by_akakce: bool = False,
) -> List[Offer]:
    """Saat & Saat, Gündüz Saat, Marka Saatçilik, Beymen, İdefix, Cimri, Trendyol, Hepsiburada, N11
    gibi sitelerde doğrudan ürün URL'i veya arama sayfası üzerinden Schema.org JSON-LD okur.
    WAF (HTTP 403) koruması varsa zorlama yapmaz ve durumu şeffafça işaretler.
    """
    site_status = registry[site_key]
    offers: List[Offer] = []

    target_url = product.direct_urls.get(site_key) or search_url
    st, html_text, err = http_get(target_url)
    site_status.checked_count += 1

    if st in (403, 429) or "Attention Required! | Cloudflare" in html_text or "Just a moment..." in html_text:
        if covered_by_akakce:
            if not site_status.status.startswith("✅"):
                site_status.status = "✅ Akakçe Beslemesiyle Kontrol Edildi (Doğrudan WAF)"
        else:
            site_status.status = "🛡️ Cloudflare/WAF Korumalı (Doğrudan Bot Erişimi Kapalı)"
        return offers

    if st != 200 or not html_text:
        if site_status.status == "Bekliyor":
            site_status.status = (
                "✅ Akakçe Beslemesiyle Kontrol Edildi"
                if covered_by_akakce
                else f"⚠️ Erişim ({err or st})"
            )
        return offers

    site_status.status = "✅ Aktif (Doğrudan Tarandı)"

    # Sayfada doğrudan Product JSON-LD varsa ayrıştır
    for ld in extract_jsonld_objects(html_text):
        if ld.get("@type") not in ("Product", "ProductGroup"):
            continue
        name = html_lib.unescape(str(ld.get("name") or ""))
        if not matches_product_model(name, product.model_code, product.aliases):
            continue
        off_raw = ld.get("offers") or {}
        off_list = off_raw if isinstance(off_raw, list) else ([off_raw] if isinstance(off_raw, dict) else [])
        for off in off_list:
            if off.get("@type") == "AggregateOffer" and isinstance(off.get("offers"), list):
                sub_offers = off["offers"]
            else:
                sub_offers = [off]
            for sub in sub_offers:
                avail = str(sub.get("availability") or "")
                has_gelince = bool(re.search(r"Gelince\s+Haber\s+Ver|Stokta\s+Yok|Tükendi", html_text, re.I))
                in_stock = ("InStock" in avail) and not has_gelince
                price = parse_turkish_float(sub.get("price") or sub.get("lowPrice"))
                inst_c, inst_n = parse_max_installments(html_text)
                if in_stock:
                    site_status.in_stock_hits += 1
                offers.append(
                    Offer(
                        product_id=product.id,
                        product_name=product.name,
                        model_code=product.model_code,
                        platform=platform_name,
                        seller=platform_name,
                        url=str(sub.get("url") or ld.get("url") or target_url),
                        in_stock=in_stock,
                        price_tl=price,
                        installments=inst_c,
                        installment_note=inst_n,
                        stock_note="Stokta" if in_stock else "Tükendi",
                        is_official=is_official_store,
                        source_channel=f"Doğrudan {platform_name}",
                        title_on_site=name,
                    )
                )

    # Arama sayfası ise eşleşen ürün linklerini takip et (en fazla 2 ürün sayfası)
    if not offers and not product.direct_urls.get(site_key):
        parsed_base = urllib.parse.urlsplit(search_url)
        origin = f"{parsed_base.scheme}://{parsed_base.netloc}"
        hrefs = sorted(set(re.findall(r'href=["\']([^"\']+)["\']', html_text, re.IGNORECASE)))
        matched_urls: List[str] = []
        for h in hrefs:
            if matches_product_model(h, product.model_code, product.aliases):
                full_u = h if h.startswith("http") else origin + "/" + h.lstrip("/")
                if full_u not in matched_urls:
                    matched_urls.append(full_u)

        for prod_u in matched_urls[:2]:
            pst, p_html, _ = http_get(prod_u)
            site_status.checked_count += 1
            if pst != 200 or not p_html:
                continue
            for ld in extract_jsonld_objects(p_html):
                if ld.get("@type") != "Product":
                    continue
                name = html_lib.unescape(str(ld.get("name") or ""))
                if not matches_product_model(f"{name} {prod_u}", product.model_code, product.aliases):
                    continue
                off = ld.get("offers") or {}
                if isinstance(off, list):
                    off = off[0] if off else {}
                in_stock = "InStock" in str(off.get("availability") or "")
                price = parse_turkish_float(off.get("price"))
                inst_c, inst_n = parse_max_installments(p_html)
                if in_stock:
                    site_status.in_stock_hits += 1
                offers.append(
                    Offer(
                        product_id=product.id,
                        product_name=product.name,
                        model_code=product.model_code,
                        platform=platform_name,
                        seller=platform_name,
                        url=prod_u,
                        in_stock=in_stock,
                        price_tl=price,
                        installments=inst_c,
                        installment_note=inst_n,
                        stock_note="Stokta" if in_stock else "Tükendi",
                        is_official=is_official_store,
                        source_channel=f"Doğrudan {platform_name}",
                        title_on_site=name,
                    )
                )
    return offers


def deduplicate_offers(offers: List[Offer]) -> List[Offer]:
    """Aynı URL veya aynı (platform, satıcı, fiyat) kombinasyonuna sahip mükerrer kayıtları birleştirir."""
    unique: Dict[str, Offer] = {}
    for off in offers:
        clean_url = off.url.split("#")[0].strip()
        key = f"{off.product_id}|{off.seller.lower()}|{clean_url}"
        existing = unique.get(key)
        if existing is None:
            unique[key] = off
        else:
            # Taksit bilgisi veya stok durumu daha zengin olanı koru
            if (off.installments or 0) > (existing.installments or 0):
                unique[key] = off
    # Önce stokta olanlar, sonra resmi satıcı/en düşük fiyat sıralaması
    return sorted(
        unique.values(),
        key=lambda o: (
            not o.in_stock,
            o.price_tl if o.price_tl is not None else 999_999_999.0,
            not o.is_official,
        ),
    )


def is_watch_category_product(product: ProductConfig) -> bool:
    """Ürünün saat kategorisinde olup olmadığını belirler (MacBook/iPhone vb. için saat butiklerini atlar)."""
    hay = f"{product.brand} {product.name} {product.model_code}".lower()
    if any(kw in hay for kw in NON_WATCH_CATEGORY_KEYWORDS):
        return False
    return True


def scan_product_across_sites(
    product: ProductConfig,
    registry: Dict[str, SiteScanStatus],
    probe_waf_sites: bool = True,
) -> List[Offer]:
    """Bir ürünü uygun resmi mağazalar, karşılaştırma siteleri ve pazaryerlerinde paralel tarar."""
    q = urllib.parse.quote(product.model_code)
    tasks = [
        lambda: scan_akakce(product, registry),
        lambda: scan_amazon_tr(product, registry),
        lambda: scan_pazarama(product, registry),
        lambda: scan_generic_jsonld_site(
            product,
            "beymen",
            "Beymen",
            f"https://www.beymen.com/tr/search?q={q}",
            registry,
            is_official_store=True,
        ),
    ]

    if is_watch_category_product(product):
        tasks.extend(
            [
                lambda: scan_ersa_or_shopcasio(product, "https://www.ersasaat.com.tr", "ersasaat", "Ersa Saat", registry),
                lambda: scan_ersa_or_shopcasio(product, "https://shopcasio.ersasaat.com.tr", "shopcasio", "ShopCasio", registry),
                lambda: scan_generic_jsonld_site(
                    product,
                    "saatvesaat",
                    "Saat & Saat",
                    f"https://www.saatvesaat.com.tr/catalogsearch/result/?q={q}",
                    registry,
                    is_official_store=True,
                ),
                lambda: scan_generic_jsonld_site(
                    product,
                    "gunduzsaat",
                    "Gündüz Saat",
                    f"https://www.gunduzsaat.com.tr/",
                    registry,
                    is_official_store=True,
                ),
                lambda: scan_generic_jsonld_site(
                    product,
                    "markasaatcilik",
                    "Marka Saatçilik",
                    f"https://www.markasaatcilik.com/Arama?q={q}",
                    registry,
                    is_official_store=True,
                ),
            ]
        )
    else:
        tasks.extend(
            [
                lambda: scan_generic_jsonld_site(
                    product,
                    "troy",
                    "Troy (Apple Yetkili)",
                    f"https://www.troyestore.com/ara?q={q}",
                    registry,
                    is_official_store=True,
                    covered_by_akakce=True,
                ),
                lambda: scan_generic_jsonld_site(
                    product,
                    "gurgencler",
                    "Gürgençler (Apple Yetkili)",
                    f"https://www.gurgencler.com.tr/catalogsearch/result/?q={q}",
                    registry,
                    is_official_store=True,
                    covered_by_akakce=True,
                ),
            ]
        )

    # İdefix doğrudan URL tanımlıysa veya ilk ürün taramasında Pazaryeri/Cimri doğrudan erişim testi
    if product.direct_urls.get("idefix") or probe_waf_sites:
        tasks.append(
            lambda: scan_generic_jsonld_site(
                product,
                "idefix",
                "İdefix",
                f"https://www.idefix.com/arama/?q={q}",
                registry,
                covered_by_akakce=True,
            )
        )
    if probe_waf_sites or product.direct_urls.get("cimri"):
        tasks.append(
            lambda: scan_generic_jsonld_site(
                product,
                "cimri",
                "Cimri",
                f"https://www.cimri.com/arama?q={q}",
                registry,
                covered_by_akakce=False,
            )
        )
    if probe_waf_sites or product.direct_urls.get("trendyol"):
        tasks.append(
            lambda: scan_generic_jsonld_site(
                product,
                "trendyol",
                "Trendyol",
                f"https://www.trendyol.com/sr?q={q}",
                registry,
                covered_by_akakce=True,
            )
        )
    if probe_waf_sites or product.direct_urls.get("hepsiburada"):
        tasks.append(
            lambda: scan_generic_jsonld_site(
                product,
                "hepsiburada",
                "Hepsiburada",
                f"https://www.hepsiburada.com/ara?q={q}",
                registry,
                covered_by_akakce=True,
            )
        )
    if probe_waf_sites or product.direct_urls.get("n11"):
        tasks.append(
            lambda: scan_generic_jsonld_site(
                product,
                "n11",
                "N11",
                f"https://www.n11.com/arama?q={q}",
                registry,
                covered_by_akakce=True,
            )
        )

    collected: List[Offer] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(fn) for fn in tasks]
        for fut in as_completed(futures):
            try:
                res = fut.result()
                if res:
                    collected.extend(res)
            except Exception:
                continue

    return deduplicate_offers(collected)
