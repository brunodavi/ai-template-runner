# Architecture

This document explains *why* the code is shaped the way it is, for contributors.
The template syntax itself is documented in the [README](../README.md) and pinned
by executable examples in [`examples/features/`](../examples/features/).

## Design principles

1. **Zero runtime dependencies.** The package runs with the standard library only
   (`urllib`, `tomllib`, `subprocess`, `json`, `argparse`). This matters for the
   primary target environment — constrained devices running Termux/llama.cpp —
   where every extra wheel is friction.
2. **Templates are data, not code.** Everything the user can change lives in the
   Markdown+TOML template: configuration, prompts, commands, validation and
   output rendering. The Python code never needs to change to create a new
   workflow; it only needs to change to add a new template *feature*.
3. **Every feature is pinned by an example.** `examples/` files double as
   documentation and as test fixtures — `test/test_cli.py` executes them, so an
   edit that breaks an example breaks the suite.

## Module map

```
src/ai_template_runner/
├── cli.py            # argparse entrypoint: run -q -v -t --print-prompt and memory <name> <db> <query>; ties the pipeline together
├── processor.py      # parse, extends inheritance, interpolation, validation guard
├── command.py        # lazy shell commands behind {cmd.*} placeholders
├── slots.py          # run-slot interpolation shared by [memory] query and [cmd] values
├── memory.py         # the [memory] engine: chunking, embeddings, sqlite index, retrieval
├── output.py         # the [out] engine: rendering, transforms, Smart wrapper
├── checks.py         # the [test] table: response validation
├── providers.py      # HTTP call to an OpenAI-compatible chat endpoint
└── models/
    ├── provider.py   # dataclass of generation parameters
    ├── memory.py     # dataclasses: embedder, collection settings, promoted memory
    └── template.py   # dataclass holding the fully-promoted template state
```

The pipeline in `cli.py` is linear on purpose:

```
process_template(path)      → Template
process_prompt(template)    → interpolated user prompt
process_system_prompt(...)  → interpolated system prompt
llamacpp(provider, ...)     → response JSON
run_checks([test], text)    → PASS/FAIL, stderr, exit code
render_out([out], text)     → stdout
```

`--print-prompt` takes the same path through prompt interpolation (so lazy
`[cmd]`/`[memory]` placeholders run) and then prints the rendered prompts
without calling the chat provider, `run_checks` or `render_out`. It is named
for what it does rather than `--dry-run`, because it executes shell commands
and embedding requests to build the final prompt.

## Decisions worth knowing

### Parsing lives in `processor.py`, not in the dataclasses

`models/provider.py` and `models/template.py` are plain dataclasses/bags of
fields. Validation (e.g. "provider requires `base_url` and `model`", "template
must begin with a ` ```toml ` block", "unclosed block") is centralized in
`processor.py::process_template`/`load_template`, so every error message comes
from one place. The dataclasses do one thing: carry promoted state from parse
time into the render pipeline.

### `extends` resolves lazily with a cycle stack

`load_template` recurses through the `extends` chain before any config is
promoted, passing a `frozenset` of resolved parent paths — a visited-set that
turns circular inheritance into a clean `ValueError` instead of infinite
recursion. Paths resolve relative to the child template file, which is what
makes `examples/features/*.md` relocatable with `extends = '../base.md'`.

Config merge (`merge_configs`) is recursive per table level with child-wins
semantics; prompts fall back to the parent only when the child prompt is empty.
This asymmetry (values merge, empty strings fall back) is what makes "question
specializations" possible: one `base.md` prompt chain, many one-line children.
The same inheritance carries shared connections: `base.md` can declare
`[provider]` and `[memory]` `base_url`/`model` defaults, children only override
the model or add collections, and an inherited `[memory]` with no collection
stays inactive instead of requiring memory on every template.

### `[[out.<method>]]` headers are numbered before parsing

`tomllib` groups array-of-tables by key and loses cross-key document order, but
`[out]` transform steps *must* run in the order they are written. `processor.py`
calls `output.py::number_out_headers` before `tomllib.loads`, giving each
`[[out.replace]]`-style header a unique `-1`, `-2`, ... suffix; `build_out`
strips the suffix and rebuilds an ordered steps list. The suffix pattern is
chosen so numbering is idempotent (never applied twice).

### `Smart` is the transform boundary

`output.py::Smart` subclasses `str` so that field transforms ride the existing
`str.format` machinery instead of a bespoke mini-language:

- `__getitem__` maps `'1:'`-style keys from `{field[1:]}` to a real `slice`.
- `__format__` maps `{field:replace:a:b}` to one `apply_op` step.

The `{cmd.*}` values are also `Smart`, but lazy: `command.py` builds the
subprocess result only when a field of the command is *actually used* in an
interpolation. This is also why `{question}`-style transforms work everywhere —
they are the same wrapper, not special cases.

### One slot interpolator for every non-prompt text

Prompts have their own `processor.interpolate` (they also resolve `{cmd.*}`
and `{memory.*}`); every other text that carries run slots going through
`slots.py::interpolate_slots` — the `[memory]` collection query (since 1.8.0)
and the `[cmd]` values (since 1.9.0). The `[cmd]` interpolation is raw by
design: the author words the quoting (`grep "{question}" notes.txt`), with the
injection risk documented in the README against any convenience of automatic
quoting. `command.py::CommandView` receives the run context from the format
call itself, so the `Template` keeps no per-run state.

### Transforms and checks never share a namespace

Attribute access on `Rec` (JSON fields) and on `Command` is data-only: a field
called `count` must not resolve to `str.count`. That is enforced by wrapping in
`Rec`/`Smart` rather than by name sanitization, and pinned by tests
(`test/test_output.py`, `test/test_command.py`).

### `[test]` fails, never raises

`checks.py::run_checks` converts every kind of bad input (invalid JSON, missing
fields, invalid regex) into a `FAIL CheckResult` with a detail string instead of
throwing. The exit-code contract lives in `cli.py`: stdout stays clean for
pipes, PASS/FAIL goes to stderr, exit `1` on any failure — so templates are
safe to use as build steps.

### Diagnostics go to stderr via the stdlib logger

`cli.py::_configure_logging` attaches a single `StreamHandler(sys.stderr)`
to the package logger on every `cli()` call, formats one line as
`%(levelname)-8s %(name)s: %(message)s` (no timestamp), and picks the level:
default `INFO`, `--quiet` -> `ERROR`, `--verbose` -> `DEBUG` (the two flags are
mutually exclusive). Modules log with `logging.getLogger(__name__)`; the
handler is rebuilt per call so tests that redirect stderr capture the lines
and repeated runs never duplicate handlers. Useful output stays raw: prompts,
response and summary on stdout, PASS/FAIL and usage errors on stderr. Default
logs never carry prompt or response content. A rebuilt `[memory]` index logs
`indexing <collection>: N file(s), M chunk(s) ... done` at INFO; an up-to-date
index logs at DEBUG only. `--verbose` opts into DEBUG diagnostics: raw TOML,
`[cmd]` raw/interpolated command plus exit code and stdout/stderr,
`[memory]` query and retrieved chunks (score/source/line range), and the provider
payload. `--print-prompt` reuses those diagnostics with `--verbose` while
skipping the chat request; it is rejected with `--quiet` and `--test`.

### One provider, one URL

`providers.py::llamacpp` posts an OpenAI-ish chat payload to any endpoint
llama.cpp/Ollama/LM Studio serve. llama.cpp-only sampling options travel in
`[provider.extras]`, which avoids a growing zoo of first-class fields while
keeping the common parameters explicit.

### `[memory]` is a template-local RAG, gated by a fingerprint

`memory.py` mirrors the `{cmd.*}` design: collections become lazy lookups that
run only when a placeholder is interpolated, return `Smart` values, and the
per-run session (`session()`) caches a collection so the system and user
prompts share one retrieval. The engine is stdlib-only — embedding requests go
through `providers.post_json`, cosine similarity is plain math and the index
is sqlite3 — so the zero-dependency constraint survives.

Three decisions matter:

- **Retrieval returns structured hits; rendering is separate.** `memory.py::search_hits`
  ranks, filters and budgets `RetrievalHit` values (`score`, `source`, `idx`,
  `line_start`, `line_end`, `text`). `render_context` produces the prompt context
  (plain by default, `citations = true` prefixes `[source:line-line]`, never the
  score), while `--verbose` and `ait memory` use `format_hits` for the same score,
  source, line range and text. New search strategies only need to produce the same
  ranked hit list.
- **The index rebuilds itself by fingerprint, not by command.** The sqlite
  file stores a sha256 of the sorted source bytes plus a canonical JSON of the
  parameters that shape embeddings (`model`, `chunk_size`, `chunk_overlap`,
  `extras`) and the schema version. A run whose fingerprint misses (new notes,
  edited notes, changed chunking, different embedding model or schema) re-embeds
  everything; a hit skips straight to the query embedding. Retrieval-only
  settings (`top_k`, `min_score`, `max_chars`, `batch_size`, `citations`)
  deliberately stay out of it. Every run also refreshes a `manifest` in the
  `meta` table (embedder connection, collection settings, source files and the
  template root); `ait memory <name> <db> <query>` reads that manifest to run the
  same retrieval without a template and errors clearly when the manifest is
  missing or the sources/parameters changed.
- **Bad memory configs fail at load time, before tokens are spent.**
  `processor.py::process_template` promotes `[memory]` (required embedder
  same way as `[provider]`, at least one collection, no unknown keys) and
  resolves every collection source eagerly, so a missing data file is a
  clear naming error on stderr instead of a half-rendered prompt.

## Testing conventions

- `uv run python -m unittest` from the repository root (imports of
  `src.ai_template_runner.*` and `test.helpers` resolve only from there).
- Runtime floor is Python 3.12 and CI enforces it on 3.12/3.13/3.14.
- Template behavior goes into `examples/features/*` + `test/test_cli.py`;
  unit-level edge cases go into the matching `test/test_*.py`.
- Support for Python versions with eager annotation evaluation clarified an
  existing rule: every annotation in `models/` must be importable (see
  `TestTemplateAnnotations`), not just lazy-compatible.
