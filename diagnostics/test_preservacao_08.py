"""Public v0.7 baseline against the working tree, without executing old code.

Requires local Git history (as configured in pdf-diagnostics.yml). No network
requests, private documents, credentials or user preferences are involved.
Static route checks complement the real macOS UI and engine suites.
"""
import ast
from collections import Counter
from functools import lru_cache
import hashlib
import io
import json
from pathlib import Path
import plistlib
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest

import fitz

ROOT = Path(__file__).resolve().parents[1]
BASE = "18e8e5c7bc6238842a1e6278f6a1d3402f17a163"
SWIFT = "Sources/PDF/"
NEW_TOOLS = {"blank", "properties"}
NEW_OPERATIONS = {"blank", "properties-inspect", "properties-edit", "visual-copy"}
sys.path.insert(0, str(ROOT / "engine"))
try:
    import pdf_engine as engine
    import workflow_batch as workflows
finally:
    sys.path.pop(0)


def setUpModule():
    # The engine resolves optional operations lazily, using sibling modules.
    source = str(ROOT / "engine")
    sys.path.insert(0, source)
    unittest.addModuleCleanup(sys.path.remove, source)


@lru_cache(maxsize=1)
def baseline():
    """Read a pinned public tree into memory only. No checkout or extraction."""
    sources = [
        "engine/pdf_engine.py", "engine/workflow_batch.py", "scripts", "tests", "diagnostics",
        SWIFT + "PDFApp.swift", SWIFT + "ToolPresets.swift", SWIFT + "WorkflowView.swift",
    ]
    data = subprocess.check_output(
        ["git", "-C", str(ROOT), "archive", "--format=tar", BASE, "--", *sources], timeout=30)
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        return {item.name: archive.extractfile(item).read() for item in archive if item.isfile()}


def declarations(name, fields):
    """Read the previous literal inventories, including set.update literals."""
    result = {}
    for node in ast.parse(baseline()["engine/" + name]).body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            key = node.targets[0]
            if isinstance(key, ast.Name) and key.id in fields:
                result[key.id] = ast.literal_eval(node.value)
        elif isinstance(node, ast.Expr) and isinstance(node.value, ast.Call):
            func = node.value.func
            if (isinstance(func, ast.Attribute) and func.attr == "update"
                    and isinstance(func.value, ast.Name) and func.value.id in fields):
                result[func.value.id].update(ast.literal_eval(node.value.args[0]))
    if set(result) != set(fields):
        raise ValueError("The baseline inventory could not be parsed")
    return result


def cards(source):
    block = source.split("let tools: [Tool] = [", 1)[1].split("\n]", 1)[0]
    return re.findall(r'(?m)^\s*\.init\(\s*id:\s*"([\w-]+)".*?category:\s*"([^"]+)"', block)


def cases(source, start, end):
    """Read simple Swift string switches in Tool.operation and activate(_:) only."""
    block = source.split(start, 1)[1].split(end, 1)[0]
    result = {}
    for group, body in re.findall(r'(?ms)^\s*case\s+([^:]+):(.*?)(?=^\s*(?:case\s+|default:))', block):
        for key in re.findall(r'"([\w-]+)"', group):
            if key in result:
                raise ValueError("Duplicate switch case " + key)
            result[key] = body.strip()
    return result


def method_names(raw):
    functions = (ast.FunctionDef, ast.AsyncFunctionDef)
    tree = ast.parse(raw)
    return Counter((node.name, method.name) for node in tree.body if isinstance(node, ast.ClassDef)
                   for method in node.body if isinstance(method, functions) and method.name.startswith("test_"))


class PublicBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_app = baseline()[SWIFT + "PDFApp.swift"].decode()
        cls.app = (ROOT / SWIFT / "PDFApp.swift").read_text()
        cls.legacy = declarations("pdf_engine.py", ("TOOLS", "PDF_OPERATIONS", "ALIASES", "MULTI_INPUT", "DIRECTORY_OUTPUT"))

    def test_card_identity_category_order_and_permanent_reader(self):
        old, new = cards(self.old_app), cards(self.app)
        self.assertEqual(len(old), 71)
        self.assertEqual(len(dict(old)), 71)
        self.assertEqual(len(new), len(dict(new)), "Duplicate tool identifier")
        self.assertEqual([card for card in new if card[0] in dict(old)], old)
        self.assertTrue(NEW_TOOLS.isdisjoint(dict(old)))
        self.assertTrue(NEW_TOOLS.issubset(dict(new)))
        self.assertRegex(self.app, r'case\s+"Leitor":\s*ReaderWorkspaceView\(')
        appearance = (ROOT / SWIFT / "AppearancePreferences.swift").read_text()
        self.assertRegex(appearance, r'SidebarCustomization\(id:\s*"Leitor"')

    def test_activated_tools_have_a_destination_and_panel_tools_reach_the_engine(self):
        def routes(text):
            return cases(text, "func activate(_ tool:Tool)", "func executeCommand(")
        old, new = routes(self.old_app), routes(self.app)
        self.assertEqual(len(old), 33)
        self.assertTrue(set(old) <= set(new))
        views = set(re.findall(r'case\s+"([^"]+)":\s*\w+View\(', self.app))
        views.add("Início")
        for key, action in old.items():
            with self.subTest(tool=key):
                destination = re.search(r'model\.section\s*=\s*"([^"]+)"', action)
                self.assertIsNotNone(destination)
                self.assertIn(destination[1], views)
                self.assertIn(destination[0], new[key])
        for key in NEW_TOOLS:
            self.assertRegex(new[key], r"model\.documentPanel\s*=\s*\." + key + r"\b")
        self.assertIn("DocumentPropertiesView(panel:", self.app)
        aliases = cases(self.app, "var operation: String", "let tools: [Tool]")
        previous = cases(self.old_app, "var operation: String", "let tools: [Tool]")
        for key, action in previous.items():
            self.assertEqual(aliases[key], action)
        self.assertRegex(self.app, r"default:\s*selected\s*=\s*tool")
        tool_panel = (ROOT / SWIFT / "ToolViews.swift").read_text()
        self.assertIn('["forms","fill-forms"].contains(tool.id)', tool_panel)
        self.assertRegex(tool_panel, r'tool\.id\s*==\s*"fill-forms"\s*\{\s*formMode\s*=\s*"fill"')
        for key in set(dict(cards(self.app))) - set(new):
            with self.subTest(panel=key):
                operation = "form-fill" if key == "fill-forms" else key
                if key in aliases:
                    operation = re.fullmatch(r'return\s+"([\w-]+)"', aliases[key])[1]
                self.assertIn(operation, engine.TOOLS)

    def test_engine_names_aliases_and_input_output_contracts(self):
        previous = self.legacy["TOOLS"]
        self.assertEqual(len(previous), 68)
        self.assertTrue(NEW_OPERATIONS.isdisjoint(previous))
        self.assertTrue((set(previous) | NEW_OPERATIONS) <= set(engine.capabilities()["operations"]))
        self.assertEqual(len(self.legacy["ALIASES"]), 8)
        for alias, canonical in self.legacy["ALIASES"].items():
            self.assertEqual(engine.ALIASES[alias], canonical)
            self.assertIn(canonical, engine.TOOLS)
        for key in ("PDF_OPERATIONS", "MULTI_INPUT", "DIRECTORY_OUTPUT"):
            self.assertEqual(self.legacy[key], set(previous).intersection(getattr(engine, key)), key)

    def test_workflows_accept_original_modes_and_reject_unreviewed_new_operations(self):
        fields = ("TERMINAL_OUTPUTS", "SOURCE_CONVERTERS", "MULTI_SOURCE", "WORKFLOW_PDF_OPERATIONS")
        old = declarations("workflow_batch.py", fields)
        original = set(old["TERMINAL_OUTPUTS"]) | old["WORKFLOW_PDF_OPERATIONS"]
        for operation in original:
            with self.subTest(operation=operation):
                steps = [{"operation": operation}]
                workflows.validate_steps(steps, engine.TOOLS, engine.PDF_OPERATIONS)
                expected = old["TERMINAL_OUTPUTS"].get(operation, ("pdf", False))
                self.assertEqual(workflows.output_type(operation), expected)
                if operation not in old["SOURCE_CONVERTERS"] | old["MULTI_SOURCE"]:
                    workflows.validate_steps(steps, engine.TOOLS, engine.PDF_OPERATIONS, batch=True)
        for operation in NEW_OPERATIONS:
            for batch in (False, True):
                with self.assertRaises(ValueError, msg=operation):
                    workflows.validate_steps([{"operation": operation}], engine.TOOLS, engine.PDF_OPERATIONS, batch=batch)

    def test_legacy_workflow_stage_names_and_tool_presets_survive(self):
        def stages(text):
            block = text.split("enum WorkflowOperation:", 1)[1].split("var id:", 1)[0]
            values = []
            for line in re.findall(r'(?m)^\s*case\s+(.+)$', block):
                for value in line.split(","):
                    values.append(value.split("=")[-1].strip().strip('"'))
            return set(values)

        def presets(text):
            return set(re.findall(r'"([\w-]+)"', text.split("static let supportedTools:", 1)[1].split("]", 1)[0]))

        for filename, inventory, count in (("WorkflowView.swift", stages, 22), ("ToolPresets.swift", presets, 25)):
            before = inventory(baseline()[SWIFT + filename].decode())
            self.assertEqual(len(before), count, filename)
            self.assertTrue(before.issubset(inventory((ROOT / SWIFT / filename).read_text())), filename)

    def test_bundle_identity_documents_services_and_engine_version(self):
        path = "scripts/PDF-Info.plist"
        old = plistlib.loads(baseline()[path])
        current = plistlib.loads((ROOT / path).read_bytes())
        for key in ("CFBundleIdentifier", "CFBundleName", "CFBundleExecutable", "LSMinimumSystemVersion"):
            self.assertEqual(old[key], current[key], key)
        for key in ("NSServices", "CFBundleDocumentTypes"):
            for entry in old[key]:
                self.assertIn(entry, current[key])
        self.assertGreater(int(current["CFBundleVersion"]), int(old["CFBundleVersion"]))
        self.assertEqual(engine.capabilities()["version"], current["CFBundleShortVersionString"])

    def test_previous_unittest_methods_remain_discoverable_by_name(self):
        for name, contents in baseline().items():
            path = Path(name)
            if path.suffix != ".py" or not path.name.startswith(("test_", "integration_")):
                continue
            with self.subTest(module=name):
                old = method_names(contents)
                new = method_names((ROOT / name).read_bytes())
                self.assertFalse(old - new, f"Missing methods in {name}: {old - new}")


class CompatibilityRoundtripTests(unittest.TestCase):
    def test_legacy_aliases_work_on_a_new_document_with_forms_and_reordered_pages(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            blank = root / "novo.pdf"
            engine.run("blank", [], blank, {"count": 3, "paper": "a5", "landscape": True})
            original = blank.read_bytes()
            source, revised, form, filled = [root / name for name in ("texto.pdf", "revisado.pdf", "campos.pdf", "preenchido.pdf")]
            engine.run("text", [blank], source, {"text": "referencia", "pages": "2"})
            engine.run("edit_text", [source], revised, {"pages": "2", "search": "referencia", "replacement": "novo"})
            engine.run("form_create", [revised], form,
                       {"fields": [{"page": 2, "name": "item", "type": "text", "rect": [35, 130, 200, 160]}]})
            engine.run("form_fill", [form], filled, {"values": {"item": "12345"}})
            with fitz.open(filled) as doc:
                page = doc[1]
                self.assertIn("novo", page.get_text())
                self.assertEqual(next(page.widgets()).field_value, "12345")
            inspection = root / "dados.json"
            engine.run("properties-inspect", [filled], inspection)
            record = json.loads(inspection.read_bytes())
            self.assertEqual(record["forms"], 1)
            self.assertEqual(record["source_sha256"], hashlib.sha256(filled.read_bytes()).hexdigest())
            for alias in ("extract_pages", "extract", "delete_pages", "delete"):
                output = root / (alias + ".pdf")
                extract = alias.startswith("extract")
                engine.run(alias, [revised], output, {"pages": "2,1" if extract else "2"})
                with fitz.open(output) as result:
                    self.assertEqual(len(result), 2)
                    self.assertEqual(["novo" in page.get_text() for page in result], [extract, False])
            visual = root / "comparar.html"
            engine.run("compare_visual", [source, revised], visual)
            self.assertIn("data:image/", visual.read_text())
            self.assertEqual(blank.read_bytes(), original)
            self.assertFalse(list(root.glob(".pdf-output-*")))
