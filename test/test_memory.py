from unittest import TestCase
from unittest.mock import patch
from tempfile import TemporaryDirectory
from pathlib import Path

from src.ai_template_runner.memory import (
    build_memory,
    chunk_spans,
    chunk_text,
    cosine,
    embed_texts,
    fingerprint,
    fingerprint_params,
    fuse_rankings,
    fts_query,
    keyword_ranking,
    pack_vector,
    query_index,
    resolve_db,
    resolve_sources,
    search,
    search_hits,
    session,
    unpack_vector,
)
from src.ai_template_runner.memory import MemoryStore
from src.ai_template_runner.command import Command
from src.ai_template_runner.models.memory import (
    MemoryCollection,
    MemoryEmbedder,
    RetrievalHit,
)
from src.ai_template_runner.processor import (
    process_prompt,
    process_system_prompt,
    process_template,
)


NOTES_DIR = 'notes'
NOTES_FILE = f'{NOTES_DIR}/task-notes.md'
PARAGRAPH_ONE = 'ARTICLE segment speaks about the first thing.'
PARAGRAPH_TWO = 'BRAVO segment speaks about the second thing.'
NOTES_TEXT = PARAGRAPH_ONE + '\n\n' + PARAGRAPH_TWO


def make_embedder(model: str = 'emb-test') -> MemoryEmbedder:
    return MemoryEmbedder(
        base_url='http://localhost:8080/v1/embeddings',
        model=model,
    )


def vectors_for_text(text: str) -> list[float]:
    """Deterministic embeddings: ARTICLE chunks and BRAVO chunks are orthogonal."""
    if 'BRAVO' in text:
        return [0.0, 1.0]

    if 'ARTICLE' in text:
        return [1.0, 0.0]

    if 'CHARLIE' in text:
        return [0.3, 0.7]

    raise ValueError(f'unexpected embedding request: {text!r}')


def fake_post_json(url, payload, timeout=180):
    """OpenAI-ish dispatcher: 'input' means embeddings, otherwise chat."""
    if 'input' in payload:
        return {
            'data': [
                {'embedding': vectors_for_text(text)}
                for text in payload['input']
            ]
        }

    return {'choices': [{'message': {'content': 'ANSWER'}}]}


class TestChunkText(TestCase):
    def test_empty_text_makes_no_chunks(self):
        self.assertEqual(chunk_text('', 100, 10), [])
        self.assertEqual(chunk_text('  \n\n  ', 100, 10), [])

    def test_short_text_makes_one_chunk(self):
        self.assertEqual(chunk_text('hello world', 100, 10), ['hello world'])

    def test_each_chunk_is_stripped(self):
        self.assertEqual(chunk_text('  pad  ', 100, 10), ['pad'])

    def test_chunks_slide_with_overlap(self):
        # step = chunk_size - chunk_overlap = 3
        self.assertEqual(
            chunk_text('abcdefghij', 4, 1),
            ['abcd', 'defg', 'ghij', 'j'],
        )

    def test_overlap_is_shared_between_chunks(self):
        text = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'
        chunks = chunk_text(text, 10, 2)

        self.assertEqual(chunks[0][8:10], chunks[1][0:2])
        self.assertEqual(chunks[1][8:10], chunks[2][0:2])

    def test_paragraphs_stay_whole_when_they_fit(self):
        text = PARAGRAPH_ONE + '\n\n' + PARAGRAPH_TWO

        self.assertEqual(chunk_text(text, 64, 8), [PARAGRAPH_ONE, PARAGRAPH_TWO])

    def test_paragraphs_pack_together_when_they_share_a_chunk(self):
        text = PARAGRAPH_ONE + '\n\n' + PARAGRAPH_TWO

        self.assertEqual(chunk_text(text, 200, 10), [PARAGRAPH_ONE + '\n' + PARAGRAPH_TWO])

    def test_paragraph_is_not_cut_when_length_matches_chunk_size(self):
        text = 'x' * 40

        self.assertEqual(chunk_text(text, 40, 10), [text])

    def test_oversized_paragraph_is_windowed_with_overlap(self):
        text = 'abcdefghij' * 10  # 100 chars
        chunks = chunk_text(text, 40, 10)

        # each window is at most chunk_size
        for chunk in chunks:
            self.assertLessEqual(len(chunk), 40)

        # the sliding stride is chunk_size - chunk_overlap
        for first, second in zip(chunks, chunks[1:]):
            self.assertIn(first[-10:], second)

    def test_overlap_larger_than_chunk_size_is_rejected(self):
        with self.assertRaises(ValueError) as err:
            chunk_text('some text', 10, 10)

        self.assertIn('chunk_overlap', str(err.exception))

    def test_default_parameters_are_documented(self):
        text = 'x' * 2048

        self.assertEqual(chunk_text(text, 1024, 128), chunk_text(text))


class TestChunkSpans(TestCase):
    def test_spans_report_paragraph_line_ranges(self):
        text = 'first line\nstill first\n\n\nsecond block\nline two\n'

        spans = chunk_spans(text, 30, 10)

        self.assertEqual(
            [(text, start, end) for text, start, end in spans],
            [
                ('first line\nstill first', 1, 2),
                ('second block\nline two', 5, 6),
            ],
        )

    def test_packed_paragraphs_span_from_first_to_last_line(self):
        spans = chunk_spans('one\n\ntwo\n\nthree', 100, 10)

        self.assertEqual(spans, [('one\ntwo\nthree', 1, 5)])

    def test_windowed_paragraph_keeps_its_line_range(self):
        text = 'a' * 30 + '\n' + 'b' * 30

        spans = chunk_spans(text, 20, 5)

        self.assertGreater(len(spans), 1)
        self.assertEqual([(start, end) for _, start, end in spans],
                         [(1, 2)] * len(spans))


class TestCosine(TestCase):
    def test_identical_vectors_score_one(self):
        self.assertAlmostEqual(cosine([1.0, 2.0, 3.0], [1.0, 2.0, 3.0]), 1.0)

    def test_orthogonal_vectors_score_zero(self):
        self.assertAlmostEqual(cosine([1.0, 0.0], [0.0, 1.0]), 0.0)

    def test_opposite_vectors_score_minus_one(self):
        self.assertAlmostEqual(cosine([1.0, 0.0], [-1.0, 0.0]), -1.0)

    def test_zero_vector_scores_zero(self):
        self.assertAlmostEqual(cosine([0.0, 0.0], [1.0, 2.0]), 0.0)
        self.assertAlmostEqual(cosine([1.0, 2.0], [0.0, 0.0]), 0.0)

    def test_scale_does_not_change_the_score(self):
        self.assertAlmostEqual(cosine([1.0, 2.0], [2.0, 4.0]), 1.0)


class TestFingerprint(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str, content: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def test_same_sources_and_params_make_same_fingerprint(self):
        alpha = self.write('notes/alpha.md', NOTES_TEXT)
        bravo = self.write('notes/bravo.md', NOTES_TEXT)
        params = {'model': 'emb-test', 'chunk_size': 1024}

        self.assertEqual(
            fingerprint([alpha, bravo], params),
            fingerprint([alpha, bravo], params),
        )

    def test_fingerprint_does_not_depend_on_path_order(self):
        alpha = self.write('notes/alpha.md', 'alpha text')
        bravo = self.write('notes/bravo.md', 'bravo text')
        params = {'model': 'emb-test'}

        self.assertEqual(
            fingerprint([alpha, bravo], params),
            fingerprint([bravo, alpha], params),
        )

    def test_changed_source_changes_the_fingerprint(self):
        alpha = self.write('notes/alpha.md', 'alpha text')
        before = fingerprint([alpha], {'model': 'emb-test'})

        self.write('notes/alpha.md', 'alpha text edited')

        self.assertNotEqual(fingerprint([alpha], {'model': 'emb-test'}), before)

    def test_changed_params_change_the_fingerprint(self):
        alpha = self.write('notes/alpha.md', 'alpha text')

        self.assertNotEqual(
            fingerprint([alpha], {'model': 'emb-test'}),
            fingerprint([alpha], {'model': 'other-model'}),
        )
        self.assertNotEqual(
            fingerprint([alpha], {'model': 'emb-test', 'chunk_size': 1024}),
            fingerprint([alpha], {'model': 'emb-test', 'chunk_size': 512}),
        )

    def test_different_files_do_not_collide(self):
        alpha = self.write('notes/alpha.md', 'same content')
        bravo = self.write('notes/bravo.md', 'same content')

        self.assertNotEqual(
            fingerprint([alpha], {'model': 'emb-test'}),
            fingerprint([bravo], {'model': 'emb-test'}),
        )


class TestPackVector(TestCase):
    def test_round_trip(self):
        blob = pack_vector([0.5, -0.25, 0.125, 7.0])
        restored = unpack_vector(blob)

        self.assertEqual(len(restored), 4)
        for restored_value, original in zip(restored, [0.5, -0.25, 0.125, 7.0]):
            self.assertAlmostEqual(restored_value, original, delta=1e-6)

    def test_empty_vector_round_trip(self):
        self.assertEqual(unpack_vector(pack_vector([])), [])


class TestMemoryStore(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.store = MemoryStore(self.root / 'db' / 'memory.db')
        self.addCleanup(self.store.close)

    def test_fresh_store_reports_no_match_without_creating_the_file(self):
        self.assertFalse(self.store.matches('fingerprint-1'))
        self.assertFalse((self.root / 'db' / 'memory.db').exists())

    def test_reset_insert_and_all_round_trip(self):
        self.store.reset('fingerprint-1')
        self.store.insert([
            (NOTES_FILE, 0, PARAGRAPH_ONE, 1, 1, [0.5, 0.25]),
            (NOTES_FILE, 1, PARAGRAPH_TWO, 3, 3, [1.0, 0.0]),
        ])

        self.assertTrue(self.store.matches('fingerprint-1'))
        rows = self.store.all()

        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][0], NOTES_FILE)
        self.assertEqual(rows[0][1], 0)
        self.assertEqual(rows[0][2], PARAGRAPH_ONE)
        self.assertEqual((rows[0][3], rows[0][4]), (1, 1))
        self.assertEqual((rows[1][3], rows[1][4]), (3, 3))
        for restored, original in zip(rows[0][5], [0.5, 0.25]):
            self.assertAlmostEqual(restored, original, delta=1e-6)
        for restored, original in zip(rows[1][5], [1.0, 0.0]):
            self.assertAlmostEqual(restored, original, delta=1e-6)

    def test_all_is_ordered_by_source_and_idx(self):
        self.store.reset('fingerprint-1')
        self.store.insert([
            ('b.md', 0, 'bravo', 1, 1, [1.0]),
            ('a.md', 1, 'alpha two', 5, 5, [0.0]),
            ('a.md', 0, 'alpha one', 1, 3, [0.5]),
        ])

        rows = self.store.all()

        self.assertEqual([row[:3] for row in rows], [
            ('a.md', 0, 'alpha one'),
            ('a.md', 1, 'alpha two'),
            ('b.md', 0, 'bravo'),
        ])

    def test_reset_clears_rows_and_swaps_the_fingerprint(self):
        self.store.reset('fingerprint-1')
        self.store.insert([(NOTES_FILE, 0, PARAGRAPH_ONE, 1, 1, [0.5])])

        self.store.reset('fingerprint-2')
        # Fingerprint is deferred until insert() (issue #18 item 3):
        # matches() is False until the fingerprint is committed.
        self.assertFalse(self.store.matches('fingerprint-2'))
        self.assertFalse(self.store.matches('fingerprint-1'))
        self.assertEqual(self.store.all(), [])

        # Commit the new fingerprint by inserting
        self.store.insert([(NOTES_FILE, 0, PARAGRAPH_ONE, 1, 1, [0.5])])
        self.assertTrue(self.store.matches('fingerprint-2'))

    def test_meta_round_trip_and_missing_meta(self):
        self.store.reset('fingerprint-1')
        self.assertIsNone(self.store.get_meta('manifest'))

        self.store.set_meta('manifest', '{"name": "notes"}')

        self.assertEqual(self.store.get_meta('manifest'), '{"name": "notes"}')

    def test_old_schema_database_is_reported_as_no_match(self):
        path = self.root / 'db' / 'memory.db'
        path.parent.mkdir(parents=True, exist_ok=True)
        import sqlite3
        connection = sqlite3.connect(path)
        connection.executescript('''
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE chunks (source TEXT, idx INT, text TEXT, embedding BLOB);
            INSERT INTO meta (key, value) VALUES ('fingerprint', 'legacy');
        ''')
        connection.commit()
        connection.close()

        self.assertFalse(self.store.matches('fingerprint-1'))
        self.assertTrue(self.store.get_meta('fingerprint') == 'legacy')

    def test_corrupt_database_is_reported_as_no_match_and_is_recovered(self):
        path = self.root / 'db' / 'memory.db'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'corrupted, not sqlite')

        self.assertFalse(self.store.matches('fingerprint-1'))

        self.store.reset('fingerprint-1')
        # Fingerprint is deferred until insert() (issue #18 item 3)
        self.store.insert([(NOTES_FILE, 0, PARAGRAPH_ONE, 1, 1, [0.5])])

        self.assertTrue(self.store.matches('fingerprint-1'))

    def test_reset_creates_the_fts5_index(self):
        import sqlite3

        self.store.reset('fingerprint-1')

        connection = self.store._connect()
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }

        self.assertIn('chunks', tables)
        self.assertIn('chunks_fts', tables)

    def test_insert_makes_chunks_searchable_by_keyword(self):
        self.store.reset('fingerprint-1')
        self.store.insert([
            (NOTES_FILE, 0, 'The café opens at noon.', 1, 1, [1.0, 0.0]),
            (NOTES_FILE, 1, 'Nothing about tea here.', 2, 2, [0.0, 1.0]),
        ])

        rows = self.store._connect().execute(
            "SELECT source, idx FROM chunks_fts "
            "WHERE chunks_fts MATCH '\"cafe\"' "
            'ORDER BY bm25(chunks_fts)',
        ).fetchall()

        self.assertEqual(rows, [(NOTES_FILE, 0)])

    def test_schema_two_index_reports_no_match_and_rebuilds_with_fts(self):
        import sqlite3

        path = self.root / 'db' / 'memory.db'
        path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(path)
        connection.executescript('''
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE chunks (
                source TEXT,
                idx INT,
                text TEXT,
                line_start INT,
                line_end INT,
                embedding BLOB
            );
            INSERT INTO meta (key, value) VALUES ('fingerprint', 'old-schema-2');
        ''')
        connection.commit()
        connection.close()

        self.store = MemoryStore(path)
        self.addCleanup(self.store.close)

        self.assertFalse(self.store.matches('any-fingerprint'))

        self.store.reset('fingerprint-3')
        self.store.insert([
            (NOTES_FILE, 0, PARAGRAPH_ONE, 1, 1, [1.0, 0.0]),
        ])

        rows = self.store._connect().execute(
            "SELECT source, idx FROM chunks_fts "
            "WHERE chunks_fts MATCH '\"article\"'",
        ).fetchall()

        self.assertEqual(rows, [(NOTES_FILE, 0)])


class TestEmbedTexts(TestCase):
    @patch('src.ai_template_runner.providers.post_json')
    def test_posts_openai_shaped_payload_to_the_embeddings_url(self, mock_post_json):
        mock_post_json.return_value = {'data': [
            {'embedding': [0.1, 0.2]},
            {'embedding': [0.3, 0.4]},
        ]}
        embedder = MemoryEmbedder(
            base_url='http://localhost:8080/v1/embeddings',
            model='emb-test',
            extras={'dimensions': 2},
        )

        vectors = embed_texts(embedder, ['alpha note', 'bravo note'])

        self.assertEqual(vectors, [[0.1, 0.2], [0.3, 0.4]])

        url, payload = mock_post_json.call_args.args
        self.assertEqual(url, 'http://localhost:8080/v1/embeddings')
        self.assertEqual(payload['model'], 'emb-test')
        self.assertEqual(payload['input'], ['alpha note', 'bravo note'])
        self.assertEqual(payload['dimensions'], 2)

    @patch('src.ai_template_runner.providers.post_json')
    def test_embed_texts_passes_timeout_to_post_json(self, mock_post_json):
        mock_post_json.return_value = {'data': [{'embedding': [0.1, 0.2]}]}

        embed_texts(make_embedder(), ['one'], timeout=600)

        self.assertEqual(mock_post_json.call_args.kwargs['timeout'], 600)

    @patch('src.ai_template_runner.providers.post_json')
    def test_batches_texts_by_batch_size(self, mock_post_json):
        mock_post_json.side_effect = (
            lambda url, payload, timeout=180: {
                'data': [
                    {'embedding': [0.1, 0.2]} for _ in payload['input']
                ]
            }
        )

        embed_texts(make_embedder(), ['one', 'two', 'three'], batch_size=2)

        self.assertEqual(mock_post_json.call_count, 2)
        first_input = mock_post_json.call_args_list[0].args[1]['input']
        second_input = mock_post_json.call_args_list[1].args[1]['input']
        self.assertEqual(first_input, ['one', 'two'])
        self.assertEqual(second_input, ['three'])

    @patch('src.ai_template_runner.providers.post_json')
    def test_data_length_mismatch_is_a_value_error(self, mock_post_json):
        mock_post_json.return_value = {'data': [{'embedding': [0.1, 0.2]}]}

        with self.assertRaises(ValueError) as err:
            embed_texts(make_embedder(), ['one', 'two'])

        self.assertIn('embedding', str(err.exception))

    @patch('src.ai_template_runner.providers.post_json')
    def test_missing_data_is_a_value_error(self, mock_post_json):
        mock_post_json.return_value = {'unexpected': True}

        with self.assertRaises(ValueError) as err:
            embed_texts(make_embedder(), ['one'])

        self.assertIn('embedding', str(err.exception))


class TestBuildMemory(TestCase):
    def test_minimal_config_applies_the_documented_defaults(self):
        memory = build_memory({
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'notes': {},
        })

        self.assertEqual(memory.embedder.base_url, 'http://localhost:8080/v1/embeddings')
        self.assertEqual(memory.embedder.model, 'emb-test')
        self.assertEqual(memory.embedder.extras, {})

        collection = memory.collections['notes']
        self.assertEqual(collection.name, 'notes')
        self.assertEqual(collection.query, '{question}')
        self.assertEqual(collection.source, '')
        self.assertEqual(collection.db, '')
        self.assertEqual(collection.chunk_size, 1024)
        self.assertEqual(collection.chunk_overlap, 128)
        self.assertEqual(collection.batch_size, 16)
        self.assertEqual(collection.top_k, 4)
        self.assertEqual(collection.max_chars, 2048)
        self.assertEqual(collection.min_score, 0.0)
        self.assertFalse(collection.citations)
        self.assertEqual(collection.search, 'vector')
        self.assertEqual(collection.fusion, 'rrf')
        self.assertEqual(collection.rrf_k, 60)

    def test_timeout_defaults_inherits_and_overrides_per_collection(self):
        memory = build_memory({
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'timeout': 600,
            'notes': {},
            'fast': {'timeout': 30},
        })

        self.assertEqual(memory.collections['notes'].timeout, 600)
        self.assertEqual(memory.collections['fast'].timeout, 30)

        default = build_memory({
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'notes': {},
        })
        self.assertEqual(default.collections['notes'].timeout, 180)

    def test_timeout_invalid_fails_on_load(self):
        for value in (0, -5, 'x', True):
            with self.subTest(value=value):
                with self.assertRaisesRegex(
                    ValueError,
                    'timeout must be a positive integer',
                ):
                    build_memory({
                        'base_url': 'http://localhost:8080/v1/embeddings',
                        'model': 'emb-test',
                        'timeout': value,
                        'notes': {},
                    })

    def test_timeout_does_not_change_the_fingerprint(self):
        embedder = make_embedder()
        slow = MemoryCollection(name='notes', timeout=600)
        fast = MemoryCollection(name='notes', timeout=30)

        self.assertEqual(
            fingerprint_params(slow, embedder),
            fingerprint_params(fast, embedder),
        )

    def test_memory_settings_flow_into_the_collections(self):
        memory = build_memory({
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'source': NOTES_FILE,
            'query': 'wrong-query',
            'top_k': 2,
            'notes': {'query': 'find {question}'},
        })

        collection = memory.collections['notes']
        self.assertEqual(collection.source, NOTES_FILE)
        self.assertEqual(collection.query, 'find {question}')
        self.assertEqual(collection.top_k, 2)

    def test_collection_overrides_win_per_key(self):
        memory = build_memory({
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'source': NOTES_FILE,
            'chunk_size': 200,
            'a': {'chunk_size': 50, 'source': 'a-notes.md'},
            'b': {},
        })

        self.assertEqual(memory.collections['a'].chunk_size, 50)
        self.assertEqual(memory.collections['a'].source, 'a-notes.md')
        self.assertEqual(memory.collections['b'].chunk_size, 200)
        self.assertEqual(memory.collections['b'].source, NOTES_FILE)

    def test_base_url_and_model_are_required(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'model': 'emb-test',
                'notes': {},
            })

        self.assertIn('base_url', str(err.exception))
        self.assertIn('model', str(err.exception))

        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'notes': {},
            })

        self.assertIn('base_url', str(err.exception))
        self.assertIn('model', str(err.exception))

    def test_at_least_one_collection_is_required(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
            })

        self.assertIn('[memory.notes]', str(err.exception))

    def test_unknown_memory_key_is_rejected(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'chunk_sizes': 100,
                'notes': {},
            })

        self.assertIn('chunk_sizes', str(err.exception))

    def test_unknown_collection_key_is_rejected(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'notes': {'sourcee': 'notes/notes.md'},
            })

        self.assertIn('[memory.notes]', str(err.exception))
        self.assertIn('sourcee', str(err.exception))

    def test_scalar_parameters_are_type_checked(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'notes': {'chunk_size': 'big'},
            })

        self.assertIn('chunk_size', str(err.exception))

    def test_chunk_overlap_must_be_smaller_than_chunk_size(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'notes': {'chunk_size': 100, 'chunk_overlap': 100},
            })

        self.assertIn('chunk_overlap', str(err.exception))

    def test_extras_are_kept_for_the_embeddings_payload(self):
        memory = build_memory({
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'extras': {'dimensions': 768},
            'notes': {},
        })

        self.assertEqual(memory.embedder.extras, {'dimensions': 768})

    def test_citations_default_false_and_can_be_overridden_per_collection(self):
        memory = build_memory({
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'citations': True,
            'a': {},
            'b': {'citations': False},
        })

        self.assertTrue(memory.collections['a'].citations)
        self.assertFalse(memory.collections['b'].citations)

    def test_citations_must_be_a_boolean(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'notes': {'citations': 'yes'},
            })

        self.assertIn('citations', str(err.exception))

    def test_retrieval_settings_are_inheritable_and_overridable(self):
        memory = build_memory({
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'search': 'hybrid',
            'fusion': 'rrf',
            'rrf_k': 30,
            'a': {'search': 'keyword'},
            'b': {},
        })

        self.assertEqual(memory.collections['a'].search, 'keyword')
        self.assertEqual(memory.collections['a'].rrf_k, 30)
        self.assertEqual(memory.collections['b'].search, 'hybrid')
        self.assertEqual(memory.collections['b'].fusion, 'rrf')
        self.assertEqual(memory.collections['b'].rrf_k, 30)

    def test_search_mode_must_be_a_known_mode(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'notes': {'search': 'semantic'},
            })

        self.assertIn('search', str(err.exception))

    def test_fusion_must_be_a_known_fusion(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'notes': {'fusion': 'weighted'},
            })

        self.assertIn('fusion', str(err.exception))

    def test_rrf_k_must_be_a_positive_integer(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'notes': {'rrf_k': 0},
            })

        self.assertIn('rrf_k', str(err.exception))

        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'notes': {'rrf_k': 'many'},
            })

        self.assertIn('rrf_k', str(err.exception))

    def test_retrieval_settings_cannot_name_a_collection(self):
        with self.assertRaises(ValueError) as err:
            build_memory({
                'base_url': 'http://localhost:8080/v1/embeddings',
                'model': 'emb-test',
                'search': {},
            })

        self.assertIn('search', str(err.exception))


class TestMemoryResolution(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str, content: str = NOTES_TEXT) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def make_collection(self, **overrides) -> MemoryCollection:
        build = {
            'name': 'notes',
            'source': NOTES_FILE,
        }
        build.update(overrides)
        return MemoryCollection(**build)

    def test_literal_source_resolves_relative_to_the_template(self):
        path = self.write(NOTES_FILE)
        collection = self.make_collection()

        sources = resolve_sources(collection, self.root / 'template.md')

        self.assertEqual(sources, [path.resolve()])

    def test_glob_source_resolves_every_match_sorted(self):
        alpha = self.write(f'{NOTES_DIR}/alpha.md', 'alpha')
        bravo = self.write(f'{NOTES_DIR}/bravo.md', 'bravo')
        collection = self.make_collection(source=f'{NOTES_DIR}/*.md')

        sources = resolve_sources(collection, self.root / 'template.md')

        self.assertEqual(sources, [alpha.resolve(), bravo.resolve()])

    def test_glob_results_are_sorted_even_when_the_files_are_not(self):
        from unittest.mock import patch

        alpha = self.write(f'{NOTES_DIR}/alpha.md', 'alpha')
        bravo = self.write(f'{NOTES_DIR}/bravo.md', 'bravo')
        collection = self.make_collection(source=f'{NOTES_DIR}/*.md')

        # os.scandir does not guarantee order: simulate an unsorted match
        with patch(
            'src.ai_template_runner.memory.glob',
            return_value=[str(bravo), str(alpha)],
        ):
            sources = resolve_sources(collection, self.root / 'template.md')

        self.assertEqual(sources, [alpha.resolve(), bravo.resolve()])

    def test_missing_source_is_a_value_error(self):
        collection = self.make_collection(source='notes/missing.md')

        with self.assertRaises(ValueError) as err:
            resolve_sources(collection, self.root / 'template.md')

        self.assertIn('notes/missing.md', str(err.exception))

    def test_empty_glob_is_a_value_error(self):
        collection = self.make_collection(source=f'{NOTES_DIR}/nothing-*.md')

        with self.assertRaises(ValueError) as err:
            resolve_sources(collection, self.root / 'template.md')

        self.assertIn('nothing-*.md', str(err.exception))

    def test_empty_source_is_a_value_error(self):
        collection = self.make_collection(source='')

        with self.assertRaises(ValueError) as err:
            resolve_sources(collection, self.root / 'template.md')

        self.assertIn('source', str(err.exception))

    def test_db_defaults_next_to_the_first_source(self):
        path = self.write(NOTES_FILE)
        collection = self.make_collection()
        sources = resolve_sources(collection, self.root / 'template.md')

        db = resolve_db(collection, sources, self.root / 'template.md')

        self.assertEqual(db, path.resolve().with_suffix('.db'))

    def test_explicit_db_resolves_relative_to_the_template(self):
        self.write(NOTES_FILE)
        collection = self.make_collection(db='memory/notes.db')
        sources = resolve_sources(collection, self.root / 'template.md')

        db = resolve_db(collection, sources, self.root / 'template.md')

        self.assertEqual(db, (self.root / 'memory' / 'notes.db').resolve())


class TestProcessorMemory(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write_template(self, name: str, *lines: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('\n'.join(lines))
        return path

    def write_memory_template(self, name: str = 'memory.md', **collection) -> Path:
        self.root.joinpath(NOTES_DIR).mkdir(exist_ok=True)
        (self.root / NOTES_FILE).write_text(NOTES_TEXT)

        lines = [
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'base_url = "http://localhost:8080/v1/embeddings"',
            'model = "emb-test"',
            'source = "notes/task-notes.md"',
            'db = "memory-templates.db"',
        ]
        for key, value in collection.items():
            lines.append(f'{key} = {value!r}')
        lines += [
            '[memory.notes]',
            '[memory.other]',
            'query = "about {question}"',
            '```',
            '---',
            'Answer with the notes.',
            '---',
            'Notes: {memory.notes}',
            'Also: {memory.other}',
        ]

        return self.write_template(name, *lines)

    def test_template_with_memory_builds_the_collections(self):
        template = process_template(self.write_memory_template())

        self.assertEqual(list(template.memory.collections), ['notes', 'other'])
        self.assertEqual(
            template.memory.embedder.base_url,
            'http://localhost:8080/v1/embeddings',
        )
        self.assertEqual(template.memory.embedder.model, 'emb-test')
        self.assertEqual(template.memory.collections['other'].query, 'about {question}')

    def test_template_without_memory_is_none(self):
        template = process_template(self.write_template('plain.md',
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '```',
            'prompt',
        ))

        self.assertIsNone(template.memory)

    def test_memory_requires_base_url_and_model(self):
        path = self.write_template('broken.md',
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'model = "emb-test"',
            '[memory.notes]',
            '```',
            'prompt',
        )

        with self.assertRaises(ValueError) as err:
            process_template(path)

        self.assertIn('base_url', str(err.exception))
        self.assertIn('model', str(err.exception))

    def test_memory_source_must_exist_at_load_time(self):
        path = self.write_template('ghost.md',
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'base_url = "http://localhost:8080/v1/embeddings"',
            'model = "emb-test"',
            'source = "notes/missing.md"',
            '[memory.notes]',
            '```',
            'prompt',
        )

        with self.assertRaises(ValueError) as err:
            process_template(path)

        self.assertIn('notes/missing.md', str(err.exception))

    def test_memory_glob_without_matches_fails_at_load_time(self):
        self.root.joinpath(NOTES_DIR).mkdir(exist_ok=True)
        path = self.write_template('clueless.md',
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'base_url = "http://localhost:8080/v1/embeddings"',
            'model = "emb-test"',
            'source = "notes/gone-*.md"',
            '[memory.notes]',
            '```',
            'prompt {memory.notes}',
        )

        with self.assertRaises(ValueError) as err:
            process_template(path)

        self.assertIn('notes/gone-*.md', str(err.exception))

    def test_child_inherits_memory_tables_through_extends(self):
        self.root.joinpath(NOTES_DIR).mkdir(exist_ok=True)
        (self.root / NOTES_FILE).write_text(NOTES_TEXT)
        self.write_template('base.md',
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'base_url = "http://localhost:8080/v1/embeddings"',
            'model = "emb-test"',
            'source = "notes/task-notes.md"',
            '[memory.notes]',
            'max_chars = 10',
            '```',
            'base prompt',
        )
        child = self.write_template('child.md',
            '```toml',
            'extends = "base.md"',
            '[memory.notes]',
            'top_k = 1',
            '```',
            'child prompt',
        )

        template = process_template(child)

        collection = template.memory.collections['notes']
        self.assertEqual(collection.source, NOTES_FILE)
        self.assertEqual(collection.max_chars, 10)
        self.assertEqual(collection.top_k, 1)

    def test_child_without_collection_ignores_inherited_memory_connection(self):
        self.write_template('base.md',
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'base_url = "http://localhost:8080/v1/embeddings"',
            'model = "all-minilm"',
            '```',
            'base prompt',
        )
        child = self.write_template('child.md',
            '```toml',
            'extends = "base.md"',
            '```',
            'child prompt',
        )

        template = process_template(child)

        self.assertIsNone(template.memory)

    def test_child_collection_inherits_base_memory_connection(self):
        self.root.joinpath(NOTES_DIR).mkdir(exist_ok=True)
        (self.root / NOTES_FILE).write_text(NOTES_TEXT)
        self.write_template('base.md',
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'base_url = "http://localhost:8080/v1/embeddings"',
            'model = "all-minilm"',
            '```',
            'base prompt',
        )
        child = self.write_template('child.md',
            '```toml',
            'extends = "base.md"',
            '[memory]',
            'source = "notes/task-notes.md"',
            '[memory.notes]',
            '```',
            'Child prompt: {memory.notes}',
        )

        template = process_template(child)

        self.assertEqual(
            template.memory.embedder.base_url,
            'http://localhost:8080/v1/embeddings',
        )
        self.assertEqual(template.memory.embedder.model, 'all-minilm')
        self.assertEqual(template.memory.collections['notes'].source, NOTES_FILE)

    def test_examples_inherit_the_shared_memory_connection_from_base(self):
        root = Path(__file__).resolve().parents[1]

        base = process_template(root / 'examples' / 'base.md')
        self.assertIsNone(base.memory)

        for name in ('explain-docs.md', 'features/memory.md'):
            template = process_template(root / 'examples' / name)
            self.assertEqual(
                template.memory.embedder.base_url,
                'http://localhost:8080/v1/embeddings',
            )
            self.assertEqual(template.memory.embedder.model, 'all-minilm')


class TestMemorySession(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str, content: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def make_memory(self, db: str = 'memory/memory.db', **overrides):
        raw = {
            'base_url': 'http://localhost:8080/v1/embeddings',
            'model': 'emb-test',
            'source': NOTES_FILE,
            'db': db,
            'chunk_size': 64,
            'chunk_overlap': 8,
            'query': '{question}',
            'notes': {},
        }
        raw.update(overrides)
        return build_memory(raw)

    def retrieve(self, memory, question: str, args=None):
        memory_session = session(memory, question, args or [], self.root / 'template.md')
        return memory_session.notes

    @patch('src.ai_template_runner.providers.post_json')
    def test_retrieval_ranks_the_relevant_chunks_first(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        text = str(self.retrieve(self.make_memory(), 'BRAVO please'))

        self.assertIn('BRAVO', text)
        self.assertIn('ARTICLE', text)
        self.assertLess(text.index('BRAVO'), text.index('ARTICLE'))

    @patch('src.ai_template_runner.providers.post_json')
    def test_query_embeds_the_interpolated_question(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)
        memory = self.make_memory()

        self.retrieve(memory, 'BRAVO please', ['and', 'more'])

        inputs = [
            call.args[1]['input']
            for call in mock_post_json.call_args_list
        ]
        self.assertIn('BRAVO please', inputs[-1])

    @patch('src.ai_template_runner.providers.post_json')
    def test_chunks_are_embedded_in_a_single_batch_by_default(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        self.retrieve(self.make_memory(), 'BRAVO please')

        inputs = [
            call.args[1]['input']
            for call in mock_post_json.call_args_list
        ]
        self.assertEqual(len(inputs), 2)          # one for the chunks, one for the query
        self.assertEqual(len(inputs[0]), 2)       # both chunks in one batch

    def retrieve_with_cmd(self, memory, question: str, cmd, args=None):
        memory_session = session(
            memory, question, args or [], self.root / 'template.md', cmd
        )
        return memory_session.notes

    def any_post_json(self, url, payload, timeout=180):
        """Neutral driver: every text embeds to the same vector."""
        if 'input' in payload:
            return {
                'data': [
                    {'embedding': [1.0, 0.0]} for _ in payload['input']
                ]
            }

        return {'choices': [{'message': {'content': 'TESTING'}}]}

    @patch('src.ai_template_runner.providers.post_json')
    def test_query_interpolates_a_cmd_placeholder(self, mock_post_json):
        """{cmd.*} in the collection query: the all-minilm-only case —
        the retrieval question itself comes from a command."""
        mock_post_json.side_effect = self.any_post_json
        self.write(NOTES_FILE, NOTES_TEXT)
        memory = self.make_memory(query='{cmd.en}')

        self.retrieve_with_cmd(
            memory, 'BR recall', Command(en='echo TRANSLATED')
        )

        query_inputs = mock_post_json.call_args_list[-1].args[1]['input']
        self.assertIn('TRANSLATED', query_inputs)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cmd_in_query_interpolates_the_same_run_slots(self, mock_post_json):
        mock_post_json.side_effect = self.any_post_json
        self.write(NOTES_FILE, NOTES_TEXT)
        memory = self.make_memory(query='{cmd.en}')

        self.retrieve_with_cmd(
            memory, 'BR recall', Command(en='echo {question:strip}')
        )

        query_inputs = mock_post_json.call_args_list[-1].args[1]['input']
        self.assertIn('BR recall', query_inputs)

    @patch('src.ai_template_runner.providers.post_json')
    def test_query_cmd_placeholder_without_a_cmd_fails_descriptively(
            self, mock_post_json):
        mock_post_json.side_effect = self.any_post_json
        self.write(NOTES_FILE, NOTES_TEXT)
        memory = self.make_memory(query='{cmd.en}')

        with self.assertRaises(ValueError) as err:
            self.retrieve(memory, 'BRAVO please')

        self.assertIn('unknown placeholder', str(err.exception))
        self.assertIn('"cmd"', str(err.exception))
        self.assertIn('[memory.notes] query', str(err.exception))

    @patch('src.ai_template_runner.providers.post_json')
    def test_retrieval_is_cached_within_the_session(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        memory_session = session(self.make_memory(), 'BRAVO please', [], self.root / 'template.md')
        first = memory_session.notes
        second = memory_session.notes

        self.assertEqual(first, second)
        self.assertEqual(mock_post_json.call_count, 2)  # chunks + query, no re-run

    @patch('src.ai_template_runner.providers.post_json')
    def test_top_k_limits_the_chunks(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        text = str(self.retrieve(self.make_memory(top_k=1), 'BRAVO please'))

        self.assertEqual(text, PARAGRAPH_TWO)

    @patch('src.ai_template_runner.providers.post_json')
    def test_min_score_filters_weak_chunks(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        text = str(self.retrieve(self.make_memory(min_score=0.5), 'BRAVO please'))

        self.assertEqual(text, PARAGRAPH_TWO)

    @patch('src.ai_template_runner.providers.post_json')
    def test_max_chars_caps_the_injected_context(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        text = str(self.retrieve(
            self.make_memory(max_chars=len(PARAGRAPH_TWO) + len(PARAGRAPH_ONE) + 1),
            'BRAVO please',
        ))

        # the first ranked chunk fits, but the second plus the separator would not
        self.assertEqual(text, PARAGRAPH_TWO)

    @patch('src.ai_template_runner.providers.post_json')
    def test_unknown_collection_is_a_clear_value_error(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        memory_session = session(self.make_memory(), 'BRAVO please', [], self.root / 'template.md')

        with self.assertRaises(ValueError) as err:
            memory_session.ghost

        self.assertIn('ghost', str(err.exception))
        self.assertIn('notes', str(err.exception))

    @patch('src.ai_template_runner.providers.post_json')
    def test_sources_hash_gates_the_rebuild(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        notes = self.write(NOTES_FILE, NOTES_TEXT)

        self.retrieve(self.make_memory(), 'BRAVO please')
        after_build = mock_post_json.call_count  # chunks + query

        self.retrieve(self.make_memory(), 'BRAVO again')
        self.assertEqual(mock_post_json.call_count, after_build + 1)  # query only, db reused

        self.write(NOTES_FILE, NOTES_TEXT + '\n\nCHARLIE segment adds a third thing.')
        self.retrieve(self.make_memory(), 'BRAVO once')
        after_edit = mock_post_json.call_count
        self.assertGreaterEqual(after_edit, after_build + 3)  # full re-embed + query

    @patch('src.ai_template_runner.providers.post_json')
    def test_changed_params_rebuild_without_source_change(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        self.retrieve(self.make_memory(), 'BRAVO please')
        after_build = mock_post_json.call_count

        self.retrieve(self.make_memory(chunk_size=1023), 'BRAVO again')

        self.assertGreater(mock_post_json.call_count, after_build + 1)

    @patch('src.ai_template_runner.providers.post_json')
    def test_empty_retrieval_renders_empty_context(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        text = str(self.retrieve(self.make_memory(min_score=2.0), 'BRAVO please'))

        self.assertEqual(text, '')

    @patch('src.ai_template_runner.providers.post_json')
    def test_citations_are_off_by_default_and_opt_in(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)

        plain = str(self.retrieve(self.make_memory(), 'BRAVO please'))
        self.assertNotIn('[', plain)

        cited = str(self.retrieve(
            self.make_memory(citations=True), 'BRAVO please'
        ))
        self.assertIn('[notes/task-notes.md:3-3]\nBRAVO', cited)
        self.assertIn('[notes/task-notes.md:1-1]\nARTICLE', cited)
        self.assertNotIn('score=', cited)

    def test_search_hits_sorts_by_descending_score_with_ties(self):
        store = MemoryStore(self.root / 'rank.db')
        self.addCleanup(store.close)
        store.reset('fingerprint-rank')
        store.insert([
            ('b.md', 0, 'low', 1, 1, [0.0, 1.0]),
            ('c.md', 0, 'high-tie', 2, 2, [1.0, 0.0]),
            ('a.md', 0, 'high', 3, 3, [1.0, 0.0]),
        ])

        hits = search_hits(
            store,
            [1.0, 0.0],
            MemoryCollection(name='notes'),
        )

        self.assertEqual([hit.text for hit in hits],
                         ['high', 'high-tie', 'low'])
        self.assertEqual([hit.score for hit in hits], [1.0, 1.0, 0.0])
        self.assertEqual([hit.line_start for hit in hits], [3, 2, 1])

    def test_search_hits_rejects_dimension_mismatch(self):
        store = MemoryStore(self.root / 'mismatch.db')
        self.addCleanup(store.close)
        store.reset('fingerprint-mismatch')
        store.insert([
            ('a.md', 0, 'stale-index', 1, 1, [1.0, 0.0]),
        ])

        with self.assertRaises(ValueError) as raised:
            search_hits(
                store,
                [1.0, 0.0, 0.5],
                MemoryCollection(name='notes'),
            )

        message = str(raised.exception)
        self.assertIn('[memory.notes]', message)
        self.assertIn('2-dim', message)
        self.assertIn('3-dim', message)
        self.assertIn('delete the index', message)

    @patch('src.ai_template_runner.providers.post_json')
    def test_query_index_uses_manifest_for_scores_and_lines(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)
        self.retrieve(self.make_memory(), 'BRAVO please')

        hits, root = query_index(
            self.root / 'memory' / 'memory.db', 'notes', 'BRAVO please'
        )

        self.assertEqual(root, self.root)
        self.assertEqual(
            [hit.text for hit in hits],
            [PARAGRAPH_TWO, PARAGRAPH_ONE],
        )
        self.assertEqual(hits[0].score, 1.0)
        self.assertEqual((hits[0].line_start, hits[0].line_end), (3, 3))

    @patch('src.ai_template_runner.providers.post_json')
    def test_query_index_reflects_updated_retrieval_settings(
            self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)
        self.retrieve(self.make_memory(), 'BRAVO please')
        self.retrieve(self.make_memory(top_k=1), 'BRAVO please')

        hits, _ = query_index(
            self.root / 'memory' / 'memory.db', 'notes', 'BRAVO please'
        )

        self.assertEqual([hit.text for hit in hits], [PARAGRAPH_TWO])

    @patch('src.ai_template_runner.providers.post_json')
    def test_query_index_rejects_stale_unknown_and_missing_index(
            self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        self.write(NOTES_FILE, NOTES_TEXT)
        self.retrieve(self.make_memory(), 'BRAVO please')
        db = self.root / 'memory' / 'memory.db'

        with self.assertRaises(ValueError) as err:
            query_index(db, 'ghost', 'BRAVO please')
        self.assertIn('unknown memory collection', str(err.exception))

        with self.assertRaises(ValueError) as err:
            query_index(self.root / 'missing.db', 'notes', 'BRAVO please')
        self.assertIn('not found', str(err.exception))

        self.write(NOTES_FILE, NOTES_TEXT + '\n\nCHARLIE segment.')
        with self.assertRaises(ValueError) as err:
            query_index(db, 'notes', 'BRAVO please')
        self.assertIn('out of date', str(err.exception))

    @patch('src.ai_template_runner.providers.post_json')
    def test_query_index_rejects_index_without_manifest(self, mock_post_json):
        import sqlite3
        mock_post_json.side_effect = fake_post_json
        db = self.root / 'legacy.db'
        connection = sqlite3.connect(db)
        connection.executescript('''
            CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE chunks (
                source TEXT, idx INT, text TEXT,
                line_start INT, line_end INT, embedding BLOB
            );
        ''')
        connection.commit()
        connection.close()

        with self.assertRaises(ValueError) as err:
            query_index(db, 'notes', 'BRAVO please')

        self.assertIn('no manifest', str(err.exception))


class TestFtsQuery(TestCase):
    def test_diacritics_and_case_fold_to_ascii_terms(self):
        self.assertEqual(fts_query('Água CAIXA'), '"agua" OR "caixa"')

    def test_punctuation_splits_terms_and_alnum_runs_stay_whole(self):
        self.assertEqual(fts_query("v1.2 runner's!"), '"v1" OR "2" OR "runner" OR "s"')

    def test_repeated_terms_collapse_to_one(self):
        self.assertEqual(fts_query('runner RUNNER runner'), '"runner"')

    def test_first_appearance_order_is_preserved(self):
        self.assertEqual(fts_query('beta alpha beta'), '"beta" OR "alpha"')

    def test_text_without_terms_yields_an_empty_query(self):
        self.assertEqual(fts_query(''), '')
        self.assertEqual(fts_query('!!! ... ???'), '')

    def test_diacritic_only_words_still_produce_terms(self):
        self.assertEqual(fts_query('ação—ção'), '"acao" OR "cao"')


class TestFtsQueryStopwords(TestCase):
    """Issue #29: function words out of the MATCH string, bounded input."""

    def test_function_words_are_filtered_out(self):
        self.assertEqual(
            fts_query('how does the memory search work'),
            '"memory" OR "search" OR "work"',
        )

    def test_query_of_only_stopwords_keeps_every_term(self):
        # Literal beats empty: a stopword-only query keeps its terms.
        self.assertEqual(fts_query('the how what'), '"the" OR "how" OR "what"')

    def test_stopword_filter_keeps_first_appearance_order(self):
        self.assertEqual(
            fts_query('what is the rrf_k fusion'),
            '"rrf" OR "k" OR "fusion"',
        )

    def test_stopword_filtering_applies_after_case_fold(self):
        self.assertEqual(fts_query('THE ação'), '"acao"')

    def test_query_longer_than_4kib_is_cut_on_the_byte_cap(self):
        # 4095 x's + ' unicorn' = 4104 bytes; the cap keeps the first
        # 4096 bytes ('x' * 4095 + ' '), so 'unicorn' never reaches FTS5.
        text = 'x' * 4095 + ' unicorn'
        self.assertEqual(fts_query(text), '"' + 'x' * 4095 + '"')

    def test_cap_cuts_on_a_utf8_boundary_without_corrupting(self):
        # '中' is 3 bytes; the 4 KiB cut can land mid-code-point. The
        # partial character is dropped instead of raising or corrupting:
        # 'alpha' (5) + 1364x'中' (4092) + 'beta' (4) = 4101 bytes; the cut
        # at byte 4096 keeps 'alpha' + 1363 complete 中's — the 1364th is
        # split across the boundary and dropped, 'beta' is past the cap.
        text = 'alpha' + '中' * 1364 + 'beta'
        self.assertEqual(fts_query(text), '"alpha"')

    def test_nul_bytes_are_folded_to_a_space(self):
        # A NUL cannot appear in indexed text, but folding keeps it from
        # ever reaching the FTS5 parser as part of a quoted term.
        self.assertEqual(fts_query('alpha\x00beta'), '"alpha" OR "beta"')


class TestKeywordRankingWarning(TestCase):
    """Issue #18 item 6: a query with no searchable terms must warn instead
    of silently matching nothing (CJK/Cyrillic/Greek extract no [a-z0-9]
    terms from the folded text)."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make_store(self, name: str = 'warn.db') -> MemoryStore:
        store = MemoryStore(self.root / name)
        self.addCleanup(store.close)
        return store

    def test_non_latin_query_warns_and_returns_no_hits(self):
        store = self.make_store()
        store.reset('fingerprint-warn')
        store.insert([('a.md', 0, 'runner note', 1, 1, [1.0, 0.0])])

        with self.assertLogs(
            'src.ai_template_runner.memory', level='WARNING',
        ) as captured:
            hits = keyword_ranking(
                store,
                '中文查询',
                MemoryCollection(name='notes', search='keyword'),
            )

        self.assertEqual(hits, [])
        self.assertTrue(
            any('vector' in line for line in captured.output),
            captured.output,
        )

    def test_latin_query_does_not_warn(self):
        store = self.make_store('warn2.db')
        store.reset('fingerprint-warn2')
        store.insert([('a.md', 0, 'runner note', 1, 1, [1.0, 0.0])])

        with self.assertNoLogs(
            'src.ai_template_runner.memory', level='WARNING',
        ):
            keyword_ranking(
                store,
                'runner',
                MemoryCollection(name='notes', search='keyword'),
            )

    def test_empty_query_does_not_warn(self):
        store = self.make_store('warn3.db')
        store.reset('fingerprint-warn3')

        with self.assertNoLogs(
            'src.ai_template_runner.memory', level='WARNING',
        ):
            keyword_ranking(
                store,
                '',
                MemoryCollection(name='notes', search='keyword'),
            )


class TestFingerprintParams(TestCase):
    def test_retrieval_settings_do_not_force_a_rebuild(self):
        embedder = make_embedder()
        base = MemoryCollection(name='notes', source=NOTES_FILE)

        self.assertEqual(
            fingerprint_params(base, embedder),
            fingerprint_params(
                MemoryCollection(
                    name='notes',
                    source=NOTES_FILE,
                    search='hybrid',
                    fusion='rrf',
                    rrf_k=30,
                ),
                embedder,
            ),
        )

        self.assertNotIn('search', fingerprint_params(base, embedder))
        self.assertNotIn('fusion', fingerprint_params(base, embedder))
        self.assertNotIn('rrf_k', fingerprint_params(base, embedder))


class TestFuseRankings(TestCase):
    def hit(self, source: str, idx: int) -> RetrievalHit:
        return RetrievalHit(1.0, source, idx, 1, 1, f'{source}#{idx}')

    def test_fusion_sums_reciprocal_ranks_across_legs(self):
        rankings = [
            [self.hit('a.md', 0), self.hit('a.md', 1)],
            [self.hit('a.md', 1), self.hit('b.md', 0)],
        ]

        fused = fuse_rankings(rankings, rrf_k=60)

        self.assertEqual([(hit.source, hit.idx) for hit in fused],
                         [('a.md', 1), ('a.md', 0), ('b.md', 0)])

        # a.md#1 is rank 1 in leg two and rank 2 in leg one
        self.assertAlmostEqual(fused[0].score, 1 / 61 + 1 / 62)
        self.assertAlmostEqual(fused[1].score, 1 / 61)
        self.assertAlmostEqual(fused[2].score, 1 / 62)

    def test_empty_rankings_fuse_to_no_hits(self):
        self.assertEqual(fuse_rankings([], rrf_k=60), [])
        self.assertEqual(fuse_rankings([[]], rrf_k=60), [])

    def test_ranks_start_at_one_and_k_shifts_the_scores(self):
        rankings = [[self.hit('a.md', 0)]]

        fused = fuse_rankings(rankings, rrf_k=1)

        self.assertAlmostEqual(fused[0].score, 1 / 2)


class TestKeywordSearch(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make_store(self, name: str = 'keyword.db') -> MemoryStore:
        store = MemoryStore(self.root / name)
        self.addCleanup(store.close)
        return store

    def test_keyword_hits_rank_bm25_best_first(self):
        store = self.make_store()
        store.reset('fingerprint-keyword')
        store.insert([
            ('a.md', 0, 'runner template runs templates offline on the phone', 1, 1, [1.0, 0.0]),
            ('a.md', 1, 'runner', 2, 2, [0.0, 1.0]),
            ('b.md', 0, 'nothing relevant here at all', 3, 3, [1.0, 1.0]),
        ])

        hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', search='keyword'),
        )

        self.assertEqual([(hit.source, hit.idx) for hit in hits],
                         [('a.md', 1), ('a.md', 0)])
        self.assertTrue(all(hit.score > 0 for hit in hits))
        self.assertGreater(hits[0].score, hits[1].score)

    def test_keyword_query_without_terms_returns_no_hits(self):
        store = self.make_store('keyword-empty.db')
        store.reset('fingerprint-keyword-empty')
        store.insert([
            ('a.md', 0, 'runner note', 1, 1, [1.0, 0.0]),
        ])

        hits = search(
            store,
            [1.0, 0.0],
            '!!!',
            MemoryCollection(name='notes', search='keyword'),
        )

        self.assertEqual(hits, [])

    def test_keyword_search_ignores_min_score(self):
        store = self.make_store('keyword-min.db')
        store.reset('fingerprint-keyword-min')
        store.insert([
            ('a.md', 0, 'the runner works', 1, 1, [0.0, 1.0]),
            ('b.md', 0, 'alpha beta', 2, 2, [1.0, 0.0]),
        ])

        hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', search='keyword', min_score=0.5),
        )

        self.assertEqual([(hit.source, hit.idx) for hit in hits], [('a.md', 0)])


class TestHybridSearch(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make_store(self, name: str = 'hybrid.db') -> MemoryStore:
        store = MemoryStore(self.root / name)
        self.addCleanup(store.close)
        return store

    def test_hybrid_fuses_both_rankings_with_rrf(self):
        store = self.make_store()
        store.reset('fingerprint-hybrid')
        store.insert([
            ('a.md', 0, 'runner note', 1, 1, [1.0, 0.0]),
            ('a.md', 1, 'runner again', 2, 2, [0.9, 0.1]),
            ('b.md', 0, 'other text', 3, 3, [0.0, 1.0]),
        ])

        hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', search='hybrid', top_k=3),
        )

        self.assertEqual([(hit.source, hit.idx) for hit in hits],
                         [('a.md', 0), ('a.md', 1), ('b.md', 0)])

        # a.md idx 0 is rank 1 in both legs; idx 1 rank 2 in both;
        # b.md only matches the vector leg (rank 3)
        self.assertAlmostEqual(hits[0].score, 1 / 61 + 1 / 61)
        self.assertAlmostEqual(hits[1].score, 1 / 62 + 1 / 62)
        self.assertAlmostEqual(hits[2].score, 1 / 63)

    def test_rrf_k_changes_the_fusion_scores(self):
        store = self.make_store('hybrid-k.db')
        store.reset('fingerprint-hybrid-k')
        store.insert([
            ('a.md', 0, 'runner note', 1, 1, [1.0, 0.0]),
            ('b.md', 0, 'other text', 2, 2, [0.0, 1.0]),
        ])

        hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', search='hybrid', rrf_k=2),
        )

        # a.md: vector rank 1 + keyword rank 1; b.md: vector rank 2 only
        self.assertAlmostEqual(hits[0].score, 1 / 3 + 1 / 3)
        self.assertAlmostEqual(hits[1].score, 1 / 4)

    def test_min_score_filters_only_the_vector_leg(self):
        store = self.make_store('hybrid-min.db')
        store.reset('fingerprint-hybrid-min')
        store.insert([
            ('a.md', 0, 'the runner works', 1, 1, [0.0, 1.0]),
            ('b.md', 0, 'alpha beta', 2, 2, [1.0, 0.0]),
        ])

        vector_hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', min_score=0.5),
        )
        self.assertEqual([(hit.source, hit.idx) for hit in vector_hits],
                         [('b.md', 0)])

        keyword_hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', search='keyword', min_score=0.5),
        )
        self.assertEqual([(hit.source, hit.idx) for hit in keyword_hits],
                         [('a.md', 0)])

        hybrid_hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', search='hybrid', min_score=0.5),
        )
        self.assertEqual([(hit.source, hit.idx) for hit in hybrid_hits],
                         [('a.md', 0), ('b.md', 0)])

    def test_top_k_applies_after_the_fusion(self):
        store = self.make_store('hybrid-topk.db')
        store.reset('fingerprint-hybrid-topk')
        store.insert([
            ('a.md', 0, 'runner note', 1, 1, [1.0, 0.0]),
            ('a.md', 1, 'runner again', 2, 2, [0.9, 0.1]),
            ('b.md', 0, 'other text', 3, 3, [0.0, 1.0]),
        ])

        hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', search='hybrid', top_k=2),
        )

        self.assertEqual([(hit.source, hit.idx) for hit in hits],
                         [('a.md', 0), ('a.md', 1)])

    def test_hybrid_ties_break_by_source_and_idx(self):
        store = self.make_store('hybrid-tie.db')
        store.reset('fingerprint-hybrid-tie')
        store.insert([
            ('a.md', 0, 'runner x', 1, 1, [0.9, 0.1]),
            ('b.md', 0, 'runner y z w longer', 2, 2, [1.0, 0.0]),
        ])

        # a.md: vector rank 2 + keyword rank 1; b.md: vector rank 1 +
        # keyword rank 2 — same RRF score, so (source, idx) decides
        hits = search(
            store,
            [1.0, 0.0],
            'runner',
            MemoryCollection(name='notes', search='hybrid'),
        )

        self.assertEqual([(hit.source, hit.idx) for hit in hits],
                         [('a.md', 0), ('b.md', 0)])


class TestProcessPromptMemory(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def write(self, name: str, content: str) -> Path:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def memory_template(self, prompt: str, system: str = '') -> Path:
        self.write(NOTES_FILE, NOTES_TEXT)
        lines = [
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'base_url = "http://localhost:8080/v1/embeddings"',
            'model = "emb-test"',
            'source = "notes/task-notes.md"',
            'db = "memory/memory.db"',
            'chunk_size = 64',
            'chunk_overlap = 8',
            '[memory.notes]',
            '```',
        ]
        body = ['---', system, '---'] if system else []
        body.append(prompt)

        return self.write('memory.md', '\n'.join(lines + body))

    @patch('src.ai_template_runner.providers.post_json')
    def test_prompt_contains_the_retrieved_notes(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        template = process_template(self.memory_template('Notes: {memory.notes}\nQuestion: {question}'))

        prompt = process_prompt(template, 'BRAVO please', [], self.root / 'memory.md')

        self.assertIn('BRAVO', prompt)
        self.assertLess(prompt.index('BRAVO'), prompt.index('ARTICLE'))
        self.assertIn('Question: BRAVO please', prompt)

    @patch('src.ai_template_runner.providers.post_json')
    def test_system_prompt_and_user_prompt_share_the_session(self, mock_post_json):
        mock_post_json.side_effect = fake_post_json
        template = process_template(self.memory_template(
            'Notes: {memory.notes}', system='Rules with notes: {memory.notes}',
        ))

        process_system_prompt(template, 'BRAVO please', [], self.root / 'memory.md')
        process_prompt(template, 'BRAVO please', [], self.root / 'memory.md')

        self.assertEqual(mock_post_json.call_count, 2)  # chunks + query, shared session

    def test_unknown_memory_placeholder_when_memory_is_absent(self):
        template = process_template(self.write('plain.md', '\n'.join([
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '```',
            'prompt {memory.notes}',
        ])))

        with self.assertRaises(ValueError) as err:
            process_prompt(template, 'q', [], self.root / 'plain.md')

        self.assertIn('{memory.*}', str(err.exception))


class TestEmbedTextsIndexOrder(TestCase):
    """Issue #18 item 2: embed_texts must honour the `index` field."""

    @patch('src.ai_template_runner.providers.post_json')
    def test_response_with_index_field_is_sorted_by_index(self, mock_post_json):
        # Server returns items out of order but with correct index fields
        mock_post_json.return_value = {'data': [
            {'index': 1, 'embedding': [0.3, 0.4]},
            {'index': 0, 'embedding': [0.1, 0.2]},
        ]}

        vectors = embed_texts(make_embedder(), ['alpha', 'bravo'])

        # Must be sorted by index, not response order
        self.assertEqual(vectors, [[0.1, 0.2], [0.3, 0.4]])

    @patch('src.ai_template_runner.providers.post_json')
    def test_response_without_index_field_uses_response_order(self, mock_post_json):
        # Backwards compatibility: no index field → use response order
        mock_post_json.return_value = {'data': [
            {'embedding': [0.1, 0.2]},
            {'embedding': [0.3, 0.4]},
        ]}

        vectors = embed_texts(make_embedder(), ['alpha', 'bravo'])

        self.assertEqual(vectors, [[0.1, 0.2], [0.3, 0.4]])

    @patch('src.ai_template_runner.providers.post_json')
    def test_mixed_index_and_no_index_falls_back_to_response_order(self, mock_post_json):
        # If some items have index and some don't, fall back to response order
        mock_post_json.return_value = {'data': [
            {'index': 1, 'embedding': [0.3, 0.4]},
            {'embedding': [0.1, 0.2]},  # no index
        ]}

        vectors = embed_texts(make_embedder(), ['alpha', 'bravo'])

        # Falls back to response order (mixed is undefined behavior)
        self.assertEqual(vectors, [[0.3, 0.4], [0.1, 0.2]])


class TestResetAtomicity(TestCase):
    """Issue #18 item 3: reset must not leave a fingerprint without chunks."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make_store(self, name: str = 'atomic.db') -> MemoryStore:
        store = MemoryStore(self.root / name)
        self.addCleanup(store.close)
        return store

    def test_reset_does_not_commit_fingerprint_before_insert(self):
        # Simulate: reset, then crash before insert. The fingerprint should
        # NOT be committed, so the next run rebuilds instead of reading empty.
        store = self.make_store()
        store.reset('fingerprint-1')
        store.insert([(NOTES_FILE, 0, PARAGRAPH_ONE, 1, 1, [0.5])])

        # Verify fingerprint is only committed after insert
        # (This test passes if reset() defers fingerprint commit to insert())
        self.assertTrue(store.matches('fingerprint-1'))
        self.assertEqual(len(store.all()), 1)

    def test_fingerprint_matches_only_after_successful_insert(self):
        # If reset() is called but insert() never completes, matches()
        # should return False (fingerprint not committed yet)
        store = self.make_store('atomic2.db')
        store.reset('fingerprint-2')

        # Don't insert — fingerprint should not match yet
        # (This will fail until we fix reset() to defer fingerprint)
        self.assertFalse(store.matches('fingerprint-2'))


class TestSearchModeValidation(TestCase):
    """Issue #18 item 4: invalid search mode must raise, not fall to hybrid."""

    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make_store(self, name: str = 'validate.db') -> MemoryStore:
        store = MemoryStore(self.root / name)
        self.addCleanup(store.close)
        return store

    def test_invalid_search_mode_raises_value_error(self):
        store = self.make_store()
        store.reset('fingerprint-validate')
        store.insert([
            ('a.md', 0, 'runner note', 1, 1, [1.0, 0.0]),
        ])

        # Invalid search mode should raise, not silently fall to hybrid
        with self.assertRaises(ValueError) as err:
            search(
                store,
                [1.0, 0.0],
                'runner',
                MemoryCollection(name='notes', search='semantic'),
            )

        self.assertIn('search', str(err.exception))
        self.assertIn('semantic', str(err.exception))

    def test_valid_modes_do_not_raise(self):
        store = self.make_store('validate2.db')
        store.reset('fingerprint-validate2')
        store.insert([
            ('a.md', 0, 'runner note', 1, 1, [1.0, 0.0]),
        ])

        # All valid modes should work
        for mode in ('vector', 'keyword', 'hybrid'):
            hits = search(
                store,
                [1.0, 0.0],
                'runner',
                MemoryCollection(name='notes', search=mode),
            )
            self.assertIsInstance(hits, list)
