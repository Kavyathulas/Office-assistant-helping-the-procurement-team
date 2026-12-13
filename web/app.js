'use strict';
// All record text is added with textContent, never as HTML.

const $ = (id) => document.getElementById(id);
const state = { size: null, q: null, task: null, stops: [], index: 0, datasets: [], tab: 'booked', ai: null };

async function get(path, params, options) {
  const response = await fetch(path + '?' + new URLSearchParams(params), options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

function make(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// "16:12" -> "4:12 pm"
function friendly(clock) {
  const [hour, minute] = clock.split(':').map(Number);
  return `${hour % 12 || 12}:${String(minute).padStart(2, '0')} ${hour < 12 ? 'am' : 'pm'}`;
}

// What to ask the server about: the chosen request, or another renewal opened from the list.
function about(extra) {
  const params = { size: state.size, q: state.q, ...extra };
  if (state.task) params.task = state.task;
  return params;
}

function blocked(message) {
  $('today').hidden = true;
  $('answer').hidden = true;
  $('chips').hidden = true;
  $('proof').hidden = true;
  $('blocked').hidden = false;
  $('blocked-text').textContent = message;
  document.querySelector('main').classList.remove('proof-open');
}

const fail = (error) => blocked(`Something went wrong: ${error.message}`);

async function loadQuestions(wanted) {
  const { questions } = await get('/api/questions', { size: state.size });
  $('question').replaceChildren(...questions.map((q) => {
    const about = q.allowed ? q.renewal || 'No signed agreement' : 'No access';
    const option = make('option', `${q.time} · ${q.viewer} · ${about}`);
    option.value = q.id;
    return option;
  }));
  const fallback = state.datasets.find((d) => d.key === state.size).default;
  state.q = questions.some((q) => q.id === wanted) ? wanted : fallback;
  $('question').value = state.q;
}

async function loadWalk(wantedTime) {
  const asked = `${state.q} ${state.task}`;
  state.tab = 'booked';
  const walk = await get('/api/walk', about());
  if (asked !== `${state.q} ${state.task}`) return; // a newer choice is already loading
  state.stops = walk.stops;
  const start = walk.stops.findIndex((s) => s.clock === (wantedTime || walk.asked));
  $('time').max = walk.stops.length - 1;
  $('ticks').replaceChildren(...walk.stops.map((stop, i) => {
    const tick = make('button', friendly(stop.clock));
    tick.type = 'button';
    tick.addEventListener('click', () => show(i));
    return tick;
  }));
  show(start < 0 ? 0 : start);
}

function show(index) {
  state.index = index;
  const stop = state.stops[index];
  $('time').value = index;
  [...$('ticks').children].forEach((tick, i) => tick.classList.toggle('on', i === index));
  $('who').textContent = `${stop.viewer} · ${stop.time}`;
  $('question-text').textContent = stop.question;
  $('replay-result').hidden = true;

  if (!stop.access) return blocked('You don’t have access to this request.');
  if (!stop.ready) return blocked('There is no signed agreement to answer from yet.');
  $('blocked').hidden = true;
  $('answer').hidden = false;
  $('chips').hidden = false;
  $('proof').hidden = false;
  document.querySelector('main').classList.toggle('proof-open', $('proof').open);
  showToday(stop);
  showAnswer(stop);
  showProof(stop);
}

function showToday(stop) {
  const waiting = stop.today.filter((item) => item.needs_action).length;
  $('today').hidden = !stop.today.length;
  $('today-summary').textContent = `Your renewals today: ${waiting} of ${stop.today.length} need action`;
  $('today-list').replaceChildren(...stop.today.map((item) => {
    const button = make('button', undefined, item.task === stop.task ? 'item current' : 'item');
    button.type = 'button';
    button.append(make('span', item.status, `tag ${item.colour}`), make('strong', item.renewal),
      make('span', item.left, 'left'),
      make('span', `${item.todo} Owner: ${item.owner}.`, 'todo'));
    button.addEventListener('click', () => {
      state.task = item.task;
      $('today').open = false;
      loadWalk(stop.clock).catch(fail);
    });
    const entry = make('li');
    entry.append(button);
    return entry;
  }));
}

function showAnswer(stop) {
  clearAi();
  $('renewal').textContent = stop.renewal || '';
  const warnings = state.tab === 'booked' ? stop.warnings : [];
  $('warnings').hidden = !warnings.length;
  $('warnings').replaceChildren(make('strong', 'Looks booked, but it isn’t'),
    ...warnings.map((text) => make('p', text)));
  const changed = new Set(stop.changed.card);
  const view = stop.views[state.tab];
  for (const chip of $('chips').children) {
    chip.setAttribute('aria-pressed', String(chip.dataset.tab === state.tab));
  }
  $('badge').textContent = stop.badge.text;
  $('badge').className = `badge ${stop.badge.colour}${changed.has('badge') ? ' changed' : ''}`;
  $('badge-note').textContent = stop.badge.note;
  $('rows').replaceChildren(...view.rows.map((row) => {
    const line = make('div', undefined, changed.has(row.topic) ? 'changed' : '');
    line.append(make('dt', row.label), make('dd', row.text));
    return line;
  }));
  $('show-draft').hidden = !(view.draft && stop.draft);
  $('show-draft').textContent = 'Show supplier draft';
  $('draft').hidden = true;
  scheduleAi();
}

// Optional AI answer, shown above the plain rows only when a checked reply arrives.
const AI_HINT = 'Tick to get the answer in the AI’s words.';

function clearAi() {
  clearTimeout(state.ai);
  $('ai-answer').hidden = true;
  $('ai-status').textContent = $('ai-toggle').checked ? 'Asking the AI…' : AI_HINT;
  $('ai-show').hidden = true;
  $('ai-facts').hidden = true;
}

function scheduleAi() {
  if (!$('ai-toggle').checked) return;
  // Wait for the slider to settle, so dragging does not call for every stop passed.
  state.ai = setTimeout(askAi, 350);
}

async function askAi() {
  const stop = state.stops[state.index];
  let data;
  try {
    data = await get('/api/wording', about({ at: stop.clock }), { method: 'POST' });
  } catch (error) {
    $('ai-status').textContent = 'Could not reach the app. The normal answer is below.';
    return;
  }
  if (stop !== state.stops[state.index] || !$('ai-toggle').checked || !data.facts) return;
  $('ai-show').hidden = false;
  $('ai-show').textContent = data.sent ? 'Show what was sent to the AI' : 'Show the facts (nothing was sent)';
  $('ai-facts').textContent = JSON.stringify(data.facts, null, 2);
  if (!data.used) {
    $('ai-status').textContent = data.sent
      ? 'No checked AI reply this time. The normal answer is below. Untick and tick to retry.'
      : 'No AI key found in .env. The normal answer is below.';
    return;
  }
  $('ai-status').textContent = '';
  $('ai-text').textContent = data.text;
  $('ai-answer').hidden = false;
}

function showProof(stop) {
  const changed = new Set(stop.changed.fields);
  const news = $('news');
  news.hidden = !stop.changed.records.length;
  if (!news.hidden) {
    const list = make('ul');
    list.append(...stop.changed.records.map((r) => make('li', `${friendly(r.time)} — ${r.text}`)));
    news.replaceChildren(make('strong', 'New since the previous time'), list);
  }

  const cards = stop.proof.map((card) => {
    const box = make('article', undefined, 'card');
    box.append(make('h3', card.title));
    for (const row of card.rows) {
      const line = make('div', undefined, changed.has(row.key) ? 'fact changed' : 'fact');
      const value = make('div', undefined, 'value');
      value.append(make('div', row.value), ...row.ids.map((id) => make('code', id)));
      line.append(make('div', row.label, 'label'), value);
      box.append(line);
    }
    if (card.title === 'Next' && stop.reminder) {
      const line = make('div', undefined, 'fact');
      const due = stop.reminder.due ? ' (already due)' : '';
      line.append(make('div', 'Internal reminder', 'label'),
        make('div', `Preview only${due}: ${stop.reminder.text}`, 'value'));
      box.append(line);
    }
    return box;
  });

  const rejected = make('article', undefined, 'card rejected');
  const list = make('ul');
  list.append(...stop.rejected.map((item) => {
    const entry = make('li');
    entry.append(make('span', item.what), make('span', item.why, 'why'));
    return entry;
  }));
  rejected.append(make('h3', 'Rejected, though tempting'),
    stop.rejected.length ? list : make('p', 'Nothing to reject at this time.'));
  $('cards').replaceChildren(...cards, rejected);
  $('request-id').textContent = state.task ? 'Opened from your list' : `Request ID: ${stop.q}`;
}

$('size').addEventListener('change', async () => {
  state.size = $('size').value;
  state.task = null;
  try { await loadQuestions(); await loadWalk(); } catch (error) { fail(error); }
});

$('question').addEventListener('change', () => {
  state.q = $('question').value;
  state.task = null;
  loadWalk().catch(fail);
});

for (const chip of $('chips').children) {
  chip.addEventListener('click', () => {
    state.tab = chip.dataset.tab;
    showAnswer(state.stops[state.index]);
  });
}

$('time').addEventListener('input', () => show(Number($('time').value)));
$('print').addEventListener('click', () => window.print());
$('proof').addEventListener('toggle', () => {
  document.querySelector('main').classList.toggle('proof-open', $('proof').open);
});
$('ai-toggle').addEventListener('change', () => { clearAi(); scheduleAi(); });
$('ai-show').addEventListener('click', () => { $('ai-facts').hidden = !$('ai-facts').hidden; });

$('replay').addEventListener('click', async () => {
  const box = $('replay-result');
  const stop = state.stops[state.index];
  try {
    const data = await get('/api/replay', about({ at: stop.clock }), { method: 'POST' });
    if (stop !== state.stops[state.index]) return;
    box.replaceChildren(make('div', data.message), make('small', data.event ? `Event: ${data.event}` : ''));
  } catch (error) {
    box.replaceChildren(make('div', error.message));
  }
  box.hidden = false;
});

$('show-draft').addEventListener('click', () => {
  const box = $('draft');
  const draft = state.stops[state.index].draft;
  if (!draft) return;
  box.hidden = !box.hidden;
  $('show-draft').textContent = box.hidden ? 'Show supplier draft' : 'Hide supplier draft';
  box.replaceChildren(make('div', 'PREVIEW ONLY, NOT SENT', 'stamp'),
    make('p', `From: ${draft.from}`), make('p', `To: ${draft.to}`), make('p', `Subject: ${draft.subject}`),
    ...draft.body.map((line) => make('p', line)));
  if (!box.hidden) box.scrollIntoView({ block: 'nearest' });
});

(async () => {
  // Optional deep link: ?size=1000&q=x708fb3f590a1&at=16:48
  const link = new URLSearchParams(location.search);
  state.datasets = (await get('/api/meta', {})).datasets;
  $('size').replaceChildren(...state.datasets.map((d) => {
    const option = make('option', d.label);
    option.value = d.key;
    return option;
  }));
  $('size-label').hidden = state.datasets.length < 2;
  state.size = state.datasets.some((d) => d.key === link.get('size')) ? link.get('size') : state.datasets[0].key;
  $('size').value = state.size;
  await loadQuestions(link.get('q'));
  await loadWalk(link.get('at'));
})().catch(fail);
