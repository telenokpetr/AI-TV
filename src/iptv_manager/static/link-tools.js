// The NAS also serves plain HTTP, where the modern Clipboard API is unavailable.
window.copyIptvLink = async function (text, input) {
  if (!text) throw new Error('Ссылка ещё не готова');
  if (navigator.clipboard && window.isSecureContext) {
    try { await navigator.clipboard.writeText(text); return; } catch { /* use selection */ }
  }
  const buffer = document.createElement('textarea');
  buffer.className = 'clipboard-buffer';
  buffer.value = text;
  buffer.setAttribute('readonly', '');
  document.body.append(buffer);
  buffer.select();
  let copied = false;
  try { copied = document.execCommand('copy'); } finally { buffer.remove(); }
  if (!copied) {
    if (input) { input.focus(); input.select(); }
    throw new Error('Ссылка выделена. Нажмите Ctrl+C или выберите «Копировать».');
  }
};
