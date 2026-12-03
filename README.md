# Bibliography Hallucinations Checker

A Flask web application that extracts bibliographic references from PDFs and verifies them against multiple open scholarly APIs to detect "hallucinated" (non-existent or mismatched) entries.

📖 **[Technical Documentation](docs/ARCHITECTURE.md)** — Architecture, data flow, backend services, configuration, and deployment details.

## Quick Start

### 1. Install the Package

Choose the installation method that suits your workflow:

#### Option A — Install from local source (recommended)

```bash
# Create virtual environment (recommended)
python -m venv .venv

# Activate the virtual environment
source .venv/bin/activate  # On macOS/Linux
# or
.venv\Scripts\activate  # On Windows

# Install from local source
pip install .
```

This installs the `bibcheck` package and all its dependencies. The virtual environment approach is recommended because it isolates dependencies from your system Python installation and prevents conflicts with other Python projects.

> **Interpreter requirement:** this project needs **Python ≥ 3.11** (3.15 recommended). Bare `python`/`python3` may resolve to an older interpreter on PATH — for example the macOS/Xcode `python3` (3.9) cannot install several pinned dependencies at all, and package managers such as Homebrew or conda may shadow each other. Create the environment from an explicit interpreter path when in doubt:
>
> ```bash
> /opt/homebrew/opt/python@3.15/bin/python3.15 -m venv .venv   # example: Homebrew CPython 3.15
> .venv/bin/python --version                                   # confirm the env's interpreter before installing
> ```

#### Option B — Install via requirements.txt

```bash
python -m venv .venv
source .venv/bin/activate  # On macOS/Linux
# or
.venv\Scripts\activate  # On Windows

pip install -r requirements.txt
```

Use this approach if you want to pin exact dependency versions or manage them through the requirements file.

#### Option C — Install in development mode (editable)

```bash
python -m venv .venv
source .venv/bin/activate

# Editable install — changes to source code take effect immediately
pip install -e ".[dev]"
```

This is useful when you're actively developing the project and want to test changes without reinstalling.

### 2. Configure Environment Variables

Copy `.env.example` to `.env` and fill in the values:

```bash
cp .env.example .env
```

| Variable | Required | Description |
|----------|----------|-------------|
| `SECRET_KEY` | **Yes\*** | Flask secret key for session cookies & CSRF protection. **Must be stable and shared** across all worker processes and restarts — tokens signed by one process are rejected by another. If unset, the app logs a warning and falls back to a random per-process key. Generate with: `python -c "import secrets; print(secrets.token_hex(16))"` |
| `OPENALEX_EMAIL` | No | Email for OpenAlex "polite pool" access (faster responses) |
| `OPENALEX_API_KEY` | No | API key for higher OpenAlex rate limits |
| `FLASK_DEBUG` | No | Set to `1` to enable Flask debug mode (not recommended for production) |

\* The app still starts without `SECRET_KEY` (it logs a warning and uses an ephemeral per-process key), but a stable, shared value is required for correct session/CSRF behaviour once you run multiple workers or restart in production.

### 3. Run the Application

```bash
python run.py
```

Visit [http://127.0.0.1:5000](http://127.0.0.1:5000)

To capture all output to a log file:

```bash
python run.py > debug.log 2>&1
```

### Production Deployment

The app includes a WSGI entry point (`wsgi.py`) for deployment with a production-grade ASGI/WSGI server such as **gunicorn**:

```bash
# Install gunicorn
pip install gunicorn

# Run with gunicorn (bound to localhost)
#
# The live progress bar keeps jobs in in-process memory (see "Before deploying"
# below), so run a single worker with threads to keep the real-time experience
# consistent:
gunicorn --workers 1 --threads 4 --bind 127.0.0.1:8000 wsgi:app

# For higher throughput you can use multiple workers, but pair them with sticky
# sessions so each client's polling hits the worker that owns its job:
# gunicorn --workers 4 --bind 127.0.0.1:8000 wsgi:app
```

**Before deploying:**

1. Set `SECRET_KEY` to a strong, randomly generated value in your `.env` file, and ensure **every** worker process reads the *same* value (it signs session cookies and CSRF tokens).
2. **Scaling & state:** the live progress feature keeps jobs in in-process memory (`app/routes.py`). With multiple workers, a `/status/<job_id>` poll that lands on a *different* worker returns 404. To keep the real-time progress bar working, run `--workers 1 --threads N`, or put **sticky sessions** in front of multiple workers. (One-shot processing is unaffected by this.)
3. Ensure `FLASK_DEBUG` is **not** set (or set to `0`) — debug mode must be disabled in production.
4. Place `.env` on the server with restrictive permissions (`chmod 600 .env`).
5. Put gunicorn behind a reverse proxy (nginx, Caddy) for TLS termination and static file handling.

**Docker example:**

```dockerfile
FROM python:3.15-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV FLASK_DEBUG=0
# Single worker + threads keeps the in-memory live-progress feature consistent.
# Use more workers only if you add sticky sessions in front.
CMD ["gunicorn", "--workers", "1", "--threads", "4", "--bind", "0.0.0.0:8000", "wsgi:app"]
```

```bash
docker build -t bibcheck .
docker run -p 8000:8000 --env-file .env bibcheck
```

## How It Works

> For deep-dive architecture, data flow diagrams, and configuration details, see the [Technical Documentation](docs/ARCHITECTURE.md).

### Pipeline Overview

```
PDF Upload → Bibliography Detection → Reference Splitting → 
Identifier Extraction → 6-Step Verification → Similarity Scoring → Results
```

### 1. Bibliography Detection

The app parses the PDF via PyMuPDF, extracting text blocks with layout preservation. Blocks spanning more than 60% of a page's height are always kept (preventing tall content like figures or wide tables from being accidentally filtered as margins). Two-column layouts are handled by sorting blocks left-to-right, top-to-bottom. It recognises a broad set of section headers: English (`References`, `Bibliography`, `Works Cited`), Italian (`Bibliografia`, `Riferimenti`), and common typos (`Rererences`). Table-of-contents entries (containing trailing page numbers or dotted leaders) are rejected heuristically.

### 2. Appendix & Garbage Skipping

After the bibliography header, common termination keywords act as hard stop points: `Appendix`, `Annex`, `Acknowledgments`, `Biography`, `Credit Author Statement`, `Generative AI`, `Supplementary Material`, Italian equivalents (`Appendice`, `Ringraziamenti`), and others (~30 terms). Appendix table/figure captions (`Table A1`, `Fig. A2`) and pure numeric table rows (>60% numeric tokens) are filtered out to prevent false positives.

### 3. Line Number Filtering

Many PDFs include marginal or embedded line numbers (common in draft submissions and camera-ready templates). A three-layer filter removes them:

- **Layer 1 — Marginal block detection**: Narrow, purely numeric blocks positioned in the left/right margin (x < 50pt or x > page_width − 50pt) are discarded during block extraction.
- **Layer 2 — Embedded line number stripping**: Standalone 1–4 digit lines within a text block (e.g. line numbers interleaved between reference lines) are removed from the joined text before splitting.
- **Layer 3 — Per-reference cleanup**: Each extracted reference is individually scrubbed of trailing standalone numbers.

### 4. Reference Splitting

The app auto-detects the citation style:

- **Bracketed numbers** – `[1]`, `[2]`, ... (IEEE / Vancouver)
- **Plain numbers** – `1.`, `2.`, ... (numbered lists)
- **Author-year** – `[Author, Year]`, `[Author et al., Year]` (APA, some LaTeX templates)
- **Author-year comprehensive** – `Author(s). Year. Title. Venue.` format (Strategy E, Unicode-aware)
- **Block-based** – one block per reference, used by Chicago and similar author–date styles

Hyphenated words broken across PDF lines (e.g. `be-\nhaviors`) are automatically rejoined.

### 5. Identifier Extraction

DOIs, arXiv IDs, and bare URLs are extracted from each reference. A multi-strategy **title extraction** cascade (8 strategies) handles quoted titles, author-year punctuation (APA/Chicago), comma-delimited styles, content-based heuristics, and colon-separated LNCS/Springer formats, while rejecting false positives such as author lists, page-number ranges, and venue abbreviations (e.g. "Proceedings of the 2024 ACM Conference" is not returned as a title).

### 6. Six-Step Verification Pipeline

Each reference is checked in priority order:

| Step | Method | Source | Notes |
|------|--------|--------|-------|
| 1 | DOI lookup | OpenAlex → Crossref / DataCite | Zenodo DOIs (10.5281) route to DataCite first |
| 2 | DOI healing | (retry cycle) | Reconstructs DOIs broken by PDF line-wrapping, including `10.` prefix splits |
| 3 | arXiv ID | arXiv API | Direct Atom feed lookup |
| 4 | URL resource | Direct fetch | Downloads HTML/PDF from a bare URL in the reference, follows meta-refresh redirects, extracts `<title>`, compares against reference; tries all non-DOI/non-arXiv URLs |
| 5 | Title search | OpenAlex → DBLP | OpenAlex title search; falls back to DBLP for CS conference/journal proceedings |
| 5b | Title search fallback | DBLP | CS conference/journal proceedings fallback when OpenAlex returns a weak match |
| 6 | Web fallback | DuckDuckGo + scraping | Web search with page-title verification for non-academic references (last resort) |

### 7. Similarity Scoring

Every successfully matched result is compared against the extracted reference title using `difflib.SequenceMatcher`. The score determines the visual badge in the UI.

## Project Structure

```
docs/
└── ARCHITECTURE.md          # Technical documentation (architecture, data flow, deployment)
app/
├── __init__.py                   # Flask app factory (CSRF protection, SECRET_KEY from env)
├── routes.py                     # Upload route + parallel processing (ThreadPoolExecutor)
├── pdf_processor.py              # PDF parsing, bibliography detection, reference splitting
│
├── templates/
│   ├── base.html                 # Base template
│   ├── index.html                # Upload page (with CSRF token + AJAX progress card)
│   ├── results.html              # Results table
│   └── error_413.html            # File-too-large error page
│
└── checkers/
    ├── __init__.py               # Exports check_reference
    ├── config.py                 # Centralized thresholds, retry logic, rate limits
    ├── orchestrator.py           # 6-step verification pipeline + cached backend singletons
    ├── extraction.py             # DOI/arXiv ID/title extraction heuristics
    ├── normalizer.py             # Unicode ligature map, quote normalization, similarity
    │
    └── backends/
        ├── __init__.py           # Exports all backend classes
        ├── base.py               # BackendService base class (DOI, title, URL, identifier lookups)
        ├── openalex.py           # OpenAlex API (DOI lookup + title search)
        ├── crossref.py           # Crossref API via habanero
        ├── datacite.py           # DataCite REST API
        ├── arxiv.py              # arXiv Atom feed API (HTTPS, rate-limited)
        ├── url_checker.py        # Direct URL fetcher (HTML/PDF)
        ├── web_fallback.py       # General web search and scraping fallback
        ├── dblp.py               # DBLP backend (CS conference/journal proceedings)
        └── security.py           # SSRF guard: validate_url_for_fetch()
```

## Features

- ✅ **Hallucination Detection**: Visual cues (badges and row highlighting) flag found references that differ significantly from the PDF text.
- ✅ **Parallel Processing**: References are verified concurrently (4 workers) for significantly faster processing.
- ✅ **Progress Indicator**: Real-time progress bar shows verification status during processing, powered by AJAX polling for smooth, up-to-the-second updates.
- ✅ **AJAX Polling**: Background processing with automatic progress polling — the page updates in real-time without a full reload.
- ✅ **Multi-language Bibliography Headers**: Supports English and Italian section titles, plus common OCR/typo variants.
- ✅ **Appendix Termination**: Automatically stops collecting references at ~30 termination keywords, including lettered appendix tables and numeric table rows.
- ✅ **Two-Column Layout Support**: Left-to-right, top-to-bottom block sorting handles common PDF layouts.
- ✅ **Line Number Filtering**: Three-layer filter removes marginal and embedded line numbers that would otherwise corrupt reference text.
- ✅ **Hyphenated Word Rejoining**: Words broken across PDF lines with hyphens are rejoined, including uppercase continuations (e.g. `Multi-\nTarget` → `MultiTarget`) for title-case words common in reference titles.
- ✅ **DOI Healing**: Automatically fixes broken DOIs caused by PDF line-wrapping or spaces. Trailing punctuation (`.`, `,`, `;`, `)`, `]`) is stripped from extracted DOIs to prevent false mismatches.
- ✅ **Multi-Page Reference Merging**: References that span page boundaries are automatically detected and merged by comparing consecutive block page indices.
- ✅ **Citation Bracket Layout Handling**: When PDFs place `[N]` citation brackets on separate blocks from their content, the parser merges them via same-page block merging and includes bracket-only blocks in the reference collection.
- ✅ **Page Number Artifact Filtering**: Standalone page numbers in PDF margins no longer trigger premature bibliography termination.
- ✅ **Seven-Engine Search**: OpenAlex, Crossref, DataCite, arXiv, DBLP (CS conference/journal proceedings), web search fallback, and direct URL resource fetching.
- ✅ **Partial arXiv Identifiers**: Enhanced support for extracting arXiv IDs from partial identifiers in reference text (e.g., "arXiv:2403.02221" or "CoRR, abs/1810.04805").
- ✅ **Rate Limiting & Retry**: Exponential backoff on 429 / 5xx responses for every API call (OpenAlex, Crossref, DataCite, arXiv, DBLP), plus per-API polite delays (arXiv 3s, DBLP 1s).
- ✅ **Relevance Gate**: Title search results with similarity < 0.50 are automatically discarded to avoid false matches.
- ✅ **Clickable Links in Results**: Both the original reference column (DOI / arXiv / URL) and the found paper column (title link + source link) provide direct hyperlinks.
- ✅ **Back-to-Top Button**: A floating button appears while scrolling the results page for quick navigation.
- ✅ **Improved Visibility**: Updated UI colors (orange vs white) for better legibility of similarity scores and status badges.
- ✅ **CSRF Protection**: Form submissions are protected against cross-site request forgery attacks.
- ✅ **Secure by Default**: SECRET_KEY sourced from environment variables, debug mode disabled by default.
- ✅ **SSRF Protection**: All server-side URL fetching (URL resource checks, web fallback) goes through a shared `safe_get` that validates the origin URL and every redirect hop — schemes restricted to `http`/`https`, bare IP hosts blocked outright, DNS-resolved addresses checked against blocked ranges (private, loopback, link-local, cloud metadata, test nets, multicast) — and follows redirects manually (max 2 hops) with `allow_redirects` disabled so a malicious redirect cannot bypass the checks. Meta-refresh redirects inside fetched pages are validated the same way before following.
- ✅ **TTL Job Cleanup**: A background thread automatically removes completed or errored jobs from memory 5 minutes after completion, preventing unbounded memory growth in long-running deployments.
- ✅ **Underscore URL Healing**: When a DOI URL contains spaces in the repository or file path (e.g. `geometries cat bcn 2024`), the app now replaces filtered stop-words with underscores to reconstruct the original URL (e.g. `geometries_cat_bcn_2024`).
- ✅ **Unicode Author Detection**: Author-list detection now uses Unicode-aware regex (`[^\W\d_]`) to correctly identify names with diacritics (e.g., "García", "Müller", "Björk") instead of ASCII-only matching.
- ✅ **International Character Preservation**: The normalization pipeline preserves accented characters (ü, ö, í, ç, ï, é, etc.) in author names and titles. A targeted ligature-only character map replaces the previous NFKD decomposition, which would otherwise corrupt international names during API queries and similarity scoring.
- ✅ **Length-Aware Similarity Scoring**: When one title is a substring of another, the similarity score is penalized by the length ratio (shorter / longer). This prevents short titles like "stance detection a survey" from incorrectly matching longer titles like "deep learning in stance detection a survey" with inflated scores.
- ✅ **No Scholarly API Keys Required**: OpenAlex, Crossref, DataCite, and arXiv are free and open. Optional API keys improve rate limits.
- ✅ **Web Search Fallback**: For references not found in academic APIs, the app performs a targeted web search and similarity analysis on page titles.
- ✅ **Intelligent Fallback**: Automatically triggers web search if academic results are found but have low similarity (< 60%), preventing false positives from blocking discovery.

## Understanding Results

| Similarity | Meaning |
|---|---|
| **≥ 80%** 🟢 | Strong match — very likely the correct paper. |
| **60–80%** 🟡 | Moderate match — probably correct, but worth a manual check. |
| **< 60%** 🔴 | Low match — potential hallucination or wrong paper returned. Row is highlighted and shows a **"Check Match"** badge. |

### Result Table Columns

- **Extracted Reference** — raw text pulled from the PDF. A 🔗 **Source** badge appears below when a DOI, arXiv ID, or URL was found in the original text.
- **Status** — `Found`, `Check Match`, `Not Found`, `Skipped`, or `Error`.
- **Source** — which API resolved the reference (OpenAlex, Crossref, DataCite, arXiv, DBLP, or URL Resource).
- **Online Data** — the title (clickable link to the paper), authors, venue, year, and similarity score.

## Troubleshooting

### "No references found"

- The app looks for `References`, `Bibliography`, `Works Cited`, `Bibliografia`, and `Riferimenti`. If the PDF uses a different heading, the section will not be detected.
- Try checking the PDF manually and confirming the section header text.

### Too many false-positive references (appendix content included)

- Run with debug logging (`python run.py > debug.log 2>&1`) and inspect lines marked `[DEBUG] INCLUDE block` after the bibliography header. These show exactly what text the parser is collecting. If appendix blocks appear, their heading text can be added to the termination keyword list in `app/pdf_processor.py`.

### Port 5000 in Use (macOS)

- If you see "Address already in use", disable **AirPlay Receiver** in System Settings → General → AirDrop & Handoff, as it often occupies port 5000.

### Import Errors with `ddgs`

If you encounter errors like `ModuleNotFoundError: No module named 'ddgs'`, make sure you're using the virtual environment and have installed all dependencies:

```bash
source .venv/bin/activate  # or .venv\Scripts\activate on Windows
pip install .
```

## Version History

- **v1.16.0** — Web-fallback URL verification fix, thread-safe singletons, and template/status bug fixes: `_try_title_lookup` now passes the full reference text to the web fallback (previously `""`), so URLs embedded in the reference are tried for direct verification before the search-engine fallback; backend singletons (`_get_openalex`, `_get_crossref`, `_get_datacite`, `_get_arxiv`, `_get_url_checker`, `_get_web_fallback`, `_get_dblp`) now use a shared `threading.Lock` with double-checked locking; fixed the `skipped` status rendering in `index.html` and `results.html` (templates referenced `item.check.reason`, which never exists — the orchestrator returns `message`); fixed the similarity-badge markup in `index.html` (stray `"` appended to the class attribute); removed dead code (`extract_url` legacy method, unused imports/variables/regexes); `output.txt` and `.qwen/settings.json` removed and gitignored; ARCHITECTURE.md updated to 5 reference-splitting strategies
- **v1.15.0** — Security & robustness hardening: `safe_get` now follows redirects manually (max 2 hops, `allow_redirects` disabled), re-validating every hop so redirect chains cannot bypass the SSRF checks; bare IP hostnames are blocked outright; dead `_follow_redirect_safe` removed; `execute_with_retry` also retries on *returned* 429/5xx status codes (not just raised exceptions) and is now applied to Crossref and DBLP calls; web-fallback "found" results report the actually-verified page text, so similarity scores reflect real page content instead of search-engine titles; `SECRET_KEY` unset now falls back to a per-process random key with a loud startup warning; single-worker threaded deployment documented (the in-memory job store is per-process); new unit tests for the SSRF guard, retry helper, and web-fallback verification
- **v1.14.0** — PyMuPDF 2.0 major-version bump and CPython 3.15 support: pinned `pymupdf==2.0` (installed with `--no-deps`, its OCR extras have no cp315 wheels), switched to the canonical `import pymupdf as fitz` namespace to silence the legacy-`fitz` FutureWarning, raised `requires-python` to `>=3.11`, documented the interpreter/venv requirements (Docker base image now `python:3.15-slim`), and refreshed README + ARCHITECTURE against the code (retry/backoff behaviour, `WEB_BOOST_*` constants, DBLP and SSRF-guard backends, real template list)
- **v1.13.0** — Strategy E Unicode author detection fix: Changed regex patterns from `[a-z]` to `[\w]+` in author boundary detection to handle Unicode characters like ligatures (ﬁ, ﬂ) and diacritics; this prevents consecutive references with non-ASCII names from incorrectly merging
- **v1.12.0** — Configuration centralization and orchestrator refactoring: centralized all config constants (timeouts, thresholds, limits) in `config.py`, replaced magic timeout numbers with `REQUEST_TIMEOUT` constant, refactored `check_reference()` into focused helper functions (~75 lines from ~200), added comprehensive type hints across routes.py, pdf_processor.py, extraction.py
- **v1.11.0**: pymupdf 1.28 compatibility (lowered _looks_like_reference_ signal threshold 2→1 for narrower text blocks), habanero 2.9.2 (automatic 429 retry, connection pooling), dependency updates across werkzeug, python-dotenv, ddgs, flask-wtf, pyalex; cleaned up stale test files
- **v1.10.0** — PDF bibliography extraction overhaul: handles citation brackets on separate blocks from content (merged via same-page merge), filters page number artifacts from non-reference streak, fixes bibliography header keyword scope bug (prevented detection when keyword was buried in longer text)
- **v1.9.1** — Fixed title extraction for single-line PDF references: smart period-split avoids false boundaries at author→title and venue bleed points, expanded `COMMON_TITLE_WORDS` with domain-specific terms, tightened venue detection to only flag parts that *start with* "In [Venue]" or known publisher names, added `strip_venue_suffix` support for "In Proceedings" without colon, added standalone first-word surname stripping in `strip_author_header`.
- **v1.9.0** — International character preservation (replaces NFKD with ligature-only map), length-aware similarity scoring (penalizes substring matches), raises RELEVANCE_THRESHOLD from 0.35 to 0.50
- **v1.8.0** — TTL job cleanup, SSRF protection, underscore URL healing, Unicode author detection
- **v1.7.x** — DOI healing, DBLP backend, AJAX polling, parallel processing, Unicode normalization
- **v1.1.4** — Initial release

See git log for detailed commit history.

## Acknowledgments

This project is built using several powerful open-source libraries and APIs:

- **[PyMuPDF (fitz)](https://github.com/pymupdf/PyMuPDF)**: For extracting text and metadata from PDF documents.
- **[Flask](https://flask.palletsprojects.com/)**: To provide the web-based user interface and application routing.
- **[pyalex](https://github.com/jperkel/pyalex)**: Python client for the **[OpenAlex API](https://openalex.org/)**, used for high-speed scholarly work verification.
- **[habanero](https://github.com/sckott/habanero)**: A low-level client for the **[Crossref API](https://www.crossref.org/)**, providing reliable fallback for DOI lookups.
- **[DataCite API](https://support.datacite.org/docs/api)**: Used for verifying Zenodo and other repository-hosted DOIs.
- **[arXiv API](https://arxiv.org/help/api)**: Used for direct verification of pre-print identifiers.
- **[DBLP API](https://dblp.org/)**: Used for verifying computer science conference and journal proceedings not well covered by OpenAlex.
- **[python-dotenv](https://github.com/theskumar/python-dotenv)**: For managing environment variables securely.
- **[Requests](https://requests.readthedocs.io/)**: To handle all API communications.
- **[beautifulsoup4](https://www.beautifulsoup.com/)**: For parsing HTML content during web fallback.
- **[duckduckgo-search (ddgs)](https://pypi.org/project/duckduckgo-search/)**: For performing privacy-respecting web searches without an API key.
