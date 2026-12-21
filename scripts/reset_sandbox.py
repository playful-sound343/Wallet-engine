"""Empty the public sandbox database. Destroys all data, so it refuses to run unless asked twice.

    SANDBOX_DATABASE_URL=postgresql://... python scripts/reset_sandbox.py --yes
"""
import os
import sys

import psycopg2

# TRUNCATE skips the row-level trigger that makes ledger_entries append-only for normal writes.
STATEMENT = "TRUNCATE outbox, ledger_entries, wallet_transfers, wallets, users"


def main() -> int:
    url = os.getenv("SANDBOX_DATABASE_URL")
    if not url or "--yes" not in sys.argv:
        print(__doc__)
        return 1
    connection = psycopg2.connect(url)
    with connection, connection.cursor() as cursor:
        cursor.execute(STATEMENT)
    connection.close()
    print("sandbox reset")
    return 0


if __name__ == "__main__":
    sys.exit(main())
