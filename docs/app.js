const $ = (selector) => document.querySelector(selector);

const picker = $('#picker');
const status = $('#status');
const result = $('#result');
const groups = $('#groups');
const notice = $('#notice');
const expand = $('#expand');

const categories = JSON.parse($('#category-data').textContent);
const categoryOf = new Map(categories.map((category, rank) => [category.name, { ...category, rank }]));

const STATUS_ORDER = { up: 0, down: 1, new: 2, removed: 3, same: 4 };
const MIN_BASELINE_AGE = 20 * 60 * 60 * 1000;
const NOTICE_PRICE = 1;

const state = { rows: [], view: 'changed', open: new Set() };

class Html extends String {}
const ESCAPES = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
const toHtml = (value) => {
  if (Array.isArray(value)) return value.map(toHtml).join('');
  if (value instanceof Html) return value;
  return String(value ?? '').replace(/[&<>"']/g, (char) => ESCAPES[char]);
};
const html = (strings, ...values) => new Html(String.raw({ raw: strings }, ...values.map(toHtml)));

const count = (n) => n.toLocaleString('en-US');
const money = (n) => `$${count(n)}`;
const signed = (n, text) => `${n > 0 ? '+' : '−'}${text}`;

const TAG = /^\s*(?:【([^】{}｛｝]{1,24})】|〈([^〉{}｛｝]{1,24})〉|\[([^\]{}｛｝]{1,24})\]|\(([^){}｛｝]{1,24})\)|(限搭機|裝機價|任搭價|客訂))\s*/;
const BODY = /^(.*?)[{｛](.*?)[}｝](.*)$/s;
const HEAD = /^(?!\d{1,2}\/)((?:\([^)]*\)|【[^】]*】|[^/(【])+)\/(.+)$/s;
const SLASH = /(?<![\dA-Za-z])(\d{1,2}\/\d{1,2})(?![\d.A-Za-z])|\s*\/\s*/g;

const splitName = (name) => {
  const tags = [];
  let rest = name.trim();
  for (let match; (match = TAG.exec(rest)) && match[0].length < rest.length;) {
    tags.push(match.slice(1).find(Boolean));
    rest = rest.slice(match[0].length);
  }

  let model;
  let spec;
  const body = BODY.exec(rest);
  if (body) {
    const [pre, mid, tail] = body.slice(1).map((part) => part.trim());
    const head = HEAD.exec(pre);
    [model, spec] = head
      ? [head[1], [head[2], mid, tail].filter(Boolean).join('/')]
      : [[pre, mid].filter(Boolean).join(' '), tail];
  } else {
    rest = rest.replace(/^[{｛]+/, '');
    [, model, spec] = HEAD.exec(rest) ?? [null, rest, ''];
  }

  if (!model.trim()) return { tags, model: name, spec: '' };
  return { tags, model: model.trim(), spec: spec.replace(/^[ /]+|[ /]+$/g, '').replace(SLASH, (_, date) => date ?? ' / ') };
};

const parseSnapshot = ({ file, mode }) => {
  const parts = /coolpc_(?<y>\d{4})(?<m>\d\d)(?<d>\d\d)_(?<h>\d\d)(?<min>\d\d)(?<s>\d\d)/.exec(file)?.groups;
  if (!parts) return [];
  const { y, m, d, h, min, s } = parts;
  const date = `${y}-${m}-${d}`;
  return [{ file, mode, date, time: `${h}:${min}`, stamp: Date.parse(`${date}T${h}:${min}:${s}+08:00`) }];
};

const csvCache = new Map();
const loadCsv = (file) => {
  if (!csvCache.has(file)) {
    csvCache.set(file, new Promise((resolve, reject) => {
      Papa.parse(`output/${file}`, {
        download: true,
        header: true,
        skipEmptyLines: true,
        complete: ({ data }) => resolve(data.filter(({ price }) => Number(price) !== NOTICE_PRICE)),
        error: (error) => {
          csvCache.delete(file);
          reject(error);
        },
      });
    }));
  }
  return csvCache.get(file);
};

let snapshots = [];
let byDate = new Map();
const byFile = (file) => snapshots.find((snapshot) => snapshot.file === file);
const fields = (side) => ({ date: picker.elements[`date${side}`], file: picker.elements[`file${side}`] });

const selectSnapshot = (side, snapshot) => {
  const { date, file } = fields(side);
  date.value = snapshot.date;
  file.replaceChildren(...byDate.get(snapshot.date).map(({ time, mode, file: value }) =>
    new Option(`${time}　${mode === 'ALL' ? '全部分類' : '主要零組件'}`, value)));
  file.value = snapshot.file;
};

const nearestDate = (value) => {
  const target = Date.parse(value);
  const distance = (date) => Math.abs(Date.parse(date) - target);
  return [...byDate.keys()].reduce((best, date) => (distance(date) < distance(best) ? date : best));
};

const rowKey = ({ category, subcategory, name }) => `${category || ''} ${subcategory || ''} ${name}`;

const buildKeyedMap = (rows) => {
  const map = new Map();
  const seen = new Map();
  for (const row of rows) {
    const key = rowKey(row);
    const nth = seen.get(key) ?? 0;
    seen.set(key, nth + 1);
    if (row.name && row.price) map.set(`${key} #${nth}`, row);
  }
  return map;
};

const compare = (rowsA, rowsB) => {
  const a = buildKeyedMap(rowsA);
  const b = buildKeyedMap(rowsB);
  const names = (map) => new Set([...map.values()].map(({ category }) => category));
  const [inA, inB] = [names(a), names(b)];
  const shared = new Set([...inA].filter((name) => inB.has(name)));
  const excluded = [...new Set([...inA, ...inB])].filter((name) => !shared.has(name));

  const rows = [...new Set([...a.keys(), ...b.keys()])].flatMap((key) => {
    const [before, after] = [a.get(key), b.get(key)];
    const { name, category = '' } = after ?? before;
    if (!shared.has(category)) return [];
    const old = before ? Number(before.price) : null;
    const now = after ? Number(after.price) : null;
    const diff = before && after ? now - old : null;
    const type = !before ? 'new' : !after ? 'removed' : diff > 0 ? 'up' : diff < 0 ? 'down' : 'same';
    const remark = after?.remark || before?.remark || '';
    return [{ name, category, old, now, diff, type, remark, pct: diff && old ? (diff / old) * 100 : null }];
  });
  return { rows, excluded, shared };
};

const LABELS = { up: '漲', down: '降', new: '新增', removed: '下架' };
const tally = (rows) => {
  const counts = { up: 0, down: 0, new: 0, removed: 0, same: 0 };
  for (const { type } of rows) counts[type] += 1;
  return counts;
};
const tone = (type) => (type === 'removed' ? 'muted' : type);
const chevron = html`<svg class="chevron chevron-down" viewBox="0 0 12 12" aria-hidden="true"><path d="m4 1.5 4.5 4.5L4 10.5"/></svg>`;

const rowHtml = ({ name, old, now, diff, pct, type, remark }) => {
  const { tags, model, spec } = splitName(name);
  const chips = [...tags, ...remark.split('/').filter(Boolean)];
  const change = diff
    ? html`<span>${signed(diff, money(Math.abs(diff)))}</span> ${pct == null ? '' : html`<span>${signed(diff, `${Math.abs(pct).toFixed(1)}%`)}</span>`}`
    : LABELS[type] ?? '';
  return html`<tr><th scope="row" class="name">${model}${chips.map((chip) => html` <span class="chip">${chip}</span>`)}</th><td class="meta">${spec}</td><td class="old">${old == null ? '' : money(old)}</td><td class="price">${now == null ? '' : money(now)}</td><td class="change ${type}">${change}</td></tr>`;
};

const tableHtml = (rows) => html`<div class="card"><table class="rows"><thead><tr><th scope="col">商品</th><th scope="col">規格</th><th scope="col">舊價格</th><th scope="col">新價格</th><th scope="col">變動</th></tr></thead><tbody>${rows.map(rowHtml)}</tbody></table></div>`;

let grouped = new Map();

const fillGroup = (details) => {
  if (details.dataset.filled) return;
  details.dataset.filled = 'true';
  const rows = grouped.get(details.dataset.category)
    .filter(({ type }) => state.view === 'all' || type !== 'same')
    .toSorted((x, y) => STATUS_ORDER[x.type] - STATUS_ORDER[y.type]
      || Math.abs(y.pct ?? 0) - Math.abs(x.pct ?? 0)
      || x.name.localeCompare(y.name, 'zh-Hant'));
  details.insertAdjacentHTML('beforeend', tableHtml(rows));
};

const syncExpand = () => {
  const all = [...groups.querySelectorAll('details[data-category]')];
  const opened = all.length > 0 && all.every(({ open }) => open);
  expand.hidden = all.length === 0;
  expand.textContent = opened ? '全部收合' : '全部展開';
  expand.dataset.action = opened ? 'close' : 'open';
};

const renderGroups = () => {
  const info = [...grouped].map(([name, rows]) => {
    const counts = tally(rows);
    const { short = name, slug, primary = false, rank = Infinity } = categoryOf.get(name) ?? {};
    return { name, short, slug, primary, rank, counts, total: rows.length, changed: rows.length - counts.same };
  }).toSorted((x, y) => y.primary - x.primary
    || (x.primary ? x.rank - y.rank : y.changed - x.changed || x.rank - y.rank));

  const listed = info.filter(({ changed }) => state.view === 'all' || changed);
  const untouched = info.filter((item) => !listed.includes(item));

  groups.innerHTML = html`${listed.map(({ name, short, counts, total }) => html`<details data-category="${name}"${state.open.has(name) ? new Html(' open') : ''}><summary><strong>${short}</strong><span class="bits">${Object.entries(LABELS).filter(([type]) => counts[type]).map(([type, label]) => html`<span class="${tone(type)}">${label} ${count(counts[type])}</span>`)}${state.view === 'all' ? html`<span class="muted">共 ${count(total)} 項</span>` : ''}</span>${chevron}</summary></details>`)}${untouched.length ? html`<details class="untouched"><summary><strong>${listed.length ? '另外 ' : ''}${untouched.length} 個分類沒有變動</strong>${chevron}</summary><p>${untouched.map(({ short, slug }, i) => html`${i ? '　' : ''}${slug ? html`<a href="c/${slug}.html">${short}</a>` : short}`)}</p></details>` : ''}`;

  groups.querySelectorAll('details[data-category][open]').forEach(fillGroup);
  syncExpand();
};

const render = ({ rows, excluded, shared }) => {
  state.rows = rows;
  grouped = Map.groupBy(rows, ({ category }) => category);
  const counts = tally(rows);
  const changed = rows.length - counts.same;

  $('#summary').textContent = changed ? `${count(changed)} 項有變動` : '價格沒有變動';
  $('#totals').innerHTML = html`${[['up', '漲價'], ['down', '降價'], ['new', '新增'], ['removed', '下架']]
    .filter(([type]) => counts[type])
    .map(([type, label]) => html`<span class="${tone(type)}">${count(counts[type])} 項${label}</span>`)}`;
  $('#all-label').textContent = `全部 ${count(rows.length)} 項`;

  notice.hidden = excluded.length === 0;
  notice.textContent = `其中一份快照只有主要零組件，所以只比較兩邊都有的 ${shared.size} 個分類。`;
  renderGroups();
};

const run = async () => {
  const files = ['A', 'B'].map((side) => fields(side).file.value);
  result.setAttribute('aria-busy', 'true');
  status.textContent = result.hidden ? '載入資料中…' : '';
  try {
    const [rowsA, rowsB] = await Promise.all(files.map(loadCsv));
    if (files.some((file, i) => file !== fields('AB'[i]).file.value)) return;
    render(compare(rowsA, rowsB));
    result.hidden = false;
    status.textContent = '';
  } catch (error) {
    console.error('Failed to load snapshots', error);
    status.textContent = '價格資料載入失敗，請再按一次「比較」。';
  } finally {
    result.removeAttribute('aria-busy');
  }
};

const init = async () => {
  try {
    const response = await fetch('crawl_history.json');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    snapshots = (await response.json()).flatMap(parseSnapshot);
    if (!snapshots.length) {
      status.textContent = '目前還沒有價格資料。';
      return;
    }

    byDate = Map.groupBy(snapshots, ({ date }) => date);
    const [latest] = snapshots;
    const baseline = snapshots.find(({ mode, stamp }) => mode === latest.mode && latest.stamp - stamp >= MIN_BASELINE_AGE)
      ?? snapshots[1] ?? latest;

    for (const [side, snapshot] of [['A', baseline], ['B', latest]]) {
      const { date } = fields(side);
      date.min = snapshots.at(-1).date;
      date.max = latest.date;
      selectSnapshot(side, snapshot);
      date.addEventListener('change', () => {
        const current = byFile(fields(side).file.value);
        const next = date.value ? byDate.get(nearestDate(date.value)) : [current];
        selectSnapshot(side, next.find(({ mode }) => mode === current.mode) ?? next[0]);
      });
    }
    await run();
  } catch (error) {
    console.error('Failed to load crawl history', error);
    status.textContent = '價格資料載入失敗，請重新整理頁面。';
  }
};

picker.addEventListener('submit', (event) => {
  event.preventDefault();
  run();
});

result.addEventListener('change', ({ target }) => {
  if (target.name !== 'view') return;
  state.view = target.value;
  renderGroups();
});

groups.addEventListener('toggle', ({ target }) => {
  const { category } = target.dataset;
  if (!category) return;
  if (target.open) {
    state.open.add(category);
    fillGroup(target);
  } else {
    state.open.delete(category);
  }
  syncExpand();
}, true);

expand.addEventListener('click', () => {
  const open = expand.dataset.action === 'open';
  for (const details of groups.querySelectorAll('details[data-category]')) details.open = open;
});

init();
