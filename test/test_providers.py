from unittest import TestCase

from src.ai_template_runner.models.provider import Provider
from src.ai_template_runner.providers import build_payload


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
