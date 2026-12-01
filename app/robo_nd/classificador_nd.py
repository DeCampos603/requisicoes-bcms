# -*- coding: utf-8 -*-
"""Classificador de Subitem/ND a partir da descrição do item (offline).

Como funciona (determinístico e auditável — importante p/ órgão público):
  1. De cada subitem ATIVO da referência curada extrai-se um saco de palavras
     (nome do subitem + lista "Exemplos:" do manual), normalizado e sem acento.
  2. Cada palavra recebe peso IDF (palavras raras entre subitens discriminam
     mais; genéricas como "material"/"aquisição" pesam pouco).
  3. Para um item, restringe-se aos ELEMENTOS compatíveis com o Tipo
     (Material→30/52, Serviço→39/37/40/35/36/33) e pontua-se cada subitem pela
     soma dos pesos das palavras em comum com a descrição.
  4. Retorna o melhor subitem + confiança (Alta/Média/Baixa) + os termos que
     dispararam a regra (para conferência humana).

NÃO usa serviço externo: nenhuma descrição sai da rede. Há um gancho opcional
para revisão por IA dos itens de baixa confiança (desligado por padrão).
"""

from __future__ import annotations

import csv
import math
import os
import re
import unicodedata
from functools import lru_cache

from . import nd_referencia as ref

# Palavras genéricas que não ajudam a discriminar subitens.
_STOP = {
    "material", "materiais", "consumo", "despesa", "despesas", "aquisicao",
    "geral", "gerais", "outro", "outros", "outra", "outras", "uso", "tipo",
    "para", "com", "sem", "como", "que", "the", "etc", "tais", "bem", "bens",
    "servico", "servicos", "destinado", "destinados", "destinada", "destinadas",
    "utilizado", "utilizados", "diverso", "diversos", "qualquer", "quaisquer",
    "natureza", "permanente", "exemplo", "exemplos", "tipos", "todo", "todos",
    "valor", "item", "itens", "unidade", "produto", "produtos", "art", "lei",
}


def _sem_acento(t: str) -> str:
    nfkd = unicodedata.normalize("NFKD", t)
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def _normalizar(texto: str) -> str:
    return _sem_acento((texto or "").lower())


def _stem(tok: str) -> str:
    """Stemmer PT leve: normaliza plural (-ões→-ao, -ais→-al, -ns→-m, -s) e
    remove vogal de gênero final (a/o) para casar adjetivos (automotiva↔o).

    O objetivo é só CONSISTÊNCIA entre os dois lados da comparação (descrição do
    item × exemplos do manual), não correção linguística.
    """
    t = tok
    if t.endswith("oes") or t.endswith("aes") or t.endswith("aos"):
        t = t[:-3] + "ao"           # municoes→municao, paes→pao
    elif len(t) > 4 and t.endswith("is"):
        t = t[:-2] + "l"            # materiais→material, automoveis→automovel
    elif len(t) > 4 and t.endswith("ns"):
        t = t[:-2] + "m"            # homens→homem
    elif len(t) > 3 and t.endswith("s"):
        t = t[:-1]                  # pneus→pneu, cabos→cabo
    # Plural de palavra terminada em consoante usa "-es": motor→motores,
    # amortecedor→amortecedores, condutor→condutores. Só tirar o "s" deixava
    # "amortecedore", que NUNCA casava com "amortecedor" — e essa é justamente
    # a classe das peças de viatura e do material elétrico. Cortar o "e" final
    # normaliza os dois lados (chave/chaves → "chav" nos dois).
    if len(t) > 4 and t.endswith("e"):
        t = t[:-1]
    if len(t) > 5 and t[-1] in "ao":
        t = t[:-1]                  # gênero: automotivo/a→automotiv, gasolina→gasolin
    return t


def _tokens(texto: str) -> set[str]:
    brutos = re.findall(r"[a-z0-9]{3,}", _normalizar(texto))
    return {_stem(t) for t in brutos if t not in _STOP}


# O mesmo princípio natureza/aplicação vale para os EXEMPLOS do manual:
# "fluido para amortecedor" (em 30.01 COMBUSTÍVEIS) tem natureza "fluido" e
# aplicação "amortecedor". Sem separar, o item "AMORTECEDOR" casava com
# COMBUSTÍVEIS tão forte quanto com MANUTENÇÃO DE VEÍCULOS (onde
# "amortecedores" é exemplo direto) — e desempatava pela ordem do arquivo.
_RX_PARA = re.compile(r"\b(para|p/|de uso em|usado em|destinado a|aplicado em)\b")

PESO_SUB_NATUREZA = 1.0
PESO_SUB_QUALIF = 0.5     # qualifica o exemplo ("veículos COLETORES DE LIXO")
PESO_SUB_APLICACAO = 0.25 # destino do exemplo ("fluido PARA AMORTECEDOR")


def _bolsa_do_subitem(nome: str, exemplos: str) -> dict[str, float]:
    """token → peso dentro do subitem.

    Cada exemplo do manual também tem núcleo e periferia: em "veículos
    coletores de lixo" (52.52) o que o item É é *veículo*; "coletores" apenas
    qualifica. Sem essa distinção, um "COLETOR DE RESÍDUOS" casava com VEÍCULOS
    DE TRAÇÃO MECÂNICA com peso cheio.
    """
    pesos: dict[str, float] = {}

    def poe(tok, peso):
        pesos[tok] = max(pesos.get(tok, 0.0), peso)

    for t in _tokens(nome):                     # o nome do subitem é natureza pura
        poe(t, PESO_SUB_NATUREZA)
    for ex in (exemplos or "").split(","):
        ex = _normalizar(ex).strip()
        if not ex:
            continue
        m = _RX_PARA.search(ex)
        natureza, aplicacao = (ex[:m.start()], ex[m.end():]) if m else (ex, "")
        for t in _tokens(aplicacao):
            poe(t, PESO_SUB_APLICACAO)
        # primeiro token do exemplo = núcleo; os demais, qualificadores
        toks_nat = [_stem(t) for t in re.findall(r"[a-z0-9]{3,}", natureza)
                    if t not in _STOP]
        for i, t in enumerate(toks_nat):
            poe(t, PESO_SUB_NATUREZA if i == 0 else PESO_SUB_QUALIF)
    return pesos


@lru_cache(maxsize=2)
def _indice(caminho: str | None = None):
    """Constrói (por subitem: token→peso) e IDF global. Cacheado.

    Deduplica por (elemento, subitem): a referência traz o mesmo subitem mais de
    uma vez (142 casos), o que inflava o document frequency — e portanto
    distorcia o IDF — além de gerar empates decididos pela ordem do arquivo.
    """
    unicos: dict[tuple, dict] = {}
    for r in ref.naturezas_ativas(caminho):
        chave = (r["elemento"], r["subitem"])
        if chave in unicos:
            # mesmo subitem repetido: une os exemplos, não duplica o documento
            ant = unicos[chave]
            ex = (ant.get("exemplos") or "") + ", " + (r.get("exemplos") or "")
            ant["exemplos"] = ex.strip(", ")
        else:
            unicos[chave] = dict(r)

    docs, df = [], {}
    for r in unicos.values():
        bolsa = _bolsa_do_subitem(r["subitem_nome"], r.get("exemplos", ""))
        if not bolsa:
            continue
        docs.append((r, bolsa))
        for t in bolsa:
            df[t] = df.get(t, 0) + 1
    n = max(len(docs), 1)
    idf = {t: math.log((n + 1) / (c + 1)) + 1.0 for t, c in df.items()}
    return docs, idf


# =============================================================================
# NATUREZA vs APLICAÇÃO — o princípio central da classificação
#
# A ND depende do que o item É, não de onde ele é usado. "CERA, ...,
# APLICAÇÃO AUTOMÓVEL" é CERA (material de limpeza); não vira "veículo de
# tração mecânica" só porque passa em carro. "CABO REDE COMPUTADOR, ...,
# BLINDADO" é cabo de rede; "blindado" ali é a malha do cabo, não um carro
# de combate.
#
# O padrão CATMAT entrega essa separação de graça: 98,8% das descrições são
# "NOME DO ITEM, atributo, atributo, ...". A cabeça (antes da 1ª vírgula) diz
# a NATUREZA; os segmentos iniciados por APLICAÇÃO/USO dizem o DESTINO.
# Pesamos cada faixa de acordo.
# =============================================================================
PESO_CABECA = 6.0     # o que o item É — domina a decisão
PESO_CORPO = 1.0      # atributos (material, cor, dimensão)
PESO_APLICACAO = 0.15 # onde é usado — quase não deve pesar

_RX_APLICACAO = re.compile(
    r"^(aplicacao|aplicavel|aplicabilidade|uso|utilizacao|utilizado|"
    r"finalidade|destinado|indicado|compativel|referencia veiculo)\b")


def _faixas(descricao: str) -> tuple[str, str, str]:
    """Divide a descrição em (cabeça, corpo, aplicação) já normalizados."""
    texto = _normalizar(descricao)
    segs = [s.strip() for s in texto.split(",")]
    cabeca = segs[0] if segs else ""
    aplic, corpo = [], []
    for s in segs[1:]:
        (aplic if _RX_APLICACAO.match(s) else corpo).append(s)
    return cabeca, " ".join(corpo), " ".join(aplic)


def pesos_dos_tokens(descricao: str) -> dict[str, float]:
    """token → peso. Um token vale pelo trecho MAIS forte em que aparece."""
    cabeca, corpo, aplic = _faixas(descricao)
    pesos: dict[str, float] = {}
    for t in _tokens(aplic):
        pesos[t] = PESO_APLICACAO
    for t in _tokens(corpo):
        pesos[t] = max(pesos.get(t, 0.0), PESO_CORPO)
    for t in _tokens(cabeca):
        pesos[t] = PESO_CABECA          # a cabeça sempre vence
    return pesos


def classificar(descricao: str, tipo_item: str | None = None, top: int = 3) -> list[dict]:
    """Retorna os `top` subitens mais prováveis para a descrição."""
    docs, idf = _indice()
    pesos = pesos_dos_tokens(descricao)
    if not pesos:
        return []
    toks_cabeca = _tokens(_faixas(descricao)[0])

    elems_ok = set(ref.elementos_candidatos(tipo_item)) if tipo_item else set()

    resultados = []
    for r, bolsa_sub in docs:
        if elems_ok and r["elemento"] not in elems_ok:
            continue
        comuns = set(pesos) & set(bolsa_sub)
        if not comuns:
            continue
        # peso do lado do ITEM (natureza/atributo/aplicação) × peso do lado do
        # SUBITEM (exemplo direto vs aplicação de um exemplo)
        score = sum(idf.get(t, 1.0) * pesos[t] * bolsa_sub[t] for t in comuns)
        resultados.append({
            "nd": r["nd"], "elemento": r["elemento"], "subitem": r["subitem"],
            "subitem_nome": r["subitem_nome"], "score": round(score, 2),
            "termos": sorted(comuns),
            # Casou com a NATUREZA do item? Se não, a decisão veio só do
            # contexto — sinal de baixa confiabilidade.
            "casou_cabeca": bool(comuns & toks_cabeca),
            "categoria_geral": r.get("categoria_geral", ""),
        })

    resultados.sort(key=lambda x: x["score"], reverse=True)
    return resultados[:top]


def _confianca(resultados: list[dict]) -> str:
    if not resultados:
        return "Baixa"
    melhor = resultados[0]
    # Um ÚNICO token em comum não é evidência suficiente: foi assim que
    # "FERMENTO, TIPO BIOLÓGICO" virou MATERIAL BIOLÓGICO (só "biologic" casou)
    # e "FRUTA, TIPO MAÇÃ" virou CAMA/MESA/BANHO (só "maca", de "colchões para
    # macas"). Casos assim agora saem como Baixa, para revisão humana.
    if len(melhor.get("termos", [])) <= 1:
        return "Baixa"
    # Nenhum termo casou com a NATUREZA do item (a cabeça da descrição): a
    # decisão veio só de atributo/aplicação. Foi assim que "CERA ... APLICAÇÃO
    # AUTOMÓVEL" virou "veículo de tração mecânica". Não merece confiança.
    if not melhor.get("casou_cabeca", True):
        return "Baixa"
    s0 = melhor["score"]
    s1 = resultados[1]["score"] if len(resultados) > 1 else 0.0
    margem = s0 - s1
    if s0 >= 4.0 and margem >= 1.5:
        return "Alta"
    if s0 >= 2.0:
        return "Média"
    return "Baixa"


_dir_aqui = os.path.dirname(os.path.abspath(__file__))
_cands_regras = [
    os.path.join(_dir_aqui, "dados", "regras_nd.csv"),
    os.path.join(os.path.dirname(os.path.dirname(_dir_aqui)), "dados", "regras_nd.csv"),
    os.path.join(os.path.dirname(_dir_aqui), "dados", "regras_nd.csv"),
]
CSV_REGRAS = next((c for c in _cands_regras if os.path.exists(c)), _cands_regras[1])


@lru_cache(maxsize=2)
def _regras(caminho: str | None = None) -> tuple:
    """Regras curadas (padrão regex → elemento/subitem). A ordem do CSV é a
    ordem de avaliação: a primeira que casar vence."""
    caminho = caminho or CSV_REGRAS
    if not os.path.exists(caminho):
        return tuple()
    out = []
    with open(caminho, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader((l for l in f if not l.lstrip().startswith("#")),
                                  delimiter=";"):
            padrao = (row.get("padrao") or "").strip()
            if not padrao:
                continue
            try:
                rx = re.compile(padrao)
            except re.error:
                continue  # regra malformada não derruba a classificação
            out.append({"rx": rx, "elemento": (row.get("elemento") or "").strip(),
                        "subitem": (row.get("subitem") or "").strip(),
                        "obs": (row.get("observacao") or "").strip()})
    return tuple(out)


def aplicar_regra(descricao: str) -> dict | None:
    """Primeira regra curada que casa com a descrição normalizada (ou None)."""
    texto = _normalizar(descricao)
    if not texto:
        return None
    for r in _regras():
        if r["rx"].search(texto):
            return r
    return None


def sugerir(descricao: str, tipo_item: str | None = None) -> dict:
    """Melhor sugestão (1) com confiança e rastro, p/ preencher a planilha.

    Ordem: 1) regra curada (determinística e auditável); 2) similaridade.
    """
    regra = aplicar_regra(descricao)
    if regra:
        reg = ref.buscar(regra["elemento"], regra["subitem"])
        if reg:
            return {
                "ND_Sugerida": reg["nd"],
                "Subitem_Sugerido": f"{reg['elemento']}.{reg['subitem']} - {reg['subitem_nome']}",
                "Categoria_Geral": reg.get("categoria_geral", ""),
                "Confianca_ND": "Alta (regra)",
                "ND_Termos": f"regra: {regra['obs']}" if regra["obs"] else "regra curada",
                "ND_Alternativas": "",
            }

    r = classificar(descricao, tipo_item, top=3)
    if not r:
        return {"ND_Sugerida": "", "Subitem_Sugerido": "", "Categoria_Geral": "",
                "Confianca_ND": "Baixa", "ND_Termos": "", "ND_Alternativas": ""}
    melhor = r[0]
    alternativas = "; ".join(f"{x['elemento']}.{x['subitem']}({x['score']})" for x in r[1:])
    return {
        "ND_Sugerida": melhor["nd"],
        "Subitem_Sugerido": f"{melhor['elemento']}.{melhor['subitem']} - {melhor['subitem_nome']}",
        "Categoria_Geral": melhor.get("categoria_geral", ""),
        "Confianca_ND": _confianca(r),
        "ND_Termos": ", ".join(melhor["termos"]),
        "ND_Alternativas": alternativas,
    }
