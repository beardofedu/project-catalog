import copy
import importlib.util
import io
import json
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

    def test_activity_signals_do_not_change_fingerprints(self):
        def fetch_with(pushed):
            def fetch(path, **kwargs):
                if path == "/users/beardofedu":
                    return {"public_repos": 1}
                if "/readme" in path:
                    return None
                return [{"id": 1, "name": "demo", "owner": {"login": "beardofedu"},
                         "private": False, "fork": False, "archived": False,
                         "pushed_at": pushed, "created_at": "2018-01-01T00:00:00Z",
                         "stargazers_count": 3, "size": 12, "language": "Python"}]
            return catalog.discover(fetch)[0]

        old, new = fetch_with("2019-04-02T10:00:00Z"), fetch_with("2026-11-30T10:00:00Z")
        self.assertEqual(old["fingerprint"], new["fingerprint"])
        self.assertEqual(old["activity"], {
            "created": "2018-01-01", "last_push": "2019-04-02", "stars": 3, "forks": 0,
            "size_kb": 12, "language": "Python"})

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


class EnrichmentInputTests(unittest.TestCase):
    def test_collect_splits_full_batch_without_losing_evidence_or_snapshot(self):
        repos = [{**source(f"demo-{i:02}"), "readme": "A" * catalog.MAX_README}
                 for i in range(25)]
        snapshot = catalog.prepare(repos, empty(), curation())
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "collected"
            github_output = Path(directory) / "github-output"
            with patch.object(catalog, "read_json", side_effect=[empty(), curation()]), \
                    patch.object(catalog, "api", return_value=[]), \
                    patch.object(catalog, "discover", return_value=repos), \
                    patch.dict("os.environ", {"GITHUB_OUTPUT": str(github_output)}):
                catalog.collect(output)
            self.assertEqual(catalog.read_json(output / "snapshot.json"), snapshot)
            self.assertEqual(github_output.read_text(), "needs_ai=true\n")
            inputs = output / "evidence"
            manifest = catalog.read_json(inputs / "input.json")
            self.assertRegex(manifest["collected_on"], r"^\d{4}-\d{2}-\d{2}$")
            self.assertEqual(manifest["sections"], snapshot["sections"])
            self.assertEqual(len(manifest["repository_files"]), 20)
            recovered = []
            for i, item in enumerate(manifest["repository_files"], 1):
                self.assertEqual(item["file"], f"repo-{i:02}.json")
                repo = catalog.read_json(inputs / item["file"])
                self.assertEqual(repo["name"], item["name"])
                recovered.append(repo)
            self.assertEqual(recovered, snapshot["batch"])
            self.assertEqual({p.name for p in inputs.iterdir()},
                             {"input.json"} | {r["file"] for r in manifest["repository_files"]})
            self.assertGreater(sum(p.stat().st_size for p in inputs.iterdir()), 58_200)
            self.assertTrue(all(p.stat().st_size <= catalog.MAX_INPUT_BYTES
                                for p in inputs.iterdir()))
            result = {"sections": [], "repositories": [proposal(r["name"]) for r in recovered]}
            enriched = catalog.apply_enrichment(snapshot, result)
            self.assertEqual(sum(r["enriched"] for r in enriched["repositories"]), 20)
            for invalid in (result["repositories"][:-1],
                            result["repositories"][:-1] + [proposal("unknown")],
                            result["repositories"][:-1] + [result["repositories"][0]]):
                with self.subTest(invalid=invalid[-1]), self.assertRaises(ValueError):
                    catalog.apply_enrichment(snapshot, {"sections": [], "repositories": invalid})

    def test_empty_batch_writes_only_manifest(self):
        snapshot = catalog.prepare([], empty(), curation())
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            catalog.write_enrichment_inputs(output, snapshot)
            self.assertEqual(list(output.iterdir()), [output / "input.json"])
            self.assertEqual(catalog.read_json(output / "input.json")["repository_files"], [])

    def test_size_preflight_checks_serialized_bytes_before_writing_any_input(self):
        snapshot = catalog.prepare([source("first"), source("second")], empty(), curation())
        for field, value in (("readme", "\U0001f600" * 8000),
                             ("readme", "\\" * 8000),
                             ("sections", [{"description": "\U0001f600" * 8000}])):
            oversized = copy.deepcopy(snapshot)
            if field == "sections":
                oversized[field] = value
            else:
                oversized["batch"][-1][field] = value
            with self.subTest(field=field, value=value[:1]), \
                    tempfile.TemporaryDirectory() as directory:
                output = Path(directory) / "evidence"
                with self.assertRaisesRegex(ValueError, "exceeds 16000 bytes"):
                    catalog.write_enrichment_inputs(output, oversized)
                self.assertFalse(output.exists())

    def test_size_limit_accepts_exact_boundary_and_rejects_one_byte_over(self):
        snapshot = catalog.prepare([source()], empty(), curation())
        repo = snapshot["batch"][0]
        repo["readme"] = ""
        overhead = len((json.dumps(
            repo, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8"))
        repo["readme"] = "x" * (catalog.MAX_INPUT_BYTES - overhead)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "evidence"
            catalog.write_enrichment_inputs(output, snapshot)
            self.assertEqual((output / "repo-01.json").stat().st_size, catalog.MAX_INPUT_BYTES)
            repo["readme"] += "x"
            with self.assertRaisesRegex(ValueError, "exceeds 16000 bytes"):
                catalog.write_enrichment_inputs(Path(directory) / "oversized", snapshot)

    def test_existing_directory_and_excess_batch_fail_closed(self):
        snapshot = catalog.prepare([source()], empty(), curation())
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileExistsError):
                catalog.write_enrichment_inputs(Path(directory), snapshot)
            snapshot["batch"] *= 21
            with self.assertRaisesRegex(ValueError, "batch limit"):
                catalog.write_enrichment_inputs(Path(directory) / "evidence", snapshot)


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
        for label in ("Repository", "Fork", "Archived"):
            self.assertIn(f'class="IssueLabel color-fg-muted border">{label}</span>', rendered)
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

    def test_rejects_missing_duplicate_unknown_and_malformed_ai_records(self):
        invalid_results = [
            {"sections": [], "repositories": []},
            {"sections": [], "repositories": [proposal(), proposal()]},
            {"sections": [], "repositories": [proposal("unknown")]},
            {"sections": [], "repositories": [{**proposal(), "name": []}]},
            {"sections": [], "repositories": [{**proposal(), "command": "execute me"}]},
            {"sections": [], "repositories": [{**proposal(), "description": "Bad\x00text"}]},
            {"sections": [], "repositories": [{**proposal(), "evidence": "Bad\x1btext"}]},
        ]
        for result in invalid_results:
            with self.subTest(result=result), self.assertRaises(ValueError):
                catalog.apply_enrichment(self.snapshot, result)

    def test_case_whitespace_and_punctuation_tolerant_evidence_survives_cache_reuse(self):
        examples = [
            ("Ansible Commvault module can be used in playbooks to automate "
             "commvault operations\r\n",
             "Ansible commvault module can be used in playbooks to automate "
             "commvault operations"),
            ("A practical\r\n guide.\tLearn by doing.", "a practical guide.\r\nLearn by doing."),
            ('A \u201cpractical\u201d guide \u2014 it\u2019s useful\u2026',
             'A "practical" guide - it\'s useful...'),
        ]
        for readme, quote in examples:
            with self.subTest(readme=readme):
                repo = {**source("ansible"), "description": "", "readme": readme}
                snapshot = catalog.prepare([repo], empty(), self.curated)
                result = {"sections": [], "repositories": [
                    {**proposal("ansible"), "evidence": quote}]}
                generated = catalog.apply_enrichment(snapshot, result)
                self.assertTrue(generated["repositories"][0]["enriched"])
                self.assertEqual(catalog.prepare(
                    [repo], empty(), self.curated, generated)["batch"], [])

    def test_invalid_item_falls_back_without_losing_valid_batch_members(self):
        invalid = [
            {"section": "unknown"}, {"section": []},
            {"description": "x" * 401}, {"description": None},
            {"evidence": "Invented facts"}, {"evidence": "x" * 501},
            {"evidence": None}, {"evidence": " \n\t"},
            {"description": "", "evidence": "A practical guide."},
        ]
        for fields in invalid:
            for metadata in ("Metadata fallback.", ""):
                with self.subTest(fields=fields, metadata=metadata):
                    repos = [source("valid"), {**source("invalid"), "description": metadata}]
                    snapshot = catalog.prepare(repos, empty(), self.curated)
                    result = {"sections": [], "repositories": [
                        proposal("valid"), {**proposal("invalid"), **fields}]}
                    with patch("sys.stderr", new_callable=io.StringIO) as warnings:
                        generated = catalog.apply_enrichment(snapshot, result)
                    valid, fallback = generated["repositories"]
                    self.assertTrue(valid["enriched"])
                    self.assertEqual(fallback["description"], metadata or catalog.FALLBACK)
                    self.assertEqual(fallback["section"], "other")
                    self.assertEqual(fallback["evidence"], "")
                    self.assertFalse(fallback["enriched"])
                    self.assertIn("invalid:", warnings.getvalue())
                    self.assertEqual([r["name"] for r in catalog.prepare(
                        repos, empty(), self.curated, generated)["batch"]], ["invalid"])
                    catalog.render(generated, self.curated, TEMPLATE)

    def test_ai_exclusion_hides_repo_until_curated_or_pushed_again(self):
        repos = [source("keep"), {**source("oneoff"), "activity": {"last_push": "2019-04-02"}}]
        snapshot = catalog.prepare(repos, empty(), self.curated)
        result = {"sections": [], "repositories": [
            {**proposal("keep"), "include": True, "exclusion_reason": ""},
            {**proposal("oneoff"), "include": False,
             "exclusion_reason": "Single 2019 commit; a one-off experiment."}]}
        generated = catalog.apply_enrichment(snapshot, result)
        hidden = generated["repositories"][1]
        self.assertEqual((hidden["listed"], hidden["reviewed_push"]), (False, "2019-04-02"))
        rendered = catalog.render(generated, self.curated, TEMPLATE)
        self.assertIn("beardofedu/keep", rendered)
        self.assertNotIn("beardofedu/oneoff", rendered)
        self.assertEqual(catalog.prepare(repos, empty(), self.curated, generated)["batch"], [])

        self.curated["repositories"]["oneoff"] = {"listed": True}
        self.assertIn("beardofedu/oneoff", catalog.render(generated, self.curated, TEMPLATE))
        self.curated["repositories"]["oneoff"] = {
            "description": "A curated project.", "section": "training"}
        self.assertIn("beardofedu/oneoff", catalog.render(generated, self.curated, TEMPLATE))
        self.curated["repositories"]["oneoff"]["listed"] = False
        self.assertNotIn("beardofedu/oneoff", catalog.render(generated, self.curated, TEMPLATE))
        del self.curated["repositories"]["oneoff"]

        repos[1] = {**repos[1], "activity": {"last_push": "2026-11-30"}}
        revived = catalog.prepare(repos, empty(), self.curated, generated)
        self.assertEqual([r["name"] for r in revived["batch"]], ["oneoff"])
        self.assertTrue(revived["repositories"][1]["listed"])

    def test_curation_can_hide_a_repository(self):
        self.curated["repositories"]["demo"] = {"listed": False}
        generated = catalog.apply_enrichment(self.snapshot, self.result)
        self.assertNotIn("beardofedu/demo", catalog.render(generated, self.curated, TEMPLATE))
        self.curated["repositories"]["demo"] = {"listed": "no"}
        with self.assertRaisesRegex(ValueError, "listed"):
            catalog.prepare([source()], empty(), self.curated)

    def test_invalid_listing_decision_falls_back_to_listed(self):
        for fields in ({"include": False, "exclusion_reason": " "},
                       {"include": "no", "exclusion_reason": "Stale."},
                       {"include": False, "exclusion_reason": "x" * 301}):
            with self.subTest(fields=fields), patch("sys.stderr", new_callable=io.StringIO):
                self.result["repositories"] = [{**proposal(), **fields}]
                record = catalog.apply_enrichment(self.snapshot, self.result)["repositories"][0]
                self.assertTrue(record["listed"])
                self.assertFalse(record["enriched"])

    def test_enrichment_without_listing_decision_is_reviewed_again(self):
        generated = catalog.apply_enrichment(self.snapshot, self.result)
        for key in ("listed", "listing_reason", "reviewed_push"):
            del generated["repositories"][0][key]
        catalog.validate_catalog(generated)
        snapshot = catalog.prepare([source()], empty(), self.curated, generated)
        self.assertEqual([r["name"] for r in snapshot["batch"]], ["demo"])
        self.assertTrue(snapshot["repositories"][0]["enriched"])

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

    def test_rejects_conflicting_or_unsafe_section_ids(self):
        for sid in ("main", "training", "training-title", 'x" onclick="bad'):
            self.result["sections"] = [{"id": sid, "title": "New", "description": "New."}]
            with self.subTest(sid=sid), self.assertRaises(ValueError):
                catalog.apply_enrichment(self.snapshot, self.result)

    def test_discards_unused_proposed_section_after_fallback(self):
        self.result["sections"] = [
            {"id": "new", "title": "New", "description": "New."}]
        self.result["repositories"][0].update(section="new", evidence="Invented facts")
        with patch("sys.stderr", new_callable=io.StringIO) as warnings:
            generated = catalog.apply_enrichment(self.snapshot, self.result)
        self.assertEqual(generated["sections"], self.snapshot["sections"])
        self.assertIn("ignoring unused AI section new", warnings.getvalue())

    def test_evidence_must_match_one_source_without_removing_word_boundaries(self):
        for quote in ("guide. A practical", "Apractical guide."):
            self.result["repositories"][0]["evidence"] = quote
            with self.subTest(quote=quote), patch("sys.stderr", new_callable=io.StringIO):
                generated = catalog.apply_enrichment(self.snapshot, self.result)
            self.assertFalse(generated["repositories"][0]["enriched"])

    def test_publish_persists_metadata_fallback_and_preserves_previous_section(self):
        previous = catalog.apply_enrichment(self.snapshot, self.result)
        changed = {**source(), "description": "Updated metadata.", "fingerprint": "b" * 64}
        snapshot = catalog.prepare([changed], previous, self.curated)
        self.result["repositories"][0].update(section="other", evidence="Invented facts")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            catalog.write_json(root / "snapshot.json", snapshot)
            catalog.write_json(root / "result.json", self.result)
            (root / "index.html").write_text(TEMPLATE)
            with patch.object(catalog, "ROOT", root), patch(
                    "sys.stderr", new_callable=io.StringIO):
                catalog.publish(root / "snapshot.json", root / "result.json")
            saved = catalog.read_json(root / "catalog/catalog.json")
            record = saved["repositories"][0]
            self.assertEqual(record["description"], "Updated metadata.")
            self.assertEqual(record["section"], "training")
            self.assertFalse(record["enriched"])
            self.assertIn("Updated metadata.", (root / "index.html").read_text())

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

    def test_rendered_catalog_has_unique_ids_resolvable_navigation_and_listed_repositories(self):
        class Elements(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []
                self.anchors = []
                self.project_links = []
                self.in_heading = False
                self.headings = []
                self.focus_targets = []
                self.topic_links = []
                self.stack = []
                self.theme = {}

            def handle_starttag(self, tag, attrs):
                attrs = dict(attrs)
                if tag == "html":
                    self.theme = attrs
                if tag in ("h1", "h2", "h3"):
                    self.headings.append(int(tag[1]))
                if "id" in attrs and attrs.get("tabindex") == "-1":
                    self.focus_targets.append(attrs["id"])
                if "id" in attrs:
                    self.ids.append(attrs["id"])
                if tag == "h3":
                    self.in_heading = True
                if tag == "a":
                    href = attrs.get("href", "")
                    if href.startswith("#"):
                        self.anchors.append(href[1:])
                        if href != "#main":
                            self.topic_links.append((href[1:], self.stack[-2:]))
                    if self.in_heading:
                        self.project_links.append(href)
                if "aria-labelledby" in attrs:
                    self.anchors.extend(attrs["aria-labelledby"].split())
                if tag not in ("meta", "link", "br", "img", "hr", "input"):
                    self.stack.append(tag)

            def handle_endtag(self, tag):
                if tag == "h3":
                    self.in_heading = False
                self.stack.pop()

        data = catalog.read_json(catalog.ROOT / "catalog/catalog.json")
        curated = catalog.read_json(catalog.ROOT / "catalog/curation.json")
        rendered = catalog.render(
            data, curated,
            (catalog.ROOT / "index.html").read_text())
        elements = Elements()
        elements.feed(rendered)
        self.assertEqual(catalog.render(
            data, curated, rendered), rendered)
        self.assertEqual(len(elements.ids), len(set(elements.ids)))
        self.assertTrue(set(elements.anchors) <= set(elements.ids))
        self.assertEqual(elements.headings.count(1), 1)
        self.assertEqual(elements.headings[0], 1)
        for previous, current in zip(elements.headings, elements.headings[1:]):
            self.assertLessEqual(current, previous + 1)
        self.assertIn("main", elements.focus_targets)
        self.assertTrue(elements.topic_links)
        for target, parents in elements.topic_links:
            self.assertIn(target, elements.focus_targets)
            self.assertEqual(parents, ["ul", "li"])
        self.assertEqual(elements.theme["data-color-mode"], "auto")
        self.assertEqual(elements.theme["data-light-theme"], "light")
        self.assertEqual(elements.theme["data-dark-theme"], "dark")
        expected_links = []
        for repo in data["repositories"]:
            override = curated["repositories"].get(repo["name"], {})
            fully_curated = {"description", "section"} <= override.keys()
            if override.get("listed", fully_curated or repo.get("listed", True)):
                expected_links.append(f"https://github.com/beardofedu/{repo['name']}")
        self.assertCountEqual(elements.project_links, expected_links)


if __name__ == "__main__":
    unittest.main()
