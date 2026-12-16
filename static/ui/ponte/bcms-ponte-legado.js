/* BCMS · ponte do tema antigo para a ui/v1 (provisória, fases A e B do PLANO-TEMA-UNIFICADO.md)
   Carregar SEM defer, no <head>, depois do script inicial da ui/v1 (inline ou
   bcms-tema-inicio.js) e antes do CSS do site:

     <meta name="color-scheme" content="light dark">
     <script src="ui/v1/bcms-tema-inicio.js"></script>
     <script src="ui/ponte/bcms-ponte-legado.js"></script>
     <link rel="stylesheet" href="...css do site...">
     <script src="ui/v1/bcms-tema.js" defer></script>

   Faz duas coisas enquanto o site ainda tem CSS escrito para [data-theme]:
   1. Uma vez por domínio, converte as chaves de tema antigas em bcms.tema.
   2. Espelha o tema da ui/v1 (<meta name="color-scheme">) em <html data-theme>,
      para o CSS antigo continuar valendo sem mudar uma linha.
   Sai do site na fase C, quando nenhum seletor [data-theme] sobrar. */
(() => {
  'use strict';

  const CHAVE = 'bcms.tema';
  const MIGRADO = 'bcms.tema.migrado';
  const meta = document.querySelector('meta[name="color-scheme"]');
  if (!meta) return;

  /* Chaves antigas, conferidas no código em 15/12/2026.
     gravaAoAbrir: o sistema gravava a chave toda vez que a página abria, com "dark"
     de padrão. Nesses, um "dark" guardado não prova que a pessoa escolheu escuro. */
  const LEGADO = [
    { chave: 'bcms-pregoes-theme', sistema: 'Capacidade de Empenho', gravaAoAbrir: false },
    { chave: 'bcms-theme', sistema: 'Pregões no PNCP', gravaAoAbrir: false },
    { chave: 'sicof_theme', sistema: 'Crédito', gravaAoAbrir: true },
    { chave: 'bcms_consulta_theme', sistema: 'Acervo', gravaAoAbrir: true },
    { chave: 'theme', sistema: 'Liquidação', gravaAoAbrir: false }, // nome genérico: outro site do domínio pode usar
    { chave: 'reqemp.tema', sistema: 'Requisições', gravaAoAbrir: false }, // outro domínio (Cloud Run)
  ];
  const NORMALIZA = { light: 'light', dark: 'dark', claro: 'light', escuro: 'dark' };

  function ler(chave) {
    try {
      return localStorage.getItem(chave);
    } catch {
      return null;
    }
  }

  function gravar(chave, valor) {
    try {
      localStorage.setItem(chave, valor);
    } catch {
      /* Armazenamento bloqueado: a migração roda de novo na próxima visita, sem dano. */
    }
  }

  /**
   * Decide o tema a partir das chaves antigas encontradas neste domínio.
   * @param {{chave: string, sistema: string, tema: 'light'|'dark', gravaAoAbrir: boolean}[]} achados
   *   só as chaves presentes e com valor reconhecido, na ordem da tabela LEGADO
   * @returns {'light'|'dark'|null} null = não grava nada e o site segue o sistema operacional
   */
  function escolherTemaLegado(achados) {
    // Decisão de 15/12/2026: as escolhas antigas não migram. Todo mundo começa copiando o
    // tema do Windows; quem quiser outro clica uma vez no botão e a escolha passa a valer
    // em todos os sistemas do domínio.
    void achados;
    return null;
  }

  function migrar() {
    if (ler(MIGRADO)) return;
    // Escolha nova manda: tema vindo do portal pelo endereço, ou já gravado na chave nova.
    const salvo = ler(CHAVE);
    const temEscolhaNova =
      new URLSearchParams(location.search).has('tema') || salvo === 'light' || salvo === 'dark';
    if (!temEscolhaNova) {
      const achados = LEGADO.flatMap(({ chave, sistema, gravaAoAbrir }) => {
        const tema = NORMALIZA[ler(chave)];
        return tema ? [{ chave, sistema, tema, gravaAoAbrir }] : [];
      });
      const tema = escolherTemaLegado(achados);
      if (tema === 'light' || tema === 'dark') {
        gravar(CHAVE, tema);
        meta.content = tema;
      }
    }
    // As chaves antigas ficam: sistemas ainda não migrados continuam lendo as suas.
    gravar(MIGRADO, '1');
  }

  const sistemaEscuro = matchMedia('(prefers-color-scheme: dark)');

  function espelhar() {
    const t =
      meta.content === 'light' || meta.content === 'dark'
        ? meta.content
        : sistemaEscuro.matches
          ? 'dark'
          : 'light';
    if (document.documentElement.dataset.theme !== t) {
      document.documentElement.dataset.theme = t;
    }
  }

  migrar();
  espelhar();
  // bcms-tema.js avisa a cada troca (botão, ?tema=, outra aba). O SO mudar não gera aviso nele.
  document.addEventListener('bcms:tema', espelhar);
  sistemaEscuro.addEventListener('change', () => {
    espelhar();
    if (meta.content !== 'light' && meta.content !== 'dark') {
      document.dispatchEvent(
        new CustomEvent('bcms:tema', {
          detail: { tema: sistemaEscuro.matches ? 'dark' : 'light' },
        }),
      );
    }
  });
})();
