# Copyright © 2026 The Trustees of Indiana University and contributors.
# This work is licensed under the Creative Commons Attribution-NonCommercial 4.0 International License (CC BY-NC 4.0).
# You may use, share, and adapt this work for non-commercial purposes, subject to the terms of the license and appropriate attribution.
# See the LICENSE file in the root of this repository for the full license terms.
# https://creativecommons.org/licenses/by-nc/4.0/

"""Unit tests for the local simulation runner."""

import copy
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from unittest.mock import patch


SIMSOM_ROOT = Path(__file__).resolve().parents[1] / "libs" / "simsom"
sys.path.insert(0, str(SIMSOM_ROOT))

import run_simulation  # noqa: E402


class RunSimulationTests(unittest.TestCase):
    """Validate terminal-facing runner messages without launching MPI."""

    def test_runner_prints_log_file_and_completion_message(self):
        """Successful runs should tell the user where logs are stored."""
        stdout = io.StringIO()

        with _patched_runner(stdout) as run:
            run_simulation.main()

        output = stdout.getvalue().splitlines()
        display_path = run_simulation.display_path(Path("/tmp/simsom-test.log"))
        setup_status_path = run_simulation.display_path(
            Path("/tmp/setup_status.jsonl")
        )
        self.assertEqual(output[0], f"SimSoM log file: {display_path}")
        self.assertEqual(output[1], f"SimSoM setup status: {setup_status_path}")
        self.assertTrue(output[2].startswith("SimSoM termination metrics: "))
        self.assertTrue(output[3].startswith("SimSoM analytics output: "))
        self.assertEqual(
            output[4:9],
            _run_status_lines(
                f"SimSoM simulation is running. Follow progress in: {display_path}"
            ),
        )
        self.assertEqual(
            output[9:13],
            _run_status_lines(
                f"SimSoM simulation finished successfully. Log file: {display_path}",
                leading_blank=False,
            ),
        )
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][4:6], ["-m", "mpi4py"])

    def test_runner_prints_failure_message(self):
        """Failed MPI subprocesses should still point the user to the log file."""
        stdout = io.StringIO()

        with _patched_runner(stdout) as run:
            run.return_value.wait.return_value = 7
            with self.assertRaises(SystemExit) as raised:
                run_simulation.main()

            self.assertEqual(raised.exception.code, 1)

        output = stdout.getvalue().splitlines()
        display_path = run_simulation.display_path(Path("/tmp/simsom-test.log"))
        setup_status_path = run_simulation.display_path(
            Path("/tmp/setup_status.jsonl")
        )
        self.assertEqual(output[0], f"SimSoM log file: {display_path}")
        self.assertEqual(output[1], f"SimSoM setup status: {setup_status_path}")
        self.assertTrue(output[2].startswith("SimSoM termination metrics: "))
        self.assertTrue(output[3].startswith("SimSoM analytics output: "))
        self.assertEqual(
            output[4:9],
            _run_status_lines(
                f"SimSoM simulation is running. Follow progress in: {display_path}"
            ),
        )
        self.assertIn("runner exit code 1", output[9])
        self.assertIn("MPI exit code 7", output[9])
        self.assertIn(f"Log file: {display_path}", output[9])

    def test_runner_reports_manual_interrupt_without_traceback(self):
        """Manual interruption should stop MPI and exit with status 130."""
        stdout = io.StringIO()

        with _patched_runner(stdout) as run, patch(
            "run_simulation._gracefully_stop_process"
        ) as stop_process:
            run.return_value.wait.side_effect = KeyboardInterrupt
            with self.assertRaises(SystemExit) as raised:
                run_simulation.main()

        self.assertEqual(raised.exception.code, 130)
        stop_process.assert_called_once_with(run.return_value)
        display_path = run_simulation.display_path(Path("/tmp/simsom-test.log"))
        setup_status_path = run_simulation.display_path(
            Path("/tmp/setup_status.jsonl")
        )
        output = stdout.getvalue().splitlines()
        self.assertEqual(output[0], f"SimSoM log file: {display_path}")
        self.assertEqual(output[1], f"SimSoM setup status: {setup_status_path}")
        self.assertTrue(output[2].startswith("SimSoM termination metrics: "))
        self.assertTrue(output[3].startswith("SimSoM analytics output: "))
        self.assertEqual(
            output[4:9],
            _run_status_lines(
                f"SimSoM simulation is running. Follow progress in: {display_path}"
            ),
        )
        self.assertEqual(
            output[9],
            f"SimSoM simulation interrupted by user. Log file: {display_path}",
        )

    def test_runner_reports_missing_mpi_launcher(self):
        """A missing MPI launcher should produce an actionable terminal error."""
        stdout = io.StringIO()

        with _patched_runner(stdout) as run:
            run.side_effect = FileNotFoundError(2, "No such file or directory", "mpiexec")
            with self.assertRaises(SystemExit) as raised:
                run_simulation.main()

        self.assertEqual(raised.exception.code, 1)
        display_path = run_simulation.display_path(Path("/tmp/simsom-test.log"))
        setup_status_path = run_simulation.display_path(
            Path("/tmp/setup_status.jsonl")
        )
        output = stdout.getvalue().splitlines()
        self.assertEqual(output[0], f"SimSoM log file: {display_path}")
        self.assertEqual(output[1], f"SimSoM setup status: {setup_status_path}")
        self.assertTrue(output[2].startswith("SimSoM termination metrics: "))
        self.assertTrue(output[3].startswith("SimSoM analytics output: "))
        self.assertEqual(
            output[4:9],
            _run_status_lines(
                f"SimSoM simulation is running. Follow progress in: {display_path}"
            ),
        )
        self.assertIn("could not start MPI", output[9])
        self.assertIn("runner exit code 1", output[9])
        self.assertIn(f"Log file: {display_path}", output[9])


class RunnerProcessExitTests(unittest.TestCase):
    """Check process statuses and diagnostics without requiring PostgreSQL."""

    def test_success_mpi_failure_and_interrupt_exit_codes(self):
        with tempfile.TemporaryDirectory() as directory:
            launcher = Path(directory) / "fake_mpiexec"
            for mpi_code, runner_code, message in (
                (0, 0, "finished successfully"),
                (7, 1, "MPI exit code 7"),
                (130, 130, "interrupted by user"),
            ):
                with self.subTest(mpi_code=mpi_code):
                    launcher.write_text(f"#!/bin/sh\nexit {mpi_code}\n")
                    launcher.chmod(0o755)
                    result = _run_runner(directory, "--mpiexec", str(launcher))
                    self.assertEqual(result.returncode, runner_code, result.stderr)
                    self.assertIn(message, result.stdout)
                    self.assertNotIn("Traceback", result.stderr)

    def test_invalid_input_exits_two_with_specific_cause(self):
        with tempfile.TemporaryDirectory() as directory:
            invalid_count = _run_runner(directory, "--num-procs", "0")
            self.assertEqual(invalid_count.returncode, 2)
            self.assertIn("num_procs must be at least", invalid_count.stderr)
            log_path = (
                Path(directory) / run_simulation.CONFIG.system.log.path /
                run_simulation.CONFIG.system.log.file
            )
            log_lines = log_path.read_text().splitlines()
            self.assertIn("Starting SimSoM simulation", log_lines[0])
            self.assertIn("Using config", log_lines[1])

            config = copy.deepcopy(run_simulation.CONFIG.config)
            config["setup_db"]["user_types"]["normal"]["post_labeling_functions"] = {
                "illegal_probability_n_survival_hours": {"probability": 0.1}
            }
            config_path = Path(directory) / "invalid.json"
            config_path.write_text(json.dumps(config))
            invalid_function = _run_runner(directory, "--simulator_spec", str(config_path))
            self.assertEqual(invalid_function.returncode, 2)
            self.assertIn("expected_survival_hours", invalid_function.stderr)
            self.assertNotIn("Traceback", invalid_function.stderr)

            missing_config = _run_runner(directory, "--simulator_spec", str(config_path.with_name("missing.json")))
            self.assertEqual(missing_config.returncode, 2)
            self.assertIn("Configuration file not found", missing_config.stderr)

            config = copy.deepcopy(run_simulation.CONFIG.config)
            config["mpi"]["processes"]["analytics"]["rank"] = 0
            config_path.write_text(json.dumps(config))
            invalid_layout = _run_runner(directory, "--simulator_spec", str(config_path))
            self.assertEqual(invalid_layout.returncode, 2)
            self.assertIn("MPI process ranks must be unique", invalid_layout.stderr)
            self.assertNotIn("Traceback", invalid_layout.stderr)

            config["mpi"]["processes"]["analytics"]["rank"] = 1
            config["mpi"]["num_procs"] = 2
            config_path.write_text(json.dumps(config))
            invalid_default_count = _run_runner(directory, "--simulator_spec", str(config_path))
            self.assertEqual(invalid_default_count.returncode, 2)
            self.assertIn("mpi.num_procs must be at least", invalid_default_count.stderr)

    def test_missing_mpi_launcher_exits_one_with_cause(self):
        with tempfile.TemporaryDirectory() as directory:
            result = _run_runner(directory, "--mpiexec", str(Path(directory) / "missing_mpiexec"))
        self.assertEqual(result.returncode, 1)
        self.assertIn("could not start MPI", result.stdout)
        self.assertIn("runner exit code 1", result.stdout)

    @unittest.skipUnless(
        os.environ.get("SIMSOM_TEST_MPI") == "1" and shutil.which("mpiexec"),
        "requires SIMSOM_TEST_MPI=1 in an MPI-enabled environment",
    )
    def test_rank_data_failure_and_shutdown_timeout_abort_mpi(self):
        with tempfile.TemporaryDirectory() as directory:
            script = Path(directory) / "fail_on_controller.py"
            for error_type, cause in (
                ("ValueError", "inconsistent setup data"),
                ("TimeoutError", "timed out waiting for shutdown acknowledgment"),
            ):
                with self.subTest(error_type=error_type):
                    script.write_text(
                        "import sys\n"
                        f"sys.path.insert(0, {str(SIMSOM_ROOT)!r})\n"
                        "import components.controller as controller\n"
                        f"def fail(_context): raise {error_type}({cause!r})\n"
                        "controller.run_controller = fail\n"
                        "import main\n"
                        "raise SystemExit(main.main())\n"
                    )
                    command = [
                        sys.executable, str(SIMSOM_ROOT / "run_simulation.py"),
                        "--num-procs", "4", "--script", str(script),
                    ]
                    environment = {**os.environ, "SIMSOM_INHERIT_MPI_PROCESS_GROUP": "1"}
                    environment.pop("MPI4PY_RC_INITIALIZE", None)
                    process = subprocess.Popen(
                        command, cwd=directory, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, text=True, start_new_session=True,
                        env=environment,
                    )
                    try:
                        output, _ = process.communicate(timeout=20)
                    except subprocess.TimeoutExpired:
                        os.killpg(process.pid, signal.SIGKILL)
                        process.communicate()
                        self.fail("MPI job hung after rank failure")
                    self.assertEqual(process.returncode, 1, output)
                    self.assertIn(f"SimSoM rank 0 failed: {error_type}: {cause}", output)


def _run_runner(directory: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run the public entry point with outputs in a temporary directory."""
    return subprocess.run(
        [sys.executable, str(SIMSOM_ROOT / "run_simulation.py"), "--num-procs", "4", *arguments],
        cwd=directory, capture_output=True, text=True, timeout=15,
        env={**os.environ, "MPI4PY_RC_INITIALIZE": "0"},
    )


class _DummyLogger:
    """Minimal logger used so runner tests do not write to the real log file."""

    def info(self, *_args, **_kwargs):
        pass

    def error(self, *_args, **_kwargs):
        pass

    def warning(self, *_args, **_kwargs):
        pass


def _run_status_lines(message: str, *, leading_blank: bool = True) -> list[str]:
    lines = [run_simulation.RUN_STATUS_DIVIDER, message, run_simulation.RUN_STATUS_DIVIDER, ""]
    return [""] + lines if leading_blank else lines


@contextmanager
def _patched_runner(stdout: io.StringIO):
    """Patch runner dependencies that would otherwise touch the real system."""
    with patch.object(
        sys,
        "argv",
        [
            "run_simulation.py",
            "--num-procs",
            "4",
            "--mpiexec",
            "mpiexec",
            "--python-exec",
            "python",
            "--script",
            "main.py",
        ],
    ), patch("run_simulation.get_logger", return_value=_DummyLogger()), patch(
        "run_simulation.get_log_file_path",
        return_value=Path("/tmp/simsom-test.log"),
    ), patch(
        "run_simulation.get_setup_status_file_path",
        return_value=Path("/tmp/setup_status.jsonl"),
    ), patch("run_simulation.subprocess.Popen") as run, redirect_stdout(stdout):
        run.return_value.wait.return_value = 0
        yield run


if __name__ == "__main__":
    unittest.main()
