"""Ollama client. Refuses to send a prompt that would be cut off by the context window."""
import math

import requests

import config
from database import db


class LLMError(Exception):
    pass


class ContextTooSmall(LLMError):
    pass


def estimate_tokens(text: str) -> int:
    return math.ceil(len(text) / 3)  # on the safe side for schemas and SQL


def generate(prompt: str, max_tokens: int = 800, json_schema: dict | None = None,
             temperature: float = 0) -> str:
    needed = estimate_tokens(prompt) + max_tokens
    if needed > config.OLLAMA_NUM_CTX:  # Ollama would silently drop the beginning of the prompt
        raise ContextTooSmall(f"The data model needs about {needed} tokens but OLLAMA_NUM_CTX is "
                              f"{config.OLLAMA_NUM_CTX}. Increase OLLAMA_NUM_CTX.")
    model = db.get_setting("model") or config.OLLAMA_MODEL
    body = {"model": model, "prompt": prompt, "stream": False, "keep_alive": "30m",
            "options": {"temperature": temperature, "num_ctx": config.OLLAMA_NUM_CTX, "num_predict": max_tokens}}
    if json_schema:
        body["format"] = json_schema
    try:
        response = requests.post(f"{config.OLLAMA_HOST}/api/generate", json=body, timeout=config.OLLAMA_TIMEOUT)
        response.raise_for_status()
        text = response.json().get("response", "").strip()
    except (requests.RequestException, ValueError) as error:
        raise LLMError(f"The language model is not reachable: {error}") from None
    if not text:
        raise LLMError("The language model returned an empty answer")
    return text
