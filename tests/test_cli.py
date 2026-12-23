from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

FAKE_YTDLP = """#!/bin/sh
if [ -n "${DLER_TEST_ARGS_LOG:-}" ]; then
  printf '%s\\n' "$*" >> "$DLER_TEST_ARGS_LOG"
fi
case " $* " in
  *" --version "*)
    printf '%s\\n' "fake-yt-dlp 1.0"
    ;;
  *" --dump-single-json "*)
    printf '%s\\n' '{"id":"abc123","title":"CLI video","uploader":"Tester","duration_string":"2:00","webpage_url":"https://example.com/video","extractor_key":"Example","formats":[]}'
    ;;
esac
exit 0
"""


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()
        ytdlp = self.bin_dir / "yt-dlp"
        ytdlp.write_text(FAKE_YTDLP, encoding="utf-8")
        ytdlp.chmod(0o755)
        for name in ("mpv", "ffmpeg"):
            stub = self.bin_dir / name
            stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            stub.chmod(0o755)
        self.env = os.environ.copy()
        self.env["PYTHONPATH"] = str(ROOT)
        self.env["PATH"] = f"{self.bin_dir}:{self.env.get('PATH', '')}"
        self.env["XDG_CONFIG_HOME"] = str(self.root / "config")
        self.env["DLER_TEST_ARGS_LOG"] = str(self.root / "yt-dlp-args.log")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "dler", *args],
            cwd=self.root,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def test_help_lists_tui_and_cli_commands(self) -> None:
        result = self.run_cli("--help")
        self.assertEqual(result.returncode, 0)
        for command in ("tui", "info", "download", "play", "doctor", "ytdlp"):
            self.assertIn(command, result.stdout)

    def test_info_json(self) -> None:
        result = self.run_cli(
            "info",
            "https://example.com/video",
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["data"]["media"]["title"], "CLI video")

    def test_download_dry_run_json(self) -> None:
        result = self.run_cli(
            "download",
            "https://example.com/video",
            "--dry-run",
            "--json",
            "--out",
            str(self.root / "downloads"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["data"]["dry_run"])
        self.assertEqual(payload["data"]["mode"], "video-best")
        self.assertEqual(payload["data"]["items"][0]["title"], "CLI video")

    def test_download_url_file_json(self) -> None:
        url_file = self.root / "urls.txt"
        url_file.write_text(
            "https://example.com/one\n"
            "https://example.com/two\n",
            encoding="utf-8",
        )
        result = self.run_cli(
            "download",
            "--url-file",
            str(url_file),
            "--dry-run",
            "--json",
            "--out",
            str(self.root / "downloads"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(len(payload["data"]["items"]), 2)

    def test_download_json(self) -> None:
        result = self.run_cli(
            "download",
            "https://example.com/video",
            "--json",
            "--out",
            str(self.root / "downloads"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["data"]["items"][0]["ok"])

    def test_download_uses_persisted_mode(self) -> None:
        config_dir = self.root / "config" / "dler"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text(
            json.dumps({"mode": "audio-high"}),
            encoding="utf-8",
        )
        result = self.run_cli(
            "download",
            "https://example.com/video",
            "--json",
            "--out",
            str(self.root / "downloads"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / "yt-dlp-args.log").read_text(encoding="utf-8")
        self.assertIn("--extract-audio", log)
        self.assertIn("--audio-quality 2", log)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["data"]["mode"], "audio-high")

    def test_download_reads_shared_ytdlp_arguments(self) -> None:
        config_dir = self.root / "config" / "dler"
        config_dir.mkdir(parents=True)
        (config_dir / "config.json").write_text(
            json.dumps({"ytdlp_args_text": "--limit-rate 5M\n"}),
            encoding="utf-8",
        )
        result = self.run_cli(
            "download",
            "https://example.com/video",
            "--json",
            "--out",
            str(self.root / "downloads"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        log = (self.root / "yt-dlp-args.log").read_text(encoding="utf-8")
        self.assertIn("--limit-rate 5M", log)

    def test_download_persists_cli_settings_to_shared_config(self) -> None:
        output = self.root / "chosen-downloads"
        result = self.run_cli(
            "download",
            "https://example.com/video",
            "--mode",
            "video-720",
            "--format",
            "bv*[height<=720]+ba/b",
            "--out",
            str(output),
            "--json",
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(
            (self.root / "config" / "dler" / "config.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(config["mode"], "video-720")
        self.assertEqual(config["download_dir"], str(output))
        self.assertEqual(config["format"], "bv*[height<=720]+ba/b")

    def test_download_dry_run_rejects_unknown_mode(self) -> None:
        result = self.run_cli(
            "download",
            "https://example.com/video",
            "--dry-run",
            "--mode",
            "nonsense",
            "--json",
            "--out",
            str(self.root / "downloads"),
        )
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "invalid_mode")

    def test_doctor_json(self) -> None:
        result = self.run_cli(
            "doctor",
            "--json",
            "--out",
            str(self.root / "downloads"),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(any(
            check["name"] == "yt-dlp" and check["ok"]
            for check in payload["data"]["checks"]
        ))

    def test_tui_refuses_non_terminal(self) -> None:
        result = self.run_cli("tui", "--out", str(self.root / "downloads"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("requires an interactive terminal", result.stderr)

    def test_json_error_shape(self) -> None:
        result = self.run_cli("info", "", "--json")
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "invalid_url")

    def test_raw_ytdlp_escape_hatch(self) -> None:
        result = self.run_cli("ytdlp", "--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("fake-yt-dlp 1.0", result.stdout)


if __name__ == "__main__":
    unittest.main()
