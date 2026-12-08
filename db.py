import hashlib
import hmac
import json
import os
import secrets
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime

if os.environ.get("VERCEL"):
    DB_PATH = "/tmp/wholesale.db"
else:
    DB_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "wholesale.db")

_DB_INITIALIZED = False

ALL_PERMISSIONS = [
    "confirm_payments",
    "update_order_status",
    "manage_products",
    "manage_customers",
    "reply_chat",
    "manage_settings",
]


def hash_pin(pin: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.scrypt(pin.strip().encode("utf-8"), salt=salt.encode("utf-8"), n=16384, r=8, p=1)
    return f"scrypt:{salt}:{dk.hex()}"


def verify_pin(pin: str, stored_hash: str) -> bool:
    pin_clean = pin.strip().encode("utf-8")
    if stored_hash.startswith("scrypt:"):
        try:
            _, salt, expected_hex = stored_hash.split(":", 2)
            dk = hashlib.scrypt(pin_clean, salt=salt.encode("utf-8"), n=16384, r=8, p=1)
            return hmac.compare_digest(dk.hex(), expected_hex)
        except Exception:
            return False
    # Backward-compatible verification for legacy unsalted SHA-256 hashes
    legacy = hashlib.sha256(pin_clean).hexdigest()
    return hmac.compare_digest(legacy, stored_hash)


class TursoRow(dict):
    """Row supporting both row['col'] and row[0] indexing like sqlite3.Row."""

    def __init__(self, cols, values):
        super().__init__(zip(cols, values))
        self._values = list(values)

    def __getitem__(self, key):
        if isinstance(key, int):
            return self._values[key]
        return super().__getitem__(key)


def _to_hrana_arg(val):
    if val is None:
        return {"type": "null"}
    if isinstance(val, bool):
        return {"type": "integer", "value": "1" if val else "0"}
    if isinstance(val, int):
        return {"type": "integer", "value": str(val)}
    if isinstance(val, float):
        return {"type": "float", "value": val}
    return {"type": "text", "value": str(val)}


def _from_hrana_val(cell):
    if not cell or cell.get("type") == "null":
        return None
    t = cell.get("type")
    v = cell.get("value")
    if t == "integer":
        return int(v)
    if t == "float":
        return float(v)
    if t == "blob":
        return v
    return v


class TursoCursor:
    def __init__(self, conn, rows=None, lastrowid=None, rowcount=0):
        self._conn = conn
        self._rows = rows or []
        self._idx = 0
        self.lastrowid = lastrowid
        self.rowcount = rowcount

    def execute(self, sql, params=()):
        return self._conn.execute(sql, params)

    def executemany(self, sql, seq_of_params):
        return self._conn.executemany(sql, seq_of_params)

    def executescript(self, script):
        return self._conn.executescript(script)

    def fetchone(self):
        if self._idx >= len(self._rows):
            return None
        row = self._rows[self._idx]
        self._idx += 1
        return row

    def fetchall(self):
        rest = self._rows[self._idx :]
        self._idx = len(self._rows)
        return rest


class TursoConnection:
    """Pure-stdlib HTTP client for Turso / libSQL Hrana v2 pipeline API."""

    def __init__(self, url, auth_token):
        http_url = url.strip()
        if http_url.startswith("libsql://"):
            http_url = "https://" + http_url[len("libsql://") :]
        self.endpoint = http_url.rstrip("/") + "/v2/pipeline"
        self.auth_token = auth_token.strip()

    def _pipeline(self, statements):
        reqs = []
        for sql, params in statements:
            reqs.append(
                {
                    "type": "execute",
                    "stmt": {
                        "sql": sql,
                        "args": [_to_hrana_arg(p) for p in (params or ())],
                    },
                }
            )
        reqs.append({"type": "close"})
        body = json.dumps({"requests": reqs}).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {self.auth_token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")
            raise RuntimeError(f"Turso HTTP {e.code}: {err_body}") from e

        cursors = []
        for item in data.get("results", []):
            if item.get("type") == "error":
                msg = item.get("error", {}).get("message", "Turso SQL error")
                if "UNIQUE" in msg.upper() or "CONSTRAINT" in msg.upper():
                    raise sqlite3.IntegrityError(msg)
                raise sqlite3.OperationalError(msg)
            res = item.get("response", {}).get("result")
            if res is None:
                continue
            cols = [c["name"] for c in res.get("cols", [])]
            parsed_rows = [
                TursoRow(cols, [_from_hrana_val(cell) for cell in r])
                for r in res.get("rows", [])
            ]
            lrid = res.get("last_insert_rowid")
            rc = res.get("affected_row_count", 0)
            cursors.append(TursoCursor(self, parsed_rows, int(lrid) if lrid is not None else None, int(rc or 0)))
        return cursors

    def cursor(self):
        return TursoCursor(self)

    def execute(self, sql, params=()):
        norm = sql.strip().upper()
        if norm in ("BEGIN", "BEGIN IMMEDIATE", "COMMIT", "ROLLBACK") or norm.startswith("PRAGMA FOREIGN_KEYS"):
            return TursoCursor(self)
        return self._pipeline([(sql, params)])[0]

    def executemany(self, sql, seq_of_params):
        stmts = [(sql, p) for p in seq_of_params]
        if not stmts:
            return TursoCursor(self)
        return self._pipeline(stmts)[-1]

    def executescript(self, script):
        stmts = [(s.strip(), ()) for s in script.split(";") if s.strip()]
        if stmts:
            self._pipeline(stmts)
        return TursoCursor(self)

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass


def get_connection():
    turso_url = os.environ.get("TURSO_DATABASE_URL", "").strip()
    turso_token = os.environ.get("TURSO_AUTH_TOKEN", "").strip()
    if turso_url and turso_token:
        return TursoConnection(turso_url, turso_token)

    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def seed_fanmilk_catalog(cur):
    categories = [
        ("70mls Sachet", "FanVanille & Super Yogo 70ml sachets (160 pcs / bag)", 1),
        ("90mls Sachet", "Fanmilk Strawberry, Apple & Pineapple 90ml (120 pcs / bag)", 2),
        ("120mls Sachet", "FanVanille & Super Yogo 120ml/125ml sachets (120 pcs / bag)", 3),
        ("180mls Tetra", "Paper FanVanille & Super Yogo 180ml (60 pcs / carton)", 4),
        ("FanDango PET", "FanDango Citrus Drink 300ml PET (12 pcs / pack)", 5),
        ("FanIce (SACHET)", "FanIce Strawberry Sachet 140ml (80 pcs / bag)", 6),
        ("FanIce 120ml (CUPS)", "FanIce Vanilla & Strawberry 120ml cups (48 pcs / carton)", 7),
        ("FanIce 250ml (CUPS)", "FanIce Vanilla & Strawberry 250ml cups (27 pcs / carton)", 8),
        ("FanIce 450ml (TUBS)", "FanIce 450ml tubs", 9),
        ("FanIce 900ml (TUBS)", "FanIce 0.9L tubs (12 pcs / carton)", 10),
        ("FanIce 2L (TUBS)", "FanIce 2L tubs (6 pcs / carton)", 11),
        ("FanIce 3L (TUBS)", "FanIce 3L tubs (4 pcs / carton)", 12),
        ("Go Slo 320ML (TUBS)", "Go Slo premium 320ml tubs (6 pcs / carton)", 13),
        ("Go Slo 460ML (TUBS)", "Go Slo premium 460ml tubs (6 pcs / carton)", 14),
        ("Yoghurt (PET)", "Fanyogo 300ml & 450ml PET bottles (12 pcs / pack)", 15),
    ]
    cur.executemany(
        "INSERT INTO categories (name, description, sort_order) VALUES (?, ?, ?)",
        categories,
    )
    cats = {
        row["name"]: row["id"]
        for row in cur.execute("SELECT id, name FROM categories").fetchall()
    }

    # (category_name, name, sku, units_per_bag, unit, agent_price_plus_vat, qty_pieces, image_url)
    catalog = [
        ("70mls Sachet", "Sachet Fan Vanille 70ml", "FG/500010", 160, "Sachet", 151.00, 1600, "/images/retail-vanilla.svg"),
        ("70mls Sachet", "Sachet Super Yogo 70ml", "FG/500002", 160, "Sachet", 151.00, 1600, "/images/strawberry-tub.svg"),
        ("90mls Sachet", "Fanmilk Strawberry 90ml", "FG/500107", 120, "Sachet", 48.00, 1200, "/images/strawberry-tub.svg"),
        ("90mls Sachet", "Fanmilk Apple 90ml", "FG/500105", 120, "Sachet", 48.00, 1200, "/images/pistachio-gelato.svg"),
        ("90mls Sachet", "Fanmilk Pineapple 90ml", "FG/500106", 120, "Sachet", 48.00, 1200, "/images/mango-sorbet.svg"),
        ("120mls Sachet", "Sachet Fan Vanille 120ml", "FG/500095", 120, "Sachet", 338.75, 1200, "/images/vanilla-tub.svg"),
        ("120mls Sachet", "Sachet Super Yogo 125ml", "FG/500077", 120, "Sachet", 338.75, 1200, "/images/strawberry-tub.svg"),
        ("180mls Tetra", "Paper Fan Vanille 180ml", "FG/500009", 60, "Paper", 480.86, 600, "/images/retail-vanilla.svg"),
        ("180mls Tetra", "Paper Super Yogo 180ml", "FG/500001", 60, "Paper", 480.86, 600, "/images/neapolitan.svg"),
        ("FanDango PET", "FanDango Citrus Drink 300ml PET", "FG/500110", 12, "PET", 375.00, 240, "/images/mango-sorbet.svg"),
        ("FanIce (SACHET)", "Ice-Cream-Strw (Sachet) - 140ml", "FG/500059", 80, "Sachet", 317.78, 800, "/images/strawberry-tub.svg"),
        ("FanIce 120ml (CUPS)", "Ice-Cream-Van 120ml", "FG/500024", 48, "Cup", 485.13, 480, "/images/vanilla-tub.svg"),
        ("FanIce 120ml (CUPS)", "Ice-Cream-Strw 120ml", "FG/500034", 48, "Cup", 485.13, 480, "/images/strawberry-tub.svg"),
        ("FanIce 250ml (CUPS)", "Ice Cream - Van 250ml", "FG/500023", 27, "Cup", 1014.77, 270, "/images/vanilla-tub.svg"),
        ("FanIce 250ml (CUPS)", "Ice Cream - Strawberry 250ml", "FG/500033", 27, "Cup", 1014.77, 270, "/images/strawberry-tub.svg"),
        ("FanIce 450ml (TUBS)", "Ice-Cream-Van 0.45Ltr", "FG/500025", 24, "Tub", 2290.98, 240, "/images/vanilla-tub.svg"),
        ("FanIce 450ml (TUBS)", "Ice-Cream-Double Treat 0.45Ltr", "FG/500040", 24, "Tub", 2290.98, 240, "/images/chocolate-tub.svg"),
        ("FanIce 450ml (TUBS)", "FanIce Vanilla Chocolate Chips - 450ML", "FG/500104", 6, "Tub", 4652.55, 120, "/images/cookies-cream.svg"),
        ("FanIce 900ml (TUBS)", "Ice-Cream-Van - 0.9L", "FG/500027", 12, "Tub", 3638.21, 120, "/images/vanilla-tub.svg"),
        ("FanIce 900ml (TUBS)", "Ice-Cream-Double Treat - 0.9L", "FG/500041", 12, "Tub", 3638.21, 120, "/images/chocolate-tub.svg"),
        ("FanIce 2L (TUBS)", "Ice Cream - Vanilla 2L", "FG/500029", 6, "Tub", 6319.50, 90, "/images/vanilla-tub.svg"),
        ("FanIce 2L (TUBS)", "Ice Cream - Double Treat 2L", "FG/500038", 6, "Tub", 6319.50, 90, "/images/chocolate-tub.svg"),
        ("FanIce 2L (TUBS)", "FanIce Vanilla Chocolate Double Treat 2L", "FG/500050", 6, "Tub", 6319.50, 90, "/images/cookies-cream.svg"),
        ("FanIce 3L (TUBS)", "Ice Cream - Vanilla 3L", "FG/500030", 4, "Tub", 10591.30, 60, "/images/vanilla-tub.svg"),
        ("FanIce 3L (TUBS)", "Ice Cream - Double Treat 3L", "FG/500039", 4, "Tub", 10591.30, 60, "/images/chocolate-tub.svg"),
        ("Go Slo 320ML (TUBS)", "Salted Caramel 320ml", "FG/500019", 6, "Tub", 3814.45, 72, "/images/choco-bars.svg"),
        ("Go Slo 320ML (TUBS)", "Caramelized Peanut Butter 320ml", "FG/500017", 6, "Tub", 3814.45, 72, "/images/waffle-cones.svg"),
        ("Go Slo 320ML (TUBS)", "Chocolate Almond 320ml", "FG/500031", 6, "Tub", 3814.45, 72, "/images/chocolate-tub.svg"),
        ("Go Slo 320ML (TUBS)", "Cream-Cookie Ice Cream 320ml", "FG/500015", 6, "Tub", 3814.45, 72, "/images/cookies-cream.svg"),
        ("Go Slo 320ML (TUBS)", "Go Slo Tiramisu 320ml", "FG/500044", 6, "Tub", 3814.45, 72, "/images/chocolate-tub.svg"),
        ("Go Slo 320ML (TUBS)", "Go Slo Vanilla & Coconut 320ml", "FG/500046", 6, "Tub", 3814.45, 72, "/images/vanilla-tub.svg"),
        ("Go Slo 460ML (TUBS)", "Chocolate Almond 460ml", "FG/500032", 6, "Tub", 4279.37, 72, "/images/chocolate-tub.svg"),
        ("Go Slo 460ML (TUBS)", "Go Slo Tiramisu 460ml", "FG/500045", 6, "Tub", 4279.37, 72, "/images/chocolate-tub.svg"),
        ("Go Slo 460ML (TUBS)", "Go Slo Vanilla & Coconut 460ml", "FG/500047", 6, "Tub", 4279.37, 72, "/images/vanilla-tub.svg"),
        ("Go Slo 460ML (TUBS)", "Cookies & Cream 460ml", "FG/500016", 6, "Tub", 4279.37, 72, "/images/cookies-cream.svg"),
        ("Go Slo 460ML (TUBS)", "Salted Caramel 460ml", "FG/500020", 6, "Tub", 4279.37, 72, "/images/choco-bars.svg"),
        ("Go Slo 460ML (TUBS)", "Caramelized Peanut Butter 460ml", "FG/500018", 6, "Tub", 4279.37, 72, "/images/waffle-cones.svg"),
        ("Yoghurt (PET)", "Fanyogo plain sweetened - 300ml", "FG/500102", 12, "PET", 565.00, 180, "/images/retail-vanilla.svg"),
        ("Yoghurt (PET)", "Fanyogo strawberry - 300ml", "FG/500103", 12, "PET", 565.00, 180, "/images/strawberry-tub.svg"),
        ("Yoghurt (PET)", "Fanyogo plain sweetened - 450ml", "FG/500108", 12, "PET", 805.00, 180, "/images/retail-vanilla.svg"),
        ("Yoghurt (PET)", "Fanyogo strawberry - 450ml", "FG/500109", 12, "PET", 805.00, 180, "/images/strawberry-tub.svg"),
    ]

    for cat_name, name, sku, upb, unit, price, qty, img in catalog:
        cur.execute(
            """
            INSERT INTO products
                (category_id, name, sku, unit, units_per_bag, price, quantity_available, min_order_qty, description, badge, image_url, is_active)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, 1)
            """,
            (
                cats[cat_name],
                name,
                sku,
                unit,
                upb,
                price,
                qty,
                f"Agent Price + VAT per {unit}. Bag/Carton = {upb} pcs.",
                "Agent Price",
                img,
            ),
        )


def init_db(force=False):
    global _DB_INITIALIZED
    if _DB_INITIALIZED and not force:
        return
    conn = get_connection()
    cur = conn.cursor()

    cur.executescript(
        """
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL UNIQUE,
            description TEXT DEFAULT '',
            sort_order INTEGER DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            sku TEXT NOT NULL UNIQUE,
            unit TEXT NOT NULL DEFAULT 'Sachet',
            units_per_bag INTEGER NOT NULL DEFAULT 1,
            price REAL NOT NULL,
            quantity_available INTEGER NOT NULL DEFAULT 0,
            min_order_qty INTEGER NOT NULL DEFAULT 1,
            description TEXT DEFAULT '',
            badge TEXT DEFAULT '',
            image_url TEXT DEFAULT '/images/default-icecream.svg',
            is_active INTEGER NOT NULL DEFAULT 1,
            FOREIGN KEY (category_id) REFERENCES categories(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS customers (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            business_name TEXT NOT NULL,
            email TEXT NOT NULL UNIQUE,
            phone TEXT NOT NULL,
            location TEXT NOT NULL,
            is_regular INTEGER NOT NULL DEFAULT 1,
            notes TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            last_order_at TEXT
        );

        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            order_code TEXT NOT NULL UNIQUE,
            customer_id INTEGER,
            business_name TEXT NOT NULL,
            email TEXT NOT NULL,
            phone TEXT NOT NULL,
            location TEXT NOT NULL,
            items_json TEXT NOT NULL,
            total_amount REAL NOT NULL,
            payment_reference TEXT DEFAULT '',
            payment_status TEXT NOT NULL DEFAULT 'awaiting_transfer',
            order_status TEXT NOT NULL DEFAULT 'pending',
            stock_deducted INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            confirmed_at TEXT,
            FOREIGN KEY (customer_id) REFERENCES customers(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS chat_messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            order_code TEXT DEFAULT '',
            sender TEXT NOT NULL,
            sender_name TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS admin_users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT NOT NULL UNIQUE,
            name TEXT NOT NULL,
            pin_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'staff',
            permissions_json TEXT NOT NULL DEFAULT '[]',
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            created_by TEXT DEFAULT ''
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_email TEXT NOT NULL,
            admin_name TEXT NOT NULL,
            admin_role TEXT NOT NULL,
            action TEXT NOT NULL,
            target TEXT DEFAULT '',
            details TEXT DEFAULT '',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS admin_login_codes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            admin_id INTEGER NOT NULL,
            email TEXT NOT NULL,
            code TEXT NOT NULL,
            expires_at INTEGER NOT NULL,
            used INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS login_attempts (
            key TEXT PRIMARY KEY,
            failures INTEGER NOT NULL DEFAULT 0,
            locked_until INTEGER NOT NULL DEFAULT 0,
            updated_at INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_orders_code ON orders(order_code);
        CREATE INDEX IF NOT EXISTS idx_orders_email ON orders(email);
        CREATE INDEX IF NOT EXISTS idx_chat_session ON chat_messages(session_id);
        CREATE INDEX IF NOT EXISTS idx_products_cat ON products(category_id, is_active);
        """
    )

    # Safe schema migrations
    prod_cols = {r["name"] for r in cur.execute("PRAGMA table_info(products)").fetchall()}
    if "image_url" not in prod_cols:
        cur.execute("ALTER TABLE products ADD COLUMN image_url TEXT DEFAULT '/images/default-icecream.svg'")
    if "units_per_bag" not in prod_cols:
        cur.execute("ALTER TABLE products ADD COLUMN units_per_bag INTEGER NOT NULL DEFAULT 1")

    order_cols = {r["name"] for r in cur.execute("PRAGMA table_info(orders)").fetchall()}
    if "stock_deducted" not in order_cols:
        cur.execute("ALTER TABLE orders ADD COLUMN stock_deducted INTEGER NOT NULL DEFAULT 0")
    if "tracking_token" not in order_cols:
        cur.execute("ALTER TABLE orders ADD COLUMN tracking_token TEXT DEFAULT ''")
    if "idempotency_key" not in order_cols:
        cur.execute("ALTER TABLE orders ADD COLUMN idempotency_key TEXT DEFAULT ''")

    # Ensure minimum order qty is 1 across all products
    cur.execute("UPDATE products SET min_order_qty = 1")

    admin_count = cur.execute("SELECT COUNT(*) FROM admin_users").fetchone()[0]
    if admin_count == 0:
        cur.execute(
            """
            INSERT INTO admin_users (email, name, pin_hash, role, permissions_json, is_active, created_at, created_by)
            VALUES (?, ?, ?, 'owner', ?, 1, ?, 'system')
            """,
            (
                "owner@abundantpleasure.com",
                "Owner (Mum)",
                hash_pin("owner123"),
                json.dumps(ALL_PERMISSIONS),
                datetime.now().isoformat(timespec="seconds"),
            ),
        )

    default_settings = {
        "business_name": "ABUNDANT PLEASURE",
        "tagline": "Official FanMilk Registered Agent Wholesale Portal",
        "bank_name": "Zenith Bank Plc",
        "account_name": "Abundant Pleasure Distribution",
        "account_number": "1012345678",
        "currency_symbol": "₦",
        "admin_pin": "admin123",
        "contact_phone": "+234 800 555 0199",
        "contact_email": "orders@abundantpleasure.com",
        "delivery_note": "Agent wholesale orders: buy by individual pieces or full bags/cartons at official Agent Price + VAT.",
    }
    for k, v in default_settings.items():
        cur.execute(
            "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)", (k, v)
        )

    cur.execute(
        "UPDATE settings SET value = 'Official FanMilk Registered Agent Wholesale Portal' WHERE key = 'tagline'"
    )
    cur.execute(
        "UPDATE settings SET value = 'Agent wholesale orders: buy by individual pieces or full bags/cartons at official Agent Price + VAT.' WHERE key = 'delivery_note'"
    )

    # Seed or upgrade to official FanMilk Agent Price List
    has_old = cur.execute("SELECT COUNT(*) FROM products WHERE sku LIKE 'FL-%'").fetchone()[0]
    prod_count = cur.execute("SELECT COUNT(*) FROM products").fetchone()[0]
    if prod_count == 0 or has_old > 0:
        cur.execute("DELETE FROM products")
        cur.execute("DELETE FROM categories")
        seed_fanmilk_catalog(cur)

    conn.commit()
    conn.close()
    _DB_INITIALIZED = True


if __name__ == "__main__":
    init_db()
    print("Database initialized at:", DB_PATH)
