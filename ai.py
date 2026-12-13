"""Optional Gemini rewording of an answer the rules already produced.

The model decides nothing. It receives a few facts, and its reply is shown only
if it passes the checks below; otherwise the page keeps the template text.
Standard library only. The key stays in this process.

    python ai.py        try one call for the pilot question and say what happened
"""
import json
import os
import re
import sys
import threading
import urllib.error
import urllib.request
from concurrent.futures import Future
from concurrent.futures import TimeoutError as TooSlow
from decimal import Decimal
from pathlib import Path

ENV_FILE = Path(__file__).resolve().parent / '.env'
API = 'https://generativelanguage.googleapis.com/v1beta/models/%s:generateContent'
DEFAULT_MODEL = 'gemini-flash-latest'
SECONDS = 6
MAX_CHARS = 600


def setting(name, default=''):
    """From the environment, else from .env (Notepad and PowerShell encodings)."""
    if name in os.environ:
        return os.environ[name].strip()
    try:
        raw = ENV_FILE.read_bytes()
    except OSError:
        return default
    encoding = 'utf-16' if raw[:2] in (b'\xff\xfe', b'\xfe\xff') else 'utf-8-sig'
    for line in raw.decode(encoding, errors='replace').splitlines():
        key, equals, value = line.partition('=')
        if equals and key.strip() == name:
            return value.strip().strip('"\'')
    return default


# ---------------------------------------------------------------- facts

def facts_for(shown):
    """Only these leave the machine. `shown` is what the page already displays."""
    card, result = shown['card'], shown['result']
    price = result['price']
    money = {'increase': 'no valid offer', 'increase_percent': 'no valid offer'}
    if price:
        change = price['increase']
        word = 'more than today' if change > 0 else 'less than today' if change < 0 else 'no change'
        rupees = re.search(r'₹[\d,]+', card['money'])
        money = {'increase': '%s a year %s' % (rupees.group(0), word) if rupees else word,
                 'increase_percent': '%.2f%%' % (abs(price['bps']) / 100)}
    owner, _, deadline = card['owner'].partition(', ')
    facts = {'verdict': card['verdict'], 'status': shown['badge']['text'], 'why': card['why'],
             'action': card['do'], 'supplier_address': result['agreement']['desk'],
             'minutes_left': shown['minutes_left']}
    facts.update(money)
    facts.update(price_approved='yes' if result['approval']['cleared'] else 'no',
                 owner=owner, deadline=deadline)
    return facts


def opening(facts):
    """The reply must start with this exact sentence, so the verdict cannot drift."""
    if facts['status'] == 'HOLD RECORDED':
        return 'Yes, the hold is recorded.'
    if 'deadline has passed' in facts['verdict']:
        return 'No, the buses are not booked and the deadline has passed.'
    return 'No, the buses are not booked yet.'


def prompt(facts):
    return ('Rewrite these facts for a busy procurement lead as 3 short plain-English sentences, '
            'under %d characters in total.\n'
            'The reply must begin with exactly: "%s"\n'
            'Do not change any number, name, time, address or decision. Do not add anything that is '
            'not in the facts. Write numbers as digits, exactly as given. Plain text only.\n'
            'Put the price and its approval in their own sentence, with no person in it. Never say who '
            'approved. Never link the price to the hold, and never give a cause or consequence.\n'
            '"owner" is only who is responsible: do not say what they did unless "action" says it. '
            'A hold is a message; nobody sends buses.\n\n'
            'FACTS:\n%s' % (MAX_CHARS, opening(facts), json.dumps(facts, ensure_ascii=False, indent=1)))


# ---------------------------------------------------------------- checks

EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
TIME = re.compile(r'\b(\d{1,2})(?::(\d{2}))?\s*([ap])\.?\s?m\b\.?|\b(\d{1,2}):(\d{2})\b', re.I)
FIGURE = re.compile(r'(₹|\bINR\b|\bRs\.?)?\s*(\d[\d,]*(?:\.\d+)?)\s*(%|percent\b|per cent\b)?', re.I)
WORD_NUMBERS = re.compile(
    r'\b(zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|'
    r'forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|lakh|crore|million|half|quarter|'
    r'dozen|double|noon|midnight|tomorrow|yesterday|monday|tuesday|wednesday|thursday|friday|'
    r'saturday|sunday)\b', re.I)
NEGATION = r"(?:\bnot|n't|\bnever|\bno)(?: yet)?(?: been| being)?"
DONE = r'(?:booked|held|secured|reserved|confirmed)'
# Words that join facts into a story the rules never told.
LINKING = re.compile(r'\b(because|after|risk\w*|delay\w*|due to|caus\w+|result\w*|therefore|unless|'
                     r'otherwise|if|since|means|leads? to)\b')


def tokens(text):
    """Every checkable item as (kind, value): addresses, times, rupees, percents, numbers."""
    found = {('email', e.lower().rstrip('.')) for e in EMAIL.findall(text)}
    text = EMAIL.sub(' ', text)

    def clock(match):
        hour, minute, half, hour24, minute24 = match.groups()
        if half:
            found.add(('time', '%d:%s %sm' % (int(hour), minute or '00', half.lower())))
        else:
            found.add(('time', '%d:%s' % (int(hour24), minute24)))
        return ' '

    text = TIME.sub(clock, text)
    for currency, digits, percent in FIGURE.findall(text):
        kind = 'rupees' if currency else 'percent' if percent else 'number'
        found.add((kind, Decimal(digits.replace(',', '')).normalize()))
    return found


def rejection(reply, facts):
    """Why the reply cannot be shown, or None. Strict: any doubt keeps the template."""
    if not reply or len(reply) > MAX_CHARS:
        return 'empty or longer than %d characters' % MAX_CHARS
    start = opening(facts)
    if not reply.startswith(start):
        return 'does not open with the required verdict'
    source = ' '.join(str(value) for value in facts.values())
    allowed = tokens(source)
    for kind, value in list(allowed):
        if kind == 'time' and value.endswith('m'):
            allowed.add(('time', value[:-3]))  # "5:00" for "5:00 pm"
    extra = tokens(reply) - allowed
    if extra:
        return 'contains a %s that is not in the facts' % sorted(extra, key=str)[0][0]
    for word in WORD_NUMBERS.findall(reply):
        if not re.search(r'\b%s\b' % word, source, re.I):
            return 'spells out a number or day that is not in the facts'
    for name in re.findall(r'(?<=[a-z,;] )[A-Z][a-z]+', reply):
        if name not in source and name not in ('Finance', 'India', 'VP'):
            return 'mentions a name that is not in the facts'

    rest = reply[len(start):].lower()
    positive = re.sub(r'(?:%s|\bnothing (?:is|has been|was)(?: yet)?) (?:\w+ )?(?:%s|approved|signed|agreed|accepted)'
                      % (NEGATION, DONE), ' ', rest)
    if facts['status'] == 'HOLD RECORDED':
        if re.search(NEGATION + r' (?:%s|recorded)|no (?:valid )?hold|(?:needs? to|should|must) send' % DONE, rest):
            return 'says the buses are not held'
    elif re.search(r'\b(?:are|is|been|was|were|now|already|successfully|got) %s\b|'
                   r'\bhold (?:request )?(?:is|was|has been) (?:recorded|sent|received|delivered|placed|confirmed)' % DONE,
                   positive):
        return 'says the buses are held'
    if facts['price_approved'] == 'no':
        if re.search(r'\b(?:is|are|was|been|now|already|fully) approved\b|\bapproval (?:was |has been )?(?:given|granted)', positive):
            return 'says the price is approved'
    elif re.search(NEGATION + r' approved|unapproved|(?:awaiting|pending|needs?) (?:\w+ )?approval', rest):
        return 'says the price is not approved'
    if re.search(r'\b(?:is|been|was) (?:signed|agreed|accepted)\b', positive):
        return 'says something was signed or agreed'
    for word in LINKING.findall(rest):
        if not re.search(r'\b%s\b' % word, source, re.I):
            return 'adds a cause or consequence that is not in the facts'
    for sentence in re.split(r'(?<=[.!?])\s+(?=[A-Z])', reply):
        low = sentence.lower()
        if re.search(r'\bapprov|\bcleared\b|\bsigned off\b', low) and (
                facts['owner'].lower() in low or re.search(r'\byou\b', low)):
            return 'ties the approval to a person'
        if '\u20b9' in sentence or re.search(r'\b(?:inr|rs)\b', low):
            if re.search(r'\bhold|\bsen[dt]\b', low):
                return 'mixes the price with the hold'
    desk = facts['supplier_address']
    if facts['status'] != 'HOLD RECORDED' and desk in facts['action']:
        times = {t for t in tokens(facts['action']) if t[0] == 'time'}
        if desk not in reply or not times <= tokens(reply):
            return 'leaves out where to send the hold or by when'
    if re.search(r'\bsen[dt]s? (?:the |\d+ )?buses\b', rest):
        return 'says buses were sent'
    if facts['status'] == 'HOLD RECORDED':
        owner = re.escape(facts['owner'].lower())
        if re.search(r'\b%s\b[^.!?]*\b(?:sent\b(?! late)|sends?\b|delivered\b|booked\b|secured\b)' % owner, rest):
            return 'says what the owner did, which is not in the facts'
    direction = str(facts['increase'])
    if direction.endswith('more than today') and re.search(r'\b(?:less|cheaper|lower|sav\w+|decreas\w+|reduc\w+)\b', rest):
        return 'reverses the price direction'
    if direction.endswith('less than today') and re.search(r'\b(?:higher|increas\w+|rise|costlier)\b', rest):
        return 'reverses the price direction'
    return None


# ---------------------------------------------------------------- call and cache

def call_gemini(key, text):
    request = urllib.request.Request(
        API % setting('GEMINI_MODEL', DEFAULT_MODEL),
        data=json.dumps({'contents': [{'parts': [{'text': text}]}],
                         'generationConfig': {'temperature': 0.2}}).encode('utf-8'),
        # The key goes in a header, never in the address, so it cannot show up in an error.
        headers={'Content-Type': 'application/json', 'x-goog-api-key': key})
    with urllib.request.urlopen(request, timeout=SECONDS) as response:
        body = json.load(response)
    parts = body['candidates'][0]['content']['parts']
    return ''.join(p.get('text', '') for p in parts if not p.get('thought')).strip()


def attempt(key, facts):
    """(checked reply, None) or (None, short reason). Never more than SECONDS long."""
    done = Future()

    def work():
        try:
            done.set_result(call_gemini(key, prompt(facts)))
        except BaseException as error:  # any failure means: use the template
            done.set_exception(error)

    threading.Thread(target=work, daemon=True).start()
    try:
        reply = done.result(timeout=SECONDS)
    except TooSlow:
        return None, 'no reply within %d seconds' % SECONDS
    except urllib.error.HTTPError as error:
        return None, 'Gemini answered HTTP %d' % error.code
    except Exception as error:
        return None, 'call failed (%s)' % type(error).__name__
    reason = rejection(reply, facts)
    return (None, 'reply rejected: it %s' % reason) if reason else (reply, None)


_cache = {}
_lock = threading.Lock()


def wording(cache_key, facts):
    """{'text': checked reply or None, 'sent': whether the facts went to Gemini}."""
    key = setting('GEMINI_API_KEY')
    with _lock:
        entry = _cache.get(cache_key)
        if entry is None:
            if not key:
                return {'text': None, 'sent': False}  # not cached: a key can be added later
            entry = _cache[cache_key] = Future()
            mine = True
        else:
            mine = False
    if mine:  # one caller does the work for this question and time
        for _ in range(2):  # a rejected reply gets one more try
            text, reason = attempt(key, facts)
            if text or not reason.startswith('reply rejected'):
                break
        if reason:
            print('AI wording not used: ' + reason, file=sys.stderr, flush=True)
            with _lock:
                del _cache[cache_key]  # only good replies are kept, so ticking again retries
        entry.set_result({'text': text, 'sent': True})
    return entry.result()


def main():
    import app
    if not setting('GEMINI_API_KEY'):
        print('No GEMINI_API_KEY in the environment or in %s' % ENV_FILE)
        return 1
    dataset = app.Dataset(app.BUNDLED['1000'], '1000')
    facts = facts_for(app.present(dataset, dataset.questions['x29e267e6f08b']))
    text, reason = attempt(setting('GEMINI_API_KEY'), facts)
    # A Windows console often cannot print the rupee sign.
    print('WORKING. Checked reply:\n' + text.replace('\u20b9', 'INR ') if text else 'NOT USED: ' + reason)
    return 0 if text else 1


if __name__ == '__main__':
    sys.exit(main())
