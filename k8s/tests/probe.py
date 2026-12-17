"""In-cluster traffic probe: hammer the Service for N seconds and report availability as JSON.

Usage (inside the client pod): python -c "$(cat probe.py)" <url> <seconds>
"""
import json
import sys
import time
import urllib.error
import urllib.request

url, seconds = sys.argv[1], float(sys.argv[2])
ok = failed = 0
errors: dict[str, int] = {}
end = time.monotonic() + seconds
while time.monotonic() < end:
    try:
        with urllib.request.urlopen(url, timeout=2) as resp:
            if resp.status == 200:
                ok += 1
            else:
                failed += 1
                errors[str(resp.status)] = errors.get(str(resp.status), 0) + 1
    except urllib.error.HTTPError as exc:
        failed += 1
        errors[str(exc.code)] = errors.get(str(exc.code), 0) + 1
    except Exception as exc:  # connection reset/refused, timeout
        failed += 1
        errors[type(exc).__name__] = errors.get(type(exc).__name__, 0) + 1
    time.sleep(0.05)
total = ok + failed
print(json.dumps({"total": total, "ok": ok, "failed": failed,
                  "availability_pct": round(100.0 * ok / total, 2) if total else 0.0, "errors": errors}))
