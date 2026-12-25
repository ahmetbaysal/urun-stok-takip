"""Model eşleştirici ve akıllı kural motoru birim testleri."""

import unittest

from tracker.matcher import matches_product_model
from tracker.models import Offer, ProductConfig, ProductRules
from tracker.rules import evaluate_product_alerts


class MatcherAndRulesTests(unittest.TestCase):
    def test_exact_casio_model_matching_and_no_cross_contamination(self) -> None:
        # DF / UDF distribütör son eklerini tanımalı
        self.assertTrue(matches_product_model("Casio Standart MTP-E735AR-1AVDF Kol Saati", "MTP-E735AR-1AV"))
        self.assertTrue(matches_product_model("Casio MTP-E735AR-1AV Erkek Kol Saati", "MTP-E735AR-1AV"))
        # Benzer kodları (D-1AV, AR-7AV, AR-2A2V) kesinlikle karıştırmamalı
        self.assertFalse(matches_product_model("Casio MTP-E735D-1AVDF Kol Saati", "MTP-E735AR-1AV"))
        self.assertFalse(matches_product_model("Casio MTP-E735AR-2A2VDF Kol Saati", "MTP-E735AR-2A1V"))
        self.assertFalse(matches_product_model("Casio MTP-E735D-7AVDF Kol Saati", "MTP-E735D-1AV"))
        # Outlet ve yedek kordonları elemeli
        self.assertFalse(matches_product_model("casio-mtp-e735d-1avdf_outlet-saat", "MTP-E735D-1AV"))
        self.assertFalse(matches_product_model("Casio MTP-E735D-1AV Yedek Kordon", "MTP-E735D-1AV"))

    def test_descriptive_macbook_matching_blocks_lenovo_and_wrong_specs(self) -> None:
        query = "Apple MacBook Pro M6 24GB 1TB"
        # Doğru ürün (Akakçe'de 'Apple' yazmadan 'MacBook Pro' ve '24 GB 1 TB' ayrı yazılsa bile eşleşmeli!)
        self.assertTrue(
            matches_product_model(
                'MacBook Pro M6 24 GB 1 TB SSD 14.2" MHWU4TU/A Uzay Siyahı',
                query,
            )
        )
        self.assertTrue(
            matches_product_model(
                "/laptop-notebook/en-ucuz-macbook-pro-m6-24-gb-1-tb-ssd-14-2-mhwu4tu-a-uzay-siyahi-fiyati,1789243137.html",
                query,
            )
        )
        # Lenovo / farklı marka KESİNLİKLE eşleşmemeli!
        self.assertFalse(
            matches_product_model(
                "Lenovo IdeaPad Slim 3 16IRH10 Intel Core i7-13620H 24GB 512GB SSD",
                query,
            )
        )
        # Farklı RAM / SSD / çip / seri (16GB, 32GB, M5, Air) KESİNLİKLE eşleşmemeli!
        self.assertFalse(matches_product_model('MacBook Pro M6 16 GB 1 TB SSD 14.2"', query))
        self.assertFalse(matches_product_model('MacBook Pro M5 24 GB 1 TB SSD 14.2"', query))
        self.assertFalse(matches_product_model('MacBook Air M6 24 GB 1 TB SSD 13.6"', query))
        # Ekran koruyucu / uyumlu aksesuar KESİNLİKLE eşleşmemeli!
        self.assertFalse(
            matches_product_model(
                "Apple MacBook Pro 14.2 inç M5 M6 Uyumlu Parlak Ekran Koruyucu 24GB 1TB",
                query,
            )
        )

    def test_lowest_30_day_price_rule(self) -> None:
        prod = ProductConfig(
            id="mbp-m6",
            name="Apple MacBook Pro M6 24GB RAM 1TB SSD",
            brand="Apple",
            model_code="Apple MacBook Pro M6 24GB 1TB",
            rules=ProductRules(notify_on_stock=True, lowest_ndays=30),
        )
        # Güncel fiyat (144.399 TL) > Son 30 gün en düşük (121.999 TL) -> Bildirim ATMAMALI
        high_offer = Offer(
            "mbp-m6",
            prod.name,
            prod.model_code,
            "Troy (Apple Yetkili)",
            "troy e-store",
            "https://www.troyestore.com/mbp",
            True,
            price_tl=144399.0,
            historical_low_tl=121999.0,
            historical_low_date="2026-11-29",
            historical_days_count=26,
        )
        dec1, st1 = evaluate_product_alerts(prod, [high_offer], {}, "2026-12-25 22:00")
        self.assertFalse(dec1.should_notify)
        self.assertEqual(st1["historical_nday_low_tl"], 121999.0)

        # Fiyat son 30 günün en düşüğüne (<= 121.999 TL) indiğinde -> Bildirim ATMALI!
        dip_offer = Offer(
            "mbp-m6",
            prod.name,
            prod.model_code,
            "Troy (Apple Yetkili)",
            "troy e-store",
            "https://www.troyestore.com/mbp",
            True,
            price_tl=121499.0,
            historical_low_tl=121999.0,
            historical_low_date="2026-11-29",
            historical_days_count=26,
        )
        dec2, _ = evaluate_product_alerts(prod, [dip_offer], st1, "2026-12-26 10:00")
        self.assertTrue(dec2.should_notify)
        self.assertIn("Son 30 günün en düşük fiyatı yakalandı", dec2.reason)

    def test_combined_price_and_installment_rule(self) -> None:
        prod = ProductConfig(
            id="test-watch",
            name="Test Saat",
            brand="Casio",
            model_code="MTP-E735D-1AV",
            rules=ProductRules(
                notify_on_stock=True,
                max_price_tl=7300.0,
                min_installments=6,
                anti_fake_min_price_tl=1500.0,
            ),
        )
        offers = [
            # Sahte/replika aşırı ucuz ilan -> elenmeli
            Offer("test-watch", "Test Saat", "MTP-E735D-1AV", "Pazaryeri", "Şüpheli Satıcı", "https://ex.com/fake", True, price_tl=850.0, installments=6),
            # Ucuz ama taksit yok -> min_installments=6 nedeniyle eşleşmemeli
            Offer("test-watch", "Test Saat", "MTP-E735D-1AV", "N11", "n11/novasaat", "https://ex.com/n11", True, price_tl=5669.10, installments=None),
            # Hem <= 7300 TL hem de 6 taksit -> EŞLEŞMELİ!
            Offer("test-watch", "Test Saat", "MTP-E735D-1AV", "Hepsiburada", "Hepsiburada/Burak Saat", "https://ex.com/hb", True, price_tl=7200.0, installments=6, installment_note="Peşin fiyatına 6 taksit"),
        ]
        decision, state = evaluate_product_alerts(prod, offers, {}, "2026-12-25 21:00")
        self.assertTrue(decision.should_notify)
        self.assertEqual(len(decision.filtered_suspicious_offers), 1)
        self.assertIsNotNone(decision.best_matching_offer)
        self.assertEqual(decision.best_matching_offer.seller, "Hepsiburada/Burak Saat")

        # İkinci çalışmada aynı stok/fiyat için tekrar bildirim (spam) ATMAMALI
        decision2, _ = evaluate_product_alerts(prod, offers, state, "2026-12-25 21:30")
        self.assertFalse(decision2.should_notify)


if __name__ == "__main__":
    unittest.main()
