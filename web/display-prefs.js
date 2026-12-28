/* Troubadour SPA - display preferences: theme, reduced motion and the Reasoning
   labels. Split from core.js, which loads first. */
'use strict';

/* The one owner of the theme switch: the sidebar button and the
   Settings checkbox both call it. */
function setTheme(dark) {
  state.theme = dark ? 'dark' : 'light';
  localStorage.setItem('tb-theme', state.theme);
  document.documentElement.classList.toggle('dark', dark);
  document.querySelectorAll('.theme-toggle').forEach((b) => {
    b.setAttribute('aria-pressed', String(dark));
    b.replaceChildren(icon(dark ? 'sun' : 'moon', { size: 17 }));
    b.title = dark ? 'Switch to light mode' : 'Switch to dark mode';
  });
}

/* Keep CSS and script-driven motion on the same effective preference. */
const motionQuery = matchMedia('(prefers-reduced-motion: reduce)');
const motionChoices = ['system', 'on', 'off'];
let motionMode = localStorage.getItem('tb-motion');
if (!motionChoices.includes(motionMode)) motionMode = 'system';

function reduceMotion() {
  return motionMode === 'on' || (motionMode === 'system' && motionQuery.matches);
}

function applyMotion() {
  const reduced = reduceMotion();
  const root = document.documentElement;
  if (root.classList.contains('reduce-motion') === reduced) return;
  root.classList.toggle('reduce-motion', reduced);
  document.dispatchEvent(new Event('tb-motion-change'));
}

function setMotion(mode) {
  motionMode = mode;
  localStorage.setItem('tb-motion', mode);
  applyMotion();
}

if (motionQuery.addEventListener) motionQuery.addEventListener('change', applyMotion);
else motionQuery.addListener(applyMotion);
applyMotion();

/* The displayed Reasoning labels are shared; these values also go over the API. */
function fillReasoningOptions(select, current) {
  for (const [value, label] of [['off', 'Hidden'], ['collapsed', 'Collapsed'], ['expanded', 'Expanded']]) {
    const option = el('option', null, label);
    option.value = value;
    option.selected = (current || 'collapsed') === value;
    select.appendChild(option);
  }
}
