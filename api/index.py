import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from db import init_db
from server import WholesaleHandler

init_db()


class handler(WholesaleHandler):
    """Vercel Python Serverless Function entrypoint."""
    pass
