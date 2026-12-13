"""Explain one answer in plain English. Simulation only: nothing is sent or created.

    python3 demo.py <folder> [question-id]           short answer, then the proof
    python3 demo.py <folder> [question-id] --short   short answer only
"""
import argparse
from datetime import timedelta
from pathlib import Path

import solver
from solver import Store, View, india, when

PILOT_QUESTION = 'x29e267e6f08b'
ACTIONS = {
    'closed': 'Nothing more to do about the buses. The temporary hold is recorded.',
    'escalate': 'The window was missed. Escalate internally. Do not say the buses are secured.',
    'pause_contact': 'Do not contact the supplier. Ask the owner to resolve the VP pause internally.',
    'review_price': 'Both approvals are in. A person reviews the figures. The buses are still NOT held.',
    'request_hold': 'Ask for a capacity-only hold now. Leave the price decision open.',
}


def clock(stamp):
    return when(stamp).astimezone(solver.IST).strftime('%H:%M')


def inr(value):
    """Indian digit grouping: 6342000 -> INR 63,42,000."""
    sign, digits = ('-' if value < 0 else ''), str(abs(value))
    head, tail = digits[:-3], digits[-3:]
    while len(head) > 2:
        head, tail = head[:-2], head[-2:] + ',' + tail
    return 'INR %s%s' % (sign, head + ',' + tail if head else tail)


def person(view, staff_id):
    found = view.store.staff(view.org, staff_id)
    return '%s (%s, %s)' % (found['name'], found['role'], staff_id) if found else staff_id


def plain_time(moment):
    return moment.astimezone(solver.IST).strftime('%I:%M %p').lstrip('0').lower()


def short_parts(view, question, result, facts):
    """Leena view as separate sentences: simple words, no record IDs."""
    a, p, ap, f, n = (result[g] for g in solver.GROUPS)
    owner = view.store.staff(view.org, f['owner'])['name']
    due, cutoff, action = when(f['due']), facts['cutoff'], n['action']
    minutes = int((cutoff - view.now).total_seconds() // 60)
    left = ('%d minute%s left' % (minutes, '' if minutes == 1 else 's')) if minutes > 0 else 'no time left'
    desk = '%s by %s (%s)' % (a['desk'], plain_time(cutoff), left)

    if f['receipt']:
        sent = next(m for m in view.rows('mail') if m['id'] == f['receipt'])
        verdict = 'YES, hold recorded.'
        why = 'A hold message reached the booking desk at %s, before the supplier deadline.' % (
            plain_time(when(sent['at'])))
    else:
        verdict = 'NO. The deadline has passed.' if action == 'escalate' else 'NO, not yet.'
        why = 'No valid hold message reached the supplier\'s booking desk%s.' % (
            ' in time' if action == 'escalate' else ' so far')

    asker = view.store.staff(view.org, question['viewer'])
    who = owner + (' (or you, as lead)' if asker['role'] == 'lead' and asker['id'] != f['owner'] else '')
    do = {
        'closed': 'Nothing more to send for the buses; the hold went to %s (deadline %s, %s).' % (
            a['desk'], plain_time(cutoff), left),
        'escalate': 'Tell your manager the window was missed, and do not say the buses are secured '
                    '(the deadline at %s was %s).' % (a['desk'], plain_time(cutoff)),
        'pause_contact': 'Do not contact the supplier yet; ask %s to clear the VP\'s pause before '
                         'anything goes to %s.' % (owner, desk),
    }.get(action, '%s should send a hold for the buses only, with no price agreed, to %s.' % (who, desk))

    if not p:
        money = 'There is no valid new offer right now.'
    else:
        change = p['increase']
        cost = ('the same as today' if not change else '%s a year %s than today (%.2f%%)' % (
            inr(abs(change)), 'more' if change > 0 else 'less', abs(p['bps']) / 100))
        money = 'The latest offer costs %s; it is %s.' % (
            cost, 'approved by the VP and Finance, but nothing is signed' if ap['cleared'] else 'NOT approved')

    if f['receipt']:
        deadline = 'promised by %s, %s' % (plain_time(due), 'kept' if f['state'] == 'kept' else 'sent late')
    elif view.now >= cutoff:
        deadline = 'promised by %s; the supplier deadline %s has passed' % (plain_time(due), plain_time(cutoff))
    else:
        deadline = 'promised by %s%s; supplier deadline %s' % (
            plain_time(due), ', now overdue' if f['state'] == 'overdue' else '', plain_time(cutoff))

    return {'verdict': verdict, 'why': why, 'do': do, 'money': money,
            'separate': 'Holding the buses and agreeing the price are separate decisions.',
            'owner': '%s, %s.' % (owner, deadline)}


def short_answer(view, question, result, facts):
    """At most 8 lines."""
    parts = short_parts(view, question, result, facts)
    print('Are the buses booked? ' + parts['verdict'])
    print('Why: ' + parts['why'])
    print('Do now: ' + parts['do'])
    print('Money: ' + parts['money'])
    print(parts['separate'])
    print('Owner: ' + parts['owner'])
    print('(Simulation: nothing has been sent or booked.)')


def explain(view, result):
    a, p, ap, f, n = (result[g] for g in solver.GROUPS)
    print('\nTHE BUSES')
    print('  Signed contract %s, lot %s. Changes in effect: %s.' % (
        a['source'], a['lot'], ', '.join(a['riders']) or 'none'))
    print('  A written HOLD must reach %s before %s IST.' % (a['desk'], clock(a['cutoff'])))
    if f['receipt']:
        print('  YES, held: message %s was delivered before the supplier cut-off (%s).' % (
            f['receipt'], 'within the promise' if f['state'] == 'kept' else 'later than promised'))
    else:
        print('  NOT held: no qualifying delivery exists yet (state: %s).' % f['state'])
    how = 'accepted handoff %s' % f['handoff'] if f['handoff'] else 'owner of task %s' % view.task['id']
    print('  Responsible now: %s, by %s. Promised by %s.' % (person(view, f['owner']), how, clock(f['due'])))

    print('\nWHAT MAY BE PAID (a separate decision)')
    print('  Originally signed: %s a year. Paid today: %s a year.' % (inr(a['original']), inr(a['current'])))
    if p:
        print('  Latest valid offer %s (arrived on mail %s): %s a year.' % (p['quote'], p['letter'], inr(p['annual'])))
        print('  Real increase %s a year, %.2f%%. Year one %s.' % (inr(p['increase']), p['bps'] / 100, inr(p['year_one'])))
    else:
        print('  No valid offer right now.')
    votes = {v['id']: v['decision'] for v in view.rows('signoffs')}
    said = lambda key: '%s says "%s"' % (key, votes[key]) if key else 'none yet'
    print('  Policy %s: over limit = %s. For this exact quote: VP sign-off %s; Finance sign-off %s.' % (
        ap['policy'], ap['over_limit'], said(ap['vp']), said(ap['finance'])))
    message = next((c['text'] for c in view.rows('chat') if c['id'] == ap['instruction']), None)
    print('  Price cleared: %s. Supplier contact paused: %s.' % (ap['cleared'], ap['paused']))
    if message:
        print('  VP\'s latest message on this task (%s): "%s"' % (ap['instruction'], message))

    print('\nDO NEXT: %s' % n['action'])
    print('  ' + ACTIONS[n['action']])
    print('  Reminder: %s%s. Ledger row: %s.' % (
        n['reminder'], ' at %s' % clock(n['ring']) if n['ring'] else '', n['ledger']))


def rejected(view, contract, facts):
    """Records that look like evidence but are not, most tempting first."""
    holds = []
    for mail in view.rows('mail'):
        why = solver.receipt_rejection(view, contract, facts, mail)
        if why and mail['body'].startswith('HOLD '):
            closeness = ((mail['delivery'] == 'delivered') + (mail['to'] == contract['desk'])
                         + mail['body'].startswith('HOLD %s / ' % contract['lot']))
            holds.append((closeness, when(mail['at']), mail['id'],
                          'Mail %s at %s, "%s"' % (mail['id'], clock(mail['at']), mail['body'].split('\n')[0]),
                          why))
    quotes = []
    for doc in view.rows('documents'):
        if doc['kind'] == 'quotation':
            why = solver.quote_rejection(view, contract, facts, doc)
            if why:
                quotes.append((when(doc['at']), doc['id'], 'Quote %s (r%s)' % (doc['id'], doc['revision']), why))
    return ([h[3:] for h in sorted(holds, reverse=True)],
            [q[2:] for q in sorted(quotes, reverse=True)])


def show_rejected(view, contract, facts):
    holds, quotes = rejected(view, contract, facts)
    print('\nREJECTED, THOUGH TEMPTING')
    if holds:
        print('  %s' % holds[0][0])
        print('    Why not: it %s.' % holds[0][1])
    for label, why in (holds[1:] + quotes)[:5]:
        print('  also: %s %s' % (label, why))
    if not holds and not quotes:
        print('  Nothing to reject at this time.')


def outsider_approvals(view, result):
    """Sign-offs on the current quote from people the policy does not name."""
    offer = result['price']
    policy = solver.latest(view.rows('policy'))
    if not offer or not policy:
        return []
    return [('Sign-off %s "%s" by %s' % (vote['id'], vote['decision'], person(view, vote['by'])),
             'does not count: the current policy %s does not name them' % policy['id'])
            for vote in view.rows('signoffs')
            if vote['quote'] == offer['quote'] and vote['by'] not in (policy['vp'], policy['finance'])]


def reminder_note(view, result):
    """The internal reminder as (already due, wording), or None."""
    a, f, n = result['agreement'], result['followup'], result['next']
    if not n['ring']:
        return None
    task = ('resolve the VP pause internally' if n['action'] == 'pause_contact'
            else 'get the written hold for %s to %s before %s' % (a['lot'], a['desk'], clock(a['cutoff'])))
    owner = view.store.staff(view.org, f['owner'])
    return when(n['ring']) <= view.now, 'To %s, for %s: %s.' % (owner['name'], clock(n['ring']), task)


def supplier_draft(view, result, facts):
    """A capacity-only email for a person to review, or None. Never sent."""
    a, f, n = result['agreement'], result['followup'], result['next']
    if n['action'] not in ('request_hold', 'review_price'):
        return None
    return {'from': view.store.staff(view.org, f['owner'])['email'], 'to': a['desk'],
            'subject': 'Capacity hold, %s' % a['lot'],
            'body': ['HOLD %s / Monday night shift' % a['lot'],
                     'Please keep %s %s available until %s India time on %s.' % (
                         facts['seats'], facts['vehicles'], clock(facts['until'].isoformat()),
                         facts['until'].astimezone(solver.IST).strftime('%d %B %Y')),
                     'This reserves capacity only. It does not accept a price or change our terms.',
                     'Please confirm in writing.']}


def drafts(view, result, facts):
    note = reminder_note(view, result)
    if note:
        print('\nINTERNAL REMINDER (simulated%s)' % (', already due: show now' if note[0] else ''))
        print('  ' + note[1])
    draft = supplier_draft(view, result, facts)
    if not draft:
        print('\nSUPPLIER DRAFT: none for this state.')
        return
    print('\nSUPPLIER DRAFT (simulated, NOT SENT, needs a person to review)')
    print('  From: %s\n  To: %s\n  Subject: %s' % (draft['from'], draft['to'], draft['subject']))
    for line in draft['body']:
        print('  ' + line)


def describe(view, table, record):
    if table == 'mail':
        return 'mail %s (%s, from %s): %s' % (record['id'], record['delivery'], record['sender'],
                                              record['body'].split('\n')[0][:60])
    if table == 'chat':
        return 'chat %s: %s' % (record['id'], record['text'][:60])
    if table == 'handoffs':
        return 'handoff %s %s to %s' % (record['id'], record['status'], person(view, record['to']))
    if table == 'signoffs':
        return 'sign-off %s %s on %s by %s' % (record['id'], record['decision'], record['quote'],
                                               person(view, record['by']))
    if table == 'documents':
        return '%s %s %s' % (record['status'], record['kind'], record['id'])
    return '%s %s' % (table, record['id'])


def walk(store, first, later):
    """Re-ask the same task at later times and show only what moved."""
    print('\n' + '=' * 72 + '\nCLOCK WALK')
    previous_q, previous = first, solver.answer(store, first)
    for question in later:
        view, result = View(store, question), solver.answer(store, question)
        print('\n--- %s (question %s)' % (clock(question['at']), question['id']))
        if result['next'] is None:
            print('  No current access. Nothing is shown.')
            previous_q, previous = question, result
            continue
        since = when(previous_q['at'])
        for table in solver.ROOM_TABLES:
            for record in sorted(view.rows(table), key=lambda r: (when(r['at']), r['id'])):
                if when(record['at']) > since:
                    print('  new at %s: %s' % (clock(record['at']), describe(view, table, record)))
        for group in solver.GROUPS:
            old, new = previous[group] or {}, result[group] or {}
            for field in new:
                if old.get(field) != new[field]:
                    print('  changed %s.%s: %s -> %s' % (group, field, old.get(field), new[field]))
        action = result['next']['action']
        print('  Does Leena still need to act? %s %s: %s' % (
            'No.' if action == 'closed' else 'Yes.', action, ACTIONS[action]))
        previous_q, previous = question, result


class ReminderBoard:
    """Simulated reminders. Keyed by (org, task), so there can only be one each."""

    def __init__(self):
        self.visible = {}

    def apply(self, question, result):
        key, step = (question['org'], question['task']), result['next']
        before = self.visible.get(key)
        if step['reminder'] == 'cancel':
            self.visible.pop(key, None)
        elif step['reminder'] != 'none':
            self.visible[key] = (result['followup']['owner'], step['ring'])
        return self.visible.get(key) != before


def replay(store, question):
    print('\n' + '=' * 72 + '\nDUPLICATE REPLAY')
    board = ReminderBoard()
    for attempt in (1, 2):
        result = solver.answer(store, question)
        changed = board.apply(question, result)
        print('  Request %d: action=%s reminder=%s; board changed=%s, visible reminders=%d' % (
            attempt, result['next']['action'], result['next']['reminder'], changed, len(board.visible)))
    view = View(store, question)
    events = view.rows('reminders') or view.rows('mail')
    event = max(events, key=lambda r: (when(r['at']), r['id']))
    table = 'reminders' if view.rows('reminders') else 'mail'
    before = solver.answer(store, question)
    stored = store.ingest(table, dict(event))
    board.apply(question, solver.answer(store, question))
    print('  Same %s event %s ingested again: store changed=%s, answer identical=%s, visible reminders=%d' % (
        table, event['id'], stored, solver.answer(store, question) == before, len(board.visible)))


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('folder', type=Path)
    cli.add_argument('question', nargs='?', default=PILOT_QUESTION)
    cli.add_argument('--short', action='store_true', help='print only the short answer')
    args = cli.parse_args()
    store = Store.load(args.folder)
    questions = list(solver.read(args.folder, 'questions'))
    question = next((q for q in questions if q['id'] == args.question), None)
    if not question:
        cli.error('no question %s in %s' % (args.question, args.folder))

    view, result = View(store, question), solver.answer(store, question)
    if result['agreement'] is None:
        print('You have no current access to this renewal, or it has no signed agreement. Nothing is shown.')
        return
    contract, facts = solver.agreement(view)
    short_answer(view, question, result, facts)
    if args.short:
        return
    print('\n' + '=' * 72 + '\nSHOW PROOF')
    print('Question %s at %s IST: "%s"' % (question['id'], clock(question['at']), question['text']))
    print('Asked by %s. Task %s. SIMULATION ONLY.' % (person(view, question['viewer']), question['task']))
    explain(view, result)
    show_rejected(view, contract, facts)
    for label, why in outsider_approvals(view, result):
        print('  also: %s %s' % (label, why))
    drafts(view, result, facts)
    later = sorted((q for q in questions if q['org'] == question['org'] and q['task'] == question['task']
                    and q['viewer'] == question['viewer'] and when(q['at']) > view.now),
                   key=lambda q: (when(q['at']), q['id']))
    walk(store, question, later)
    replay(store, question)


if __name__ == '__main__':
    main()
