from .base import xnat_group
from . import make  # noqa: F401, registers 'pydra2app make xnat'
from .entrypoint import cs_entrypoint
from .deploy import deploy_pipelines, save_token, install_command, launch_command
