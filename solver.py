"""Answer WorkElate renewal questions offline. Python 3.9+, standard library only.

    python3 solver.py <folder> > answers.jsonl

No model, API key or network. Nothing is sent, booked or created: the program
only reads records and prints proposals.
"""
import argparse
import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from pathlib import Path

TABLES = ['access', 'chat', 'documents', 'handoffs', 'mail', 'policy',
          'reminders', 'signoffs', 'staff', 'tasks']
ROOM_TABLES = [t for t in TABLES if t not in ('staff', 'tasks')]
IST = timezone(timedelta(hours=5, minutes=30))
CHARGE = re.compile(r'^\s*([^|\n]+?)\s*\|\s*INR\s*([\d,]+(?:\.\d+)?)\s*\|\s*(month|year|once)\s*$',
                    re.MULTILINE)


@lru_cache(maxsize=None)
def when(stamp):
    """ISO timestamp with offset -> aware datetime, so offsets compare correctly."""
    return datetime.fromisoformat(stamp.replace('Z', '+00:00'))


def india(moment):
    return moment.astimezone(IST).isoformat(timespec='minutes')


def latest(records):
    """Most recent by recorded time. The ID only breaks exact ties."""
    return max(records, key=lambda r: (when(r['at']), r['id']), default=None)


def read(folder, name):
    with (folder / (name + '.jsonl')).open(encoding='utf-8') as lines:
        for line in lines:
            if line.strip():
                yield json.loads(line)


def charges(text):
    """Printed charge lines as {name: (annual or one-off rupees, term)}."""
    found = {}
    for name, amount, term in CHARGE.findall(text):
        value = Decimal(amount.replace(',', ''))
        if term == 'month':
            value *= 12
        found[name] = found.get(name, 0) + value
    return found


def rupees(value):
    return int(value.quantize(Decimal(1), rounding=ROUND_HALF_UP))


class Store:
    """Every record, indexed by (org, room) so one question reads one room."""

    def __init__(self):
        self.records = {name: {} for name in TABLES}  # table -> (org, id) -> record
        self.rooms = defaultdict(lambda: {name: {} for name in ROOM_TABLES})
        self.lead_index = defaultdict(set)  # (org, email) -> staff keys with role lead

    def ingest(self, table, record):
        """Add or update one record. An identical replay changes nothing.

        Returns True if the store changed.
        """
        key = (record['org'], record['id'])
        old = self.records[table].get(key)
        if old == record:
            return False
        record = dict(record)
        self.records[table][key] = record
        if table == 'staff':
            if old is not None:
                self.lead_index[(old['org'], old['email'])].discard(key)
            if record['role'] == 'lead':
                self.lead_index[(record['org'], record['email'])].add(key)
        if table in ROOM_TABLES:
            if old is not None:
                del self.rooms[(old['org'], old['room'])][table][old['id']]
            self.rooms[(record['org'], record['room'])][table][record['id']] = record
        return True

    @classmethod
    def load(cls, folder):
        store = cls()
        for name in TABLES:
            for record in read(folder, name):
                store.ingest(name, record)
        return store

    def staff(self, org, staff_id):
        return self.records['staff'].get((org, staff_id))

    def leads(self, org, email):
        """Staff with the lead role who use this address."""
        return [self.records['staff'][key] for key in self.lead_index.get((org, email), ())]


class View:
    """What one question may see: same org and room, recorded by question time."""

    def __init__(self, store, question):
        self.store = store
        self.org = question['org']
        self.now = when(question['at'])
        self.task = store.records['tasks'].get((self.org, question['task']))
        if self.task and when(self.task['at']) > self.now:
            self.task = None
        self.room = store.rooms.get((self.org, self.task['room'])) if self.task else None

    def rows(self, table):
        if not self.room:
            return []
        return [r for r in self.room[table].values() if when(r['at']) <= self.now]

    def has_access(self, viewer, moment=None):
        moment = moment or self.now
        entry = latest([a for a in self.rows('access')
                        if a['viewer'] == viewer and when(a['at']) <= moment])
        return bool(entry) and entry['state'] == 'grant'


# ---------------------------------------------------------------- 1. agreement

def amendment_rejection(view, source_id, doc):
    if doc['parent'] != source_id:
        return 'amends a different document, not the signed contract'
    if doc['status'] != 'signed':
        return 'is only a %s, not signed' % doc['status']
    if when(doc['effective']) > view.now:
        return 'is not in effect until %s' % india(when(doc['effective']))
    return None


def agreement(view):
    source = view.room['documents'].get(view.task['source'])
    if (not source or source['status'] != 'signed' or when(source['at']) > view.now
            or when(source['effective']) > view.now):
        return None, None
    text = source['text']
    lot = re.search(r'Schedule\s+(\S+?)\.(?:\s|$)', text)
    sender = re.search(r'Only offers from\s+(\S+@\S+)\s+count', text)
    desk = re.search(r'Write to\s+(\S+@\S+)\s+before\s+(\S+)\s+to keep\s+(\d+)\s+(\w+)\s+'
                     r'available until\s+(\S+?)\.(?:\s|$)', text)
    if not (lot and sender and desk):
        return None, None

    series = defaultdict(list)
    for doc in view.rows('documents'):
        if doc['kind'] == 'amendment' and not amendment_rejection(view, source['id'], doc):
            series[doc.get('series') or doc['id']].append(doc)
    riders = [latest(copies) for copies in series.values()]

    original = charges(text).get('Fleet', Decimal(0))
    current = original
    for rider in riders:
        lines = charges(rider['text'])
        current += lines.get('Standby vehicles', 0) - lines.get('Service credit', 0)

    group = {'source': source['id'], 'riders': sorted(r['id'] for r in riders),
             'lot': lot.group(1), 'desk': desk.group(1), 'cutoff': india(when(desk.group(2))),
             'original': rupees(original), 'current': rupees(current)}
    facts = {'sender': sender.group(1), 'cutoff': when(desk.group(2)),
             'seats': desk.group(3), 'vehicles': desk.group(4), 'until': when(desk.group(5))}
    return group, facts


# ---------------------------------------------------------------- 2. price

def quote_rejection(view, contract, facts, doc):
    """Why this quotation cannot be used now, or None if it is a valid offer."""
    if doc['status'] != 'issued':
        return 'is a %s, not an issued quotation' % doc['status']
    if doc['parent'] != contract['source']:
        return 'belongs to a different contract'
    if doc.get('lot') != contract['lot']:
        return 'is for lot %s, not %s' % (doc.get('lot'), contract['lot'])
    if when(doc['effective']) > view.now:
        return 'is not effective until %s' % india(when(doc['effective']))
    if doc.get('access_ends') and view.now >= when(doc['access_ends']):
        return 'was withdrawn from access at %s' % india(when(doc['access_ends']))
    if not qualifying_letters(view, facts, doc['id']):
        return 'never arrived on a received email from %s' % facts['sender']
    return None


def qualifying_letters(view, facts, doc_id):
    return [m for m in view.rows('mail')
            if m['delivery'] == 'received' and m['sender'] == facts['sender']
            and doc_id in m['files']]


def price(view, contract, facts):
    offers = [d for d in view.rows('documents') if d['kind'] == 'quotation'
              and not quote_rejection(view, contract, facts, d)]
    if not offers:
        return None
    quote = max(offers, key=lambda d: (d['revision'], when(d['at']), d['id']))
    letter = latest(qualifying_letters(view, facts, quote['id']))
    lines = charges(quote['text'])
    annual = lines.get('Fleet', 0) + lines.get('Dispatch', 0)
    current = Decimal(contract['current'])
    increase = annual - current
    bps = increase * 10000 / current if current else Decimal(0)
    return {'quote': quote['id'], 'letter': letter['id'], 'annual': rupees(annual),
            'increase': rupees(increase), 'bps': rupees(bps),
            'year_one': rupees(annual + lines.get('Mobilisation', 0))}


# ---------------------------------------------------------------- 3. approval

def approval(view, contract, offer):
    """Limits and sign-offs for the exact quote, plus the VP's latest instruction."""
    policy = latest(view.rows('policy'))
    out = {'instruction': None, 'paused': False, 'policy': None, 'vp': None,
           'finance': None, 'over_limit': False, 'cleared': False}
    if not policy:
        return out
    out['policy'] = policy['id']

    chat = latest([c for c in view.rows('chat')
                   if c['writer'] == policy['vp'] and c['link'] == view.task['id']])
    if chat:
        out['instruction'] = chat['id']
        out['paused'] = chat['text'].startswith('Pause supplier contact')
    if not offer:
        return out

    votes = [v for v in view.rows('signoffs') if v['quote'] == offer['quote']]
    vp = latest([v for v in votes if v['by'] == policy['vp']])
    finance = latest([v for v in votes if v['by'] == policy['finance']])
    # Cross-multiplied so the limit is compared with the exact rate, not rounded bps.
    over = (offer['increase'] * 10000 > policy['max_bps'] * contract['current']
            or offer['year_one'] > policy['year_one_limit'])
    vp_ok = bool(vp) and vp['decision'] in (('exception',) if over else ('approved', 'exception'))
    out.update(vp=vp and vp['id'], finance=finance and finance['id'], over_limit=over,
               cleared=vp_ok and bool(finance) and finance['decision'] == 'cleared')
    return out


# ---------------------------------------------------------------- 4. followup

def holder(view, moment):
    """(owner, accepted handoff ID) for the task at a given instant."""
    accepted = latest([h for h in view.rows('handoffs')
                       if h['task'] == view.task['id'] and h['status'] == 'accepted'
                       and when(h['at']) <= moment])
    if accepted:
        return accepted['to'], accepted['id']
    return view.task['owner'], None


def receipt_rejection(view, contract, facts, mail):
    """Why this message does not reserve the buses, or None if it does."""
    sent = when(mail['at'])
    if mail['delivery'] != 'delivered':
        return 'was never delivered (state: %s)' % mail['delivery']
    if mail['to'] != contract['desk']:
        return 'went to %s, not the booking desk %s' % (mail['to'], contract['desk'])
    if sent < when(view.task['at']):
        return 'was sent before the task existed'
    if sent >= facts['cutoff']:
        return 'arrived at or after the %s cut-off' % contract['cutoff']
    if not mail['body'].startswith('HOLD %s / ' % contract['lot']):
        return 'does not start with "HOLD %s / " (it starts "%s")' % (
            contract['lot'], mail['body'].split('\n')[0])
    owner = view.store.staff(view.org, holder(view, sent)[0])
    if owner and mail['sender'] == owner['email']:
        return None
    for person in view.store.leads(view.org, mail['sender']):
        if view.has_access(person['id'], sent):
            return None
    return 'came from %s, who was neither the owner nor the lead at that time' % mail['sender']


def followup(view, contract, facts):
    owner, handoff = holder(view, view.now)
    due = when(view.task['due'])
    deliveries = [m for m in view.rows('mail')
                  if not receipt_rejection(view, contract, facts, m)]
    first = min(deliveries, key=lambda m: (when(m['at']), m['id']), default=None)
    if first:
        state = 'kept' if when(first['at']) <= due else 'late'
    elif view.now >= facts['cutoff']:
        state = 'expired'
    else:
        state = 'open' if view.now <= due else 'overdue'
    return {'owner': owner, 'handoff': handoff, 'due': india(due), 'state': state,
            'receipt': first and first['id']}


# ---------------------------------------------------------------- 5. next

def next_step(view, facts, approval_, follow):
    """The first applicable action, and the one reminder per task. A proposal only."""
    expired = view.now >= facts['cutoff']
    if follow['receipt']:
        action = 'closed'
    elif expired:
        action = 'escalate'
    elif approval_['paused']:
        action = 'pause_contact'
    elif approval_['cleared']:
        action = 'review_price'
    else:
        action = 'request_hold'

    row = latest([r for r in view.rows('reminders') if r['task'] == view.task['id']])
    live = row if row and row['status'] == 'open' else None
    ring = None
    if follow['receipt'] or expired:
        verb = 'cancel' if live else 'none'
    else:
        remind_at = when(view.task['due']) - timedelta(minutes=15)
        ring = india(remind_at)
        if not live:
            verb = 'create'
        elif live['owner'] == follow['owner'] and when(live['due']) == remind_at:
            verb = 'keep'
        else:
            verb = 'replace'
    return {'action': action, 'reminder': verb, 'ring': ring, 'ledger': row and row['id']}


# ---------------------------------------------------------------- answers

GROUPS = ['agreement', 'price', 'approval', 'followup', 'next']


def answer(store, question):
    result = {'q': question['id']}
    view = View(store, question)
    if not view.room or not view.has_access(question['viewer']):
        result.update(dict.fromkeys(GROUPS))
        return result
    contract, facts = agreement(view)
    result['agreement'] = contract
    offer = price(view, contract, facts) if contract else None
    result['price'] = offer
    result['approval'] = approval(view, contract, offer)
    follow = followup(view, contract, facts) if contract else None
    result['followup'] = follow
    result['next'] = next_step(view, facts, result['approval'], follow) if contract else None
    return result


def main():
    cli = argparse.ArgumentParser(description=__doc__,
                                  formatter_class=argparse.RawDescriptionHelpFormatter)
    cli.add_argument('folder', type=Path, help='Directory holding the .jsonl files')
    folder = cli.parse_args().folder
    store = Store.load(folder)
    for question in read(folder, 'questions'):
        sys.stdout.write(json.dumps(answer(store, question), allow_nan=False) + '\n')


if __name__ == '__main__':
    main()
