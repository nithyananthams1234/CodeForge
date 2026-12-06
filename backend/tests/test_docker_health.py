from contextlib import ExitStack
import subprocess
import unittest
from unittest.mock import patch

from app.services.docker_health import RUNNER_IMAGES, inspect_docker_readiness


def _process(returncode, stdout="", stderr=""):
    return subprocess.CompletedProcess(["docker"], returncode, stdout, stderr)


class DockerHealthTests(unittest.TestCase):
    def _docker_environment(self, docker_output):
        stack = ExitStack()
        stack.enter_context(
            patch("app.services.docker_health.shutil.which", return_value="docker")
        )
        stack.enter_context(
            patch(
                "app.services.docker_health._docker_desktop_executable",
                return_value=None,
            )
        )
        stack.enter_context(
            patch(
                "app.services.docker_health._docker_desktop_running",
                return_value=None,
            )
        )
        stack.enter_context(
            patch(
                "app.services.docker_health._run_docker",
                side_effect=docker_output,
            )
        )
        return stack

    def test_missing_cli_is_not_reported_as_ready(self):
        with (
            patch("app.services.docker_health.shutil.which", return_value=None),
            patch(
                "app.services.docker_health._docker_desktop_executable",
                return_value=None,
            ),
        ):
            status = inspect_docker_readiness()

        self.assertFalse(status["docker_cli_available"])
        self.assertFalse(status["docker_engine_available"])
        self.assertFalse(status["ready"])
        self.assertEqual(status["state"], "docker_not_installed")

    def test_cli_without_a_responsive_engine_is_not_ready(self):
        with self._docker_environment([_process(1, stderr="engine unavailable")]):
            status = inspect_docker_readiness()

        self.assertTrue(status["docker_cli_available"])
        self.assertFalse(status["docker_engine_available"])
        self.assertFalse(status["ready"])
        self.assertIn("engine", status["message"].lower())

    def test_running_engine_with_missing_images_is_not_ready(self):
        with self._docker_environment(
            [
                _process(0, "29.9.3|linux"),
                _process(0, "codeforge-python-runner:latest\n"),
            ]
        ):
            status = inspect_docker_readiness()

        self.assertTrue(status["docker_engine_available"])
        self.assertFalse(status["ready"])
        self.assertEqual(status["state"], "runner_images_missing")
        self.assertEqual(
            set(status["missing_runner_images"]),
            set(RUNNER_IMAGES.values()) - {"codeforge-python-runner:latest"},
        )

    def test_engine_and_every_runner_image_are_required_for_readiness(self):
        image_listing = "\n".join(RUNNER_IMAGES.values())
        with self._docker_environment(
            [
                _process(0, "29.9.3|linux"),
                _process(0, image_listing),
            ]
        ):
            status = inspect_docker_readiness()

        self.assertTrue(status["docker_engine_available"])
        self.assertTrue(status["ready"])
        self.assertEqual(status["state"], "ready")
        self.assertTrue(
            all(image["available"] for image in status["runner_images"].values())
        )
