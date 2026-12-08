import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import smtplib
import sqlite3
import time
from datetime import datetime
from email.message import EmailMessage
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from db import ALL_PERMISSIONS, get_connection, hash_pin, init_db, verify_pin

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(BASE_DIR, "public")
UPLOAD_DIR = "/tmp/uploads" if os.environ.get("VERCEL") else os.path.join(STATIC_DIR, "images", "uploads")
ADMIN_ROUTE = os.environ.get("ADMIN_ROUTE", "/ap-admin-portal-9482")

_raw_secret = (
    os.environ.get("ADMIN_SECRET", "").strip()
    or os.environ.get("TURSO_AUTH_TOKEN", "").strip()
)
if _raw_secret:
    ADMIN_SECRET = hashlib.sha256(f"ap-hmac:{_raw_secret}".encode("utf-8")).digest()
else:
    ADMIN_SECRET = secrets.token_bytes(32)


def is_safe_image_url(url: str) -> bool:
    u = url.strip()
    if not u:
        return True
    if u.startswith("/images/") and ".." not in u:
        return True
    return u.startswith("https://")


def parse_positive_int(val, min_v=1, max_v=100000):
    if isinstance(val, bool):
        raise ValueError("Boolean not allowed")
    n = int(val)
    if n < min_v or n > max_v:
        raise ValueError(f"Must be between {min_v} and {max_v}")
    return n


def parse_non_neg_float(val, max_v=100000000.0):
    if isinstance(val, bool):
        raise ValueError("Boolean not allowed")
    f = float(val)
    if not math.isfinite(f) or f < 0 or f > max_v:
        raise ValueError("Invalid numeric value")
    return f


def create_admin_token(admin_id: int, ttl_seconds: int = 2592000) -> str:
    exp = int(time.time()) + ttl_seconds
    payload = f"{admin_id}:{exp}"
    sig = hmac.new(ADMIN_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{sig}"


def verify_admin_token(token: str):
    try:
        parts = token.split(":")
        if len(parts) != 3:
            return None
        admin_id_s, exp_s, sig = parts
        if int(exp_s) < int(time.time()):
            return None
        payload = f"{admin_id_s}:{exp_s}"
        expected = hmac.new(ADMIN_SECRET, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        return int(admin_id_s)
    except Exception:
        return None


def smtp_configured():
    return bool(
        os.environ.get("SMTP_HOST", "").strip()
        and os.environ.get("SMTP_USER", "").strip()
        and os.environ.get("SMTP_PASS", "").strip()
    )


def send_email(to_emails, subject, text_body):
    host = os.environ.get("SMTP_HOST", "").strip()
    port = int(os.environ.get("SMTP_PORT", "587") or "587")
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    sender = os.environ.get("SMTP_FROM", "").strip() or user

    recipients = [e.strip() for e in (to_emails if isinstance(to_emails, list) else [to_emails]) if e and e.strip()]
    if not recipients:
        return False, "No recipient email"
    if not (host and user and password):
        return False, "SMTP not configured"

    try:
        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = sender
        msg["To"] = ", ".join(dict.fromkeys(recipients))
        msg.set_content(text_body)

        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=15) as s:
                s.login(user, password)
                s.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=15) as s:
                s.starttls()
                s.login(user, password)
                s.send_message(msg)
        return True, "sent"
    except Exception as exc:
        return False, str(exc)


def build_receipt_email(order, items, settings, confirmed_at):
    currency = settings.get("currency_symbol", "₦")
    biz = settings.get("business_name", "ABUNDANT PLEASURE")
    lines = [
        f"{biz} — OFFICIAL PAYMENT RECEIPT",
        "=" * 48,
        f"Order Code:       {order['order_code']}",
        f"Confirmed At:     {confirmed_at}",
        f"Agent / Business: {order['business_name']}",
        f"Email:            {order['email']}",
        f"Phone:            {order['phone']}",
        f"Delivery Address: {order['location']}",
        f"Transfer Ref:     {order['payment_reference'] or 'Bank Transfer'}",
        "",
        "ITEMS PURCHASED:",
        "-" * 48,
    ]
    for it in items:
        pack = it.get("pack_label") or it.get("unit") or "Unit"
        lines.append(
            f"- {it['quantity']} x {it['name']} ({pack}) @ {currency}{float(it['price']):,.2f} = {currency}{float(it['line_total']):,.2f}"
        )
    lines.extend(
        [
            "-" * 48,
            f"TOTAL PAID: {currency}{float(order['total_amount']):,.2f}",
            f"Bank: {settings.get('bank_name', '')} | {settings.get('account_name', '')} ({settings.get('account_number', '')})",
            "",
            f"Thank you for your business! Contact: {settings.get('contact_phone', '')}",
        ]
    )
    return "\n".join(lines)


def log_audit(conn, admin, action, target="", details=""):
    conn.execute(
        """
        INSERT INTO audit_logs (admin_email, admin_name, admin_role, action, target, details, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            admin.get("email", "unknown"),
            admin.get("name", "unknown"),
            admin.get("role", "staff"),
            action,
            str(target),
            str(details),
            now_iso(),
        ),
    )


def now_iso():
    return datetime.now().isoformat(timespec="seconds")


def get_settings_dict(conn, include_pin=False):
    rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = {r["key"]: r["value"] for r in rows}
    if not include_pin:
        data.pop("admin_pin", None)
    return data


def generate_ai_reply(conn, user_message, order_code=""):
    msg = user_message.lower().strip()
    settings = get_settings_dict(conn, include_pin=False)
    currency = settings.get("currency_symbol", "₦")

    # Check if user mentions an order code like ORD-1001
    match = re.search(r"ord-\d+", msg, re.IGNORECASE)
    lookup_code = match.group(0).upper() if match else order_code.upper()

    if lookup_code:
        order = conn.execute(
            "SELECT * FROM orders WHERE order_code = ?", (lookup_code,)
        ).fetchone()
        if order:
            if any(w in msg for w in ["status", "confirm", "paid", "payment", "track", "order"]):
                status_map = {
                    "awaiting_transfer": "awaiting your bank transfer",
                    "transfer_sent": "marked as transfer sent and waiting for admin bank confirmation",
                    "confirmed": "CONFIRMED! Payment has been received and your order is being prepared for cold-chain dispatch",
                    "rejected": "flagged as payment not received — please contact our admin team",
                }
                p_desc = status_map.get(order["payment_status"], order["payment_status"])
                return (
                    f"Order {order['order_code']} is currently {p_desc}. "
                    f"Fulfillment status: {order['order_status'].upper()}. "
                    f"(For full item details, use the Order Tracker below with your registered email.)"
                )

    if any(w in msg for w in ["bank", "account", "transfer", "pay", "paystack"]):
        return (
            f"We accept direct instant bank transfers (no Paystack fees). "
            f"Please transfer to:\n"
            f"• Bank: {settings.get('bank_name')}\n"
            f"• Account Name: {settings.get('account_name')}\n"
            f"• Account Number: {settings.get('account_number')}\n"
            f"Use your Order Code as the transfer narration and click 'I Have Sent the Transfer' at checkout."
        )

    if any(w in msg for w in ["deliver", "shipping", "cold", "mall", "supermarket", "location"]):
        return (
            f"{settings.get('delivery_note')} "
            f"We deliver in refrigerated trucks directly to shopping malls and supermarkets. "
            f"Need urgent dispatch? Call {settings.get('contact_phone')} or wait here for our live admin."
        )

    if any(w in msg for w in ["stock", "available", "quantity", "price", "flavor", "ice cream", "tub", "carton"]):
        prods = conn.execute(
            "SELECT name, unit, price, quantity_available FROM products WHERE is_active = 1 AND quantity_available > 0 ORDER BY quantity_available DESC LIMIT 5"
        ).fetchall()
        if prods:
            lines = [
                f"• {p['name']} ({p['unit']}) — {currency}{p['price']:,.0f} | {p['quantity_available']} in stock"
                for p in prods
            ]
            return "Here are some of our currently available wholesale lines:\n" + "\n".join(lines)
        return "All stock is currently being updated. An admin will reply shortly."

    return (
        f"Hello! I'm the {settings.get('business_name')} AI Assistant. "
        f"I can help with direct bank transfer details, stock availability, cold-chain delivery, or order status (share your ORD-XXXX code). "
        f"A live admin can also reply right in this chat!"
    )


class WholesaleHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=STATIC_DIR, **kwargs)

    def log_message(self, format, *args):
        # Keep console output clean
        pass

    def send_json(self, payload, status=HTTPStatus.OK, cache_control="no-store"):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def read_json_body(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def current_admin(self):
        token = self.headers.get("X-Admin-Token", "")
        admin_id = verify_admin_token(token)
        if not admin_id:
            return None
        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT id, email, name, role, permissions_json, is_active FROM admin_users WHERE id = ?",
                (admin_id,),
            ).fetchone()
            if not row or not row["is_active"]:
                return None
            return {
                "id": row["id"],
                "email": row["email"],
                "name": row["name"],
                "role": row["role"],
                "permissions": json.loads(row["permissions_json"] or "[]"),
            }
        finally:
            conn.close()

    def require_admin(self, perm=None):
        admin = self.current_admin()
        if not admin:
            self.send_json({"error": "Unauthorized"}, HTTPStatus.UNAUTHORIZED)
            return None
        if perm and admin["role"] != "owner" and perm not in admin["permissions"]:
            self.send_json({"error": f"Forbidden: missing '{perm}' permission"}, HTTPStatus.FORBIDDEN)
            return None
        return admin

    def require_owner(self):
        admin = self.require_admin()
        if not admin:
            return None
        if admin["role"] != "owner":
            self.send_json({"error": "Forbidden: Owner access only"}, HTTPStatus.FORBIDDEN)
            return None
        return admin

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)

        if path == "/api/storefront":
            conn = get_connection()
            try:
                settings = get_settings_dict(conn, include_pin=False)
                categories = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM categories ORDER BY sort_order, id"
                    ).fetchall()
                ]
                products = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT p.*, c.name AS category_name
                        FROM products p
                        JOIN categories c ON p.category_id = c.id
                        WHERE p.is_active = 1
                        ORDER BY c.sort_order, p.id
                        """
                    ).fetchall()
                ]
                self.send_json(
                    {
                        "settings": settings,
                        "categories": categories,
                        "products": products,
                    },
                    cache_control="public, s-maxage=15, stale-while-revalidate=45",
                )
            finally:
                conn.close()
            return

        if path == "/api/orders/status":
            order_code = (qs.get("order_code", [""])[0]).strip().upper()
            email = (qs.get("email", [""])[0]).strip().lower()
            tracking_token = (qs.get("tracking_token", [""])[0]).strip()
            if not order_code or (not email and not tracking_token):
                self.send_json(
                    {"error": "order_code and your registered email (or tracking_token) are required"},
                    HTTPStatus.BAD_REQUEST,
                )
                return
            conn = get_connection()
            try:
                row = conn.execute(
                    "SELECT * FROM orders WHERE order_code = ?", (order_code,)
                ).fetchone()
                if not row:
                    self.send_json({"error": "Order not found"}, HTTPStatus.NOT_FOUND)
                    return
                token_ok = bool(tracking_token and row["tracking_token"] and hmac.compare_digest(tracking_token, row["tracking_token"]))
                email_ok = bool(email and row["email"].lower() == email)
                if not (token_ok or email_ok):
                    self.send_json({"error": "Order not found or verification failed"}, HTTPStatus.NOT_FOUND)
                    return
                settings = get_settings_dict(conn, include_pin=False)
                safe_order = {
                    "order_code": row["order_code"],
                    "business_name": row["business_name"],
                    "total_amount": row["total_amount"],
                    "payment_status": row["payment_status"],
                    "order_status": row["order_status"],
                    "payment_reference": row["payment_reference"] if row["payment_status"] == "confirmed" else "",
                    "created_at": row["created_at"],
                    "confirmed_at": row["confirmed_at"],
                    "items": json.loads(row["items_json"]),
                    "receipt_meta": {
                        "business_name": settings.get("business_name", "ABUNDANT PLEASURE"),
                        "bank_name": settings.get("bank_name", ""),
                        "account_name": settings.get("account_name", ""),
                        "contact_phone": settings.get("contact_phone", ""),
                        "currency_symbol": settings.get("currency_symbol", "₦"),
                    } if row["payment_status"] == "confirmed" else None,
                }
                self.send_json({"order": safe_order})
            finally:
                conn.close()
            return

        if path == "/api/chat":
            session_id = (qs.get("session_id", [""])[0]).strip()
            if not session_id:
                self.send_json({"messages": []})
                return
            conn = get_connection()
            try:
                rows = conn.execute(
                    "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                    (session_id,),
                ).fetchall()
                self.send_json({"messages": [dict(r) for r in rows]})
            finally:
                conn.close()
            return

        if path == "/api/admin/overview":
            admin = self.require_admin()
            if not admin:
                return
            conn = get_connection()
            try:
                settings = get_settings_dict(conn, include_pin=(admin["role"] == "owner"))
                categories = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM categories ORDER BY sort_order, id"
                    ).fetchall()
                ]
                products = [
                    dict(r)
                    for r in conn.execute(
                        """
                        SELECT p.*, c.name AS category_name
                        FROM products p
                        JOIN categories c ON p.category_id = c.id
                        ORDER BY c.sort_order, p.id
                        """
                    ).fetchall()
                ]
                orders = []
                for r in conn.execute(
                    "SELECT * FROM orders ORDER BY id DESC"
                ).fetchall():
                    d = dict(r)
                    d["items"] = json.loads(d["items_json"])
                    orders.append(d)

                customers = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM customers ORDER BY last_order_at DESC, id DESC"
                    ).fetchall()
                ]

                chat_sessions = []
                session_rows = conn.execute(
                    """
                    SELECT session_id, MAX(id) AS last_id, MAX(created_at) AS last_at,
                           MAX(order_code) AS order_code
                    FROM chat_messages
                    GROUP BY session_id
                    ORDER BY last_id DESC
                    """
                ).fetchall()
                for sr in session_rows:
                    msgs = [
                        dict(m)
                        for m in conn.execute(
                            "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                            (sr["session_id"],),
                        ).fetchall()
                    ]
                    chat_sessions.append(
                        {
                            "session_id": sr["session_id"],
                            "order_code": sr["order_code"],
                            "last_at": sr["last_at"],
                            "messages": msgs,
                        }
                    )

                payload = {
                    "current_admin": admin,
                    "db_mode": "turso" if (os.environ.get("TURSO_DATABASE_URL") and os.environ.get("TURSO_AUTH_TOKEN")) else "local_or_tmp",
                    "all_permissions": ALL_PERMISSIONS,
                    "settings": settings,
                    "categories": categories,
                    "products": products,
                    "orders": orders,
                    "customers": customers,
                    "chat_sessions": chat_sessions,
                }
                if admin["role"] == "owner":
                    staff_rows = conn.execute(
                        "SELECT id, email, name, role, permissions_json, is_active, created_at, created_by FROM admin_users ORDER BY role DESC, id ASC"
                    ).fetchall()
                    payload["staff_users"] = [
                        {
                            "id": r["id"],
                            "email": r["email"],
                            "name": r["name"],
                            "role": r["role"],
                            "permissions": json.loads(r["permissions_json"] or "[]"),
                            "is_active": r["is_active"],
                            "created_at": r["created_at"],
                            "created_by": r["created_by"],
                        }
                        for r in staff_rows
                    ]
                    payload["audit_logs"] = [
                        dict(r)
                        for r in conn.execute(
                            "SELECT * FROM audit_logs ORDER BY id DESC LIMIT 250"
                        ).fetchall()
                    ]
                self.send_json(payload)
            finally:
                conn.close()
            return

        if path.startswith("/api/"):
            self.send_json({"error": "API endpoint not found"}, HTTPStatus.NOT_FOUND)
            return

        if path in ("/admin", "/admin.html"):
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return
        if path == ADMIN_ROUTE:
            self.path = "/ap-admin-portal-9482.html"
        elif path == "/":
            self.path = "/index.html"

        super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self.read_json_body()
        except Exception:
            self.send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
            return

        if path == "/api/orders":
            self.handle_create_order(body)
            return

        if path == "/api/orders/mark-transferred":
            self.handle_mark_transferred(body)
            return

        if path == "/api/chat":
            self.handle_customer_chat(body)
            return

        if path == "/api/admin/login":
            email = str(body.get("email", "")).strip().lower()
            pin = str(body.get("pin", "")).strip()
            if not email or not pin:
                self.send_json({"error": "Email and PIN are required"}, HTTPStatus.BAD_REQUEST)
                return
            conn = get_connection()
            try:
                now_ts = int(time.time())
                rate_key = f"login:{email}"
                attempt = conn.execute(
                    "SELECT failures, locked_until FROM login_attempts WHERE key = ?",
                    (rate_key,),
                ).fetchone()
                if attempt and int(attempt["locked_until"]) > now_ts:
                    wait_min = max(1, (int(attempt["locked_until"]) - now_ts + 59) // 60)
                    self.send_json(
                        {"error": f"Too many failed login attempts. Try again in {wait_min} minute(s)."},
                        HTTPStatus.TOO_MANY_REQUESTS,
                    )
                    return

                user = conn.execute(
                    "SELECT * FROM admin_users WHERE LOWER(email) = ?", (email,)
                ).fetchone()
                if not user or not user["is_active"] or not verify_pin(pin, user["pin_hash"]):
                    fails = (int(attempt["failures"]) if attempt else 0) + 1
                    locked_until = now_ts + 900 if fails >= 5 else 0
                    conn.execute(
                        """
                        INSERT INTO login_attempts (key, failures, locked_until, updated_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            failures = excluded.failures,
                            locked_until = excluded.locked_until,
                            updated_at = excluded.updated_at
                        """,
                        (rate_key, fails, locked_until, now_ts),
                    )
                    log_audit(
                        conn,
                        {"email": email, "name": email, "role": "unknown"},
                        "LOGIN_FAILED",
                        email,
                        f"Invalid credentials or disabled account (attempt {fails})",
                    )
                    conn.commit()
                    self.send_json({"error": "Invalid email, PIN, or disabled account"}, HTTPStatus.UNAUTHORIZED)
                    return

                # Reset lockout counter & upgrade legacy SHA-256 hash to salted scrypt
                conn.execute("DELETE FROM login_attempts WHERE key = ?", (rate_key,))
                if not str(user["pin_hash"]).startswith("scrypt:"):
                    conn.execute(
                        "UPDATE admin_users SET pin_hash = ? WHERE id = ?",
                        (hash_pin(pin), user["id"]),
                    )

                token = create_admin_token(user["id"])
                admin_info = {
                    "id": user["id"],
                    "email": user["email"],
                    "name": user["name"],
                    "role": user["role"],
                    "permissions": json.loads(user["permissions_json"] or "[]"),
                }
                log_audit(conn, admin_info, "LOGIN_SUCCESS", user["email"], f"Role: {user['role']}")
                conn.commit()
                self.send_json({"token": token, "admin": admin_info})
            finally:
                conn.close()
            return

        if path == "/api/admin/products":
            admin = self.require_admin("manage_products")
            if admin:
                self.handle_admin_create_product(body, admin)
            return

        if path == "/api/admin/upload-image":
            admin = self.require_admin("manage_products")
            if admin:
                self.handle_admin_upload_image(body, admin)
            return

        if path == "/api/admin/categories":
            admin = self.require_admin("manage_products")
            if not admin:
                return
            name = str(body.get("name", "")).strip()
            desc = str(body.get("description", "")).strip()
            if not name:
                self.send_json({"error": "Category name required"}, HTTPStatus.BAD_REQUEST)
                return
            conn = get_connection()
            try:
                cur = conn.execute(
                    "INSERT INTO categories (name, description, sort_order) VALUES (?, ?, 99)",
                    (name, desc),
                )
                log_audit(conn, admin, "CREATE_CATEGORY", name, desc)
                conn.commit()
                self.send_json({"id": cur.lastrowid, "name": name, "description": desc}, HTTPStatus.CREATED)
            except sqlite3.IntegrityError:
                self.send_json({"error": "Category already exists"}, HTTPStatus.CONFLICT)
            finally:
                conn.close()
            return

        if path == "/api/admin/customers":
            admin = self.require_admin("manage_customers")
            if admin:
                self.handle_admin_save_customer(body, admin)
            return

        if path == "/api/admin/chat/reply":
            admin = self.require_admin("reply_chat")
            if not admin:
                return
            session_id = str(body.get("session_id", "")).strip()
            message = str(body.get("message", "")).strip()
            order_code = str(body.get("order_code", "")).strip()
            if not session_id or not message:
                self.send_json({"error": "session_id and message required"}, HTTPStatus.BAD_REQUEST)
                return
            conn = get_connection()
            try:
                conn.execute(
                    """
                    INSERT INTO chat_messages (session_id, order_code, sender, sender_name, message, created_at)
                    VALUES (?, ?, 'admin', ?, ?, ?)
                    """,
                    (session_id, order_code, f"{admin['name']} (Admin)", message, now_iso()),
                )
                log_audit(conn, admin, "CHAT_REPLY", session_id, message[:120])
                conn.commit()
                self.send_json({"ok": True})
            finally:
                conn.close()
            return

        if path == "/api/admin/staff":
            admin = self.require_owner()
            if admin:
                self.handle_owner_create_staff(body, admin)
            return

        m_confirm = re.match(r"^/api/admin/orders/(\d+)/confirm-payment$", path)
        if m_confirm:
            admin = self.require_admin("confirm_payments")
            if admin:
                self.handle_admin_confirm_payment(int(m_confirm.group(1)), admin)
            return

        m_status = re.match(r"^/api/admin/orders/(\d+)/status$", path)
        if m_status:
            perm = "confirm_payments" if body.get("payment_status") else "update_order_status"
            admin = self.require_admin(perm)
            if admin:
                self.handle_admin_order_status(int(m_status.group(1)), body, admin)
            return

        self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_PUT(self):
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self.read_json_body()
        except Exception:
            self.send_json({"error": "Invalid JSON"}, HTTPStatus.BAD_REQUEST)
            return

        m_prod = re.match(r"^/api/admin/products/(\d+)$", path)
        if m_prod:
            admin = self.require_admin("manage_products")
            if admin:
                self.handle_admin_update_product(int(m_prod.group(1)), body, admin)
            return

        m_staff = re.match(r"^/api/admin/staff/(\d+)$", path)
        if m_staff:
            admin = self.require_owner()
            if admin:
                self.handle_owner_update_staff(int(m_staff.group(1)), body, admin)
            return

        if path == "/api/admin/settings":
            admin = self.require_admin("manage_settings")
            if not admin:
                return
            conn = get_connection()
            try:
                allowed = {
                    "business_name",
                    "tagline",
                    "bank_name",
                    "account_name",
                    "account_number",
                    "currency_symbol",
                    "contact_phone",
                    "contact_email",
                    "delivery_note",
                }
                changed = []
                for k, v in body.items():
                    if k in allowed and str(v).strip():
                        conn.execute(
                            "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
                            (k, str(v).strip()),
                        )
                        changed.append(f"{k}={str(v).strip()}")
                log_audit(conn, admin, "UPDATE_SETTINGS", "settings", "; ".join(changed))
                conn.commit()
                self.send_json({"ok": True})
            finally:
                conn.close()
            return

        self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_DELETE(self):
        parsed = urlparse(self.path)
        path = parsed.path

        m_prod = re.match(r"^/api/admin/products/(\d+)$", path)
        if m_prod:
            admin = self.require_admin("manage_products")
            if not admin:
                return
            pid = int(m_prod.group(1))
            conn = get_connection()
            try:
                prod = conn.execute("SELECT name, sku FROM products WHERE id = ?", (pid,)).fetchone()
                conn.execute("DELETE FROM products WHERE id = ?", (pid,))
                log_audit(
                    conn,
                    admin,
                    "DELETE_PRODUCT",
                    prod["sku"] if prod else str(pid),
                    prod["name"] if prod else "",
                )
                conn.commit()
                self.send_json({"ok": True})
            finally:
                conn.close()
            return

        m_cust = re.match(r"^/api/admin/customers/(\d+)$", path)
        if m_cust:
            admin = self.require_admin("manage_customers")
            if not admin:
                return
            cid = int(m_cust.group(1))
            conn = get_connection()
            try:
                cust = conn.execute("SELECT business_name, email FROM customers WHERE id = ?", (cid,)).fetchone()
                conn.execute("DELETE FROM customers WHERE id = ?", (cid,))
                log_audit(
                    conn,
                    admin,
                    "DELETE_CUSTOMER",
                    cust["email"] if cust else str(cid),
                    cust["business_name"] if cust else "",
                )
                conn.commit()
                self.send_json({"ok": True})
            finally:
                conn.close()
            return

        m_staff = re.match(r"^/api/admin/staff/(\d+)$", path)
        if m_staff:
            admin = self.require_owner()
            if not admin:
                return
            sid = int(m_staff.group(1))
            conn = get_connection()
            try:
                target = conn.execute("SELECT email, role FROM admin_users WHERE id = ?", (sid,)).fetchone()
                if not target:
                    self.send_json({"error": "Staff account not found"}, HTTPStatus.NOT_FOUND)
                    return
                if target["role"] == "owner":
                    self.send_json({"error": "Cannot delete Owner account"}, HTTPStatus.BAD_REQUEST)
                    return
                conn.execute("DELETE FROM admin_users WHERE id = ?", (sid,))
                log_audit(conn, admin, "REMOVE_STAFF", target["email"], "Staff access revoked & deleted")
                conn.commit()
                self.send_json({"ok": True})
            finally:
                conn.close()
            return

        if path == "/api/admin/settings/bank":
            admin = self.require_admin("manage_settings")
            if not admin:
                return
            conn = get_connection()
            try:
                for k in ("bank_name", "account_name", "account_number"):
                    conn.execute(
                        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, '')", (k,)
                    )
                log_audit(conn, admin, "CLEAR_BANK_DETAILS", "settings", "Bank account details deleted")
                conn.commit()
                self.send_json({"ok": True})
            finally:
                conn.close()
            return

        m_chat = re.match(r"^/api/admin/chat/([^/]+)$", path)
        if m_chat:
            admin = self.require_admin("reply_chat")
            if not admin:
                return
            from urllib.parse import unquote
            session_id = unquote(m_chat.group(1)).strip()
            conn = get_connection()
            try:
                conn.execute("DELETE FROM chat_messages WHERE session_id = ?", (session_id,))
                log_audit(conn, admin, "DELETE_CHAT_SESSION", session_id, "Chat session deleted")
                conn.commit()
                self.send_json({"ok": True})
            finally:
                conn.close()
            return

        self.send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    # --- Handler Helpers ---

    def handle_create_order(self, body):
        business_name = str(body.get("business_name", "")).strip()
        email = str(body.get("email", "")).strip().lower()
        phone = str(body.get("phone", "")).strip()
        location = str(body.get("location", "")).strip()
        items = body.get("items", [])
        save_regular = bool(body.get("save_as_regular", True))
        session_id = str(body.get("session_id", "")).strip()
        idempotency_key = str(body.get("idempotency_key", "")).strip()[:64]

        if not all([business_name, email, phone, location]) or not isinstance(items, list) or not items:
            self.send_json(
                {"error": "Business name, email, phone, location, and at least 1 cart item are required."},
                HTTPStatus.BAD_REQUEST,
            )
            return

        conn = get_connection()
        try:
            if idempotency_key:
                existing_order = conn.execute(
                    "SELECT order_code, total_amount, tracking_token FROM orders WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing_order:
                    settings = get_settings_dict(conn, include_pin=False)
                    self.send_json(
                        {
                            "order_code": existing_order["order_code"],
                            "tracking_token": existing_order["tracking_token"],
                            "total_amount": existing_order["total_amount"],
                            "bank_details": {
                                "bank_name": settings.get("bank_name"),
                                "account_name": settings.get("account_name"),
                                "account_number": settings.get("account_number"),
                                "currency_symbol": settings.get("currency_symbol"),
                            },
                        },
                        HTTPStatus.OK,
                    )
                    return

            conn.execute("BEGIN IMMEDIATE")
            order_items = []
            total = 0.0

            for item in items:
                try:
                    pid = parse_positive_int(item.get("product_id", 0), 1, 1000000)
                    qty = parse_positive_int(item.get("quantity", 0), 1, 10000)
                except (ValueError, TypeError):
                    conn.rollback()
                    self.send_json({"error": "Invalid item quantity (must be integer >= 1)"}, HTTPStatus.BAD_REQUEST)
                    return
                pack_mode = str(item.get("pack_mode", "piece")).lower()
                if pack_mode not in ("piece", "bag"):
                    pack_mode = "piece"

                prod = conn.execute(
                    "SELECT * FROM products WHERE id = ? AND is_active = 1", (pid,)
                ).fetchone()
                if not prod:
                    conn.rollback()
                    self.send_json({"error": f"Product #{pid} not available"}, HTTPStatus.BAD_REQUEST)
                    return

                upb = int(prod["units_per_bag"] or 1)
                units_per_pack = upb if pack_mode == "bag" else 1
                total_pieces = qty * units_per_pack
                if total_pieces > prod["quantity_available"]:
                    conn.rollback()
                    self.send_json(
                        {"error": f"Only {prod['quantity_available']} pieces left for {prod['name']}"},
                        HTTPStatus.CONFLICT,
                    )
                    return

                unit_price = round(float(prod["price"]) * units_per_pack, 2)
                line_total = round(unit_price * qty, 2)
                total = round(total + line_total, 2)
                pack_label = f"Bag/Carton ({upb} pcs)" if pack_mode == "bag" else f"Piece ({prod['unit']})"
                order_items.append(
                    {
                        "product_id": pid,
                        "name": prod["name"],
                        "sku": prod["sku"],
                        "unit": prod["unit"],
                        "pack_mode": pack_mode,
                        "pack_label": pack_label,
                        "units_per_pack": units_per_pack,
                        "price": unit_price,
                        "quantity": qty,
                        "total_pieces": total_pieces,
                        "line_total": line_total,
                    }
                )

            ts = now_iso()
            existing_cust = conn.execute(
                "SELECT id FROM customers WHERE LOWER(email) = ?", (email,)
            ).fetchone()
            if existing_cust:
                cust_id = existing_cust["id"]
                conn.execute(
                    """
                    UPDATE customers
                    SET business_name = ?, phone = ?, location = ?,
                        is_regular = CASE WHEN ? THEN 1 ELSE is_regular END,
                        last_order_at = ?
                    WHERE id = ?
                    """,
                    (business_name, phone, location, 1 if save_regular else 0, ts, cust_id),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO customers (business_name, email, phone, location, is_regular, created_at, last_order_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (business_name, email, phone, location, 1 if save_regular else 0, ts, ts),
                )
                cust_id = cur.lastrowid

            last_row = conn.execute("SELECT COALESCE(MAX(id), 0) AS max_id FROM orders").fetchone()
            order_code = f"ORD-{1001 + last_row['max_id']}"
            tracking_token = secrets.token_urlsafe(16)

            conn.execute(
                """
                INSERT INTO orders
                    (order_code, customer_id, business_name, email, phone, location, items_json, total_amount, payment_status, order_status, tracking_token, idempotency_key, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'awaiting_transfer', 'pending', ?, ?, ?)
                """,
                (
                    order_code,
                    cust_id,
                    business_name,
                    email,
                    phone,
                    location,
                    json.dumps(order_items),
                    total,
                    tracking_token,
                    idempotency_key,
                    ts,
                ),
            )

            settings = get_settings_dict(conn, include_pin=False)
            if session_id:
                currency = settings.get("currency_symbol", "₦")
                conn.execute(
                    """
                    INSERT INTO chat_messages (session_id, order_code, sender, sender_name, message, created_at)
                    VALUES (?, ?, 'ai', 'Abundant Pleasure AI', ?, ?)
                    """,
                    (
                        session_id,
                        order_code,
                        f"Order {order_code} created ({currency}{total:,.0f}). "
                        f"Please transfer directly to {settings.get('bank_name')} — {settings.get('account_number')} "
                        f"({settings.get('account_name')}) and click 'I Have Sent the Transfer'.",
                        ts,
                    ),
                )

            conn.commit()
            self.send_json(
                {
                    "order_code": order_code,
                    "tracking_token": tracking_token,
                    "total_amount": total,
                    "bank_details": {
                        "bank_name": settings.get("bank_name"),
                        "account_name": settings.get("account_name"),
                        "account_number": settings.get("account_number"),
                        "currency_symbol": settings.get("currency_symbol"),
                    },
                },
                HTTPStatus.CREATED,
            )
        except Exception:
            conn.rollback()
            self.send_json({"error": "Could not create order. Please try again."}, HTTPStatus.INTERNAL_SERVER_ERROR)
        finally:
            conn.close()

    def handle_mark_transferred(self, body):
        order_code = str(body.get("order_code", "")).strip().upper()
        ref = str(body.get("payment_reference", "")).strip()[:120]
        session_id = str(body.get("session_id", "")).strip()
        tracking_token = str(body.get("tracking_token", "")).strip()
        email = str(body.get("email", "")).strip().lower()
        if not order_code or (not tracking_token and not email):
            self.send_json({"error": "order_code and verification token or email required"}, HTTPStatus.BAD_REQUEST)
            return

        conn = get_connection()
        try:
            order = conn.execute(
                "SELECT * FROM orders WHERE order_code = ?", (order_code,)
            ).fetchone()
            if not order:
                self.send_json({"error": "Order not found"}, HTTPStatus.NOT_FOUND)
                return

            token_ok = bool(tracking_token and order["tracking_token"] and hmac.compare_digest(tracking_token, order["tracking_token"]))
            email_ok = bool(email and order["email"].lower() == email)
            if not (token_ok or email_ok):
                self.send_json({"error": "Order verification failed"}, HTTPStatus.FORBIDDEN)
                return

            if order["payment_status"] in ("confirmed", "rejected"):
                self.send_json({"error": f"Order is already {order['payment_status']}"}, HTTPStatus.CONFLICT)
                return

            conn.execute(
                """
                UPDATE orders
                SET payment_status = 'transfer_sent',
                    payment_reference = ?
                WHERE order_code = ?
                """,
                (ref or "Bank Transfer Sent", order_code),
            )
            if session_id:
                conn.execute(
                    """
                    INSERT INTO chat_messages (session_id, order_code, sender, sender_name, message, created_at)
                    VALUES (?, ?, 'ai', 'Abundant Pleasure AI', ?, ?)
                    """,
                    (
                        session_id,
                        order_code,
                        f"We received your transfer notice for {order_code} (Ref: {ref or 'N/A'}). "
                        f"Our distributor admin is verifying the credit in the bank account now. "
                        f"Once confirmed, your receipt will be emailed and stock updated!",
                        now_iso(),
                    ),
                )
            owner_row = conn.execute(
                "SELECT email FROM admin_users WHERE role = 'owner' ORDER BY id ASC LIMIT 1"
            ).fetchone()
            if owner_row:
                settings = get_settings_dict(conn, include_pin=False)
                currency = settings.get("currency_symbol", "₦")
                send_email(
                    owner_row["email"],
                    f"New Bank Transfer Sent: {order_code}",
                    f"Agent {order['business_name']} ({order['email']}) marked transfer sent for {order_code} "
                    f"({currency}{float(order['total_amount']):,.2f}). Ref: {ref or 'N/A'}.\n"
                    f"Please confirm in your Admin Portal once money lands in your bank account.",
                )
            conn.commit()
            self.send_json({"ok": True, "order_code": order_code, "payment_status": "transfer_sent"})
        finally:
            conn.close()

    def handle_customer_chat(self, body):
        session_id = str(body.get("session_id", "")).strip()
        message = str(body.get("message", "")).strip()
        sender_name = str(body.get("sender_name", "Mall / Supermarket Buyer")).strip()
        order_code = str(body.get("order_code", "")).strip().upper()
        if not session_id or not message:
            self.send_json({"error": "session_id and message required"}, HTTPStatus.BAD_REQUEST)
            return

        conn = get_connection()
        try:
            ts = now_iso()
            conn.execute(
                """
                INSERT INTO chat_messages (session_id, order_code, sender, sender_name, message, created_at)
                VALUES (?, ?, 'customer', ?, ?, ?)
                """,
                (session_id, order_code, sender_name, message, ts),
            )
            ai_reply = generate_ai_reply(conn, message, order_code)
            conn.execute(
                """
                INSERT INTO chat_messages (session_id, order_code, sender, sender_name, message, created_at)
                VALUES (?, ?, 'ai', 'Abundant Pleasure AI', ?, ?)
                """,
                (session_id, order_code, ai_reply, now_iso()),
            )
            conn.commit()
            rows = conn.execute(
                "SELECT * FROM chat_messages WHERE session_id = ? ORDER BY id ASC",
                (session_id,),
            ).fetchall()
            self.send_json({"messages": [dict(r) for r in rows]})
        finally:
            conn.close()

    def handle_admin_create_product(self, body, admin):
        try:
            category_id = parse_positive_int(body["category_id"], 1, 1000000)
            name = str(body["name"]).strip()
            sku = str(body["sku"]).strip().upper()
            unit = str(body.get("unit", "Sachet")).strip()
            units_per_bag = parse_positive_int(body.get("units_per_bag", 1), 1, 10000)
            price = parse_non_neg_float(body["price"])
            qty = parse_positive_int(body.get("quantity_available", 0), 0, 10000000)
            min_qty = 1
            desc = str(body.get("description", "")).strip()
            badge = str(body.get("badge", "")).strip()
            image_url = str(body.get("image_url", "")).strip() or "/images/default-icecream.svg"
            if not name or not sku or not is_safe_image_url(image_url):
                raise ValueError("Invalid name, SKU, or image_url")
        except (KeyError, ValueError, TypeError):
            self.send_json({"error": "Missing or invalid product fields"}, HTTPStatus.BAD_REQUEST)
            return

        conn = get_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO products
                    (category_id, name, sku, unit, units_per_bag, price, quantity_available, min_order_qty, description, badge, image_url, is_active)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (category_id, name, sku, unit, units_per_bag, price, qty, min_qty, desc, badge, image_url),
            )
            log_audit(conn, admin, "CREATE_PRODUCT", sku, f"{name} | Price: {price} | Qty: {qty}")
            conn.commit()
            self.send_json({"id": cur.lastrowid}, HTTPStatus.CREATED)
        except sqlite3.IntegrityError:
            self.send_json({"error": "SKU already exists or invalid category"}, HTTPStatus.CONFLICT)
        finally:
            conn.close()

    def handle_admin_update_product(self, pid, body, admin):
        conn = get_connection()
        try:
            existing = conn.execute("SELECT * FROM products WHERE id = ?", (pid,)).fetchone()
            if not existing:
                self.send_json({"error": "Product not found"}, HTTPStatus.NOT_FOUND)
                return

            try:
                new_price = parse_non_neg_float(body.get("price", existing["price"]))
                new_qty = parse_positive_int(body.get("quantity_available", existing["quantity_available"]), 0, 10000000)
                new_upb = parse_positive_int(body.get("units_per_bag", existing["units_per_bag"] or 1), 1, 10000)
                new_active = 1 if int(body.get("is_active", existing["is_active"])) else 0
                new_img = str(body.get("image_url", existing["image_url"] or "/images/default-icecream.svg")).strip() or "/images/default-icecream.svg"
                if not is_safe_image_url(new_img):
                    raise ValueError("Unsafe image URL")
            except (ValueError, TypeError):
                self.send_json({"error": "Invalid numeric or image_url field"}, HTTPStatus.BAD_REQUEST)
                return

            conn.execute(
                """
                UPDATE products
                SET category_id = ?, name = ?, sku = ?, unit = ?, units_per_bag = ?, price = ?,
                    quantity_available = ?, min_order_qty = 1, description = ?,
                    badge = ?, image_url = ?, is_active = ?
                WHERE id = ?
                """,
                (
                    int(body.get("category_id", existing["category_id"])),
                    str(body.get("name", existing["name"])).strip(),
                    str(body.get("sku", existing["sku"])).strip().upper(),
                    str(body.get("unit", existing["unit"])).strip(),
                    new_upb,
                    new_price,
                    new_qty,
                    str(body.get("description", existing["description"])).strip(),
                    str(body.get("badge", existing["badge"])).strip(),
                    new_img,
                    new_active,
                    pid,
                ),
            )
            changes = []
            if new_price != float(existing["price"]):
                changes.append(f"Price {existing['price']} -> {new_price}")
            if new_qty != int(existing["quantity_available"]):
                changes.append(f"Qty {existing['quantity_available']} -> {new_qty}")
            if new_active != int(existing["is_active"]):
                changes.append(f"Active {existing['is_active']} -> {new_active}")
            if new_img != (existing["image_url"] or ""):
                changes.append("Image updated")
            log_audit(conn, admin, "UPDATE_PRODUCT", existing["sku"], "; ".join(changes) or "Details updated")
            conn.commit()
            self.send_json({"ok": True})
        except sqlite3.IntegrityError:
            self.send_json({"error": "SKU conflict or invalid category"}, HTTPStatus.CONFLICT)
        finally:
            conn.close()

    def handle_admin_confirm_payment(self, order_id, admin):
        conn = get_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if not order:
                conn.rollback()
                self.send_json({"error": "Order not found"}, HTTPStatus.NOT_FOUND)
                return

            if order["payment_status"] in ("confirmed", "rejected"):
                conn.rollback()
                self.send_json({"error": f"Order already {order['payment_status']}"}, HTTPStatus.CONFLICT)
                return

            items = json.loads(order["items_json"])
            ts = now_iso()

            # Atomic state transition prevents double-confirmation race conditions
            upd_order = conn.execute(
                """
                UPDATE orders
                SET payment_status = 'confirmed',
                    order_status = CASE WHEN order_status = 'pending' THEN 'confirmed' ELSE order_status END,
                    stock_deducted = 1,
                    confirmed_at = ?
                WHERE id = ? AND payment_status NOT IN ('confirmed', 'rejected') AND stock_deducted = 0
                """,
                (ts, order_id),
            )
            if upd_order.rowcount == 0:
                conn.rollback()
                self.send_json({"error": "Order was already confirmed or modified concurrently"}, HTTPStatus.CONFLICT)
                return

            # Atomic conditional stock deduction per item
            for it in items:
                pieces = int(it.get("total_pieces", it["quantity"]))
                upd_prod = conn.execute(
                    "UPDATE products SET quantity_available = quantity_available - ? WHERE id = ? AND quantity_available >= ?",
                    (pieces, int(it["product_id"]), pieces),
                )
                if upd_prod.rowcount == 0:
                    conn.rollback()
                    # Roll back order status on Turso if stock check failed mid-loop
                    conn.execute(
                        "UPDATE orders SET payment_status = ?, stock_deducted = 0, confirmed_at = NULL WHERE id = ?",
                        (order["payment_status"], order_id),
                    )
                    self.send_json(
                        {"error": f"Insufficient stock for {it.get('name', 'item')}"},
                        HTTPStatus.CONFLICT,
                    )
                    return

            sess = conn.execute(
                "SELECT session_id FROM chat_messages WHERE order_code = ? ORDER BY id DESC LIMIT 1",
                (order["order_code"],),
            ).fetchone()
            settings = get_settings_dict(conn, include_pin=False)
            currency = settings.get("currency_symbol", "₦")
            msg = (
                f"PAYMENT CONFIRMED for {order['order_code']} ({currency}{order['total_amount']:,.0f})! "
                f"Thank you, {order['business_name']}. Your receipt has been sent to {order['email']} "
                f"and your order is scheduled for delivery to {order['location']}."
            )
            target_session = sess["session_id"] if sess else f"order-{order['order_code']}"
            conn.execute(
                """
                INSERT INTO chat_messages (session_id, order_code, sender, sender_name, message, created_at)
                VALUES (?, ?, 'admin', ?, ?, ?)
                """,
                (target_session, order["order_code"], f"{admin['name']} (Admin)", msg, ts),
            )

            # Send official receipt to customer AND copy to Owner email
            owner_row = conn.execute(
                "SELECT email FROM admin_users WHERE role = 'owner' ORDER BY id ASC LIMIT 1"
            ).fetchone()
            recipients = [order["email"]]
            if owner_row and owner_row["email"]:
                recipients.append(owner_row["email"])
            if settings.get("contact_email"):
                recipients.append(settings["contact_email"])

            receipt_text = build_receipt_email(order, items, settings, ts)
            email_sent, email_info = send_email(
                recipients,
                f"Official Receipt — {order['order_code']} ({settings.get('business_name', 'ABUNDANT PLEASURE')})",
                receipt_text,
            )

            log_audit(
                conn,
                admin,
                "CONFIRM_PAYMENT",
                order["order_code"],
                f"Confirmed {currency}{order['total_amount']:,.0f} from {order['business_name']} | Stock deducted | Receipt email_sent={email_sent} ({email_info})",
            )
            conn.commit()
            self.send_json(
                {
                    "ok": True,
                    "order_code": order["order_code"],
                    "contacted_session": target_session,
                    "receipt_emailed": email_sent,
                    "email_info": email_info,
                }
            )
        finally:
            conn.close()

    def handle_admin_order_status(self, order_id, body, admin):
        order_status = body.get("order_status")
        payment_status = body.get("payment_status")
        if order_status is not None and order_status not in ("pending", "confirmed", "dispatched", "delivered"):
            self.send_json({"error": "Invalid order_status"}, HTTPStatus.BAD_REQUEST)
            return
        if payment_status is not None and payment_status not in ("awaiting_transfer", "transfer_sent", "rejected"):
            self.send_json({"error": "Invalid payment_status (use confirm-payment endpoint to confirm)"}, HTTPStatus.BAD_REQUEST)
            return
        conn = get_connection()
        try:
            order = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
            if not order:
                self.send_json({"error": "Order not found"}, HTTPStatus.NOT_FOUND)
                return

            if payment_status == "rejected" and order["payment_status"] != "rejected":
                if order["stock_deducted"]:
                    items = json.loads(order["items_json"])
                    for it in items:
                        pieces = int(it.get("total_pieces", it["quantity"]))
                        conn.execute(
                            "UPDATE products SET quantity_available = quantity_available + ? WHERE id = ?",
                            (pieces, int(it["product_id"])),
                        )

            conn.execute(
                """
                UPDATE orders
                SET order_status = COALESCE(?, order_status),
                    payment_status = COALESCE(?, payment_status),
                    stock_deducted = CASE WHEN ? = 'rejected' THEN 0 ELSE stock_deducted END
                WHERE id = ?
                """,
                (order_status, payment_status, payment_status, order_id),
            )
            log_audit(
                conn,
                admin,
                "UPDATE_ORDER_STATUS",
                order["order_code"],
                f"order_status={order_status or order['order_status']}, payment_status={payment_status or order['payment_status']}",
            )
            conn.commit()
            self.send_json({"ok": True})
        finally:
            conn.close()

    def handle_admin_upload_image(self, body, admin):
        filename = str(body.get("filename", "")).strip()
        data_b64 = str(body.get("data_base64", "")).strip()
        if not filename or not data_b64:
            self.send_json({"error": "filename and data_base64 required"}, HTTPStatus.BAD_REQUEST)
            return

        ext = os.path.splitext(filename)[1].lower()
        if ext not in {".png", ".jpg", ".jpeg", ".webp"}:
            self.send_json({"error": "Unsupported image format (PNG, JPG, WEBP only)"}, HTTPStatus.BAD_REQUEST)
            return

        if "," in data_b64:
            data_b64 = data_b64.split(",", 1)[1]
        try:
            raw = base64.b64decode(data_b64)
        except Exception:
            self.send_json({"error": "Invalid base64 image data"}, HTTPStatus.BAD_REQUEST)
            return

        if len(raw) > 5 * 1024 * 1024:
            self.send_json({"error": "Image exceeds 5MB limit"}, HTTPStatus.BAD_REQUEST)
            return

        os.makedirs(UPLOAD_DIR, exist_ok=True)
        safe_name = f"prod-{secrets.token_hex(6)}{ext}"
        with open(os.path.join(UPLOAD_DIR, safe_name), "wb") as f:
            f.write(raw)

        conn = get_connection()
        try:
            log_audit(conn, admin, "UPLOAD_IMAGE", safe_name, filename)
            conn.commit()
        finally:
            conn.close()
        self.send_json({"image_url": f"/images/uploads/{safe_name}"}, HTTPStatus.CREATED)

    def handle_admin_save_customer(self, body, admin):
        business_name = str(body.get("business_name", "")).strip()
        email = str(body.get("email", "")).strip().lower()
        phone = str(body.get("phone", "")).strip()
        location = str(body.get("location", "")).strip()
        notes = str(body.get("notes", "")).strip()
        if not all([business_name, email, phone, location]):
            self.send_json({"error": "All customer fields required"}, HTTPStatus.BAD_REQUEST)
            return
        conn = get_connection()
        try:
            conn.execute(
                """
                INSERT INTO customers (business_name, email, phone, location, is_regular, notes, created_at)
                VALUES (?, ?, ?, ?, 1, ?, ?)
                ON CONFLICT(email) DO UPDATE SET
                    business_name = excluded.business_name,
                    phone = excluded.phone,
                    location = excluded.location,
                    is_regular = 1,
                    notes = excluded.notes
                """,
                (business_name, email, phone, location, notes, now_iso()),
            )
            log_audit(conn, admin, "SAVE_CUSTOMER", email, business_name)
            conn.commit()
            self.send_json({"ok": True}, HTTPStatus.CREATED)
        finally:
            conn.close()

    def handle_owner_create_staff(self, body, admin):
        email = str(body.get("email", "")).strip().lower()
        name = str(body.get("name", "")).strip()
        pin = str(body.get("pin", "")).strip()
        perms = [p for p in (body.get("permissions") or []) if p in ALL_PERMISSIONS]
        if not email or not name or not pin:
            self.send_json({"error": "Email, name, and PIN are required"}, HTTPStatus.BAD_REQUEST)
            return
        conn = get_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO admin_users (email, name, pin_hash, role, permissions_json, is_active, created_at, created_by)
                VALUES (?, ?, ?, 'staff', ?, 1, ?, ?)
                """,
                (email, name, hash_pin(pin), json.dumps(perms), now_iso(), admin["email"]),
            )
            log_audit(conn, admin, "PERMIT_STAFF", email, f"Permissions: {', '.join(perms) or 'none'}")
            conn.commit()
            self.send_json({"id": cur.lastrowid}, HTTPStatus.CREATED)
        except sqlite3.IntegrityError:
            self.send_json({"error": "Admin email already exists"}, HTTPStatus.CONFLICT)
        finally:
            conn.close()

    def handle_owner_update_staff(self, staff_id, body, admin):
        conn = get_connection()
        try:
            target = conn.execute("SELECT * FROM admin_users WHERE id = ?", (staff_id,)).fetchone()
            if not target:
                self.send_json({"error": "Admin account not found"}, HTTPStatus.NOT_FOUND)
                return

            new_email = str(body.get("email", target["email"])).strip().lower()
            new_name = str(body.get("name", target["name"])).strip()
            new_pin = str(body.get("pin", "")).strip()
            pin_hash = hash_pin(new_pin) if new_pin else target["pin_hash"]

            if target["role"] == "owner":
                # Owner keeps all permissions and remains active
                perms = ALL_PERMISSIONS
                is_active = 1
            else:
                raw_perms = body.get("permissions")
                perms = (
                    [p for p in raw_perms if p in ALL_PERMISSIONS]
                    if raw_perms is not None
                    else json.loads(target["permissions_json"] or "[]")
                )
                is_active = int(body.get("is_active", target["is_active"]))

            conn.execute(
                """
                UPDATE admin_users
                SET email = ?, name = ?, pin_hash = ?, permissions_json = ?, is_active = ?
                WHERE id = ?
                """,
                (new_email, new_name, pin_hash, json.dumps(perms), is_active, staff_id),
            )
            log_audit(
                conn,
                admin,
                "UPDATE_STAFF",
                new_email,
                f"Active={is_active}; Perms={','.join(perms)}",
            )
            conn.commit()
            self.send_json({"ok": True})
        except sqlite3.IntegrityError:
            self.send_json({"error": "Email already in use"}, HTTPStatus.CONFLICT)
        finally:
            conn.close()


class handler(WholesaleHandler):
    pass


def run_server(port=8080):
    init_db()
    os.makedirs(STATIC_DIR, exist_ok=True)
    server = ThreadingHTTPServer(("127.0.0.1", port), WholesaleHandler)
    print(f"ABUNDANT PLEASURE Wholesale server running at http://127.0.0.1:{port}")
    print(f"Special Admin Link: http://127.0.0.1:{port}{ADMIN_ROUTE}")
    server.serve_forever()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    run_server(port)
