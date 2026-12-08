import copy
import importlib.util
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

SPEC = importlib.util.spec_from_file_location(
    "catalog", Path(__file__).resolve().parents[1] / "scripts/catalog.py")
catalog = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(catalog)

SECTIONS = [
    {"id": "training", "title": "Training", "description": "Learn by doing."},
    {"id": "other", "title": "More projects", "description": "Explore more."},
]
TEMPLATE = """<main id="main"><nav>
<!-- CATALOG:NAV:START -->
<!-- CATALOG:NAV:END -->
</nav>
<!-- CATALOG:TOPICS:START -->
<!-- CATALOG:TOPICS:END -->
</main>"""


def empty():
    return {"version": 1, "sections": copy.deepcopy(SECTIONS), "repositories": []}


def curation():
    return {"sections": copy.deepcopy(SECTIONS), "repositories": {}}


def source(name="demo"):
    return {"id": 1, "name": name, "description": "A practical guide.",
            "topics": [], "fork": True, "archived": True,
            "readme": "A practical guide. Learn by doing.", "fingerprint": "a" * 64}


def proposal(name="demo"):
    return {"name": name, "description": "A practical guide.", "section": "training",
            "evidence": "A practical guide."}


class DiscoveryTests(unittest.TestCase):
    def test_only_readme_404_is_optional(self):
        for status in (404, 403, 429, 503):
            with self.subTest(status=status), patch.object(
                    catalog, "urlopen", side_effect=HTTPError(
                        "https://api.github.com/example", status, "failure", {}, None)):
                if status == 404:
                    self.assertIsNone(catalog.api("/example", optional=True, raw=True))
                else:
                    with self.assertRaises(RuntimeError):
                        catalog.api("/example", optional=True, raw=True)

    def test_paginates_and_keeps_forks_and_archives_but_not_private_or_other_owners(self):
        requests = []
        rows = [
            {"id": i, "name": f"repo-{i:03}", "owner": {"login": "BeardOfEdu"},
             "private": False, "description": None, "topics": [],
             "fork": True, "archived": True}
            for i in range(102)
        ]
        rows[0]["private"] = True
        rows[1]["owner"]["login"] = "elsewhere"

        def fetch(path, **kwargs):
            requests.append(path)
            if path == "/users/beardofedu":
                return {"public_repos": 100}
            if "/readme" in path:
                return None
            return rows[:100] if path.endswith("&page=1") else rows[100:]

        repos = catalog.discover(fetch)
        self.assertEqual(len(repos), 100)
        self.assertTrue(all(r["fork"] and r["archived"] for r in repos))
        self.assertTrue(any("page=2" in p for p in requests))
        self.assertTrue(all(r["readme"] == "" for r in repos))

    def test_partial_readme_failure_aborts_discovery(self):
        def fetch(path, **kwargs):
            if path == "/users/beardofedu":
                return {"public_repos": 1}
            if "/readme" in path:
                raise RuntimeError("HTTP 503")
            return [{"id": 1, "name": "demo", "owner": {"login": "beardofedu"},
                     "private": False}]

        with self.assertRaisesRegex(RuntimeError, "503"):
            catalog.discover(fetch)

    def test_count_mismatch_aborts_instead_of_dropping_missing_repos(self):
        def fetch(path, **kwargs):
            return {"public_repos": 2} if path == "/users/beardofedu" else []

        with self.assertRaisesRegex(ValueError, "incomplete"):
            catalog.discover(fetch)


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.curated = curation()
        self.snapshot = catalog.prepare([source()], empty(), self.curated)
        self.result = {"sections": [], "repositories": [proposal()]}

    def test_reuses_pending_enrichment_without_ai_or_output_churn(self):
        pending = catalog.apply_enrichment(self.snapshot, self.result)
        repeated = catalog.prepare([source()], empty(), self.curated, pending)
        self.assertEqual(repeated["batch"], [])
        self.assertEqual(repeated["repositories"], pending["repositories"])
        rendered = catalog.render(pending, self.curated, TEMPLATE)
        self.assertEqual(catalog.render(pending, self.curated, rendered), rendered)

    def test_changed_evidence_invalidates_description_but_preserves_section(self):
        pending = catalog.apply_enrichment(self.snapshot, self.result)
        changed = {**source(), "description": "A different purpose.", "fingerprint": "b" * 64}
        snapshot = catalog.prepare([changed], pending, self.curated)
        self.assertEqual(snapshot["repositories"][0]["description"], "A different purpose.")
        self.assertEqual(snapshot["batch"][0]["previous_section"], "training")
        self.assertFalse(snapshot["repositories"][0]["enriched"])

    def test_cached_enrichment_must_still_match_source_evidence(self):
        pending = catalog.apply_enrichment(self.snapshot, self.result)
        pending["repositories"][0]["evidence"] = "Not in the source"
        with self.assertRaisesRegex(ValueError, "Cached enrichment"):
            catalog.prepare([source()], empty(), self.curated, pending)

    def test_curation_wins_without_excluding_repositories(self):
        self.curated["repositories"]["demo"] = {
            "title": "My title", "description": "My reviewed description.", "section": "training"}
        snapshot = catalog.prepare([source()], empty(), self.curated)
        self.assertEqual(snapshot["batch"], [])
        rendered = catalog.render(
            {k: snapshot[k] for k in ("version", "sections", "repositories")},
            self.curated, TEMPLATE)
        self.assertIn("My reviewed description.", rendered)
        self.assertIn("My title", rendered)
        self.assertIn("Repository / Fork / Archived", rendered)
        self.assertNotIn('href="#other"', rendered)

    def test_title_only_override_still_gets_ai_description(self):
        self.curated["repositories"]["demo"] = {"title": "My title"}
        self.assertEqual(len(catalog.prepare(
            [source()], empty(), self.curated)["batch"]), 1)

    def test_batch_is_bounded_but_all_repos_are_in_catalog(self):
        snapshot = catalog.prepare(
            [source(f"demo-{i}") for i in range(25)], empty(), self.curated)
        self.assertEqual(len(snapshot["batch"]), 20)
        self.assertEqual(len(snapshot["repositories"]), 25)
        self.assertEqual(snapshot["pending_count"], 25)

    def test_complete_discovery_removes_deleted_repos_but_empty_discovery_fails_closed(self):
        previous = catalog.apply_enrichment(self.snapshot, self.result)
        with self.assertRaisesRegex(ValueError, "erase"):
            catalog.prepare([], previous, self.curated)
        next_snapshot = catalog.prepare([source("replacement")], previous, self.curated)
        self.assertEqual([r["name"] for r in next_snapshot["repositories"]], ["replacement"])

    def test_rejects_missing_duplicate_unknown_and_ungrounded_ai_records(self):
        invalid_results = [
            {"sections": [], "repositories": []},
            {"sections": [], "repositories": [proposal(), proposal()]},
            {"sections": [], "repositories": [proposal("unknown")]},
            {"sections": [], "repositories": [{**proposal(), "section": "unknown"}]},
            {"sections": [], "repositories": [{**proposal(), "evidence": "Invented facts"}]},
            {"sections": [], "repositories": [{**proposal(), "command": "execute me"}]},
        ]
        for result in invalid_results:
            with self.subTest(result=result), self.assertRaises(ValueError):
                catalog.apply_enrichment(self.snapshot, result)

    def test_insufficient_evidence_uses_explicit_factual_fallback(self):
        snapshot = catalog.prepare(
            [{**source(), "description": "", "readme": ""}], empty(), self.curated)
        self.result["repositories"][0].update(description="", evidence="")
        generated = catalog.apply_enrichment(snapshot, self.result)
        self.assertEqual(generated["repositories"][0]["description"], catalog.FALLBACK)
        self.assertTrue(generated["repositories"][0]["enriched"])

    def test_new_section_updates_nav_and_escapes_all_untrusted_text(self):
        section = {"id": "creative", "title": "<script>Bad</script>",
                   "description": 'Projects <img src=x onerror="bad">'}
        self.result["sections"] = [section]
        self.result["repositories"][0].update(
            section="creative", description="<script>Bad</script>")
        generated = catalog.apply_enrichment(self.snapshot, self.result)
        rendered = catalog.render(generated, self.curated, TEMPLATE)
        self.assertIn('href="#creative"', rendered)
        self.assertIn('aria-labelledby="creative-title"', rendered)
        self.assertNotIn("<script>", rendered)
        self.assertNotIn("<img", rendered)
        self.assertIn("&lt;script&gt;", rendered)

    def test_rejects_unused_or_conflicting_section_ids(self):
        for sid in ("main", "page", "training", "training-title", 'x" onclick="bad', "unused"):
            self.result["sections"] = [{"id": sid, "title": "New", "description": "New."}]
            with self.subTest(sid=sid), self.assertRaises(ValueError):
                catalog.apply_enrichment(self.snapshot, self.result)

    def test_new_manual_section_can_be_rendered_before_next_collection(self):
        generated = catalog.apply_enrichment(self.snapshot, self.result)
        self.curated["sections"].append(
            {"id": "manual", "title": "Manual", "description": "Reviewed."})
        self.curated["repositories"]["demo"] = {"section": "manual"}
        self.assertIn('href="#manual"', catalog.render(generated, self.curated, TEMPLATE))

    def test_ai_failure_does_not_modify_valid_tracked_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "catalog").mkdir()
            catalog.write_json(root / "catalog/catalog.json", empty())
            catalog.write_json(root / "snapshot.json", self.snapshot)
            (root / "index.html").write_text(TEMPLATE)
            original = (root / "catalog/catalog.json").read_bytes()
            with patch.object(catalog, "ROOT", root):
                with self.assertRaisesRegex(ValueError, "Missing AI"):
                    catalog.publish(root / "snapshot.json", None)
            self.assertEqual((root / "index.html").read_text(), TEMPLATE)
            self.assertEqual((root / "catalog/catalog.json").read_bytes(), original)

    def test_rendered_catalog_has_unique_ids_resolvable_navigation_and_all_repositories(self):
        class Elements(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []
                self.anchors = []
                self.project_links = []
                self.in_heading = False

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if "id" in attrs:
                    self.ids.append(attrs["id"])
                if tag == "h3":
                    self.in_heading = True
                if tag == "a":
                    href = attrs.get("href", "")
                    if href.startswith("#"):
                        self.anchors.append(href[1:])
                    if self.in_heading:
                        self.project_links.append(href)
                if "aria-labelledby" in attrs:
                    self.anchors.extend(attrs["aria-labelledby"].split())

            def handle_endtag(self, tag):
                if tag == "h3":
                    self.in_heading = False

        data = catalog.read_json(catalog.ROOT / "catalog/catalog.json")
        rendered = catalog.render(
            data, catalog.read_json(catalog.ROOT / "catalog/curation.json"),
            (catalog.ROOT / "index.html").read_text())
        elements = Elements()
        elements.feed(rendered)
        self.assertEqual(len(elements.ids), len(set(elements.ids)))
        self.assertTrue(set(elements.anchors) <= set(elements.ids))
        self.assertCountEqual(
            elements.project_links,
            [f"https://github.com/beardofedu/{r['name']}" for r in data["repositories"]])


if __name__ == "__main__":
    unittest.main()
