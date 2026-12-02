/* Render model-authored data with a closed set of read-only elements. */

function cardTable(columns, rows) {
  const wrap = el('div', 'card__table');
  const table = el('table', 'md__tbl');
  const headings = el('tr');
  columns.forEach(column => {
    const cell = el('th', null, column);
    cell.scope = 'col';
    headings.appendChild(cell);
  });
  const head = el('thead');
  head.appendChild(headings);
  const body = el('tbody');
  rows.forEach(values => {
    const row = el('tr');
    values.forEach(value => row.appendChild(el('td', null, value)));
    body.appendChild(row);
  });
  table.append(head, body);
  wrap.appendChild(table);
  return wrap;
}

function svgNode(tag, attrs) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, String(value));
  return node;
}

function cardChart(component) {
  const root = el('figure', 'card__chart');
  const title = el('figcaption', null, component.label);
  const vals = component.values.slice(0, 120);
  const labels = vals.map((_, i) => component.labels?.[i] ?? String(i + 1));
  const sparkline = component.type === 'sparkline';
  const width = 360;
  const height = sparkline ? 66 : 146;
  const hi = Math.max(0, ...vals);
  const lo = Math.min(0, ...vals);
  const span = hi - lo || 1;
  const cell = (width - 24) / Math.max(vals.length, 1);
  const px = i => 12 + (i + .5) * cell;
  const py = y => height - 10 - (y - lo) * (height - 20) / span;
  const base = py(0);
  const points = vals.map((value, i) => `${px(i)},${py(value)}`);
  const svg = svgNode('svg', { viewBox: `0 0 ${width} ${height}`, 'aria-hidden': 'true' });
  svg.appendChild(svgNode('line', { x1: 8, x2: width - 8, y1: base, y2: base,
    class: 'card__axis' }));
  if (component.kind === 'bar') {
    vals.forEach((value, i) => svg.appendChild(svgNode('rect', {
      x: px(i) - cell * .36, y: Math.min(py(value), base),
      width: cell * .72, height: Math.max(1, Math.abs(base - py(value))),
      class: 'card__plot-fill',
    })));
  } else {
    if (component.kind === 'area') {
      svg.appendChild(svgNode('polygon', {
        points: `${px(0)},${base} ${points.join(' ')} ${px(vals.length - 1)},${base}`,
        class: 'card__plot-area',
      }));
    }
    svg.appendChild(svgNode('polyline', { points: points.join(' '), class: 'card__plot' }));
    if (!sparkline) vals.forEach((value, i) => svg.appendChild(svgNode('circle', {
      cx: px(i), cy: py(value), r: 2, class: 'card__plot-fill',
    })));
  }
  const data = el('details');
  data.appendChild(el('summary', null, 'Chart data'));
  const rows = vals.map((value, i) => [labels[i], String(value)]);
  data.append(cardTable(['Label', 'Value'], rows),
    copyBtn('chart data', ['Label\tValue', ...rows.map(row => row.join('\t'))].join('\n')));
  root.append(title, svg);
  if (component.sampled_from) root.appendChild(el('p', 'card__sample',
    `Showing ${vals.length} of ${component.sampled_from} points.`));
  root.appendChild(data);
  return root;
}

function cardFallback(component) {
  const error = el('details', 'card__unsupported');
  error.append(el('summary', null, `Unsupported component: ${component?.type || 'unknown'}`),
    el('pre', null, JSON.stringify(component, null, 2).slice(0, 12000)));
  return error;
}

function cardIndicator(component, tag) {
  const group = el('div', 'card__indicator');
  const title = el('span', null, component.label);
  const meter = el(tag);
  meter.max = 100;
  meter.value = component.value;
  meter.setAttribute('aria-label', component.label);
  group.append(title, meter, el('span', null, `${component.value}%`));
  return group;
}

const CARD_RENDERERS = {
  text: c => el(c.style === 'heading' ? 'h4' : 'p', `card__text card__text--${c.style || 'body'}`, c.text),
  stat(c) {
    const stat = el('div', 'card__stat');
    stat.append(el('span', 'card__label', c.label), el('strong', null, c.value));
    if (c.detail) stat.appendChild(el('small', null, c.detail));
    return stat;
  },
  factset(c) {
    const facts = el('dl', 'card__facts');
    c.facts.forEach(fact => facts.append(el('dt', null, fact.label), el('dd', null, fact.value)));
    return facts;
  },
  table: c => cardTable(c.columns, c.rows),
  image(c) {
    if (!['attachment', 'artifact'].includes(c.source)
        || !Number.isSafeInteger(c.id) || c.id < 1) return cardFallback(c);
    const fig = el('figure', 'card__image');
    const img = el('img');
    img.src = `/api/${c.source}s/${c.id}/raw?inline=1`;
    img.alt = c.alt;
    img.loading = 'lazy';
    fig.appendChild(img);
    if (c.caption) fig.appendChild(el('figcaption', null, c.caption));
    return fig;
  },
  badge: c => el('span', `chip card__badge card__badge--${c.tone || 'neutral'}`, c.text),
  progress: c => cardIndicator(c, 'progress'),
  gauge: c => cardIndicator(c, 'meter'),
  sparkline: cardChart,
  chart: cardChart,
  divider: () => el('hr', 'card__divider'),
  container(c, depth) {
    const group = el('div', `card__layout card__layout--${c.layout || 'stack'}`);
    c.children.forEach(child => group.appendChild(renderComponent(child, depth + 1)));
    return group;
  },
};

function renderComponent(component, depth) {
  const render = component && Object.hasOwn(CARD_RENDERERS, component.type)
    && CARD_RENDERERS[component.type];
  if (!render || depth > 8) return cardFallback(component || {});
  try { return render(component, depth); }
  catch (_error) { return cardFallback(component); }
}

/** Render a stored card or make an incompatible version visible. */
function renderCard(spec) {
  const size = ['inline', 'normal', 'wide'].includes(spec?.size) ? spec.size : 'normal';
  const root = el('article', `chat-card chat-card--${size}`);
  if (spec?.version !== 1 || !Array.isArray(spec.components)) {
    root.appendChild(cardFallback(spec || {}));
    return root;
  }
  if (spec.title) root.appendChild(el('h3', null, spec.title));
  spec.components.forEach(component => root.appendChild(renderComponent(component, 0)));
  return root;
}
