"""No network access, model requests or real sample records."""
import csv
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from PIL import Image
from factcheck.temporary_host import ReleaseTarget
from scripts import blind_batch as b

OFFLINE_TARGET = ReleaseTarget("example-owner/test-images", "offline-token")


class BatchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.cases = [{"id": "P001", "image": "a.jpg"}, {"id": "P002", "image": "b.jpg"}]
        inputs = self.out / "pilot/inputs"
        inputs.mkdir(parents=True)
        for name in ("a.jpg", "b.jpg"):
            (inputs / name).write_bytes(name.encode())
        self.panel = {"images": {c["id"]: b.digest(inputs / c["image"]) for c in self.cases}}
        self.calls = []
        self.fail = False
        revision = patch.object(b.subprocess, "check_output", return_value="offline")
        revision.start()
        self.addCleanup(revision.stop)
        for name, value in (("OUT", self.out), ("version", lambda: {}),
                            ("release_target", lambda: OFFLINE_TARGET),
                            ("load_cases", lambda *_: (self.cases, self.panel)),
                            ("cleanup", lambda: None), ("balances", lambda _: {"serper": 10}),
                            ("run_worker", self.worker)):
            obj = patch.object(b, name, value)
            obj.start()
            self.addCleanup(obj.stop)

    def worker(self, folder, item, *_):
        self.calls.append(folder.name)
        folder.mkdir(parents=True)
        b.write(folder / "attempt.json", {"id": item["id"], "started": 1})
        b.write(folder / "exit.json", {"code": 0, "finished": 4})
        if self.fail and item["id"] == "P002":
            b.write(folder / "run_meta.json", {"status": "failed", "verdict": None})
            return
        for name in ("report.md", "events.jsonl", "stats.json"):
            (folder / name).touch()
        b.write(folder / "run_meta.json", {"status": "completed", "verdict": "SUPPORTED"})

    def test_jsonl_retains_unicode_line_separators_in_quotes(self):
        path = self.out / "events.jsonl"
        entries = [{"text": "news\u2028article\u2029title\x85next"}, {"event": "end"}]
        path.write_bytes(("\r\n".join(json.dumps(d, ensure_ascii=False) for d in entries)).encode())
        self.assertEqual(b.read_jsonl(path), entries)
        path.write_bytes(b'{"bad": "unterminated')
        with self.assertRaises(json.JSONDecodeError):
            b.read_jsonl(path)

    def test_resume(self):
        self.fail = True
        with self.assertRaisesRegex(RuntimeError, "Paused on failure"):
            b.run("pilot", "")
        manifest = b.read(self.out / "pilot/manifest.json")
        self.assertEqual(manifest["temporary_release"], "example-owner/test-images/lens-temporary")
        self.assertNotIn(OFFLINE_TARGET.token, json.dumps(manifest))
        csv_path = self.out/"pilot/predictions.csv"
        rows = list(csv.DictReader(csv_path.read_text().splitlines()))
        self.assertEqual((rows[-1]["status"], rows[-1]["verdict"]), ("failed", ""))
        self.fail = False
        b.run("pilot", "")
        b.run("pilot", "")
        self.assertEqual(self.calls, ["P001-001", "P002-001", "P002-002"])
        self.assertEqual(len(list(csv.DictReader(csv_path.read_text().splitlines()))), 2)
        csv_path.write_text("changed")
        with self.assertRaisesRegex(RuntimeError, "Frozen"):
            b.run("pilot", "")

    def test_unfinished(self):
        d = self.out/"pilot/runs/P001-001"
        d.mkdir(parents=True)
        b.write(d/"run_meta.json", {"status":"running"})
        b.run("pilot", "")
        self.assertEqual(self.calls, ["P001-002", "P002-001"])

    def test_pause(self):
        (self.out/"PAUSE").touch()
        with patch.object(b, "balances") as billing, patch.object(b, "cleanup") as cleanup, self.assertRaises(SystemExit):
            b.run("pilot", "")
        billing.assert_not_called()
        cleanup.assert_not_called()
        self.assertFalse(self.calls)


class CurrentSplitTests(unittest.TestCase):
    """Use tiny synthetic files and never invoke a model or remote service."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.inputs = self.root / "test/inputs"
        (self.inputs / "images").mkdir(parents=True)
        self.rows = []
        self.fixed = {}
        for number in range(51, 201):
            sid = f"N{number:03}"
            name = f"images/{sid}.png"
            with Image.new("RGB", (3, 3), (number, 22, 44)) as img:
                img.save(self.inputs / name)
            self.fixed["test/inputs/" + name] = b.digest(self.inputs / name)
            self.rows.append({"id": sid, "claim": f"Example {number}", "image": name})
        self.write_panel()

    def write_panel(self):
        source = self.inputs / "remaining.jsonl"
        b.write(source, "".join(json.dumps(v) + "\n" for v in self.rows))
        self.fixed["test/inputs/remaining.jsonl"] = b.digest(source)
        b.write(self.root / "manifest.json", {"version": "project-100-200-v2", "fixed_files": self.fixed})

    def test_current_panel_reads_only_pending_inputs_without_labels(self):
        (self.inputs / "cases.jsonl").write_text("must not read", encoding="utf8")
        cases, panel = b.load_cases(self.inputs, "formal")
        self.assertEqual(cases, self.rows)
        self.assertEqual(list(panel["images"]), [f"N{i:03}" for i in range(51, 201)])
        self.assertEqual(b.stage_directory("formal").parts[-2:], ("test-200", "remaining"))
        self.assertNotEqual(b.stage_directory("formal"), b.OUT / "formal")

    def test_formal_first_run_creates_its_own_directory(self):
        old = self.root / "out/defame-200"
        with (patch.object(b, "OUT", old), patch.object(b, "DATA", self.root / "test"),
              patch.object(b, "version", return_value={}),
              patch.object(b, "release_target", return_value=OFFLINE_TARGET),
              patch.object(b.subprocess, "check_output", return_value="offline"),
              patch.object(b, "cleanup"), patch.object(b, "balances", return_value={}),
              patch.object(b, "run_worker", side_effect=InterruptedError) as worker,
              self.assertRaises(InterruptedError)):
            b.run("formal", "offline")
        out = old.parent / "test-200/remaining"
        self.assertEqual(b.read(out / "current.json")["run_id"], "N051-001")
        self.assertEqual(worker.call_args.args[0], out / "runs/N051-001")
        self.assertFalse(old.exists())

    def test_wrong_id_and_extra_fields_rejected(self):
        original = self.rows[0]
        for fields in ({"id": "T051"}, {"id": "P051"}, {"id": "N001"}, {"id": "S051"}, {"label": "NEI"}):
            self.rows[0] = {**original, **fields}
            self.write_panel()
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                b.load_cases(self.inputs, "formal")

    def test_pending_manifest_and_image_integrity(self):
        with (self.inputs / "remaining.jsonl").open("a", encoding="utf8") as handle:
            handle.write("\n")
        with self.assertRaisesRegex(ValueError, "pending panel"):
            b.load_cases(self.inputs, "formal")
        self.write_panel()
        with Image.new("RGB", (3, 3), (0, 0, 0)) as img:
            img.save(self.inputs / self.rows[0]["image"])
        with self.assertRaisesRegex(ValueError, "Unexpected image"):
            b.load_cases(self.inputs, "formal")

    def test_v1_panel_cannot_be_used_for_v2(self):
        b.write(self.root / "manifest.json", {"version": "project-50-100-v1", "fixed_files": self.fixed})
        with self.assertRaisesRegex(ValueError, "pending panel"):
            b.load_cases(self.inputs, "formal")
        self.rows = self.rows[:50]
        self.write_panel()
        with self.assertRaisesRegex(ValueError, "sample count"):
            b.load_cases(self.inputs, "formal")

    def test_legacy_pause_also_blocks_new_panel(self):
        old = self.root / "out/defame-200"
        old.mkdir(parents=True)
        (old / "PAUSE").touch()
        with (patch.object(b, "OUT", old), patch.object(b, "balances") as billing,
              patch.object(b, "run_worker") as worker, self.assertRaisesRegex(SystemExit, "Paused")):
            b.run("formal", "offline")
        worker.assert_not_called()
        billing.assert_not_called()
        self.assertFalse((old.parent / "test-200").exists())

    def test_wrong_size_and_old_panel_rejected(self):
        self.rows.pop()
        self.write_panel()
        with self.assertRaisesRegex(ValueError, "sample count"):
            b.load_cases(self.inputs, "formal")
        with self.assertRaises(ValueError):
            b.load_cases(self.inputs, "old-formal")
