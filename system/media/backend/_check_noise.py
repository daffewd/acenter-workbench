# -*- coding: utf-8 -*-
import sqlite3

conn = sqlite3.connect(r"<PERSONAL_ROOT>\media\app\backend\data\media_publisher.db")
c = conn.cursor()
c.execute("SELECT name FROM sqlite_master WHERE type='table'")
tables = [r[0] for r in c.fetchall()]
print("Tables:", tables)
conn.close()
