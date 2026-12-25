"""Çift modelli AI doğrulama katmanı birim testleri (ağ çağrısı sahte modelle taklit edilir)."""

import unittest
from unittest import mock

from tracker import ai_verifier
from tracker.models import Offer, ProductConfig


def _offer(title: str, price: float, url: str) -> Offer:
    return Offer("mbp", "Apple MacBook Pro M6 24GB RAM 1TB SSD", "Apple MacBook Pro M6 24GB 1TB",
                 "Test", "Test Satıcı", url, True, price_tl=price, title_on_site=title)


class AiVerifierTests(unittest.TestCase):
    def setUp(self) -> None:
        self.prod = ProductConfig(id="mbp", name="Apple MacBook Pro M6 24GB RAM 1TB SSD",
                                  brand="Apple", model_code="Apple MacBook Pro M6 24GB 1TB")

    def test_judge_rejects_wrong_offer_and_caches(self) -> None:
        good = _offer("MacBook Pro M6 24 GB 1 TB", 144399.0, "https://a.example/good")
        bad = _offer("MacBook Pro M6 24 GB 1 TB Kılıf", 900.0, "https://a.example/bad")
        fake_resp = {"verdicts": [
            {"index": 0, "approved": True, "confidence": 97, "reason": "Birebir eşleşme"},
            {"index": 1, "approved": False, "confidence": 99, "reason": "Aksesuar"},
        ]}
        cache: dict = {}
        with mock.patch.object(ai_verifier, "is_ai_available", return_value=True), \
             mock.patch.object(ai_verifier, "call_chat_model", return_value=(fake_resp, "Llama-3.3-70B-Instruct")) as m:
            approved, rejected, model = ai_verifier.verify_offers_with_secondary_model(
                self.prod, [good, bad], cache)
            self.assertEqual([o.url for o in approved], ["https://a.example/good"])
            self.assertEqual(len(rejected), 1)
            self.assertEqual(model, "Llama-3.3-70B-Instruct")
            self.assertEqual(approved[0].verified_by_model, "Llama-3.3-70B-Instruct")
            self.assertEqual(m.call_count, 1)

            # İkinci turda sonuçlar önbellekten gelmeli (yeni model çağrısı yok)
            good2 = _offer("MacBook Pro M6 24 GB 1 TB", 144399.0, "https://a.example/good")
            bad2 = _offer("MacBook Pro M6 24 GB 1 TB Kılıf", 900.0, "https://a.example/bad")
            approved2, rejected2, _ = ai_verifier.verify_offers_with_secondary_model(
                self.prod, [good2, bad2], cache)
            self.assertEqual(len(approved2), 1)
            self.assertEqual(len(rejected2), 1)
            self.assertEqual(m.call_count, 1)

    def test_api_failure_keeps_deterministic_results(self) -> None:
        good = _offer("MacBook Pro M6 24 GB 1 TB", 144399.0, "https://a.example/good")
        with mock.patch.object(ai_verifier, "is_ai_available", return_value=True), \
             mock.patch.object(ai_verifier, "call_chat_model", return_value=(None, "")):
            approved, rejected, _ = ai_verifier.verify_offers_with_secondary_model(self.prod, [good], {})
        self.assertEqual(len(approved), 1)
        self.assertEqual(rejected, [])


if __name__ == "__main__":
    unittest.main()

