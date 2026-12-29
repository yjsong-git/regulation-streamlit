
from datetime import date
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from regulation_agent.app import approve, register, search
from regulation_agent.register_catalog import read_catalog


class RegulationSearchTests(unittest.TestCase):
    def test_bundled_cash_limit_and_other_questions(self):
        catalog = Path(__file__).resolve().parents[1] / "regulations" / "catalog.json"
        with TemporaryDirectory() as temp, patch.dict(os.environ, {
            "REGULATION_DB": str(Path(temp) / "test.sqlite"),
        }):
            for manifest in read_catalog(catalog):
                register(manifest)
                doc = manifest["document"]
                if doc["effective_date"]:
                    approve(doc["doc_id"], doc["version_id"], date.fromisoformat(doc["effective_date"]))

            today = date(2026, 12, 24)
            for question in ("사무소 현금 보유 가능 금액", "현금 보관 한도", "사무소에 현금을 얼마까지 둘 수 있나요?"):
                with self.subTest(question=question):
                    sources = search(question, today)
                    self.assertEqual(len(sources), 1)
                    source = sources[0]
                    self.assertEqual((source["doc_id"], source["article_no"], source["paragraph"]),
                                     ("overseas-accounting", "제7조", "③"))
                    self.assertIn("5,000불", source["excerpt"])
                    self.assertIn("본부 해외사무소운영담당부서의 승인", source["excerpt"])
                    self.assertFalse(source["excerpt_truncated"])

            self.assertFalse(search("현금 보관 한도", date(2024, 12, 31)))
            self.assertFalse(search("현금 보관 한도", date(2025, 1, 6), doc_id="overseas-accounting"))
            self.assertEqual(search("현금 보관 한도", date(2025, 1, 6))[0]["doc_id"],
                             "overseas-manual")
            self.assertTrue(search("공용차량 운행일지 작성 방식", today))
            self.assertEqual(search("제9조의 2", today)[0]["article_no"], "제9조의2")

            for question in ("현지직원 직급 또는 직함", "현지 직원의 직함이 궁금해요"):
                with self.subTest(question=question):
                    self.assertEqual([s["article_no"] for s in search(question, today)],
                                     ["제4조", "제5조", "제33조"])
            self.assertEqual([s["article_no"] for s in search("현지직원 영문 직함", today)], ["제5조"])
            self.assertEqual(search("현지직원 해고 제19조", today, "overseas-local-staff")[0]["article_no"],
                             "제19조")
