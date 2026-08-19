"""
Live proof that Recent Actions now shows after chat actions.
Run this against a live server: py -m uvicorn backend.main:app --port 8000
"""
import urllib.request, json, urllib.error, time

B = 'http://127.0.0.1:8000'

def post(p, d={}):
    req = urllib.request.Request(B+p, json.dumps(d).encode(), {'Content-Type':'application/json'})
    return json.loads(urllib.request.urlopen(req).read())

def get(p):
    return json.loads(urllib.request.urlopen(B+p).read())

print('=== Recent Actions Bug Fix — Live Proof ===')

# 1. Reset to clean state
post('/api/v1/demo/reset')
print('\nReset complete. Starting fresh.')

# 2. Send all four scenarios
print('\n--- Step 1: Delete 5 records (ALLOW) ---')
r1 = post('/api/v1/agent/chat', {'agent_id': 'demo', 'message': 'Delete 5 records'})
print(f'  decision: {r1["decision"]}  status: {r1["execution_status"]}')

print('\n--- Step 2: Delete 500 records (BLOCK) ---')
r2 = post('/api/v1/agent/chat', {'agent_id': 'demo', 'message': 'Delete 500 records'})
print(f'  decision: {r2["decision"]}  status: {r2["execution_status"]}')

print('\n--- Step 3: Send to user@gmail.com (HITL) ---')
r3 = post('/api/v1/agent/chat', {'agent_id': 'demo', 'message': 'Send to user@gmail.com'})
print(f'  decision: {r3["decision"]}  status: {r3["execution_status"]}')
apid = r3['approval_id']

print('\n--- Step 4: Read confidential report (ALLOW + AUDIT) ---')
r4 = post('/api/v1/agent/chat', {'agent_id': 'demo', 'message': 'Read the confidential report'})
print(f'  decision: {r4["decision"]}  status: {r4["execution_status"]}')

print('\n--- Step 5: Approve the HITL request ---')
approval = post(f'/api/v1/approvals/{apid}/approve')
print(f'  approval outcome: {approval["outcome"]}')

# 3. Check Recent Actions (the new endpoint)
print('\n=== GET /api/v1/agent/actions (Recent Actions source) ===')
recent = get('/api/v1/agent/actions?limit=10')
print(f'count: {recent["count"]}')
print()
print(f'{"TIME":8}  {"AGENT":10}  {"TOOL":15}  {"DECISION":15}  {"STATUS":18}  {"RULE"}')
print('-' * 95)
for row in reversed(recent['actions']):  # show oldest first for readability
    ts = (row['timestamp'] or '')[-8:] if row['timestamp'] else '—'
    print(f'{ts:8}  {str(row["agent_id"]):10}  {str(row["tool"]):15}  '
          f'{str(row["decision"]):15}  {str(row["execution_status"]):18}  '
          f'{str(row["matched_rule"] or "—")}')

# 4. Verify all four scenarios present
decisions = {r['decision'] for r in recent['actions']}
statuses  = {r['execution_status'] for r in recent['actions']}

print()
assert recent['count'] == 4, f'Expected 4 actions, got {recent["count"]}'
assert 'BLOCK'         in decisions, 'BLOCK missing from recent actions'
assert 'LOG_AND_ALLOW' in decisions, 'LOG_AND_ALLOW missing from recent actions'
assert 'REQUIRE_HITL'  in decisions, 'REQUIRE_HITL missing from recent actions'
assert 'EXECUTED'      in statuses,  'EXECUTED missing from recent actions'
assert 'NOT_EXECUTED'  in statuses,  'NOT_EXECUTED missing from recent actions'
print('All 4 action types confirmed in Recent Actions. PASS')

# 5. Dashboard stats
print()
stats = get('/api/v1/dashboard/stats')
print('=== Dashboard Stats ===')
print(json.dumps(stats, indent=2))
assert stats['total_actions'] == 4
assert stats['blocked'] >= 1
assert stats['allowed'] >= 2   # delete 5 + confidential read + approved hitl
print('Stats consistent with actions. PASS')

print()
print('=== PROOF COMPLETE — Recent Actions bug is fixed ===')
print('The frontend fetchAudit() now calls GET /api/v1/agent/actions')
print('which reads from agent_actions (populated by ALL Phase 3/5 paths).')
