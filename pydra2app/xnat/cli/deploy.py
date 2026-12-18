import json
import logging
import os
import typing as ty
from pathlib import Path

import click
import xnat
import yaml

from pydra2app.core.cli import build_option_flags, pop_build_options
from pydra2app.xnat.build_options import XnatBuildOptions
from pydra2app.xnat.command import XnatCommand
from pydra2app.xnat.image import XnatApp
from pydra2app.xnat.reconcile import (
    ReconcilerConfig,
    ReconciliationError,
    load_catalogue,
    load_config,
    reconcile_commands,
)

from ..deploy import install_cs_command, launch_cs_command
from .base import xnat_group

# Configure basic logging
logging.basicConfig(level=logging.INFO, format="%(levelname)s - %(message)s")

XNAT_HOST_KEY = "XNAT_HOST"
XNAT_USER_KEY = "XNAT_USER"
XNAT_PASS_KEY = "XNAT_PASS"
XNAT_AUTH_FILE_KEY = "XNAT_AUTH_FILE"
XNAT_AUTH_FILE_DEFAULT = Path("~/.pydra2app_xnat_user_token.json").expanduser()
PIPELINE_CATALOGUE_URL_KEY = "PIPELINE_CATALOGUE_URL"
PIPELINE_RECONCILER_CONFIG_KEY = "PIPELINE_RECONCILER_CONFIG"


def load_auth(
    server: str, user: str, password: str, auth_file: Path
) -> ty.Tuple[str, str, str]:
    if server is not None:
        if user is None:
            raise RuntimeError(f"A user must be provided if a server ({server}) is")
        if password is None:
            raise RuntimeError(f"a password must be provided if a server ({server}) is")
    else:
        if auth_file == XNAT_AUTH_FILE_DEFAULT and not Path(auth_file).exists():
            raise RuntimeError(
                "An auth file must be provided if no server is. "
                "Use pydra2app ext xnat save-token to create one"
            )
        click.echo(f"Reading existing alias/token pair from '{str(auth_file)}")
        with open(auth_file) as fp:
            auth = json.load(fp)
        server = auth["server"]
        user = auth["alias"]
        password = auth["secret"]
    return server, user, password


@xnat_group.command(
    name="install-command",
    help="""Installs a container service pipelines command on an XNAT server

IMAGE_OR_COMMAND_FILE the name of the Pydra2App container service pipeline Docker image or
the path to a command JSON file to install
""",
)  # type: ignore[misc]
@click.argument("image_or_command_file", type=str)
@click.option(
    "--enable/--disable",
    type=bool,
    default=False,
    help=("Whether to enable the command globally"),
)
@click.option(
    "--enable-project",
    "projects_to_enable",
    type=str,
    multiple=True,
    help=("Enable the command for the given project"),
)
@click.option(
    "--replace-existing/--no-replace-existing",
    default=False,
    help=("Whether to replace existing command with the same name"),
)
@click.option(
    "--server",
    envvar=XNAT_HOST_KEY,
    default=None,
    help=("The XNAT server to save install the command on"),
)
@click.option(
    "--user",
    envvar=XNAT_USER_KEY,
    help=("the username used to authenticate with the XNAT instance to update"),
)
@click.option(
    "--password",
    envvar=XNAT_PASS_KEY,
    help=("the password used to authenticate with the XNAT instance to update"),
)
@click.option(
    "--name",
    type=str,
    default=None,
    help=("The name of the command to select (required if there are multiple)"),
)
@click.option(
    "--auth-file",
    type=click.Path(path_type=Path),
    default=XNAT_AUTH_FILE_DEFAULT,
    envvar=XNAT_AUTH_FILE_KEY,
    help=("The path to save the alias/token pair to"),
)
def install_command(
    image_or_command_file: str,
    enable: bool,
    projects_to_enable: ty.List[str],
    replace_existing: bool,
    server: str,
    user: str,
    password: str,
    auth_file: Path,
    name: str,
) -> None:
    server, user, password = load_auth(server, user, password, auth_file)

    if Path(image_or_command_file).exists():
        with open(image_or_command_file) as f:
            image_or_command_file = json.load(f)

    with xnat.connect(server=server, user=user, password=password) as xlogin:
        install_cs_command(
            image_or_command_file,
            xlogin=xlogin,
            enable=enable,
            projects_to_enable=projects_to_enable,
            replace_existing=replace_existing,
            command_name=name,
        )

    click.echo(
        f"Successfully installed the '{image_or_command_file}' pipeline on '{server}'"
    )


@xnat_group.command(
    name="launch-command",
    help="""Launches a container service pipelines command on an XNAT server

COMMAND_NAME the name of the command to launch

PROJECT_ID of the project to launch the command on. Dataset-level commands are
launched against the project itself

SESSION_ID of the session to launch the command on (session-level commands only)
""",
)  # type: ignore[misc]
@click.argument("command_name", type=str)
@click.argument("project_id", type=str)
@click.argument("session_id", type=str, required=False, default=None)
@click.option(
    "--subject",
    "subject_id",
    type=str,
    default=None,
    help="ID of the subject to launch subject-level commands on",
)
@click.option(
    "--input",
    "inputs",
    type=(str, str),
    multiple=True,
    help=("The input values to pass to the command"),
)
@click.option(
    "--timeout",
    type=int,
    default=1000,
    help=("The time to wait for the command to complete"),
)
@click.option(
    "--poll-interval",
    type=int,
    default=10,
    help=("The time to wait between polling the command status"),
)
@click.option(
    "--server",
    envvar=XNAT_HOST_KEY,
    default=None,
    help=("The XNAT server to save install the command on"),
)
@click.option(
    "--user",
    envvar=XNAT_USER_KEY,
    help=("the username used to authenticate with the XNAT instance to update"),
)
@click.option(
    "--password",
    envvar=XNAT_PASS_KEY,
    help=("the password used to authenticate with the XNAT instance to update"),
)
@click.option(
    "--auth-file",
    type=click.Path(path_type=Path),
    default=XNAT_AUTH_FILE_DEFAULT,
    envvar=XNAT_AUTH_FILE_KEY,
    help=("The path to save the alias/token pair to"),
)
def launch_command(
    command_name: str,
    project_id: str,
    session_id: ty.Optional[str],
    subject_id: ty.Optional[str],
    inputs: ty.List[ty.Tuple[str, str]],
    timeout: int,
    poll_interval: int,
    server: str,
    user: str,
    password: str,
    auth_file: Path,
) -> None:

    server, user, password = load_auth(server, user, password, auth_file)

    inputs_dict: ty.Dict[str, ty.Any] = {}
    for name, val in inputs:
        if name in inputs_dict:
            raise KeyError(
                f"Duplicate input name '{name}' (values: {inputs_dict[name]}, {val})"
            )
        inputs_dict[name] = val

    with xnat.connect(server=server, user=user, password=password) as xlogin:
        launch_cs_command(
            command_name,
            project_id=project_id,
            session_id=session_id,
            subject_id=subject_id,
            inputs=inputs_dict,
            timeout=timeout,
            poll_interval=poll_interval,
            xlogin=xlogin,
        )

    if session_id:
        target = f"'{session_id}' session in "
    elif subject_id:
        target = f"'{subject_id}' subject in "
    else:
        target = ""
    click.echo(
        f"Successfully launched the '{command_name}' pipeline on {target}"
        f"'{project_id}' project on '{server}'"
    )


@xnat_group.command(
    name="save-token",
    help="""Logs into the XNAT instance, generates a user access token and saves it in an
authentication file. If a username and password are not provided, then it is assumed that
a valid alias/token pair already exists in the authentication file, and they are used to
regenerate a new alias/token pair to prevent them expiring (2 days by default).

CONFIG_YAML a YAML file contains the login details for the XNAT server to update

AUTH_FILE the path at which to save the authentication file containing the alias/token
""",
)  # type: ignore[misc]
@click.option(
    "--auth-file",
    type=click.Path(path_type=Path),
    default=XNAT_AUTH_FILE_DEFAULT,
    envvar=XNAT_AUTH_FILE_KEY,
    help=("The path to save the alias/token pair to"),
)
@click.option(
    "--server",
    envvar=XNAT_HOST_KEY,
    default=None,
    help=("The XNAT server to save the credentials to"),
)
@click.option(
    "--user",
    envvar=XNAT_USER_KEY,
    default=None,
    help=("the username used to authenticate with the XNAT instance to update"),
)
@click.option(
    "--password",
    envvar=XNAT_PASS_KEY,
    default=None,
    help=("the password used to authenticate with the XNAT instance to update"),
)
def save_token(auth_file: Path, server: str, user: str, password: str) -> None:

    server, user, password = load_auth(server, user, password, auth_file)

    with xnat.connect(server=server, user=user, password=password) as xlogin:
        alias, secret = xlogin.services.issue_token()

    with open(auth_file, "w") as f:
        json.dump(
            {
                "server": server,
                "alias": alias,
                "secret": secret,
            },
            f,
        )
    os.chmod(auth_file, 0o600)

    click.echo(
        f"Saved alias/token for '{server}' XNAT in '{str(auth_file)}' file, "
        "please ensure the file is secure"
    )


@xnat_group.command(
    name="deploy-pipelines",
    help=f"""Reconciles XNAT commands with a pipeline release catalogue.

CATALOGUE is the path or URL of a pipeline-release.json catalogue, and can
instead be given by the {PIPELINE_CATALOGUE_URL_KEY} environment variable.

The pipelines to reconcile and whether their commands are enabled can be set
in a YAML file passed to '--config' or the {PIPELINE_RECONCILER_CONFIG_KEY}
environment variable.

Authentication credentials can be passed through the {XNAT_USER_KEY}
and {XNAT_PASS_KEY} environment variables. Otherwise, tokens can be saved
in a JSON file passed to '--auth'.
""",  # noqa
)  # type: ignore[misc]
@click.argument(
    "catalogue",
    required=False,
    envvar=PIPELINE_CATALOGUE_URL_KEY,
)
@click.option(
    "--config",
    "config_file",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    default=None,
    envvar=PIPELINE_RECONCILER_CONFIG_KEY,
    help=(
        "YAML file with optional 'include' and 'exclude' lists of pipeline ID "
        "patterns, and 'enablement' ('approval' or 'auto')"
    ),
)
@click.option(
    "--server",
    envvar=XNAT_HOST_KEY,
    default=None,
    help=("The XNAT server to save install the command on"),
)
@click.option(
    "--user",
    envvar=XNAT_USER_KEY,
    help=("the username used to authenticate with the XNAT instance to update"),
)
@click.option(
    "--password",
    envvar=XNAT_PASS_KEY,
    help=("the password used to authenticate with the XNAT instance to update"),
)
@click.option(
    "--auth-file",
    type=click.Path(path_type=Path),
    default=XNAT_AUTH_FILE_DEFAULT,
    envvar=XNAT_AUTH_FILE_KEY,
    help=("The path to save the alias/token pair to"),
)
def deploy_pipelines(
    catalogue: str,
    config_file: ty.Optional[Path],
    server: str,
    user: str,
    password: str,
    auth_file: Path,
) -> None:
    if not catalogue:
        raise click.UsageError(
            f"Provide a catalogue file or URL, or set {PIPELINE_CATALOGUE_URL_KEY}"
        )
    try:
        config = load_config(config_file) if config_file else ReconcilerConfig()
        desired_pipelines = load_catalogue(catalogue, config=config)
    except ReconciliationError as error:
        raise click.ClickException(str(error)) from error
    server, user, password = load_auth(server, user, password, auth_file)

    with xnat.connect(
        server=server,
        user=user,
        password=password,
    ) as xlogin:
        try:
            results = reconcile_commands(
                xlogin, desired_pipelines, auto_enable=config.enablement == "auto"
            )
        except ReconciliationError as error:
            raise click.ClickException(str(error)) from error

    for result in results:
        click.echo(result.summary())
    if any(result.status == "failed" for result in results):
        raise click.exceptions.Exit(1)


@xnat_group.command(
    name="make-command-json",
    help="""Generate the command JSON for an XNAT command.
Used internally during the build process of the app image, in order to generate the
command JSON for tasks that can't be imported on the build host

SPEC_PATH is the path to the app specification file.

COMMAND_NAME is the name of the command to generate JSON for.

OUTPUT_PATH is the path to write the generated JSON to.
""",
)
@click.argument("spec_path", type=click.Path(exists=True, path_type=Path))
@click.argument("command_name")
@click.argument("output_path", type=click.Path(path_type=Path))
@click.option(
    "--org",
    default=None,
    help=(
        "The organisation the image belongs to, which is used along with its name to "
        "reference the image in the generated JSON. Overrides the one in the spec"
    ),
)
# The build options the image was built with, which aren't saved in the spec
@build_option_flags(XnatBuildOptions)
def make_command_json(
    spec_path: Path,
    command_name: str,
    output_path: Path,
    org: ty.Optional[str],
    **build_option_values: ty.Any,
) -> None:
    """Generate the command JSON for an XNAT command."""
    logging.info(
        "Generating command JSON for '%s' command of the app specified at '%s'",
        command_name,
        spec_path,
    )

    # NB: the spec is loaded from an already parsed dictionary, instead of from the
    # path, so that the name and organisation of the image aren't inferred from the
    # location of the spec file (i.e. '/pydra2app-spec.yaml' within the image) instead
    # of the ones it was built with
    with open(spec_path) as f:
        spec = yaml.load(f, Loader=yaml.SafeLoader)
    spec.setdefault("name", spec_path.stem)
    if org is not None:
        spec["org"] = org
    app = XnatApp.load(spec)
    command: XnatCommand = app.command(command_name)
    build_options = pop_build_options(XnatBuildOptions, build_option_values)
    assert isinstance(build_options, XnatBuildOptions)
    command_json = command.make_json(build_options)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with open(output_path, "w") as f:
        json.dump(command_json, f, indent=4)
    logging.info("Wrote command JSON to '%s'", output_path)
