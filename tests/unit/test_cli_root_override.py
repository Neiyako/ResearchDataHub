"""--root 必须同时改写实际存储配置（issue #9）。"""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from researchdatahub.cli._services import load_context
from researchdatahub.cli.main import app

REPO = Path(__file__).resolve().parents[2]
DEFAULTS = REPO / "configs" / "defaults.yaml"
runner = CliRunner()


def test_root_override_updates_storage_config(tmp_path: Path) -> None:
    config = tmp_path / "defaults.yaml"
    config.write_text(
        DEFAULTS.read_text(encoding="utf-8").replace(
            'root: "~/.rdh"', f'root: "{tmp_path / "cfg"}"'
        ),
        encoding="utf-8",
    )
    root = tmp_path / "override"
    result = runner.invoke(
        app, ["db", "init", "--config", str(config), "--root", str(root)]
    )
    assert result.exit_code == 0, result.output

    context = load_context(config_path=config, storage_root=str(root))
    assert context.storage_root == root.resolve()
    assert Path(context.app_config.defaults.storage.root).resolve() == root.resolve()
