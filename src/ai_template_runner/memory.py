"""The [memory] table: template-local RAG backed by notes files and embeddings.

The template declares an embeddings endpoint ([memory] base_url/model, like
[provider]) and one named collection per table ([memory.notes]), each with a
query, a data source and retrieval parameters. Retrieval is lazy behind the
{memory.<name>} placeholders: the notes are chunked (paragraph-preserving),
embedded through the OpenAI-style /v1/embeddings endpoint and cached in a
sqlite3 index gated by a fingerprint of the sources plus the chunking/model
parameters, so the index rebuilds itself only when the notes or the setup
change.
"""

from glob import glob
from array import array
from dataclasses import asdict
from hashlib import sha256
from json import dumps as json_dumps, loads as json_loads
import logging
import math
from pathlib import Path
import re
import sqlite3
import unicodedata

from . import providers
from .command import CommandView
from .output import Smart
from .slots import interpolate_slots
from .models.memory import (
    Memory,
    MemoryCollection,
    MemoryEmbedder,
    RetrievalHit,
)

CHUNK_JOIN = '\n'
CONTEXT_JOIN = '\n\n'

logger = logging.getLogger(__name__)


def chunk_spans(
        text: str,
        chunk_size: int = 1024,
        chunk_overlap: int = 128,
    ) -> list[tuple[str, int, int]]:
    """Split text into (chunk, first_line, last_line) triples.

    Paragraphs (blank-line separated) stay whole whenever they fit in a
    chunk; oversized pieces are cut with a sliding window whose stride is
    chunk_size - chunk_overlap, so the cut carries `chunk_overlap` shared
    characters between consecutive windows. The line interval is the 1-indexed
    range from the first to the last paragraph in the chunk (windowed cuts
    keep their paragraph's range, as accepted by the citations issue).
    """
    if chunk_size <= 0:
        raise ValueError('[memory] chunk_size must be a positive integer')

    if chunk_overlap >= chunk_size:
        raise ValueError('[memory] chunk_overlap must be smaller than chunk_size')

    step = chunk_size - chunk_overlap
    paragraphs = []
    cursor = 0
    separators = list(re.finditer(r'\n\s*\n', text)) + [None]

    for separator in separators:
        end = separator.start() if separator else len(text)
        raw = text[cursor:end]
        paragraph = raw.strip()

        if paragraph:
            lead = len(raw) - len(raw.lstrip())
            start_offset = cursor + lead
            end_offset = start_offset + len(paragraph) - 1
            line_start = text.count('\n', 0, start_offset) + 1
            line_end = text.count('\n', 0, end_offset) + 1
            paragraphs.append((paragraph, line_start, line_end))

        cursor = separator.end() if separator else len(text)

    pieces = []
    for paragraph, line_start, line_end in paragraphs:
        if len(paragraph) <= chunk_size:
            pieces.append((paragraph, line_start, line_end))
        else:
            pieces.extend(
                (paragraph[index:index + chunk_size], line_start, line_end)
                for index in range(0, len(paragraph), step)
            )

    chunks = []
    buffer = ''
    start_line = end_line = 0
    for piece, piece_start, piece_end in pieces:
        if buffer and len(buffer) + 1 + len(piece) > chunk_size:
            chunks.append((buffer, start_line, end_line))
            buffer = ''

        if buffer:
            buffer += CHUNK_JOIN + piece
            end_line = piece_end
        else:
            buffer = piece
            start_line = piece_start
            end_line = piece_end

    if buffer:
        chunks.append((buffer, start_line, end_line))

    return chunks


def chunk_text(
        text: str,
        chunk_size: int = 1024,
        chunk_overlap: int = 128,
    ) -> list[str]:
    """Split text into chunks; see chunk_spans for the line reporting."""
    return [
        chunk
        for chunk, _, _ in chunk_spans(text, chunk_size, chunk_overlap)
    ]


def cosine(a: list[float], b: list[float]) -> float:
    """Cosine similarity with the zero-vector convention of 0.0."""
    magnitude_a = math.sqrt(math.fsum(value * value for value in a))
    magnitude_b = math.sqrt(math.fsum(value * value for value in b))

    if not magnitude_a or not magnitude_b:
        return 0.0

    return math.fsum(
        value_a * value_b for value_a, value_b in zip(a, b)
    ) / (magnitude_a * magnitude_b)


def pack_vector(vector: list[float]) -> bytes:
    """Compact float32 encoding for the embeddings stored in the index."""
    return array('f', vector).tobytes()


def unpack_vector(blob: bytes) -> list[float]:
    values = array('f')
    values.frombytes(blob)
    return values.tolist()


SCHEMA_VERSION = 3


def fingerprint(paths: list[Path], params: dict) -> str:
    """Hash of the sources and of the settings that shape the index.

    Sorted file names plus their bytes, then the canonical JSON of the
    params: any change to the notes or to the chunking/model setup flips
    the fingerprint and triggers a rebuild.
    """
    digest = sha256()

    for path in sorted(paths, key=str):
        digest.update(str(path).encode())
        digest.update(b'\0')
        digest.update(path.read_bytes())
        digest.update(b'\0')

    digest.update(json_dumps(params, sort_keys=True, default=str).encode())

    return digest.hexdigest()


def fingerprint_params(collection: MemoryCollection, embedder: MemoryEmbedder) -> dict:
    """The parameters that decide whether the index must be rebuilt.

    Retrieval-only settings (top_k, min_score, max_chars, batch_size,
    search, fusion, rrf_k, timeout) are deliberately absent: they do not
    require re-embedding anything.
    """
    return {
        'schema': SCHEMA_VERSION,
        'model': embedder.model,
        'extras': embedder.extras,
        'chunk_size': collection.chunk_size,
        'chunk_overlap': collection.chunk_overlap,
    }


def display_source(source: str, root: Path | None = None) -> str:
    """Show a stored source path relative to the template directory."""
    if root is not None:
        try:
            return str(Path(source).resolve().relative_to(Path(root).resolve()))
        except ValueError:
            pass

    return source


def format_hits(
        hits: list[RetrievalHit],
        root: Path | None = None,
    ) -> str:
    """Human-facing render of ranked hits: score, citation and chunk text."""
    blocks = []
    for rank, hit in enumerate(hits, 1):
        source = display_source(hit.source, root)
        blocks.append(
            f'#{rank} score={hit.score:.3f}  '
            f'{source}:{hit.line_start}-{hit.line_end}\n{hit.text}'
        )

    return CONTEXT_JOIN.join(blocks)


def render_context(
        hits: list[RetrievalHit],
        collection: MemoryCollection,
        root: Path | None = None,
    ) -> str:
    """Render retrieved hits into the prompt context.

    Plain text by default; citations = true prefixes each chunk with its
    [source:line-line] marker (never the score).
    """
    if not collection.citations:
        return CONTEXT_JOIN.join(hit.text for hit in hits)

    return CONTEXT_JOIN.join(
        f'[{display_source(hit.source, root)}:'
        f'{hit.line_start}-{hit.line_end}]\n{hit.text}'
        for hit in hits
    )


class MemoryStore:
    """sqlite3 index of chunk texts and their embeddings.

    matches() reads the stored fingerprint without creating the file;
    reset() unlinks first so a corrupted database cannot block the rebuild;
    rows keep their float32 vectors as blobs, and a parallel FTS5 table
    (chunks_fts) mirrors the chunk texts for the keyword/hybrid search
    modes.
    """

    def __init__(self, path: Path):
        self.path = Path(path)
        self._connection = None
        self._pending_fingerprint: str | None = None

    def _connect(self):
        if self._connection is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._connection = sqlite3.connect(self.path)
        return self._connection

    def close(self) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

    def matches(self, fingerprint: str) -> bool:
        return self.get_meta('fingerprint') == fingerprint

    def get_meta(self, key: str) -> str | None:
        if not self.path.is_file():
            return None

        try:
            row = self._connect().execute(
                'SELECT value FROM meta WHERE key = ?',
                (key,),
            ).fetchone()
        except sqlite3.DatabaseError:
            return None

        return row[0] if row else None

    def set_meta(self, key: str, value: str) -> None:
        connection = self._connect()
        connection.execute(
            'INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)',
            (key, value),
        )
        connection.commit()

    def reset(self, fingerprint: str) -> None:
        if self._connection is not None:
            self._connection.close()
            self._connection = None

        self.path.unlink(missing_ok=True)

        connection = self._connect()
        connection.executescript('''
            DROP TABLE IF EXISTS meta;
            DROP TABLE IF EXISTS chunks;
            DROP TABLE IF EXISTS chunks_fts;
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE chunks (
                source TEXT,
                idx INT,
                text TEXT,
                line_start INT,
                line_end INT,
                embedding BLOB
            );
            CREATE VIRTUAL TABLE chunks_fts USING fts5(
                text,
                source UNINDEXED,
                idx UNINDEXED,
                line_start UNINDEXED,
                line_end UNINDEXED,
                tokenize = 'unicode61 remove_diacritics 2'
            );
        ''')
        # Fingerprint is deferred: insert() commits it together with the
        # rows so a crash between reset() and insert() leaves no orphan
        # fingerprint (issue #18 item 3).
        self._pending_fingerprint = fingerprint

    def insert(
            self,
            rows: list[tuple[str, int, str, int, int, list[float]]],
        ) -> None:
        connection = self._connect()
        connection.executemany(
            'INSERT INTO chunks '
            '(source, idx, text, line_start, line_end, embedding) '
            'VALUES (?, ?, ?, ?, ?, ?)',
            [
                (source, idx, text, line_start, line_end, pack_vector(vector))
                for source, idx, text, line_start, line_end, vector in rows
            ],
        )
        connection.executemany(
            'INSERT INTO chunks_fts (text, source, idx, line_start, line_end) '
            'VALUES (?, ?, ?, ?, ?)',
            [
                (text, source, idx, line_start, line_end)
                for source, idx, text, line_start, line_end, _ in rows
            ],
        )
        # Commit the deferred fingerprint together with the rows so the
        # index is atomic: either both land or neither does (issue #18 item 3).
        if self._pending_fingerprint is not None:
            connection.execute(
                'INSERT INTO meta (key, value) VALUES (?, ?)',
                ('fingerprint', self._pending_fingerprint),
            )
            self._pending_fingerprint = None
        connection.commit()

    def keyword(self, query: str) -> list[tuple]:
        """FTS5 keyword rows, best match first (bm25 is negative)."""
        return self._connect().execute(
            'SELECT source, idx, text, line_start, line_end, '
            'bm25(chunks_fts) AS rank '
            'FROM chunks_fts WHERE chunks_fts MATCH ? '
            'ORDER BY bm25(chunks_fts) ASC, source, idx',
            (query,),
        ).fetchall()

    def all(self) -> list[tuple[str, int, str, int, int, list[float]]]:
        rows = self._connect().execute(
            'SELECT source, idx, text, line_start, line_end, embedding '
            'FROM chunks ORDER BY source, idx'
        ).fetchall()

        return [
            (
                source,
                idx,
                text,
                line_start,
                line_end,
                unpack_vector(blob),
            )
            for source, idx, text, line_start, line_end, blob in rows
        ]


SETTING_KEYS = (
    'source',
    'db',
    'query',
    'chunk_size',
    'chunk_overlap',
    'batch_size',
    'top_k',
    'max_chars',
    'min_score',
    'citations',
    'search',
    'fusion',
    'rrf_k',
    'timeout',
)

MEMORY_KEYS = set(SETTING_KEYS) | {'base_url', 'model', 'extras'}

INTEGER_KEYS = (
    'chunk_size',
    'chunk_overlap',
    'batch_size',
    'top_k',
    'max_chars',
    'rrf_k',
    'timeout',
)


def build_memory(raw) -> Memory | None:
    """Promote the parsed [memory] table into a Memory, validating as we go.

    Any dict value other than [memory.extras] is a collection table;
    [memory] settings act as defaults that every collection may override.
    Returns None when the template has no [memory] table at all.
    """
    if raw is None:
        return None

    if not isinstance(raw, dict):
        raise ValueError('[memory] must be a table')

    embedder = MemoryEmbedder(
        base_url=raw.get('base_url') or '',
        model=raw.get('model') or '',
    )
    extras = raw.get('extras')

    if extras is not None and not isinstance(extras, dict):
        raise ValueError('[memory] extras must be a table')

    embedder.extras = dict(extras or {})

    if not embedder.base_url or not embedder.model:
        raise ValueError(
            "Memory requires 'base_url' and 'model', like [provider] "
            '(base_url is the full /v1/embeddings endpoint)'
        )

    # settings are scalars; every other dict value is a collection table
    collections = {}
    unknown = []
    for key, value in raw.items():
        if key in MEMORY_KEYS:
            if isinstance(value, dict) and key != 'extras':
                raise ValueError(
                    f'[memory.{key}] is a setting name; collection tables '
                    'cannot use it'
                )
            continue

        if isinstance(value, dict):
            collections[key] = value
        else:
            unknown.append(key)

    if unknown:
        raise ValueError(f'[memory] unknown key(s): {sorted(unknown)}')

    defaults = {key: raw[key] for key in SETTING_KEYS if key in raw}

    for name, table in collections.items():
        unknown = set(table) - set(SETTING_KEYS)
        if unknown:
            raise ValueError(
                f'[memory.{name}] unknown key(s): {sorted(unknown)}'
            )

        merged = {key: defaults[key] for key in SETTING_KEYS if key in defaults}
        merged.update(table)
        _validate_collection(name, merged)
        collections[name] = MemoryCollection(name=name, **merged)

    if not collections:
        raise ValueError(
            '[memory] declares no collection; add one like [memory.notes]'
        )

    return Memory(embedder=embedder, collections=collections)


def _validate_collection(name: str, values: dict) -> None:
    """Type-check the scalar settings of one collection, per table level."""
    for key in INTEGER_KEYS:
        if key in values:
            value = values[key]
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(
                    f'[memory.{name}] {key} must be a positive integer, got {value!r}'
                )

    if 'min_score' in values:
        value = values['min_score']
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(
                f'[memory.{name}] min_score must be a number, got {value!r}'
            )

    if 'citations' in values and not isinstance(values['citations'], bool):
        raise ValueError(
            f'[memory.{name}] citations must be true or false, '
            f'got {values["citations"]!r}'
        )

    for key in ('query', 'source', 'db'):
        if key in values and not isinstance(values[key], str):
            raise ValueError(
                f'[memory.{name}] {key} must be a string, got {values[key]!r}'
            )

    if 'search' in values:
        value = values['search']
        if value not in ('vector', 'keyword', 'hybrid'):
            raise ValueError(
                f'[memory.{name}] search must be one of '
                f'\'vector\', \'keyword\' or \'hybrid\', got {value!r}'
            )

    if 'fusion' in values:
        value = values['fusion']
        if value != 'rrf':
            raise ValueError(
                f'[memory.{name}] fusion must be \'rrf\', got {value!r}'
            )

    if values.get('chunk_overlap', 0) >= values.get('chunk_size', 1):
        raise ValueError(
            f'[memory.{name}] chunk_overlap must be smaller than chunk_size'
        )


def resolve_sources(
        collection: MemoryCollection,
        template_path: Path,
    ) -> list[Path]:
    """Resolve the collection sources, relative to the template file.

    A literal existing path resolves directly; anything with glob
    characters matches recursively relative to the template directory.
    Missing data must fail at load time, before any tokens are spent.
    """
    root = Path(template_path).parent
    pattern = collection.source

    if not pattern:
        raise ValueError(
            f'[memory.{collection.name}] needs a source '
            '(add source = "notes/notes.md")'
        )

    base = root / pattern

    if base.is_file():
        sources = [base]
    elif any(char in pattern for char in '*?['):
        # os.scandir does not guarantee order: sort the matches so the
        # chunk order (and the tie-breaks) stay deterministic per glob
        sources = sorted(
            (Path(match) for match in glob(str(base), recursive=True)),
            key=str,
        )
    else:
        sources = []

    if not sources:
        raise ValueError(
            f'[memory.{collection.name}] source not found: {pattern}'
        )

    return [source.resolve() for source in sources]


def resolve_db(
        collection: MemoryCollection,
        sources: list[Path],
        template_path: Path,
    ) -> Path:
    """Locate the collection index: explicit db, or next to the first source."""
    if collection.db:
        db = Path(template_path).parent / collection.db
    else:
        db = sources[0].with_suffix('.db')

    db = db.resolve()
    db.parent.mkdir(parents=True, exist_ok=True)

    return db


def embed_texts(
        embedder: MemoryEmbedder,
        texts: list[str],
        batch_size: int = 16,
        timeout: int = 180,
    ) -> list[list[float]]:
    """Embed every text through the OpenAI-style /v1/embeddings endpoint."""
    vectors = []

    for start in range(0, len(texts), max(1, batch_size)):
        batch = texts[start:start + batch_size]
        response = providers.post_json(
            embedder.base_url,
            {
                'model': embedder.model,
                'input': batch,
                **embedder.extras,
            },
            timeout=timeout,
        )

        data = response.get('data') if isinstance(response, dict) else None

        if not isinstance(data, list) or len(data) != len(batch):
            found = len(data) if isinstance(data, list) else 'no data'
            raise ValueError(
                'memory embeddings response does not match the input: '
                f'expected {len(batch)} embedding(s), got {found}'
            )

        # Honour the `index` field when every item carries it (OpenAI spec
        # guarantees items have `index`); otherwise fall back to response
        # order for backwards compatibility with servers that omit it.
        if data and all('index' in item for item in data):
            data = sorted(data, key=lambda item: item['index'])

        vectors.extend(list(item['embedding']) for item in data)

    return vectors


# High-document-frequency function words: they carry no retrieval signal but
# dominate BM25 through term frequency (a chunk with five "the"s beating the
# chunk whose CONTENT was the answer — ai-memory's production bug #953).
# Same list ai-memory ships as DEFAULT_STOPWORDS; stdlib-only and fixed for
# now (a configurable [memory.stopwords] table is future scope).
STOPWORDS = frozenset("""
    a an and are as at be been but by can could did do does for from had has
    have how i if in is it its me my of on or our she should so that the their
    them they this to was we were what when where which who why will with would
    you your
""".split())

# FTS5's parser is superlinear in the expression it is handed; search text is
# a phrase, not a document, so anything past 4 KiB is dropped before parsing.
MAX_FTS_QUERY_BYTES = 4096


def fts_query(text: str) -> str:
    """Deterministic FTS5 MATCH string for a free-text query.

    Lowercases, folds diacritics (the index tokenizer does the same with
    `remove_diacritics 2`), keeps alphanumeric runs whole (`v1`, `v12`),
    drops duplicates and function words, and quotes every term — raw
    punctuation would be FTS5 syntax. A query that is ONLY stopwords keeps
    all its terms (literal beats empty). Returns '' when there is nothing
    to search for, so the keyword leg is skipped instead of raising on an
    empty MATCH.
    """
    # Bound untrusted text first: cut on a UTF-8 boundary (a code point
    # split by the cut is dropped) and fold NUL to a space, so it never
    # reaches the parser inside a quoted term as an unterminated C string.
    text = text.encode('utf-8')[:MAX_FTS_QUERY_BYTES].decode(
        'utf-8', errors='ignore',
    ).replace('\x00', ' ')

    folded = unicodedata.normalize('NFD', text.lower())
    stripped = ''.join(
        char for char in folded if unicodedata.category(char) != 'Mn'
    )

    seen = set()
    terms = []
    kept = []
    for term in re.findall(r'[a-z0-9]+', stripped):
        if term in seen:
            continue
        seen.add(term)
        terms.append(term)
        if term not in STOPWORDS:
            kept.append(term)

    # A query that is ONLY stopwords keeps them all: the user's literal
    # terms beat an empty MATCH.
    terms = kept or terms

    return ' OR '.join(f'"{term}"' for term in terms)


def vector_ranking(
        store: MemoryStore,
        query_vector: list[float],
        collection: MemoryCollection,
    ) -> list[RetrievalHit]:
    """Every stored chunk scored by cosine, best first, min_score applied."""
    scored = []
    for source, idx, text, line_start, line_end, vector in store.all():
        if len(vector) != len(query_vector):
            raise ValueError(
                f'[memory.{collection.name}] {store.path} holds '
                f'{len(vector)}-dim vectors but this query is '
                f'{len(query_vector)}-dim — the embedding model or '
                f'endpoint changed; delete the index and run again to '
                f'rebuild it'
            )
        score = cosine(query_vector, vector)
        if score >= collection.min_score:
            scored.append(
                RetrievalHit(score, source, idx, line_start, line_end, text)
            )

    scored.sort(key=lambda hit: (-hit.score, hit.source, hit.idx))
    return scored


def keyword_ranking(
        store: MemoryStore,
        query_text: str,
        collection: MemoryCollection,
    ) -> list[RetrievalHit]:
    """BM25 ranking of the chunks that match the query terms.

    bm25() is negative (more negative = better), so the rows come back
    best-first; the hit score is negated to keep the everywhere-else
    "higher is better" convention.
    """
    query = fts_query(query_text)
    if not query:
        if query_text.strip():
            # Only [a-z0-9] runs survive the fold, so CJK/Cyrillic/Greek
            # queries extract nothing and the keyword leg would silently
            # match nothing (issue #18 item 6). Warn with the way out.
            logger.warning(
                '[memory.%s] query %r has no searchable terms: keyword '
                'search only matches [a-z0-9] words after folding '
                'diacritics, so non-Latin scripts match nothing — use '
                'search = "vector" for those texts',
                collection.name,
                query_text,
            )
        return []

    return [
        RetrievalHit(-rank, source, idx, line_start, line_end, text)
        for source, idx, text, line_start, line_end, rank
        in store.keyword(query)
    ]


def fuse_rankings(
        rankings: list[list[RetrievalHit]],
        rrf_k: int = 60,
    ) -> list[RetrievalHit]:
    """Reciprocal rank fusion: score = sum of 1 / (rrf_k + rank).

    Ranks start at 1 and chunks are fused by identity (source, idx);
    a chunk missing from a ranking simply does not earn that leg's
    contribution. Ties break by (source, idx) like every other ranking.
    """
    scores: dict[tuple[str, int], float] = {}
    hits: dict[tuple[str, int], RetrievalHit] = {}

    for ranking in rankings:
        for rank, hit in enumerate(ranking, 1):
            key = (hit.source, hit.idx)
            scores[key] = scores.get(key, 0.0) + 1.0 / (rrf_k + rank)
            hits.setdefault(key, hit)

    fused = [
        RetrievalHit(
            scores[key],
            hit.source,
            hit.idx,
            hit.line_start,
            hit.line_end,
            hit.text,
        )
        for key, hit in hits.items()
    ]

    fused.sort(key=lambda hit: (-hit.score, hit.source, hit.idx))
    return fused


def apply_budget(
        hits: list[RetrievalHit],
        collection: MemoryCollection,
    ) -> list[RetrievalHit]:
    """Cut the ranked hits to top_k, then to the max_chars context budget."""
    hits = hits[:collection.top_k]

    budgeted = []
    total = 0
    for hit in hits:
        separation = len(CONTEXT_JOIN) if budgeted else 0
        if budgeted and total + separation + len(hit.text) > collection.max_chars:
            break

        budgeted.append(hit)
        total += separation + len(hit.text)

    return budgeted


def search(
        store: MemoryStore,
        query_vector: list[float],
        query_text: str,
        collection: MemoryCollection,
    ) -> list[RetrievalHit]:
    """Dispatch the retrieval mode declared by the collection.

    'vector' scores chunks by cosine; 'keyword' ranks them with FTS5
    BM25; 'hybrid' fuses both rankings with RRF. top_k and max_chars
    apply to the final list; min_score only filters the vector leg.
    """
    if collection.search == 'vector':
        return apply_budget(
            vector_ranking(store, query_vector, collection),
            collection,
        )

    if collection.search == 'keyword':
        return apply_budget(
            keyword_ranking(store, query_text, collection),
            collection,
        )

    if collection.search == 'hybrid':
        return apply_budget(
            fuse_rankings(
                [
                    vector_ranking(store, query_vector, collection),
                    keyword_ranking(store, query_text, collection),
                ],
                collection.rrf_k,
            ),
            collection,
        )

    raise ValueError(
        f'[memory.{collection.name}] unknown search mode: {collection.search!r} '
        f'(expected: vector, keyword, hybrid)'
    )


def search_hits(
        store: MemoryStore,
        query_vector: list[float],
        collection: MemoryCollection,
    ) -> list[RetrievalHit]:
    """Rank, filter and budget the stored chunks into retrieval hits."""
    return apply_budget(
        vector_ranking(store, query_vector, collection),
        collection,
    )


def build_manifest(
        collection: MemoryCollection,
        embedder: MemoryEmbedder,
        template_path: Path | None,
        sources: list[Path],
    ) -> dict:
    """Metadata the standalone `ait memory` command needs from a run."""
    root = Path(template_path).resolve().parent if template_path else None
    return {
        'schema': SCHEMA_VERSION,
        'root': str(root) if root is not None else None,
        'embedder': asdict(embedder),
        'collection': asdict(collection),
        'files': [str(path) for path in sources],
    }


def load_manifest(store: MemoryStore) -> dict | None:
    raw = store.get_meta('manifest')
    if not raw:
        return None

    try:
        manifest = json_loads(raw)
    except ValueError:
        return None

    return manifest if isinstance(manifest, dict) else None


def query_index(
        db_path: Path,
        name: str,
        query_text: str,
    ) -> tuple[list[RetrievalHit], Path | None]:
    """Query an existing index the same way {memory.<name>} does."""
    db_path = Path(db_path)

    if not db_path.is_file():
        raise ValueError(f'memory index not found: {db_path}')

    store = MemoryStore(db_path)

    try:
        manifest = load_manifest(store)

        if manifest is None:
            raise ValueError(
                f'memory index has no manifest: {db_path} '
                '(run the template that builds it to reindex)'
            )

        if manifest.get('schema') != SCHEMA_VERSION:
            raise ValueError(
                f'memory index schema is outdated: {db_path} '
                '(run the template that builds it to reindex)'
            )

        stored = manifest.get('collection') or {}

        if stored.get('name') != name:
            raise ValueError(
                f'unknown memory collection "{name}" in {db_path} '
                f'(index has "{stored.get("name")}")'
            )

        collection = MemoryCollection(**stored)
        embedder = MemoryEmbedder(**manifest['embedder'])
        files = [Path(path) for path in manifest.get('files', [])]
        missing = [path for path in files if not path.is_file()]

        if missing:
            raise ValueError(
                f'memory index is stale: source not found: {missing[0]} '
                '(run the template that builds it to rebuild)'
            )

        reference = fingerprint(files, fingerprint_params(collection, embedder))

        if not store.matches(reference):
            raise ValueError(
                f'memory index is out of date for "{name}": sources or '
                'index parameters changed (run the template that builds it '
                'to rebuild)'
            )

        query_vector = embed_texts(
            embedder, [query_text], timeout=collection.timeout,
        )[0]
        hits = search(store, query_vector, query_text, collection)
        root = manifest.get('root')

        return hits, Path(root) if root else None
    finally:
        store.close()


class MemorySession:
    """Lazy retriever behind {memory.<name>} placeholders, cached per run.

    Built once per template run by session(); the collection query is
    interpolated with the same slots the prompts get ({question}, {0},
    {1}...) before the embedding request, and results are Smart values so
    the :spec transforms and [slice] work as anywhere else.
    """

    def __init__(self, memory: Memory, question, args, template_path, cmd=None):
        self._memory = memory
        self._question = question
        self._args = list(args or [])
        self._template_path = (
            Path(template_path).resolve() if template_path is not None else None
        )
        self._command = cmd
        self._cache: dict[str, Smart] = {}

    def __getattr__(self, name: str) -> Smart:
        if name.startswith('_'):
            raise AttributeError(name)

        if name not in self._cache:
            collection = self._memory.collections.get(name)
            if collection is None:
                available = ', '.join(self._memory.collections)
                raise ValueError(
                    f'usage error: unknown memory collection "{name}" '
                    f'(available: {available})'
                )

            self._cache[name] = Smart(self._retrieve(collection))

        return self._cache[name]

    def _retrieve(self, collection: MemoryCollection) -> str:
        sources = resolve_sources(collection, self._template_path)
        store = MemoryStore(resolve_db(collection, sources, self._template_path))
        reference = fingerprint(
            sources,
            fingerprint_params(collection, self._memory.embedder),
        )
        root = self._template_path.parent if self._template_path else None

        try:
            if not store.matches(reference):
                rows = []
                for source in sources:
                    for idx, (piece, line_start, line_end) in enumerate(
                        chunk_spans(
                            source.read_text(),
                            collection.chunk_size,
                            collection.chunk_overlap,
                        )
                    ):
                        rows.append(
                            (str(source), idx, piece, line_start, line_end)
                        )

                vectors = embed_texts(
                    self._memory.embedder,
                    [text for _, _, text, _, _ in rows],
                    collection.batch_size,
                    timeout=collection.timeout,
                )

                store.reset(reference)
                store.insert([
                    (source, idx, text, line_start, line_end, vector)
                    for (source, idx, text, line_start, line_end), vector
                    in zip(rows, vectors)
                ])

                logger.info(
                    'indexing %s: %d file(s), %d chunk(s) ... done',
                    collection.name,
                    len(sources),
                    len(rows),
                )
            else:
                logger.debug('index up to date: %s', collection.name)

            store.set_meta('manifest', json_dumps(
                build_manifest(
                    collection,
                    self._memory.embedder,
                    self._template_path,
                    sources,
                ),
                sort_keys=True,
            ))

            query_text = self._interpolate_query(collection)
            query_vector = embed_texts(
                self._memory.embedder, [query_text],
                timeout=collection.timeout,
            )[0]

            hits = self._search(store, query_vector, query_text, collection)
            return render_context(hits, collection, root)
        finally:
            store.close()

    def _search(
            self,
            store: MemoryStore,
            query_vector: list[float],
            query_text: str,
            collection: MemoryCollection,
        ) -> list[RetrievalHit]:
        hits = search(store, query_vector, query_text, collection)
        root = self._template_path.parent if self._template_path else None

        logger.debug(
            '[memory.%s] chunks: %s',
            collection.name,
            '; '.join(
                f'#{rank} score={hit.score:.3f} '
                f'{display_source(hit.source, root)}:'
                f'{hit.line_start}-{hit.line_end}'
                for rank, hit in enumerate(hits, 1)
            ) or '(none)',
        )

        return hits

    def _interpolate_query(self, collection: MemoryCollection) -> str:
        cmd = None
        if self._command is not None:
            cmd = CommandView(
                self._command, self._question, self._args, self._template_path
            )

        query = interpolate_slots(
            collection.query,
            self._question,
            self._args,
            self._template_path,
            where=f'in [memory.{collection.name}] query',
            cmd=cmd,
        )
        logger.debug('[memory.%s] query: %s', collection.name, query)
        return query


def session(memory: Memory, question, args, template_path, cmd=None) -> MemorySession:
    """One MemorySession per template run (same slots share the cache).

    cmd is the template's Command storage, so the collection query can
    resolve {cmd.*} placeholders — e.g. an English retrieval question
    produced by a translate template (all-MiniLM is English-only).
    """
    key = (
        question,
        tuple(args or []),
        str(template_path) if template_path is not None else None,
    )

    if key not in memory.sessions:
        memory.sessions[key] = MemorySession(
            memory, question, args, template_path, cmd
        )

    return memory.sessions[key]
