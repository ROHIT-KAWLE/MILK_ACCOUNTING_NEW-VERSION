import os
import sys
from datetime import date, datetime
import numpy as np
import pandas as pd
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app


def test_parse_bill_date_never_flips_iso_month_and_day():
    """ISO YYYY-MM-DD dates with day <= 12 must NEVER flip month and day."""
    assert app._parse_bill_date("2026-12-01") == date(2026, 12, 1)
    assert app._parse_bill_date("2026-12-02") == date(2026, 12, 2)
    assert app._parse_bill_date("2026-11-05") == date(2026, 11, 5)
    assert app._parse_bill_date("2026-08-01") == date(2026, 8, 1)
    assert app._parse_bill_date("02/12/2026") == date(2026, 12, 2)
    assert app._parse_bill_date(date(2026, 12, 2)) == date(2026, 12, 2)
    assert app._parse_bill_date(datetime(2026, 12, 2, 14, 30)) == date(2026, 12, 2)


def test_safe_num_handles_nan_none_and_empty_cleanly():
    """Cleared st.data_editor cells become None/NaN; _safe_num must return 0.0, not NaN."""
    assert app._safe_num(None) == 0.0
    assert app._safe_num(np.nan) == 0.0
    assert app._safe_num("") == 0.0
    assert app._safe_num("  ") == 0.0
    assert app._safe_num("abc", default=5.0) == 5.0
    assert app._safe_num("42.5") == 42.5
    assert app._safe_num(0) == 0.0


def test_save_daily_entries_payments_diff_handles_cleared_cells_and_exact_dates(monkeypatch):
    """Verify diff saver inserts, updates, and deletes (when cell cleared to None/NaN) on exact date."""
    deleted_calls = []
    inserted_calls = []
    upserted_entries = []
    upserted_payments = []

    class FakeQuery:
        def __init__(self, table_name):
            self.table_name = table_name

        def upsert(self, records, on_conflict=None):
            if self.table_name == "entries":
                upserted_entries.extend(records)
            elif self.table_name == "payments":
                upserted_payments.extend(records)
            return self

        def execute(self):
            return type("Resp", (), {"data": []})()

    class FakeSB:
        def table(self, table_name):
            return FakeQuery(table_name)

    monkeypatch.setattr(app, "USE_SERVER_FILTERS", True)
    monkeypatch.setattr(
        app,
        "sb_fetch_where",
        lambda table, cols="*", filters=None: (
            [
                {
                    "entry_id": 101,
                    "retailer_id": 30,
                    "category_id": 1,
                    "date": "2026-12-02",
                    "qty": 10.0,
                    "rate": 72.0,
                    "amount": 720.0,
                },
                {
                    "entry_id": 102,
                    "retailer_id": 30,
                    "category_id": 2,
                    "date": "2026-12-02",
                    "qty": 5.0,
                    "rate": 52.0,
                    "amount": 260.0,
                },
            ]
            if table == "entries"
            else [
                {
                    "payment_id": 201,
                    "retailer_id": 30,
                    "date": "2026-12-02",
                    "payment_mode": "CASH",
                    "amount": 500.0,
                    "note": "",
                }
            ]
        ),
    )
    monkeypatch.setattr(app, "price_lookup_for_day", lambda d, dv: {(30, 1): 72.0, (30, 2): 52.0, (30, 3): 64.0})
    monkeypatch.setattr(app, "sb_delete_by_pk", lambda tbl, pk, ids: deleted_calls.append((tbl, list(ids))))
    monkeypatch.setattr(app, "sb_insert_df", lambda df, path: inserted_calls.append((path, list(df))))
    monkeypatch.setattr(app.os.path, "exists", lambda p: False)

    edited_df = pd.DataFrame([
        {
            "Date": "2026-12-02",
            "ID": 30,
            "Retailer": "Test Retailer",
            "CID:1 — Buffalo": 12.0,       # updated 10 -> 12
            "CID:2 — Cow": np.nan,          # cleared cell -> must delete entry_id 102!
            "CID:3 — Standard": 4.0,        # new -> must insert on 2026-12-02
            "CASH ₹": np.nan,               # cleared payment -> must delete payment_id 201!
            "UPI ₹": 1000.0,                # new payment -> must insert on 2026-12-02
            "CHEQUE ₹": 0.0,
        }
    ])
    cat_cols = [
        {"col": "CID:1 — Buffalo", "category_id": 1, "name": "Buffalo"},
        {"col": "CID:2 — Cow", "category_id": 2, "name": "Cow"},
        {"col": "CID:3 — Standard", "category_id": 3, "name": "Standard"},
    ]

    res = app.save_daily_entries_payments_diff(
        d=date(2026, 12, 2),
        affected_rids=[30],
        edited_df=edited_df,
        cat_cols=cat_cols,
        sb=FakeSB(),
        invalidate_cache=False,
    )

    assert res["entries_updated"] == 1
    assert res["entries_inserted"] == 1
    assert res["entries_deleted"] == 1
    assert res["payments_deleted"] == 1
    assert res["payments_inserted"] == 1

    assert upserted_entries[0]["date"] == "2026-12-02"
    assert upserted_entries[0]["qty"] == 12.0
    assert upserted_entries[0]["amount"] == 864.0
    assert ("entries", [102]) in deleted_calls
    assert ("payments", [201]) in deleted_calls
    assert inserted_calls[0][1][0]["date"] == "2026-12-02"
    assert inserted_calls[1][1][0]["date"] == "2026-12-02"


def test_save_retailer_rate_changes_batch_exact_dates_and_recalc(monkeypatch):
    """Verify rate matrix batch saver saves exact dates and recalculates entries."""
    upserted_prices = []
    upserted_entries = []

    class FakeQuery:
        def __init__(self, table_name):
            self.table_name = table_name

        def select(self, *args, **kwargs):
            return self

        def order(self, *args, **kwargs):
            return self

        def limit(self, *args, **kwargs):
            return self

        def upsert(self, records, on_conflict=None):
            if self.table_name == "prices":
                upserted_prices.extend(records)
            elif self.table_name == "entries":
                upserted_entries.extend(records)
            return self

        def execute(self):
            if self.table_name == "prices" and not upserted_prices:
                return type("Resp", (), {"data": [{"price_id": 1200}]})()
            return type("Resp", (), {"data": []})()

    class FakeSB:
        def table(self, table_name):
            return FakeQuery(table_name)

    monkeypatch.setattr(app, "get_sb", lambda: FakeSB())
    monkeypatch.setattr(app, "invalidate_data_cache", lambda: None)
    monkeypatch.setattr(app.os.path, "exists", lambda p: False)

    def fake_fetch_where(table, cols="*", filters=None):
        if table == "prices":
            return []
        if table == "entries":
            return [
                {
                    "entry_id": 5001,
                    "retailer_id": 30,
                    "category_id": 1,
                    "date": "2026-12-02",
                    "qty": 10.0,
                    "rate": 72.0,
                    "amount": 720.0,
                }
            ]
        return []

    monkeypatch.setattr(app, "sb_fetch_where", fake_fetch_where)

    res = app.save_retailer_rate_changes_batch(
        retailer_id=30,
        changed_by_date={
            date(2026, 12, 2): [
                {
                    "category_id": 1,
                    "category_name": "Buffalo",
                    "new_price": 75.0,
                    "old_price": 72.0,
                }
            ]
        },
        apply_to_future=False,
    )

    assert res["success"] is True
    assert res["entries_updated"] == 1
    assert upserted_prices[0]["effective_date"] == "2026-12-02"
    assert upserted_prices[0]["price"] == 75.0
    assert upserted_prices[1]["effective_date"] == "2026-12-03"
    assert upserted_prices[1]["price"] == 72.0
    assert upserted_entries[0]["date"] == "2026-12-02"
    assert upserted_entries[0]["rate"] == 75.0
    assert upserted_entries[0]["amount"] == 750.0
