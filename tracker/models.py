"""Veri modelleri: Ürün konfigürasyonu, akıllı kurallar, bulunan teklifler ve site durumları."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class ProductRules:
    """Bir ürün için tanımlanabilen akıllı bildirim kuralları.

    Varsayılan mod (Casio modelleri için): Sadece stok kontrolü (`notify_on_stock=True`).
    Opsiyonel kurallar (`max_price_tl`, `min_discount_pct`, `min_installments`) aktif edildiğinde
    stokta olan teklifler bu koşullara göre filtrelenir.
    """

    notify_on_stock: bool = True
    # Opsiyonel: Hedef üst fiyat (Örn: 5000.0 -> Sadece <= 5000 TL olduğunda bildir)
    max_price_tl: Optional[float] = None
    # Opsiyonel: Minimum indirim yüzdesi (Örn: 20.0 -> Referans veya önceki fiyata göre >= %20 indirim)
    min_discount_pct: Optional[float] = None
    # Opsiyonel: Referans liste/piyasa fiyatı (İndirim yüzdesi hesabında baz alınır; boşsa geçmiş medyan kullanılır)
    reference_price_tl: Optional[float] = None
    # Opsiyonel: Minimum taksit sayısı (Örn: 6 -> En az 6 taksit yapılabilen teklif olduğunda bildir)
    min_installments: Optional[int] = None
    # Opsiyonel: Sadece resmi distribütör / güvenilir pazaryeri satıcıları
    official_sellers_only: bool = False
    # Sahte/replika ürün koruması: Piyasa/referans fiyatının çok altındaki şüpheli ilanları eler
    anti_fake_min_price_tl: Optional[float] = None
    # Zaten stokta bildirilmiş bir üründe fiyat ek olarak bu yüzde kadar daha düşerse tekrar bildir (opsiyonel)
    re_alert_price_drop_pct: float = 8.0

    @classmethod
    def from_dict(cls, raw: Optional[Dict[str, Any]]) -> "ProductRules":
        data = raw or {}
        return cls(
            notify_on_stock=bool(data.get("notify_on_stock", True)),
            max_price_tl=float(data["max_price_tl"]) if data.get("max_price_tl") is not None else None,
            min_discount_pct=float(data["min_discount_pct"]) if data.get("min_discount_pct") is not None else None,
            reference_price_tl=float(data["reference_price_tl"]) if data.get("reference_price_tl") is not None else None,
            min_installments=int(data["min_installments"]) if data.get("min_installments") is not None else None,
            official_sellers_only=bool(data.get("official_sellers_only", False)),
            anti_fake_min_price_tl=float(data["anti_fake_min_price_tl"]) if data.get("anti_fake_min_price_tl") is not None else None,
            re_alert_price_drop_pct=float(data.get("re_alert_price_drop_pct", 8.0)),
        )

    def summary_label(self) -> str:
        parts: List[str] = []
        if self.notify_on_stock:
            parts.append("Stok Takibi")
        if self.max_price_tl is not None:
            parts.append(f"Hedef ≤ {format_price_tl(self.max_price_tl)}")
        if self.min_discount_pct is not None:
            parts.append(f"İndirim ≥ %{self.min_discount_pct:g}")
        if self.min_installments is not None:
            parts.append(f"En Az {self.min_installments} Taksit")
        if self.official_sellers_only:
            parts.append("Sadece Resmi Satıcı")
        return " + ".join(parts) if parts else "Pasif"


@dataclass
class ProductConfig:
    """Takip edilen tek bir ürünün tanımı."""

    id: str
    name: str
    brand: str
    model_code: str
    enabled: bool = True
    aliases: List[str] = field(default_factory=list)
    search_queries: List[str] = field(default_factory=list)
    direct_urls: Dict[str, str] = field(default_factory=dict)
    notes: str = ""
    rules: ProductRules = field(default_factory=ProductRules)

    @classmethod
    def from_dict(cls, raw: Dict[str, Any]) -> "ProductConfig":
        model_code = str(raw["model_code"]).strip()
        queries = raw.get("search_queries") or [model_code]
        return cls(
            id=str(raw.get("id") or model_code.lower()),
            name=str(raw.get("name") or f"{raw.get('brand', '')} {model_code}".strip()),
            brand=str(raw.get("brand") or ""),
            model_code=model_code,
            enabled=bool(raw.get("enabled", True)),
            aliases=[str(a) for a in raw.get("aliases", [])],
            search_queries=[str(q) for q in queries],
            direct_urls={str(k): str(v) for k, v in (raw.get("direct_urls") or {}).items()},
            notes=str(raw.get("notes") or ""),
            rules=ProductRules.from_dict(raw.get("rules")),
        )


@dataclass
class Offer:
    """Bir e-ticaret sitesi veya resmi satıcıda bulunan ürün kaydı."""

    product_id: str
    product_name: str
    model_code: str
    platform: str          # Örn: "Ersa Saat", "ShopCasio", "N11", "Hepsiburada", "Trendyol", "İdefix", "Amazon.com.tr", "Pazarama"
    seller: str            # Örn: "Ersa Saat (Resmi Distribütör)", "n11/novasaat", "Hepsiburada/Burak Saat"
    url: str               # Doğrudan satın alma sayfası linki
    in_stock: bool
    price_tl: Optional[float] = None
    list_price_tl: Optional[float] = None
    installments: Optional[int] = None
    installment_note: str = ""
    stock_note: str = ""
    is_official: bool = False
    source_channel: str = ""  # Örn: "Doğrudan Resmi Mağaza", "Akakçe Pazaryeri Beslemesi", "Doğrudan Pazaryeri"
    title_on_site: str = ""

    def effective_discount_pct(self, reference_price: Optional[float] = None) -> Optional[float]:
        if self.price_tl is None or self.price_tl <= 0:
            return None
        base = self.list_price_tl or reference_price
        if base and base > self.price_tl:
            return round(((base - self.price_tl) / base) * 100.0, 1)
        return None


@dataclass
class SiteScanStatus:
    """Ana ekranda (README.md) gösterilecek kontrol edilen site durumu."""

    key: str
    name: str
    category: str
    domain: str
    method: str
    status: str = "Bekliyor"
    checked_count: int = 0
    in_stock_hits: int = 0
    note: str = ""


def format_price_tl(value: Optional[float]) -> str:
    """5669.1 -> '5.669,10 TL' şeklinde Türkçe para formatı."""
    if value is None:
        return "—"
    formatted = f"{value:,.2f}"
    formatted = formatted.replace(",", "X").replace(".", ",").replace("X", ".")
    return f"{formatted} TL"
