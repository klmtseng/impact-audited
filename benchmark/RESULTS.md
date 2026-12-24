# Benchmark: how often is a code-graph impact answer silently incomplete?

**Question.** When a code-graph tool answers *"what breaks if I change symbol X?"*,
how often does it silently omit a real caller because its indexer failed to parse
the file that caller lives in?

**Setup.** Two widely-used public Python libraries, each indexed fresh:

| Repo | Commit | Non-test `.py` | Lines |
|---|---|---|---|
| psf/requests | `23953c0c875219a715f081cf3de7c149a7629ccf` | 22 | 6,874 |
| ranaroussi/yfinance | `38c73ce33fb1ee77d37a0998c95c06e60356298e` | 50 | 13,715 |

Tools:
- **GitNexus 1.6.3** (`npm i -g gitnexus@1.6.3`) — `gitnexus analyze` then `gitnexus impact <sym>` (blast radius, upstream).
- **codebase-memory-mcp 0.8.1** — `index_repository` then `trace_path`/`search_graph` (fairness reference).
- **grep** — `grep -rnE '\bSYM\s*\(' --include=*.py` minus the definition line = direct-caller ground truth.

Token accounting: `tiktoken` `cl100k_base`, same encoder for every tool.

Reproducibility verified 2026-08-06: `scan_contamination.py` run against both pinned commits
with GitNexus 1.6.3 reproduces the published strict/broad numbers exactly.

Confirmed again on 2026-12-24 with GitNexus 1.6.3. **GitNexus 1.6.4 (published 2026-05-10) and
later do not drop these files**, so Findings 1 and 2 describe 1.6.3 only. 1.6.4 was already
available when the original measurement was made (2026-06). See the update below.

## Finding 1 — the indexer silently drops core files

`gitnexus analyze` emits `scope extraction failed for <file>` warnings and then
continues, excluding those files from the graph. On both repos the dropped files
include the **core** of the library:

| Repo | Files GitNexus 1.6.3 dropped (non-test) |
|---|---|
| requests | `src/requests/models.py`, `src/requests/sessions.py`, `src/requests/utils.py` |
| yfinance | `yfinance/const.py`, `yfinance/scrapers/history.py`, `yfinance/scrapers/quote.py`, `yfinance/utils.py` |

All dropped files are **under** the 512 KB size cap (largest: `history.py`, 167 KB
/ 3,405 lines). They are simply the larger / more complex modules — consistent
with a tree-sitter scope-extraction bug, not a documented size limit. In my
runs, **codebase-memory-mcp indexed every file on both repos** with no such
failures (that is a statement about indexing, not about every answer; this comparison is not automated in `reproduce.sh`).

## Finding 2 — that makes impact answers provably incomplete

For every top-level symbol, we ask: does grep find a **real call site**
(definition lines excluded — `def sym(` / `class sym(` do not count) inside a
file GitNexus's own logs admit it dropped? If yes, that dependency edge cannot
be in the graph. Two tiers, from bulletproof to upper bound:

- **strict** — the symbol is *defined in a file the indexer kept*, but has a
  call site inside a dropped file. The graph contains the node but cannot
  contain that edge → the impact answer is silently incomplete, guaranteed.
- **broad** — any symbol with a call site inside a dropped file, including
  symbols defined in dropped files. There, tool behavior varies (some queries
  still answer, incompletely; some fail loudly), so read it as an upper bound.

| Repo | strict: incomplete / considered | broad: incomplete / considered |
|---|---|---|
| requests | **28 / 56 (50%)** | 63 / 99 (64%) |
| yfinance | **7 / 59 (12%)** | 39 / 99 (39%) |

This attribution needs no assumption about grep precision — it counts only
symbols with call sites in files the tool itself reported failing to parse.

Hand-verified false negatives (the failure you'd actually hit):

- `requests.utils.to_key_val_list` → GitNexus: **risk=LOW, 0 callers**.
  Reality: called in `models.py` and `sessions.py` (library core). Note this
  symbol is *defined* in a dropped file (broad tier) — and the tool still answered
  rather than failing loudly, which is why the broad tier is worth reporting.
- `requests.adapters.HTTPAdapter` → GitNexus omits its use in `sessions.py`.
- `yfinance.utils.camel2title` → GitNexus omits its use in `base.py`.

## Finding 3 — the grep audit is well-calibrated

`impact-audited` flags a symbol only when grep finds a caller the graph tool
missed. It correctly stays **silent** on the 30–55% of symbols with no gap
(e.g. requests `ConnectTimeout`, `HTTPProxyAuth`; yfinance `Analysis`,
`ConfigMgr`) and fires precisely on the affected ones. Cost: a few hundred
tokens per query (grep output + graph output).

## Update 2026-12-24: later versions

The scan above reads the indexer's own log, so it cannot tell a fixed version from one that
merely stopped logging. `compare_answers.py` checks the answers instead: it finds direct callers
with Python's `ast` and counts symbols whose answer omits a caller in another file. The
denominators differ from Finding 2, so the two sets of numbers must not be mixed.

| GitNexus | requests | yfinance | `to_key_val_list` |
|---|---|---|---|
| 1.6.3 | 54 / 89 (2 explicit errors) | 35 / 87 (4 explicit errors) | risk=LOW, 0 callers |
| 1.6.12 | 0 / 89 | 1 / 87 (3 explicit errors) | risk=CRITICAL, 3 direct callers |

- **Remaining omission.** For `yfinance.utils.get_yf_logger`, 1.6.12 omits
  `yfinance/domain/market.py` and labels the answer `epistemic: exact`. That file reaches the
  module through a sibling: `from ..data import utils`. codebase-memory-mcp 0.13.0 omits the same
  caller. `impact-audited` reports it as missing.
- **Truncated pipes.** GitNexus 1.6.12 can cut output at 65,536 bytes when stdout is a pipe, with
  exit code 0. `--graph-format gitnexus` treats this as a backend failure; `compare_answers.py`
  writes to a file to avoid it.
- **Limits.** Same two repos and one language. A caller counts as reported if its file appears at
  any depth, so over-reporting is not measured. codebase-memory-mcp was spot-checked on four
  symbols only.

### Correction

Earlier versions of this file said GitNexus reported "1 caller (`utils.py`)" for
`to_key_val_list`. The correct figure is 0. GitNexus prints the location of the queried symbol,
and `impact-audited` before 0.3.0 counted that location as a caller. The 28/56 and 7/59 figures
do not depend on that parsing and are unchanged.

## Honest limitations

- Two repos, one language, one question type (direct-caller impact). A probe with
  airtight attribution, not an exhaustive benchmark.
- Earlier iterations of this scan counted definition lines as call sites, which
  inflated the headline numbers (requests 70%, yfinance 45%). The current
  two-tier numbers exclude definition lines; the correction is kept here for
  transparency.
- Tool versions GitNexus 1.6.3 / codebase-memory-mcp 0.8.1 (2026-06). The dropped
  files are fixed upstream since 1.6.4 — the transferable result is the *pattern*, not a verdict on a product.
- grep covers direct callers only, not transitive impact and not semantic queries.
- The aggregate percentages are the share of symbols whose impact answer must be
  incomplete; they are not a claim about any single query's severity.

## Supported languages (migrated from README)

The audit scans these extensions:

| Language / source form | Extensions |
|---|---|
| Python | `.py` |
| Rust | `.rs` |
| Go | `.go` |
| TypeScript | `.ts`, `.tsx` |
| JavaScript | `.js`, `.jsx`, `.mjs`, `.cjs` |

For every language it detects textual `symbol(...)` call sites. In `.tsx` and `.jsx`,
it also detects JSX component references such as `<Symbol />`. Full-line comments are
excluded (`#` for Python, `//` for all other languages). Vendored and build directories
(`node_modules`, `target`, `.venv`, etc.) are pruned symmetrically from both the
text-scan baseline and graph-output matching.

## CI usage example (migrated from README)

```yaml
name: dependency-edge-audit
on: [pull_request]

jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: python -m pip install "git+https://github.com/klmtseng/impact-audited.git@main"
      - run: npm install --global gitnexus
      - run: gitnexus analyze "$GITHUB_WORKSPACE" --name ci-repo
      - run: impact-audited my_symbol --path . --graph 'gitnexus impact {sym} -r ci-repo' --json
```

Run one audit command per symbol that your CI policy requires. Version 0.2 does not
choose changed symbols or perform transitive analysis.

### Shell security note

For backward compatibility, `--graph` remains a shell command template and can use
quoting, redirection, or pipelines. The audited symbol is shell-quoted before
substitution, but the template itself is executable code. **Never build `--graph` from
untrusted pull-request content, environment variables, or user input.** Keep the
command in trusted repository or organization CI configuration.

## Reproduce

```bash
bash reproduce.sh          # clones both repos, indexes with GitNexus, runs the scan
```

Requires `gitnexus` (`npm i -g gitnexus@1.6.3`) and `git` on PATH.

To check the answers of any version, index a repo and run:

```bash
python compare_answers.py repos/requests src --graph-repo bench-requests
python compare_answers.py repos/yfinance yfinance --graph-repo bench-yfinance
```
