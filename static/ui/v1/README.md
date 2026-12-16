# Base visual BCMS · ui/v1

Cores, componentes e tema claro/escuro comuns aos sistemas do portal. Paleta "Petróleo e mostarda" (15/12/2026). Versão congelada: mudança que quebra visual vira `ui/v2`, e cada site migra quando quiser.

## Como usar num site

Copie a pasta `ui/v1` para dentro do site (a versão é congelada, então a cópia não fica velha) e, no `<head>`, nesta ordem:

```html
<meta name="color-scheme" content="light dark">
<script>try{var t=new URLSearchParams(location.search).get("tema")||localStorage.getItem("bcms.tema");if(t==="light"||t==="dark")document.querySelector('meta[name="color-scheme"]').content=t}catch(e){}</script>
<link rel="stylesheet" href="ui/v1/bcms-tokens.css">
<link rel="stylesheet" href="ui/v1/bcms-base.css">
<script src="ui/v1/bcms-tema.js" defer></script>
```

- O script inline vem **logo depois** do `<meta>` e sem `defer`: aplica o tema antes da primeira pintura (sem "piscar" o tema errado).
- Site com política de segurança que bloqueia script inline (Requisições): troque o inline por `<script src="ui/v1/bcms-tema-inicio.js"></script>`.
- Por que cópia e não link para o portal: o site não cai se o portal cair ou mudar de endereço. Se mesmo assim quiser carregar do portal, a Vercel já libera CORS em `/ui/` (as fontes exigem).
- Botão de tema: qualquer `<button data-bcms-tema>`. O modelo com os dois ícones está em `index.html` do portal (`.bcms-tema-botao`).

## Tema

| Valor em `localStorage["bcms.tema"]` | Efeito |
|---|---|
| (nenhum) | segue o sistema operacional |
| `light` / `dark` | fixa a escolha |

`localStorage` é por domínio: os sites em `decampos603.github.io` dividem o mesmo, mas o portal (Vercel) e o Requisições (Cloud Run) não. Por isso o portal leva a escolha pelo endereço em todo link: `?tema=light`, `?tema=dark` ou `?tema=sistema`, e `bcms-tema.js` grava o que chegar. `BCMS_TEMA.comTema(url)` monta esse endereço.

As cores usam `light-dark()`. O CSS mapeia o `<meta>` para `color-scheme`; sem isso o `<meta>` sozinho não muda nada.

## Componentes (`bcms-base.css`)

`.bcms-btn` (`--principal` em mostarda), `.bcms-campo` + `.bcms-entrada` (16 px, sem zoom no iOS), `.bcms-selo[data-estado=ok|alerta|perigo|carregando]`, `.bcms-esqueleto`, `.bcms-tabela-rolagem` + `.bcms-tabela` (primeira coluna fixa, nada some no celular), `.bcms-aviso` (toast com entrada nativa), `.bcms-vh`, `.bcms-pular`, `.bcms-tema-botao`.

## Regras

- Destaque mostarda só em botão principal, item ativo e detalhe (10%).
- Movimento só com `transform`/`opacity`, nada em loop além de indicador de carregamento, e tudo dentro de `prefers-reduced-motion: no-preference`.
- Contraste AA nos dois modos; anel de foco com 3:1.

## Fonte

Inter 400/600/700 em `fontes/` (SIL Open Font License 1.1, ver `fontes/OFL.txt`).
