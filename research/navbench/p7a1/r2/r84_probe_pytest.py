"""pytest wrapper so DEV's site-node conftest autouse fixtures (test error bounds, fake disk, latch policy) apply
to the R84 probes exactly as they do to DEV's own D85/D86 e2e tests.  Run with:  -p conftest  (site-node/tests first
on PYTHONPATH) and R84_OUT=<dir>."""
import asyncio, os, sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def test_r84_probe(monkeypatch):
    import r84_d85_d86_probe as P
    P.MP_FACTORY = lambda: monkeypatch
    asyncio.run(P.main(os.environ["R84_OUT"]))
