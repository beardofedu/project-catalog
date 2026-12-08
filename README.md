# Project catalog

A catalog of public projects, tools, and training resources by beardofedu.

## Updating the catalog

The catalog tracks **all public repositories owned by `beardofedu`**, including
forks and archived repositories (marked on their cards). Copilot may hide likely
one-offs from the page; see [Hiding likely one-offs](#hiding-likely-one-offs). Private repositories
and repositories owned by organizations or other users are not included.
The initial generated snapshot uses public GitHub metadata, not AI calls.

### Automatic updates: setup required

`.github/workflows/catalog-update.yml` runs daily at **10:23 UTC**, or from
**Actions → Update project catalog → Run workflow** on `main`. GitHub may delay
scheduled runs and may disable schedules in inactive public repositories.
Both triggers are gated by the `CATALOG_UPDATES_ENABLED` repository variable.

**Delivered disabled:** no variable, credential, repository setting, or remote
workflow was changed during implementation, and no AI inference was run.
At implementation time, Actions was enabled, but the repository had no Actions
secrets/variables and `can_approve_pull_request_reviews` was false.
To activate after merging this implementation:

1. With an active personal Copilot license, create a **fine-grained PAT** with
   your user account as resource owner and **Account permissions → Copilot
   Requests: Read**. Add it under **Settings → Secrets and variables → Actions**
   as the repository secret `COPILOT_GITHUB_TOKEN`. Do not grant repository write
   access to this inference credential. A CLI OAuth token or GitHub App token
   is not a substitute. See the [official authentication reference](https://github.github.com/gh-aw/reference/auth/#copilot_github_token).
2. Under **Settings → Actions → General → Workflow permissions**, enable
   **Allow GitHub Actions to create and approve pull requests**. The workflow
   only creates/updates a PR; it does not approve or merge it. Explicit job
   permissions grant the publisher `contents: write` and `pull-requests: write`;
   you do not need to change the repository-wide token default to read/write.
3. Review Copilot/Actions billing and budget policies, then set the Actions
   repository variable `CATALOG_UPDATES_ENABLED` to exactly `true`.
4. Manually run **Update project catalog** on `main`, inspect its summary and
   the **Refresh public project catalog** PR, and merge only after review.
   Clear the variable or set it to `false` to stop future update runs.

This personal repository uses PAT-based Copilot inference, not organization-only
`copilot-requests: write` authentication. No GitHub Models API is used:
[GitHub Models is retired](https://docs.github.com/en/github-models).

### How updates work

The collector paginates the public repository API, verifies the owned public
count before/after discovery, and reads at most the first **8,000 bytes** of each
README. It fails on incomplete listings, duplicate results, API failures, or
README errors other than 404. A complete listing removes repositories that are
no longer public/owned; an unexpectedly empty listing fails closed. Collection
is capped at 1,000 repositories; exceeding it requires a deliberate code change.

Copilot suggests descriptions and section assignments for at most **20 new or
changed repositories per run**, with up to three new sections. All repositories
are still listed while the enrichment backlog drains, using their GitHub
description or the explicit notice "No repository description is available yet."
The run summary reports the remaining backlog. Fully curated entries need no AI.
Fingerprints cover bounded source evidence, not timestamps, so ordinary pushes
outside that evidence do not cause taxonomy churn. Existing section IDs are
retained; empty sections disappear from navigation without losing their IDs.

The evidence artifact contains a manifest with the collection date, shared
section definitions, and exact repository/file identities, plus at most 20
numbered per-repository JSON files. Each file is read separately with `cat`.
Collection checks the serialized UTF-8 size of every file (including the
manifest) against a **16,000-byte** limit before writing the evidence artifact.
Oversized evidence fails collection explicitly rather than being truncated or
omitted. The full trusted snapshot remains a separate publisher-only artifact.

AI receives bounded public evidence as untrusted data, with no repository
checkout, GitHub tools, or general network access. The Copilot **agent job** has
only `contents: read` and no write/OIDC permissions. The compiled gh-aw
activation/conclusion framework also requires Actions/checks/issues/PR read
access and `id-token: write` in the reusable-workflow caller; these additional
permissions are not granted to the agent. All issue publication and status
comments are disabled. The reusable workflow has no repository write permission.
The separate trusted publisher validates exact batch membership, field sizes,
section identities, and source evidence excerpts (ignoring case, whitespace,
line endings, and typographic quote/dash differences), then escapes all rendered
text. Evidence quotes support review; they cannot prove every AI claim correct.
Never merge descriptions or new categories without reviewing them.

Invalid individual descriptions, evidence quotes, or section assignments produce
a warning and fall back to that repository's public metadata (or the explicit
missing-description notice), retaining its previous section. These entries stay
pending for enrichment on a later run; valid suggestions in the same batch still
publish. Unused proposed sections are discarded with a warning.

#### Hiding likely one-offs

The collector also sends bounded activity signals for each repository: creation
date, last push date, stars, forks, size, and primary language. Copilot uses them,
with the README and description, to decide whether a repository belongs in the
catalog. It may hide one-off experiments, tutorial follow-alongs, sandbox/test
repositories, empty templates, untouched forks, and undocumented projects that
haven't been pushed in about two years. It's told to keep substantive, documented,
archived, or popular projects, and to include a repository when unsure. Every
hidden repository needs a one-sentence reason. Hidden repositories stay in
`catalog/catalog.json` (`listed: false`, `listing_reason`) but aren't rendered.
The run summary lists them with their reasons for review. An invalid or
unexplained decision falls back to listing the repository.

Activity signals aren't part of fingerprints, so pushes don't cause re-enrichment.
A hidden repository that gets a newer push is shown again and re-reviewed on the
next run. Enrichments made before listing decisions existed are re-reviewed once,
gradually, as part of the normal 20-repository batches.

API, AI, malformed response envelopes/batch identities, or security validation
failures stop publication without
deleting the last valid catalog or modifying an existing PR. Later runs reuse
valid enrichment from the **open** PR's exact head revision, avoiding repeated
AI spending and changing suggestions for unchanged evidence. Closed PRs are not
used as a cache. One fixed branch, `automation/catalog-updates`, is created or
updated; unchanged output creates no new PR/commit. Runs are serialized. There
are no push/PR triggers for the updater, preventing self-trigger loops.
Don't make manual edits on this generated branch; the next run replaces them.

The workflow uses the built-in `GITHUB_TOKEN` for public collection and PR
publication, not the Copilot PAT. Bot-created PRs do **not** automatically trigger
`pull_request` checks using that token. Run **Check catalog** manually against
`automation/catalog-updates` when reviewing, or run the commands below locally.
If branch rules require event-triggered checks, configure a narrowly scoped
GitHub App separately rather than weakening the rules. Human merge to `main`
triggers the existing Pages deployment; no unchecked AI edits publish directly.
Custom input/suggestion artifacts expire after one day; gh-aw also retains its
own public-evidence/session artifacts under repository retention settings.

**Costs and limits:** Actions runner usage and Copilot inference may be billable.
Unchanged, already-enriched evidence skips the AI workflow entirely. The main
agent has a shared per-run budget of 40 turns, 15 minutes of inference
(25-minute job), and a 5,000-AIC proxy budget. Each batch remains capped at 20
repositories; the agent reads the manifest and each listed repository file once,
with a separate `cat` call per file, then writes the complete JSON in one edit
rather than making incremental changes.
The compiler's separate threat-detection pass defaults to
10 minutes and 400 AIC; `GH_AW_DEFAULT_DETECTION_MAX_AI_CREDITS` can lower that
budget. AIC is estimated ($0.01/AIC), not a guaranteed native Copilot billing
cap; routing/detection overhead and native credits differ. Review actual
[billing](https://github.github.com/gh-aw/reference/billing/) and
[cost guidance](https://github.github.com/gh-aw/reference/cost-management/).
The default Copilot cost-oriented model router is used, not a guessed model ID.

### Manual curation and maintenance

Edit `catalog/curation.json`, not generated card markup. Its `sections` defines
stable IDs, labels, descriptions, and preferred order. Its `repositories` map
accepts `title`, `kind`, `description`, `section`, and `listed` overrides keyed by
exact repository name. Set both `description` and `section` to fully curate a project
and bypass AI; partial overrides still permit enrichment of the other fields.
Keep descriptions concise (one or two sentences) and grounded in the project.
The six original cards are preserved here. Fully curated repositories are always
listed unless `listed` is set. Set `"listed": true` to show a repository Copilot
hid, or `"listed": false` to hide one yourself; these settings always win.

`catalog/catalog.json` records generated data, source fingerprints, AI evidence
quotes, enrichment status, and generated sections. Only nonempty sections render,
with alphabetized cards and matching accessible navigation. The renderer updates
only marked regions in `index.html`; update the navigation and card templates in
`scripts/catalog.py`, not the generated markup. Surrounding page copy and
`styles.css` stay manually editable. After curation changes, regenerate and check
locally:

```sh
python3 scripts/catalog.py render
python3 -m unittest discover -s tests -v
```

`.github/workflows/catalog-enrich.md` is the reusable GitHub Agentic Workflow.
Its committed `.lock.yml`, `.github/aw/actions-lock.json`, and `.gitattributes`
are generated with **gh-aw v1.4.8**; do not hand-edit the lock.
Use that compiler version to regenerate after editing the prompt/frontmatter:

```sh
gh aw version
gh aw compile catalog-enrich --validate
```

Compilation is local validation, not a workflow dispatch or inference call.
Review dependency/runtime changes when upgrading gh-aw and commit regenerated
files together. New action references are SHA-pinned. **Check catalog** runs
offline regression tests and verifies generated HTML on ordinary PRs and pushes.

## Publishing

In repository **Settings → Pages**, select **GitHub Actions** as the source.
The existing `pages.yml` builds and deploys the site when changes reach `main`,
or when manually started from the Actions tab. It downloads the pinned official Primer
CSS package at build time and publishes the stylesheet with the site; visitors
do not need a third-party stylesheet or JavaScript. The project site is expected
at `https://beardofedu.github.io/project-catalog/` after a successful deployment.

For a local preview with Primer, install Node.js and run:

```sh
npm install --no-save --no-package-lock --ignore-scripts @primer/css@22.1.0 @primer/primitives@11.3.1
mkdir -p assets
cp node_modules/@primer/css/dist/primer.css assets/primer.css
```

Then open `index.html` in a browser, or serve this directory with
`python3 -m http.server 8000 --bind 127.0.0.1`. The generated `assets/` and
`node_modules/` directories are not committed. Pages still publishes static
HTML/CSS with no client-side JavaScript or application build.

## Accessibility

The site uses Primer CSS 22.1.0 and its bundled primitives for typography,
spacing, borders, repository labels, and topic navigation. Light/dark colors
follow the system preference without JavaScript. Stylesheets are served from
the site itself, not a third-party CDN.

The page has a first-focus skip link, semantic landmarks and heading order,
list-based topic navigation that moves keyboard focus to its destination,
visible focus indicators, underlined links, wrapping cards/labels, and
reduced-motion support. Python regression tests check generated navigation,
heading order, focus targets, escaping, and byte-stable rendering.

For a browser-based audit, install the optional pinned tools alongside Primer,
stage `assets/primer.css` as above, and start the local server in another terminal:

```sh
npm install --no-save --no-package-lock --ignore-scripts @primer/css@22.1.0 @primer/primitives@11.3.1 @playwright/test@1.58.2 axe-core@4.11.0
npx --no-install playwright install --no-shell chromium
node scripts/check-accessibility.cjs
```

The audit checks axe WCAG A/AA rules through WCAG 2.2 plus best practices in
light/dark mode at 1280px and 320px (equivalent to a 1280px viewport at 400%
zoom). It also checks keyboard skip/topic navigation, visible focus, theme
application, reduced motion, and horizontal overflow with increased text
spacing. An optional URL argument targets another local preview. To use an
already-installed Chrome instead of downloading Chromium, skip the install
command and run `PLAYWRIGHT_CHANNEL=chrome node scripts/check-accessibility.cjs`.

Automated checks cannot establish WCAG conformance on their own. Review any
reported incomplete axe checks manually, and also review real browser zoom,
keyboard use, forced colors, and screen-reader navigation after changes.
