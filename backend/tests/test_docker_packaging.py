from __future__ import annotations

import shlex
import subprocess
import unittest
from pathlib import Path


class DockerPackagingTests(unittest.TestCase):
    def test_copy_sources_exist_in_a_clean_checkout(self) -> None:
        backend_dir = Path(__file__).resolve().parents[1]
        repository_dir = backend_dir.parent
        tracked_files = set(
            subprocess.check_output(
                ["git", "ls-files", "--full-name", "backend"],
                cwd=repository_dir,
                text=True,
            ).splitlines()
        )

        missing_sources: list[str] = []
        for raw_line in (backend_dir / "Dockerfile").read_text(encoding="utf-8").splitlines():
            if not raw_line.lstrip().upper().startswith("COPY "):
                continue
            tokens = shlex.split(raw_line, comments=True)
            arguments = [token for token in tokens[1:] if not token.startswith("--")]
            for source in arguments[:-1]:
                normalized = f"backend/{source.lstrip('./').rstrip('/')}"
                if not any(
                    tracked == normalized or tracked.startswith(f"{normalized}/")
                    for tracked in tracked_files
                ):
                    missing_sources.append(source)

        self.assertEqual(
            missing_sources,
            [],
            "Docker COPY sources must exist in a clean Git checkout",
        )


if __name__ == "__main__":
    unittest.main()
