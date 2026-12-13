# -*- coding: utf-8 -*-
"""Classificador de Subitem/ND a partir da descrição do item (offline).

Como funciona (determinístico e auditável — importante p/ órgão público):
  1. De cada subitem ATIVO da referência curada extrai-se um saco de palavras
     (nome do subitem + lista "Exemplos:" do manual), normalizado e sem acento.
  2. Cada palavra recebe peso IDF (palavras raras entre subitens discriminam
     mais; genéricas como "material"/"aquisição" pesam pouco).
  3. Para um item, restringe-se aos ELEMENTOS permitidos (`elementos_permitidos`):
     Material→30/52; Serviço→39 (padrão PJ), e 36/37/40/35/33 só com condição
     positiva (fornecedor PF, léxico de mão de obra, TIC, consultoria, passagem).
     Pontua-se cada subitem pela soma dos pesos das palavras em comum.
  4. Retorna o melhor subitem + confiança (Alta/Média/Baixa) + os termos que
     dispararam a regra (para conferência humana). A confiança cai para Baixa
     quando o elemento não é coerente com o documento do fornecedor.

Ordem de decisão em `sugerir()`:
  1. regra curada por código CATSER/CATMAT (`dados/regras_catalogo.csv`);
  2. regra curada por regex (`dados/regras_nd.csv`), só se o elemento for permitido;
  3. similaridade restrita aos elementos permitidos;
  4. confiança com teste de coerência com o fornecedor.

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


def _tokens(texto: str, extra_stop: frozenset[str] = frozenset()) -> set[str]:
    brutos = re.findall(r"[a-z0-9]{3,}", _normalizar(texto))
    return {_stem(t) for t in brutos if t not in _STOP and t not in extra_stop}


# Termos que aparecem em dezenas de subitens de 36, 39 e 30 e não discriminam
# nenhum. Valem SÓ para a descrição de SERVIÇO: em material, "kit reparo" e
# "material de instalação" carregam informação. O índice dos subitens não muda.
_STOP_SERVICO = frozenset({
    "sistema", "sistemas", "manutencao", "manutencoes", "reparo", "reparos",
    "conservacao", "instalacao", "instalacoes", "montagem", "desmontagem",
    "remocao", "prestacao", "contratacao", "empresa", "especializada",
    "geral", "parede", "preventiva", "corretiva",
})


def _eh_servico(tipo_item: str | None) -> bool:
    return (tipo_item or "").strip().lower().startswith("serv")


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


def pesos_dos_tokens(descricao: str, extra_stop: frozenset[str] = frozenset()) -> dict[str, float]:
    """token → peso. Um token vale pelo trecho MAIS forte em que aparece."""
    cabeca, corpo, aplic = _faixas(descricao)
    pesos: dict[str, float] = {}
    for t in _tokens(aplic, extra_stop):
        pesos[t] = PESO_APLICACAO
    for t in _tokens(corpo, extra_stop):
        pesos[t] = max(pesos.get(t, 0.0), PESO_CORPO)
    for t in _tokens(cabeca, extra_stop):
        pesos[t] = PESO_CABECA          # a cabeça sempre vence
    return pesos


# =============================================================================
# ELEMENTOS PERMITIDOS — restrição de domínio antes da similaridade
#
# Os elementos 36 e 39 têm subitens quase homônimos (36.22 × 39.16 imóveis,
# 36.20 × 39.19 veículos). O placar lexical não separa os dois; o documento do
# fornecedor separa: CNPJ nunca vai para 36, CPF só vai para 36. Os demais
# elementos de serviço (37, 40, 35, 33) exigem léxico positivo; 39 é o padrão PJ.
# =============================================================================
# CNPJ numérico ou alfanumérico (IN RFB 2.229/2024) e CPF, inteiros, formatados
# ou com máscara (***.456.789-**). O lookahead impede casar o prefixo de um
# número mais longo.
_RX_CNPJ = re.compile(r"^[A-Z0-9]{2}\.?[A-Z0-9]{3}\.?[A-Z0-9]{3}/?[A-Z0-9]{4}-?\d{2}(?![A-Z0-9])")
_RX_CPF = re.compile(r"^[\d*]{3}\.?[\d*]{3}\.?[\d*]{3}-?[\d*]{2}(?![\d*])")

_RX_TIC = re.compile(
    r"\b(software|licenc|nuvem|cloud|hospedagem de (site|dados|aplica)|datacenter|data center|"
    r"rede de dados|internet|link de dados|outsourcing de impress|desenvolvimento de (sistema|software)|"
    r"suporte de ti|suporte tecnico de ti|telefonia ip|tecnologia da informacao)")
_RX_MAO_DE_OBRA = re.compile(
    r"\b(posto de trabalho|postos de trabalho|dedicacao exclusiva|terceirizad|mao de obra|"
    r"vigilancia|recepcao|recepcionista|copeiragem|limpeza predial continua)")
_RX_CONSULTORIA = re.compile(r"\b(consultori|auditoria)")
_RX_PASSAGEM = re.compile(r"\b(passage|locomoc|fretamento|traslado|transporte de pessoa)")


def tipo_fornecedor(fornecedor: str | None) -> str | None:
    """'PJ', 'PF' ou None (desconhecido), pelo documento no início do campo.

    Aceita "43.324.338/0001-01 - RAZÃO SOCIAL" (planilha do robô), só os dígitos
    (requisição) e CPF mascarado.
    """
    txt = (fornecedor or "").strip().upper()
    if _RX_CNPJ.match(txt):
        return "PJ"
    if _RX_CPF.match(txt):
        return "PF"
    return None


def elementos_permitidos(tipo_item: str | None, descricao: str,
                         fornecedor: str | None = None) -> set[str]:
    """Leque de elementos coerente com o item e o fornecedor (vazio = sem restrição)."""
    base = set(ref.elementos_candidatos(tipo_item)) if tipo_item else set()
    if not base or not _eh_servico(tipo_item):
        return base
    texto = _normalizar(descricao)
    tf = tipo_fornecedor(fornecedor)
    if tf == "PF":
        return {"36"} & base
    permitidos = {"39"}
    if tf is None:
        permitidos.add("36")            # sem documento: mantém 36; a confiança cai (C4)
    if _RX_TIC.search(texto):
        permitidos.add("40")
    if _RX_MAO_DE_OBRA.search(texto):
        permitidos.add("37")
    if _RX_CONSULTORIA.search(texto):
        permitidos.add("35")
    if _RX_PASSAGEM.search(texto):
        permitidos.add("33")
    return permitidos & base


def classificar(descricao: str, tipo_item: str | None = None, top: int = 3,
                fornecedor: str | None = None) -> list[dict]:
    """Retorna os `top` subitens mais prováveis para a descrição."""
    docs, idf = _indice()
    extra = _STOP_SERVICO if _eh_servico(tipo_item) else frozenset()
    pesos = pesos_dos_tokens(descricao, extra)
    if not pesos and extra:             # a descrição só tinha termos genéricos
        extra = frozenset()
        pesos = pesos_dos_tokens(descricao)
    if not pesos:
        return []
    toks_cabeca = _tokens(_faixas(descricao)[0], extra)

    elems_ok = elementos_permitidos(tipo_item, descricao, fornecedor)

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


def coerente_com_fornecedor(elemento: str, fornecedor: str | None) -> bool:
    """36 (pessoa física) exige CPF; qualquer outro elemento de serviço exige que não seja CPF.

    Fornecedor desconhecido não confirma o 36: o elemento é incoerente até prova em contrário.
    """
    if elemento not in _ELEMENTOS_SERVICO:
        return True                     # material (30/52): o documento não decide
    tf = tipo_fornecedor(fornecedor)
    if elemento == "36":
        return tf == "PF"
    return tf != "PF"


_ELEMENTOS_SERVICO = frozenset(ref.elementos_candidatos("Serviço"))


def _confianca(resultados: list[dict], fornecedor: str | None = None) -> str:
    if not resultados:
        return "Baixa"
    melhor = resultados[0]
    # O placar mede só a margem lexical; não detecta elemento incompatível com o
    # documento do fornecedor (36.22 para um CNPJ saía "Alta"). Com o leque de
    # elementos permitidos ativo, este teste só dispara sem fornecedor conhecido.
    if not coerente_com_fornecedor(melhor["elemento"], fornecedor):
        return "Baixa"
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


def aplicar_regra(descricao: str, elementos: set[str] | None = None) -> dict | None:
    """Primeira regra curada que casa com a descrição normalizada (ou None).

    `elementos` (não vazio) restringe às regras cujo elemento está no leque
    permitido: sem isso, um serviço de higienização de reservatório casava com a
    regra de material laboratorial (30.35).
    """
    texto = _normalizar(descricao)
    if not texto:
        return None
    for r in _regras():
        if elementos and r["elemento"] not in elementos:
            continue
        if r["rx"].search(texto):
            return r
    return None


# =============================================================================
# REGRAS CURADAS POR CÓDIGO DE CATÁLOGO (CATSER/CATMAT)
#
# A descrição CATSER tem 4 a 6 tokens úteis e o conjunto de códigos de serviço
# é pequeno e repetido: tabela código → subitem resolve melhor que similaridade
# e não muda com a redação do edital. Status "validado" (conferido pela SALC/
# Conformidade) sai como Alta; "pendente" sai como Média, para revisão.
# =============================================================================
_cands_catalogo = [os.path.join(os.path.dirname(c), "regras_catalogo.csv") for c in _cands_regras]
CSV_REGRAS_CATALOGO = next((c for c in _cands_catalogo if os.path.exists(c)), _cands_catalogo[1])

# Regra de catálogo aponta 39 e o fornecedor é PF: mesmo assunto no elemento 36.
# Única conversão automática entre elementos; par ausente → similaridade em 36.
_EQUIVALENTE_PF = {
    ("39", "16"): ("36", "22"),   # reparo e manutenção de bens imóveis
    ("39", "17"): ("36", "18"),   # reparo e manutenção de máquinas e equipamentos
    ("39", "19"): ("36", "20"),   # reparo e manutenção de veículos
    ("39", "20"): ("36", "21"),   # reparo e manutenção de bens móveis de outras naturezas
    ("39", "78"): ("36", "25"),   # limpeza e conservação
}


def _codigo_catalogo(codigo: str | int | None) -> str:
    """Só os dígitos, sem zeros à esquerda ("03565" e 3565 → "3565")."""
    dig = re.sub(r"\D", "", str(codigo or ""))
    return dig.lstrip("0") or ""


@lru_cache(maxsize=2)
def _regras_catalogo(caminho: str | None = None) -> dict[str, dict]:
    caminho = caminho or CSV_REGRAS_CATALOGO
    if not os.path.exists(caminho):
        return {}
    out: dict[str, dict] = {}
    with open(caminho, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader((l for l in f if l.strip() and not l.lstrip().startswith("#")),
                                  delimiter=";"):
            cod = _codigo_catalogo(row.get("codigo"))
            elem = (row.get("elemento") or "").strip()
            sub = (row.get("subitem") or "").strip().zfill(2)
            if not cod or not elem:
                continue
            out[cod] = {"elemento": elem, "subitem": sub,
                        "validado": (row.get("status") or "").strip().lower() == "validado",
                        "obs": (row.get("observacao") or "").strip()}
    return out


def aplicar_regra_catalogo(codigo: str | int | None, fornecedor: str | None = None,
                           elementos: set[str] | None = None) -> dict | None:
    """Regra do código de catálogo, já convertida para 36 se o fornecedor for PF.

    Devolve None se não houver regra, se o elemento final não estiver no leque
    permitido, ou se o PF não tiver subitem equivalente em 36.
    """
    regra = _regras_catalogo().get(_codigo_catalogo(codigo))
    if not regra:
        return None
    elem, sub = regra["elemento"], regra["subitem"]
    if elem == "39" and tipo_fornecedor(fornecedor) == "PF":
        par = _EQUIVALENTE_PF.get((elem, sub))
        if not par:
            return None
        elem, sub = par
    if elementos and elem not in elementos:
        return None
    return {**regra, "elemento": elem, "subitem": sub}


def _saida(reg: dict, confianca: str, termos: str, alternativas: str = "") -> dict:
    return {
        "ND_Sugerida": reg["nd"],
        "Subitem_Sugerido": f"{reg['elemento']}.{reg['subitem']} - {reg['subitem_nome']}",
        "Categoria_Geral": reg.get("categoria_geral", ""),
        "Confianca_ND": confianca,
        "ND_Termos": termos,
        "ND_Alternativas": alternativas,
    }


def sugerir(descricao: str, tipo_item: str | None = None, fornecedor: str | None = None,
            codigo_catalogo: str | int | None = None) -> dict:
    """Melhor sugestão (1) com confiança e rastro, p/ preencher a planilha.

    Ordem: 1) regra por código de catálogo; 2) regra curada por regex, se o
    elemento for permitido; 3) similaridade restrita aos elementos permitidos.
    `fornecedor` é o campo como vem da planilha ("CNPJ - RAZÃO") ou só o documento.
    """
    elems = elementos_permitidos(tipo_item, descricao, fornecedor)

    regra_cat = aplicar_regra_catalogo(codigo_catalogo, fornecedor, elems)
    if regra_cat:
        reg = ref.buscar(regra_cat["elemento"], regra_cat["subitem"])
        if reg:
            conf = "Alta (regra catálogo)" if regra_cat["validado"] else "Média (regra catálogo)"
            obs = f": {regra_cat['obs']}" if regra_cat["obs"] else ""
            return _saida(reg, conf, f"catálogo {_codigo_catalogo(codigo_catalogo)}{obs}")

    regra = aplicar_regra(descricao, elems)
    if regra:
        reg = ref.buscar(regra["elemento"], regra["subitem"])
        if reg:
            return _saida(reg, "Alta (regra)",
                          f"regra: {regra['obs']}" if regra["obs"] else "regra curada")

    r = classificar(descricao, tipo_item, top=3, fornecedor=fornecedor)
    if not r:
        return {"ND_Sugerida": "", "Subitem_Sugerido": "", "Categoria_Geral": "",
                "Confianca_ND": "Baixa", "ND_Termos": "", "ND_Alternativas": ""}
    melhor = r[0]
    alternativas = "; ".join(f"{x['elemento']}.{x['subitem']}({x['score']})" for x in r[1:])
    return _saida(melhor, _confianca(r, fornecedor), ", ".join(melhor["termos"]), alternativas)
