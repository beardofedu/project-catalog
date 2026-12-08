#!/usr/bin/env python3
"""Collect public repository evidence and render a reviewed, static catalog."""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sys
from urllib.error import HTTPError
from urllib.request import Request, urlopen

OWNER = "beardofedu"
REPOSITORY = f"{OWNER}/project-catalog"
BRANCH = "automation/catalog-updates"
VERSION = 1
MAX_REPOS = 1000
MAX_BATCH = 20
MAX_README = 8000
MAX_JSON = 20_000_000
MAX_INPUT_BYTES = 16_000
FALLBACK = "No repository description is available yet."
MAX_REASON = 300
ROOT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def text(value, limit, label, empty=False):
    require(isinstance(value, str), f"{label} must be text")
    require((empty or bool(value.strip())) and len(value) <= limit,
            f"{label} is empty or exceeds {limit} characters")
    require(not any(ord(c) < 32 and c not in "\n\t" for c in value),
            f"{label} contains control characters")
    return value


def evidence_matches(quote, source):
    def normalize(value):
        punctuation = str.maketrans({
            "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
            "\u2013": "-", "\u2014": "-", "\u2026": "...",
        })
        return " ".join(value.translate(punctuation).casefold().split())

    normalized = normalize(quote)
    return bool(normalized) and any(
        normalized in normalize(source[field]) for field in ("description", "readme"))


def activity(repo):
    """Bounded activity signals. Excluded from fingerprints to avoid push churn."""
    def day(value):
        require(value is None or (isinstance(value, str) and
                re.fullmatch(r"\d{4}-\d{2}-\d{2}(T.*)?", value)), "Invalid repository date")
        return value[:10] if value else ""

    def count(value):
        require(value is None or (isinstance(value, int) and not isinstance(value, bool)
                and value >= 0), "Invalid repository count")
        return value or 0

    return {
        "created": day(repo.get("created_at")), "last_push": day(repo.get("pushed_at")),
        "stars": count(repo.get("stargazers_count")), "forks": count(repo.get("forks_count")),
        "size_kb": count(repo.get("size")),
        "language": text(repo.get("language") or "", 100, "language", empty=True),
    }


def read_json(path):
    path = Path(path)
    require(path.is_file() and not path.is_symlink(), f"Not a regular JSON file: {path}")
    require(path.stat().st_size <= MAX_JSON, f"JSON file too large: {path}")
    return json.loads(path.read_text())


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=True) + "\n")


def api(path, optional=False, raw=False):
    headers = {"Accept": "application/vnd.github.raw+json" if raw else
               "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
    if os.environ.get("GH_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GH_TOKEN']}"
    request = Request(f"https://api.github.com{path}", headers=headers)
    try:
        with urlopen(request, timeout=30) as response:
            data = response.read(MAX_README if raw else MAX_JSON + 1)
            require(raw or len(data) <= MAX_JSON, "GitHub API response too large")
            return data.decode("utf-8", errors="replace") if raw else json.loads(data)
    except HTTPError as error:
        if optional and error.code == 404:
            return None
        # Do not log response bodies or credentials.
        raise RuntimeError(f"GitHub API failed with HTTP {error.code} for {path}") from None


def discover(fetch=api):
    repos = []
    seen = set()
    expected_count = fetch(f"/users/{OWNER}")["public_repos"]
    for page in range(1, MAX_REPOS // 100 + 2):
        batch = fetch(f"/users/{OWNER}/repos?type=owner&sort=full_name&direction=asc"
                      f"&per_page=100&page={page}")
        require(isinstance(batch, list), "Expected a repository list")
        for repo in batch:
            if repo["owner"]["login"].lower() != OWNER or repo["private"]:
                continue
            require(repo["id"] not in seen, "Repository listing changed during pagination; retry")
            seen.add(repo["id"])
            name = text(repo["name"], 100, "repository name")
            require(re.fullmatch(r"[A-Za-z0-9_.-]+", name), "Unsafe repository name")
            readme = fetch(f"/repos/{OWNER}/{name}/readme", optional=True, raw=True) or ""
            source = {
                "id": repo["id"], "name": name,
                "description": text(repo.get("description") or "", 1000, "metadata", empty=True),
                "topics": sorted(repo.get("topics") or []),
                "fork": bool(repo["fork"]), "archived": bool(repo["archived"]),
                "readme": readme[:MAX_README],
            }
            require(len(source["topics"]) <= 20 and all(
                isinstance(t, str) and len(t) <= 100 for t in source["topics"]),
                "Invalid repository topics")
            source["fingerprint"] = hashlib.sha256(
                json.dumps([VERSION, source], sort_keys=True).encode()).hexdigest()
            source["activity"] = activity(repo)
            repos.append(source)
            require(len(repos) <= MAX_REPOS, "Repository limit exceeded; increase MAX_REPOS")
        if len(batch) < 100:
            require(len(repos) == expected_count ==
                    fetch(f"/users/{OWNER}")["public_repos"],
                    "Public repository count changed or discovery is incomplete; retry")
            return sorted(repos, key=lambda r: r["name"].lower())
    raise ValueError("Pagination limit reached; refusing an incomplete catalog")


def validate_sections(sections):
    require(isinstance(sections, list) and 1 <= len(sections) <= 30, "Invalid section list")
    ids = set()
    titles = set()
    for section in sections:
        require(set(section) == {"id", "title", "description"}, "Invalid section fields")
        sid = text(section["id"], 40, "section id")
        require(re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", sid), "Invalid section id")
        require(sid not in ids, "Duplicate section id")
        ids.add(sid)
        title = text(section["title"], 70, "section title")
        normalized = " ".join(title.casefold().split())
        require(normalized not in titles, "Duplicate section title")
        titles.add(normalized)
        text(section["description"], 180, "section description")
    require(not (ids | {f"{sid}-title" for sid in ids}).intersection({"main", "page-title"}) and
            not ids.intersection({f"{sid}-title" for sid in ids}),
            "Section IDs conflict with page headings")
    return ids


def validate_catalog(catalog):
    require(isinstance(catalog, dict) and set(catalog) ==
            {"version", "sections", "repositories"}, "Invalid catalog envelope")
    require(catalog["version"] == VERSION, "Unsupported catalog version")
    ids = validate_sections(catalog["sections"])
    require(isinstance(catalog["repositories"], list), "Invalid catalog repositories")
    names = set()
    for repo in catalog["repositories"]:
        require(re.fullmatch(r"[A-Za-z0-9_.-]+", repo["name"]), "Invalid cached name")
        require(repo["name"] not in names, "Duplicate cached repository")
        names.add(repo["name"])
        require(repo["section"] in ids, "Unknown cached section")
        text(repo["description"], 1000, "cached description")
        require(re.fullmatch(r"[a-f0-9]{64}", repo["fingerprint"]), "Invalid cached fingerprint")
        require(isinstance(repo["enriched"], bool) and isinstance(repo["fork"], bool)
                and isinstance(repo["archived"], bool), "Invalid cached status")
        text(repo["evidence"], 500, "cached evidence", empty=True)
        require(isinstance(repo.get("listed", True), bool), "Invalid cached listing")
        text(repo.get("listing_reason", ""), MAX_REASON, "cached listing reason", empty=True)
        require(re.fullmatch(r"(\d{4}-\d{2}-\d{2})?", repo.get("reviewed_push", "")),
                "Invalid cached review date")
    return catalog


def is_curated(name, curation):
    return {"description", "section"} <= curation["repositories"].get(name, {}).keys()


def is_listed(record, curation):
    override = curation["repositories"].get(record["name"], {})
    # Maintainers decide explicitly; fully curated entries are listed by default.
    if "listed" in override:
        return override["listed"]
    return is_curated(record["name"], curation) or record.get("listed", True)


def prepare(repos, current, curation, cached=None):
    require(repos or not current["repositories"],
            "Empty discovery would erase a nonempty catalog; refusing")
    validate_catalog(current)
    validate_sections(curation["sections"])
    baseline = validate_catalog(cached) if cached else current
    # Maintainer-owned definitions and ordering win over generated definitions.
    sections = {s["id"]: s for s in curation["sections"]}
    for section in baseline["sections"]:
        sections.setdefault(section["id"], section)
    validate_sections(list(sections.values()))
    require("other" in sections, "Curation must define the other section")
    by_name = {r["name"]: r for r in baseline["repositories"]}
    overrides = curation["repositories"]
    require(isinstance(overrides, dict), "Invalid curation overrides")
    for override in overrides.values():
        require(set(override) <= {"title", "description", "section", "kind", "listed"},
                "Unknown curation field")
        for key, value in override.items():
            if key == "listed":
                require(isinstance(value, bool), "Curation listed must be true or false")
            else:
                text(value, 1000 if key == "description" else 150, f"curation {key}")
        if "section" in override:
            require(override["section"] in sections, "Unknown curated section")
    records, pending = [], []
    for repo in repos:
        previous = by_name.get(repo["name"])
        valid = previous and previous["fingerprint"] == repo["fingerprint"]
        if valid and previous["enriched"]:
            quote = previous["evidence"]
            require(evidence_matches(quote, repo) or
                    (not quote and previous["description"] == (repo["description"] or FALLBACK)),
                    "Cached enrichment has no matching source evidence")
        record = {
            "name": repo["name"], "fingerprint": repo["fingerprint"],
            "description": previous["description"] if valid else repo["description"] or FALLBACK,
            "section": previous["section"] if previous else "other",
            "evidence": previous.get("evidence", "") if valid else "",
            "enriched": bool(valid and previous.get("enriched")),
            "fork": repo["fork"], "archived": repo["archived"],
            "listed": previous.get("listed", True) if valid else True,
            "listing_reason": previous.get("listing_reason", "") if valid else "",
            "reviewed_push": previous.get("reviewed_push", "") if valid else "",
        }
        # Older enrichments predate listing decisions and need one.
        unreviewed = record["enriched"] and "listed" not in previous
        # A hidden repository that received new pushes is shown until re-reviewed.
        revived = (not record["listed"] and
                   repo.get("activity", {}).get("last_push", "") > record["reviewed_push"])
        if revived:
            record.update(listed=True, listing_reason="")
        # A previous description with stale evidence must not survive changed sources.
        if ((not record["enriched"] or unreviewed or revived)
                and not is_curated(repo["name"], curation)):
            pending.append({**repo, "previous_section": record["section"]})
        records.append(record)
    # Only send bounded evidence for a bounded batch. All repositories are rendered,
    # including those waiting for enrichment; the backlog drains on later runs.
    batch = pending[:MAX_BATCH]
    return {
        "version": VERSION, "sections": list(sections.values()), "repositories": records,
        "curation": curation, "batch": batch, "pending_count": len(pending),
    }


def apply_enrichment(snapshot, result):
    require(isinstance(result, dict) and set(result) == {"sections", "repositories"},
            "Invalid AI response envelope")
    proposals = result["sections"]
    require(isinstance(proposals, list) and len(proposals) <= 3,
            "At most three new sections per run")
    sections = snapshot["sections"] + proposals
    ids = validate_sections(sections)
    require(isinstance(result["repositories"], list), "Invalid AI repository list")
    expected = {r["name"]: r for r in snapshot["batch"]}
    require(len(result["repositories"]) == len(expected), "AI returned an incomplete batch")
    records = {r["name"]: dict(r) for r in snapshot["repositories"]}
    seen = set()
    for item in result["repositories"]:
        required = {"name", "description", "section", "evidence"}
        require(isinstance(item, dict) and required <= set(item) <=
                required | {"include", "exclusion_reason"}, "Invalid AI record fields")
        name = item["name"]
        require(isinstance(name, str) and name in expected and name not in seen,
                "Unknown or duplicate AI repository")
        seen.add(name)
        source = expected[name]
        quote = item["evidence"]
        if isinstance(quote, str):
            quote = quote.replace("\r\n", "\n")
        include = item.get("include", True)
        reason = item.get("exclusion_reason", "")
        for value in (item["description"], item["section"], quote, reason):
            require(not isinstance(value, str) or not any(
                ord(c) < 32 and c not in "\n\t" for c in value),
                "AI record contains control characters")
        try:
            require(isinstance(item["section"], str) and item["section"] in ids,
                    "Unknown AI section")
            description = text(item["description"], 400, "AI description", empty=True)
            quote = text(quote, 500, "AI evidence", empty=True)
            if description:
                require(evidence_matches(quote, source),
                        "AI evidence does not match a source excerpt")
            else:
                require(not quote, "Empty AI descriptions must have empty evidence")
            require(isinstance(include, bool), "AI include must be true or false")
            reason = text(reason, MAX_REASON, "AI exclusion reason", empty=True).strip()
            require(include or reason, "Excluded repositories need a reason")
        except ValueError as error:
            print(f"Warning: {name}: {error}; using public metadata fallback.",
                  file=sys.stderr)
            records[name].update(
                description=source["description"] or FALLBACK, evidence="", enriched=False,
                listed=True, listing_reason="", reviewed_push="")
            continue
        records[name].update(
            description=description or source["description"] or FALLBACK,
            section=item["section"], evidence=quote, enriched=True,
            listed=include, listing_reason="" if include else reason,
            reviewed_push=source.get("activity", {}).get("last_push", ""))
    for section in proposals:
        if not any(r["section"] == section["id"] for r in records.values()):
            sections.remove(section)
            print(f"Warning: ignoring unused AI section {section['id']}.", file=sys.stderr)
    return {"version": VERSION, "sections": sections, "repositories": list(records.values())}


def render(catalog, curation, template):
    validate_catalog(catalog)
    sections = {s["id"]: s for s in curation["sections"]}
    for section in catalog["sections"]:
        sections.setdefault(section["id"], section)
    validate_sections(list(sections.values()))
    escape = html.escape
    records = []
    for repo in catalog["repositories"]:
        if not is_listed(repo, curation):
            continue
        record = dict(repo)
        record.update(curation["repositories"].get(repo["name"], {}))
        record.setdefault("title", repo["name"])
        record.setdefault("kind", "Repository")
        require(record["section"] in sections, "Unknown rendered section")
        records.append(record)
    nav, topics = [], []
    for section in sections.values():
        members = sorted((r for r in records if r["section"] == section["id"]),
                         key=lambda r: (r["title"].lower(), r["name"].lower()))
        if not members:
            continue
        sid, title = section["id"], escape(section["title"])
        nav.append(f'            <li><a class="subnav-item" href="#{sid}">{title}</a></li>')
        cards = []
        for repo in members:
            labels = [repo["kind"]]
            if repo["fork"]:
                labels.append("Fork")
            if repo["archived"]:
                labels.append("Archived")
            badges = " ".join(
                f'<span class="IssueLabel color-fg-muted border">{escape(label)}</span>'
                for label in labels)
            cards.append(
                '          <article class="project-card border rounded-2 color-bg-default">\n'
                f'            <p class="card-labels">{badges}</p>\n'
                f'            <h3><a href="https://github.com/{OWNER}/{escape(repo["name"])}">'
                f'{escape(repo["title"])}</a></h3>\n'
                f'            <p>{escape(repo["description"])}</p>\n'
                '          </article>')
        topics.append(
            f'      <section class="topic" id="{sid}" tabindex="-1" aria-labelledby="{sid}-title">\n'
            '        <div class="section-heading">\n'
            f'          <div><p class="eyebrow">{len(topics) + 1:02d} / Explore projects</p>'
            f'<h2 id="{sid}-title">{title}</h2></div>\n'
            f'          <p>{escape(section["description"])}</p>\n'
            '        </div>\n        <div class="project-grid">\n' +
            "\n".join(cards) + '\n        </div>\n      </section>')
    for marker, content in [("NAV", "\n".join(nav)), ("TOPICS", "\n\n".join(topics))]:
        start, end = f"<!-- CATALOG:{marker}:START -->", f"<!-- CATALOG:{marker}:END -->"
        require(template.count(start) == template.count(end) == 1, "Missing catalog markers")
        before, tail = template.split(start)
        _, after = tail.split(end)
        template = before + start + "\n" + content + "\n      " + end + after
    return template


def write_enrichment_inputs(output, snapshot):
    batch = snapshot["batch"]
    require(len(batch) <= MAX_BATCH, "Enrichment input batch limit exceeded")
    files = {f"repo-{i:02}.json": repo for i, repo in enumerate(batch, 1)}
    files["input.json"] = {
        "collected_on": datetime.now(timezone.utc).date().isoformat(),
        "sections": snapshot["sections"],
        "repository_files": [{"file": name, "name": repo["name"]}
                             for name, repo in files.items()],
    }
    encoded = {}
    for name, value in files.items():
        data = (json.dumps(value, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
        require(len(data) <= MAX_INPUT_BYTES,
                f"Enrichment input {name} exceeds {MAX_INPUT_BYTES} bytes; refusing to truncate evidence")
        encoded[name] = data
    # A fresh directory prevents stale files from entering the agent artifact.
    output.mkdir(parents=True)
    for name, data in encoded.items():
        (output / name).write_bytes(data)


def collect(output):
    current = read_json(ROOT / "catalog/catalog.json")
    curation = read_json(ROOT / "catalog/curation.json")
    # Reuse pending PR enrichment so unmerged suggestions don't incur daily AI
    # costs or random taxonomy rewrites. This is data only, never executable code.
    pulls = api(f"/repos/{REPOSITORY}/pulls?state=open&head={OWNER}:{BRANCH}&base=main")
    require(isinstance(pulls, list) and len(pulls) <= 1, "Ambiguous automation PR")
    cached = None
    if pulls:
        sha = pulls[0]["head"]["sha"]
        require(re.fullmatch(r"[a-f0-9]{40,64}", sha), "Invalid pending PR revision")
        pending = api(f"/repos/{REPOSITORY}/contents/catalog/catalog.json?ref={sha}")
        require(pending.get("encoding") == "base64", "Invalid pending catalog encoding")
        cached = json.loads(base64.b64decode(pending["content"], validate=False))
    snapshot = prepare(discover(), current, curation, cached)
    output.mkdir(parents=True, exist_ok=True)
    write_enrichment_inputs(output / "evidence", snapshot)
    write_json(output / "snapshot.json", snapshot)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            stream.write(f"needs_ai={'true' if snapshot['batch'] else 'false'}\n")
    print(f"Collected {len(snapshot['repositories'])} public repositories; "
          f"{snapshot['pending_count']} await enrichment, batch {len(snapshot['batch'])}.")


def publish(snapshot_path, result_path, bootstrap=False):
    snapshot = read_json(snapshot_path)
    if snapshot["batch"] and not bootstrap:
        require(result_path is not None, "Missing AI result; no files will be published")
        catalog = apply_enrichment(snapshot, read_json(result_path))
    else:
        catalog = {k: snapshot[k] for k in ("version", "sections", "repositories")}
    rendered = render(catalog, snapshot["curation"], (ROOT / "index.html").read_text())
    # Validate everything before modifying either tracked output.
    write_json(ROOT / "catalog/catalog.json", catalog)
    (ROOT / "index.html").write_text(rendered)
    curation = snapshot["curation"]
    remaining = sum(not r["enriched"] and not is_curated(r["name"], curation)
                    for r in catalog["repositories"])
    hidden = [r for r in catalog["repositories"] if not is_listed(r, curation)]
    summary = (f"Catalog contains {len(catalog['repositories'])} owned public repositories "
               f"(including forks and archives). {remaining} await AI enrichment.\n\n"
               "Descriptions and topic suggestions require human review. Evidence excerpts "
               "are recorded in `catalog/catalog.json`; metadata-only entries remain explicit. "
               "Manual curation is in `catalog/curation.json`. Merge this PR to publish via Pages.\n")
    if hidden:
        summary += (f"\n{len(hidden)} repositories are hidden from the page as likely one-offs "
                    "or out of scope. Set `\"listed\": true` in `catalog/curation.json` to "
                    "show one:\n\n")
        for repo in hidden:
            reason = " ".join(repo.get("listing_reason", "").replace("`", "'").split())
            summary += f"- `{repo['name']}`: {reason or 'Hidden by curation.'}\n"
    print(summary)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as stream:
            stream.write(summary)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--output", type=Path, required=True)
    p = sub.add_parser("publish")
    p.add_argument("--snapshot", type=Path, required=True)
    p.add_argument("--result", type=Path)
    p.add_argument("--bootstrap", action="store_true", help="Metadata only, never calls AI")
    sub.add_parser("render")
    args = parser.parse_args()
    if args.command == "collect":
        collect(args.output)
    elif args.command == "publish":
        publish(args.snapshot, args.result, args.bootstrap)
    else:
        catalog = read_json(ROOT / "catalog/catalog.json")
        curation = read_json(ROOT / "catalog/curation.json")
        (ROOT / "index.html").write_text(render(catalog, curation, (ROOT / "index.html").read_text()))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, TypeError, OSError, RuntimeError) as error:
        print(f"Catalog update failed: {error}", file=sys.stderr)
        sys.exit(1)
