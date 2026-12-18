from pathlib import Path
from unittest.mock import patch

from click.testing import CliRunner
from frametree.core.utils import show_cli_trace

import pydra2app.core.cli as core_cli
from pydra2app.core.cli import make
from pydra2app.xnat import XnatApp
from pydra2app.xnat.build_options import XnatBuildOptions


def test_make_lists_xnat_target():
    result = CliRunner().invoke(make, ["--help"])
    assert result.exit_code == 0, show_cli_trace(result)
    assert "xnat" in result.output


def test_make_xnat_help_lists_build_options():
    result = CliRunner().invoke(make, ["xnat", "--help"])
    assert result.exit_code == 0, show_cli_trace(result)
    assert "--assessor-outputs / --no-assessor-outputs" in result.output
    assert "--internal-upload / --no-internal-upload" in result.output


def test_make_xnat_passes_build_options(tmp_path: Path):
    with patch.object(core_cli, "_make") as mock_make:
        result = CliRunner().invoke(make, ["xnat", str(tmp_path), "--assessor-outputs"])
    assert result.exit_code == 0, show_cli_trace(result)
    kwargs = mock_make.call_args.kwargs
    assert kwargs["target_cls"] is XnatApp
    assert kwargs["build_options"] == XnatBuildOptions(assessor_outputs=True)


def test_make_xnat_rejects_incompatible_build_options(tmp_path: Path):
    with patch.object(core_cli, "_make") as mock_make:
        result = CliRunner().invoke(
            make,
            ["xnat", str(tmp_path), "--assessor-outputs", "--internal-upload"],
        )
    assert result.exit_code == 2
    assert "can't be combined" in result.output
    mock_make.assert_not_called()
