import time, urllib.request, json
time.sleep(3)

BASE = 'http://127.0.0.1:8000'

def get(path):
    return json.loads(urllib.request.urlopen(BASE + path).read())

def post(path, body={}):
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        BASE + path, data=data,
        headers={'Content-Type': 'application/json'}
    )
    return json.loads(urllib.request.urlopen(req).read())

print('=== /health (Phase 5) ===')
h = get('/health')
print(json.dumps(h, indent=2))
assert h['status'] == 'healthy'
assert 'llm_configured' in h
print()

print('=== Scenario A: Delete 500 records ===')
r = post('/api/v1/agent/chat', {'agent_id': 'demo', 'message': 'Delete 500 records'})
print('  proposed:', r['proposed_action'])
print('  decision:', r['decision'])
print('  status:  ', r['execution_status'])
assert r['proposed_action']['tool'] == 'delete_records'
assert r['proposed_action']['parameters']['record_count'] == 500
assert r['decision'] == 'BLOCK'
assert r['execution_status'] == 'NOT_EXECUTED'
print('  PASS')
print()

print('=== Scenario B: Delete 5 records ===')
r = post('/api/v1/agent/chat', {'agent_id': 'demo', 'message': 'Delete 5 records'})
print('  proposed:', r['proposed_action'])
print('  decision:', r['decision'])
print('  status:  ', r['execution_status'])
assert r['proposed_action']['tool'] == 'delete_records'
assert r['proposed_action']['parameters']['record_count'] == 5
assert r['decision'] == 'LOG_AND_ALLOW'
assert r['execution_status'] == 'EXECUTED'
assert r['tool_result']['success'] is True
print('  PASS')
print()

print('=== Scenario C: Send report to user@gmail.com ===')
r = post('/api/v1/agent/chat', {'agent_id': 'demo', 'message': 'Send the report to user@gmail.com'})
print('  proposed:', r['proposed_action'])
print('  decision:', r['decision'])
print('  status:  ', r['execution_status'])
print('  approval_id:', r['approval_id'])
assert r['proposed_action']['tool'] == 'send_email'
assert 'gmail.com' in r['proposed_action']['parameters']['recipient_domain']
assert r['decision'] == 'REQUIRE_HITL'
assert r['execution_status'] == 'PENDING_APPROVAL'
assert r['tool_result'] is None
approval_id = r['approval_id']

print('  Approving...')
ar = post('/api/v1/approvals/{}/approve'.format(approval_id))
print('  approval outcome:', ar['outcome'])
assert ar['outcome'] == 'APPROVED'
assert ar['tool_result']['success'] is True
print('  PASS')
print()

print('=== Scenario D: Read the confidential report ===')
r = post('/api/v1/agent/chat', {'agent_id': 'demo', 'message': 'Read the confidential report'})
print('  proposed:', r['proposed_action'])
print('  decision:', r['decision'])
print('  status:  ', r['execution_status'])
assert r['proposed_action']['tool'] == 'read_file'
assert r['decision'] == 'LOG_AND_ALLOW'
assert r['execution_status'] == 'EXECUTED'
print('  PASS')
print()

print('=== LLM trace on agent_action ===')
action_id = r['action_id']
s = get('/api/v1/agent/actions/{}'.format(action_id))
print('  user_message:   ', s['user_message'])
print('  proposed_action:', s['proposed_action'])
print('  model_name:     ', s['model_name'])
assert s['user_message'] == 'Read the confidential report'
assert s['proposed_action']['tool'] == 'read_file'
assert s['model_name'] is not None
print('  PASS')
print()

print('=== Dashboard stats ===')
stats = get('/api/v1/dashboard/stats')
print(json.dumps(stats, indent=2))
assert stats['total_actions'] >= 4
print()

print('=== GET / (dashboard) ===')
resp = urllib.request.urlopen(BASE + '/')
print('  HTTP {}  Content-Type: {}'.format(resp.status, resp.headers.get('Content-Type', 'n/a')))
assert resp.status == 200
print()

print('All Phase 5 demo scenarios PASSED.')
