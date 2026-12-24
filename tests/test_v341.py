"""v3.4.1: spreadsheet import, Undo for removals, Year in review, Ctrl+K
search, renaming / merging / recolouring categories, and the Books and LEGO
types."""
import html
import re
import sqlite3
from datetime import date
from urllib.parse import urlencode

import pytest

from app import csv_import, db, pages
from tests.conftest import add_item, set_setting

HEAD = "Name,Price,Release date,Shop,Category,Paid\n"


def rows(path, sql, *args):
    conn = sqlite3.connect(path)
    out = conn.execute(sql, args).fetchall()
    conn.close()
    return out


def names(path):
    return [r[0] for r in rows(path, "SELECT name FROM items ORDER BY id")]


def upload(client, content):
    raw = content if isinstance(content, bytes) else content.encode()
    return client.post("/import/csv", files={"csv_file": ("items.csv", raw, "text/csv")}, data={"category_id": ""})


def confirm(client, page):
    """Send the review screen back exactly as a browser would."""
    start = page.index('action="/import/confirm"')
    form = page[start:page.index("</form>", start)]
    fields = []
    for tag in re.findall(r"<input\b[^>]*>", form):
        name = re.search(r'name="([^"]*)"', tag)
        value = re.search(r'value="([^"]*)"', tag)
        if name:
            fields.append((name.group(1), html.unescape(value.group(1)) if value else "on"))
    return client.post("/import/confirm", content=urlencode(fields),
                       headers={"content-type": "application/x-www-form-urlencoded"})


# ---- Spreadsheet import ----

def test_csv_import_saves_what_was_reviewed(client, fresh_db):
    page = upload(client, HEAD + "Saga #67,£3.99,2026-11-04,Forbidden Planet,Comics,No\n"
                                 "Elite Trainer Box,44.99,08/11/2026,eBay,Pokémon cards,Yes\n")
    assert names(fresh_db) == []          # nothing saved before the review
    assert confirm(client, page.text).status_code == 200
    assert rows(fresh_db, "SELECT name, price, release_date, source, charge_status FROM items ORDER BY id") == [
        ("Saga #67", 3.99, "2026-11-04", "Forbidden Planet", "not_charged"),
        ("Elite Trainer Box", 44.99, "2026-11-08", "eBay", "charged"),
    ]


def test_csv_import_works_past_a_thousand_form_fields(client, fresh_db):
    page = upload(client, HEAD + "".join(f"Item {i},1.50,2026-11-04,eBay,Comics,No\n" for i in range(400)))
    assert confirm(client, page.text).status_code == 200
    assert len(names(fresh_db)) == 400


def test_importing_the_same_file_twice_adds_nothing_but_two_copies_are_kept(client, fresh_db):
    text = HEAD + "Saga #67,3.99,2026-11-04,eBay,Comics,No\n" * 2
    confirm(client, upload(client, text).text)
    assert len(names(fresh_db)) == 2
    confirm(client, upload(client, text).text)
    assert len(names(fresh_db)) == 2


def test_own_export_reads_back_in(client, fresh_db):
    add_item(fresh_db, "Saga #67", 3.99, date(2026, 11, 4))
    add_item(fresh_db, "Paid thing", 10.0, date(2026, 5, 6), charge_status="charged", status="released")
    exported = client.get("/settings/export-all.csv").content
    query = "SELECT name, price, release_date, source, charge_status, order_number FROM items ORDER BY name"
    before = rows(fresh_db, query)
    client.post("/settings/factory-reset", data={"confirm": "RESET"})
    assert names(fresh_db) == []
    confirm(client, upload(client, exported).text)
    assert rows(fresh_db, query) == before


@pytest.mark.parametrize("raw", [
    b"", b"hello", b"\x00\x01\x02", b"Name,Price\n", b"Shop,Date\neBay,2026-01-01\n",
    b"Name,Price\n" + b"x" * 200_000 + b",3\n", b"Name,Price\nA,nan\nB,-1\nC,inf\n", b"\xff\xfeN\x00a\x00m\x00e\x00",
])
def test_unreadable_files_say_so_instead_of_crashing(client, fresh_db, raw):
    r = upload(client, raw)
    assert r.status_code == 200
    assert "/items/new" in str(r.url)
    assert 'class="kc-flash"' in r.text
    assert names(fresh_db) == []


def test_csv_names_are_escaped_on_the_review_screen(client):
    page = upload(client, HEAD + '"<script>alert(1)</script>",3,2026-11-01,"""><img src=x onerror=alert(1)>",Comics,No\n')
    assert "<script>alert(1)" not in page.text
    assert "<img src=x" not in page.text


def test_prices_and_dates_in_common_styles():
    assert csv_import.parse_price("£1,234.56") == 1234.56
    assert csv_import.parse_price("1.234,56") == 1234.56
    assert csv_import.parse_price("3,99") == 3.99
    assert csv_import.parse_price("free") is None
    assert csv_import.parse_date("04/11/2026") == date(2026, 11, 4)
    assert csv_import.parse_date("04/11/2026", us_first=True) == date(2026, 4, 11)
    assert csv_import.parse_date("4th Nov 2026") == date(2026, 11, 4)


# ---- Undo ----

def test_undo_puts_a_removed_item_back_exactly(client, fresh_db):
    add_item(fresh_db, "A", 3.0, 5)
    add_item(fresh_db, "B", 4.0, 5)
    item = rows(fresh_db, "SELECT * FROM items WHERE name = 'A'")[0]
    page = client.post(f"/items/{item[0]}/mark", data={"action": "remove", "next": "/orders"})
    assert names(fresh_db) == ["B"]
    assert "/items/undo-remove" in page.text
    client.post("/items/undo-remove", data={"next": "/orders"})
    assert rows(fresh_db, "SELECT * FROM items WHERE name = 'A'") == [item]
    client.post("/items/undo-remove", data={"next": "/orders"})     # twice does nothing more
    assert names(fresh_db) == ["A", "B"]


def test_undo_bulk_remove(client, fresh_db):
    for n in "ABC":
        add_item(fresh_db, n, 3.0, 5)
    ids = [r[0] for r in rows(fresh_db, "SELECT id FROM items")]
    client.post("/items/bulk-action", data={"item_ids": ids, "bulk_action": "remove", "next": "/orders"})
    assert names(fresh_db) == []
    client.post("/items/undo-remove", data={})
    assert names(fresh_db) == ["A", "B", "C"]


def test_factory_reset_cannot_be_undone(client, fresh_db):
    add_item(fresh_db, "A", 3.0, 5)
    client.post(f"/items/{rows(fresh_db, 'SELECT id FROM items')[0][0]}/mark", data={"action": "remove"})
    client.post("/settings/factory-reset", data={"confirm": "RESET"})
    client.post("/items/undo-remove", data={})
    assert names(fresh_db) == []


# ---- Year in review ----

class _June(date):
    @classmethod
    def today(cls):
        return cls(2026, 6, 15)


def test_year_in_review_compares_the_same_stretch_of_both_years(client, fresh_db, monkeypatch):
    monkeypatch.setattr(pages, "date", _June)
    for y in (2025, 2026):
        for m in range(1, 13):
            add_item(fresh_db, f"Item {y}-{m}", 10.0, date(y, m, 10))
    review = pages._year_review(2026)
    assert review["count"] == 12                    # the page still shows the whole year
    assert review["to_date_total"] == review["prev_total"]
    assert review["change_pct"] == 0


def test_year_in_review_for_a_finished_year_uses_all_of_both(client, fresh_db, monkeypatch):
    monkeypatch.setattr(pages, "date", _June)
    add_item(fresh_db, "A", 10.0, date(2024, 11, 10))
    add_item(fresh_db, "B", 30.0, date(2025, 11, 10))
    review = pages._year_review(2025)
    assert review["prev_total"] and review["to_date_total"] == review["total"]


@pytest.mark.parametrize("year", ["0", "1", "2020", "99999", "-5"])
def test_year_in_review_opens_for_any_year(client, fresh_db, year):
    add_item(fresh_db, "A", 10.0, 0)
    assert client.get(f"/insights/year?year={year}").status_code == 200


# ---- Ctrl+K ----

def test_quick_search_finds_by_name_and_order_number(client, fresh_db):
    add_item(fresh_db, "Saga #67", 3.99, 5, order_number="998877")
    assert [r["name"] for r in client.get("/quick-search?q=saga").json()] == ["Saga #67"]
    assert [r["name"] for r in client.get("/quick-search?q=9988").json()] == ["Saga #67"]
    assert client.get("/quick-search?q=s").json() == []


# ---- Categories ----

def test_renaming_to_an_existing_category_merges_them(client, fresh_db):
    ids = dict(rows(fresh_db, "SELECT name, id FROM categories"))
    add_item(fresh_db, "A", 3.0, 5, category=ids["Vinyl"])
    client.post(f"/settings/categories/{ids['Vinyl']}/rename", data={"name": "coins"})
    assert rows(fresh_db, "SELECT category_id FROM items") == [(ids["Coins"],)]
    assert rows(fresh_db, "SELECT 1 FROM categories WHERE name = 'Vinyl'") == []


def test_only_plain_colours_are_accepted(client, fresh_db):
    cid = rows(fresh_db, "SELECT id FROM categories LIMIT 1")[0][0]
    client.post(f"/settings/categories/{cid}/color", data={"color": "#AABBCC"})
    client.post(f"/settings/categories/{cid}/color", data={"color": "red;}</style>"})
    assert rows(fresh_db, "SELECT color FROM categories WHERE id = ?", cid) == [("#aabbcc",)]


def test_upgrading_moves_books_and_lego_to_their_own_types(fresh_db):
    conn = sqlite3.connect(fresh_db)
    conn.execute("DELETE FROM settings WHERE key = 'kinds_v341'")
    conn.execute("UPDATE categories SET kind = 'manga', has_series = 1 WHERE name = 'Books'")
    conn.execute("UPDATE categories SET kind = 'figures' WHERE name = 'LEGO'")
    conn.commit()
    conn.close()
    db.init_db()
    kinds = {n: (k, s) for n, k, s in rows(fresh_db, "SELECT name, kind, has_series FROM categories")}
    assert kinds["Books"] == ("books", 0)
    assert kinds["LEGO"][0] == "lego"
    assert kinds["Manga"][0] == "manga"


def test_a_bad_category_colour_in_an_old_database_is_replaced(fresh_db):
    conn = sqlite3.connect(fresh_db)
    conn.execute("UPDATE categories SET color = 'x\"><script>' WHERE name = 'Vinyl'")
    conn.commit()
    conn.close()
    db.init_db()
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", rows(fresh_db, "SELECT color FROM categories WHERE name = 'Vinyl'")[0][0])


# ---- Notifications ----

def test_notifications_only_go_to_web_addresses():
    from app import notifications
    with pytest.raises(ValueError, match="http"):
        notifications.send_ntfy("file:///etc", "passwd", "t", "m")


def test_what_if_line_has_the_figures_it_needs(client, fresh_db):
    set_setting(fresh_db, "monthly_budget", "100")
    assert client.get("/items/new").status_code == 200
    assert "what-if" in client.get("/items/new").text


def test_row_menu_stays_open_long_enough_to_send_its_form(client, fresh_db):
    """Closing the menu on a click inside it took Remove and Cancel off the
    page before the browser could send them."""
    page = client.get("/orders").text
    assert "if (e.target.closest('.row-actions-drawer')) return;" in page


def test_undo_message_floats_so_it_is_always_in_view(client, fresh_db):
    add_item(fresh_db, "A", 3.0, 5)
    item = rows(fresh_db, "SELECT id FROM items")[0][0]
    page = client.post(f"/items/{item}/mark", data={"action": "remove", "next": "/orders"}).text
    assert 'class="kc-flash has-undo"' in page
