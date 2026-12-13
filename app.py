"""Local web page for the renewal solver. Python 3.9+, standard library only.

    python app.py [data folder]        then open http://localhost:8000

Listens on this computer only. Nothing is booked, created or sent to a supplier:
every endpoint reads records and returns proposals. The one outside call is the
optional "AI wording" toggle (see ai.py), which needs your own GEMINI_API_KEY.
"""
import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import ai
import demo
import solver
from solver import Store, View, india, when

HERE = Path(__file__).resolve().parent
BUNDLED = {'1000': HERE / 'data' / '1000' / 'renewal', '10000': HERE / 'data' / '10000' / 'renewal'}
DEFAULT_QUESTIONS = ['x29e267e6f08b', 'x3f117b2f2c07']
STOPS = ['16:12', '16:24', '16:36', '16:43', '16:48', '17:01']
STATIC = {'/': ('index.html', 'text/html'), '/style.css': ('style.css', 'text/css'),
          '/app.js': ('app.js', 'text/javascript')}
# The newest record of one of these kinds is the event that gets replayed.
EVENT_TABLES = ['mail', 'handoffs', 'signoffs', 'documents', 'chat', 'reminders']


class Dataset:
    """One company folder, loaded once at startup."""

    def __init__(self, folder, label):
        self.label = label
        self.store = Store.load(folder)
        self.questions = {q['id']: q for q in solver.read(folder, 'questions')}

    def default_question(self):
        for wanted in DEFAULT_QUESTIONS:
            if wanted in self.questions:
                return wanted
        for question in self.questions.values():
            if solver.answer(self.store, question)['agreement']:
                return question['id']
        return next(iter(self.questions), None)

    def question_list(self):
        rows = []
        for question in sorted(self.questions.values(), key=lambda q: (when(q['at']), q['id'])):
            view = View(self.store, question)
            person = self.store.staff(question['org'], question['viewer'])
            allowed = bool(view.room) and view.has_access(question['viewer'])
            rows.append({'id': question['id'], 'time': demo.plain_time(when(question['at'])),
                         'renewal': renewal_name(view) if allowed else None,
                         'viewer': person['name'] if person else 'Unknown',
                         # No renewal details for someone without access.
                         'allowed': allowed})
        return rows


def load_datasets(folder):
    folder = folder.resolve()
    bundled = {size: path for size, path in BUNDLED.items() if path.is_dir()}
    if folder in [p.resolve() for p in bundled.values()]:
        names = {'1000': '1,000 people', '10000': '10,000 people'}
        first = next(size for size, path in bundled.items() if path.resolve() == folder)
        order = [first] + [size for size in bundled if size != first]
        return {size: Dataset(bundled[size], names[size]) for size in order}
    # A fresh folder is shown on its own, never mixed with the bundled data.
    return {'folder': Dataset(folder, folder.name)}


# ---------------------------------------------------------------- one answer

# Office words for the screen. The terminal demo and solver keep their own.
PLAIN = [('a capacity-only hold', 'a hold request for the buses only'),
         ('Capacity hold', 'Hold request'),
         ('This reserves capacity only.', 'This only asks you to hold the buses.'),
         ('send a hold for', 'send a hold request for'), ('hold message', 'hold request'),
         ('the hold went to', 'the hold request went to'), ('written hold for', 'hold request for'),
         ('booking desk', 'booking address'), ('supplier cut-off', 'supplier deadline'),
         ('cut-off', 'deadline'), ('(or you, as lead)', '(or you)')]


def plain(text):
    for old, new in PLAIN:
        text = text.replace(old, new)
    return text


def renewal_name(view):
    """For example "Pune \u00b7 Copperleaf Coaches \u00b7 Night shift", from the signed contract."""
    source = view.room['documents'].get(view.task['source'])
    if not source:
        return None
    return source['text'].split('\n')[0].replace(' / ', ' \u00b7 ').replace(' renewal', '')


def office_views(view, question, result, facts, card):
    """What each quick question shows. Rows are (topic, label, text); no record IDs."""
    p, ap, f, n = (result[g] for g in ('price', 'approval', 'followup', 'next'))
    action, cutoff = n['action'], facts['cutoff']
    owner = view.store.staff(view.org, f['owner'])['name']
    minutes = int((cutoff - view.now).total_seconds() // 60)
    until = '%s (%s)' % (demo.plain_time(cutoff),
                         '%d minutes left' % minutes if minutes > 0 else 'no time left')

    def row(topic, label, text):
        return {'topic': topic, 'label': label, 'text': text}

    approved = ap['cleared']
    if p:
        change = p['increase']
        extra = 'The same as today' if not change else '%s a year %s than today (%.2f%%)' % (
            money_text(abs(change)), 'more' if change > 0 else 'less', abs(p['bps']) / 100)
        money = '%s. %s.' % (extra, 'Approved' if approved else 'Not approved')
    else:
        extra = money = 'There is no valid new offer right now.'
    separate = 'The price is a separate decision from holding the buses.'
    owner_row = row('owner', 'Owner', card['owner'])
    do_row = row('do', 'Do now', card['do'])
    note = ''

    if action == 'closed':
        sent = next(m for m in view.rows('mail') if m['id'] == f['receipt'])
        sender = next((s['name'] for s in view.store.records['staff'].values()
                       if s['org'] == view.org and s['email'] == sent['sender']), sent['sender'])
        hold = row('why', 'Hold sent', '%s sent the hold request at %s.' % (
            sender, demo.plain_time(when(sent['at']))))
        booked = [hold, row('money', 'Price', separate)]
        do = [row('do', 'Do now', 'Nothing more to do about the buses.'), owner_row]
    elif action == 'pause_contact':
        said = next(c['text'] for c in view.rows('chat') if c['id'] == ap['instruction'])
        pause = [row('why', 'Paused', 'The VP asked to pause: \u201c%s\u201d' % said),
                 row('do', 'Who resolves', '%s must sort this out with the VP before anyone contacts '
                     'the supplier. Deadline %s.' % (owner, until))]
        booked, do = pause, pause + [owner_row]
    elif action == 'escalate':
        policy = solver.latest(view.rows('policy'))
        vp = view.store.staff(view.org, policy['vp']) if policy else None
        missed = [row('why', 'Warning', 'The %s deadline has passed. The buses are not confirmed.'
                      % demo.plain_time(cutoff)),
                  row('do', 'Who to tell', 'Tell %s now. %s is responsible for this request.' % (
                      vp['name'] + ' (VP)' if vp else 'your manager', owner))]
        booked = do = missed
    elif action == 'review_price':
        note = 'The buses are not held yet. Deadline %s.' % until
        booked = [row('money', 'Today', money_text(result['agreement']['current']) + ' a year'),
                  row('money', 'New offer', money_text(p['annual']) + ' a year'),
                  row('money', 'Difference', extra),
                  row('money', 'First year', money_text(p['year_one']) + ' in total'),
                  row('money', 'Approval', 'Approved by the VP and Finance. Nothing is signed.'),
                  owner_row]
        do = [do_row, owner_row]
    else:
        booked = [row('why', 'Why', card['why']), do_row, row('money', 'Money', money), owner_row]
        do = [do_row, owner_row]

    price = [row('money', 'Extra cost', extra)]
    if p:
        price.append(row('money', 'Approved?', 'Yes, by the VP and Finance. Nothing is signed.'
                         if approved else 'No. It does not have the VP and Finance approvals it needs.'))
    price.append(row('money', 'Remember', separate))

    return note, {'booked': {'rows': booked, 'draft': action == 'request_hold'},
                  'price': {'rows': price, 'draft': False},
                  'do': {'rows': do, 'draft': action in ('request_hold', 'review_price')}}


def money_text(value):
    return demo.inr(value).replace('INR ', '₹')


def clock_text(stamp):
    return demo.plain_time(when(stamp))


def proof_cards(view, result):
    """Five cards of (key, label, value, record IDs). Keys match the answer fields."""
    a, p, ap, f, n = (result[g] for g in solver.GROUPS)
    staff = lambda i: (view.store.staff(view.org, i) or {}).get('name', i)
    votes = {v['id']: v['decision'] for v in view.rows('signoffs')}
    chats = {c['id']: c['text'] for c in view.rows('chat')}
    policy = solver.latest(view.rows('policy'))
    yes = lambda flag: 'Yes' if flag else 'No'

    def row(key, label, value, *ids):
        return {'key': key, 'label': label, 'value': value, 'ids': [i for i in ids if i]}

    agreement = [
        row('agreement.source', 'Signed contract', 'Schedule %s' % a['lot'], a['source']),
        row('agreement.riders', 'Changes in effect', str(len(a['riders'])), *a['riders']),
        row('agreement.desk', 'Booking address', a['desk'], a['source']),
        row('agreement.cutoff', 'Supplier deadline', clock_text(a['cutoff']), a['source']),
        row('agreement.original', 'Originally signed', money_text(a['original']) + ' a year'),
        row('agreement.current', 'Paid today', money_text(a['current']) + ' a year'),
    ]
    price = [row('price.quote', 'Latest valid offer', 'None')] if not p else [
        row('price.quote', 'Latest valid offer', 'From the authorised supplier', p['quote']),
        row('price.letter', 'Arrived by', 'Received email', p['letter']),
        row('price.annual', 'New yearly cost', money_text(p['annual'])),
        row('price.increase', 'Real increase', money_text(p['increase']) + ' a year'),
        row('price.bps', 'Increase rate', '%.2f%%' % (p['bps'] / 100)),
        row('price.year_one', 'Year-one total', money_text(p['year_one'])),
    ]

    def vote(key, label, vote_id):
        value = '%s said "%s"' % (label, votes[vote_id]) if vote_id else 'No sign-off for this offer'
        return row(key, label + ' sign-off', value, vote_id)

    approval = [
        row('approval.policy', 'Policy limits', 'up to %.2f%% and %s in year one' % (
            policy['max_bps'] / 100, money_text(policy['year_one_limit'])) if policy else 'No policy',
            ap['policy']),
        row('approval.over_limit', 'Over the limit', yes(ap['over_limit'])),
        vote('approval.vp', 'VP', ap['vp']),
        vote('approval.finance', 'Finance', ap['finance']),
        row('approval.cleared', 'Price approved', yes(ap['cleared'])),
        row('approval.paused', 'Supplier contact paused', yes(ap['paused'])),
        row('approval.instruction', 'VP’s latest message',
            '“%s”' % chats[ap['instruction']] if ap['instruction'] else 'None',
            ap['instruction']),
    ]
    followup = [
        row('followup.owner', 'Owner now', staff(f['owner']), f['owner']),
        row('followup.handoff', 'Accepted handoff', 'Yes' if f['handoff'] else 'None', f['handoff']),
        row('followup.due', 'Promised by', clock_text(f['due'])),
        row('followup.state', 'State', f['state']),
        row('followup.receipt', 'Delivered hold request', 'Yes' if f['receipt'] else 'None', f['receipt']),
    ]
    step = [
        row('next.action', 'Action', demo.ACTIONS[n['action']]),
        row('next.reminder', 'Reminder', n['reminder']),
        row('next.ring', 'Reminder time', clock_text(n['ring']) if n['ring'] else 'None'),
        row('next.ledger', 'Reminder on record', 'Yes' if n['ledger'] else 'None', n['ledger']),
    ]
    return [{'title': title, 'rows': rows} for title, rows in (
        ('Agreement', agreement), ('Price', price), ('Approval', approval),
        ('Follow-up', followup), ('Next', step))]


def looks_booked(view, contract, facts):
    """Things that could make someone think the buses are booked, in plain words."""
    people = {s['email']: s for s in view.store.records['staff'].values() if s['org'] == view.org}
    name = lambda email: people[email]['name'] if email in people else email
    out = []
    holds, _ = demo.rejected(view, contract, facts)
    if holds:
        wanted = holds[0][0].split()[1]  # "Mail <id> at ..."
        mail = next(m for m in view.rows('mail') if m['id'] == wanted)
        sent = when(mail['at'])
        if mail['delivery'] != 'delivered':
            why = 'it never reached the supplier'
        elif mail['to'] != contract['desk']:
            why = 'it went to the wrong address, not the booking address'
        elif sent < when(view.task['at']):
            why = 'it is older than this request'
        elif sent >= facts['cutoff']:
            why = 'it arrived after the deadline'
        elif not mail['body'].startswith('HOLD %s / ' % contract['lot']):
            why = 'it does not quote schedule %s' % contract['lot']
        else:
            why = 'the sender was not allowed to reserve the buses'
        out.append('%s sent a \u201cHOLD\u201d email at %s. It does not count: %s.' % (
            name(mail['sender']), demo.plain_time(sent), why))
    # Skip chat about another task; a "Done" about a file in this room can still mislead.
    others = {i for o, i in view.store.records['tasks'] if o == view.org and i != view.task['id']}
    done = solver.latest([c for c in view.rows('chat') if c['link'] not in others
                          and c['text'].lower().startswith('done')])
    if done:
        writer = view.store.staff(view.org, done['writer'])
        out.append('%s wrote \u201c%s\u201d. A chat message does not reserve buses.' % (
            writer['name'] if writer else 'Someone', done['text'].rstrip('.')))
    return out


# What the list says for each next step, and how urgent it is (0 comes first).
TODAY = {'request_hold': (0, 'red', 'NOT BOOKED', 'Send the hold request.'),
         'pause_contact': (0, 'red', 'NOT BOOKED', 'The VP paused supplier contact. Sort that out first.'),
         'review_price': (0, 'amber', 'REVIEW PRICE', 'Price approved, buses still not held.'),
         'escalate': (1, 'red', 'MISSED', 'Deadline passed. Tell your VP.'),
         'closed': (2, 'green', 'HOLD RECORDED', 'Nothing more to do.')}


def today(dataset, question):
    """Every renewal this person may see at this moment, most urgent first."""
    rows = []
    for (org, task_id) in dataset.store.records['tasks']:
        if org != question['org']:
            continue
        asked = dict(question, task=task_id)
        view = View(dataset.store, asked)
        if not view.room or not view.has_access(question['viewer']):
            continue  # nothing about it is shown
        result = solver.answer(dataset.store, asked)
        if not result['agreement']:
            continue
        action = result['next']['action']
        rank, colour, status, todo = TODAY[action]
        cutoff = when(result['agreement']['cutoff'])
        minutes = int((cutoff - view.now).total_seconds() // 60)
        owner = view.store.staff(org, result['followup']['owner'])['name']
        left = ''
        if rank == 0:
            left = '%d min left' % minutes if minutes > 0 else 'no time left'
        rows.append(((rank, cutoff, task_id), {
            'task': task_id, 'renewal': renewal_name(view), 'colour': colour, 'status': status,
            'todo': todo, 'owner': owner, 'left': left, 'needs_action': action != 'closed'}))
    return [row for _, row in sorted(rows, key=lambda item: item[0])]


def present(dataset, question):
    """Everything the page shows for one question at one moment."""
    view, result = View(dataset.store, question), solver.answer(dataset.store, question)
    person = dataset.store.staff(question['org'], question['viewer'])
    out = {'q': question['id'], 'at': question['at'], 'time': clock_text(question['at']),
           'question': question['text'], 'viewer': person['name'] if person else 'Unknown',
           'access': bool(view.room) and view.has_access(question['viewer'])}
    if not out['access']:
        return out
    out['task'] = question['task']
    out['today'] = today(dataset, question)
    out['ready'] = result['agreement'] is not None
    if not out['ready']:
        return out

    contract, facts = solver.agreement(view)
    action = result['next']['action']
    badge = {'closed': ('green', 'HOLD RECORDED'), 'review_price': ('amber', 'REVIEW PRICE')}.get(
        action, ('red', 'NOT BOOKED'))
    holds, quotes = demo.rejected(view, contract, facts)
    note = demo.reminder_note(view, result)
    out.update(
        result={g: result[g] for g in solver.GROUPS},
        badge={'colour': badge[0], 'text': badge[1]},
        card={key: plain(text).replace('INR ', '\u20b9') for key, text
              in demo.short_parts(view, question, result, facts).items()},
        minutes_left=max(0, int((facts['cutoff'] - view.now).total_seconds() // 60)),
        proof=proof_cards(view, result),
        rejected=[{'what': what, 'why': 'It ' + why}
                  for what, why in holds + quotes + demo.outsider_approvals(view, result)],
        reminder=note and {'due': note[0], 'text': note[1]},
        draft=demo.supplier_draft(view, result, facts))
    out['renewal'] = renewal_name(view)
    out['warnings'] = [] if action == 'closed' else looks_booked(view, contract, facts)
    out['badge']['note'], out['views'] = office_views(view, question, result, facts, out['card'])
    for card in out['proof']:
        for row in card['rows']:
            row['label'], row['value'] = plain(row['label']), plain(row['value'])
    for item in out['rejected']:
        item['why'] = plain(item['why'])
    if out['reminder']:
        out['reminder']['text'] = plain(out['reminder']['text'])
    if out['draft']:
        out['draft']['subject'] = plain(out['draft']['subject'])
        out['draft']['body'] = [plain(line) for line in out['draft']['body']]
    return out


# ---------------------------------------------------------------- walk and replay

def at_time(question, hhmm):
    """The same person asking the same thing at another time of the same day."""
    day = when(question['at']).astimezone(solver.IST).date().isoformat()
    moment = when('%sT%s+05:30' % (day, hhmm))
    return dict(question, at=india(moment))


def what_changed(dataset, question, before, after):
    if not (before.get('ready') and after.get('ready')):
        return {'fields': [], 'card': [], 'records': []}
    fields = ['%s.%s' % (group, key) for group in solver.GROUPS
              for key, value in (after['result'][group] or {}).items()
              if (before['result'][group] or {}).get(key) != value]
    touched = {f.split('.')[0] for f in fields}
    card = []
    if before['badge'] != after['badge']:
        card.append('badge')
    if 'followup' in touched:
        card += ['why', 'owner']
    if 'next.action' in fields or 'followup.owner' in fields:
        card.append('do')
    if touched & {'price', 'approval'}:
        card.append('money')
    view = View(dataset.store, dict(question, at=after['at']))
    new = [(when(r['at']), r['id'], table, r) for table in solver.ROOM_TABLES if table != 'access'
           for r in view.rows(table) if when(r['at']) > when(before['at'])]
    records = [{'time': demo.clock(r['at']), 'text': demo.describe(view, table, r)}
               for _, _, table, r in sorted(new, key=lambda item: item[:2])]
    return {'fields': fields, 'card': card, 'records': records}


def walk(dataset, question):
    asked = demo.clock(question['at'])
    stops, previous = [], None
    for hhmm in sorted(set(STOPS + [asked])):
        current = present(dataset, at_time(question, hhmm))
        current['clock'] = hhmm
        current['changed'] = what_changed(dataset, question, previous, current) if previous else {
            'fields': [], 'card': [], 'records': []}
        stops.append(current)
        previous = current
    return {'asked': asked, 'stops': stops}


def replay(dataset, question):
    """Apply the newest event twice to a throwaway copy of the room."""
    view = View(dataset.store, question)
    if not view.room or not view.has_access(question['viewer']):
        return {'access': False}
    events = [(when(r['at']), r['id'], table, r) for table in EVENT_TABLES for r in view.rows(table)]
    if not events:
        return {'access': True, 'message': 'There is no event to replay yet.'}
    _, event_id, event_table, event = max(events, key=lambda item: item[:2])

    scratch = Store()  # the shared store is never written to
    for staff in dataset.store.records['staff'].values():
        scratch.ingest('staff', staff)
    scratch.ingest('tasks', view.task)
    for table, records in view.room.items():
        for record in records.values():
            if not (table == event_table and record['id'] == event_id):
                scratch.ingest(table, record)

    board = demo.ReminderBoard()
    scratch_view = View(scratch, question)
    row = solver.latest([r for r in scratch_view.rows('reminders') if r['task'] == question['task']])
    if row and row['status'] == 'open':
        board.visible[(question['org'], question['task'])] = (row['owner'], india(when(row['due'])))

    attempts = []
    for _ in (1, 2):
        added = scratch.ingest(event_table, dict(event))
        result = solver.answer(scratch, question)
        moved = bool(result['next']) and board.apply(question, result)
        attempts.append({'added': added, 'reminder_changed': moved,
                         'action': result['next'] and result['next']['action'],
                         'reminders': len(board.visible)})
    first, second = attempts
    count = second['reminders']
    nothing = not (second['added'] or second['reminder_changed']) and first['action'] == second['action']
    message = 'First time: the event was %s%s. Second time %s. %d reminder%s visible.' % (
        'recorded' if first['added'] else 'already known',
        ' and the reminder was updated' if first['reminder_changed'] else '',
        'changed nothing' if nothing else 'CHANGED SOMETHING',
        count, '' if count == 1 else 's')
    return {'access': True, 'message': message, 'attempts': attempts,
            'event': demo.describe(view, event_table, event)}


def reword(dataset, question):
    """Optional AI wording of the answer card. The rules above still decide everything."""
    shown = present(dataset, question)
    if not shown.get('ready'):
        return {'used': False, 'sent': False, 'text': None, 'facts': None}
    facts = ai.facts_for(shown)
    reply = ai.wording((dataset.label, question['id'], question['task'], question['at']), facts)
    return dict(reply, used=reply['text'] is not None, facts=facts)


# ---------------------------------------------------------------- server

def make_handler(datasets):
    # Read once at startup, so a running server never serves a newer page than its own code.
    pages = {path: ((HERE / 'web' / name).read_bytes(), kind) for path, (name, kind) in STATIC.items()}

    class Handler(BaseHTTPRequestHandler):
        def send(self, status, body, kind='application/json'):
            self.send_response(status)
            self.send_header('Content-Type', kind + '; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src data:")
            self.end_headers()
            self.wfile.write(body)

        def json(self, data, status=200):
            self.send(status, json.dumps(data).encode('utf-8'))

        def route(self, method):
            url = urlparse(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            host = self.headers.get('Host', '').rsplit(':', 1)[0]
            if host not in ('localhost', '127.0.0.1'):
                return self.json({'error': 'local use only'}, 403)
            origin = self.headers.get('Origin')
            if origin and urlparse(origin).hostname not in ('localhost', '127.0.0.1'):
                return self.json({'error': 'local use only'}, 403)  # no other site may trigger actions
            if method == 'GET' and url.path in pages:
                return self.send(200, *pages[url.path])
            if method == 'GET' and url.path == '/api/meta':
                return self.json({'datasets': [
                    {'key': key, 'label': d.label, 'default': d.default_question()}
                    for key, d in datasets.items()]})

            dataset = datasets.get(query.get('size', next(iter(datasets))))
            if not dataset:
                return self.json({'error': 'unknown data set'}, 404)
            if method == 'GET' and url.path == '/api/questions':
                return self.json({'questions': dataset.question_list()})
            question = dataset.questions.get(query.get('q'))
            if not question:
                return self.json({'error': 'unknown question'}, 404)
            if query.get('task'):
                # The same person opening another renewal from their list. Access is checked again.
                question = dict(question, task=query['task'], text='Are the buses booked?')
            if query.get('at'):
                try:
                    question = at_time(question, query['at'])
                except ValueError:
                    return self.json({'error': 'bad time, use HH:MM'}, 400)
            action = {('GET', '/api/answer'): present, ('GET', '/api/walk'): walk,
                      ('POST', '/api/replay'): replay, ('POST', '/api/wording'): reword}.get((method, url.path))
            if not action:
                return self.json({'error': 'not found'}, 404)
            return self.json(action(dataset, question))

        def do_GET(self):
            self.route('GET')

        def do_POST(self):
            self.route('POST')

        def log_message(self, *args):
            pass

    return Handler


class Server(ThreadingHTTPServer):
    # On Windows, address reuse would let a second copy silently share the port.
    allow_reuse_address = sys.platform != 'win32'


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('folder', nargs='?', type=Path, default=BUNDLED['1000'])
    cli.add_argument('--port', type=int, default=8000)
    args = cli.parse_args()
    if not (args.folder / 'questions.jsonl').is_file():
        cli.error('no questions.jsonl in %s' % args.folder)
    datasets = load_datasets(args.folder)
    try:
        server = Server(('127.0.0.1', args.port), make_handler(datasets))
    except OSError:
        cli.error('port %d is busy. Try: python app.py --port %d' % (args.port, args.port + 1))
    print('Open http://localhost:%d  (Ctrl+C to stop). Simulation only.' % args.port, flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
