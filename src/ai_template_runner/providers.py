import json
import logging
import urllib.error
import urllib.request

from .models.provider import Provider

logger = logging.getLogger(__name__)


def post_json(url, payload, timeout=180):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read())
    except TimeoutError:
        raise ValueError(
            f'request to {url} timed out after {timeout}s'
        ) from None
    except urllib.error.HTTPError as err:
        body = err.read().decode(errors='replace')[:500]
        raise ValueError(
            f'request to {url} failed with HTTP {err.code}: {body}'
        ) from None
    except urllib.error.URLError as err:
        if isinstance(err.reason, TimeoutError) or 'timed out' in str(err.reason).lower():
            raise ValueError(
                f'request to {url} timed out after {timeout}s'
            ) from None
        raise


def build_payload(
        provider: Provider,
        user_prompt: str,
        system_prompt: str = '',
    ):

    params = {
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
    }

    payload = {
        "model": provider.model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        **{
            key: value
            for key, value in params.items()
            if value is not None and value != []
        },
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
        timeout=provider.timeout,
    )
