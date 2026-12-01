# Regras de Negócio — Requisições de Empenho & Consulta Acervo BCMS

- **Sincronização obrigatória com Consulta Acervo e Cloud Run:**
  - Sempre que atualizar dados ou publicar `Requisicoes-Empenho-BCMS` no Cloud Run (`requisicoes-bcms`, `southamerica-east1`), executar a atualização do banco unificado (`Acervo-Empenhos-BCMS-2026/banco_consulta_bcms.json`) e o `rebuild_map` na ponte Google Apps Script.
  - Integração automatizada em `app/importadores.py` (`todos` e etapa `consulta_acervo`), `app/anexos.py` (pós-upload local) e `publicar_cloudrun.bat`, chamando `Consulta-Acervo-BCMS/scripts/gerar_banco_consulta.py` e `notificar_ponte_apps_script()` com `Consulta-Acervo-BCMS/.env`.
- **Sigilo LGPD em pagamentos diretos a militares (obrigatório na origem, servidor e frontend):**
  - Empenhos com favorecido CPF (indenização, ajuda de custo, diárias) e NCs nominativas com CPF válido (regex `(?<!\d)...(?!\d)` + validação Módulo 11 em `Consulta-Acervo-BCMS/scripts/gerar_banco_consulta.py`) devem ter dados pessoais, CPF, valores monetários, descrição/itens e PDFs ocultados na origem (`schema 1.1.0`, `sigilo_lgpd=true`, `valores=null`, `chaves_restritas_lgpd`) e bloqueados em `google-apps-script/Code.gs`, `scripts/servidor_local.py` e no frontend.
- **UI/UX:** stepper híbrido responsivo e botões transacionais com `aria-busy` anti-duplo clique e carregamento zero-CLS.
