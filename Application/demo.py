"""Run python demo.py. Only a temporary database copy receives writes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from shutil import copyfile
from src import rental_service as service


def main():
    with TemporaryDirectory() as tmp:
        db = Path(tmp) / "demo.db"
        copyfile(Path(__file__).parent / "data/camera_rental_imported.db", db)
        start, due = "2026-11-12 10:00:00", "2026-11-14 10:00:00"
        user = "U00001"
        stock = service.find_available_units(db, start, due)
        unit = stock[0]["asset_unit_id"]
        print("01  Available unit:", unit, stock[0]["model_name"])
        quote = service.quote_deposit(db, user, [unit])
        print("02  Deposit:", quote["rule"], "base", quote["base_deposit"], "hold", quote["held_amount"])
        order = service.create_order(db,user,[unit],start,due,booked_at="2026-11-10 12:00:00")
        oid = order["order_id"]
        print("03  Booking:", order["status"], "rent",order["rental_amount"])
        try:
            service.create_order(db,user,[unit],start,due,booked_at=start)
        except service.BusinessError as exc:
            print("04  Second booking rejected:",exc)
        print("05  Pickup:",service.checkout_order(db,oid,start)["status"])
        result = service.return_order(db,oid,"2026-11-15 10:00:00",70,100,
                                      damaged_unit_ids=[unit],notes="Damaged lens ring")
        print("06  Return:",result["status"],"late days",result["late_days"],"late fee",result["late_fee"])
        print("07  Settlement: captured",result["captured"],"released",result["released"],
              "new debt",result["outstanding_added"])
        with service.session(db) as c:
            for r in c.execute("SELECT entry_type, amount FROM ledger_entries WHERE order_id=? ORDER BY rowid",(oid,)):
                print("    ",r[0],format(r[1],".2f"))
            assert c.execute("PRAGMA foreign_key_check").fetchall() == []


if __name__ == "__main__":
    main()
