"""Explicit, idempotent audio metadata recovery; dry-run by default.

Run with: python -m scripts.backfill_audio_metadata [--track-id ID] [--apply]
"""

import argparse
import json

from app.db import SessionLocal
from app.services.loudness import backfill_bit_depth


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Persist metadata updates.")
    parser.add_argument("--track-id", type=int, help="Limit recovery to one track.")
    args = parser.parse_args()
    if args.track_id is not None and args.track_id < 1:
        parser.error("--track-id must be positive")
    with SessionLocal() as session:
        report = backfill_bit_depth(session, apply=args.apply, track_id=args.track_id)
        if args.apply:
            session.commit()
        print(json.dumps({"applied": args.apply, "media": report}, ensure_ascii=False))


if __name__ == "__main__":
    main()
