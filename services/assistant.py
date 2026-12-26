"""The language model: which one is used, its download, and where it runs.

The model is downloaded by the application itself, at the first start or when the administrator chooses another one.
"""
import json
import logging
import re
import threading
import time

import requests

import config
from database import db

log = logging.getLogger("nl2sql")
MODEL_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*){0,2}(:[A-Za-z0-9._-]+)?$")
# memory: approximate need with the default context, on the graphics card or in RAM
CATALOG = [
    {"name": "qwen2.5-coder:3b", "download_gb": 1.9, "memory_gb": 3, "level": "light"},
    {"name": "qwen2.5-coder:7b", "download_gb": 4.7, "memory_gb": 6, "level": "recommended"},
    {"name": "qwen2.5-coder:14b", "download_gb": 9.0, "memory_gb": 11, "level": "strong"},
    {"name": "qwen2.5-coder:32b", "download_gb": 20, "memory_gb": 23, "level": "strongest"},
]
_job = {"state": "idle"}  # idle, downloading, testing, failed
_lock = threading.Lock()


class AssistantError(ValueError):
    """Shown to the administrator."""


def current_model() -> str:
    return db.get_setting("model") or config.OLLAMA_MODEL


def _full(name: str) -> str:
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


def _get(path):
    response = requests.get(config.OLLAMA_HOST + path, timeout=8)
    response.raise_for_status()
    return response.json()


def installed() -> list[dict]:
    return [{"name": m["name"], "size_gb": round(m["size"] / 1e9, 1)} for m in _get("/api/tags").get("models", [])]


def is_installed(name: str) -> bool:
    return _full(name) in {m["name"] for m in installed()}


def status() -> dict:
    model = current_model()
    result = {"model": model, "catalog": CATALOG, "job": dict(_job), "reachable": True, "installed": [], "gpu_percent": None}
    try:
        result["installed"] = installed()
        for m in _get("/api/ps").get("models", []):  # only while the model is in memory
            if m["name"] == _full(model) and m.get("size"):
                result["gpu_percent"] = round(100 * m.get("size_vram", 0) / m["size"])
    except requests.RequestException:
        result["reachable"] = False
    result["ready"] = _full(model) in {m["name"] for m in result["installed"]}
    return result


def unavailable_reason() -> str | None:
    """Message for users while the first model is being downloaded."""
    if _job["state"] == "downloading" and _job.get("model") == current_model():
        return f"The assistant is being installed ({_job.get('percent', 0)}%). Please try again in a few minutes."
    return None


def _download(name: str) -> None:
    _job.update(state="downloading", model=name, percent=0, error=None)
    with requests.post(f"{config.OLLAMA_HOST}/api/pull", json={"model": name, "stream": True}, stream=True,
                       timeout=(10, 600)) as response:
        if response.status_code >= 400:
            raise AssistantError(_pull_error(response.text))
        layers = {}
        for line in response.iter_lines():
            event = json.loads(line) if line else {}
            if event.get("error"):
                raise AssistantError(_pull_error(event["error"]))
            if event.get("total"):
                layers[event.get("digest")] = (event.get("completed", 0), event["total"])
                _job["percent"] = int(100 * sum(c for c, _ in layers.values()) / sum(t for _, t in layers.values()))
    if not is_installed(name):
        raise AssistantError("The download did not finish. Please try again")


def _pull_error(text: str) -> str:
    if "not exist" in text or "not found" in text:
        return "This model does not exist. Check the name on ollama.com/library"
    if "no space" in text:
        return "There is not enough disk space for this model"
    return f"The download failed: {text.strip()[:200]}"


def _test(name: str) -> None:
    """Loads the model with the real context size: this is where too little memory shows."""
    _job.update(state="testing", model=name, percent=100)
    response = requests.post(f"{config.OLLAMA_HOST}/api/generate", timeout=config.OLLAMA_TIMEOUT, json={
        "model": name, "prompt": "Reply with the single word OK.", "stream": False, "keep_alive": "30m",
        "options": {"num_ctx": config.OLLAMA_NUM_CTX, "num_predict": 5, "temperature": 0}})
    if not response.ok or not response.json().get("response", "").strip():
        detail = response.json().get("error", "") if response.headers.get("content-type", "").startswith("application/json") else ""
        raise AssistantError(f"This model does not work on this machine, probably for lack of memory. {detail[:200]}".strip())


def _start(work) -> None:
    if not _lock.acquire(blocking=False):
        raise AssistantError("A model is already being installed")

    def run():
        try:
            work()
            _job.clear()
            _job["state"] = "idle"
        except AssistantError as error:
            _job.update(state="failed", error=str(error))
        except requests.RequestException as error:
            log.error("model installation: %s", error)
            _job.update(state="failed", error="The model server stopped answering. Please try again.")
        except Exception:
            log.exception("model installation failed")
            _job.update(state="failed", error="An unexpected error occurred. The details are in the application log.")
        finally:
            _lock.release()
    threading.Thread(target=run, daemon=True, name="model").start()


def choose(name: str, user_key: str) -> None:
    """Downloads the model if needed, tries it, then puts it in use. The current one keeps working meanwhile."""
    name = name.strip()
    if not MODEL_NAME.fullmatch(name) or len(name) > 120:
        raise AssistantError("Invalid model name")

    def work():
        if not is_installed(name):
            _download(name)
        _test(name)
        db.set_setting("model", name)
        db.audit("model_changed", None, user_key, model=name)
        from services import questions
        questions.forget_warm_up()
    _start(work)


def remove(name: str, user_key: str) -> None:
    if _full(name) == _full(current_model()):
        raise AssistantError("This model is in use")
    if _lock.locked():
        raise AssistantError("A model is already being installed")
    response = requests.delete(f"{config.OLLAMA_HOST}/api/delete", json={"model": name}, timeout=30)
    if not response.ok:
        raise AssistantError("This model could not be removed")
    db.audit("model_removed", None, user_key, model=name)


def install_at_start() -> None:
    """First start: waits for the model server, then downloads the model."""
    def work():
        while True:
            try:
                if is_installed(current_model()):
                    return
                break
            except requests.RequestException:
                time.sleep(10)
        for attempt in range(5):
            try:
                log.info("Downloading the model %s", current_model())
                _download(current_model())
                log.info("Model ready")
                return
            except requests.RequestException:  # the download resumes where it stopped
                time.sleep(15 * (attempt + 1))
        raise AssistantError("The model could not be downloaded. Check the internet connection, then try again")
    _start(work)
