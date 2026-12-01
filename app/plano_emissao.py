# -*- coding: utf-8 -*-
"""Plano de emissão (Compras.gov.br Contratos > Minuta de Empenho) e catálogo de erros da emissão.

O plano é tudo o que a emissão precisa digitar, já conferido pelo motor de regras: uma minuta por compra
(pregão, dispensa, inexigibilidade ou contrato) e, dentro dela, uma NE por fornecedor (ou o reforço da NE
inicial). Quem executa (macros no navegador, skill /emitir-ne ou o próprio usuário) só segue o plano; diante
de qualquer mensagem na tela, consulta `diagnosticar(texto)` e faz o que o catálogo manda.

Regra de ouro do catálogo: ajuste automático só no que não muda a despesa (trocar UG emitente, atualizar o
saldo da célula). Valor, quantidade, fornecedor e o botão "Emitir Empenho SIAFI" são sempre do usuário.

Fontes: Manual Contratos.gov.br v1.45.0 (págs. 113-125) e observação das emissões de 01/12/2026.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from decimal import Decimal

from . import classificacao

VERSAO = 1
LOCAL_ENTREGA = "Estrada São Pedro de Alcântara, 3506 - Realengo / Vila Militar (BCMS)"  # padrão do usuário, 01/12/2026
AMPARO_LEGAL = "Lei 14.133/2021"  # texto exato da opção: conferir na tela (não está no manual)
CERTIDOES_EXIGIDAS = ["SICAF", "TCU_CONSOLIDADA", "CNJ_IMPROBIDADE"]

# Texto da opção "Modalidade" no Fluxo 1 (selecionar pelo texto, não pelo value: o value "76" do pregão é interno)
MODALIDADE_OPCAO = {"PREGAO": "Pregão", "DISPENSA": "Dispensa", "INEXIGIBILIDADE": "Inexigibilidade"}


def _maiusc(txt: str) -> str:
    """Caixa alta sem acento (padrão das descrições de NE do BCMS)."""
    return unicodedata.normalize("NFKD", txt or "").encode("ascii", "ignore").decode("ascii").upper().strip()


def _s(x) -> str | None:
    return None if x is None else (format(x, "f") if isinstance(x, Decimal) else str(x))


def _diex_curto(diex: str | None) -> str:
    """'88-ALMOX/Cmdo/BCMS' → '88 ALMOX'."""
    m = re.match(r"\s*(\d+)\s*[-–]\s*([^/]+)", diex or "")
    return f"{m.group(1)} {_maiusc(m.group(2))}" if m else _maiusc(diex or "")


def _nome_subitem(nd: str, si: str) -> str:
    try:
        for x in classificacao.subitens_do_elemento(nd):
            if x["subitem"] == str(si).zfill(2):
                return _maiusc(x["nome"])
    except Exception:  # noqa: BLE001 — sem a base de classificação, a descrição sai só com o número do subitem
        pass
    return ""


def descricao_ne(nd: str, sis: list[str], objeto: str | None, diex: str | None, modalidade: str,
                 numero: str | None, ugg: str | None, nc: str | None, contrato: str | None = None) -> str:
    """Padrão do usuário (01/12/2026): ND da NC + subitens + objeto + DIEx + compra + NC.
    Ex.: '339030 26 AQS DE MATERIAL ELETRICO E ELETRONICO CONFORME DIEX REQUISITORIO 88 ALMOX PREGAO UGP 90003/2025 160486 2026NC001540'."""
    sis = sorted({str(s).zfill(2) for s in sis if s})
    nomes = [n for n in (_nome_subitem(nd, s) for s in sis) if n]
    servico = objeto == "SERVICO"
    verbo = "CONTRATACAO DE" if servico else "AQS DE"
    objeto_txt = " E ".join(nomes) or ("SERVICO" if servico else "MATERIAL")
    compra = f"CONTRATO {contrato}" if modalidade == "CONTRATO" else f"{_maiusc(MODALIDADE_OPCAO.get(modalidade, modalidade))} UGP {numero} {ugg}"
    partes = [nd, " ".join(sis), verbo, objeto_txt, "CONFORME DIEX REQUISITORIO", _diex_curto(diex), compra, nc or ""]
    return re.sub(r"\s+", " ", " ".join(p for p in partes if p)).strip()


def _minuta(k: int, lic: dict, forns: list[dict], n: dict, fonte: dict | None) -> dict:
    modalidade = lic.get("modalidade") or "PREGAO"
    contrato = n.get("contrato") or {}
    tem_contrato = modalidade == "CONTRATO" or bool(contrato.get("possui"))
    cab = n.get("cabecalho") or {}
    adesao = bool(n.get("adesao")) or lic.get("tipo_unidade") == "NAO_PARTICIPANTE"
    empenhos = []
    for f in forns:
        itens, reforco = [], False
        for it in f.get("itens") or []:
            ja = it.get("ja_empenhada") or Decimal(0)
            falta = (it.get("qtde") or Decimal(0)) - ja
            if falta <= 0:
                continue  # item já todo empenhado na NE inicial
            reforco = reforco or ja > 0
            vu = it.get("valor_unit")
            itens.append({"item": it.get("item"), "si": it.get("si"), "qtde": _s(falta), "valor_unit": _s(vu),
                          "total": _s((falta * vu).quantize(Decimal("0.01"))) if vu is not None else None,
                          "ja_empenhada": _s(ja) if ja > 0 else None})
        if not itens:
            continue
        total = sum((Decimal(i["total"]) for i in itens if i["total"]), Decimal(0))
        nd = (fonte or {}).get("nd") or ""
        empenhos.append({
            "fornecedor": {"cnpj": f.get("cnpj"), "nome": f.get("nome")},
            "operacao": "REFORCO" if reforco else "NOVA_NE",
            "ne_inicial": f.get("ne_inicial") if reforco else None,
            "itens": itens, "total": _s(total),
            "descricao": descricao_ne(nd, [i["si"] for i in itens], n.get("objeto"), cab.get("diex"), modalidade,
                                      lic.get("numero"), lic.get("ugg"), (fonte or {}).get("nc"),
                                      contrato.get("numero") if tem_contrato else None),
        })
    pre = []
    if adesao:
        pre.append("Adesão: só seguir com a adesão já aceita pelo gerenciador e pelo fornecedor no sistema.")
    if any(e["operacao"] == "REFORCO" for e in empenhos):
        pre.append("Reforço: feito em Alterar Empenho > Adicionar Alteração (manual pp. 121-122), não por minuta nova.")
    return {
        "k": k,
        "tipo_minuta": "CONTRATO" if tem_contrato else "COMPRA",
        "modalidade": modalidade,
        "modalidade_opcao": MODALIDADE_OPCAO.get(modalidade),
        "unidade_compra": lic.get("ugg"),
        "numero_ano": lic.get("numero"),
        "contrato_numero": contrato.get("numero") if tem_contrato else None,
        "nome_om": lic.get("nome_om"),
        "adesao": adesao,
        "precondicoes": pre,
        "empenhos": empenhos,
    }


def montar_plano(av) -> dict:
    """Plano a partir de uma Avaliacao de requisição SEM erro (quem chama confere `av.erros` antes)."""
    if av.erros:
        raise ValueError("Requisição com erro: corrija antes de montar o plano de emissão.")
    n = av.norm
    cab = n.get("cabecalho") or {}
    fontes = n.get("fontes") or ([n["fonte"]] if n.get("fonte") else [])
    fonte = fontes[0] if fontes else None
    blocos = n.get("licitacoes") or [{"licitacao": n.get("licitacao") or {}, "fornecedores": n.get("fornecedores") or []}]
    minutas = [m for m in (_minuta(k, b["licitacao"] or {}, b["fornecedores"] or [], n, fonte) for k, b in enumerate(blocos, 1))
               if m["empenhos"]]
    avisos = []
    if len(fontes) > 1:
        avisos.append("Mais de uma NC: escolher na tela a célula de cada NE (o plano usa a 1ª NC na descrição).")
    forn_unicos = {e["fornecedor"]["cnpj"]: e["fornecedor"]["nome"] for m in minutas for e in m["empenhos"]}
    te = n.get("tipo_empenho") or {}
    return {
        "versao": VERSAO,
        "gerado_em": datetime.now().isoformat(timespec="seconds"),
        "requisicao": {"diex": cab.get("diex"), "nup": cab.get("nup"),
                       "data": cab["data"].isoformat() if cab.get("data") else None, "total": _s(n.get("total"))},
        "certidoes": {"exigidas": CERTIDOES_EXIGIDAS,
                      "fornecedores": [{"cnpj": c, "nome": nome, "status": "PENDENTE"} for c, nome in forn_unicos.items()]},
        "credito": [{"ug_emitente": f.get("ug"), "nc": f.get("nc"), "ptres": f.get("ptres"), "fonte": f.get("fonte_rec"),
                     "nd": f.get("nd"), "ugr": f.get("ugr"), "pi": f.get("pi")} for f in fontes],
        "dados_empenho": {"tipo": te.get("rotulo") or te.get("id"), "processo": cab.get("nup"), "amparo_legal": AMPARO_LEGAL,
                          "local_entrega": LOCAL_ENTREGA},
        "minutas": minutas,
        "avisos": avisos,
        # alerta sem ciência do usuário bloqueia a emissão até ele decidir (a ciência é dele, nunca do executor)
        "alertas_sem_ciencia": [{"codigo": a.codigo, "mensagem": a.mensagem} for a in av.alertas_sem_ciencia],
        "regras": ["Uma minuta por compra; 'Empenhar outro Fornecedor' só lista fornecedores da MESMA compra.",
                   "Fluxo 4: trocar a UG emitente para a do crédito e atualizar o saldo da célula (↻) antes de selecionar.",
                   "Parar antes de 'Emitir Empenho SIAFI' e esperar o OK do usuário.",
                   "Diante de qualquer mensagem na tela: diagnosticar(texto) e seguir a ação do catálogo."],
    }


# ----------------------------------------------------------------------------- catálogo de erros da emissão
# acao: OK | AUTO_UMA_VEZ (corrige sozinho uma vez e, se persistir, PARAR) | PERGUNTAR | PARAR | NUNCA_REPETIR
CATALOGO_ERROS = [
    {"codigo": "EMPENHO_EMITIDO", "fluxo": 8, "padrao": r"\d{4}NE\d{6}.*EMITIDO|EMPENHO EMITIDO.*\d{4}NE\d{6}",
     "causa": "NE gerada no SIAFI.", "acao": "OK",
     "passo": "Anotar o número da NE, lançar a baixa em baixas_manuais.json e lembrar o prazo de 3 dias úteis para retificar.",
     "origem": "observado 01/12/2026"},
    {"codigo": "EM_PROCESSAMENTO", "fluxo": 8, "padrao": r"EM PROCESSAMENTO",
     "causa": "Minuta enviada; o SIAFI ainda não devolveu o número da NE.", "acao": "NUNCA_REPETIR",
     "passo": "Nunca reenviar (risco de NE em dobro). Atualizar a minuta mais tarde; se continuar, conferir no SIAFI (UG emitente, "
              "NEs do dia) e, sem NE, abrir chamado no Contratos com o número da minuta.",
     "origem": "observado 01/12/2026"},
    {"codigo": "COMPRA_NAO_ENCONTRADA", "fluxo": 1, "padrao": r"compra\s+n[ãa]o\s+encontrada",
     "causa": "UASG, modalidade ou número/ano diferente do cadastro; compra não publicada; ou, no tipo Contrato, cadastro do "
              "contrato com a compra errada.",
     "acao": "PARAR", "passo": "Conferir unidade_compra, modalidade_opcao e numero_ano com o plano. Se baterem, levar ao usuário.",
     "origem": "manual Contratos v1.45.0, p. 114"},
    {"codigo": "FORNECEDOR_AUSENTE", "fluxo": 2, "padrao": None,
     "causa": "O sistema só lista fornecedor com item com saldo e vigência: ata vencida ou saldo consumido por outra NE.",
     "acao": "PARAR", "passo": "Mostrar saldo e vigência da base para o item e esperar o usuário.",
     "origem": "manual Contratos v1.45.0, p. 116"},
    {"codigo": "ITEM_AUSENTE", "fluxo": 3, "padrao": None,
     "causa": "Item sem saldo ou vigência vencida (o sistema oculta).", "acao": "PARAR",
     "passo": "Listar os itens que faltam e o saldo da base; não trocar de item sem o usuário.",
     "origem": "manual Contratos v1.45.0, p. 117"},
    {"codigo": "SALDO_ITEM_MENOR", "fluxo": 3, "padrao": r"saldo\s+(do\s+item\s+)?insuficiente|quantidade\s+(maior|superior)\s+(que|ao)\s+(o\s+)?saldo",
     "causa": "Saldo da ata na tela menor que a quantidade do plano (consumo depois da posição do dashboard).",
     "acao": "PERGUNTAR", "passo": "Propor a quantidade possível (saldo da tela) e esperar o usuário; isso muda a requisição.",
     "origem": "observado"},
    {"codigo": "CREDITO_NAO_ENCONTRADO", "fluxo": 4, "padrao": r"nenhum\s+(registro|cr[ée]dito)|cr[ée]dito\s+n[ãa]o\s+encontrado|sem\s+cr[ée]dito\s+dispon",
     "causa": "UG emitente errada, saldo da célula desatualizado, NC ainda não contabilizada no SIAFI, ou PI/ND/PTRES diferente.",
     "acao": "AUTO_UMA_VEZ",
     "passo": "Trocar a UG emitente para credito[].ug_emitente e clicar ↻ na célula. Se persistir: PARAR e mostrar a célula esperada.",
     "origem": "manual Contratos v1.45.0, p. 117; observado 01/12/2026"},
    {"codigo": "SALDO_CELULA_INSUFICIENTE", "fluxo": 4, "padrao": r"saldo\s+(da\s+c[ée]lula\s+)?insuficiente|valor\s+(maior|superior)\s+(que|ao)\s+(o\s+)?(saldo|cr[ée]dito)",
     "causa": "Crédito da célula menor que o total da NE (anulação ou reforço de outra NE ainda pendente).", "acao": "PARAR",
     "passo": "Mostrar a diferença (total da NE − saldo da célula) e esperar o usuário.",
     "origem": "observado"},
    {"codigo": "ER0462", "fluxo": 5, "padrao": r"ER0462",
     "causa": "Valor total ≠ quantidade × valor unitário (arredondamento).", "acao": "PERGUNTAR",
     "passo": "Mostrar as duas sugestões do sistema (a menor e a maior); a diferença se acerta depois por anulação ou reforço irrisório.",
     "origem": "manual Contratos v1.45.0, p. 118"},
    {"codigo": "MINUTA_AGUARDANDO_ANULACAO", "fluxo": 1, "padrao": r"AGUARDANDO\s+ANULA",
     "causa": "Alteração de fonte inacabada.", "acao": "PARAR",
     "passo": "Levar ao usuário: a saída é excluir a minuta 'EM ANDAMENTO' em Alterar Empenho (ato dele).",
     "origem": "manual Contratos v1.45.0, pp. 123-125"},
    {"codigo": "SESSAO_EXPIRADA", "fluxo": 0, "padrao": r"sess[ãa]o\s+(expirou|expirada|encerrada)|efetue\s+(o\s+)?login|fa[çc]a\s+login",
     "causa": "Login caiu.", "acao": "PARAR", "passo": "Pedir ao usuário que entre de novo. Nunca digitar senha.",
     "origem": "regra de segurança"},
    # o rótulo "Mensagem SIAFI" existe em toda minuta: o padrão exige a palavra erro/rejeição perto de SIAFI
    {"codigo": "ERRO_SIAFI", "fluxo": 8, "padrao": r"erro\s+(no|do)\s+SIAFI|SIAFI.{0,60}(rejeit|erro\b|falha)",
     "causa": "O SIAFI devolveu erro na geração da NE.", "acao": "NUNCA_REPETIR",
     "passo": "Copiar a mensagem para o usuário. Não reenviar antes de entender a causa e confirmar no SIAFI que não há NE.",
     "origem": "observado"},
    {"codigo": "ERRO_CODIGO_SISTEMA", "fluxo": 0, "padrao": r"\bER(?!0462)\d{4}\b",
     "causa": "Erro codificado do sistema sem tratamento no catálogo.", "acao": "PARAR",
     "passo": "Copiar código e mensagem para o usuário e consultar o manual (knowledge_hub.py ask --domain manuais_sistemas).",
     "origem": "regra geral"},
]
_ORDEM = {c["codigo"]: i for i, c in enumerate(CATALOGO_ERROS)}


def diagnosticar(texto: str) -> list[dict]:
    """Entradas do catálogo cujo padrão aparece no texto da tela. NE emitida encerra a busca (sucesso não convive com erro)."""
    achados = [c for c in CATALOGO_ERROS if c["padrao"] and re.search(c["padrao"], texto or "", re.I | re.S)]
    if any(c["codigo"] == "EMPENHO_EMITIDO" for c in achados):
        return [CATALOGO_ERROS[_ORDEM["EMPENHO_EMITIDO"]]]
    return achados


def erro_por_codigo(codigo: str) -> dict | None:
    """Para quem detecta o problema pela ausência (fornecedor ou item que não aparece), sem texto de tela."""
    i = _ORDEM.get(codigo)
    return CATALOGO_ERROS[i] if i is not None else None
