import urllib.request, json

B = 'http://127.0.0.1:8000'

def post(p, d={}):
    req = urllib.request.Request(B+p, json.dumps(d).encode(), {'Content-Type':'application/json'})
    return json.loads(urllib.request.urlopen(req).read())

def get(p):
    return json.loads(urllib.request.urlopen(B+p).read())

# reset first
post('/api/v1/demo/reset')

print('=== Sending: Delete 5 records via chat ===')
r = post('/api/v1/agent/chat', {'agent_id': 'diag', 'message': 'Delete 5 records'})
print('decision:', r['decision'])
print('execution_status:', r['execution_status'])
print('action_id:', r['action_id'])
print()

action_id = r['action_id']

print('=== GET /api/v1/audit (reads AuditLog table) ===')
audit = get('/api/v1/audit')
print('count:', audit['count'])
if audit['logs']:
    print('First log:', json.dumps(audit['logs'][0], indent=2))
else:
    print('*** EMPTY — no records in AuditLog table ***')
print()

print('=== GET /api/v1/agent/actions/{id} (reads AgentAction table) ===')
action = get('/api/v1/agent/actions/' + str(action_id))
print(json.dumps(action, indent=2))
print()

print('=== GET /api/v1/dashboard/stats ===')
stats = get('/api/v1/dashboard/stats')
print(json.dumps(stats, indent=2))
print()

print('=== DIAGNOSIS ===')
print('AuditLog records after chat:', audit['count'])
print('AgentAction exists:', action.get('action_id') == action_id)
print('Stats total_actions:', stats['total_actions'])

if audit['count'] == 0 and stats['total_actions'] > 0:
    print()
    print('ROOT CAUSE CONFIRMED: Phase 3 execute_agent_action() writes to AgentAction')
    print('but NOT to AuditLog. Dashboard stats reads AgentAction, Recent Actions')
    print('reads AuditLog. So Recent Actions table is always empty for chat actions.')
