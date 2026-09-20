"""Exercise the real executable through a PTY without a VM or display server."""

import fcntl
import os
from pathlib import Path
import pty
import select
import signal
import shutil
import struct
import subprocess
import tempfile
import termios
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ConductorTerminalTests(unittest.TestCase):
    def test_resize_and_exit_preserve_pty_lifecycle(self):
        binary = os.environ.get("CONDUCTOR_BIN")
        self.assertTrue(binary and Path(binary).is_file(), "Set CONDUCTOR_BIN to the built executable")
        with tempfile.TemporaryDirectory(prefix=".conductor-pty-test-", dir=ROOT) as directory:
            scratch = Path(directory)
            shell = scratch / "shell"
            shell.write_text(
                f"#!{shutil.which('bash')}\nstty size\n"
                "while IFS= read -r request; do stty size; done\n"
            )
            shell.chmod(0o755)
            master, slave = pty.openpty()
            self.addCleanup(os.close, master)
            self.addCleanup(os.close, slave)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 24, 100, 0, 0))
            env = dict(os.environ, SHELL=str(shell), XDG_RUNTIME_DIR=directory)
            process = subprocess.Popen(
                [binary, "--interactive", "--socket", str(scratch / "absent.sock")],
                stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True,
            )

            def read_until(expected, timeout=5):
                output = b""
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    self.assertIsNone(process.poll(), "Conductor exited while resizing")
                    readable, _, _ = select.select([master], [], [], 0.1)
                    if readable:
                        output += os.read(master, 65536)
                        if expected in output:
                            return output
                self.fail(f"Missing terminal output {expected!r}; got {output[-500:]!r}")

            try:
                read_until(b"23 100")
                # No keyboard input: resizing alone must redraw the surface.
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 18, 70, 0, 0))
                read_until(b"CONDUCTOR")
                os.write(master, b"size\n")
                read_until(b"17 70")
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 30, 120, 0, 0))
                read_until(b"CONDUCTOR")
                os.write(master, b"size\n")
                read_until(b"29 120")
                children = Path(f"/proc/{process.pid}/task/{process.pid}/children").read_text().split()
                os.write(master, b"\x01q")
                process.wait(timeout=3)
                for child in children:
                    status_file = Path(f"/proc/{child}/status")
                    deadline = time.monotonic() + 2
                    while status_file.exists() and time.monotonic() < deadline:
                        if "State:\tZ" in status_file.read_text():
                            break
                        time.sleep(0.05)
                    else:
                        self.assertFalse(status_file.exists(), "PTY shell survived after Conductor exited")
            finally:
                # Reap the shell even when testing an older executable that
                # leaked its PTY master descriptor across exec.
                child_list = Path(f"/proc/{process.pid}/task/{process.pid}/children")
                children = child_list.read_text().split() if child_list.exists() else []
                for child in children:
                    try:
                        os.killpg(int(child), signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                time.sleep(0.1)


if __name__ == "__main__":
    unittest.main()
