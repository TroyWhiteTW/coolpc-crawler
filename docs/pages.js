const input = document.querySelector('#filter');
const output = document.querySelector('#filter-status');
const empty = document.querySelector('#filter-empty');
const subs = document.querySelector('#subs');

const normalize = (text) => text.normalize('NFKC').toLowerCase();

const blocks = [...document.querySelectorAll('.sub')].map((block) => {
  const [title, count] = block.querySelector('h3').children;
  const link = subs?.querySelector(`a[href="#${block.id}"]`);
  const rows = [...block.querySelectorAll('tbody tr')].map((row) => ({
    row,
    text: normalize(`${title.textContent} ${row.textContent}`),
  }));
  return { block, count, rows, item: link?.parentElement, badge: link?.lastElementChild };
});
const total = blocks.reduce((sum, { rows }) => sum + rows.length, 0);

const applyFilter = () => {
  const terms = normalize(input.value).split(/\s+/).filter(Boolean);
  const active = terms.length > 0;
  let shown = 0;

  for (const { block, count, rows, item, badge } of blocks) {
    let hits = 0;
    for (const { row, text } of rows) {
      const hit = terms.every((term) => text.includes(term));
      row.hidden = !hit;
      hits += hit;
    }
    shown += hits;
    block.hidden = hits === 0;
    count.textContent = active ? `${hits} / ${rows.length} 項` : `${rows.length} 項`;
    item?.classList.toggle('hit', active && hits > 0);
    item?.classList.toggle('miss', active && hits === 0);
    if (badge) badge.textContent = active && hits ? hits : rows.length;
  }

  output.textContent = active ? `${shown} / ${total} 項` : '';
  empty.hidden = shown > 0;
  empty.textContent = shown ? '' : `找不到「${input.value.trim()}」，換個型號或關鍵字試試。`;
};

input.addEventListener('input', applyFilter);
window.addEventListener('pageshow', () => input.value && applyFilter());

subs?.addEventListener('click', ({ target }) => {
  if (target.closest('a') && subs.matches(':popover-open')) subs.hidePopover();
});
