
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


    def test_groq_only_summarizes_local_search_results(self):
        import json
        import httpx
        from fastapi import HTTPException
        from regulation_agent.app import GROQ_URL, Question, ask

        catalog = Path(__file__).resolve().parents[1] / "regulations" / "catalog.json"
        with TemporaryDirectory() as temp, patch.dict(os.environ, {
            "REGULATION_DB": str(Path(temp) / "test.sqlite"),
            "GROQ_API_KEY": "fake", "GROQ_MODEL": "fake",
        }):
            for manifest in read_catalog(catalog):
                register(manifest)
                doc = manifest["document"]
                if doc["effective_date"]:
                    approve(doc["doc_id"], doc["version_id"], date.fromisoformat(doc["effective_date"]))

            def reply(body):
                return httpx.Response(200, request=httpx.Request("POST", GROQ_URL), json={
                    "model": "test-model", "choices": [{"message": {"content": json.dumps(body)}}],
                })

            question = Question(question="차 쓴 내역 어떻게 남겨?", as_of=date(2026, 12, 24),
                                mode="groq", doc_id="overseas-vehicles")
            answer = reply({"answer": "운행일지를 작성합니다.", "source_ids": [1]})
            with patch("regulation_agent.app.httpx.post", return_value=answer) as post:
                result = ask(question)
                self.assertEqual(result["sources"][0]["article_no"], "제16조")
                self.assertEqual(post.call_count, 1)
                payload = json.loads(post.call_args.kwargs["json"]["messages"][1]["content"])
                self.assertEqual(payload["question"], question.question)
                self.assertTrue(payload["sources"])
                self.assertNotIn("faq_questions", payload)

            unknown = question.model_copy(update={"question": "zzzznonexistent9999"})
            with patch("regulation_agent.app.httpx.post") as post:
                self.assertEqual(ask(unknown)["status"], "insufficient_evidence")
                post.assert_not_called()

            direct = question.model_copy(update={"question": "제16조"})
            with patch("regulation_agent.app.httpx.post", return_value=answer) as post:
                self.assertEqual(ask(direct)["status"], "answered")
                self.assertEqual(post.call_count, 1)

            limited = httpx.Response(429, headers={"Retry-After": "120"},
                                     request=httpx.Request("POST", GROQ_URL))
            with patch("regulation_agent.app.httpx.post", return_value=limited) as post:
                with self.assertRaises(HTTPException) as caught:
                    ask(question)
                self.assertEqual(caught.exception.status_code, 429)
                self.assertEqual(caught.exception.headers["Retry-After"], "120")
                self.assertEqual(post.call_count, 1)

    def test_housing_matches_country_and_grade_in_merged_rows(self):
        from regulation_agent.app import Question, ask

        catalog = Path(__file__).resolve().parents[1] / "regulations" / "catalog.json"
        manifest = next(m for m in read_catalog(catalog) if m["document"]["doc_id"] == "overseas-rules")
        with TemporaryDirectory() as temp, patch.dict(os.environ, {
            "REGULATION_DB": str(Path(temp) / "housing.sqlite")
        }), patch("regulation_agent.app.httpx.post") as post:
            register(manifest)
            doc = manifest["document"]
            approve(doc["doc_id"], doc["version_id"], date.fromisoformat(doc["effective_date"]))
            as_of = date(2026, 12, 29)
            for question, amount, exact_row in (
                ("나는 캄보디아 부소장(4급)인데, 주거비 지원액 상한이 얼마지",
                 "월 미화 3,350달러", "캄보디아 | 4급 | 3,350"),
                ("캄보디아 2급 주택임차료 한도", "월 미화 3,650달러", "캄보디아 | 1-2급 | 3,650"),
                ("모로코 4급 주거비 상한", "월 20,946 (현지 통화)", "모로코 | 4급 | 20,946"),
            ):
                with self.subTest(question=question):
                    result = ask(Question(question=question, as_of=as_of, mode="groq"))
                    self.assertIn(amount, result["answer"])
                    self.assertEqual(len(result["sources"]), 1)
                    self.assertIn(exact_row, result["sources"][0]["excerpt"])
            for question in ("캄보디아 주거비 상한", "캄보디아 9급 주거비 상한",
                             "캄보디아와 모로코 4급 주거비 상한"):
                result = ask(Question(question=question, as_of=as_of))
                self.assertEqual(result["status"], "insufficient_evidence")
                self.assertFalse(result["sources"])
            result = ask(Question(question="캄보디아 4급 주거비 상한", as_of=date(2026, 6, 1)))
            self.assertEqual(result["status"], "insufficient_evidence")
            post.assert_not_called()

    def test_all_faq_questions_retrieve_separate_answer(self):
        from regulation_agent.app import Question, ask
        from regulation_ingest.ingest import split_qa

        self.assertEqual(split_qa("질문: 사용 기한은 언제인가요?\n답변: 월말까지입니다."),
                         {"question": "사용 기한은 언제인가요?", "answer": "월말까지입니다.", "references": ""})
        self.assertIsNone(split_qa("Q. 아직 답변이 없는 질문입니다."))
        catalog = Path(__file__).resolve().parents[1] / "regulations" / "catalog.json"
        with TemporaryDirectory() as temp, patch.dict(os.environ, {
            "REGULATION_DB": str(Path(temp) / "faq.sqlite")
        }):
            entries = []
            for manifest in read_catalog(catalog):
                register(manifest)
                doc = manifest["document"]
                if doc["effective_date"]:
                    approve(doc["doc_id"], doc["version_id"], date.fromisoformat(doc["effective_date"]))
                if doc["doc_id"] == "overseas-dispatch-faq":
                    entries = [chunk for chunk in manifest["chunks"] if chunk["metadata"].get("qa")]
            self.assertEqual(len(entries), 77)
            for chunk in entries:
                qa = chunk["metadata"]["qa"]
                with self.subTest(question=qa["question"]):
                    result = ask(Question(question=qa["question"], as_of=date(2026, 12, 29)))
                    source = result["sources"][0]
                    self.assertEqual(source["chunk_id"], chunk["chunk_id"])
                    self.assertEqual(source["reference_answer"], qa["answer"])
                    self.assertTrue(qa["answer"])
                    self.assertIn(qa["question"], source["excerpt"])

    def test_faq_answer_rejects_question_echo_from_groq(self):
        from regulation_agent.app import generate

        question = "가족수당은 언제 지급되나요?"
        faq_answer = "부임한 달의 다음 달부터 지급합니다."
        faq = {
            "title": "업무 FAQ", "article_no": None, "excerpt": f"Q. {question}\nA. {faq_answer}",
            "excerpt_truncated": False, "reference_question": question, "reference_answer": faq_answer,
        }
        with patch("regulation_agent.app.groq_json",
                   return_value=({"answer": f"Q. {question}", "source_ids": [1]}, "mock")) as model:
            result = generate(question, [faq], "test", "test")
            self.assertEqual(result["status"], "search_results")
            self.assertIsNone(result["answer"])
            self.assertEqual(result["sources"][0]["reference_answer"], faq_answer)
            self.assertEqual(model.call_args.args[0]["sources"][0]["excerpt"], faq_answer)
        summary = "부임 다음 달부터입니다."
        with patch("regulation_agent.app.groq_json",
                   return_value=({"answer": summary, "source_ids": [1]}, "mock")):
            result = generate(question, [faq], "test", "test")
            self.assertEqual(result["answer"], summary)

    def test_orthodontic_support_uses_medical_exclusion_not_generic_aid(self):
        from regulation_agent.app import Question, ask, orthodontic_support_question

        with TemporaryDirectory() as temp, patch.dict(os.environ, {
            "REGULATION_DB": str(Path(temp) / "orthodontic.sqlite")
        }), patch("regulation_agent.app.httpx.post") as model:
            catalog = Path(__file__).resolve().parents[1] / "regulations" / "catalog.json"
            for manifest in read_catalog(catalog):
                register(manifest)
                doc = manifest["document"]
                if doc["effective_date"]:
                    approve(doc["doc_id"], doc["version_id"], date.fromisoformat(doc["effective_date"]))
            for question in ("사무소 파견시 치아 교정에 대한 비용 지원도 받을 수 있어?",
                             "나 이빨 교정 중인데 이것도 지원 받을 수 있어?"):
                for mode in ("search", "groq"):
                    with self.subTest(question=question, mode=mode):
                        result = ask(Question(question=question, as_of=date(2026, 12, 29), mode=mode))
                        self.assertIn("본부 직접 의료비 지원 대상에서 제외", result["answer"])
                        self.assertIn("보험사 자체 보장 여부", result["answer"])
                        self.assertEqual(len(result["sources"]), 1)
                        source = result["sources"][0]
                        self.assertEqual(source["doc_id"], "overseas-dispatch-manual")
                        self.assertEqual(source["page_start"], 101)
                        self.assertIn("부정교합치 교정", source["excerpt"])
            prior = ask(Question(question="치아교정 비용 지원", as_of=date(2026, 5, 31)))
            self.assertEqual(prior["status"], "insufficient_evidence")
            self.assertFalse(orthodontic_support_question("치아 교정을 위한 치석 제거 비용 지원"))
            model.assert_not_called()
