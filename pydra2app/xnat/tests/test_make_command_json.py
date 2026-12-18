import json
import os
import shlex
import subprocess
import sys
import typing as ty
from copy import deepcopy
from importlib.util import find_spec
from pathlib import Path

import docker
import pytest
import yaml
from frametree.core.utils import show_cli_trace

from pydra2app.core.exceptions import Pydra2AppUnresolvedTaskError
from pydra2app.xnat.cli.deploy import make_command_json
from pydra2app.xnat.build_options import XnatBuildOptions
from pydra2app.xnat.image import XnatApp

# A task from a package that is published on PyPI (and therefore installable within the
# image) but is unlikely to be installed in the environment the image is built from.
# Since the task can't be imported on the build host, the command JSON it describes can
# only be generated inside the image, once the package has been installed in it
# Defined here rather than taken from the session-scoped 'command_spec' fixture, as
# that dict is shared with every other test in the session, and the fields of the command
# JSON asserted on below depend on exactly what it contains
CONCATENATE_COMMAND_SPEC = {
    "task": "frametree.testing.tasks:Concatenate",
    "operates_on": "medimage/session",
}

UNRESOLVABLE_TASK_PACKAGE = "pydra-tasks-afni"
UNRESOLVABLE_TASK = "pydra.tasks.afni.v25.preprocess.automask:Automask"
# 'simplejson' is imported by the AFNI tasks but isn't declared as a dependency of the
# package, so it needs to be installed in the image alongside it
UNRESOLVABLE_TASK_PIP_PACKAGES = [UNRESOLVABLE_TASK_PACKAGE, "simplejson"]
# The sources, sinks and parameters of the unresolvable task, explicitly specified so
# that they can only be applied to the task within the image
UNRESOLVABLE_COMMAND_SPEC = {
    "task": UNRESOLVABLE_TASK,
    "operates_on": "medimage/session",
    # 'outputtype' is hard-coded as it doesn't map onto an XNAT command input type
    "configuration": {"outputtype": "NIFTI_GZ"},
    "sources": {"in_file": {"help": "the image to generate the mask from"}},
    "sinks": {"out_file": {"type": "medimage/nifti-gz"}},
    "parameters": ["clfrac", "dilate"],
}
ORG = "an-org"


def image_spec(
    command_spec: ty.Dict[str, ty.Any], **kwargs: ty.Any
) -> ty.Dict[str, ty.Any]:
    """Wrap a command spec in the specification of the image that contains it"""
    spec = {
        "title": "a command to test the generation of command JSONs",
        "version": "1.0",
        "commands": {"test-command": command_spec},
        "authors": [{"name": "Some One", "email": "some.one@an.email.org"}],
        "docs": {
            "info_url": "http://a-command.readthefakedocs.io",
        },
    }
    spec.update(kwargs)
    return spec


def save_spec(spec: ty.Dict[str, ty.Any], spec_path: Path) -> Path:
    with open(spec_path, "w") as f:
        yaml.dump(spec, f)
    return spec_path


def test_make_command_json_with_build_options(
    work_dir: Path,
    cli_runner: ty.Callable[..., ty.Any],
) -> None:
    """Build options passed to the CLI should be applied to the generated JSON, and
    unrecognised ones rejected"""

    spec_path = save_spec(
        image_spec(deepcopy(CONCATENATE_COMMAND_SPEC)), work_dir / "test-image.yaml"
    )
    output_path = work_dir / "test-command.json"

    result = cli_runner(
        make_command_json,
        [
            str(spec_path),
            "test-command",
            str(output_path),
            "--internal-upload",
        ],
    )
    assert result.exit_code == 0, show_cli_trace(result)
    with open(output_path) as f:
        command_json = json.load(f)
    assert command_json == XnatApp.load(spec_path).command("test-command").make_json(
        XnatBuildOptions(internal_upload=True)
    )
    assert "--internal-upload" in command_json["command-line"]

    result = cli_runner(
        make_command_json,
        [
            str(spec_path),
            "test-command",
            str(output_path),
            "--internal-uplod",
        ],
        catch_exceptions=True,
    )
    assert result.exit_code == 2
    # Click has changed this message format between versions ("No such option: --x" -> "No such option '--x'")
    assert "No such option" in result.output
    assert "--internal-uplod" in result.output


def test_make_command_json(
    work_dir: Path,
    cli_runner: ty.Callable[..., ty.Any],
) -> None:
    """The JSON written by the CLI should match the one generated in-process"""

    spec_path = save_spec(
        image_spec(deepcopy(CONCATENATE_COMMAND_SPEC)), work_dir / "test-image.yaml"
    )
    # Nest the output within a directory that doesn't exist yet, as it won't within the
    # image being built either
    output_path = work_dir / "xnat_commands" / "test-command.json"

    result = cli_runner(
        make_command_json, [str(spec_path), "test-command", str(output_path)]
    )

    assert result.exit_code == 0, show_cli_trace(result)

    with open(output_path) as f:
        command_json = json.load(f)

    assert command_json == XnatApp.load(spec_path).command("test-command").make_json()
    assert command_json["name"] == "test-image.test-command"
    assert [i["name"] for i in command_json["inputs"]] == [
        "in_file1",
        "in_file2",
        "duplicates",
        "out_file",
        "pydra2app_flags",
        "PROJECT_ID",
        "SESSION_LABEL",
        "SUBJECT_LABEL",
    ]


def test_make_command_json_unrecognised_command(
    work_dir: Path,
    cli_runner: ty.Callable[..., ty.Any],
) -> None:
    """Referencing a command that isn't in the spec should fail, not write an empty JSON"""

    spec_path = save_spec(
        image_spec(deepcopy(CONCATENATE_COMMAND_SPEC)), work_dir / "test-image.yaml"
    )
    output_path = work_dir / "test-command.json"

    result = cli_runner(
        make_command_json, [str(spec_path), "not-a-command", str(output_path)]
    )

    assert result.exit_code == 1
    assert isinstance(result.exception, KeyError)
    assert not output_path.exists()


@pytest.mark.skipif(
    find_spec("pydra.tasks.afni") is not None,
    reason=(
        f"'{UNRESOLVABLE_TASK_PACKAGE}' is installed in the test environment, so its "
        "tasks can be resolved on the build host and the command JSON doesn't need to "
        "be generated within the image"
    ),
)
class TestUnresolvableTask:
    """Tests of images containing commands that wrap tasks that can't be imported on the
    build host, and therefore can only have their command JSON generated inside the
    image being built, where the package that provides the task is installed"""

    @pytest.fixture
    def unresolvable_image_spec(self) -> ty.Dict[str, ty.Any]:
        return image_spec(
            deepcopy(UNRESOLVABLE_COMMAND_SPEC),
            org=ORG,
            packages={"pip": UNRESOLVABLE_TASK_PIP_PACKAGES},
        )

    @pytest.fixture
    def unresolvable_app(
        self, unresolvable_image_spec: ty.Dict[str, ty.Any], run_prefix: str
    ) -> XnatApp:
        # `pydra2app make` loads specs allowing deferral, so that tasks that can't be
        # imported are left as the address they were specified by instead of raising
        return XnatApp.load(
            unresolvable_image_spec,
            name=run_prefix + "-unresolvable-task",
            allow_deferred=True,
        )

    def test_command_json_cant_be_generated_on_build_host(
        self, unresolvable_app: XnatApp
    ) -> None:

        command = unresolvable_app.command("test-command")

        assert command.deferred
        assert command.task == UNRESOLVABLE_TASK
        with pytest.raises(Pydra2AppUnresolvedTaskError, match="can't be imported"):
            command.make_json()

    def test_definitions_are_saved_without_loss(
        self, unresolvable_app: XnatApp, work_dir: Path
    ) -> None:
        """The sources/sinks/parameters of an unresolvable task can't be matched against
        its fields on the build host, so they are held exactly as they were specified in
        order to be saved back into the spec that is inserted in the image"""

        command = unresolvable_app.command("test-command")

        assert command.sources == UNRESOLVABLE_COMMAND_SPEC["sources"]
        assert command.sinks == UNRESOLVABLE_COMMAND_SPEC["sinks"]
        assert command.parameters == UNRESOLVABLE_COMMAND_SPEC["parameters"]

        spec_path = work_dir / "saved-spec.yaml"
        unresolvable_app.save(spec_path)
        with open(spec_path) as f:
            saved_spec = yaml.load(f, Loader=yaml.SafeLoader)

        saved_command = saved_spec["commands"][0]
        for field in ("task", "configuration", "sources", "sinks", "parameters"):
            assert saved_command[field] == UNRESOLVABLE_COMMAND_SPEC[field]
        assert saved_spec["org"] == ORG

    def test_command_json_generation_added_to_dockerfile(
        self, unresolvable_app: XnatApp, work_dir: Path
    ) -> None:
        """Instead of being copied into the image, the command JSON should be generated
        by a step of the image build, after the spec and the task's package have been
        installed in it"""

        build_dir = work_dir / "build"
        build_dir.mkdir()

        dockerfile = unresolvable_app.construct_dockerfile(
            build_dir, use_local_packages=True, pypi_fallback=True
        )
        instructions = dockerfile.render().splitlines()

        def index_of(snippet: str) -> int:
            return next(i for i, ln in enumerate(instructions) if snippet in ln)

        make_json_line = index_of(
            "pydra2app ext xnat make-command-json "
            f"{unresolvable_app.IN_DOCKER_SPEC_PATH} test-command "
            "/xnat_commands/test-command.json"
        )
        # The task's package needs to be installed and the spec copied into the image
        # before the command JSON can be generated from them
        # NB: pip packages are shell-quoted as required when they are rendered
        assert index_of(f" {shlex.quote(UNRESOLVABLE_TASK_PACKAGE)} ") < make_json_line
        assert index_of(unresolvable_app.IN_DOCKER_SPEC_PATH + '"') < make_json_line

        # The org is passed explicitly so the image reference in the generated JSON
        # doesn't depend on how it is saved within the spec
        assert f"--org {ORG}" in instructions[make_json_line]
        # Build options are only passed on when they are set
        assert "--assessor-outputs" not in instructions[make_json_line]
        assert "--internal-upload" not in instructions[make_json_line]

        # The command JSON isn't available to be copied in or added to the label
        assert not (build_dir / "xnat_commands" / "test-command.json").exists()
        assert 'org.nrg.commands="[]"' in instructions[index_of("org.nrg.commands")]

        # The task address is saved in the spec so it can be resolved within the image
        with open(build_dir / "pydra2app-spec.yaml") as f:
            saved_spec = yaml.load(f, Loader=yaml.SafeLoader)
        assert saved_spec["commands"][0]["task"] == UNRESOLVABLE_TASK

    def test_build_options_passed_to_command_json_generation(
        self, unresolvable_app: XnatApp, work_dir: Path
    ) -> None:
        """The build options aren't saved in the spec copied into the image, so they
        need to be passed to the command that generates the command JSON within it"""

        build_dir = work_dir / "build"
        build_dir.mkdir()

        dockerfile = unresolvable_app.construct_dockerfile(
            build_dir,
            use_local_packages=True,
            pypi_fallback=True,
            build_options=XnatBuildOptions(assessor_outputs=True),
        )
        make_json_line = next(
            ln for ln in dockerfile.render().splitlines() if "make-command-json" in ln
        )
        assert make_json_line.endswith(" --assessor-outputs")
        assert "internal-upload" not in make_json_line


@pytest.mark.skipif(
    find_spec("pydra.tasks.afni") is not None,
    reason=f"'{UNRESOLVABLE_TASK_PACKAGE}' is installed in the test environment",
)
def test_command_json_generated_within_image(work_dir: Path, run_prefix: str) -> None:
    """Builds an image containing a command that wraps a task from a package that isn't
    installed on the build host, and checks that the command JSON, which could only be
    generated once the package was installed within the image, is present in it"""

    spec = image_spec(
        deepcopy(UNRESOLVABLE_COMMAND_SPEC),
        org=ORG,
        packages={"pip": UNRESOLVABLE_TASK_PIP_PACKAGES},
    )

    app = XnatApp.load(
        spec, name=run_prefix + "-unresolvable-task-build", allow_deferred=True
    )

    app.make(
        build_dir=work_dir / "build",
        pydra2app_install_extras=["test"],
        use_local_packages=True,
        pypi_fallback=True,  # the task's package needs to be pulled down from PyPI
    )

    dclient = docker.from_env()
    try:
        command_json = json.loads(
            dclient.containers.run(
                app.reference,
                ["cat", "/xnat_commands/test-command.json"],
                remove=True,
            )
        )
    finally:
        dclient.images.remove(app.reference, force=True)

    assert command_json["name"] == f"{app.name}.test-command"
    # The org is only referenced in the image the command runs, and is the one passed
    # to the CLI rather than one inferred from the location of the spec in the image
    assert command_json["image"] == app.reference == f"{ORG}/{app.name}:1.0"
    # The sources, sinks and parameters explicitly specified in the spec are the ones
    # applied to the task within the image, i.e. not all of the task's fields, which
    # shows they survived being saved into the spec inserted in the image
    assert [i["name"] for i in command_json["inputs"]] == [
        "in_file",
        "clfrac",
        "dilate",
        "out_file",
        "pydra2app_flags",
        "PROJECT_ID",
        "SESSION_LABEL",
        "SUBJECT_LABEL",
    ]
    in_file = next(i for i in command_json["inputs"] if i["name"] == "in_file")
    assert "the image to generate the mask from" in in_file["description"]
    assert "pydra2app ext xnat cs-entrypoint" in command_json["command-line"]


@pytest.mark.skipif(sys.platform == "win32", reason="requires /bin/sh")
def test_command_line_values_passed_verbatim(work_dir: Path) -> None:
    """Simulates how the XNAT container service resolves and runs the command line
    (i.e. substituting values for the replacement keys without escaping them, and then
    running the result with `/bin/sh -c`), and checks that values containing quotes and
    other shell special characters reach the entrypoint unaltered"""

    spec_path = save_spec(
        image_spec(deepcopy(CONCATENATE_COMMAND_SPEC)), work_dir / "test-image.yaml"
    )
    command_json = XnatApp.load(spec_path).command("test-command").make_json()

    # NB: the XNAT CS rejects values containing ";", "&&", "||", "`" or "("
    tricky = 'it\'s a "quoted" value with $HOME, a | pipe, > redirect, *.txt\nnewline'
    values_by_key = {
        i["replacement-key"]: str(i.get("default-value") or "")
        for i in command_json["inputs"]
    }
    values_by_key.update(
        {
            "[IN_FILE1_INPUT]": tricky,
            "[DUPLICATES_PARAM]": "it's 2",
            "[OUT_FILE_OUTPUT]": "out 'file'",
            "[PROJECT_ID]": "PROJECT",
            "[SESSION_LABEL]": "SESSION",
            "[SUBJECT_LABEL]": "SUBJECT",
        }
    )

    def resolve(template: str) -> str:
        # Same as the XNAT CS's CommandResolutionServiceImpl.resolveTemplate
        for key, value in values_by_key.items():
            template = template.replace(key, value)
        return template

    command_line = resolve(command_json["command-line"])
    env_vars = {
        k: resolve(v) for k, v in command_json.get("environment-variables", {}).items()
    }

    # Stub out the executables in the command line to print the args they receive
    bin_dir = work_dir / "bin"
    bin_dir.mkdir()
    (bin_dir / "pydra2app").write_text(
        f"#!{sys.executable}\nimport json, sys\nprint(json.dumps(sys.argv[1:]))\n"
    )
    (bin_dir / "conda").write_text('#!/bin/sh\nshift 4\nexec "$@"\n')  # conda run ...
    for exe in bin_dir.iterdir():
        exe.chmod(0o755)

    result = subprocess.run(
        ["/bin/sh", "-c", command_line],
        env={**os.environ, **env_vars, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    args = json.loads(result.stdout.strip().splitlines()[-1])

    def value_of(option: str, name: str) -> str:
        index = next(
            i for i in range(len(args) - 1) if args[i] == option and args[i + 1] == name
        )
        return args[index + 2]  # type: ignore[no-any-return]

    assert value_of("--input", "in_file1") == tricky
    assert value_of("--parameter", "duplicates") == "it's 2"
    assert value_of("--output", "out_file") == "out 'file'"
    assert args[:4] == ["ext", "xnat", "cs-entrypoint", "xnat-cs//PROJECT"]


MONAI_BUNDLE_PATH = "/monai-bundles/spleen_ct_segmentation"

MONAI_COMMAND_SPEC = {
    # the bundle is only unpacked within the image being built
    "task": {"type": "monai", "bundle": MONAI_BUNDLE_PATH},
    "operates_on": "medimage/session",
    "sources": {"image": {"field": "image", "type": "medimage/nifti-gz"}},
    "sinks": {"pred": {"field": "pred", "type": "medimage/nifti-gz"}},
}


def test_monai_bundle_within_image_is_deferred(work_dir: Path) -> None:
    """A command whose task refers to a MONAI bundle that is only present within the
    image being built is deferred, and its command JSON generated within the image,
    once the bundle has been added to it"""
    pytest.importorskip("pydra.compose.monai")

    spec = image_spec(
        deepcopy(MONAI_COMMAND_SPEC),
        org=ORG,
        resources={
            "spleen_ct_segmentation-bundle": {
                "path": MONAI_BUNDLE_PATH,
                "url": "https://example.org/spleen_ct_segmentation.zip",
                "extract": True,
            }
        },
    )
    app = XnatApp.load(spec, name="monai-bundle-test", allow_deferred=True)
    command = app.command("test-command")
    assert command.deferred
    assert command.image is app
    # held as they were specified, to be matched against the task within the image
    assert command.sources == MONAI_COMMAND_SPEC["sources"]
    assert command.sinks == MONAI_COMMAND_SPEC["sinks"]

    build_dir = work_dir / "build"
    build_dir.mkdir()
    instructions = (
        app.construct_dockerfile(build_dir, use_local_packages=True, pypi_fallback=True)
        .render()
        .splitlines()
    )

    def index_of(snippet: str) -> int:
        return next(i for i, ln in enumerate(instructions) if snippet in ln)

    # the bundle is downloaded and unpacked before the command JSON is generated
    assert index_of(f'mkdir -p "{MONAI_BUNDLE_PATH}"') < index_of(
        "pydra2app ext xnat make-command-json "
        f"{app.IN_DOCKER_SPEC_PATH} test-command /xnat_commands/test-command.json"
    )


def test_monai_bundle_outside_resources_is_raised() -> None:
    """A missing bundle that isn't provided by one of the image's resources is a
    genuine error"""
    pytest.importorskip("pydra.compose.monai")

    with pytest.raises(FileNotFoundError):
        XnatApp.load(
            image_spec(deepcopy(MONAI_COMMAND_SPEC), org=ORG),
            name="monai-bundle-test",
            allow_deferred=True,
        )
