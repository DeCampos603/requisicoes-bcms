/* BCMS · ui/v1 · aplica o tema guardado antes da primeira pintura.
   Para sites com política de segurança que bloqueia script inline (ex.: Requisições).
   Carregar SEM defer e SEM type=module, logo depois de <meta name="color-scheme">.
   Nos demais sites, o mesmo código pode ir inline no <head>. */
try {
  var t = new URLSearchParams(location.search).get('tema') || localStorage.getItem('bcms.tema');
  if (t === 'light' || t === 'dark') document.querySelector('meta[name="color-scheme"]').content = t;
} catch (e) {}
