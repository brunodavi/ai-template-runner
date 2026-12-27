from io import BytesIO
from unittest import TestCase
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from src.ai_template_runner.models.provider import Provider
from src.ai_template_runner.providers import build_payload, llamacpp, post_json


class TestBuildPayload(TestCase):
    def test_payload_keeps_provider_fields_and_extras(self):
        provider = Provider(
            base_url='http://localhost:8080/v1/chat/completions',
            model='test-model',
            temperature=0.2,
            top_p=0.9,
            top_k=40,
            min_p=0.05,
            max_tokens=220,
            seed=42,
            stop=['\n'],
            frequency_penalty=0.1,
            presence_penalty=0.2,
            repeat_penalty=1.1,
            extras={'typical_p': 1.0, 'repeat_last_n': 64},
        )

        payload = build_payload(provider, 'user prompt', 'system prompt')

        self.assertEqual(payload, {
            'model': 'test-model',
            'messages': [
                {'role': 'system', 'content': 'system prompt'},
                {'role': 'user', 'content': 'user prompt'},
            ],
            'temperature': 0.2,
            'top_p': 0.9,
            'top_k': 40,
            'min_p': 0.05,
            'max_tokens': 220,
            'seed': 42,
            'stop': ['\n'],
            'frequency_penalty': 0.1,
            'presence_penalty': 0.2,
            'repeat_penalty': 1.1,
            'stream': False,
            'typical_p': 1.0,
            'repeat_last_n': 64,
        })


class TestPostJsonTimeout(TestCase):
    @patch('src.ai_template_runner.providers.urllib.request.urlopen')
    def test_post_json_passes_timeout_to_urlopen(self, mock_urlopen):
        response = MagicMock()
        response.read.return_value = b'{"ok": true}'
        mock_urlopen.return_value.__enter__.return_value = response

        result = post_json('http://localhost:8080/v1/chat/completions', {}, timeout=600)

        self.assertEqual(result, {'ok': True})
        self.assertEqual(mock_urlopen.call_args.kwargs['timeout'], 600)

    @patch('src.ai_template_runner.providers.urllib.request.urlopen')
    def test_post_json_default_timeout_is_180(self, mock_urlopen):
        response = MagicMock()
        response.read.return_value = b'{}'
        mock_urlopen.return_value.__enter__.return_value = response

        post_json('http://localhost:8080/v1/chat/completions', {})

        self.assertEqual(mock_urlopen.call_args.kwargs['timeout'], 180)

    @patch('src.ai_template_runner.providers.urllib.request.urlopen')
    def test_post_json_timeout_error_names_endpoint_and_seconds(self, mock_urlopen):
        mock_urlopen.side_effect = TimeoutError('timed out')

        with self.assertRaisesRegex(ValueError, 'timed out after 1s') as err:
            post_json('http://localhost:8080/v1/chat/completions', {}, timeout=1)

        self.assertIn('http://localhost:8080/v1/chat/completions', str(err.exception))

    @patch('src.ai_template_runner.providers.post_json')
    def test_llamacpp_uses_provider_timeout(self, mock_post_json):
        provider = Provider(
            base_url='http://localhost:8080/v1/chat/completions',
            model='test-model',
            timeout=600,
        )

        llamacpp(provider, 'user prompt')

        self.assertEqual(mock_post_json.call_args.kwargs['timeout'], 600)

    def test_provider_default_timeout_is_180(self):
        provider = Provider(
            base_url='http://localhost:8080/v1/chat/completions',
            model='test-model',
        )

        self.assertEqual(provider.timeout, 180)


class TestPayloadOmitsUnsetParams(TestCase):
    def test_payload_omits_none_params_and_empty_stop(self):
        provider = Provider(
            base_url='http://localhost:8080/v1/chat/completions',
            model='test-model',
        )

        payload = build_payload(provider, 'user prompt')

        self.assertEqual(set(payload), {'model', 'messages', 'stream'})

    def test_payload_keeps_explicit_zero_values(self):
        provider = Provider(
            base_url='http://localhost:8080/v1/chat/completions',
            model='test-model',
            temperature=0.0,
            top_k=0,
            seed=0,
            stop=['\n'],
        )

        payload = build_payload(provider, 'user prompt')

        self.assertEqual(payload['temperature'], 0.0)
        self.assertEqual(payload['top_k'], 0)
        self.assertEqual(payload['seed'], 0)
        self.assertEqual(payload['stop'], ['\n'])


class TestPostJsonHttpError(TestCase):
    @patch('src.ai_template_runner.providers.urllib.request.urlopen')
    def test_http_error_shows_status_and_server_body(self, mock_urlopen):
        mock_urlopen.side_effect = HTTPError(
            'http://localhost:8080/v1/chat/completions',
            400,
            'Bad Request',
            hdrs=None,
            fp=BytesIO(b'{"error": "unknown parameter: top_k"}'),
        )

        with self.assertRaisesRegex(ValueError, 'HTTP 400') as err:
            post_json('http://localhost:8080/v1/chat/completions', {})

        self.assertIn('unknown parameter: top_k', str(err.exception))

    @patch('src.ai_template_runner.providers.urllib.request.urlopen')
    def test_http_error_body_is_truncated(self, mock_urlopen):
        mock_urlopen.side_effect = HTTPError(
            'http://localhost:8080/v1/chat/completions',
            500,
            'Internal Server Error',
            hdrs=None,
            fp=BytesIO(b'x' * 2000),
        )

        with self.assertRaises(ValueError) as err:
            post_json('http://localhost:8080/v1/chat/completions', {})

        self.assertLess(len(str(err.exception)), 700)
