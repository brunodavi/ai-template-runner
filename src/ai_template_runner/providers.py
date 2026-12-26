import json
import logging
import urllib.request

from .models.provider import Provider

logger = logging.getLogger(__name__)


def post_json(url, payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=180) as response:
        return json.loads(response.read())


def build_payload(
        provider: Provider,
        user_prompt: str,
        system_prompt: str = '',
    ):

    payload = {
        "model": provider.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": provider.temperature,
        "top_p": provider.top_p,
        "top_k": provider.top_k,
        "min_p": provider.min_p,

        "max_tokens": provider.max_tokens,
        "seed": provider.seed,
        "stop": provider.stop,

        "frequency_penalty": provider.frequency_penalty,
        "presence_penalty": provider.presence_penalty,
        "repeat_penalty": provider.repeat_penalty,

        "stream": False,

        **provider.extras,
    }

    logger.debug('provider payload: %s', json.dumps(payload))
    return payload


def llamacpp(
        provider: Provider,
        user_prompt: str,
        system_prompt: str = '',
    ):

    return post_json(
        provider.base_url,
        build_payload(provider, user_prompt, system_prompt),
    )
