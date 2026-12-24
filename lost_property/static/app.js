'use strict';

const $ = selector => document.querySelector(selector);
const view = document.body.dataset.view;
const staff = view === 'staff';
const ticket = new URLSearchParams(location.hash.slice(1)).get('ticket');
if (location.hash) history.replaceState(null, '', location.pathname);
// A new link opened on this same page only changes the fragment.
window.addEventListener('hashchange', () => {
  if (new URLSearchParams(location.hash.slice(1)).has('ticket')) location.reload();
});
let csrf = '', mode = '', currentCase = '', reference = '';
const paths = {
  arrow: 'M4 12h16m-7-7 7 7-7 7',
  lock: 'M7 10V7a5 5 0 0 1 10 0v3M5 10h14v11H5zM12 14v3',
  shield: 'M12 2c3 2 6 3 8 3v6c0 6-5 9-8 11-3-2-8-5-8-11V5c2 0 5-1 8-3zm-3 10 2 2 4-5',
  wand: 'm3 18 11-11 3 3L6 21zM12 9l3 3M5 2v6m-3-3h6m11 10v6m-3-3h6M19 2v4m-2-2h4',
  chat: 'M21 11a9 9 0 0 1-13 8l-5 2 1.5-5A9 9 0 1 1 21 11zM8 11h.2M12 11h.2M16 11h.2',
  check: 'm4 12 5 5L20 6',
  copy: 'M8 9h12v12H8zM4 15V3h12',
  refresh: 'M20 5v6h-6m6 0a8 8 0 1 0-2 7',
  help: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0zM9 9a3 3 0 1 1 5 2c-1 1-2 1-2 3m0 3h.1',
  close: 'M5 5l14 14m0-14L5 19',
  clock: 'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0zM12 6v6l4 2',
};
function icon(name) {
  return `<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor"
    stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
    <path d="${paths[name]}"/></svg>`;
}

// All markup templates are static. User input and service values only reach textContent.
$('header').innerHTML = `<a class="brand" href="/"><img src="/mark.svg" width="38" height="38" alt="">Lost Property Desk</a>
  <div class="actions"><button id="help">${icon('help')}<span>How it works</span></button>
  <a class="secondary" href="${staff ? '/' : '/staff'}">${icon(staff ? 'arrow' : 'lock')}${staff ? 'Claim desk' : 'Staff access'}</a></div>`;
$('footer').innerHTML = `<span id="mode"></span><span>Fictional demo · Use sample data only</span>`;
$('.stub').innerHTML = '<div><strong>LPD</strong><span>23 DEC 2026</span></div><div class="barcode" aria-hidden="true"></div>';
document.querySelectorAll('i[data-icon]').forEach(i => { i.innerHTML = icon(i.dataset.icon); });
if (!staff) {
  $('main').insertAdjacentHTML('beforeend', '<img class="poster" src="/cases.png" alt="Two nearly identical black carry-ons">');
  $('nav').innerHTML = ['Report', 'Private detail', 'Receipt']
    .map((text, i) => `<span><b>0${i + 1}</b>${text}</span>`).join('<hr>');
  progress(view === 'proof' ? 1 : 0);
}
document.body.insertAdjacentHTML('beforeend', `<dialog aria-labelledby="help-title">
  <button aria-label="Close" id="close">${icon('close')}</button>
  <h2 id="help-title">How it works</h2>
  <ol><li><b>Describe the loss.</b> Use the example or describe a carry-on lost near the east lounge or west desk. It’s 8 pm on 23 December in this demo.</li>
  <li><b>Add a private detail.</b> The agent sees your first report. Save identifying marks for the separate verifier, which accepts just one answer.</li>
  <li><b>Keep your receipt.</b> Only staff see the result. A staff member must review the case before anything can happen to the bag.</li></ol>
  <p>Use fictional details only. Staff sign in through the operator’s private launcher.</p></dialog>`);
$('#help').onclick = () => $('dialog').showModal();
$('#close').onclick = () => $('dialog').close();

function progress(step) {
  document.querySelectorAll('nav span').forEach((item, index) => {
    item.className = index === step ? 'active' : index < step ? 'done' : '';
    if (index === step) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
    if (index < step) item.querySelector('b').innerHTML = icon('check');
  });
}
function showMode(value) {
  mode = value;
  $('#mode').textContent = mode === 'live' ? 'OpenClaw · Live agent' : 'Offline demo · Simulated agent';
  $('#mode').className = mode;
}
function error(text = '') {
  $('.error').textContent = text;
  $('.error').hidden = !text;
}
async function api(url, data) {
  const options = {headers: {'Content-Type': 'application/json'}, cache: 'no-store'};
  if (data) Object.assign(options, {method: 'POST', body: JSON.stringify(data)});
  if (csrf && data) options.headers['X-CSRF-Token'] = csrf;
  const response = await fetch(url, options);
  if (!response.ok) throw new Error(String(response.status));
  const result = await response.json();
  if (result.csrf) csrf = result.csrf;
  if (result.runner) showMode(result.runner);
  return result;
}
function followUp(question) {
  $('#report-form').hidden = true;
  $('#follow-up').hidden = false;
  $('#question').textContent = question || 'What distinctive mark would staff notice on the outside of your bag?';
  $('#question').focus();
}
function busy(form, state, label) {
  for (const control of form.elements) control.disabled = state;
  form.setAttribute('aria-busy', String(state));
  form.querySelector('.primary span').textContent = label;
}
if (view === 'intake') {
  const field = $('#report');
  field.oninput = () => {
    $('#counter').textContent = Array.from(field.value).length + ' / 400';
    field.setCustomValidity('');
  };
  $('#example').onclick = () => {
    field.value = ({
      B: 'I think it was a black cabin bag near the east lounge at about 6:10.',
      C: 'I lost a suitcase.',
    })[currentCase] || 'Black carry-on, east lounge, today just after six.';
    field.oninput();
    field.focus();
  };
  $('#report-form').onsubmit = async event => {
    event.preventDefault();
    if (!field.value.trim()) return field.focus();
    const form = event.target;
    error();
    busy(form, true, 'Checking report…');
    try {
      const result = await api('/claimant/report', {report: field.value, locale: 'en'});
      if (result.next === 'proof') followUp(result.question);
      else {
        $('#lead').textContent = result.question;
        $('#lead').classList.add('clarify');
      }
    } catch {
      error('We couldn’t confirm your report. Try again or reopen your demo link.');
    } finally {
      busy(form, false, 'Continue');
      if (!form.hidden) field.focus();
    }
  };
}
async function deliver() {
  $('#retry').hidden = true;
  $('#delivery').textContent = 'Sending your receipt reference to the intake agent…';
  try {
    await api('/claimant/continue', {receipt: reference});
    delivered();
  } catch {
    $('#delivery').textContent = 'Your receipt is saved. Retry the handoff without entering your detail again.';
    $('#retry').hidden = false;
  }
}
function delivered() {
  $('#delivery').textContent = 'Keep this reference for your records.';
  $('#another').hidden = mode !== 'fake';
  $('#receipt').dataset.ready = 'true';
}
function received(data) {
  reference = data.receipt;
  progress(2);
  $('#proof-form').hidden = true;
  $('#receipt').hidden = false;
  $('#reference').textContent = reference;
  $('#receipt h1').focus();
  if (data.handoff) delivered();
  else deliver();
}
if (view === 'proof') {
  $('#proof-form').onsubmit = async event => {
    event.preventDefault();
    const form = event.target;
    const field = $('#detail');
    if (!field.value.trim()) return field.focus();
    error();
    busy(form, true, 'Submitting…');
    const pending = api('/claimant/proof', {detail: field.value});
    field.value = '';
    try {
      received(await pending);
    } catch {
      error('We couldn’t confirm your submission. Refresh to check for a receipt before retrying.');
      busy(form, false, 'Submit claim');
    }
  };
  $('#copy').onclick = async () => {
    try {
      await navigator.clipboard.writeText(reference);
      $('#copy').innerHTML = icon('check');
      $('#copy').setAttribute('aria-label', 'Receipt copied');
    } catch {
      window.getSelection().selectAllChildren($('#reference'));
      error('Copy the selected receipt with your keyboard.');
    }
  };
  $('#retry').onclick = deliver;
  $('#another').onclick = async () => {
    try {
      await api('/demo', {});
      location.replace('/');
    } catch { error('Unable to start a new demo. Ask the operator for a fresh link.'); }
  };
}
function element(tag, text, cls = '') {
  const node = document.createElement(tag);
  node.className = cls;
  node.textContent = text;
  return node;
}
function reviewCard(row) {
  const article = element('article', '');
  const ctx = row.context;
  const hour = instant => new Date(Date.parse(instant) + 3600000).toISOString().slice(11, 16);
  const title = element('div', '', 'case');
  title.append(element('b', row.case), element('span', 'Case ' + row.case));
  const details = element('div', '', 'details');
  const zone = ctx?.zone === 'east_lounge' ? 'East lounge' : 'West desk';
  details.append(element('strong', ctx ? zone + ' · ' + hour(ctx.from_utc) + '–' + hour(ctx.to_utc) + ' CET' : 'Awaiting report'));
  details.append(element('span', row.summary || (ctx ? 'Waiting for the intake summary' : 'No public context yet')));
  const status = element('div', '', 'outcome');
  const verdict = {REVIEW: 'Ready for review', HOLD: 'Hold for more information'}[row.decision] || 'Pending';
  const reason = {UNIQUE: 'Unique match', NO_MATCH: 'No match', AMBIGUOUS: 'Multiple matches'}[row.reason_code];
  const badge = element('b', verdict, row.decision || 'pending');
  badge.insertAdjacentHTML('afterbegin', icon(row.decision === 'REVIEW' ? 'check' : 'clock'));
  status.append(badge, element('span', reason ? reason + (row.item_ref ? ' · Item ' + row.item_ref.slice(0, 7) : '') : 'No verification yet'));
  article.append(title, details, status);
  return article;
}
async function refresh() {
  $('#refresh').disabled = true;
  try {
    const data = await api('/staff/review');
    $('#rows').replaceChildren(...data.rows.map(reviewCard));
    error();
  } catch {
    $('#rows').replaceChildren();
    error('Staff sign-in required. Open the staff link in the private demo launcher.');
  } finally { $('#refresh').disabled = false; }
}
async function start() {
  if (ticket) await api('/session', {ticket});
  if (staff) {
    $('#refresh').onclick = refresh;
    return refresh();
  }
  let state;
  try {
    state = await api('/claimant/state');
  } catch (e) {
    if (e.message !== '401' || ticket || view !== 'intake') throw e;
    await api('/demo', {});
    state = await api('/claimant/state');
  }
  currentCase = state.case;
  if (view === 'intake') {
    if (state.status === 'RECEIVED') return location.replace('/proof');
    if (state.status === 'AWAITING_PROOF') followUp();
  } else {
    if (state.status === 'OPEN') return location.replace('/');
    if (state.status === 'RECEIVED') received(state);
    else $('#proof-form').hidden = false;
  }
}
start().catch(() => {
  if ($('#report-form')) $('#report-form').hidden = true;
  error('This view needs a fresh session. Open an unused link in the private demo launcher.');
});
