"""`prelayout` build target: checks that need no footprint, placement or routing.

Runs straight after `post-instantiation-design-check`, before `load-pcb`, so it
also runs when a footprint file is missing. Use it alone:

    ato build -b <build> -t prelayout

or list it in a build's `targets:`.
"""

from __future__ import annotations

import logging

from atopile.build_steps import Tags, muster, post_instantiation_design_check
from atopile.buildutil import BuildStepContext
from atopile.config import config

logger = logging.getLogger(__name__)


@muster.register(
    "prelayout",
    description="Pre-layout checks and layout constraints",
    dependencies=[post_instantiation_design_check],
    produces_artifact=True,
    tags={Tags.STANDALONE},
)
def prelayout_step(ctx: BuildStepContext) -> None:
    from atopile.prelayout.runner import run_for_build

    app = ctx.require_app()
    run_for_build(
        app,
        project_dir=config.project.paths.root,
        output_base=config.build.paths.output_base,
        build_name=config.build.name,
    )
