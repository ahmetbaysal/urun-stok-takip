"""Telegram çift yönlü komut işleyicisi (/ekle, /sil, /kural, /liste) birim testleri."""

import unittest

from tracker.commands import apply_command_effect, apply_single_command


class TelegramCommandsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config_data = {
            "products": [
                {
                    "id": "casio-mtp-e735ar-1av",
                    "brand": "Casio",
                    "model_code": "MTP-E735AR-1AV",
                    "name": "Casio MTP-E735AR-1AV",
                    "enabled": True,
                    "aliases": ["MTP-E735AR-1AVDF"],
                    "direct_urls": {},
                    "rules": {"notify_on_stock": True, "max_price_tl": None, "min_installments": None},
                }
            ]
        }
        self.state_products = {"casio-mtp-e735ar-1av": {"in_stock": False}}

    def test_add_stock_only_and_with_rules(self) -> None:
        # 1. Sadece model kodu ile Casio ekleme (otomatik Casio markası + DF alias)
        reply, changed = apply_single_command("/ekle MTP-1302D-2A2V", self.config_data, self.state_products)
        self.assertTrue(changed)
        self.assertIn("Takip listesine eklendi", reply or "")
        added = self.config_data["products"][-1]
        self.assertEqual(added["brand"], "Casio")
        self.assertEqual(added["model_code"], "MTP-1302D-2A2V")
        self.assertIn("MTP-1302D-2A2VDF", added["aliases"])
        self.assertIsNone(added["rules"]["max_price_tl"])

        # 2. Fiyat + taksit + doğrudan link ile ürün ekleme
        reply2, changed2 = apply_single_command(
            "/ekle Casio A168WA-1YES | fiyat:2200 | taksit:3 https://www.akakce.com/kol-saati/en-ucuz-casio-a168wa,123.html",
            self.config_data,
            self.state_products,
        )
        self.assertTrue(changed2)
        self.assertIn("Hedef ≤ 2.200,00 TL", reply2 or "")
        self.assertIn("En Az 3 Taksit", reply2 or "")
        added2 = self.config_data["products"][-1]
        self.assertEqual(added2["rules"]["max_price_tl"], 2200.0)
        self.assertEqual(added2["rules"]["min_installments"], 3)
        self.assertIn("akakce", added2["direct_urls"])

    def test_update_rule_and_reset(self) -> None:
        reply, changed = apply_single_command(
            "/kural MTP-E735AR-1AV | fiyat:5500 | taksit:6",
            self.config_data,
            self.state_products,
        )
        self.assertTrue(changed)
        self.assertIn("Kural güncellendi", reply or "")
        p = self.config_data["products"][0]
        self.assertEqual(p["rules"]["max_price_tl"], 5500.0)
        self.assertEqual(p["rules"]["min_installments"], 6)

        # Sıfırlama
        _, changed_reset = apply_single_command("/kural MTP-E735AR-1AV | sifirla", self.config_data, self.state_products)
        self.assertTrue(changed_reset)
        self.assertIsNone(p["rules"]["max_price_tl"])
        self.assertIsNone(p["rules"]["min_installments"])

    def test_list_and_remove_by_model_or_number(self) -> None:
        apply_single_command("/ekle Casio F-91W", self.config_data, self.state_products)
        list_reply, list_changed = apply_single_command("/liste", self.config_data, self.state_products)
        self.assertFalse(list_changed)
        self.assertIn("MTP-E735AR-1AV", list_reply or "")
        self.assertIn("F-91W", list_reply or "")

        # Sıra numarası ile silme (/sil 2 -> F-91W)
        del_reply, del_changed = apply_single_command("/sil 2", self.config_data, self.state_products)
        self.assertTrue(del_changed)
        self.assertIn("Takipten çıkarıldı", del_reply or "")
        self.assertEqual(len(self.config_data["products"]), 1)

        # Model kodu ile silme
        del_reply2, del_changed2 = apply_single_command("/sil mtp-e735ar-1av", self.config_data, self.state_products)
        self.assertTrue(del_changed2)
        self.assertIn("Takipten çıkarıldı", del_reply2 or "")
        self.assertEqual(len(self.config_data["products"]), 0)
        self.assertNotIn("casio-mtp-e735ar-1av", self.state_products)

    def test_instant_scan_triggers_and_natural_commands(self) -> None:
        eff_scan = apply_command_effect("/tara", self.config_data, self.state_products)
        self.assertTrue(eff_scan.trigger_full_scan)
        self.assertIn("Anlık tarama başlatıldı", eff_scan.reply_html or "")

        # '/' koymadan doğal yazılan 'liste' ve 'ekle ...' komutlarını da anlamalı
        eff_list = apply_command_effect("liste", self.config_data, self.state_products)
        self.assertIn("Aktif Takip Listesi", eff_list.reply_html or "")

        eff_add = apply_command_effect("ekle Casio AE-1200WHD", self.config_data, self.state_products)
        self.assertTrue(eff_add.config_changed)
        self.assertEqual(eff_add.added_or_updated_product_id, "casio-ae-1200whd")

    def test_macbook_natural_30day_lowest_command_never_picks_24gb_as_sku(self) -> None:
        eff = apply_command_effect(
            "/ekle Apple MacBook Pro m6 24gb Ram 1TB Ssd son 30 gün en düşük fiyat",
            self.config_data,
            self.state_products,
        )
        self.assertTrue(eff.config_changed)
        added = self.config_data["products"][-1]
        self.assertEqual(added["brand"], "Apple")
        # ASLA '24gb' olmamalı!
        self.assertEqual(added["model_code"], "Apple MacBook Pro M6 24GB 1TB")
        self.assertEqual(added["name"], "Apple MacBook Pro M6 24GB RAM 1TB SSD")
        self.assertEqual(added["rules"]["lowest_ndays"], 30)


    def test_natural_language_price_typo_and_installments(self) -> None:
        eff = apply_command_effect(
            "/ekle apple macboo air m5 24gb fiyat 90 bin altına gelirse :",
            self.config_data,
            self.state_products,
        )
        added = self.config_data["products"][-1]
        self.assertEqual(added["rules"]["max_price_tl"], 90000.0)
        self.assertIn("macbook", added["model_code"].lower())
        self.assertNotIn("gelirse", added["model_code"].lower())
        self.assertIn("macboo → MacBook", eff.reply_html or "")

        apply_command_effect(
            "/ekle iphone 16 pro 256gb 55.000 tl altına düşerse 6 taksit",
            self.config_data,
            self.state_products,
        )
        p2 = self.config_data["products"][-1]
        self.assertEqual(p2["rules"]["max_price_tl"], 55000.0)
        self.assertEqual(p2["rules"]["min_installments"], 6)

        # Donanım rakamları (24gb, 256gb) asla fiyat sanılmamalı
        apply_command_effect("/ekle Apple MacBook Pro M6 24GB 1TB", self.config_data, self.state_products)
        self.assertIsNone(self.config_data["products"][-1]["rules"]["max_price_tl"])

        # /kural da doğal dili anlamalı
        apply_command_effect("/kural 1 fiyat 80 bin altına gelirse", self.config_data, self.state_products)
        self.assertEqual(self.config_data["products"][0]["rules"]["max_price_tl"], 80000.0)


if __name__ == "__main__":
    unittest.main()
