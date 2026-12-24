"""Reading a spreadsheet (CSV) of items into the same review screen a pasted
order uses. Nothing is saved here: this only turns the file into preview
rows, and the person confirms them on the review screen as usual.

Column names are matched loosely ("Title", "Item" or "Name"; "Cost" or
"Price"...), so a spreadsheet someone already keeps usually works as it is,
and Ka-Ching!'s own CSV export reads straight back in."""
import csv
import io
import re
from datetime import date, datetime

MAX_BYTES = 2_000_000
MAX_ROWS = 5000

# Each field and the header names that mean it (lower case, spaces and
# punctuation ignored).
COLUMNS = {
    "name": ("name", "title", "item", "itemname", "product", "description"),
    "price": ("price", "cost", "amount", "paid", "priceeach", "unitprice", "total"),
    "release_date": ("releasedate", "release", "releases", "date", "duedate", "out", "street", "streetdate"),
    "placed_date": ("ordered", "orderdate", "placed", "placeddate", "purchased", "purchasedate", "bought", "datebought"),
    "source": ("shop", "store", "retailer", "source", "seller", "vendor", "from", "boughtfrom"),
    "category": ("category", "type", "kind"),
    "series": ("series", "set", "seriesset", "line", "artist", "franchise", "theme", "author"),
    "order_number": ("ordernumber", "order", "orderno", "orderid", "invoice", "invoicenumber"),
    "paid": ("paid", "charged", "ispaid", "paidyn"),
    "status": ("status", "state"),
    "tracking_number": ("tracking", "trackingnumber"),
    "note": ("note", "notes", "comment", "comments"),
}
# "Paid" is ambiguous (a price column, or a yes/no). It's taken as yes/no
# only when another column already gives the price.

TRUE_WORDS = {"yes", "y", "true", "1", "paid", "charged", "x", "✓", "done"}
DATE_FORMATS_UK = ("%d/%m/%Y", "%d/%m/%y", "%d-%m-%Y", "%d.%m.%Y")
DATE_FORMATS_US = ("%m/%d/%Y", "%m/%d/%y", "%m-%d-%Y")
DATE_FORMATS_TEXT = ("%d %b %Y", "%d %B %Y", "%b %d %Y", "%B %d %Y", "%b %d, %Y", "%B %d, %Y", "%d %b %y")


def _key(header):
    return re.sub(r"[^a-z0-9]", "", (header or "").lower())


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _map_columns(headers):
    """{field: column index} from the header row."""
    keys = [_key(h) for h in headers]
    found = {}
    for field, names in COLUMNS.items():
        if field == "paid":
            continue
        # names are in order of preference ("price" beats "paid")
        for name in names:
            i = next((i for i, k in enumerate(keys) if k == name and i not in found.values()), None)
            if i is not None:
                found[field] = i
                break
    # "Paid" as yes/no only if the price is already covered elsewhere
    for i, k in enumerate(keys):
        if k in COLUMNS["paid"] and i not in found.values():
            found["paid"] = i
            break
    return found


def parse_price(raw):
    text = str(raw or "").strip().replace("£", "").replace("$", "").replace("€", "").replace(" ", "")
    if not text:
        return None
    # 1.234,56 (European) -> 1234.56; 1,234.56 -> 1234.56
    if re.fullmatch(r"\d{1,3}(\.\d{3})+,\d{1,2}", text):
        text = text.replace(".", "").replace(",", ".")
    elif re.fullmatch(r"\d+,\d{1,2}", text):
        text = text.replace(",", ".")
    else:
        text = text.replace(",", "")
    try:
        value = round(float(text), 2)
    except ValueError:
        return None
    return value if 0 <= value <= 100000 else None


def parse_date(raw, us_first=False):
    text = " ".join(str(raw or "").replace(",", ", ").split()).strip()
    if not text:
        return None
    text = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", text)
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    formats = (DATE_FORMATS_US + DATE_FORMATS_UK) if us_first else (DATE_FORMATS_UK + DATE_FORMATS_US)
    for fmt in formats + DATE_FORMATS_TEXT:
        try:
            d = datetime.strptime(text.replace(", ,", ","), fmt).date()
            if 1990 <= d.year <= 2100:
                return d
        except ValueError:
            continue
    return None


def parse_csv(raw: bytes, currency="gbp"):
    """The file -> a preview dict for importpreview.html, or {"error": ...}."""
    if not raw:
        return {"error": "That file is empty."}
    if len(raw) > MAX_BYTES:
        return {"error": "That file is too big (over 2 MB). Split it into smaller files."}
    text = _decode(raw)
    sample = text[:4096]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    try:
        rows = list(csv.reader(io.StringIO(text), dialect))
    except csv.Error:
        return {"error": "Couldn't read that file. Check it's saved as a CSV file and try again."}
    rows = [r for r in rows if any(c.strip() for c in r)]
    if len(rows) < 2:
        return {"error": "That file has no rows under its heading row."}
    cols = _map_columns(rows[0])
    if "name" not in cols or "price" not in cols:
        return {"error": "Couldn't find a name and a price column. The first row needs headings, e.g. Name, Price, Release date, Shop."}

    today = date.today()
    us_first = currency == "usd"
    out, skipped = [], 0
    for r in rows[1:MAX_ROWS + 1]:
        def cell(field, r=r):
            i = cols.get(field)
            return r[i].strip() if i is not None and i < len(r) else ""
        name = " ".join(cell("name").split())
        price = parse_price(cell("price"))
        if not name or price is None:
            skipped += 1
            continue
        release = parse_date(cell("release_date"), us_first)
        placed = parse_date(cell("placed_date"), us_first)
        status_text = cell("status").lower()
        paid_text = cell("paid").lower()
        if "cancel" in status_text:
            status = "cancelled"
        elif release and release > today:
            status = "preorder"
        elif release or placed:
            status = "released"
        else:
            status = "preorder"
        paid = paid_text in TRUE_WORDS if "paid" in cols else status_text in ("paid", "charged", "dispatched", "delivered", "released")
        out.append({
            "name": name[:300],
            "price": price,
            "release_date": release.isoformat() if release else "",
            "placed_date": placed.isoformat() if placed else "",
            "order_number": cell("order_number")[:60],
            "status": status,
            "charge_status": "charged" if paid else "not_charged",
            "note": cell("note")[:500],
            "source": cell("source")[:120],
            "tracking_number": cell("tracking_number")[:60],
            "category": cell("category")[:60],
            "series": cell("series")[:120],
        })
    if not out:
        return {"error": "None of the rows had both a name and a price."}
    return {
        "parser": "csv",
        "source_guess": "",
        "rows": out,
        "order_totals": {},
        "skipped_no_order": 0,
        "declared_total": None,
        "shipping": None,
        "order_shipping_map": {},
        "order_number": None,
        "multi_order": False,
        "csv_skipped": skipped,
        "csv_truncated": len(rows) - 1 > MAX_ROWS,
        "csv_columns": sorted(cols),
    }


TEMPLATE = (
    "Name,Price,Release date,Shop,Category,Series / Set,Order number,Paid\r\n"
    "Saga #67,3.99,2026-11-04,Forbidden Planet,Comics,,12345678,No\r\n"
    "Surging Sparks Elite Trainer Box,44.99,08/11/2026,eBay,Pokémon cards,Surging Sparks,,Yes\r\n"
)
