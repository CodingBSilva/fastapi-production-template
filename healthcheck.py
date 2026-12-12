"""
Container health check: exit 0 if the liveness endpoint answers 200.

Uses only the standard library, so the image needs no curl or wget. It checks
/livez, not /readyz: a failing dependency should take the instance out of the
load balancer, not get the container restarted.
"""

import os
import sys
import urllib.request

port = os.environ.get("PORT", "8000")

try:
    # urlopen raises on connection errors and on non-2xx answers alike.
    urllib.request.urlopen(f"http://127.0.0.1:{port}/livez", timeout=2)
except Exception:
    sys.exit(1)
