import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Callable, cast

from .core.retroachievements import RAProgress
from .infrastructure.credentials import KEYRING_SERVICE, KeyringCredentialStore
from .infrastructure.retroachievements import load_ra_progress, retroarch_setting


def prompt_ra_api_key(username: str) -> str:
    from .presentation.qt.credentials import prompt_ra_api_key as prompt

    return prompt(username)


class _LiveRAProgress:
    def __init__(self, initial: RAProgress) -> None:
        self._value = initial

    @property
    def username(self) -> str:
        return self._value.username

    @property
    def unlocked_ids(self) -> frozenset[int]:
        return self._value.unlocked_ids

    @property
    def message(self) -> str:
        return self._value.message

    def update(self, value: RAProgress) -> None:
        self._value = value


class BackgroundRAProgressProvider:
    def __init__(
        self,
        config_path: Path,
        api_key: str,
        cache_dir: Path,
        *,
        cache_ttl_seconds: int = 300,
        loader: Callable[[Path, int, str], RAProgress] = load_ra_progress,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._config_path = config_path
        self._api_key = api_key
        self._cache_dir = cache_dir
        self._cache_ttl_seconds = cache_ttl_seconds
        self._loader = loader
        self._clock = clock
        self._progress: dict[int, _LiveRAProgress] = {}
        self._checked: dict[int, float] = {}
        self._loading: set[int] = set()
        self._lock = threading.Lock()

    def __call__(self, game_id: int) -> RAProgress:
        # Unlocks earned while the game runs must reach the plugins, so progress older than the TTL is fetched
        # again in the background while the last known value keeps being served.
        with self._lock:
            live = self._progress.get(game_id)
            if live is None:
                cached, checked = self._read_cache(game_id)
                live = _LiveRAProgress(cached or RAProgress("", frozenset(), "Loading RetroAchievements progress..."))
                self._progress[game_id] = live
                self._checked[game_id] = checked
            stale = self._clock() - self._checked[game_id] > self._cache_ttl_seconds
            if stale and game_id not in self._loading:
                self._loading.add(game_id)
                threading.Thread(target=self._refresh, args=(game_id, live), daemon=True).start()
            return cast(RAProgress, live)

    def _refresh(self, game_id: int, live: _LiveRAProgress) -> None:
        try:
            progress = self._loader(self._config_path, game_id, self._api_key)
        finally:
            with self._lock:
                self._loading.discard(game_id)
                self._checked[game_id] = self._clock()
        if progress.message and not live.message:
            return  # a failed recheck keeps the progress already shown
        live.update(progress)
        self._write_cache(game_id, progress)

    def _cache_path(self, game_id: int) -> Path:
        username = retroarch_setting(self._config_path, "cheevos_username")
        identity = hashlib.sha256(username.casefold().encode("utf-8")).hexdigest()[:12]
        return self._cache_dir / f"progress-{identity}-{game_id}.json"

    def _read_cache(self, game_id: int) -> tuple[RAProgress | None, float]:
        """The cached progress and when it was written, or (None, -inf) when there is none."""
        path = self._cache_path(game_id)
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            progress = RAProgress(
                str(document["username"]),
                frozenset(int(value) for value in document["unlocked_ids"]),
                str(document.get("message", "")),
            )
            return progress, path.stat().st_mtime
        except (KeyError, OSError, TypeError, ValueError):
            return None, float("-inf")

    def _write_cache(self, game_id: int, progress: RAProgress) -> None:
        try:
            path = self._cache_path(game_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(
                json.dumps(
                    {
                        "username": progress.username,
                        "unlocked_ids": sorted(progress.unlocked_ids),
                        "message": progress.message,
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        except OSError:
            return


def clear_ra_api_key(config_path: Path) -> None:
    username = retroarch_setting(config_path, "cheevos_username")
    KeyringCredentialStore().delete(username)


def get_ra_api_key(
    config_path: Path,
    prompt: Callable[[str], str] = prompt_ra_api_key,
) -> str:
    username = retroarch_setting(config_path, "cheevos_username")
    if not username:
        return ""
    store = KeyringCredentialStore()
    if not store.available:
        return ""
    stored = store.get(username)
    if stored:
        return stored
    api_key = prompt(username).strip()
    if api_key:
        store.set(username, api_key)
    return api_key


__all__ = [
    "BackgroundRAProgressProvider",
    "KEYRING_SERVICE",
    "RAProgress",
    "clear_ra_api_key",
    "get_ra_api_key",
    "load_ra_progress",
    "retroarch_setting",
]