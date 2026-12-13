"""Approved trigger management. Capabilities travel only on sandbox stdin."""
import json


def execute(uid, args, store, sandbox, cfg):
    engine = cfg.get('_engine')
    broker = getattr(engine, 'triggers', None)
    if broker is None or not cfg.get('_live_trigger_chat'):
        return False, 'Use a live user chat with event intake enabled.'
    action = args.get('action')
    tid = args.get('id')
    if 'source' in args:
        if action != 'create':
            return False, 'Create a new task to change sources.'
        from server.storage.listeners import source_fields
        source_fields(args['source'])
    if action == 'list':
        return True, json.dumps(store.trigger_list(uid))
    if not cfg.get('_trigger_allowed'):
        return False, 'One-time approval required.'
    if action != 'create' and (type(tid) is not int or tid <= 0):
        return False, 'Provide the trigger ID.'
    if action == 'update':
        store.trigger_update(uid, tid, prompt=args.get('prompt'), active=args.get('active'))
        broker.wake(uid)
    elif action == 'delete':
        store.trigger_delete(uid, tid)
        sandbox.run(uid, f"rm -f /config/.trigger-{tid}")
        sandbox.run(uid, f"rm -f /config/.source-{tid} /config/.source-{tid}.next")
    elif action in ('create', 'rotate'):
        broker.listen(uid)
        if action == 'create':
            tid, cap = store.trigger_create(uid, args.get('prompt'))
        else:
            cap = store.trigger_rotate(uid, tid)
        try:
            result = sandbox.run(uid, f"umask 077 && rm -f /config/.trigger-{tid} && "
                                 f"cat > /config/.trigger-{tid}", stdin=cap)
            if result['rc']:
                raise OSError
            if 'source' in args:
                store.listener_add(uid, tid, args['source'])
        except Exception:  # noqa: BLE001 - never relay capability or sandbox output
            if action == 'create':
                store.trigger_delete(uid, tid)
                return False, 'Provisioning failed. Trigger removed.'
            return False, 'Old capability revoked. Retry rotation to provision this trigger.'
    else:
        return False, 'Unknown trigger action.'
    return True, json.dumps({'id': tid, 'action': action})
