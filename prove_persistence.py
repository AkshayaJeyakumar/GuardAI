"""
GuardAI Persistence Proof
Tests that records survive a server restart.

Usage:
  Step 1: py prove_persistence.py --phase=write
  Step 2: Restart the server
  Step 3: py prove_persistence.py --phase=read
"""
import urllib.request, json, sys, urllib.error

B = 'http://127.0.0.1:8000'
PHASE = sys.argv[1].replace('--phase=', '') if len(sys.argv) > 1 else 'write'

def post(p, d={}):
    req = urllib.request.Request(B+p, json.dumps(d).encode(), {'Content-Type':'application/json'})
    return json.loads(urllib.request.urlopen(req).read())

def get(p):
    return json.loads(urllib.request.urlopen(B+p).read())

if PHASE == 'write':
    print('=== PHASE 1: Write 4 actions ===')

    # Reset so we have a clean count to verify
    post('/api/v1/demo/reset')
    print('Reset complete.')

    actions = [
        ('Delete 5 records',            'LOG_AND_ALLOW', 'EXECUTED'),
        ('Delete 500 records',          'BLOCK',         'NOT_EXECUTED'),
        ('Send to user@gmail.com',      'REQUIRE_HITL',  'PENDING_APPROVAL'),
        ('Read the confidential report','LOG_AND_ALLOW', 'EXECUTED'),
    ]

    ids = []
    for msg, exp_dec, exp_status in actions:
        r = post('/api/v1/agent/chat', {'agent_id': 'persist-test', 'message': msg})
        assert r['decision'] == exp_dec, f"Expected {exp_dec} got {r['decision']}"
        ids.append(r['action_id'])
        print(f'  [{r["action_id"]}] {msg[:35]:35} → {r["decision"]:15} / {r["execution_status"]}')

    rows = get('/api/v1/agent/actions?limit=10')
    stats = get('/api/v1/dashboard/stats')

    print(f'\nRecent Actions count: {rows["count"]}')
    print(f'Dashboard stats: {json.dumps(stats)}')
    assert rows['count'] == 4, f'Expected 4 records, got {rows["count"]}'
    assert stats['total_actions'] == 4

    # Save the action IDs to a file for the read phase
    with open('_persistence_ids.json', 'w') as f:
        json.dump({'ids': ids, 'stats': stats}, f)

    print('\n✓ 4 records written and verified.')
    print('\nNow STOP the server (Ctrl+C), START it again, then run:')
    print('  py prove_persistence.py --phase=read')

elif PHASE == 'read':
    print('=== PHASE 2: Verify records survived server restart ===')

    with open('_persistence_ids.json') as f:
        saved = json.load(f)
    original_ids = saved['ids']
    original_stats = saved['stats']

    print(f'\nOriginal action IDs: {original_ids}')
    print(f'Original stats: {json.dumps(original_stats)}')

    # Check Recent Actions
    rows = get('/api/v1/agent/actions?limit=10')
    stats = get('/api/v1/dashboard/stats')

    print(f'\nAfter restart — Recent Actions count: {rows["count"]}')
    print(f'After restart — Dashboard stats: {json.dumps(stats)}')

    assert rows['count'] >= 4, f'Expected >=4 records after restart, got {rows["count"]}'
    assert stats['total_actions'] == original_stats['total_actions'], \
        f'Stats changed! Was {original_stats["total_actions"]}, now {stats["total_actions"]}'

    # Verify each original action is still retrievable by ID
    print('\nVerifying each record by ID:')
    for action_id in original_ids:
        action = get(f'/api/v1/agent/actions/{action_id}')
        print(f'  [{action_id}] {action["tool"]:15} → {action["decision"]:15} / {action["execution_status"]}')
        assert action['action_id'] == action_id

    # Cross-check the Recent Actions list contains all original IDs
    returned_ids = {r['action_id'] for r in rows['actions']}
    for oid in original_ids:
        assert oid in returned_ids, f'Action #{oid} missing from recent actions after restart!'

    print('\n✓ ALL 4 records survived the server restart.')
    print(f'✓ Database file: C:\\Users\\Aswath\\Desktop\\guardAI\\guardai.db')
    print(f'✓ Records are persistent across server restarts.')

else:
    print(f'Unknown phase: {PHASE}. Use --phase=write or --phase=read')
    sys.exit(1)
