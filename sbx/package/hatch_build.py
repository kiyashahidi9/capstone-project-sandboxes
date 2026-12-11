"""
Puts the dashboard's production build into the package, so `penguinbox dashboard` needs no Node
a build from a clone takes it from ../dashboard/dist; a wheel built from the sdist finds it already inside
the host's own install (setup_agents.sh) sets PENGUINBOX_NO_DASHBOARD=1: its fresh clone has no build and no Node
"""

import os
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

BUILT = Path("..") / "dashboard" / "dist"            # `npm run build` in sbx/dashboard
BUNDLED = Path("src") / "penguinbox" / "dashboard_build"   # where the sdist carries it
MISSING = "The dashboard isn't built, so the penguinbox package can't include it. Build it first: cd sbx/dashboard && npm ci && npm run build"


class DashboardBuildHook(BuildHookInterface):
    """Adds the dashboard's build to the sdist and the wheel; fails the build when there is none."""

    def initialize(self, version, build_data):
        """Adds the build as penguinbox/dashboard_build, or stops with how to build it."""
        if self.target_name == "wheel" and version == "editable":
            return                                     # a development install from a clone runs without it
        if os.environ.get("PENGUINBOX_NO_DASHBOARD") == "1":
            return
        root = Path(self.root)
        if (root / BUILT / "index.html").is_file():
            inside = "src/penguinbox/dashboard_build" if self.target_name == "sdist" else "penguinbox/dashboard_build"
            build_data["force_include"][str(root / BUILT)] = inside
        elif not (root / BUNDLED / "index.html").is_file():
            raise RuntimeError(MISSING)
