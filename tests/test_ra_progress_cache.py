import json
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Callable

from retroarch_overlay.core.retroachievements import RAProgress
from retroarch_overlay.retroachievements import BackgroundRAProgressProvider


class BackgroundRAProgressProviderTests(unittest.TestCase):
    def test_returns_live_progress_without_blocking_on_loader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "retroarch.cfg"
            config.write_text('cheevos_username = "PlayerOne"\n', encoding="utf-8")
            release = threading.Event()

            def load(_config: Path, _game_id: int, _api_key: str) -> RAProgress:
                release.wait(1)
                return RAProgress("PlayerOne", frozenset({42}))

            provider = BackgroundRAProgressProvider(config, "key", root / "cache", loader=load)
            progress = provider(668)

            self.assertEqual(progress.message, "Loading RetroAchievements progress...")
            release.set()
            for _ in range(100):
                if progress.unlocked_ids == frozenset({42}):
                    break
                threading.Event().wait(0.01)
            self.assertEqual(progress.unlocked_ids, frozenset({42}))

    def test_uses_fresh_disk_cache_without_calling_loader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "retroarch.cfg"
            config.write_text('cheevos_username = "PlayerOne"\n', encoding="utf-8")
            provider = BackgroundRAProgressProvider(
                config,
                "key",
                root / "cache",
                loader=lambda *_args: self.fail("fresh cache should not load"),
            )
            path = provider._cache_path(668)
            path.parent.mkdir(parents=True)
            path.write_text(
                json.dumps({"username": "PlayerOne", "unlocked_ids": [7], "message": ""}),
                encoding="utf-8",
            )

            progress = provider(668)

            self.assertEqual(progress.unlocked_ids, frozenset({7}))

    def test_rechecks_after_the_ttl_and_keeps_progress_when_a_recheck_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            config = root / "retroarch.cfg"
            config.write_text('cheevos_username = "PlayerOne"\n', encoding="utf-8")
            now = [1000.0]
            answers = [RAProgress("PlayerOne", frozenset({1})), RAProgress("PlayerOne", frozenset({1, 2})),
                       RAProgress("PlayerOne", frozenset(), "Account progress unavailable: offline")]
            calls: list[int] = []

            def load(_config: Path, game_id: int, _api_key: str) -> RAProgress:
                calls.append(game_id)
                return answers[len(calls) - 1]

            def wait_for(condition: Callable[[], bool]) -> None:
                for _ in range(200):
                    if condition():
                        return
                    threading.Event().wait(0.01)
                self.fail("the refresh did not finish")

            provider = BackgroundRAProgressProvider(config, "key", root / "cache", cache_ttl_seconds=300,
                                                    loader=load, clock=lambda: now[0])
            progress = provider(668)
            wait_for(lambda: progress.unlocked_ids == frozenset({1}))
            now[0] += 60
            provider(668)  # still fresh: no second load
            threading.Event().wait(0.05)
            self.assertEqual(len(calls), 1)
            now[0] += 300
            self.assertIs(provider(668), progress)  # the same live object, refreshed in the background
            wait_for(lambda: progress.unlocked_ids == frozenset({1, 2}))
            now[0] += 301
            provider(668)
            wait_for(lambda: len(calls) == 3 and not provider._loading)
            threading.Event().wait(0.05)
            self.assertEqual((progress.unlocked_ids, progress.message), (frozenset({1, 2}), ""))


if __name__ == "__main__":
    unittest.main()