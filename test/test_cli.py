from unittest import TestCase, TestLoader, TestResult
from unittest.mock import patch, MagicMock
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path

from src.ai_template_runner.cli import cli

from test.helpers import get_root

ROOT = get_root()

def make_post_json(content: str = 'TESTING'):
    return {
        'choices': [
            {
                'message': {
                    'content': content
                }
            }
        ]
    }

def get_template(name: str) -> str:
    return str(ROOT / 'examples' / 'features' / f'{name}.md')


def memory_vectors(text: str) -> list[float]:
    """Deterministic embeddings: 'offline' leans to the RECALL note."""
    if 'RECALL' in text or 'offline' in text:
        return [1.0, 0.0]

    if 'NOTE' in text:
        return [0.0, 1.0]

    raise ValueError(f'unexpected embedding request: {text!r}')


def memory_post_json(url, payload, timeout=180):
    """Two-stage dispatcher: 'input' payloads are embeddings, the rest is chat."""
    if 'input' in payload:
        return {
            'data': [
                {'embedding': memory_vectors(text)} for text in payload['input']
            ]
        }

    return make_post_json()

class TestCli(TestCase):
    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_hello(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()

        template = get_template('hello')

        with redirect_stdout(output):
            cli(['run', template])

        output_str = output.getvalue()

        self.assertIn('Hello', output_str)
        self.assertIn('TESTING', output_str)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_hello_and_flag_quiet(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()

        template = get_template('hello')

        with redirect_stdout(output):
            cli(['run', template, '-q'])

        output_str = output.getvalue()

        self.assertEqual(output_str, 'TESTING\n')

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_simple(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()

        template = get_template('simple')
        question = 'My Question'

        with redirect_stdout(output):
            cli(['run', template, question])

        output_str = output.getvalue()

        self.assertIn(question, output_str)
        self.assertIn('TESTING', output_str)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_command(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()

        template = get_template('command')
        question = 'My Question'

        with redirect_stdout(output):
            cli(['run', template, question])

        output_str = output.getvalue()

        self.assertNotIn('echo', output_str)
        self.assertIn('hello', output_str)
        self.assertIn(f'{question} interpolated', output_str)
        self.assertIn(question, output_str)
        self.assertIn('TESTING', output_str)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_command_path(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()

        template = get_template('command-path')
        question = 'Test'

        with redirect_stdout(output):
            cli(['run', template, question])

        output_str = output.getvalue()

        # the value derived the sibling data file through the {0} slot
        # wrapped in $(dirname ...): the command itself never leaks
        self.assertNotIn('dirname', output_str)
        self.assertIn('alpha context line', output_str)
        self.assertIn('bravo context line', output_str)
        self.assertIn(question, output_str)
        self.assertIn('TESTING', output_str)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_extras(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()
        template = get_template('extras')

        with redirect_stdout(output):
            cli(['run', template])

        payload = mock_post_json.call_args.args[1]
        output_str = output.getvalue()

        self.assertEqual(payload['typical_p'], 0.95)
        self.assertEqual(payload['repeat_last_n'], 64)
        self.assertEqual(payload['mirostat'], 0)

        self.assertNotIn('{question}', output_str)
        self.assertIn('TESTING', output_str)

    @patch('src.ai_template_runner.providers.post_json')
    def test_provider_params_example_omits_unset_params(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()
        template = get_template('provider-params')

        with redirect_stdout(output):
            cli(['run', template, 'My Question'])

        payload = mock_post_json.call_args.args[1]

        self.assertEqual(payload['temperature'], 0.2)
        for key in ('top_p', 'top_k', 'min_p', 'max_tokens', 'seed', 'stop'):
            self.assertNotIn(key, payload)
        self.assertIn('TESTING', output.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_system(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()

        template = get_template('system')
        question = 'My Question'

        with redirect_stdout(output):
            cli(['run', template, question])

        payload = mock_post_json.call_args.args[1]
        output_str = output.getvalue()

        messages = payload['messages']

        self.assertEqual(messages[0]['role'], 'system')
        self.assertIn('concise assistant', messages[0]['content'])

        self.assertEqual(messages[1]['role'], 'user')
        self.assertIn('hello', messages[1]['content'])
        self.assertNotIn('echo', messages[1]['content'])
        self.assertIn(question, messages[1]['content'])

        self.assertIn('You are a concise assistant', output_str)
        self.assertIn(question, output_str)
        self.assertIn('TESTING', output_str)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_full(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        output = StringIO()
        template = get_template('full')

        with redirect_stdout(output):
            cli(['run', template])

        payload = mock_post_json.call_args.args[1]

        expected_fields = {
            'model',
            'messages',
            'temperature',
            'top_p',
            'top_k',
            'min_p',
            'max_tokens',
            'seed',
            'frequency_penalty',
            'presence_penalty',
            'repeat_penalty',
            'stream',
            'typical_p',
            'repeat_last_n',
            'mirostat',
            'mirostat_tau',
            'mirostat_eta',
        }

        self.assertEqual(set(payload.keys()), expected_fields)



    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_output(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json(
            '{"type": "feat", "message": "add endpoint"}',
        )

        output = StringIO()

        template = get_template('output')

        with redirect_stdout(output):
            cli(['run', template])

        output_str = output.getvalue()

        self.assertIn('feat: add endpoint', output_str)
        self.assertNotIn('"message"', output_str)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_transforms(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json(
            '{"type": "feat", "message": "  add GET_health endpoint  "}',
        )

        output = StringIO()

        template = get_template('transforms')
        question = '  My Question  '

        with redirect_stdout(output):
            cli(['run', template, question])

        output_str = output.getvalue()

        # [out] steps run in document order over the rendered text
        self.assertIn('FEAT: ADD GET ENDPOINT', output_str)
        self.assertNotIn('"type": "feat"', output_str)

        # the prompt interpolates the question through :strip
        payload = mock_post_json.call_args.args[1]
        prompt_content = ' '.join(
            message['content'] for message in payload['messages']
        )

        self.assertIn('My Question', prompt_content)
        self.assertNotIn('  My Question  ', prompt_content)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_args(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        template = get_template('args')

        with redirect_stdout(StringIO()):
            cli(['run', template, 'one', 'two'])

        content = mock_post_json.call_args.args[1]['messages'][1]['content']

        self.assertIn(str(Path(template).resolve()), content)
        self.assertIn(f'{str(Path(template).resolve())[1:]}', content)
        self.assertIn('one', content)
        self.assertIn('two', content)

    @patch('src.ai_template_runner.providers.post_json')
    def test_cli_run_with_template_slots_repr(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        template = get_template('slots-repr')
        question = 'My Question'

        with redirect_stdout(StringIO()):
            cli(['run', template, question])

        # repr quotes are in the prompt...
        content = mock_post_json.call_args.args[1]['messages'][1]['content']
        self.assertIn("The question is wrapped in repr quotes: 'My Question'", content)

        # ...the same argument feeds a [cmd] value in two styles: a
        # plain :spec transform and the !r conversion (which the shell
        # consumes when the command prints)
        self.assertIn('MY QUESTION -- My Question', content)


class TestCliRunWithTests(TestCase):
    def write_template(self, *lines: str) -> str:
        from tempfile import TemporaryDirectory

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        path = Path(tmp.name) / 'template.md'
        path.write_text('\n'.join(lines))
        return str(path)

    @patch('src.ai_template_runner.providers.post_json')
    def test_passing_checks_reported_on_stderr(self, mock_post_json: MagicMock):
        mock_post_json.return_value = make_post_json('{"type": "feat"}')

        template = self.write_template(
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080"',
            'model = "test-model"',
            '[test]',
            'type = "feat"',
            '```',
            'prompt',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', template, '--test'])

        self.assertIn('PASS type', stderr.getvalue())
        self.assertIn('{"type": "feat"}', stdout.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_text_contains_example_string_fragment_passes(self, mock_post_json: MagicMock):
        mock_post_json.return_value = make_post_json(
            'feat: add health check endpoint',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', get_template('text-contains'), '--test'])

        self.assertIn('PASS text_contains', stderr.getvalue())
        self.assertIn('feat: add health check endpoint', stdout.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_text_contains_example_list_fragments_pass(self, mock_post_json: MagicMock):
        mock_post_json.return_value = make_post_json(
            'feat: add health check endpoint',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', get_template('text-contains-list'), '--test'])

        self.assertIn('PASS text_contains', stderr.getvalue())
        self.assertIn('feat: add health check endpoint', stdout.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_failing_checks_exit_with_code_1(self, mock_post_json: MagicMock):
        mock_post_json.return_value = make_post_json('TESTING')

        template = self.write_template(
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080"',
            'model = "test-model"',
            '[test]',
            'type = "feat"',
            '```',
            'prompt',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as err:
                cli(['run', template, '--test'])

        self.assertEqual(err.exception.code, 1)
        self.assertIn('FAIL type', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_out_renders_display_but_test_checks_raw(self, mock_post_json: MagicMock):
        mock_post_json.return_value = make_post_json(
            '{"type": "feat", "message": "add endpoint"}',
        )

        template = self.write_template(
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080"',
            'model = "test-model"',
            '[out]',
            "text = '{out.type}: {out.message}'",
            '[[out.upper]]',
            '[test]',
            'type = "feat"',
            '```',
            'prompt',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', template, '--test'])

        stdout_str = stdout.getvalue()

        self.assertIn('FEAT: ADD ENDPOINT', stdout_str)
        self.assertNotIn('"message"', stdout_str)
        self.assertIn('PASS type', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_template_without_test_table_passes_silently(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json('TESTING')

        template = self.write_template(
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080"',
            'model = "test-model"',
            '```',
            'prompt',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', template, '--test'])

        self.assertEqual(stderr.getvalue(), '')


PROVIDER_BLOCK = [
    '```toml',
    '[provider]',
    'base_url = "http://localhost:8080"',
    'model = "test-model"',
    '```',
]


class TestCliRunArgs(TestCase):
    """`ait run TEMPLATE [args...]`: args fill {1}, {2}... and
    {question} stays the alias of {1}."""

    def write_template(self, *lines: str) -> str:
        from tempfile import TemporaryDirectory

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        path = Path(tmp.name) / 'template.md'
        path.write_text('\n'.join(lines))
        return str(path)

    @patch('src.ai_template_runner.providers.post_json')
    def test_numbered_placeholders_map_to_template_and_args(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        template = self.write_template(
            *PROVIDER_BLOCK,
            '---',
            'args: {1} {2}',
            'question: {question}',
            'path: {0[1:]}',
        )

        with redirect_stdout(StringIO()):
            cli(['run', template, 'one', 'two'])

        content = mock_post_json.call_args.args[1]['messages'][1]['content']

        self.assertIn('args: one two', content)
        self.assertIn('question: one', content)
        self.assertIn(f'path: {str(Path(template).resolve())[1:]}', content)

    @patch('src.ai_template_runner.providers.post_json')
    def test_missing_args_fail_with_friendly_error(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        template = self.write_template(
            *PROVIDER_BLOCK,
            '---',
            'third: {3}',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as err:
                cli(['run', template, 'one'])

        self.assertEqual(err.exception.code, 1)
        self.assertIn('not enough args', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_unknown_placeholder_fails_with_friendly_error(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        template = self.write_template(
            *PROVIDER_BLOCK,
            '---',
            'prompt {missing_name}',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as err:
                cli(['run', template])

        self.assertEqual(err.exception.code, 1)
        self.assertIn('unknown placeholder', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_args_after_dashdash_are_verbatim(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        template = self.write_template(
            *PROVIDER_BLOCK,
            '---',
            'args: {1} {2} {3}',
        )

        stdout = StringIO()

        with redirect_stdout(stdout):
            cli(['run', template, 'one', '--', '-t', '--test'])

        content = mock_post_json.call_args.args[1]['messages'][1]['content']

        self.assertIn('args: one -t --test', content)

    @patch('src.ai_template_runner.providers.post_json')
    def test_flag_between_and_before_args_is_parsed(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json('{"type": "feat"}')

        template = self.write_template(
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080"',
            'model = "test-model"',
            '[test]',
            'type = "feat"',
            '```',
            '---',
            'args: {1} {2}',
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', '-t', template, 'one', '--test', 'two'])

        content = mock_post_json.call_args.args[1]['messages'][1]['content']

        self.assertIn('args: one two', content)
        self.assertIn('PASS type', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_no_args_keeps_question_empty(self, mock_post_json: MagicMock):
        mock_post_json.return_value = make_post_json()

        template = self.write_template(
            *PROVIDER_BLOCK,
            '---',
            'question: [{question}]',
        )

        stdout = StringIO()

        with redirect_stdout(stdout):
            cli(['run', template])

        content = mock_post_json.call_args.args[1]['messages'][1]['content']

        self.assertIn('question: []', content)


class TestCliRunTemplates(TestCase):
    """Template resolution, batch runs and content filtering."""

    def setup_dir(self, files: dict[str, str]) -> Path:
        from tempfile import TemporaryDirectory

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        for name, content in files.items():
            (Path(tmp.name) / name).write_text(content)

        return Path(tmp.name)

    @patch('src.ai_template_runner.providers.post_json')
    def test_batch_runs_every_template_in_order(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        directory = self.setup_dir(
            {
                'a.md': '\n'.join(PROVIDER_BLOCK + ['---', 'prompt a']),
                'b.md': '\n'.join(PROVIDER_BLOCK + ['---', 'prompt b']),
            }
        )

        stdout = StringIO()

        with redirect_stdout(stdout):
            cli(['run', f'{directory}/*.md'])

        stdout_str = stdout.getvalue()

        self.assertIn('prompt a', stdout_str)
        self.assertIn('prompt b', stdout_str)
        self.assertIn('Running template: a.md', stdout_str)
        self.assertIn('Running template: b.md', stdout_str)
        self.assertIn('summary: 2/2 templates ok', stdout_str)

    @patch('src.ai_template_runner.providers.post_json')
    def test_batch_skips_non_template_files_with_warning(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        directory = self.setup_dir(
            {
                'readme.md': '# just documentation, no toml block',
                'a.md': '\n'.join(PROVIDER_BLOCK + ['---', 'prompt a']),
            }
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', f'{directory}/*.md'])

        self.assertIn('WARNING', stderr.getvalue())
        self.assertIn('skipped readme.md (not a template)', stderr.getvalue())
        self.assertIn('prompt a', stdout.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_single_non_template_candidate_hard_fails(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        directory = self.setup_dir({'readme.md': '# documentation'})

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as err:
                cli(['run', f'{directory}/readme.md'])

        self.assertEqual(err.exception.code, 1)
        mock_post_json.assert_not_called()
        self.assertIn('not a template', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_unmatched_template_is_a_usage_error(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        directory = self.setup_dir({'a.md': '\n'.join(PROVIDER_BLOCK)})

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as err:
                cli(['run', f'{directory}/missing/*.md'])

        self.assertEqual(err.exception.code, 1)
        self.assertIn('no template matched', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_batch_exit_1_when_any_check_fails(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = [make_post_json('TESTING'), make_post_json('{"type": "feat"}')]

        directory = self.setup_dir(
            {
                'a.md': '\n'.join(PROVIDER_BLOCK[:-1] + ['[test]', 'type = "feat"', '```', '---', 'prompt a']),
                'b.md': '\n'.join(PROVIDER_BLOCK[:-1] + ['[test]', 'type = "feat"', '```', '---', 'prompt b']),
            }
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as err:
                cli(['run', f'{directory}/*.md', '--test'])

        self.assertEqual(err.exception.code, 1)
        self.assertIn('FAIL type', stderr.getvalue())
        self.assertIn('summary: 1/2 templates ok, 1 with FAIL', stdout.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_fail_fast_stops_at_first_failing_template(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = [make_post_json('TESTING'), make_post_json('{"type": "feat"}')]

        directory = self.setup_dir(
            {
                'a.md': '\n'.join(PROVIDER_BLOCK[:-1] + ['[test]', 'type = "feat"', '```', '---', 'prompt a']),
                'b.md': '\n'.join(PROVIDER_BLOCK[:-1] + ['[test]', 'type = "feat"', '```', '---', 'prompt b']),
            }
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as err:
                cli(['run', f'{directory}/*.md', '--test', '--fail-fast'])

        self.assertEqual(err.exception.code, 1)
        self.assertEqual(mock_post_json.call_count, 1)
        self.assertIn('fail-fast', stderr.getvalue())
        self.assertNotIn('prompt b', stdout.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_quiet_batch_prints_one_response_per_line(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        directory = self.setup_dir(
            {
                'a.md': '\n'.join(PROVIDER_BLOCK + ['---', 'prompt a']),
                'b.md': '\n'.join(PROVIDER_BLOCK + ['---', 'prompt b']),
            }
        )

        stdout = StringIO()

        with redirect_stdout(stdout):
            cli(['run', f'{directory}/*.md', '-q'])

        self.assertEqual(stdout.getvalue(), 'TESTING\nTESTING\n')


def remove_generated_memory_dbs():
    """Delete the memory indexes generated in place by the example suite."""
    for name in (
        'memory.db', 'memory-citations.db', 'memory-hybrid.db',
        'memory-timeout.db',
    ):
        (ROOT / 'examples' / 'features' / name).unlink(missing_ok=True)


class TestCliMemory(TestCase):
    def setUp(self):
        # the example dbs are generated artifacts: fresh build per test, and
        # removed afterwards so mock vectors never poison a real index
        remove_generated_memory_dbs()
        self.addCleanup(remove_generated_memory_dbs)

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_notes_reach_the_prompt_in_relevance_order(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        output = StringIO()

        with redirect_stdout(output), redirect_stderr(StringIO()):
            cli(['run', get_template('memory'), 'offline runner'])

        # chunk batch + query embedding + chat
        self.assertEqual(mock_post_json.call_count, 3)

        self.assertEqual(
            mock_post_json.call_args_list[0].args[0],
            'http://localhost:8080/v1/embeddings',
        )
        self.assertEqual(
            mock_post_json.call_args_list[0].args[1]['model'],
            'all-minilm',
        )
        chunk_input = mock_post_json.call_args_list[0].args[1]['input']
        query_input = mock_post_json.call_args_list[1].args[1]['input']
        self.assertEqual(len(chunk_input), 2)  # both notes in one batch
        self.assertEqual(query_input, ['offline runner'])

        prompt = mock_post_json.call_args_list[2].args[1]['messages'][1]['content']
        self.assertIn('offline runner', prompt)
        self.assertIn('RECALL fact', prompt)
        self.assertLess(prompt.index('RECALL fact'), prompt.index('NOTE fact'))

    @patch('src.ai_template_runner.providers.post_json')
    def test_timeout_example_applies_timeout_to_every_request(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        output = StringIO()

        with redirect_stdout(output), redirect_stderr(StringIO()):
            cli(['run', get_template('timeout'), 'offline runner'])

        # chunk batch + query embedding + chat, all with the example's
        # [provider] / [memory] timeout = 600
        self.assertEqual(mock_post_json.call_count, 3)
        for call in mock_post_json.call_args_list:
            self.assertEqual(call.kwargs['timeout'], 600)

        prompt = mock_post_json.call_args_list[2].args[1]['messages'][1]['content']
        self.assertIn('RECALL fact', prompt)

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_hybrid_example_fuses_without_extra_http_calls(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        output = StringIO()

        with redirect_stdout(output), redirect_stderr(StringIO()):
            cli(['run', get_template('memory-hybrid'), 'offline runner'])

        # chunk batch + query embedding + chat: FTS5 runs inside the
        # sqlite index, so hybrid adds no HTTP calls over vector-only
        self.assertEqual(mock_post_json.call_count, 3)

        self.assertEqual(
            mock_post_json.call_args_list[1].args[1]['input'],
            ['offline runner'],
        )

        prompt = mock_post_json.call_args_list[2].args[1]['messages'][1]['content']
        self.assertIn('RECALL fact', prompt)
        self.assertIn('NOTE fact', prompt)
        # 'offline runner' matches the RECALL note on both legs, so the
        # fused ranking keeps it ahead of the NOTE note
        self.assertLess(prompt.index('RECALL fact'), prompt.index('NOTE fact'))

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_index_is_reused_while_the_hash_matches(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            cli(['run', get_template('memory'), 'offline runner'])

        after_build = mock_post_json.call_count  # chunk batch + query + chat
        self.assertEqual(after_build, 3)

        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            cli(['run', get_template('memory'), 'offline runner'])

        # the fingerprint still matches, so only the query and the chat run
        self.assertEqual(mock_post_json.call_count, after_build + 2)

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_citations_example_includes_source_lines(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        stdout = StringIO()

        with redirect_stdout(stdout), redirect_stderr(StringIO()):
            cli([
                'run', get_template('memory-citations'), 'offline runner',
                '--print-prompt',
            ])

        output = stdout.getvalue()
        self.assertIn('[memory-notes.txt:1-1]', output)
        self.assertIn('RECALL fact', output)
        self.assertIn('[memory-notes.txt:3-3]', output)
        self.assertIn('NOTE fact', output)
        self.assertNotIn('score=', output)

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_prompt_has_no_citations_by_default(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        stdout = StringIO()

        with redirect_stdout(stdout), redirect_stderr(StringIO()):
            cli([
                'run', get_template('memory'), 'offline runner',
                '--print-prompt',
            ])

        self.assertNotIn('[memory-notes.txt:', stdout.getvalue())


class TestCliMemoryCleanup(TestCase):
    """The mocked suite runs the real examples in place, so it must not
    leave generated dbs behind: mock vectors would silently poison a real
    index on the next run (same fingerprint, incompatible dimensions)."""

    def test_cli_memory_tests_leave_no_generated_dbs(self):
        result = TestResult()
        for cls in (TestCliMemory, TestCliLogging, TestCliPrintPrompt):
            TestLoader().loadTestsFromTestCase(cls).run(result)

        self.assertTrue(result.wasSuccessful())
        self.assertFalse(
            (ROOT / 'examples' / 'features' / 'memory.db').exists()
        )
        self.assertFalse(
            (ROOT / 'examples' / 'features' / 'memory-citations.db').exists()
        )
        self.assertFalse(
            (ROOT / 'examples' / 'features' / 'memory-hybrid.db').exists()
        )


class TestCliMemoryCommand(TestCase):
    def setUp(self):
        from tempfile import TemporaryDirectory

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / 'memory-notes.txt').write_text(
            'RECALL fact: the template runner works offline.\n\n'
            'NOTE fact: examples double as documentation.\n'
        )
        self.template = self.root / 'memory.md'
        self.template.write_text('\n'.join([
            '```toml',
            '[provider]',
            'base_url = "http://localhost:8080/v1/chat/completions"',
            'model = "test-model"',
            '[memory]',
            'base_url = "http://localhost:8080/v1/embeddings"',
            'model = "all-minilm"',
            'source = "memory-notes.txt"',
            'db = "memory.db"',
            'chunk_size = 60',
            'chunk_overlap = 10',
            '[memory.notes]',
            '```',
            'Notes: {memory.notes}',
            'Question: {question}',
        ]))
        self.db = self.root / 'memory.db'

    def build_index(self):
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            cli(['run', str(self.template), 'offline runner'])

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_command_prints_chunks_with_score_and_lines(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json
        self.build_index()

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['memory', 'notes', str(self.db), 'offline runner'])

        output = stdout.getvalue()
        self.assertIn('#1 score=1.000  memory-notes.txt:1-1\nRECALL fact', output)
        self.assertIn('#2 score=0.000  memory-notes.txt:3-3\nNOTE fact', output)
        self.assertEqual(stderr.getvalue(), '')

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_command_rejects_unknown_collection_and_missing_db(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json
        self.build_index()

        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            cli(['memory', 'ghost', str(self.db), 'offline runner'])

        self.assertEqual(raised.exception.code, 1)
        self.assertIn('unknown memory collection "ghost"', stderr.getvalue())

        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            cli(['memory', 'notes', str(self.root / 'missing.db'), 'q'])

        self.assertEqual(raised.exception.code, 1)
        self.assertIn('memory index not found', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_command_reports_stale_index(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json
        self.build_index()
        (self.root / 'memory-notes.txt').write_text(
            'RECALL fact changed\n\nNOTE fact changed\n'
        )

        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            cli(['memory', 'notes', str(self.db), 'offline runner'])

        self.assertEqual(raised.exception.code, 1)
        self.assertIn('out of date', stderr.getvalue())


class TestCliLogging(TestCase):
    def setUp(self):
        # mock vectors in the example db would poison a real index
        remove_generated_memory_dbs()
        self.addCleanup(remove_generated_memory_dbs)

    def setup_dir(self, files: dict[str, str]) -> Path:
        from tempfile import TemporaryDirectory

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        for name, content in files.items():
            (Path(tmp.name) / name).write_text(content)

        return Path(tmp.name)

    @patch('src.ai_template_runner.providers.post_json')
    def test_skipped_warning_is_logged_once_per_run(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        directory = self.setup_dir(
            {
                'readme.md': '# just documentation, no toml block',
                'a.md': '\n'.join(PROVIDER_BLOCK + ['---', 'prompt a']),
            }
        )

        stderr = StringIO()

        with redirect_stdout(StringIO()), redirect_stderr(stderr):
            cli(['run', f'{directory}/*.md'])
            cli(['run', f'{directory}/*.md'])

        self.assertIn('WARNING', stderr.getvalue())
        self.assertIn('ai_template_runner.cli:', stderr.getvalue())
        self.assertEqual(
            stderr.getvalue().count('skipped readme.md (not a template)'),
            2,
        )

    @patch('src.ai_template_runner.providers.post_json')
    def test_diagnostics_never_leak_useful_output_to_stderr(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', get_template('hello')])

        self.assertIn('Hello', stdout.getvalue())
        self.assertIn('TESTING', stdout.getvalue())
        self.assertEqual(stderr.getvalue(), '')

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_index_build_logs_info_on_stderr(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', get_template('memory'), 'offline runner'])

        self.assertIn('INFO', stderr.getvalue())
        self.assertIn(
            'indexing notes: 1 file(s), 2 chunk(s) ... done',
            stderr.getvalue(),
        )
        self.assertNotIn('TESTING', stderr.getvalue())
        self.assertIn('TESTING', stdout.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_memory_index_reuse_logs_nothing_at_info(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        first_stderr = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(first_stderr):
            cli(['run', get_template('memory'), 'offline runner'])

        second_stderr = StringIO()
        with redirect_stdout(StringIO()), redirect_stderr(second_stderr):
            cli(['run', get_template('memory'), 'offline runner'])

        self.assertIn('indexing notes', first_stderr.getvalue())
        self.assertEqual(second_stderr.getvalue(), '')

    @patch('src.ai_template_runner.providers.post_json')
    def test_quiet_suppresses_info_logs(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', get_template('memory'), 'offline runner', '-q'])

        self.assertEqual(stdout.getvalue(), 'TESTING\n')
        self.assertEqual(stderr.getvalue(), '')

    @patch('src.ai_template_runner.providers.post_json')
    def test_verbose_logs_debug_index_reuse(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            cli(['run', get_template('memory'), 'offline runner'])

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', get_template('memory'), 'offline runner', '--verbose'])

        self.assertIn('DEBUG', stderr.getvalue())
        self.assertIn('index up to date: notes', stderr.getvalue())
        self.assertIn('TESTING', stdout.getvalue())

    def test_verbose_and_quiet_are_mutually_exclusive(self):
        stderr = StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            cli(['run', get_template('hello'), '-q', '--verbose'])

        self.assertEqual(raised.exception.code, 2)
        self.assertIn('not allowed with argument', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_verbose_logs_cmd_execution_details(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli([
                'run', get_template('command'), 'My Question', '--verbose'
            ])

        diagnostics = stderr.getvalue()
        self.assertIn('DEBUG', diagnostics)
        self.assertIn('[cmd] message raw: echo hello', diagnostics)
        self.assertIn('[cmd] message interpolated: echo hello', diagnostics)
        self.assertIn('[cmd] message exit code: 0', diagnostics)
        self.assertIn('[cmd] message stdout: hello', diagnostics)
        self.assertIn(
            '[cmd] slot interpolated: echo My Question interpolated',
            diagnostics,
        )
        self.assertIn('provider payload:', diagnostics)
        self.assertIn('"model": "lfm230m"', diagnostics)
        self.assertIn('TESTING', stdout.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_verbose_logs_raw_toml(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.return_value = make_post_json()

        stderr = StringIO()

        with redirect_stdout(StringIO()), redirect_stderr(stderr):
            cli(['run', get_template('command'), 'My Question', '--verbose'])

        diagnostics = stderr.getvalue()
        self.assertIn('TOML', diagnostics)
        self.assertIn('[cmd]', diagnostics)
        self.assertIn("message = 'echo hello'", diagnostics)


class TestCliPrintPrompt(TestCase):
    def setUp(self):
        # mock vectors in the example db would poison a real index
        remove_generated_memory_dbs()
        self.addCleanup(remove_generated_memory_dbs)

    def setup_dir(self, files: dict[str, str]) -> Path:
        from tempfile import TemporaryDirectory

        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)

        for name, content in files.items():
            (Path(tmp.name) / name).write_text(content)

        return Path(tmp.name)

    @patch('src.ai_template_runner.providers.post_json')
    def test_print_prompt_prints_prompts_without_calling_provider(
        self,
        mock_post_json: MagicMock,
    ):
        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli(['run', get_template('system'), 'My Question', '--print-prompt'])

        mock_post_json.assert_not_called()
        output = stdout.getvalue()
        self.assertIn('Running template: system.md', output)
        self.assertIn('System:', output)
        self.assertIn('User:', output)
        self.assertIn('Command output:', output)
        self.assertIn('hello', output)
        self.assertIn('My Question', output)
        self.assertIn('Print prompt: model not called', output)
        self.assertNotIn('AI:', output)
        self.assertNotIn('TESTING', output)
        self.assertEqual(stderr.getvalue(), '')

    @patch('src.ai_template_runner.providers.post_json')
    def test_print_prompt_executes_cmd_but_never_calls_provider(
        self,
        mock_post_json: MagicMock,
    ):
        stdout = StringIO()

        with redirect_stdout(stdout), redirect_stderr(StringIO()):
            cli(['run', get_template('command'), 'My Question', '--print-prompt'])

        mock_post_json.assert_not_called()
        output = stdout.getvalue()
        self.assertIn('hello', output)
        self.assertIn('My Question interpolated', output)
        self.assertIn('Print prompt: model not called', output)

    @patch('src.ai_template_runner.providers.post_json')
    def test_print_prompt_retrieves_memory_without_calling_chat(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        stdout = StringIO()

        with redirect_stdout(stdout), redirect_stderr(StringIO()):
            cli([
                'run', get_template('memory'), 'offline runner', '--print-prompt'
            ])

        self.assertGreater(mock_post_json.call_count, 0)
        for call in mock_post_json.call_args_list:
            payload = call.args[1]
            self.assertIn('input', payload)
            self.assertNotIn('messages', payload)

        output = stdout.getvalue()
        self.assertIn('RECALL fact', output)
        self.assertIn('Print prompt: model not called', output)

    @patch('src.ai_template_runner.providers.post_json')
    def test_print_prompt_batch_renders_all_templates_without_provider(
        self,
        mock_post_json: MagicMock,
    ):
        directory = self.setup_dir(
            {
                'a.md': '\n'.join(PROVIDER_BLOCK + ['prompt a']),
                'b.md': '\n'.join(PROVIDER_BLOCK + ['prompt b']),
            }
        )

        stdout = StringIO()

        with redirect_stdout(stdout), redirect_stderr(StringIO()):
            cli(['run', f'{directory}/*.md', '--print-prompt'])

        mock_post_json.assert_not_called()
        output = stdout.getvalue()
        self.assertIn('Running template: a.md', output)
        self.assertIn('Running template: b.md', output)
        self.assertIn('prompt a', output)
        self.assertIn('prompt b', output)
        self.assertEqual(output.count('Print prompt: model not called'), 2)
        self.assertIn('summary: 2/2 templates ok', output)

    @patch('src.ai_template_runner.providers.post_json')
    def test_print_prompt_error_exits_1_without_calling_provider(
        self,
        mock_post_json: MagicMock,
    ):
        directory = self.setup_dir(
            {
                'bad.md': '\n'.join(PROVIDER_BLOCK + ['prompt {2}']),
            }
        )

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                cli(['run', f'{directory}/bad.md', 'only-one', '--print-prompt'])

        self.assertEqual(raised.exception.code, 1)
        mock_post_json.assert_not_called()
        self.assertIn('not enough args', stderr.getvalue())

    def test_print_prompt_and_quiet_are_mutually_exclusive(self):
        stderr = StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            cli(['run', get_template('hello'), '--print-prompt', '--quiet'])

        self.assertEqual(raised.exception.code, 2)
        self.assertIn('--print-prompt', stderr.getvalue())
        self.assertIn('--quiet', stderr.getvalue())

    def test_print_prompt_and_test_are_mutually_exclusive(self):
        stderr = StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            cli(['run', get_template('hello'), '--print-prompt', '--test'])

        self.assertEqual(raised.exception.code, 2)
        self.assertIn('--print-prompt', stderr.getvalue())
        self.assertIn('--test', stderr.getvalue())

    def test_old_dry_run_flag_is_rejected(self):
        stderr = StringIO()

        with redirect_stderr(stderr), self.assertRaises(SystemExit) as raised:
            cli(['run', get_template('hello'), '--dry-run'])

        self.assertEqual(raised.exception.code, 2)
        self.assertIn('unrecognized arguments: --dry-run', stderr.getvalue())

    @patch('src.ai_template_runner.providers.post_json')
    def test_verbose_print_prompt_logs_cmd_toml_and_payload(
        self,
        mock_post_json: MagicMock,
    ):
        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli([
                'run', get_template('command'), 'My Question',
                '--print-prompt', '--verbose',
            ])

        mock_post_json.assert_not_called()
        output = stdout.getvalue()
        diagnostics = stderr.getvalue()
        self.assertIn('My Question interpolated', output)
        self.assertIn('Print prompt: model not called', output)
        self.assertIn('DEBUG', diagnostics)
        self.assertIn('TOML', diagnostics)
        self.assertIn('[cmd] message raw: echo hello', diagnostics)
        self.assertIn('[cmd] message exit code: 0', diagnostics)
        self.assertIn('[cmd] message stdout: hello', diagnostics)
        self.assertIn('provider payload:', diagnostics)
        self.assertIn('"model": "lfm230m"', diagnostics)

    @patch('src.ai_template_runner.providers.post_json')
    def test_verbose_print_prompt_logs_memory_query_and_chunks(
        self,
        mock_post_json: MagicMock,
    ):
        mock_post_json.side_effect = memory_post_json

        stdout, stderr = StringIO(), StringIO()

        with redirect_stdout(stdout), redirect_stderr(stderr):
            cli([
                'run', get_template('memory'), 'offline runner',
                '--print-prompt', '--verbose',
            ])

        for call in mock_post_json.call_args_list:
            self.assertNotIn('messages', call.args[1])

        diagnostics = stderr.getvalue()
        self.assertIn('DEBUG', diagnostics)
        self.assertIn('[memory.notes] query: offline runner', diagnostics)
        self.assertIn('[memory.notes] chunks:', diagnostics)
        self.assertIn('score=', diagnostics)
        self.assertIn('memory-notes.txt:1-1', diagnostics)
        self.assertIn('memory-notes.txt:3-3', diagnostics)
