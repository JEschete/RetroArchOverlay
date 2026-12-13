import importlib
import sys
from unittest.mock import Mock, patch

import pytest

from retroarch_overlay.main import build_parser, run_qt_overlay


def test_parser_rejects_removed_ui_selector() -> None:
    assert not hasattr(build_parser().parse_args([]), "ui")
    with pytest.raises(SystemExit):
        build_parser().parse_args(["--ui"])


@pytest.mark.parametrize(("flags", "enabled"), (((), True), (("--no-ff2-practice-writes",), False),
                                                (("--host", "192.0.2.10"), False)))
def test_direct_ff2_launch_enables_local_writes_even_with_hardcore(tmp_path, monkeypatch, flags, enabled) -> None:
    module = importlib.import_module("retroarch_overlay.main")
    (tmp_path / "plugin.py").write_text("", encoding="utf-8")
    (tmp_path / "plugin.toml").write_text(
        'schema_version = 1\nplugin_id = "org.example.ff2"\nslug = "ff2_nes"\n'
        'name = "Final Fantasy II"\napi_version = 1\nentry = "plugin.py"\n',
        encoding="utf-8",
    )
    config = tmp_path / "retroarch.cfg"
    config.write_text('cheevos_enable = "true"\ncheevos_hardcore_mode_enable = "true"\n', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["overlay", "--plugin-dir", str(tmp_path), "--retroarch-config", str(config), *flags])
    monkeypatch.setattr(module, "configure_logging", Mock())
    monkeypatch.setattr(module, "get_ra_api_key", Mock(return_value=""))
    run = Mock(return_value=0)
    monkeypatch.setattr(module, "run_qt_overlay", run)

    assert module.main() == 0
    client = run.call_args.args[0]._client
    assert client.practice_writes is enabled
    assert config.read_text(encoding="utf-8") == 'cheevos_enable = "true"\ncheevos_hardcore_mode_enable = "true"\n'


def test_qt_overlay_starts_window() -> None:
    settings = Mock()
    settings.theme.return_value = "dark"
    controller = Mock()
    with patch("retroarch_overlay.presentation.qt.create_qt_application") as create:
        with patch("retroarch_overlay.presentation.qt.apply_qt_theme") as apply_theme:
            with patch("retroarch_overlay.presentation.qt.QtOverlayWindow") as window_type:
                create.return_value.exec.return_value = 17
                result = run_qt_overlay(controller, 0.8, settings)

    assert result == 17
    apply_theme.assert_called_once_with(create.return_value, "dark")
    window_type.assert_called_once_with(controller, opacity=0.8, settings=settings)
    window_type.return_value.start.assert_called_once_with()


@pytest.mark.parametrize(("flags", "expected"), (
    (("--no-ff2-practice-writes",), {"ff3_nes"}),
    (("--no-ff3-practice-writes",), {"ff2_nes"}),
    (("--host", "192.0.2.10"), set()),
))
def test_ff3_practice_permission_is_local_and_independent(tmp_path, monkeypatch, flags, expected):
    module = importlib.import_module("retroarch_overlay.main")
    for slug in ("ff2_nes", "ff3_nes"):
        root = tmp_path / slug
        root.mkdir()
        (root / "plugin.py").touch()
        (root / "plugin.toml").write_text(
            f'schema_version = 1\nplugin_id = "org.test.{slug}"\nslug = "{slug}"\n'
            f'name = "{slug}"\napi_version = 1\nentry = "plugin.py"\n')
    monkeypatch.setattr(sys, "argv", ["overlay", "--plugin-dir", str(tmp_path), *flags])
    monkeypatch.setattr(module, "configure_logging", Mock())
    monkeypatch.setattr(module, "get_ra_api_key", Mock(return_value=""))
    run = Mock(return_value=0)
    monkeypatch.setattr(module, "run_qt_overlay", run)
    wrapped = Mock(wraps=module.RepositoryAdapter)
    monkeypatch.setattr(module, "RepositoryAdapter", wrapped)
    assert module.main() == 0
    for invocation in wrapped.call_args_list:
        repo, context = invocation.args
        slug = repo.manifest.slug
        allowed = {key for key, value in context.settings.items() if key.endswith("_writes") and value}
        assert allowed == ({f"allow_{slug[:3]}_writes"} if slug in expected else set())
    assert len(wrapped.call_args_list) == 2
    assert run.call_args.args[0]._client.practice_writes is bool(expected)