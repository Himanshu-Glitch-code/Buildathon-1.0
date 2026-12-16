"""Insert SIMULATED past tickets so hotspot prediction has history to learn from in a demo.

    python scripts/simulate_history.py [--lat 12.93 --lng 77.54 --years 2]

Rows are marked simulated=1 (never shown in queues/maps/stats; the hotspot API says how many it used).
Remove them with:  python scripts/simulate_history.py --delete
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app import config, db  # noqa: E402
from app.simulate import simulate  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("--lat", type=float, default=config.MAP_CENTER["lat"])
ap.add_argument("--lng", type=float, default=config.MAP_CENTER["lng"])
ap.add_argument("--years", type=int, default=2)
ap.add_argument("--delete", action="store_true")
a = ap.parse_args()
if a.delete:
    with db.tx() as c:
        n = c.execute("DELETE FROM tickets WHERE simulated = 1").rowcount
    print(f"deleted {n} simulated tickets")
else:
    print(f"inserted {simulate(a.lat, a.lng, a.years)} SIMULATED past tickets (simulated=1)")
