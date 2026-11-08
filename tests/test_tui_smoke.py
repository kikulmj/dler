from __future__ import annotations

import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ANSI_RE = re.compile(rb"\x1b\[[0-?]*[ -/]*[@-~]|\x1b\([A-Z0-9]")


class TuiSmokeTest(unittest.TestCase):
    def test_command_composer_and_editors(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            temp_path = Path(temp)
            bin_path = temp_path / "bin"
            bin_path.mkdir()
            ytdlp = bin_path / "yt-dlp"
            ytdlp.write_text(
                """#!/bin/sh
case " $* " in
  *" --dump-single-json "*)
    printf '%s\\n' '{"title":"TUI test video","uploader":"Terminal","duration_string":"1:00","webpage_url":"https://example.com/video"}'
    ;;
  *)
    printf '%s\\n' "$*" >> "$DLER_TEST_DOWNLOAD_LOG"
    printf '%s\\n' '[download] 100% of 1MiB in 00:01'
    ;;
esac
exit 0
""",
                encoding="utf-8",
            )
            ytdlp.chmod(0o755)

            cookie_file = temp_path / "cookies.json"
            cookie_file.write_text(
                json.dumps(
                    {
                        "cookies": [
                            {
                                "domain": ".example.com",
                                "hostOnly": False,
                                "name": "SID",
                                "path": "/",
                                "secure": True,
                                "expirationDate": 1900000000,
                                "value": "secret",
                            },
                            {
                                "domain": "example.com",
                                "hostOnly": True,
                                "name": "theme",
                                "path": "/",
                                "session": True,
                                "value": "dark",
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )

            master, slave = pty.openpty()
            fcntl.ioctl(
                slave,
                termios.TIOCSWINSZ,
                struct.pack("HHHH", 32, 110, 0, 0),
            )
            env = os.environ.copy()
            env.update(
                {
                    "TERM": "xterm-256color",
                    "PYTHONPATH": str(ROOT),
                    "XDG_CONFIG_HOME": str(temp_path / "config"),
                    "XDG_CACHE_HOME": str(temp_path / "cache"),
                    "DLER_DOWNLOAD_DIR": str(temp_path / "downloads"),
                    "DLER_TEST_DOWNLOAD_LOG": str(temp_path / "download.log"),
                    "PATH": f"{bin_path}:{env.get('PATH', '')}",
                }
            )
            process = subprocess.Popen(
                [sys.executable, "-m", "dler", "tui"],
                cwd=ROOT,
                env=env,
                stdin=slave,
                stdout=slave,
                stderr=slave,
                start_new_session=True,
            )
            os.close(slave)
            output = bytearray()

            def rendered() -> str:
                return ANSI_RE.sub(b"", output).decode("utf-8", "replace")

            def read_until(needle: bytes, timeout: float = 4.0) -> bool:
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    readable, _, _ = select.select([master], [], [], 0.1)
                    if readable:
                        try:
                            output.extend(os.read(master, 65536))
                        except OSError:
                            break
                    if needle in ANSI_RE.sub(b"", output):
                        return True
                return False

            def send(value: str) -> None:
                os.write(master, value.encode())

            try:
                self.assertTrue(read_until(b"[URL]"))
                self.assertIn("dler 0.6.2", rendered())
                self.assertIn("DOWNLOADS", rendered())
                self.assertIn("No downloads yet", rendered())

                send("https://example.com/audio.mp3\n")
                self.assertTrue(read_until(b"TUI test video"))
                self.assertTrue(read_until(b"Completed: TUI test video"))
                download_log = (temp_path / "download.log").read_text(encoding="utf-8")
                self.assertIn("--extract-audio", download_log)

                send("/")
                self.assertTrue(read_until(b"download URL using the best"))
                self.assertTrue(read_until(b"set cookie file path"))
                os.write(master, b"\x1bOB")
                time.sleep(0.1)
                send("\n")
                send(f"{cookie_file}\n")
                self.assertTrue(read_until(b"JSON"))
                self.assertTrue(read_until(b"2 cookies"))

                send("!")
                self.assertTrue(read_until(b"open the Cookie text editor"))
                send("c\n")
                self.assertTrue(read_until(b"COOKIE EDITOR"))
                self.assertTrue(read_until(b'"domain"'))
                send("\x1b")
                self.assertTrue(read_until(b"Editor closed"))

                send("!setup\n")
                self.assertTrue(read_until(b"YT-DLP SETUP"))
                send("--limit-rate 5M\n")
                send("\x13")
                self.assertTrue(read_until(b"Saved yt-dlp setup"))
                send("\x1b")
                self.assertTrue(read_until(b"Editor closed"))

                url_file = temp_path / "urls.txt"
                url_file.write_text(
                    "https://example.com/one.mp3\n"
                    "https://example.com/two.mp3\n",
                    encoding="utf-8",
                )
                send(f"/import {url_file}\n")
                self.assertTrue(read_until(b"Imported 2 URL(s)"))
                time.sleep(0.3)
                download_log = (temp_path / "download.log").read_text(encoding="utf-8")
                self.assertIn("--limit-rate 5M", download_log)

                typo_target = temp_path / "Downloads"
                typo_target.mkdir()
                send(f"/output {temp_path / 'Downlaods'}")
                self.assertTrue(read_until(b"directory"))
                send("\t")
                time.sleep(0.1)
                send("\n")
                self.assertTrue(read_until(b"Download directory:"))

                output_dir = temp_path / "chosen-downloads"
                time.sleep(0.2)
                send(f"/output {output_dir}\n")
                self.assertTrue(read_until(str(output_dir).encode()))
                config_path = temp_path / "config" / "dler" / "config.json"
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    if (
                        config_path.exists()
                        and str(output_dir) in config_path.read_text(encoding="utf-8")
                    ):
                        break
                    time.sleep(0.05)
                self.assertIn(
                    str(output_dir),
                    config_path.read_text(encoding="utf-8"),
                )

                send("/help\n")
                self.assertTrue(read_until(b"dler command reference"))
                send("\x1b")
                time.sleep(0.3)
                send("/quit\n")
                process.wait(timeout=3)
                self.assertEqual(process.returncode, 0, rendered())
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=1)
                os.close(master)


if __name__ == "__main__":
    unittest.main()
