# -*- coding: utf-8 -*-
"""`prices.db` 가 GitHub 파일 상한을 다시 넘지 않는가 (BE30).

2026-11-10 ~ 12-28 에 파일이 100MiB 를 넘어 push 가 매일 거부됐다.
"""
import os
import sqlite3
import tempfile
import unittest
from unittest import mock

import db


def add(conn, day, link="L", price=1000):
    conn.execute(
        "INSERT INTO offers (fetched_date, origin, destination, depart_date, price, link) "
        "VALUES (?,'ICN','FUK','2027-01-01',?,?)", (day, price, link))


class PruneTest(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.executescript(db.SCHEMA)

    def rows(self):
        return self.conn.execute("SELECT fetched_date, link FROM offers ORDER BY 1").fetchall()

    def test_keeps_90_days_and_only_the_latest_links(self):
        for day in ("2026-09-28", "2026-09-29", "2026-12-27", "2026-12-28"):
            add(self.conn, day)
        db.prune(self.conn)
        self.assertEqual(self.rows(), [("2026-09-29", ""), ("2026-12-27", ""), ("2026-12-28", "L")])

    def test_window_follows_the_data_not_the_clock(self):
        """수집이 몇 년 멈췄어도 마지막 이력은 남는다."""
        add(self.conn, "2020-01-01")
        db.prune(self.conn)
        self.assertEqual(self.rows(), [("2020-01-01", "L")])

    def test_empty_db(self):
        db.prune(self.conn)
        self.assertEqual(self.rows(), [])

    def test_file_shrinks_when_too_big(self):
        """행을 비우는 것만으로는 파일이 안 준다 — 상한을 넘으면 실제로 줄어야 한다."""
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "p.db")
            conn = sqlite3.connect(path)
            try:
                conn.executescript(db.SCHEMA)
                for i in range(2000):
                    add(conn, "2026-12-27", "x" * 400, price=i)
                add(conn, "2026-12-28")
                conn.commit()
                before = os.path.getsize(path)
                with mock.patch.object(db, "VACUUM_ABOVE", before // 2):
                    db.prune(conn)
                self.assertLess(os.path.getsize(path), before // 2)
            finally:
                conn.close()


if __name__ == "__main__":
    unittest.main()
