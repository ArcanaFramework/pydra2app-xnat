import random
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from frametree.axes.medimage import MedImage
from frametree.xnat import Xnat

from pydra2app.xnat.visibility import (
    ProtectedProjectOutputsError,
    check_dataset_outputs,
    check_project_resource_outputs,
    project_accessibility,
)


class AccessibilityXnat:
    """Stands in for an XNAT connection that only reports project accessibility"""

    def __init__(self, accessibility: str) -> None:
        self.accessibility = accessibility
        self.paths: list[str] = []

    def get(self, path: str, **kwargs):
        self.paths.append(path)
        return SimpleNamespace(text=self.accessibility + "\n")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_project_accessibility():
    xlogin = AccessibilityXnat("Protected")
    assert project_accessibility(xlogin, "PROJ") == "protected"
    assert xlogin.paths == ["/data/projects/PROJ/accessibility"]


@pytest.mark.parametrize("accessibility", ["private", "public"])
def test_project_resource_outputs_allowed(accessibility):
    check_project_resource_outputs(AccessibilityXnat(accessibility), "PROJ", "cmd")


def test_project_resource_outputs_refused_on_protected_project():
    with pytest.raises(ProtectedProjectOutputsError, match="protected project"):
        check_project_resource_outputs(AccessibilityXnat("protected"), "PROJ", "cmd")


def _command(operates_on):
    return SimpleNamespace(operates_on=operates_on, name="cmd")


def test_dataset_outputs_checked_in_container():
    store = SimpleNamespace(connection=AccessibilityXnat("protected"))
    with patch("pydra2app.xnat.visibility.Store.load", return_value=store):
        with pytest.raises(ProtectedProjectOutputsError):
            check_dataset_outputs(_command(MedImage.dataset), "xnat-cs//PROJ")
    assert store.connection.paths == ["/data/projects/PROJ/accessibility"]


@pytest.mark.parametrize("operates_on", [MedImage.session, MedImage.subject])
def test_non_dataset_outputs_not_checked(operates_on):
    with patch("pydra2app.xnat.visibility.Store.load") as load:
        check_dataset_outputs(_command(operates_on), "xnat-cs//PROJ")
    load.assert_not_called()


@pytest.mark.parametrize(
    "accessibility,refused",
    [("private", False), ("protected", True), ("public", False)],
)
def test_project_accessibility_on_xnat(
    xnat_repository: Xnat, run_prefix: str, accessibility: str, refused: bool
):
    """The accessibility endpoint reports the visibility set on a real project"""
    project_id = (
        run_prefix + "vis" + accessibility[:4] + hex(random.getrandbits(16))[2:]
    )
    with xnat_repository.connection as xlogin:
        xlogin.put(f"/data/archive/projects/{project_id}")
        xlogin.put(f"/data/projects/{project_id}/accessibility/{accessibility}")
        assert project_accessibility(xlogin, project_id) == accessibility
        if refused:
            with pytest.raises(ProtectedProjectOutputsError):
                check_project_resource_outputs(xlogin, project_id, "cmd")
        else:
            check_project_resource_outputs(xlogin, project_id, "cmd")
