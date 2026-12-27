# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.14.0] - 2026-12-27

### Added

- `timeout` (seconds, default `180`) on `[provider]` and `[memory]`: caps how long chat and
  embeddings requests may take instead of the previous fixed limit. The `[memory]` value is
  inheritable per collection (`[memory.<name>] timeout`) and stays outside the index
  fingerprint, so retuning it never re-embeds. Invalid values fail at load with a clear error,
  and a timeout error names the endpoint and the seconds waited. New example:
  [`examples/features/timeout.md`](examples/features/timeout.md).

### Fixed

- `[test] text_contains` given as a single string is now one atomic fragment
  (`text_contains = 'feat'` behaves like `['feat']`) instead of being iterated character by
  character; other invalid types fail at load with a clear error. New examples:
  [`examples/features/text-contains.md`](examples/features/text-contains.md) and
  [`examples/features/text-contains-list.md`](examples/features/text-contains-list.md).
- The chat payload only carries parameters the template configured: unset parameters no longer
  go out as `null` and an empty `stop` list is omitted, while explicit zero values still do —
  strict OpenAI-compatible endpoints no longer reject the request over parameters nobody set.
  HTTP errors now show the status and the server response body (truncated) instead of a bare
  urllib traceback. New example:
  [`examples/features/provider-params.md`](examples/features/provider-params.md).

## [1.13.0] - 2026-12-26

### Added

- `search = 'vector' | 'keyword' | 'hybrid'` on `[memory]` / `[memory.<name>]`: `keyword` adds a
  zero-dependency lexical leg (SQLite FTS5, BM25 scoring) that matches exact terms the vector leg
  misses; `hybrid` runs both legs and merges the rankings with reciprocal rank fusion
  (`fusion = 'rrf'`, constant `rrf_k = 60`). The schema bump rebuilds existing indexes
  automatically, and the retrieval knobs stay outside the index fingerprint — retuning never
  re-embeds. New example: [`examples/features/memory-hybrid.md`](examples/features/memory-hybrid.md).
- Memory queries whose embedding dimensionality does not match the stored index are rejected with
  a clear "delete the index and run again" error instead of silently comparing vectors of
  incompatible lengths (the fingerprint covers the model name but not `base_url`).

### Fixed

- FTS5 query builder hardening: English stopwords are filtered out (a query made only of
  stopwords keeps its terms), the input is capped at 4 KiB on a UTF-8 boundary, NUL characters
  fold to spaces, and a non-empty query with no searchable terms at all (CJK/Cyrillic/Greek)
  logs a warning pointing at `search = 'vector'` instead of silently matching nothing.
- `embed_texts` returns embeddings in request order (sorted by the OpenAI `index` field) even
  when the server answers out of order.
- `MemoryStore.reset()` defers the fingerprint write to `insert()`, so a crash between reset and
  insert no longer leaves an orphan fingerprint over an empty index.
- `search()` raises `ValueError` for an unknown mode instead of silently falling back to hybrid.

## [1.12.0] - 2026-12-26

### Added

- RAG retrieval hits now carry 1-indexed file line ranges in the sqlite schema (with a schema
  version in the fingerprint, so old indexes rebuild automatically). `[memory.<name>] citations = true`
  prefixes injected chunks with `[source:start-end]`; the default prompt stays plain and never includes scores.
- `ait memory <name> <db> <query>` queries an existing `[memory]` index without a template, using the
  manifest stored in the index, and prints ranked hits with `#N score=...  source:start-end` plus text;
  missing manifests and stale indexes fail with a clear rebuild hint.
- `--verbose` chunk diagnostics show the source line range and score (`#1 score=... source:start-end`).

## [1.11.0] - 2026-12-26

### Added

- `--print-prompt` flag: renders and prints the final system and user prompts without calling the model provider. `[cmd]` and `[memory]` still run because the rendered prompt depends on them; the AI response, `[out]` rendering and `[test]` checks are skipped. It cannot be combined with `--quiet` or `--test`, and combines with `--verbose` for step-by-step diagnostics.
- `--verbose` now logs the full run diagnostics at `DEBUG` on stderr: raw TOML blocks (per template, including `extends` parents), `[cmd]` raw value, interpolated command, exit code and stdout/stderr, `[memory]` interpolated query and retrieved chunks (rank, score, source and chunk index), and the complete provider payload. `providers.py::build_payload` is extracted from `llamacpp` so `--print-prompt --verbose` can log the payload without calling the provider.

## [1.10.1] - 2026-12-25

### Fixed

- Source distribution builds now use the POSIX pax tar format required by PyPI: `[build-system]` requires `uv_build>=0.13.0,<0.15.0`, so `uv build` selects a `uv_build` backend that uses `tar-codec` instead of an older GNU-style sdist. Wheel contents and runtime behavior are unchanged.

## [1.10.0] - 2026-12-25

### Added

- `[memory.<name>] query` now interpolates `{cmd.*}` placeholders with the same run context as the prompts, alongside `{question}`, `{0}`, positional slots and `:spec` transforms. A command can produce the retrieval query — `examples/explain-docs.md` translates the question to English before embedding, which matters for English-only embedders such as all-MiniLM.
- Shared `[memory]` connection settings through `extends`: a base template can declare the embeddings `base_url`/`model` while children only declare their collections or override the model, and an inherited `[memory]` block with no collection stays inactive. `examples/base.md` carries the connection used by `examples/explain-docs.md` and `examples/features/memory.md`.
- Diagnostics now go to stderr through stdlib `logging` in `LEVEL     module: message` format: skipped-file warnings, per-template errors, fail-fast notices and `[memory]` indexing progress (`indexing <collection>: N file(s), M chunk(s) ... done`). The default level is `INFO`; the new `-v` / `--verbose` flag lowers it to `DEBUG` (for example, logging when an index is already up to date), and `-q` / `--quiet` raises it to `ERROR`; the two flags are mutually exclusive.
- `examples/translate-json.md` (language identification plus English translation as a JSON task example), `examples/explain-docs.md` (RAG over README/docs in two LLM calls) and `examples/features/slots-repr.md` pinning Python format conversions (`!r`, `!s`, `!a`) on run slots (`{question!r}`, `{1[0]!r}`, `{cmd.message!r}`).

## [1.9.0] - 2026-10-23

### Added

- `[cmd]` values interpolate the run slots: `message = 'grep "{question}" notes.txt'` fills `{question}`, `{0}` (the template path) and every positional slot right before the subprocess runs, when the `{cmd.<name>}` placeholder is evaluated. Positional slots, slices and `:spec` transforms work exactly like in prompts — lazy like the `[memory]` collection query, and the usage errors name the site (`unknown placeholder ... in [cmd] message`, `not enough args in [cmd] message: slot {1} requested, got 0 arg(s)`). Interpolation is raw by design (no automatic quoting, documented in the README), and literal shell braces stay escaped (`awk '{{print $2}}'`).
- One shared slot interpolator: `slots.py::interpolate_slots` extracts the machine that was inline in the `[memory]` collection query — `[memory] query` and `[cmd]` values now run the same code path. `command.py::CommandView` receives the run context from the format call itself, so `Template` keeps no per-run state.
- `examples/features/command-path.md` and `examples/features/command-context.txt` demonstrating and pinning directory derivation from the `{0}` template path (`$(dirname "{0}")` to reach sibling data files).
- Repo process: every example now requires a signed-off live `llama-server` run before publishing — syntax bar for `examples/features/*.md`, quality bar for the `examples/*.md` task templates, with the human review made explicit (AGENTS.md).

## [1.8.0] - 2026-10-23

### Added

- `[memory]` template table: template-local retrieval (RAG) with zero new dependencies. The template declares an embeddings endpoint (`base_url` is the full `/v1/embeddings` URL and `model` is required, like `[provider]`; extra payload rides `[memory.extras]`) and one named collection per `[memory.<name>]` table. Each collection fills the `{memory.<name>}` placeholders — lazy like `{cmd.*}` and cached once per run — with the chunks closest to the query, which interpolates the same slots as the prompts (`{question}`, `{0}`, `{1}`, ...) and accepts Smart transforms on the result.
- Notes chunking preserves paragraphs (those that fit share one chunk, joined by a newline); oversized paragraphs fall back to a sliding window with stride `chunk_size - chunk_overlap`. Retrieval returns up to `top_k` chunks (default 4) past the `min_score` filter (default 0.0), capped by the `max_chars` context budget (2048).
- Self-refreshing sqlite index: the `db` file (or one next to the first source when omitted) stores chunk texts and float32 embeddings gated by a sha256 fingerprint of the sources plus the embeddings-relevant parameters (`model`, `chunk_size`, `chunk_overlap`, `extras`). `ait run` itself rebuilds the index when the notes or the setup change — no separate update command — while retrieval-only knobs (`top_k`, `min_score`, `max_chars`) never trigger a re-embed.
- Load-time validation before tokens are spent: embedder `base_url`/`model` are required, unknown `[memory]`/collection keys are rejected, and every collection source must resolve (literal file or glob) at template load.
- `examples/features/memory.md` and `examples/features/memory-notes.txt` demonstrating and pinning the behavior in `test/test_cli.py` (embeddings mocked two-stage in tests), plus the chunk-behavior evidence measured on real notes in the README.

## [1.7.0] - 2026-10-21

### Added

- `run` accepts multiple templates through a glob pattern: matches run in sorted order, files that do not start with the ` ```toml ` configuration block are skipped with a stderr warning inside a batch (a single non-template candidate is a usage error), and `--fail-fast` stops the batch at the first template with a FAIL; the exit code is 1 when any template fails.
- Positional placeholders: `{0}` is the absolute path of the running template and `{1}`, `{2}`, ... are the values passed after it (`{question}` remains the alias of `{1}`). All slots are `Smart` values, so pythonic slices (`{0[1:]}`, `{0[:3]}`) and inline transforms work on the path and on every arg.
- `--` escape in `run`: everything after `--` is verbatim arg data, so values starting with `-` reach the template unchanged.
- `examples/features/args.md` demonstrating the positional placeholders.

### Changed

- `run` flags may now appear before, between and after the positional args (intermixed argument parsing).

### Fixed

- Interpolation problems fail with friendly usage errors instead of raw tracebacks: unknown placeholders, too few args, and `{}` mixed with numbered slots get dedicated messages.

## [1.6.0] - 2026-10-20

### Added

- Contributor documentation: Termux guide overhauled (direct `pip install`, packaged `llama-cpp` via `pkg`, the phone-safe `llama-server` profile with capped threads/context, `llama-bench` recipe), architecture decisions doc and maintainer release routine doc.
- Reference benchmark documentation in `docs/benchmarks.md`: the behavioral capacity ranking of small models plus the hardware curve measured with `llama-bench` on the reference phone, standardized on llama.cpp model identities.
- Runtime floor lowered support matrix: tests now run on Python 3.12, 3.13 and 3.14 in CI (requires-python `>=3.12` shipped in 1.5.0 was already validated).

### Fixed

- CI: the `pip-audit` action failed to bootstrap because uv-managed venvs do not ship `pip`; CI now installs `pip` into the environment before the security audit step.

### Changed

- `AGENTS.md` synced with the new distribution and benchmark workflow rules (TDD exception for `tmp/` utilities, CHANGELOG/tag contract, benchmark data flow).

## [1.5.0] - 2026-10-20

### Added

- MIT license, PyPI metadata and install surface (`uvx`, `pipx`, `pip`, `uv tool install`).
- CI workflow (tests on Python 3.12, 3.13 and 3.14, build check, security audit) and tag-driven release workflow (PyPI publish + GitHub Release with changelog notes).
- Contributor documentation in `docs/`: architecture decisions, Termux guide and release routine.

### Changed

- `requires-python` lowered from `>=3.14` to `>=3.12`.

### Fixed

- `Template.cmd` annotation referenced an undefined `Command` name (only latent on Python 3.14; hard failure on 3.12/3.13).

## [1.4.1] - 2026-10-20

### Added

- New feature examples `output.md` and `transforms.md`, pinned by CLI tests.

## [1.4.0] - 2026-10-20

### Added

- Inline transforms rolled out to `{question}` and `{cmd.field}` interpolation (phase 2).

## [1.3.0] - 2026-10-20

### Added

- Documented the `[out]` engine and added render steps to the conventional-commits simulations.

## [1.2.0] - 2026-10-19

### Added

- Template self-validation with the `[test]` table and the `--test` flag.
- Template inheritance with the `extends` key, plus simulations covering it.

## [1.1.1] - 2026-10-19

### Fixed

- Duplicated field name dropped from check details.

### Changed

- Examples refactored and documented.

## [1.1.0] - 2026-10-18

### Added

- System prompt shown in the run display.

## [1.0.0] - 2026-10-18

### Added

- The TOML configuration block is parsed and removed from the template.
- Optional system prompt delimited by `---` separators, sent to the provider.

## [0.4.0] - 2026-10-18

### Added

- Full provider sampling parameter set (`top_k`, `min_p`, `repeat_penalty`, ...) and `[provider.extras]` for any other fields.

## [0.3.0] - 2026-10-17

### Added

- `-q` / `--quiet` flag to display only the AI response.

### Fixed

- Prompt processing without a `cmd` table.

## [0.2.0] - 2026-10-17

### Added

- `[cmd]` table: templates run shell commands and inject their output into prompts through `{cmd.*}` placeholders.

## [0.1.0] - 2026-10-17

### Added

- First working release: the `ait run` subcommand, prompt interpolation (`{question}`) and the `llamacpp` provider.
