// ClearOps — minimal UI helpers. Loaded once in <head>; with Turbo the page
// body is swapped on navigation, so per-page setup runs on `turbo:load`.
function dlg(id) {
  var d = document.getElementById(id);
  if (d) d.showModal();
}
document.addEventListener('click', function (e) {
  // close a dialog when its backdrop is clicked
  if (e.target.tagName === 'DIALOG') e.target.close();
});

// Mobile / tablet: the sidebar collapses into a top bar with a menu button.
function toggleMenu(btn) {
  var sidebar = document.getElementById('sidebar');
  var open = sidebar.classList.toggle('open');
  btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}

// Wide tables scroll sideways inside their card on small screens instead of
// stretching the whole page.
function wrapTables() {
  document.querySelectorAll('table.list').forEach(function (table) {
    if (table.parentElement.classList.contains('table-scroll')) return;
    var wrap = document.createElement('div');
    wrap.className = 'table-scroll';
    table.parentNode.insertBefore(wrap, table);
    wrap.appendChild(table);
  });
}
document.addEventListener('turbo:load', wrapTables);
document.addEventListener('turbo:render', wrapTables);
document.addEventListener('DOMContentLoaded', wrapTables);  // if Turbo fails to load

// Don't keep open dialogs or an open mobile menu in Turbo's page cache, or
// they would reappear when the user goes back.
document.addEventListener('turbo:before-cache', function () {
  document.querySelectorAll('dialog[open]').forEach(function (d) { d.close(); });
  var sidebar = document.getElementById('sidebar');
  if (sidebar) sidebar.classList.remove('open');
});

// While a form is being sent, disable its submit button so a double click
// can't submit twice.
document.addEventListener('turbo:submit-start', function (e) {
  var b = e.detail.formSubmission.submitter;
  if (b) b.disabled = true;
});
document.addEventListener('turbo:submit-end', function (e) {
  var b = e.detail.formSubmission.submitter;
  if (b) b.disabled = false;
  if (e.detail.success) {
    document.querySelectorAll('dialog[open]').forEach(function (d) { d.close(); });
  }
});

if (window.Turbo) Turbo.setProgressBarDelay(150);
document.addEventListener('DOMContentLoaded', function () {
  if (window.Turbo) Turbo.setProgressBarDelay(150);
});
