from __future__ import annotations

import re
import shlex
import typing as ty

import attrs
from fileformats.core import to_mime
from frametree.axes.medimage import MedImage
from frametree.core.axes import Axes
from frametree.core.utils import path2label
from frametree.xnat import XnatViaCS
from pydra.utils.typing import is_fileset_or_union, is_optional, optional_type

from pydra2app.core.command.base import ContainerCommand
from pydra2app.core.exceptions import Pydra2AppUnresolvedTaskError
from pydra2app.core.utils import logger

from .build_options import XnatBuildOptions

if ty.TYPE_CHECKING:
    from .image import XnatApp


@attrs.define(kw_only=True, auto_attribs=False)
class XnatCommand(ContainerCommand):  # type: ignore[misc]

    # NB: only the type of the inherited `image` field is narrowed here, rather than
    # redefining the field, as that would move it after `task` in the order the fields
    # are initialised, and it needs to be set before the task is loaded (see
    # `App.can_defer_task`)
    image: XnatApp

    # Hard-code the axes of XNAT commands to be medimage
    AXES: ty.Optional[ty.Type[Axes]] = MedImage

    # Name of the wrapper's external input for the XNAT object the command is
    # launched against, which is also the "root" in Container Service launch URLs
    XNAT_ROOT_INPUTS = {
        MedImage.session: "SESSION",
        MedImage.subject: "SUBJECT",
        MedImage.dataset: "PROJECT",
    }

    @property
    def xnat_root_input(self) -> str:
        return self.XNAT_ROOT_INPUTS[self.operates_on]

    def uses_internal_upload(self, build_options: XnatBuildOptions) -> bool:
        """Whether outputs are uploaded by the container service's internal uploader,
        when it is enabled by the build options. Subject-level commands always fall
        back to the API, as the container service can't mount subjects (so their
        inputs are already retrieved via the API too)"""
        return build_options.internal_upload and self.operates_on != MedImage.subject

    def make_json(
        self, build_options: ty.Optional[XnatBuildOptions] = None
    ) -> ty.Dict[str, ty.Any]:
        """Constructs the XNAT CS "command" JSON config, which specifies how XNAT
        should handle the containerised pipeline

        Parameters
        ----------
        build_options : XnatBuildOptions, optional
            options that configure how the image is built for XNAT, by default the
            defaults of `XnatBuildOptions`

        Returns
        -------
        dict
            XNAT container service command specification in JSON-like dict, which can be
            stored within the "org.nrg.commands" label of the container to allow the
            images to be automatically recognised.

        Raises
        ------
        Pydra2AppUnresolvedTaskError
            if the command's task can't be imported in the current environment, and
            therefore the inputs/outputs of the command can't be introspected
        """
        if self.deferred:
            raise Pydra2AppUnresolvedTaskError(
                f"Cannot generate the command JSON for '{self.name}' because its task, "
                f"{self.task}, can't be imported in the current environment"
            )

        if build_options is None:
            build_options = XnatBuildOptions()

        cmd_json = self.init_command_json()

        if build_options.assessor_outputs:
            from .assessors import METADATA_KEY, assessor_definition

            cmd_json["command-metadata"] = {METADATA_KEY: assessor_definition(self)}

        input_args = self.add_input_fields(cmd_json)

        param_args = self.add_parameter_fields(cmd_json)

        output_args = self.add_output_fields(cmd_json, build_options)

        flag_arg = self.add_pydra2app_flags_field(cmd_json)

        xnat_input_args = self.add_inputs_from_xnat(cmd_json)

        cmd_json["command-line"] = " ".join(
            self.image.activate_conda()
            + ["pydra2app", "ext", "xnat", "cs-entrypoint", "xnat-cs//[PROJECT_ID]"]
            + input_args
            + output_args
            + param_args
            + xnat_input_args
            + ["--command", self.name, flag_arg]
            + (["--assessor-outputs"] if build_options.assessor_outputs else []),
        )

        return cmd_json

    def init_command_json(self) -> ty.Dict[str, ty.Any]:
        """Initialises the command JSON that specifies to the XNAT Cs how the command
        should be run

        Returns
        -------
        ty.Dict[str, *]
            the JSON-like dictionary to specify the command to the XNAT CS
        """

        cmd_json = {
            "name": f"{self.image.name}.{self.name}",
            "description": (f"{self.name} {self.image.version}: {self.image.title}"),
            "label": f"{self.name} ({self.image.version})",
            "schema-version": "1.0",
            "image": self.image.reference,
            "index": self.image.registry,
            "datatype": "docker",
            # "command-line": cmdline,
            "override-entrypoint": True,
            # User-provided values are passed to the command line via environment
            # variables (see `_env_var_arg`)
            "environment-variables": {},
            "mounts": [
                {"name": "in", "writable": False, "path": str(XnatViaCS.INPUT_MOUNT)},
                {"name": "out", "writable": True, "path": str(XnatViaCS.OUTPUT_MOUNT)},
                {  # Saves the Pydra-cache directory outside of the container for easier debugging
                    "name": "work",
                    "writable": True,
                    "path": str(XnatViaCS.WORK_MOUNT),
                },
            ],
            "ports": {},
            "inputs": [],  # inputs_json,
            "outputs": [],  # outputs_json,
            "xnat": [
                {
                    "name": self.name,
                    "description": (
                        f"{self.image.title} {self.image.version} ({self.name})"
                        if len(self.image.commands) > 1
                        else f"{self.image.title} {self.image.version}"
                    ),
                    "contexts": [],  # context,
                    "external-inputs": [],  # external_inputs,
                    "derived-inputs": [],  # derived_inputs,
                    "output-handlers": [],  # output_handlers,
                }
            ],
        }

        return cmd_json

    def add_input_fields(self, cmd_json: ty.Dict[str, ty.Any]) -> ty.List[str]:
        """Adds pipeline inputs to the command JSON

        Parameters
        ----------
        cmd_json : dict
            JSON-like dictionary to be passed to the XNAT container service to specify
            how to run a command

        Returns
        -------
        list[str]
            list of arguments to be appended to the command line
        """
        # Add task inputs to inputs JSON specification
        cmd_args = []
        for src in self.sources:
            replacement_key = f"[{src.name.upper()}_INPUT]"
            if is_fileset_or_union(src.type):
                column_datatype = src.type
                desc = (
                    f"Match resource ({to_mime(column_datatype, official=False)}) "
                    f"[SCAN-TYPE]: {src.help} "
                )
                input_type = "string"
            else:
                desc = f"Match field ({src.type}) [FIELD-NAME]: {src.help} "
                input_type = self.COMMAND_INPUT_TYPES.get(src.type, "string")
            cmd_json["inputs"].append(
                {
                    "name": self.path2xnatname(src.name),
                    "description": desc,
                    "type": input_type,
                    "default-value": f"<{src.name}>",  # the column of the same name
                    "required": src.mandatory,
                    "user-settable": True,
                    "replacement-key": replacement_key,
                }
            )
            cmd_args.append(
                f"--input {shlex.quote(src.name)} "
                + self._env_var_arg(cmd_json, "INPUT", src.name, replacement_key)
            )

        return cmd_args

    def add_parameter_fields(self, cmd_json: ty.Dict[str, ty.Any]) -> ty.List[str]:

        # Add parameters as additional inputs to inputs JSON specification
        cmd_args = []
        for param in self.parameters:

            desc = f"Parameter ({param.type}): " + param.help

            replacement_key = f"[{param.name.upper()}_PARAM]"

            cmd_json["inputs"].append(
                {
                    "name": param.name,
                    "description": desc,
                    "type": self.COMMAND_INPUT_TYPES.get(param.type, "string"),
                    "default-value": (
                        param._field_object.default
                        if param._field_object.default
                        and not hasattr(param._field_object.default, "factory")
                        else ""
                    ),
                    "required": param.mandatory,
                    "user-settable": True,
                    "replacement-key": replacement_key,
                }
            )
            cmd_args.append(
                f"--parameter {shlex.quote(param.name)} "
                + self._env_var_arg(cmd_json, "PARAM", param.name, replacement_key)
            )

        return cmd_args

    def add_output_fields(
        self, cmd_json: ty.Dict[str, ty.Any], build_options: XnatBuildOptions
    ) -> ty.List[str]:

        input_names = [i["name"] for i in cmd_json["inputs"]]
        uses_internal_upload = self.uses_internal_upload(build_options)
        if build_options.internal_upload and not uses_internal_upload:
            logger.info(
                "Outputs of %s-level command '%s' will be uploaded via the API, as "
                "internal upload isn't supported at that level",
                self.operates_on,
                self.name,
            )
        # Set up output handlers and arguments
        cmd_args = []
        for sink in self.sinks:
            if (
                not is_fileset_or_union(sink.type)
                and not build_options.assessor_outputs
            ):
                logger.debug("Skipping sink %s, not a fileset", sink.name)
                continue
            sink_type = (
                optional_type(sink.type) if is_optional(sink.type) else sink.type
            )
            out_fname = sink.name + (getattr(sink_type, "ext", None) or "")

            desc = (
                f"Output ({to_mime(sink_type, official=False)}"
                + (", optional" if is_optional(sink.type) else "")
                + "): "
                + sink.help
            )
            # Set the path to the
            if uses_internal_upload and not is_optional(sink.type):
                cmd_json["outputs"].append(
                    {
                        "name": sink.name,
                        "description": desc,
                        "required": True,
                        "mount": "out",
                        "path": out_fname,
                        "glob": None,
                    }
                )
                cmd_json["xnat"][0]["output-handlers"].append(
                    {
                        "name": f"{sink.name}-resource",
                        "accepts-command-output": sink.name,
                        "via-wrapup-command": None,
                        "as-a-child-of": self.xnat_root_input,
                        "type": "Resource",
                        # Shame that the "label" sink is fixed, would be good to append
                        # the "dataset_name" to it as we do in the API put. Might be worth
                        # just dropping XNAT outputs and just using API
                        "label": path2label(sink.name),
                        "format": sink_type.mime_like,
                    }
                )
                cmd_args.append(
                    f"--output {shlex.quote(sink.name)} {shlex.quote(sink.name)}"
                )
            else:
                if sink.name in input_names:
                    raise ValueError(
                        "Cannot create output field with the same name as an input "
                        f"{sink.name!r}, you can work around this problem by fixing "
                        "the input field in the command's configuration if it is ok to "
                        "fix."
                    )
                replacement_key = f"[{sink.name.upper()}_OUTPUT]"
                cmd_json["inputs"].append(
                    {
                        "name": sink.name,
                        "description": desc,
                        "type": self.COMMAND_INPUT_TYPES.get(sink_type, "string"),
                        "default-value": sink.name,
                        "required": False,
                        "user-settable": True,
                        "replacement-key": replacement_key,
                    }
                )
                cmd_args.append(
                    f"--output {shlex.quote(sink.name)} "
                    + self._env_var_arg(cmd_json, "OUTPUT", sink.name, replacement_key)
                )

        if uses_internal_upload:
            cmd_args.append("--internal-upload")

        return cmd_args

    def add_pydra2app_flags_field(self, cmd_json: ty.Dict[str, ty.Any]) -> str:

        # Add input for dataset name
        FLAGS_KEY = "#PYDRA2APP_FLAGS#"
        cmd_json["inputs"].append(
            {
                "name": "pydra2app_flags",
                "description": "Flags passed to `run-pydra2app-pipeline` command",
                "type": "string",
                "default-value": (
                    "--worker cf "
                    "--work /wl "  # noqa NB: work dir moved inside container due to file-locking issue on some mounted volumes (see https://github.com/tox-dev/py-filelock/issues/147)
                    "--dataset-name default "
                    f"--export-work {XnatViaCS.WORK_MOUNT} "
                    "--logger frametree info "
                    "--logger frametree-xnat info "
                    "--logger pydra2app info "
                    "--logger pydra2app-xnat info "
                ),
                "required": False,
                "user-settable": True,
                "replacement-key": FLAGS_KEY,
            }
        )

        return FLAGS_KEY

    def add_inputs_from_xnat(self, cmd_json: ty.Dict[str, ty.Any]) -> ty.List[str]:

        # Define the fixed subject>session dataset hierarchy of XNAT, i.e. the data
        # tree contains two levels, one for subjects and the other for sessions
        cmd_args = ["--dataset-hierarchy subject,session"]

        # Create Project input that can be passed to the command line, which will
        # be populated by inputs derived from the XNAT object passed to the pipeline
        cmd_json["inputs"].append(
            {
                "name": "PROJECT_ID",
                "description": "Project ID",
                "type": "string",
                "required": True,
                "user-settable": False,
                "replacement-key": "[PROJECT_ID]",
            }
        )

        # Access session via Container service args and derive
        if self.operates_on == MedImage.session:
            # Set the object the pipeline is to be run against
            cmd_json["xnat"][0]["contexts"] = ["xnat:imageSessionData"]
            # Create Session input that  can be passed to the command line, which
            # will be populated by inputs derived from the XNAT session object
            # passed to the pipeline.
            cmd_json["inputs"].extend(
                [
                    {
                        "name": "SESSION_LABEL",
                        "description": "Imaging session label",
                        "type": "string",
                        "required": True,
                        "user-settable": False,
                        "replacement-key": "[SESSION_LABEL]",
                    },
                    {
                        "name": "SUBJECT_LABEL",
                        "description": "Subject label",
                        "type": "string",
                        "required": True,
                        "user-settable": False,
                        "replacement-key": "[SUBJECT_LABEL]",
                    },
                ]
            )

            # Access the session XNAT object passed to the pipeline
            cmd_json["xnat"][0]["external-inputs"] = [
                {
                    "name": "SESSION",
                    "description": "Imaging session",
                    "type": "Session",
                    "source": None,
                    "default-value": None,
                    "required": True,
                    "replacement-key": None,
                    "sensitive": None,
                    "provides-value-for-command-input": None,
                    "provides-files-for-command-mount": "in",
                    "via-setup-command": None,
                    "user-settable": False,
                    "load-children": True,
                }
            ]
            # Access to project ID and session label from session XNAT object
            cmd_json["xnat"][0]["derived-inputs"] = [
                {
                    "name": "__SESSION_LABEL__",
                    "type": "string",
                    "derived-from-wrapper-input": "SESSION",
                    "derived-from-xnat-object-property": "label",
                    "provides-value-for-command-input": "SESSION_LABEL",
                    "user-settable": False,
                },
                {
                    "name": "__SUBJECT_ID__",
                    "type": "string",
                    "derived-from-wrapper-input": "SESSION",
                    "derived-from-xnat-object-property": "subject-id",
                    "provides-value-for-command-input": "SUBJECT_LABEL",
                    "user-settable": False,
                },
                {
                    "name": "__PROJECT_ID__",
                    "type": "string",
                    "derived-from-wrapper-input": "SESSION",
                    "derived-from-xnat-object-property": "project-id",
                    "provides-value-for-command-input": "PROJECT_ID",
                    "user-settable": False,
                },
            ]

            # Add specific session to process to command line args
            cmd_args.extend(
                [
                    "--ids [SESSION_LABEL]",
                    # "--single-row [SUBJECT_LABEL],[SESSION_LABEL]",
                ]
            )

        else:
            if self.operates_on not in (MedImage.subject, MedImage.dataset):
                raise NotImplementedError(
                    "Wrapper currently only supports session-, subject- and "
                    f"dataset-level pipelines (not {self.operates_on})"
                )
            is_subject = self.operates_on == MedImage.subject
            parent = self.xnat_root_input
            cmd_json["xnat"][0]["contexts"] = [
                "xnat:subjectData" if is_subject else "xnat:projectData"
            ]
            cmd_json["xnat"][0]["external-inputs"] = [
                {
                    "name": parent,
                    "description": parent.capitalize(),
                    "type": parent.capitalize(),
                    "required": True,
                    # CS cannot mount subjects; FrameTree retrieves their inputs by API.
                    "provides-files-for-command-mount": None if is_subject else "in",
                    "user-settable": False,
                    "load-children": True,
                }
            ]
            cmd_json["xnat"][0]["derived-inputs"] = [
                {
                    "name": "__PROJECT_ID__",
                    "type": "string",
                    "derived-from-wrapper-input": parent,
                    "derived-from-xnat-object-property": (
                        "project-id" if is_subject else "id"
                    ),
                    "provides-value-for-command-input": "PROJECT_ID",
                    "user-settable": False,
                }
            ]
            if is_subject:
                cmd_json["inputs"].append(
                    {
                        "name": "SUBJECT_LABEL",
                        "description": "Subject label",
                        "type": "string",
                        "required": True,
                        "user-settable": False,
                        "replacement-key": "[SUBJECT_LABEL]",
                    }
                )
                cmd_json["xnat"][0]["derived-inputs"].append(
                    {
                        "name": "__SUBJECT_LABEL__",
                        "type": "string",
                        "derived-from-wrapper-input": parent,
                        "derived-from-xnat-object-property": "label",
                        "provides-value-for-command-input": "SUBJECT_LABEL",
                        "user-settable": False,
                    }
                )
                cmd_args.append(
                    "--ids "
                    + self._env_var_arg(
                        cmd_json, "ROW", "SUBJECT_LABEL", "[SUBJECT_LABEL]"
                    )
                )

        return cmd_args

    @staticmethod
    def _env_var_arg(
        cmd_json: ty.Dict[str, ty.Any], kind: str, name: str, replacement_key: str
    ) -> str:
        """Registers an environment variable in the command JSON that the XNAT CS will
        set to the value of the given replacement key, and returns a reference to it to
        be inserted into the command line.

        The XNAT CS substitutes input values into the command line without escaping
        them, and then runs it via `/bin/sh -c` (when "override-entrypoint" is set), so
        values containing quotes or other special characters could otherwise break (or
        inject into) the command. Values of environment variables aren't parsed by the
        shell, and referencing them within double quotes passes each one through as a
        single argument, whatever characters it contains.

        Parameters
        ----------
        cmd_json : dict
            JSON-like dictionary to be passed to the XNAT container service
        kind : str
            the kind of value, e.g. "INPUT", "PARAM" or "OUTPUT"
        name : str
            the name of the input/parameter/output
        replacement_key : str
            the replacement key of the command input that provides the value

        Returns
        -------
        str
            the double-quoted reference to the environment variable
        """
        env_var = f"PYDRA2APP_{kind}_" + re.sub(r"[^A-Z0-9]+", "_", name.upper())
        env_vars = cmd_json["environment-variables"]
        if env_var in env_vars:
            raise ValueError(
                f"Environment variable name clash for {kind.lower()} {name!r} "
                f"({env_var!r})"
            )
        env_vars[env_var] = replacement_key
        return f'"${env_var}"'

    @classmethod
    def path2xnatname(cls, path: str) -> str:
        return re.sub(r"[^a-zA-Z0-9_]+", "_", path)

    COMMAND_INPUT_TYPES = {bool: "bool", str: "string", int: "number", float: "number"}
    VALID_FREQUENCIES = (MedImage.session, MedImage.subject, MedImage.dataset)
