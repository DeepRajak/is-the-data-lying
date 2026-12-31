"""Run dbt: turn observations into checks, statuses and incidents, and test every table."""

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from data_monitor.config import ROOT, MonitorError
from data_monitor.observation import format_time


def run_dbt(build_dir: Path, as_of: datetime) -> None:
    """Build and test all models. Raises if anything fails, so bad data is never exported."""
    build_dir = build_dir.resolve()
    variables = {"as_of": format_time(as_of), "build_dir": build_dir.as_posix()}
    # Use the dbt that is installed beside this interpreter, whatever the PATH says.
    dbt = shutil.which("dbt", path=Path(sys.executable).parent)
    if dbt is None:
        raise MonitorError("dbt is not installed in this environment. Run 'uv sync' first.")
    command = [dbt, "build", "--project-dir", "dbt", "--profiles-dir", "dbt"]
    command += ["--vars", json.dumps(variables)]
    environment = {
        **os.environ,
        "DATA_MONITOR_DB_PATH": (build_dir / "monitor.duckdb").as_posix(),
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
    }
    # dbt inherits our output, so its progress shows up as it happens.
    result = subprocess.run(command, cwd=ROOT, env=environment, check=False)
    if result.returncode != 0:
        raise MonitorError(f"dbt failed (exit code {result.returncode}). Nothing was exported.")
