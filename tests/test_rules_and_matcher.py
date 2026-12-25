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
