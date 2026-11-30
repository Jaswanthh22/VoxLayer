const queryText = document.querySelector('#queryText');
const demoQueries = [
  '“Which customers drove the most revenue this month?”',
  '“Which products are running low on stock?”',
  '“Compare this month’s sales with last month.”'
];
let queryIndex = 0;

setInterval(() => {
  queryIndex = (queryIndex + 1) % demoQueries.length;
  queryText.classList.add('is-changing');
  setTimeout(() => {
    queryText.textContent = demoQueries[queryIndex];
    queryText.classList.remove('is-changing');
  }, 220);
}, 4200);

const menuToggle = document.querySelector('.menu-toggle');
const header = document.querySelector('.site-header');
menuToggle.addEventListener('click', () => {
  const isOpen = header.classList.toggle('menu-open');
  menuToggle.setAttribute('aria-expanded', isOpen);
});

document.querySelectorAll('.desktop-nav a').forEach((link) => {
  link.addEventListener('click', () => {
    header.classList.remove('menu-open');
    menuToggle.setAttribute('aria-expanded', 'false');
  });
});
