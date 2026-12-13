import os
import pathlib
import re
import subprocess
import sys
import tempfile
import time

import argon2
import fastapi
import feedparser
import h3
import httpx
import psutil
import rapidfuzz
import uvicorn


def run_stage():
    cell = h3.latlng_to_cell(6.5244, 3.3792, 7)
    h3.grid_ring(cell, 2)
    rapidfuzz.fuzz.token_set_ratio("fire at lekki market", "large fire at lekki market")
    re.search(r"fire", "fire at lekki market")
    return None


def main():
    proc = None
    tmpdir = None
    try:
        # Phase 1: in-process load
        run_stage()
        in_process_mb = psutil.Process().memory_info().rss / (1024 * 1024)

        # Phase 2: subprocess launch
        tmpdir = pathlib.Path(tempfile.mkdtemp())
        app_path = tmpdir / "bench_app.py"
        app_path.write_text(
            "import fastapi\n"
            "import h3\n"
            "import rapidfuzz\n"
            "app = fastapi.FastAPI()\n"
            "@app.get('/health')\n"
            "def health():\n"
            "    h3.latlng_to_cell(0, 0, 7)\n"
            "    rapidfuzz.fuzz.token_set_ratio('a', 'b')\n"
            "    return {'ok': True}\n",
            encoding="utf-8",
        )
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "bench_app:app", "--port", "8877", "--log-level", "warning", "--workers", "1"],
            cwd=tmpdir,
        )
        deadline = time.time() + 15
        healthy = False
        while time.time() < deadline:
            try:
                resp = httpx.get("http://127.0.0.1:8877/health", timeout=2)
                if resp.status_code == 200:
                    healthy = True
                    break
            except Exception:
                pass
            time.sleep(0.2)
        if not healthy:
            raise RuntimeError("uvicorn did not become ready within 15 seconds")
        for _ in range(10):
            resp = httpx.get("http://127.0.0.1:8877/health", timeout=5)
            if resp.status_code != 200:
                raise RuntimeError(f"health check returned {resp.status_code}")

        # Phase 3: measurement
        uvicorn_mb = psutil.Process(proc.pid).memory_info().rss / (1024 * 1024)

        print(f"IN_PROCESS_MB: {in_process_mb:.1f}")
        print(f"UVICORN_MB: {uvicorn_mb:.1f}")
        print(f"PLATFORM: {sys.platform}")
        return 0
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
        if tmpdir is not None:
            for child in tmpdir.iterdir():
                if child.is_file():
                    child.unlink()
            tmpdir.rmdir()


if __name__ == "__main__":
    sys.exit(main())
