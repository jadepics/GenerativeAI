import json
import tempfile
import unittest
from pathlib import Path

from worldbench.scenario_input import (
    ScenarioFormatError,
    SourceAvailabilityError,
    load_scenario,
)


class ScenarioInputTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.scenario_file = self.folder / "scenario.json"
        for name in ("slide.pdf", "extra.PDF", "lezione.txt", "audio.wav"):
            (self.folder / name).touch()

    def write(self, **overrides):
        data = {"instruction": "Genera appunti.", "sources": [{"file": "slide.pdf"}]}
        data.update(overrides)
        self.scenario_file.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return self.scenario_file

    def test_one_pdf_infers_document(self):
        scenario = load_scenario(self.write())
        self.assertEqual(len(scenario.sources), 1)
        self.assertEqual(scenario.sources[0].role, "document")

    def test_two_pdfs_preserve_order_and_accept_explicit_document(self):
        scenario = load_scenario(self.write(sources=[
            {"file": "extra.PDF", "role": "document"},
            {"file": "slide.pdf"},
        ]))
        self.assertEqual([source.file for source in scenario.sources], ["extra.PDF", "slide.pdf"])
        self.assertEqual([source.role for source in scenario.sources], ["document", "document"])

    def test_audio_script_and_pdf(self):
        scenario = load_scenario(self.write(sources=[
            {"file": "lezione.txt", "role": "audio_script"},
            {"file": "slide.pdf"},
        ]))
        self.assertEqual([source.role for source in scenario.sources], ["audio_script", "document"])

    def test_generated_ids_are_directory_safe_and_distinct(self):
        path = self.write()
        first = load_scenario(path).scenario_id
        second = load_scenario(path).scenario_id
        self.assertRegex(first, r"^scenario_[a-f0-9]{32}$")
        self.assertNotEqual(first, second)

    def test_preserves_manual_id(self):
        self.assertEqual(load_scenario(self.write(scenario_id="Bubble-sort_001")).scenario_id, "Bubble-sort_001")

    def test_rejects_unsafe_ids(self):
        for value in ("", ".", "..", "../slide", r"folder\scenario", "C:drive", "AUX", "com1", "x" * 82):
            with self.subTest(value=value), self.assertRaisesRegex(ScenarioFormatError, "scenario_id"):
                load_scenario(self.write(scenario_id=value))

    def test_relative_path_uses_json_directory_and_preserves_reference(self):
        self.assertNotEqual(Path.cwd(), self.folder)
        source = load_scenario(self.write(sources=[{"file": "./slide.pdf"}])).sources[0]
        self.assertEqual(source.file, "./slide.pdf")
        self.assertEqual(source.resolved_path, (self.folder / "slide.pdf").resolve())

    def test_absolute_path(self):
        absolute = str((self.folder / "slide.pdf").resolve())
        source = load_scenario(self.write(sources=[{"file": absolute}])).sources[0]
        self.assertEqual(source.file, absolute)
        self.assertEqual(source.resolved_path, Path(absolute))

    def test_instruction_is_preserved_exactly(self):
        instruction = "  Integra audio e slide.\r\n\tPerché?  "
        self.assertEqual(load_scenario(self.write(instruction=instruction)).instruction, instruction)

    def test_txt_requires_explicit_role(self):
        with self.assertRaisesRegex(ScenarioFormatError, r"sources\[0\]\.role.*audio_script"):
            load_scenario(self.write(sources=[{"file": "lezione.txt"}]))

    def test_incompatible_roles(self):
        for file, role in (("lezione.txt", "document"), ("slide.pdf", "audio_script")):
            with self.subTest(file=file), self.assertRaisesRegex(ScenarioFormatError, r"\.role.*incompatibile"):
                load_scenario(self.write(sources=[{"file": file, "role": role}]))

    def test_unknown_role(self):
        with self.assertRaisesRegex(ScenarioFormatError, r"sources\[0\]\.role"):
            load_scenario(self.write(sources=[{"file": "slide.pdf", "role": "slides"}]))

    def test_invalid_json_reports_location(self):
        self.scenario_file.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(ScenarioFormatError, r"JSON non valido.*riga 1.*colonna 2"):
            load_scenario(self.scenario_file)

    def test_required_fields(self):
        cases = (({}, "instruction"), ({"instruction": "Appunti"}, "sources"),
                 ({"instruction": "Appunti", "sources": [{}]}, "file"))
        for data, field in cases:
            with self.subTest(field=field), self.assertRaisesRegex(ScenarioFormatError, field):
                self.scenario_file.write_text(json.dumps(data), encoding="utf-8")
                load_scenario(self.scenario_file)

    def test_wrong_types(self):
        self.scenario_file.write_text("[]", encoding="utf-8")
        with self.assertRaisesRegex(ScenarioFormatError, "scenario"):
            load_scenario(self.scenario_file)
        cases = (
            ({"scenario_id": None}, "scenario_id"),
            ({"instruction": 1}, "instruction"),
            ({"sources": {}}, "sources"),
            ({"sources": ["slide.pdf"]}, r"sources\[0\]"),
            ({"sources": [{"file": 1}]}, r"\.file"),
            ({"sources": [{"file": "slide.pdf", "role": None}]}, r"\.role"),
        )
        for overrides, field in cases:
            with self.subTest(overrides=overrides), self.assertRaisesRegex(ScenarioFormatError, field):
                load_scenario(self.write(**overrides))

    def test_rejects_blank_values(self):
        with self.assertRaisesRegex(ScenarioFormatError, "instruction"):
            load_scenario(self.write(instruction=" \t\n"))
        with self.assertRaisesRegex(ScenarioFormatError, r"\.file"):
            load_scenario(self.write(sources=[{"file": " \t"}]))

    def test_rejects_unknown_fields_at_both_levels(self):
        with self.assertRaisesRegex(ScenarioFormatError, "instrucion"):
            load_scenario(self.write(instrucion="refuso"))
        with self.assertRaisesRegex(ScenarioFormatError, r"sources\[0\].*rol"):
            load_scenario(self.write(sources=[{"file": "slide.pdf", "rol": "document"}]))

    def test_missing_source_reports_index(self):
        with self.assertRaisesRegex(SourceAvailabilityError, r"sources\[1\]\.file.*inesistente"):
            load_scenario(self.write(sources=[{"file": "slide.pdf"}, {"file": "missing.pdf"}]))

    def test_source_is_a_directory(self):
        (self.folder / "directory").mkdir()
        with self.assertRaisesRegex(SourceAvailabilityError, r"sources\[0\]\.file.*directory"):
            load_scenario(self.write(sources=[{"file": "directory"}]))

    def test_unsupported_extension(self):
        with self.assertRaisesRegex(ScenarioFormatError, r"sources\[0\]\.file.*\.wav"):
            load_scenario(self.write(sources=[{"file": "audio.wav"}]))

    def test_sources_can_be_empty(self):
        self.assertEqual(load_scenario(self.write(sources=[])).sources, ())
