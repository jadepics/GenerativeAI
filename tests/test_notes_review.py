"""Revisione e correzione locali con risposte Cloudflare simulate."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx

from aippunti.app.engine import Engine, NotesReviewError, ToolError
from aippunti.app.foundation import InputFile, Request, RunStore
from aippunti.app.notes_review import _correct_once


class FinalReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.run = RunStore(root)
        audio = InputFile("source_001", root / "lezione.wav", 10, "sha-audio", "audio")
        pdf = InputFile("source_002", root / "slide.pdf", 10, "sha-pdf", "document")
        request = Request("Integra audio e slide.", (audio, pdf), root)
        app_dir = Path(__file__).resolve().parents[1] / "aippunti"
        environment = {"AIPPUNTI_ORCHESTRATOR_PROVIDER": "groq", "AIPPUNTI_NOTES_PROVIDER": "groq",
                       "AIPPUNTI_REVIEW_PROVIDER": "cloudflare", "CLOUDFLARE_ACCOUNT_ID": "a" * 32,
                       "CLOUDFLARE_API_TOKEN": "test-token"}
        with patch.dict("os.environ", environment):
            self.engine = Engine(request, app_dir, self.run)
        spoken = "I tre confronti sono 21, 33 e 27."
        self.engine._save_transcription(audio, "whisper-large-v3-turbo", {
            "text": spoken, "segments": [{"start": 10, "end": 17, "text": spoken}],
        })
        slide = "La ricerca binaria è O(log n)."
        self.run.save_json("document_001.json", {"source_id": pdf.source_id,
                                                "pages": [{"page": 2, "text": slide}]},
                           "document_extraction", metadata={"source_id": pdf.source_id})
        self.engine.processed[pdf.source_id] = {"artifact": "document_001.json"}
        self.draft = f"# Appunti\n\n{spoken}\n\nLa ricerca binaria è O(n)."
        self.draft_path = self.run.save_text("notes_draft_001.md", self.draft, "notes_draft")
        self.engine.notes = self.draft
        self.engine.draft_name = self.draft_path.name
        self.engine.draft_sources = self.engine._current_source_artifacts()

    def test_one_review_corrects_the_draft_and_keeps_audio_and_page_references(self):
        reply = {
            "findings": [
                {"excerpt": "I tre confronti sono 21, 33 e 27.", "status": "supported", "reason": "Spiegazione orale",
                 "references": ["P1"], "replacement": None},
                {"excerpt": "La ricerca binaria è O(n).", "status": "contradicted", "reason": "Complessità indicata nella slide",
                 "references": ["P2"], "replacement": "La ricerca binaria è O(log n)."},
            ],
        }
        response = httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})
        with patch("aippunti.app.cloudflare_gateway.httpx.post", return_value=response) as post:
            self.engine._render_pdf()
            with self.assertRaises(ToolError):
                self.engine._render_pdf()
        post.assert_called_once()
        request = post.call_args.kwargs["json"]
        self.assertEqual(request["model"], "@cf/openai/gpt-oss-120b")
        self.assertEqual(self.draft_path.read_text(encoding="utf-8"), self.draft)
        self.assertIn("O(log n)", (self.run.path / "notes.md").read_text(encoding="utf-8"))
        self.assertTrue((self.run.path / "appunti.pdf").stat().st_size)
        report = json.loads((self.run.path / "artifacts/notes_review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "corrected")
        self.assertEqual(report["references"]["P1"]["citation"], "lezione.wav, 00:10–00:17")
        self.assertEqual(report["references"]["P2"]["page"], 2)
        self.assertEqual(report["findings"][1]["correction"], "applied")
        manifest = json.loads(self.run.manifest_path.read_text(encoding="utf-8"))
        notes = next(entry for entry in manifest["artifacts"] if entry["type"] == "structured_notes")
        self.assertEqual(notes["review_report"], "artifacts/notes_review.json")
        self.assertEqual(notes["draft"], "artifacts/notes_corrected.md")

    def test_unverifiable_citations_fail_before_the_pdf_and_save_a_report(self):
        reply = {"findings": [{"excerpt": "La ricerca binaria è O(n).", "status": "contradicted",
                               "reason": "Confronto errato", "references": ["P99"], "replacement": ""}]}
        response = httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(reply)}}]})
        with patch("aippunti.app.cloudflare_gateway.httpx.post", return_value=response) as post:
            with self.assertRaisesRegex(NotesReviewError, "riferimenti non verificabili"):
                self.engine._render_pdf()
            with self.assertRaisesRegex(NotesReviewError, "già stata tentata"):
                self.engine._render_pdf()
        post.assert_called_once()
        self.assertFalse((self.run.path / "appunti.pdf").exists())
        report = json.loads((self.run.path / "artifacts/notes_review.json").read_text(encoding="utf-8"))
        self.assertEqual(report["status"], "failed")

    def test_limited_coverage_does_not_remove_an_unverified_claim(self):
        draft = "Dettaglio presente in una pagina non recuperata."
        findings = [{"status": "unsupported", "excerpt": draft, "replacement": ""}]
        result = _correct_once(draft, findings, "selected_passages")
        self.assertEqual(result, (draft, "reviewed"))
        self.assertEqual(findings[0]["status"], "uncertain")
