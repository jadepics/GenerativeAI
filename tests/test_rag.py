"""Ricerca locale e risposte con citazioni senza usare quota API."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aippunti.app.foundation import Policy, RunStore
from aippunti.app.rag import NO_ANSWER, QuestionError, ask_lesson


class LessonQuestionsTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        results = root / "results"
        app_dir = Path(__file__).resolve().parents[1] / "aippunti"
        self.policy = Policy(app_dir, (), (results,), frozenset())
        self.lesson = RunStore(results)
        self.lesson.event("request_validated", input_sources=[
            {"source_id": "source_001", "name": "cache.m4a"},
            {"source_id": "source_002", "name": "slide.pdf"},
        ])
        self.lesson.save_json("stt_001.json", {
            "source_id": "source_001",
            "provider_response": {"segments": [
                {"start": 38.18, "end": 43.64, "text": "La strategia LRU rimuove il dato usato meno di recente."},
                {"start": 43.64, "end": 46.78, "text": "Viene eliminato B perché A è stato consultato dopo."},
            ]},
        }, "raw_transcription", metadata={"source_id": "source_001"})
        self.lesson.save_json("document_001.json", {
            "source_id": "source_002",
            "pages": [
                {"page": 1, "text": "Una cache memorizza temporaneamente dati di uso frequente."},
                {"page": 7, "text": "La ricerca binaria richiede una lista ordinata."},
            ],
        }, "document_extraction", metadata={"source_id": "source_002"})
        self.lesson.finish("completed")

    def test_search_only_returns_the_matching_page_or_interval(self):
        with patch("aippunti.app.rag.GroqGateway") as gateway:
            page = ask_lesson(self.policy, self.lesson.path, "Ricerca binaria", retrieve_only=True)
            audio = ask_lesson(self.policy, self.lesson.path, "LRU eliminato B", retrieve_only=True)
            absent = ask_lesson(self.policy, self.lesson.path, "Fotosintesi clorofilliana?")
        self.assertIn("slide.pdf, p. 7", page)
        self.assertNotIn("slide.pdf, p. 1", page)
        self.assertIn("cache.m4a, 00:38–00:47", audio)
        self.assertEqual(absent, NO_ANSWER)
        gateway.assert_not_called()

    def test_answer_uses_citations_from_retrieved_passages(self):
        mock_response = {"choices": [{"message": {"content": json.dumps({
            "answer": "Serve una lista ordinata.", "citations": ["P1"],
        })}}]}
        before = self.lesson.manifest_path.read_bytes()
        with patch.dict("os.environ", {"AIPPUNTI_NOTES_PROVIDER": "groq"}), patch(
                "aippunti.app.rag.GroqGateway") as gateway:
            chat = gateway.return_value.chat
            chat.return_value = mock_response
            result = ask_lesson(self.policy, self.lesson.manifest_path, "Ricerca binaria")
            chat.assert_called_once()
            payload = json.loads(chat.call_args.kwargs["messages"][-1]["content"])
        self.assertEqual(payload["passages"], [{"id": "P1", "text": "La ricerca binaria richiede una lista ordinata."}])
        self.assertIn("slide.pdf, p. 7", result)
        self.assertEqual(self.lesson.manifest_path.read_bytes(), before)

    def test_rejects_an_invented_citation(self):
        with patch.dict("os.environ", {"AIPPUNTI_NOTES_PROVIDER": "groq"}), patch(
                "aippunti.app.rag.GroqGateway") as gateway:
            gateway.return_value.chat.return_value = {"choices": [{"message": {
                "content": '{"answer":"Una lista ordinata","citations":["P99"]}',
            }}]}
            with self.assertRaisesRegex(QuestionError, "citazioni mancanti o non verificabili"):
                ask_lesson(self.policy, self.lesson.path, "Ricerca binaria")

    def test_rejects_runs_outside_authorized_results(self):
        with self.assertRaisesRegex(QuestionError, "directory di output autorizzata"):
            ask_lesson(self.policy, self.lesson.path.parent.parent / "run_other", "LRU")
