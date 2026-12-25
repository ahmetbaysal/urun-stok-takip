"""Çift Modelli Yapay Zeka Araştırma Planlayıcısı ve Çapraz Model Doğrulayıcısı (Cross-Model Verifier).

Mimari:
1. Model A — Araştırma & Sorgu Planlayıcı (`PRIMARY_PLANNER_MODEL` = `openai/gpt-4o-mini`):
   Kullanıcının doğal dilde yazdığı ürün talebini çözümler; marka, temiz ürün adı, alternatif arama sorguları,
   zorunlu teknik özellikler, yasaklı (rakip/aksesuar) kelimeler ve fiyat/taksit/dip-fiyat kurallarını üretir.
2. Model B — Bağımsız Hakem & Sonuç Doğrulayıcı (`SECONDARY_VERIFIER_MODEL` = `meta/Llama-3.3-70B-Instruct`):
   Farklı bir yapay zeka ailesi (Meta Llama 3.3 70B; yedek: Microsoft Phi-4) kullanarak e-ticaret sitelerinden
   dönen aday ürünlerin gerçekten istenen ürün olup olmadığını, varyant/kapasite uyumunu ve fiyat mantığını
   bağımsız olarak denetler. Onaylanmayan (`approved=False`) hiçbir sonuç kullanıcıya bildirilmez.

Kimlik Doğrulama:
- GitHub Actions üzerinde ek hiçbir API anahtarı gerektirmeden `permissions: models: read` ve yerleşik
  `GITHUB_TOKEN` ile `https://models.github.ai/inference/chat/completions` üzerinden çalışır.
- İsteğe bağlı olarak `AI_API_KEY` veya `OPENAI_API_KEY` ortam değişkeni verilirse onu da destekler.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import hashlib
import json
import os
import re
from typing import Any, Dict, List, Optional, Tuple
import urllib.error
import urllib.request

from .models import Offer, ProductConfig

GITHUB_MODELS_ENDPOINT = "https://models.github.ai/inference/chat/completions"

# Model A: Sorgu anlama ve çoklu arama planlama (OpenAI ailesi)
PRIMARY_PLANNER_MODELS = (
    "openai/gpt-4o-mini",
    "openai/gpt-4o",
)

# Model B: Sonuç doğrulama hakemi — Model A'dan TAMAMEN FARKLI model ailesi (Meta Llama / Microsoft Phi)
SECONDARY_VERIFIER_MODELS = (
    "meta/Llama-3.3-70B-Instruct",
    "microsoft/Phi-4",
    "mistral-ai/Ministral-3B",
)


@dataclass
class AIResearchPlan:
    """Model A tarafından üretilen akıllı ürün araştırma planı."""

    brand: str = ""
    canonical_name: str = ""
    primary_query: str = ""
    alternative_queries: List[str] = field(default_factory=list)
    must_have_terms: List[str] = field(default_factory=list)
    exclude_terms: List[str] = field(default_factory=list)
    category: str = "general"  # "watch", "electronics", "general"
    rules_patch: Dict[str, Any] = field(default_factory=dict)
    planner_model: str = ""


@dataclass
class OfferVerdict:
    """Model B (Bağımsız Hakem) tarafından tek bir teklif için verilen doğruluk kararı."""

    approved: bool
    confidence: int
    reason: str
    verifier_model: str


def _get_ai_token_and_endpoint() -> Tuple[str, str]:
    custom_key = (os.getenv("AI_API_KEY") or os.getenv("OPENAI_API_KEY") or "").strip()
    custom_url = (os.getenv("AI_API_ENDPOINT") or "").strip()
    if custom_key:
        return custom_key, (custom_url or "https://api.openai.com/v1/chat/completions")
    gh_token = (os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN") or "").strip()
    return gh_token, (custom_url or GITHUB_MODELS_ENDPOINT)


def is_ai_available() -> bool:
    token, _ = _get_ai_token_and_endpoint()
    return bool(token)


def _extract_json_block(raw_text: str) -> Optional[Dict[str, Any]]:
    """Model çıktısındaki JSON nesnesini güvenli şekilde ayrıştırır."""
    if not raw_text:
        return None
    cleaned = raw_text.strip()
    # Markdown ```json ... ``` bloğunu temizle
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL | re.IGNORECASE)
    if fence:
        cleaned = fence.group(1)
    else:
        brace_start = cleaned.find("{")
        brace_end = cleaned.rfind("}")
        if brace_start != -1 and brace_end > brace_start:
            cleaned = cleaned[brace_start : brace_end + 1]
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def call_chat_model(
    model_candidates: Tuple[str, ...],
    system_prompt: str,
    user_prompt: str,
    max_tokens: int = 700,
    timeout: int = 18,
) -> Tuple[Optional[Dict[str, Any]], str]:
    """Verilen model adaylarını sırayla deneyerek JSON yanıt döndürür. (parsed_json, kullanilan_model)."""
    token, endpoint = _get_ai_token_and_endpoint()
    if not token:
        return None, ""

    for model_id in model_candidates:
        payload = json.dumps(
            {
                "model": model_id,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.1,
                "max_tokens": max_tokens,
            }
        ).encode("utf-8")

        req = urllib.request.Request(
            endpoint,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = json.loads(resp.read().decode("utf-8", errors="ignore"))
                choices = body.get("choices") or []
                if not choices:
                    continue
                content = str((choices[0].get("message") or {}).get("content") or "")
                parsed = _extract_json_block(content)
                if parsed is not None:
                    short_name = model_id.split("/")[-1]
                    return parsed, short_name
        except urllib.error.HTTPError as exc:
            # Model mevcut değilse veya hız sınırına takıldıysa sıradaki farklı yedek modele geç
            if exc.code in (400, 404, 429, 500, 502, 503):
                continue
            return None, ""
        except Exception:
            continue

    return None, ""


def plan_product_research_with_ai(raw_user_query: str) -> Optional[AIResearchPlan]:
    """Model A (`openai/gpt-4o-mini`) ile kullanıcı ürün talebini derin araştırma planına dönüştürür."""
    if not is_ai_available() or not raw_user_query.strip():
        return None

    system_prompt = (
        "Sen Türkiye e-ticaret piyasasında (Akakçe, Ersa Saat, Troy, Gürgençler, Hepsiburada, Trendyol, N11, Amazon TR) "
        "uzman bir ürün araştırma planlayıcısısın. Kullanıcının yazdığı metinden ürün bilgilerini ve varsa bildirim "
        "kurallarını çıkarıp SADECE geçerli bir JSON nesnesi döndür. Başka açıklama yazma.\n"
        "JSON şeması:\n"
        "{\n"
        '  "brand": "Marka adı (örn: Apple, Casio, Sony, Dyson)",\n'
        '  "canonical_name": "Temiz tam ürün adı (kural ifadeleri hariç, örn: Apple MacBook Pro M6 24GB RAM 1TB SSD)",\n'
        '  "primary_query": "E-ticaret araması için en isabetli anahtar sorgu (örn: Apple MacBook Pro M6 24GB 1TB veya MTP-E735AR-1AV)",\n'
        '  "alternative_queries": ["En fazla 2 alternatif arama sorgusu (örn: boşluklu/kısa varyant veya Casio DF kodu)"],\n'
        '  "must_have_terms": ["İlanda mutlaka bulunması gereken ayırt edici model/kapasite terimleri"],\n'
        '  "exclude_terms": ["Karışabilecek yanlış varyantlar, rakip markalar veya kılıf/koruyucu aksesuarlar"],\n'
        '  "category": "watch | electronics | general",\n'
        '  "rules": {\n'
        '    "max_price_tl": null veya sayı,\n'
        '    "min_installments": null veya tam sayı,\n'
        '    "min_discount_pct": null veya sayı,\n'
        '    "lowest_ndays": null veya tam sayı (örn: kullanıcı son 30 gün en düşük/dip fiyat dediyse 30)\n'
        "  }\n"
        "}\n"
        "ÖNEMLİ: '24GB' veya '1TB' gibi donanım kapasitelerini tek başına primary_query yapma; marka ve model ailesini koru!"
    )

    parsed, used_model = call_chat_model(
        PRIMARY_PLANNER_MODELS,
        system_prompt=system_prompt,
        user_prompt=f"Kullanıcı girdisi: {raw_user_query.strip()}",
        max_tokens=500,
    )
    if not parsed:
        return None

    primary_q = str(parsed.get("primary_query") or "").strip()
    canonical = str(parsed.get("canonical_name") or primary_q).strip()
    if not primary_q or len(primary_q) < 3:
        return None

    raw_rules = parsed.get("rules") if isinstance(parsed.get("rules"), dict) else {}
    rules_patch: Dict[str, Any] = {}
    for k in ("max_price_tl", "min_discount_pct"):
        if raw_rules.get(k) is not None:
            try:
                val = float(raw_rules[k])
                if val > 0:
                    rules_patch[k] = val
            except (ValueError, TypeError):
                pass
    for k in ("min_installments", "lowest_ndays"):
        if raw_rules.get(k) is not None:
            try:
                val_i = int(float(raw_rules[k]))
                if val_i > 0:
                    rules_patch[k] = val_i
            except (ValueError, TypeError):
                pass

    alt_q = [str(x).strip() for x in (parsed.get("alternative_queries") or []) if str(x).strip()]
    must_terms = [str(x).strip() for x in (parsed.get("must_have_terms") or []) if str(x).strip()]
    excl_terms = [str(x).strip() for x in (parsed.get("exclude_terms") or []) if str(x).strip()]
    cat = str(parsed.get("category") or "general").lower()
    if cat not in ("watch", "electronics", "general"):
        cat = "general"

    return AIResearchPlan(
        brand=str(parsed.get("brand") or "").strip(),
        canonical_name=canonical,
        primary_query=primary_q,
        alternative_queries=alt_q[:2],
        must_have_terms=must_terms[:8],
        exclude_terms=excl_terms[:10],
        category=cat,
        rules_patch=rules_patch,
        planner_model=used_model,
    )


def _offer_cache_signature(product: ProductConfig, offer: Offer) -> str:
    """Aynı ürün + ilan başlığı + URL kombinasyonu için önbellek anahtarı üretir."""
    raw = f"{product.model_code.lower()}|{product.name.lower()}|{offer.title_on_site.lower()}|{offer.url.split('?')[0].lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def verify_offers_with_secondary_model(
    product: ProductConfig,
    offers: List[Offer],
    verification_cache: Optional[Dict[str, Any]] = None,
    max_batch: int = 12,
) -> Tuple[List[Offer], List[Tuple[Offer, str]], str]:
    """Model B (`meta/Llama-3.3-70B-Instruct` — bağımsız ikinci model!) ile bulunan stok tekliflerinin
    gerçekten hedef ürüne ait olduğunu çapraz doğrular.

    Döndürür: `(onaylanan_teklifler, [(reddedilen_teklif, gerekce), ...], kullanilan_hakem_model)`
    """
    in_stock_offers = [o for o in offers if o.in_stock]
    out_of_stock_offers = [o for o in offers if not o.in_stock]

    if not in_stock_offers or not is_ai_available():
        return offers, [], ""

    cache = verification_cache if verification_cache is not None else {}
    approved_in_stock: List[Offer] = []
    rejected_in_stock: List[Tuple[Offer, str]] = []
    uncached_pairs: List[Tuple[Offer, str]] = []
    verifier_model_used = ""

    for off in in_stock_offers:
        sig = _offer_cache_signature(product, off)
        cached_entry = cache.get(sig)
        if isinstance(cached_entry, dict) and "approved" in cached_entry:
            v_mod = str(cached_entry.get("model") or "Llama-3.3-70B")
            verifier_model_used = verifier_model_used or v_mod
            if cached_entry["approved"]:
                off.verified_by_model = v_mod
                off.verification_note = str(cached_entry.get("reason") or "Çapraz model doğrulandı")
                approved_in_stock.append(off)
            else:
                rejected_in_stock.append((off, str(cached_entry.get("reason") or "Hakem model reddetti")))
        else:
            uncached_pairs.append((off, sig))

    if uncached_pairs:
        batch = uncached_pairs[:max_batch]
        overflow = [p[0] for p in uncached_pairs[max_batch:]]

        candidates_payload = []
        for idx, (off, _) in enumerate(batch):
            candidates_payload.append(
                {
                    "index": idx,
                    "title_on_site": off.title_on_site or off.product_name,
                    "seller": off.seller,
                    "platform": off.platform,
                    "price_tl": off.price_tl,
                    "url": off.url[:180],
                }
            )

        system_prompt = (
            "Sen bağımsız bir E-Ticaret Ürün Doğruluk Denetçisisin (Cross-Model Judge). "
            "Görevin, arama motorundan dönen aday ilanların kullanıcının istediği ürünle BİREBİR aynı ürün olup olmadığını "
            "sıkı şekilde denetlemektir.\n"
            "Denetim Kuralları:\n"
            "1. Marka ve model ailesi birebir tutmalı (örn: Apple MacBook Pro istendiyse Lenovo, Asus, MacBook Air REDDEDİLMELİ).\n"
            "2. Belirtilen çip, RAM, depolama veya saat model kodu birebir tutmalı (örn: M6 24GB 1TB istendiyse M5, 16GB veya 512GB REDDEDİLMELİ; "
            "Casio MTP-E735AR-1AV istendiyse MTP-E735AR-1AVDF ONAYLANMALI ama MTP-E735D-1AV veya MTP-1302 REDDEDİLMELİ).\n"
            "3. Kılıf, ekran koruyucu, kordon, şarj aleti, adaptör gibi aksesuarlar (kullanıcı aksesuar istemediyse) REDDEDİLMELİ.\n"
            "4. Aşırı düşük/imkansız aksesuar veya replika fiyatları REDDEDİLMELİ.\n"
            "SADECE aşağıdaki JSON şemasında yanıt ver:\n"
            '{"verdicts": [{"index": 0, "approved": true, "confidence": 95, "reason": "Kısa Türkçe gerekçe"}]}'
        )

        user_prompt = json.dumps(
            {
                "requested_product": {
                    "brand": product.brand,
                    "name": product.name,
                    "model_code_or_query": product.model_code,
                    "aliases": product.aliases,
                },
                "candidate_offers": candidates_payload,
            },
            ensure_ascii=False,
        )

        parsed, judge_model = call_chat_model(
            SECONDARY_VERIFIER_MODELS,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=900,
            timeout=22,
        )

        if parsed and isinstance(parsed.get("verdicts"), list) and judge_model:
            verifier_model_used = judge_model
            verdict_by_idx: Dict[int, Dict[str, Any]] = {}
            for v in parsed["verdicts"]:
                if isinstance(v, dict) and isinstance(v.get("index"), int):
                    verdict_by_idx[v["index"]] = v

            for idx, (off, sig) in enumerate(batch):
                v_obj = verdict_by_idx.get(idx)
                if v_obj is None:
                    # Hakem yanıtında indeks eksikse deterministik filtreyi geçtiği için koru
                    off.verified_by_model = f"{judge_model} (kısmi)"
                    approved_in_stock.append(off)
                    continue

                is_ok = bool(v_obj.get("approved", True))
                reason = str(v_obj.get("reason") or ("Doğrulandı" if is_ok else "Ürün uyuşmazlığı"))

                # Önbellek boyutunu 500 kayıtla sınırla
                if len(cache) >= 500:
                    oldest_key = next(iter(cache))
                    cache.pop(oldest_key, None)
                cache[sig] = {"approved": is_ok, "reason": reason, "model": judge_model}

                if is_ok:
                    off.verified_by_model = judge_model
                    off.verification_note = reason
                    approved_in_stock.append(off)
                else:
                    rejected_in_stock.append((off, reason))

            approved_in_stock.extend(overflow)
        else:
            # API erişilemezse deterministik eşleştirici sonuçlarını kesintiye uğratmadan koru
            approved_in_stock.extend(off for off, _ in uncached_pairs)

    return approved_in_stock + out_of_stock_offers, rejected_in_stock, verifier_model_used

