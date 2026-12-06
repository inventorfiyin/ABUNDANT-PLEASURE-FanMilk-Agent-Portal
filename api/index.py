import os
import sys
from http.server import BaseHTTPRequestHandler

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from db import init_db
from wholesale_server import STATIC_DIR, WholesaleHandler

init_db()


class handler(BaseHTTPRequestHandler):
    directory = STATIC_DIR

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        init_db()
        WholesaleHandler.do_GET(self)

    def do_POST(self):
        init_db()
        WholesaleHandler.do_POST(self)

    def do_PUT(self):
        init_db()
        WholesaleHandler.do_PUT(self)

    def do_DELETE(self):
        init_db()
        WholesaleHandler.do_DELETE(self)

    def send_json(self, payload, status=200):
        WholesaleHandler.send_json(self, payload, status)

    def read_json_body(self):
        return WholesaleHandler.read_json_body(self)

    def current_admin(self):
        return WholesaleHandler.current_admin(self)

    def require_admin(self, perm=None):
        return WholesaleHandler.require_admin(self, perm)

    def require_owner(self):
        return WholesaleHandler.require_owner(self)

    def handle_create_order(self, body):
        WholesaleHandler.handle_create_order(self, body)

    def handle_mark_transferred(self, body):
        WholesaleHandler.handle_mark_transferred(self, body)

    def handle_customer_chat(self, body):
        WholesaleHandler.handle_customer_chat(self, body)

    def handle_admin_create_product(self, body, admin):
        WholesaleHandler.handle_admin_create_product(self, body, admin)

    def handle_admin_update_product(self, pid, body, admin):
        WholesaleHandler.handle_admin_update_product(self, pid, body, admin)

    def handle_admin_confirm_payment(self, order_id, admin):
        WholesaleHandler.handle_admin_confirm_payment(self, order_id, admin)

    def handle_admin_order_status(self, order_id, body, admin):
        WholesaleHandler.handle_admin_order_status(self, order_id, body, admin)

    def handle_admin_upload_image(self, body, admin):
        WholesaleHandler.handle_admin_upload_image(self, body, admin)

    def handle_admin_save_customer(self, body, admin):
        WholesaleHandler.handle_admin_save_customer(self, body, admin)

    def handle_owner_create_staff(self, body, admin):
        WholesaleHandler.handle_owner_create_staff(self, body, admin)

    def handle_owner_update_staff(self, staff_id, body, admin):
        WholesaleHandler.handle_owner_update_staff(self, staff_id, body, admin)
