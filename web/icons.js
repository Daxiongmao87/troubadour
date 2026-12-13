/* Troubadour SPA - the icon set.
   Inline SVG, stroke-based, one 24x24 grid, currentColor: an icon takes
   the colour and size of the text it sits in, in light, dark and
   forced-colors modes alike (the emoji it replaces did none of that).
   Decorative by default (aria-hidden); a control that has no visible
   text names itself with aria-label on the BUTTON, never on the glyph.
   Paths are hand-authored for this file. One classic script, one shared
   global scope (index.html); loaded before every file that draws UI. */
'use strict';

const SVG_NS = 'http://www.w3.org/2000/svg';

/* name -> list of [tag, attributes]. Every shape is stroked with the
   shared presentation attributes set on the <svg>; `fill: currentColor`
   on a shape opts it into a solid fill. */
const ICONS = {
  plus: [['path', { d: 'M12 5v14M5 12h14' }]],
  x: [['path', { d: 'M18 6 6 18M6 6l12 12' }]],
  check: [['path', { d: 'M20 6 9 17l-5-5' }]],
  menu: [['path', { d: 'M4 6h16M4 12h16M4 18h16' }]],
  more: [['circle', { cx: 5, cy: 12, r: 1.3, fill: 'currentColor' }],
    ['circle', { cx: 12, cy: 12, r: 1.3, fill: 'currentColor' }],
    ['circle', { cx: 19, cy: 12, r: 1.3, fill: 'currentColor' }]],
  settings: [['path', { d: 'M21 4h-7M10 4H3M21 12h-9M8 12H3M21 20h-5M12 20H3' }],
    ['path', { d: 'M14 2v4M8 10v4M16 18v4' }]],
  logout: [['path', { d: 'M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9' }]],
  trash: [['path', { d: 'M3 6h18M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6M10 11v6M14 11v6' }]],
  pencil: [['path', { d: 'M12 20h9M16.5 3.5a2.12 2.12 0 0 1 3 3L7 19l-4 1 1-4Z' }]],
  mic: [['path', { d: 'M9 5a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 10v1a7 7 0 0 0 14 0v-1M12 18v4M9 22h6' }]],
  paperclip: [['path', { d: 'm21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48' }]],
  send: [['path', { d: 'M12 19V5M5 12l7-7 7 7' }]],
  stop: [['rect', { x: 6, y: 6, width: 12, height: 12, rx: 2, fill: 'currentColor' }]],
  copy: [['rect', { x: 9, y: 9, width: 13, height: 13, rx: 2 }],
    ['path', { d: 'M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1' }]],
  monitor: [['rect', { x: 2, y: 3, width: 20, height: 14, rx: 2 }],
    ['path', { d: 'M8 21h8M12 17v4' }]],
  bot: [['rect', { x: 4, y: 8, width: 16, height: 12, rx: 2 }],
    ['path', { d: 'M12 8V4H8M2 14h2M20 14h2M15 13v2M9 13v2' }]],
  chat: [['path', { d: 'M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z' }]],
  feed: [['path', { d: 'M4 11a9 9 0 0 1 9 9M4 4a16 16 0 0 1 16 16' }],
    ['circle', { cx: 5, cy: 19, r: 1, fill: 'currentColor' }]],
  bulb: [['path', { d: 'M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5M9 18h6M10 22h4' }]],
  target: [['circle', { cx: 12, cy: 12, r: 10 }], ['circle', { cx: 12, cy: 12, r: 6 }],
    ['circle', { cx: 12, cy: 12, r: 2 }]],
  folder: [['path', { d: 'M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z' }]],
  shield: [['path', { d: 'M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z' }],
    ['path', { d: 'm9 12 2 2 4-4' }]],
  layers: [['path', { d: 'M12 2 2 7l10 5 10-5zM2 17l10 5 10-5M2 12l10 5 10-5' }]],
  alert: [['path', { d: 'm21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3M12 9v4M12 17h.01' }]],
  info: [['circle', { cx: 12, cy: 12, r: 10 }], ['path', { d: 'M12 16v-4M12 8h.01' }]],
  download: [['path', { d: 'M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3' }]],
  external: [['path', { d: 'M15 3h6v6M10 14 21 3M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6' }]],
  moon: [['path', { d: 'M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z' }]],
  sun: [['circle', { cx: 12, cy: 12, r: 4 }],
    ['path', { d: 'M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41' }]],
  chevron: [['path', { d: 'm6 9 6 6 6-6' }]],
  arrowDown: [['path', { d: 'M12 5v14M19 12l-7 7-7-7' }]],
  clock: [['circle', { cx: 12, cy: 12, r: 10 }], ['path', { d: 'M12 6v6l4 2' }]],
  cursor: [['path', { d: 'M4 4l7.07 17 2.51-7.39L21 11.07z' }]],
  key: [['path', { d: 'm21 2-9.6 9.6M15.5 7.5l3 3L22 7l-3-3' }],
    ['circle', { cx: 7.5, cy: 15.5, r: 5.5 }]],
  inbox: [['path', { d: 'M22 12h-6l-2 3h-4l-2-3H2M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z' }]],
  file: [['path', { d: 'M14.5 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7.5zM14 2v6h6M16 13H8M16 17H8M10 9H8' }]],
  note: [['path', { d: 'M9 18V5l12-2v13' }], ['circle', { cx: 6, cy: 18, r: 3 }],
    ['circle', { cx: 18, cy: 16, r: 3 }]],
  sparkle: [['path', { d: 'M12 3l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9zM19 16l.8 2.2L22 19l-2.2.8L19 22l-.8-2.2L16 19l2.2-.8z' }]],
  search: [['circle', { cx: 11, cy: 11, r: 8 }], ['path', { d: 'm21 21-4.3-4.3' }]],
  flag: [['path', { d: 'M4 22V4M4 4h12l-2 4 2 4H4' }]],
  hand: [['path', { d: 'M18 11V6a2 2 0 0 0-4 0M14 10V4a2 2 0 0 0-4 0v2M10 10.5V6a2 2 0 0 0-4 0v8M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.9-5.9-2.4L3.4 16a2 2 0 0 1 3.2-2.4L8 15' }]],
  hammer: [['path', { d: 'm15 12-8.5 8.5c-.83.83-2.17.83-3 0 0 0 0 0 0 0a2.12 2.12 0 0 1 0-3L12 9' }],
           ['path', { d: 'M17.64 15 22 10.64' }],
           ['path', { d: 'm20.91 11.7-1.25-1.25c-.6-.6-.93-1.4-.93-2.25v-.86L16.01 4.6a5.56 5.56 0 0 0-3.94-1.64H9l.92.82A6.18 6.18 0 0 1 12 8.4v1.56l2 2h2.47l2.26 1.91' }]],
  brain: [['path', { d: 'M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z' }],
          ['path', { d: 'M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z' }],
          ['path', { d: 'M15 13a4.5 4.5 0 0 1-3-4 4.5 4.5 0 0 1-3 4' }]],
  loader: [['path', { d: 'M21 12a9 9 0 1 1-6.219-8.56' }]],
  serverStack: [['rect', { x: 3, y: 4, width: 18, height: 6, rx: 1.5 }],
                ['rect', { x: 3, y: 14, width: 18, height: 6, rx: 1.5 }],
                ['circle', { cx: 7, cy: 7, r: 0.9, fill: 'currentColor' }],
                ['circle', { cx: 7, cy: 17, r: 0.9, fill: 'currentColor' }]],
  phoneDownload: [['rect', { x: 6, y: 2.5, width: 12, height: 19, rx: 2 }],
                  ['path', { d: 'M12 8v6M9.5 11.5 12 14l2.5-2.5' }],
                  ['path', { d: 'M11 18h2' }]],
};

/* icon(name, opts) -> <svg>. opts: size (px, default 18), cls (extra
   class names). An unknown name is a loud console error and an empty
   box of the right size, so a typo cannot collapse a layout. */
function icon(name, opts = {}) {
  const svg = document.createElementNS(SVG_NS, 'svg');
  const size = opts.size || 18;
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('width', size);
  svg.setAttribute('height', size);
  svg.setAttribute('fill', 'none');
  svg.setAttribute('stroke', 'currentColor');
  svg.setAttribute('stroke-width', '1.8');
  svg.setAttribute('stroke-linecap', 'round');
  svg.setAttribute('stroke-linejoin', 'round');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('focusable', 'false');
  svg.setAttribute('class', 'icon' + (opts.cls ? ' ' + opts.cls : ''));
  const parts = ICONS[name];
  if (!parts) { console.error('unknown icon', name); return svg; }
  for (const [tag, attrs] of parts) {
    const n = document.createElementNS(SVG_NS, tag);
    for (const k of Object.keys(attrs)) n.setAttribute(k, attrs[k]);
    svg.appendChild(n);
  }
  return svg;
}

/* labelled(btn, text, ...): replace the button's content with an icon
   followed by a text node, keeping any existing aria-label. The text
   stays real text (tests, translation, copy/paste), not an image. */
function withIcon(node, name, text, opts = {}) {
  node.textContent = '';
  node.appendChild(icon(name, opts));
  if (text) node.appendChild(el('span', 'btn__text', text));
  return node;
}

/* The wordmark tile: a rounded gradient square holding a music note. */
function brandMark(size = 30) {
  const wrap = el('span', 'brand__mark');
  wrap.style.width = wrap.style.height = size + 'px';
  wrap.appendChild(icon('note', { size: Math.round(size * 0.58) }));
  return wrap;
}
