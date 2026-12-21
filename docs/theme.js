const root = document.documentElement;
const toggle = document.querySelector('.theme-toggle');
const themeColors = document.querySelectorAll('meta[name="theme-color"]');
const systemDark = matchMedia('(prefers-color-scheme: dark)');

const readSaved = () => {
  try {
    return localStorage.getItem('theme');
  } catch {
    return null;
  }
};

const apply = (theme) => {
  root.dataset.theme = theme;
  toggle.ariaChecked = String(theme === 'dark');
  for (const meta of themeColors) meta.content = theme === 'dark' ? '#161617' : '#f9f9fb';
};

const sync = () => apply(readSaved() ?? (systemDark.matches ? 'dark' : 'light'));

sync();
systemDark.addEventListener('change', sync);

toggle.addEventListener('click', () => {
  const next = root.dataset.theme === 'dark' ? 'light' : 'dark';
  apply(next);
  try {
    localStorage.setItem('theme', next);
  } catch {}
});
