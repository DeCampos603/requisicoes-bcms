/* BCMS · base visual ui/v1 · tema claro/escuro
   Carregar com defer. O <head> de cada site precisa, logo depois do
   <meta name="color-scheme" content="light dark">, do trecho que evita o "piscar"
   do tema errado (bcms-tema-inicio.js, ou o mesmo código inline).

   Modelo (três estados, dois visíveis no botão):
   - sem valor guardado  -> segue o sistema operacional (<meta> = "light dark")
   - "light" ou "dark"   -> escolha do usuário, guardada em localStorage["bcms.tema"]

   localStorage é por domínio. Os sites em decampos603.github.io dividem o mesmo;
   o portal (Vercel) e o Requisições (Cloud Run) não. Por isso o portal passa a
   escolha pelo endereço em todo link: ?tema=light|dark|sistema. */
(() => {
  'use strict';

  const CHAVE = 'bcms.tema';
  const VALIDOS = new Set(['light', 'dark']);
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (!meta) return;

  const sistemaEscuro = matchMedia('(prefers-color-scheme: dark)');
  const semMovimento = matchMedia('(prefers-reduced-motion: reduce)');

  function lerGuardado() {
    try {
      const v = localStorage.getItem(CHAVE);
      return VALIDOS.has(v) ? v : null;
    } catch {
      return null;
    }
  }

  function guardar(valor) {
    try {
      if (valor) localStorage.setItem(CHAVE, valor);
      else localStorage.removeItem(CHAVE);
    } catch {
      /* Armazenamento bloqueado: o tema ainda muda, só não é lembrado. */
    }
  }

  const temaDoSistema = () => (sistemaEscuro.matches ? 'dark' : 'light');
  const temaNaTela = () => (VALIDOS.has(meta.content) ? meta.content : temaDoSistema());

  /** Põe o valor no <meta> (null = seguir o sistema) e avisa quem estiver ouvindo. */
  function aplicar(valor) {
    meta.content = VALIDOS.has(valor) ? valor : 'light dark';
    document.dispatchEvent(new CustomEvent('bcms:tema', { detail: { tema: temaNaTela() } }));
  }

  /**
   * Clique no botão de tema: vai para o oposto do que está na tela.
   * Se o destino coincide com o sistema, apaga a escolha (volta a seguir o sistema);
   * senão grava. Assim a escolha nunca fica "presa" num valor igual ao do sistema.
   */
  function alternarTema() {
    const destino = temaNaTela() === 'dark' ? 'light' : 'dark';
    const valor = destino === temaDoSistema() ? null : destino;
    guardar(valor);
    aplicar(valor);
  }

  function alternarComTransicao(botao) {
    if (!document.startViewTransition || semMovimento.matches) {
      alternarTema();
      return;
    }
    const r = botao.getBoundingClientRect();
    const raiz = document.documentElement.style;
    raiz.setProperty('--bcms-vt-x', `${r.left + r.width / 2}px`);
    raiz.setProperty('--bcms-vt-y', `${r.top + r.height / 2}px`);
    const html = document.documentElement;
    html.classList.add('bcms-trocando-tema');
    document
      .startViewTransition(alternarTema)
      .finished.finally(() => html.classList.remove('bcms-trocando-tema'));
  }

  // Tema vindo pelo endereço (ex.: link do portal para o Requisições).
  const doEndereco = new URLSearchParams(location.search).get('tema');
  if (doEndereco === 'sistema') {
    guardar(null);
    aplicar(null);
  } else if (VALIDOS.has(doEndereco)) {
    guardar(doEndereco);
    aplicar(doEndereco);
  }

  document.addEventListener('click', (e) => {
    const botao = e.target instanceof Element ? e.target.closest('[data-bcms-tema]') : null;
    if (botao) alternarComTransicao(botao);
  });

  // Outra aba do mesmo domínio trocou o tema: acompanha.
  window.addEventListener('storage', (e) => {
    if (e.key === CHAVE) aplicar(VALIDOS.has(e.newValue) ? e.newValue : null);
  });

  window.BCMS_TEMA = Object.freeze({
    alternar: alternarTema,
    atual: temaNaTela,
    /** Endereço de um sistema em outro domínio levando a escolha de tema. */
    comTema(url) {
      const u = new URL(url, location.href);
      u.searchParams.set('tema', lerGuardado() ?? 'sistema');
      return u.href;
    },
  });
})();
