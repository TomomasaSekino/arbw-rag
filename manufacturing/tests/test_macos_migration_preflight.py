"""Read-only migration preflight unit tests (runs without macOS)."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch, Mock

PATH = Path(__file__).resolve().parents[1] / "scripts" / "macos_migration_preflight.py"
spec = importlib.util.spec_from_file_location("preflight", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

class PreflightTests(unittest.TestCase):
    def test_missing_binary_is_not_in_path(self):
        with patch.object(module.shutil, "which", return_value=None):
            self.assertEqual(module.command_state(["n8n", "--version"])["status"], "not_in_path")

    def test_user_value_not_exposed(self):
        with patch.object(module.shutil, "which", return_value="/usr/bin/id"), patch.object(module.subprocess, "run", return_value=Mock(returncode=0, stdout="luna-user\n", stderr="")):
            self.assertEqual(module.command_state(["id", "-un"]), {"status": "ok", "is_expected_user": True})

    def test_system_launchd_registered(self):
        with patch.object(module.shutil, "which", return_value="/bin/launchctl"), patch.object(
            module.subprocess, "run",
            return_value=Mock(returncode=0, stdout="token_password_xyz", stderr="")
        ) as run:
            value = module.n8n_launchd()
            self.assertEqual(value, {"status": "ok", "registration": "registered"})
            self.assertEqual(run.call_args.args[0], ["launchctl", "print", "system/com.shaman.n8n"])
            self.assertNotIn("token_password_xyz", str(value))

    def test_system_launchd_failure_is_unknown_not_absent(self):
        with patch.object(module.shutil, "which", return_value="/bin/launchctl"), patch.object(
            module.subprocess, "run",
            return_value=Mock(returncode=113, stdout="", stderr="permission denied")
        ):
            self.assertEqual(module.n8n_launchd()["registration"], "unverified")

    def test_system_listener_parsing_all_addresses(self):
        output = (
            "Active Internet connections (including servers)\n"
            "Proto Recv-Q Send-Q Local Address Foreign Address (state)\n"
            "tcp4 0 0 *.5678 *.* LISTEN\n"
            "tcp4 0 0 10.0.0.5.5432 *.* LISTEN\n"
            "tcp6 0 0 ::1.6432 *.* LISTEN\n"
            "tcp6 0 0 fe80::1%lo0.7000 *.* LISTEN\n"
            "tcp4 0 0 127.0.0.1.8080 *.* ESTABLISHED\n"
        )
        with patch.object(module.shutil, "which", return_value="/usr/sbin/netstat"), patch.object(
            module.subprocess, "run", return_value=Mock(returncode=0, stdout=output, stderr="")
        ) as run:
            data = module.listening_ports()
            self.assertEqual(data["status"], "ok")
            self.assertEqual(data["ports"], [5432, 5678, 6432, 7000])
            self.assertEqual(run.call_args.args[0], ["netstat", "-anv", "-p", "tcp"])
            self.assertNotIn("10.0.0.5", str(data))

    def test_tcp46_listener_is_included(self):
        output = (
            "Active Internet connections (including servers)\n"
            "Proto Recv-Q Send-Q Local Address Foreign Address (state)\n"
            "tcp46 0 0 *.5678 *.* LISTEN\n"
            "tcp4 0 0 10.0.0.5.5432 *.* LISTEN\n"
        )
        with patch.object(module.shutil, "which", return_value="/usr/sbin/netstat"), patch.object(
            module.subprocess, "run", return_value=Mock(returncode=0, stdout=output, stderr="")
        ):
            data = module.listening_ports()
            self.assertEqual(data["status"], "ok")
            self.assertEqual(data["ports"], [5432, 5678])
            self.assertEqual(data["unparsed_listeners"], 0)

    def test_unknown_protocol_listen_fails_closed(self):
        output = (
            "Proto Recv-Q Send-Q Local Address Foreign Address (state)\n"
            "tcp4 0 0 10.0.0.5.5432 *.* LISTEN\n"
            "mystery 0 0 *.5678 *.* LISTEN\n"
        )
        with patch.object(module.shutil, "which", return_value="/usr/sbin/netstat"), patch.object(
            module.subprocess, "run", return_value=Mock(returncode=0, stdout=output, stderr="")
        ):
            data = module.listening_ports()
            self.assertEqual(data["status"], "unverified")
            self.assertEqual(data["ports"], [5432])
            self.assertEqual(data["unparsed_listeners"], 1)

    def test_short_tcp46_listen_fails_closed(self):
        output = (
            "Proto Recv-Q Send-Q Local Address Foreign Address (state)\n"
            "tcp46 *.5678 LISTEN\n"
        )
        with patch.object(module.shutil, "which", return_value="/usr/sbin/netstat"), patch.object(
            module.subprocess, "run", return_value=Mock(returncode=0, stdout=output, stderr="")
        ):
            data = module.listening_ports()
            self.assertEqual(data["status"], "unverified")
            self.assertEqual(data["unparsed_listeners"], 1)

    def test_listener_unparsed_line_fails_closed(self):
        output = "Proto Recv-Q Send-Q Local Address Foreign Address (state)\n" + "tcp4 0 0 mystery *.* LISTEN\n"
        with patch.object(module.shutil, "which", return_value="/usr/sbin/netstat"), patch.object(
            module.subprocess, "run", return_value=Mock(returncode=0, stdout=output, stderr="")
        ):
            self.assertEqual(module.listening_ports()["status"], "unverified")

    def test_listener_permission_or_command_failure_is_unknown(self):
        with patch.object(module.shutil, "which", return_value="/usr/sbin/netstat"), patch.object(
            module.subprocess, "run", return_value=Mock(returncode=1, stdout="", stderr="error")
        ):
            self.assertEqual(module.listening_ports()["status"], "unverified")

    def test_db_port_not_reported_as_free_without_system_confirmation(self):
        with patch.object(module, "listening_ports", return_value={
            "status": "unverified", "ports": [], "unparsed_listeners": 1
        }), patch.object(module, "command_state", return_value={"status": "not_in_path"}), patch.object(
            module, "n8n_launchd", return_value={"status": "unverified", "registration": "unverified"}
        ), patch.object(module, "port_state", return_value="not_reachable"), patch.object(
            module.os.path, "isfile", return_value=False
        ):
            report = module.inventory(5432)
            self.assertEqual(report["candidate_db_port"]["status"], "unverified")

    def test_timeout_is_bounded(self):
        with patch.object(module.shutil, "which", return_value="/usr/bin/n8n"), patch.object(module.subprocess, "run", side_effect=subprocess.TimeoutExpired("n8n", 6)):
            self.assertEqual(module.command_state(["n8n", "--version"])["status"], "unavailable")

    def test_non_macos_does_not_read_host(self):
        with patch.object(module.sys, "platform", "linux"), patch.object(module, "inventory", side_effect=AssertionError("should not run")):
            self.assertEqual(module.main([]), 2)

    def test_unbounded_port_rejected(self):
        with self.assertRaises(SystemExit):
            module.main(["--db-port", "99999"])

if __name__ == "__main__":
    unittest.main()
