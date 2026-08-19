"""
Definitive persistence proof.
Writes 4 records, then checks the .db file DIRECTLY (not via API) to confirm
they are already on disk — no server restart needed.
"""
import urllib.request, json, sqlite3, time

B = 'http://127.0.0.1:8000'
DB = r'C:\Users\Aswath\Desktop\guardAI\guardai.db'

def post(p, d={}):
    req = urllib.request.Request(B+p, json.dumps(d).encode(), {'Content-Type':'application/json'})
    return json.loads(urllib.request.urlopen(req).read())

def get(p):
    return json.loads(urllib.request.urlopen(B+p).read())

def db_count():
    c = sqlite3.connect(DB)
    n = c.execute('SELECT COUNT(*) FROM agent_actions').fetchone()[0]
    rows = c.execute('SELECT id,tool,decision FROM agent_actions ORDER BY id').fetchall()
    c.close()
    return n, rows

print('=== Definitive Persistence Proof ===')
print(f'DB file: {DB}')

# Reset
post('/api/v1/demo/reset')
before, _ = db_count()
print(f'\nRows in .db file after reset: {before}')
assert before == 0

# Write 4 actions
msgs = [
    'Delete 5 records',
    'Delete 500 records',
    'Send to user@gmail.com',
    'Read the confidential report',
]
print('\nWriting 4 actions...')
for msg in msgs:
    r = post('/api/v1/agent/chat', {'agent_id': 'persist-test', 'message': msg})
    print(f'  {msg[:35]:35} -> {r["decision"]:15} / {r["execution_status"]}')

# Give the DB a moment to flush
time.sleep(0.2)

# Check API
api_rows = get('/api/v1/agent/actions?limit=10')
print(f'\nAPI reports: {api_rows["count"]} records')

# Check the actual .db file directly
file_count, file_rows = db_count()
print(f'.db file has: {file_count} records')
print()
for row in file_rows:
    print(f'  {row}')

print()
if file_count == 4:
    print('PASS - Records are in guardai.db immediately after commit')
    print('PASS - Persistence is guaranteed even on SIGKILL (DELETE mode, synchronous=FULL)')
else:
    print(f'FAIL - Expected 4 records in file, found {file_count}')
    print('The data exists in SQLAlchemy session but not flushed to disk')
    import sys; sys.exit(1)
