"""Seed script to create a sample 4x8 mixed parking layout (Two-Wheeler & Four-Wheeler slots).

Usage (from the project root):
    python scripts/seed_parking.py
"""

import sys
from datetime import datetime, timezone
from pathlib import Path

# Ensure the project root is importable when running as a standalone script.
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.database import SessionLocal, init_db, seed_initial_data
from app.models import ParkingLayout, ParkingSlot, Vehicle


def seed_parking_layout() -> None:
    """Create a 4x8 parking grid: Rows A-B for Two-Wheelers, Rows C-D for Four-Wheelers."""
    init_db()
    db = SessionLocal()
    try:
        seed_initial_data(db)

        # Ensure sample registered vehicles have a realistic mix of types for demo.
        bike_sample = db.query(Vehicle).filter(Vehicle.reg_number == "DL01CA9988").first()
        if bike_sample is not None:
            bike_sample.vehicle_type = "TWO_WHEELER"

        # Update or create the single ParkingLayout row (4 rows x 8 cols).
        layout = db.query(ParkingLayout).order_by(ParkingLayout.id.asc()).first()
        if layout is None:
            layout = ParkingLayout(grid_rows=4, grid_cols=8, updated_at=datetime.now(timezone.utc))
            db.add(layout)
            db.flush()
        else:
            layout.grid_rows = 4
            layout.grid_cols = 8
            layout.updated_at = datetime.now(timezone.utc)

        if db.query(ParkingSlot).count() > 0:
            db.commit()
            print("Parking slots already exist. Skipping slot creation (layout kept at 4x8).")
            return

        # Leave col 3 and col 4 empty on Row B/C? Keep a clean central driving aisle gap on row D or all active.
        row_labels = ["A", "B", "C", "D"]
        created = 0
        for r, letter in enumerate(row_labels):
            slot_type = "TWO_WHEELER" if r < 2 else "FOUR_WHEELER"
            slot_num = 0
            for c in range(8):
                # Leave two cells empty as a small entrance aisle on the bottom row (C4/C5 or D4/D5).
                if r == 3 and c in (3, 4):
                    continue
                slot_num += 1
                db.add(
                    ParkingSlot(
                        label=f"{letter}{slot_num}",
                        row=r,
                        col=c,
                        slot_type=slot_type,
                        status="AVAILABLE",
                        current_log_id=None,
                        is_active=True,
                    )
                )
                created += 1

        db.commit()
        print(f"Seeded 4x8 parking layout with {created} active slots (Rows A-B: 2W, Rows C-D: 4W).")
    finally:
        db.close()


if __name__ == "__main__":
    seed_parking_layout()
