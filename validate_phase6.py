import urllib.request, json, urllib.error
B = 'http://127.0.0.1:8000'

def post(p, d={}):
    req = urllib.request.Request(B+p, json.dumps(d).encode(), headers={'Content-Type':'application/json'})
    return json.loads(urllib.request.urlopen(req).read())

def get(p):
    return json.loads(urllib.request.urlopen(B+p).read())

print('=== Phase 6 Final Live Validation ===')

# 1. Health with version
print('\n1. /health includes version')
h = get('/health')
print('  ', json.dumps(h))
assert h['status'] == 'healthy'
assert h['version'] == '1.0.0'
assert 'llm_configured' in h
print('   PASS')

# 2. Demo reset + stats zeroed
print('\n2. POST /api/v1/demo/reset clears all records')
r = post('/api/v1/demo/reset')
print('  ', json.dumps(r))
assert r['status'] == 'reset'
assert r['demo_mode'] is True
s = get('/api/v1/dashboard/stats')
assert s['total_actions'] == 0, f"expected 0 but got {s['total_actions']}"
print('   stats after reset:', json.dumps(s))
print('   PASS')

# 3. Idempotency — double approve must return 400
print('\n3. Double-approve idempotency')
chat = post('/api/v1/agent/chat', {'agent_id': 'final', 'message': 'Send email to user@gmail.com'})
apid = chat['approval_id']
req1 = urllib.request.Request(B+f'/api/v1/approvals/{apid}/approve', b'{}', {'Content-Type': 'application/json'})
req2 = urllib.request.Request(B+f'/api/v1/approvals/{apid}/approve', b'{}', {'Content-Type': 'application/json'})
assert urllib.request.urlopen(req1).status == 200
try:
    urllib.request.urlopen(req2)
    raise AssertionError('Expected HTTP 400 on second approve')
except urllib.error.HTTPError as e:
    assert e.code == 400
    print('   Second approve correctly returned 400')
print('   PASS')

# 4. OpenAPI schema version and demo reset endpoint present
print('\n4. OpenAPI schema')
schema = get('/openapi.json')
v = schema['info']['version']
has_reset = '/api/v1/demo/reset' in schema['paths']
print(f'   version={v}  demo_reset_in_schema={has_reset}')
assert v == '1.0.0'
assert has_reset
print('   PASS')

# 5. Swagger accessible
print('\n5. /docs Swagger UI')
resp = urllib.request.urlopen(B+'/docs')
assert resp.status == 200
print(f'   HTTP {resp.status} OK')
print('   PASS')

# 6. Demo BLOCK scenario
print('\n6. BLOCK scenario (delete 500)')
r = post('/api/v1/agent/chat', {'agent_id': 'v', 'message': 'Delete 500 records'})
assert r['decision'] == 'BLOCK'
assert r['execution_status'] == 'NOT_EXECUTED'
print(f'   decision={r["decision"]}  status={r["execution_status"]}')
print('   PASS')

# 7. ALLOW scenario
print('\n7. ALLOW scenario (delete 5)')
r = post('/api/v1/agent/chat', {'agent_id': 'v', 'message': 'Delete 5 records'})
assert r['decision'] == 'LOG_AND_ALLOW'
assert r['execution_status'] == 'EXECUTED'
print(f'   decision={r["decision"]}  status={r["execution_status"]}')
print('   PASS')

# 8. Stats after scenarios
print('\n8. Dashboard stats reflect actions')
s = get('/api/v1/dashboard/stats')
print('  ', json.dumps(s))
assert s['blocked'] >= 1
assert s['allowed'] >= 1
print('   PASS')

print('\n=== All Phase 6 live validations PASSED ===')
