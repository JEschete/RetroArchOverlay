import logging
from pathlib import Path

from retroarch_overlay.core.contracts import GameContext
from retroarch_overlay.infrastructure.plugin_discovery import discover_plugin_repositories
from retroarch_overlay.infrastructure.plugin_loader import RepositoryAdapter
from retroarch_overlay.plugin_logging import ChangeLog, configure_plugin_log


def _plugin(root: Path) -> Path:
    repository = root / "logging-plugin"
    repository.mkdir(parents=True)
    (repository / "plugin.toml").write_text(
        '''schema_version = 1
plugin_id = "org.example.logging_plugin"
slug = "logging_plugin"
name = "Logging plugin"
api_version = 1
entry = "plugin.py"

[match]
cores = ["test_core"]
content_hints = ["logging"]
hashes = []
''',
        encoding="utf-8",
    )
    (repository / "plugin.py").write_text(
        "import logging\n"
        "from retroarch_overlay.models import OverlaySnapshot\n"
        "LOGGER = logging.getLogger(__name__)\n"
        "class Adapter:\n"
        "    name = 'Logging plugin'\n"
        "    def snapshot(self, memory):\n"
        "        LOGGER.debug('polled %s', memory)\n"
        "        LOGGER.warning('something odd')\n"
        "        return OverlaySnapshot(self.name, 'ok', ())\n"
        "class Plugin:\n"
        "    def create(self, context): return Adapter()\n"
        "PLUGIN = Plugin()\n",
        encoding="utf-8",
    )
    return repository


def _flush(name: str) -> None:
    for handler in logging.getLogger(name).handlers:
        handler.flush()


def test_loader_gives_every_plugin_its_own_log_file(tmp_path: Path) -> None:
    root = tmp_path / "plugins"
    _plugin(root)
    (repository,) = discover_plugin_repositories((root,)).repositories
    state = tmp_path / "state"
    wrapper = RepositoryAdapter(repository, GameContext(repository_root=repository.repository_root,
                                                        state_directory=state))
    adapter = wrapper._load_adapter()
    log = state / "logging_plugin.log"
    assert not log.exists()  # nothing logged yet: no empty file
    adapter.snapshot("frame 1")
    _flush(type(adapter).__module__.split(".")[0])
    text = log.read_text(encoding="utf-8")
    assert "DEBUG" in text and "polled frame 1" in text and "something odd" in text


def test_host_file_gets_info_and_up_unless_diagnostics(tmp_path: Path) -> None:
    host = logging.getLogger("retroarch_overlay")
    captured: list[logging.LogRecord] = []
    capture = logging.Handler(logging.DEBUG)
    capture.emit = captured.append  # type: ignore[method-assign]
    host.addHandler(capture)
    try:
        path = configure_plugin_log("example_plugin_root", tmp_path, "example.log")
        logger = logging.getLogger("example_plugin_root.part")
        logger.debug("detail")
        logger.info("summary")
        assert [record.getMessage() for record in captured] == ["summary"]
        assert configure_plugin_log("example_plugin_root", tmp_path, "example.log", diagnostics=True) == path
        logger.debug("detail again")
        assert captured[-1].getMessage() == "detail again"
        file_handlers = [handler for handler in logging.getLogger("example_plugin_root").handlers
                         if isinstance(handler, logging.FileHandler)]
        assert len(file_handlers) == 1  # configuring twice does not duplicate the file
        _flush("example_plugin_root")
        assert "detail" in path.read_text(encoding="utf-8")
    finally:
        host.removeHandler(capture)
        for handler in list(logging.getLogger("example_plugin_root").handlers):
            handler.close()
            logging.getLogger("example_plugin_root").removeHandler(handler)


def test_change_log_writes_only_changes() -> None:
    messages: list[str] = []
    logger = logging.getLogger("change_log_test")
    logger.setLevel(logging.DEBUG)
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda record: messages.append(record.getMessage())  # type: ignore[method-assign]
    logger.addHandler(handler)
    try:
        changes = ChangeLog(logger)
        assert changes.changed("writes", "off", logging.INFO, "writes %s", "off")
        assert not changes.changed("writes", "off", logging.INFO, "writes %s", "off")
        changes.forget("writes")
        assert changes.changed("writes", "off", logging.INFO, "writes %s", "off")
        assert messages == ["writes off", "writes off"]
    finally:
        logger.removeHandler(handler)
