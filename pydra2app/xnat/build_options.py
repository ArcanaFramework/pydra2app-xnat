"""Options that configure how XNAT images are built, which are passed as options of
`pydra2app make xnat` rather than being set in the (target-neutral) spec"""

from __future__ import annotations

import attrs
from attrs.validators import instance_of

from pydra2app.core.image import BuildOptions


@attrs.define(frozen=True, kw_only=True)
class XnatBuildOptions(BuildOptions):  # type: ignore[misc]
    """Options that configure how the images are built for XNAT, applied to every
    command of the image

    Parameters
    ----------
    assessor_outputs : bool
        whether the outputs of the commands are stored in XNAT assessors (or in
        project assets for dataset-level commands), which follow the access rules of
        the project, rather than in resources (requires XNAT 1.10+, falling back to
        resources for earlier versions)
    internal_upload : bool
        whether the outputs of the commands are uploaded by the container service's
        internal uploader, rather than via the API (subject-level commands always use
        the API, as the container service can't mount subjects). Can't be combined
        with `assessor_outputs`
    """

    assessor_outputs: bool = attrs.field(
        default=False,
        validator=instance_of(bool),
        metadata={
            "help": (
                "Store the outputs of the commands in XNAT assessors (or project "
                "assets for dataset-level commands), which follow the access rules of "
                "the project, rather than in resources (requires XNAT 1.10+, falling "
                "back to resources for earlier versions)"
            )
        },
    )
    internal_upload: bool = attrs.field(
        default=False,
        validator=instance_of(bool),
        metadata={
            "help": (
                "Upload the outputs of the commands with the container service's "
                "internal uploader rather than via the API (subject-level commands "
                "always use the API). Can't be combined with --assessor-outputs"
            )
        },
    )

    def __attrs_post_init__(self) -> None:
        if self.assessor_outputs and self.internal_upload:
            raise ValueError(
                "--assessor-outputs can't be combined with --internal-upload, as "
                "assessor outputs are uploaded via the API"
            )
