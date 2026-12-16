#!/usr/bin/env python3
"""SSE client to watch alert stream from sentinel-grid."""
import os
import sys
import json
import httpx


def main() -> int:
    url = os.environ.get("SENTINEL_STREAM_URL", "http://localhost:8000/v1/stream")
    print(f"Connecting to {url}...", file=sys.stderr)
    try:
        with httpx.stream("GET", url, timeout=None) as resp:
            resp.raise_for_status()
            print("Connected.", file=sys.stderr)
            for line in resp.iter_lines():
                if not line:
                    continue
                if line.startswith("data: "):
                    try:
                        payload = json.loads(line[6:])
                        print(json.dumps(payload))
                    except json.JSONDecodeError:
                        pass
                elif line.startswith(":"):
                    pass
    except KeyboardInterrupt:
        print("Interrupted.", file=sys.stderr)
        return 0
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())