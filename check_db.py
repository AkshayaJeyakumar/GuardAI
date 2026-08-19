import sys
sys.path.insert(0, 'backend')
from database import engine, init_db, DATABASE_URL
import sqlite3

# Remove stale WAL artefacts — not needed in DELETE mode
import os
for ext in ('-wal', '-shm'):
    p = DATABASE_URL.replace('sqlite:///', '') + ext
    if os.path.exists(p):
        os.remove(p)
        print(f'Removed: {p}')

init_db()

conn = sqlite3.connect(DATABASE_URL.replace('sqlite:///', ''))
jmode = conn.execute('PRAGMA journal_mode').fetchone()[0]
tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()]
count = conn.execute('SELECT COUNT(*) FROM agent_actions').fetchone()[0]
conn.close()

print(f'DB path      : {DATABASE_URL}')
print(f'journal_mode : {jmode}')
print(f'Tables       : {tables}')
print(f'agent_actions: {count} rows')
assert jmode == 'delete', f'Expected DELETE mode, got {jmode}'
print('PASS - journal_mode=DELETE confirmed')
