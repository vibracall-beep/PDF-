"""Read-only inventory comparison with the exact previously installed source."""
import io
from pathlib import Path
import plistlib
import subprocess
import tarfile
import unittest
from unittest.mock import patch

import test_preservacao_08 as check
from test_preservacao_08 import setUpModule

REFERENCE = "b3658747cd2efe6dc4616df58666c196f55b6812"


class PreserveNine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        chunk = subprocess.check_output(["git", "-C", str(check.ROOT), "archive", "--format=tar",
                                         REFERENCE, "--", "engine/pdf_engine.py", "scripts", "tests",
                                         "diagnostics", "Sources/PDF/PDFApp.swift"], timeout=40)
        with tarfile.open(fileobj=io.BytesIO(chunk)) as data:
            cls.reference = {entry.name: data.extractfile(entry).read() for entry in data if entry.isfile()}

    def test_both_new_tools_and_all_earlier_tools_kept_in_order(self):
        name = "Sources/PDF/PDFApp.swift"
        previous = check.cards(self.reference[name].decode())
        self.assertEqual(len(dict(previous)), 73)
        current = check.cards((check.ROOT / name).read_text())
        self.assertEqual([pair for pair in current if pair[0] in dict(previous)], previous)

    def test_engine_contracts_of_all_72_operations(self):
        with patch.object(check, "baseline", return_value=self.reference):
            fields = check.declarations("pdf_engine.py", ("TOOLS", "PDF_OPERATIONS", "ALIASES", "MULTI_INPUT", "DIRECTORY_OUTPUT"))
        self.assertEqual(len(fields["TOOLS"]), 72)
        for op in fields["TOOLS"]:
            self.assertIn(op, check.engine.TOOLS)
            for category in ("PDF_OPERATIONS", "MULTI_INPUT", "DIRECTORY_OUTPUT"):
                self.assertEqual(op in fields[category], op in getattr(check.engine, category), (op, category))
        for name, dest in fields["ALIASES"].items():
            self.assertEqual(check.engine.ALIASES[name], dest)

    def test_inventory_remains_present(self):
        count = 0
        for name, raw in self.reference.items():
            path = Path(name)
            if path.suffix == ".py" and path.name.startswith(("test_", "integration_")):
                before = check.method_names(raw)
                count += sum(before.values())
                self.assertFalse(before - check.method_names((check.ROOT / path).read_bytes()), name)
        self.assertGreaterEqual(count, 980)
        print("Preserved prior Python methods:", count)

    def test_update_increases_version_but_preserves_identity_and_finder(self):
        name = "scripts/PDF-Info.plist"
        previous = plistlib.loads(self.reference[name])
        current = plistlib.loads((check.ROOT / name).read_bytes())
        for key in ("CFBundleName", "CFBundleExecutable", "CFBundleIdentifier", "NSServices", "CFBundleDocumentTypes"):
            self.assertEqual(current[key], previous[key])
        self.assertGreater(int(current["CFBundleVersion"]), int(previous["CFBundleVersion"]))
        self.assertEqual(current["CFBundleShortVersionString"], check.engine.capabilities()["version"])
