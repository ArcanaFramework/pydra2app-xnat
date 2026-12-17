from pydra2app.core.cli import make, make_target_command

from ..image import XnatApp

make.add_command(
    make_target_command(XnatApp, "xnat", "in XNAT's container service"),
)
