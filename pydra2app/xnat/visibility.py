"""Checks that a pipeline's outputs won't be visible to more XNAT users than the data
they were derived from.

Project-level resources of "protected" projects can be seen by every user of the XNAT
instance (unlike the project's subjects and sessions), so the outputs of dataset-level
commands mustn't be written to them. They can still be stored in project assets with
`assessor_outputs` (XNAT 1.10+), which follow the project's access rules."""

from __future__ import annotations

import tempfile
import typing as ty
from pathlib import Path

import xnat
from frametree.axes.medimage import MedImage
from frametree.core.frameset import FrameSet
from frametree.core.store import Store
from pydra2app.core.exceptions import Pydra2AppError

if ty.TYPE_CHECKING:
    from .command import XnatCommand

PROTECTED = "protected"


class ProtectedProjectOutputsError(Pydra2AppError):  # type: ignore[misc]
    """Raised when the outputs of a dataset-level command would be written to the
    project-level resources of a protected project, where all XNAT users can see them"""


def project_accessibility(xlogin: xnat.XNATSession, project_id: str) -> str:
    """The accessibility of an XNAT project

    Parameters
    ----------
    xlogin : xnat.XNATSession
        connection to the XNAT server
    project_id : str
        ID of the project

    Returns
    -------
    str
        "public", "protected" or "private"
    """
    response = xlogin.get(f"/data/projects/{project_id}/accessibility")
    return str(response.text).strip().lower()


def check_project_resource_outputs(
    xlogin: xnat.XNATSession, project_id: str, command_name: str
) -> None:
    """Refuses to write the outputs of a command to the project-level resources of a
    protected project, where they would be visible to all XNAT users

    Parameters
    ----------
    xlogin : xnat.XNATSession
        connection to the XNAT server
    project_id : str
        ID of the project the outputs would be written to
    command_name : str
        name of the command, for the error message

    Raises
    ------
    ProtectedProjectOutputsError
        if the project is protected
    """
    if project_accessibility(xlogin, project_id) == PROTECTED:
        raise ProtectedProjectOutputsError(
            f"Refusing to write the outputs of dataset-level command '{command_name}' "
            f"to project-level resources of '{project_id}', as it is a protected "
            "project, so its project-level resources are visible to all XNAT users. "
            "Enable 'assessor_outputs' in the command specification to store them in "
            "a project asset instead (requires XNAT 1.10+), or make the project "
            "private"
        )


def check_dataset_outputs(command: XnatCommand, address: str) -> None:
    """Within the container, checks that the outputs of a dataset-level command can
    be written to the project-level resources of the project it is run on (see
    `check_project_resource_outputs`). Commands that operate on other frequencies
    write their outputs to subjects or sessions, so aren't checked.

    Parameters
    ----------
    command : XnatCommand
        the command being run
    address : str
        the address of the frameset the command is run on, e.g. "xnat-cs//PROJECT"
    """
    if command.operates_on != MedImage.dataset:
        return
    store_name, project_id, _ = FrameSet.parse_id_str(address)
    store = Store.load(store_name, cache_dir=Path(tempfile.mkdtemp()))
    with store.connection:
        check_project_resource_outputs(store.connection, project_id, command.name)
