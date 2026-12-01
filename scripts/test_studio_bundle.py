"""Hermetic Studio bundle contracts and mocked Docker operations, not a hosted proof."""

from __future__ import annotations

import ast
import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / "deployment" / "studio"


def module(name: str):
    spec = importlib.util.spec_from_file_location(
        "studio_bundle_" + name, BUNDLE / (name + ".py")
    )
    assert spec is not None and spec.loader is not None
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


launcher = module("entrypoint")
ctl = module("studioctl")
IMAGE = "sha256:" + "a" * 64
PREVIOUS = "sha256:" + "b" * 64
AUTH = {
    "AI2027_OWNER_EMAIL": "owner@example.test",
    "GOOGLE_CLIENT_ID": "mock-client-id",
    "GOOGLE_CLIENT_SECRET": "mock-secret",
    "AI2027_CSRF_SECRET": "dummy-csrf-" * 5,
    "AI2027_API_TOKEN": "dummy-operator-" * 4,
}


class LauncherTests(unittest.TestCase):
    def test_private_auth_file_and_no_secret_echo(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "auth.json"
            path.write_text(json.dumps(AUTH))
            path.chmod(0o400)
            self.assertEqual(launcher.load_auth(path), AUTH)
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError, "private"):
                launcher.load_auth(path)
            link = Path(directory) / "link"
            link.symlink_to(path)
            with self.assertRaises(OSError):
                launcher.load_auth(link)

    def test_auth_rejects_extra_fields_bad_types_and_oversize(self):
        for value in (
            [],
            {},
            AUTH | {"OPENROUTER_API_KEY": "not-allowed"},
            AUTH | {"GOOGLE_CLIENT_SECRET": "a\nb"},
            AUTH | {"GOOGLE_CLIENT_SECRET": 123},
            AUTH | {"GOOGLE_CLIENT_SECRET": "x" * 17000},
        ):
            with (
                self.subTest(value_type=type(value).__name__),
                tempfile.TemporaryDirectory() as d,
            ):
                path = Path(d) / "auth.json"
                path.write_text(json.dumps(value))
                path.chmod(0o400)
                with self.assertRaises(ValueError):
                    launcher.load_auth(path)

    def test_environment_erases_keys_proxies_and_cost_overrides(self):
        base = {
            "PATH": "/bin",
            "AI2027_PUBLIC_ORIGIN": "https://studio.example.org",
            "AI2027_MAX_SPEND_USD": "900",
            "OPENROUTER_API_KEY": "mock",
            "GOOGLE_APPLICATION_CREDENTIALS": "/secret",
            "HTTPS_PROXY": "https://bad",
            "OLLAMA_BASE_URL": "https://bad",
            "VITE_OWNER_TOKEN": "mock",
        }
        env = launcher.child_environment(base, AUTH)
        self.assertEqual(env["AI2027_MAX_SPEND_USD"], "0")
        self.assertEqual(env["AI2027_SESSION_LEASE"], "enforce")
        for key in (
            "OPENROUTER_API_KEY",
            "HTTPS_PROXY",
            "OLLAMA_BASE_URL",
            "GOOGLE_APPLICATION_CREDENTIALS",
            "VITE_OWNER_TOKEN",
        ):
            self.assertNotIn(key, env)
        self.assertEqual(env["AI2027_API_TOKEN"], AUTH["AI2027_API_TOKEN"])
        with self.assertRaises(ValueError):
            launcher.child_environment(base, AUTH | {"AI2027_MAX_SPEND_USD": "100"})

    def test_origin_refuses_ambiguous_callback_addresses(self):
        for origin in (
            "",
            "http://studio.test",
            "https://a@b.test",
            "https://a.test/",
            "https://a.test?token=private",
            "https://a.test/path",
        ):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                launcher.public_origin(origin)

    def test_start_refuses_root_missing_mount_or_args_without_exec(self):
        for args, uid, mounted in (
            ([], 0, True),
            ([], 10001, False),
            (["--evil"], 10001, True),
        ):
            with (
                patch.object(launcher.os, "geteuid", return_value=uid),
                patch.object(launcher.os.path, "ismount", return_value=mounted),
                patch.object(launcher.os, "execve") as execute,
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(launcher.main(args), 1)
                execute.assert_not_called()

    def test_exec_uses_existing_single_worker_cli_and_dedicated_data(self):
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.object(launcher.os, "geteuid", return_value=10001),
            patch.object(launcher.os.path, "ismount", return_value=True),
            patch.object(launcher, "load_auth", return_value=AUTH),
            patch.dict(
                os.environ, {"AI2027_PUBLIC_ORIGIN": "https://studio.example.org"}
            ),
            patch.object(
                launcher.tempfile,
                "TemporaryFile",
                side_effect=lambda **_: open(Path(directory) / "probe", "w+b"),
            ),
            patch.object(launcher.os, "execve") as execute,
        ):
            self.assertEqual(launcher.main([]), 0)
            command, args, env = execute.call_args.args
            self.assertEqual(command, launcher.COMMAND[0])
            self.assertIn("/data/studio", args)
            self.assertNotIn("--workers", args)
            self.assertEqual(env["AI2027_BROWSER_AUTH"], "1")

    def test_health_uses_private_socket_and_fixed_host_without_proxy_or_secrets(self):
        with patch.object(launcher.urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value.__enter__.return_value.status = 200
            launcher.health("https://studio.example.org")
            request = opener.return_value.open.call_args.args[0]
            self.assertEqual(request.full_url, "http://127.0.0.1:8000/health")
            self.assertEqual(request.get_header("Host"), "studio.example.org")
            self.assertIsNone(request.get_header("Authorization"))


class ControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.config = {
            "public_host": "studio.example.org",
            "acme_email": "operator@example.org",
            "auth_file": str(self.root / "auth.json"),
            "data_dir": str(self.root / "data"),
            "tls_dir": str(self.root / "tls"),
            "state_dir": str(self.root / "state"),
        }
        for key in ("data_dir", "tls_dir", "state_dir"):
            Path(self.config[key]).mkdir(mode=0o700)
        Path(self.config["auth_file"]).write_text(json.dumps(AUTH))
        Path(self.config["auth_file"]).chmod(0o400)
        self.path = self.root / "config.json"
        self.path.write_text(json.dumps(self.config))
        self.path.chmod(0o600)

    def test_check_metadata_without_reading_auth_values(self):
        # Ownership is mocked to the current uid for hermetic tests, no root/chown needed.
        real_stat = Path.stat

        def mock_stat(path, *args, **kwargs):
            value = real_stat(path, *args, **kwargs)
            if path in (
                Path(self.config["data_dir"]),
                Path(self.config["tls_dir"]),
                Path(self.config["auth_file"]),
            ):
                fields = list(value)
                fields[4] = 10001
                return os.stat_result(fields)
            return value

        with patch.object(Path, "stat", mock_stat):
            self.assertEqual(ctl.load_config(self.path), self.config)
            Path(self.config["auth_file"]).chmod(0o644)
            with self.assertRaises(ValueError):
                ctl.load_config(self.path)
        with patch.object(ctl, "run") as execute:
            self.assertIn("UNVERIFIED", ctl.operate(self.config, "check"))
            execute.assert_not_called()

    def test_invalid_config_host_schema_and_path_fail_before_docker(self):
        for changes in (
            {"public_host": "bad; touch /tmp/x"},
            {"public_host": "a.trycloudflare.com"},
            {"public_host": "studio.invalid"},
            {"GOOGLE_CLIENT_SECRET": "forbidden-in-public-config"},
            {"data_dir": "/"},
            {"data_dir": "relative"},
        ):
            with self.subTest(changes=changes), patch.object(ctl, "run") as execute:
                self.path.write_text(json.dumps(self.config | changes))
                self.assertEqual(ctl.main(["check", "--config", str(self.path)]), 1)
                execute.assert_not_called()

    def test_symlink_or_checkout_paths_are_refused(self):
        link = self.root / "link"
        link.symlink_to(self.root / "data", target_is_directory=True)
        for path in (link, ROOT, ROOT / "deployment"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                ctl.plain_path(str(path))
        config_link = self.root / "config-link"
        config_link.symlink_to(self.path)
        with self.assertRaises(OSError):
            ctl.read_private_json(config_link)

    def test_explicit_exposure_flag_and_local_image_id_required(self):
        with patch.object(ctl, "run") as execute:
            for image, approved in (
                (IMAGE, False),
                ("latest", True),
                ("--privileged", True),
            ):
                with self.assertRaises(ValueError):
                    ctl.operate(self.config, "start", image=image, approved=approved)
            execute.assert_not_called()

    def test_start_update_and_rollback_keep_all_mounts_and_record_previous(self):
        with patch.object(
            ctl,
            "run",
            side_effect=lambda command, env: (
                env["AI2027_STUDIO_IMAGE"] if "inspect" in command else ""
            ),
        ) as execute:
            ctl.operate(self.config, "start", image=PREVIOUS, approved=True)
            ctl.operate(self.config, "start", image=IMAGE, approved=True)
            state_path = Path(self.config["state_dir"]) / "release.json"
            state = ctl.read_private_json(state_path)
            self.assertEqual((state["current"], state["previous"]), (IMAGE, PREVIOUS))
            self.assertEqual(stat.S_IMODE(state_path.stat().st_mode), 0o600)
            ctl.operate(self.config, "rollback", approved=True)
            self.assertEqual(ctl.read_private_json(state_path)["current"], PREVIOUS)
            for call in execute.call_args_list:
                command, env = call.args
                self.assertEqual(env["AI2027_DATA_DIR"], self.config["data_dir"])
                self.assertEqual(command[:3], ctl.DOCKER)
                self.assertNotIn("down", command)
                self.assertNotIn("prune", command)
                self.assertNotIn("-v", command)
                self.assertNotIn("AI2027_API_TOKEN", env)
            ctl.operate(self.config, "stop")
            self.assertTrue(Path(self.config["data_dir"]).is_dir())

    def test_failed_start_preserves_previous_release_record(self):
        state_path = Path(self.config["state_dir"]) / "release.json"
        ctl.write_state(state_path, self.config | {"current": PREVIOUS, "previous": ""})
        before = state_path.read_bytes()
        with (
            patch.object(ctl, "run", return_value=IMAGE),
            patch.object(
                ctl, "compose", side_effect=subprocess.CalledProcessError(1, "docker")
            ),
        ):
            with self.assertRaises(subprocess.CalledProcessError):
                ctl.operate(self.config, "start", image=IMAGE, approved=True)
        self.assertEqual(state_path.read_bytes(), before)

    def test_different_mount_cannot_be_silently_rolled_out(self):
        state_path = Path(self.config["state_dir"]) / "release.json"
        ctl.write_state(state_path, self.config | {"current": PREVIOUS})
        with patch.object(ctl, "run") as execute, self.assertRaises(ValueError):
            ctl.operate(
                self.config | {"data_dir": "/different"},
                "start",
                image=IMAGE,
                approved=True,
            )
        execute.assert_not_called()

    def test_build_requires_clean_revision_and_inspects_immutable_local_result(self):
        with (
            patch.object(ctl, "run", return_value="dirty"),
            self.assertRaises(ValueError),
        ):
            ctl.operate(self.config, "build")
        with patch.object(ctl, "run", side_effect=["", "c" * 40, "", IMAGE]) as execute:
            self.assertEqual(ctl.operate(self.config, "build"), IMAGE)
            command = execute.call_args_list[2].args[0]
            self.assertIn("build", command)
            self.assertIn(str(BUNDLE / "Dockerfile"), command)
            self.assertNotIn("push", command)

    def test_concurrent_controller_operation_is_refused(self):
        with ctl.operation_lock(Path(self.config["state_dir"])):
            with self.assertRaises(BlockingIOError):
                with ctl.operation_lock(Path(self.config["state_dir"])):
                    self.fail("Concurrent controller acquired lock")

    def test_inherited_compose_and_remote_docker_settings_are_not_forwarded(self):
        with patch.dict(
            os.environ,
            {
                "COMPOSE_FILE": "/bad",
                "DOCKER_HOST": "tcp://remote:2375",
                "AI2027_API_TOKEN": "private",
            },
        ):
            env = ctl.docker_env(self.config, IMAGE)
        for key in ("COMPOSE_FILE", "DOCKER_HOST", "AI2027_API_TOKEN"):
            self.assertNotIn(key, env)


class FileContractTests(unittest.TestCase):
    def test_compose_private_backend_hardening_and_fixed_mounts(self):
        compose = json.loads((BUNDLE / "compose.json").read_text())
        self.assertEqual(set(compose["services"]), {"studio", "edge"})
        studio, edge = compose["services"]["studio"], compose["services"]["edge"]
        self.assertNotIn("ports", studio)
        self.assertEqual(edge["ports"], ["80:80", "443:443"])
        self.assertEqual(studio["pull_policy"], "never")
        for service in (studio, edge):
            self.assertTrue(service["read_only"])
            self.assertEqual(service["user"], "10001:10001")
            self.assertEqual(service["cap_drop"], ["ALL"])
            self.assertNotIn("privileged", service)
            self.assertNotIn("network_mode", service)
            self.assertIn("mem_limit", service)
            self.assertIn("max-size", service["logging"]["options"])
        self.assertEqual(studio["environment"]["AI2027_MAX_SPEND_USD"], "0")
        self.assertNotIn("AI2027_API_TOKEN", studio["environment"])
        self.assertEqual(studio["volumes"][0]["target"], "/data")
        self.assertFalse(studio["volumes"][0]["bind"]["create_host_path"])
        self.assertTrue(studio["volumes"][1]["read_only"])

    def test_locked_build_and_sse_proxy_contracts(self):
        docker = (BUNDLE / "Dockerfile").read_text()
        for line in docker.splitlines():
            if line.startswith("FROM "):
                self.assertRegex(line, r"@sha256:[a-f0-9]{64}")
        for required in (
            "npm ci --ignore-scripts",
            "uv sync --locked --no-dev --no-editable",
            "USER 10001:10001",
            "COPY --from=ui",
            "kernel-2027/kernel2027",
        ):
            self.assertIn(required, docker)
        self.assertNotIn("COPY . ", docker)
        ignore = (BUNDLE / "Dockerfile.dockerignore").read_text()
        self.assertIn("**/.env*", ignore)
        self.assertIn("**/credentials.json", ignore)
        caddy = (BUNDLE / "Caddyfile").read_text()
        self.assertIn("flush_interval -1", caddy)
        self.assertIn("output discard", caddy)
        self.assertIn("admin off", caddy)
        self.assertNotIn("/ops", caddy)

    def test_new_deployment_helpers_are_stdlib_only(self):
        for path in BUNDLE.glob("*.py"):
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                names = (
                    [alias.name.split(".")[0] for alias in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module.split(".")[0]]
                    if isinstance(node, ast.ImportFrom)
                    and node.module
                    and node.level == 0
                    else []
                )
                for name in names:
                    self.assertIn(name, sys.stdlib_module_names)


if __name__ == "__main__":
    unittest.main()
