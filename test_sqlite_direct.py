"""Direct SQLite persistence test — no SQLAlchemy involved."""
import sqlite3, sys

db_path = 'guardai.db'

# Step 1: Check current mode
conn = sqlite3.connect(db_path)
mode_before = conn.execute('PRAGMA journal_mode').fetchone()[0]
print(f'Current journal_mode: {mode_before}')

# Step 2: Force DELETE mode and clear table
mode_after = conn.execute('PRAGMA journal_mode=DELETE').fetchone()[0]
print(f'After setting DELETE mode: {mode_after}')
conn.execute('DELETE FROM agent_actions')
conn.commit()

# Step 3: Insert a record
conn.execute(
    "INSERT INTO agent_actions "
    "(agent_id,tool,parameters,decision,execution_status,matched_rule,reason,timestamp) "
    "VALUES ('test','delete_records','{\"record_count\":5}','LOG_AND_ALLOW','EXECUTED','r','t',datetime('now'))"
)
conn.commit()
count = conn.execute('SELECT COUNT(*) FROM agent_actions').fetchone()[0]
print(f'Rows after insert (same conn): {count}')
conn.close()

# Step 4: Reopen — simulates server restart
conn2 = sqlite3.connect(db_path)
count2 = conn2.execute('SELECT COUNT(*) FROM agent_actions').fetchone()[0]
mode2 = conn2.execute('PRAGMA journal_mode').fetchone()[0]
print(f'Rows after re-open (new conn): {count2}')
print(f'Journal mode on re-open: {mode2}')
conn2.close()

if count2 == 1:
    print('PASS - SQLite DELETE mode persists across connections')
else:
    print('FAIL - data not persisted')
    sys.exit(1)
