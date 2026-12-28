import importlib
import unittest

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


class AuctionRoundMigrationTest(unittest.TestCase):
    def test_existing_rounds_group_by_group_and_lot_number(self):
        migration = importlib.import_module(
            "MiProyecto.migrations.versions.71e34a98bc20_link_auction_rounds"
        )
        engine = create_engine("sqlite://")
        self.addCleanup(engine.dispose)
        with engine.begin() as connection:
            connection.execute(text(
                "CREATE TABLE auction (id INTEGER PRIMARY KEY, "
                "group_id INTEGER NOT NULL, lot_number VARCHAR(40))"
            ))
            connection.execute(text(
                "INSERT INTO auction (id, group_id, lot_number) VALUES "
                "(1, 1, '10'), (2, 1, '10'), (3, 2, '10'), "
                "(4, 1, NULL), (5, 1, NULL)"
            ))
            with Operations.context(MigrationContext.configure(connection)):
                migration.upgrade()
            rows = connection.execute(text(
                "SELECT id, lot_identity_id FROM auction ORDER BY id"
            )).all()
        self.assertEqual(rows, [(1, 1), (2, 1), (3, 3), (4, None), (5, None)])


if __name__ == "__main__":
    unittest.main()
