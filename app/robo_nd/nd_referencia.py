# -*- coding: utf-8 -*-
"""Referência de Natureza de Despesa (ND) + Subitem para compras.

Carrega `dados/referencia_nd_compras.csv` (gerado de
`dados/_build_referencia_nd.py` a partir do Manual de Classificação da Despesa).
Fornece a lista curada (linhas com usar=S) para os filtros e helpers que ligam
o Tipo do item (Material/Serviço — já extraído) aos ELEMENTOS de despesa
candidatos.

Importante: a tela do pregão/ata/item NÃO traz ND/subitem (são definidos no
empenho). Por isso o robô não atribui o subitem automaticamente — ele oferece
os ELEMENTOS candidatos por tipo e a referência curada para seleção/filtro.
"""

from __future__ import annotations

import csv
import os
from functools import lru_cache

AQUI = os.path.dirname(os.path.abspath(__file__))
_cands_compras = [
    os.path.join(AQUI, "dados", "referencia_nd_compras.csv"),
    os.path.join(os.path.dirname(os.path.dirname(AQUI)), "dados", "referencia_nd_compras.csv"),
    os.path.join(os.path.dirname(AQUI), "dados", "referencia_nd_compras.csv"),
]
CSV_COMPRAS = next((c for c in _cands_compras if os.path.exists(c)), _cands_compras[1])

# Tipo do item (Tipo Item: Material | Serviço) → elementos de despesa candidatos.
# Material de consumo (30) ou permanente (52); Serviços → 39/37/40/35/36/33.
ELEMENTOS_POR_TIPO = {
    "Material": ["30", "52"],
    "Serviço": ["39", "37", "40", "35", "36", "33"],
    "Serviços": ["39", "37", "40", "35", "36", "33"],
}


@lru_cache(maxsize=4)
def carregar(caminho: str | None = None, somente_ativos: bool = True) -> tuple:
    """Lê o CSV curado. Retorna tupla de dicts (cacheável)."""
    caminho = caminho or CSV_COMPRAS
    if not os.path.exists(caminho):
        return tuple()
    linhas = []
    with open(caminho, "r", encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f, delimiter=";"):
            if somente_ativos and (row.get("usar", "").strip().upper() != "S"):
                continue
            linhas.append({
                "elemento": row.get("elemento", "").strip(),
                "elemento_nome": row.get("elemento_nome", "").strip(),
                "subitem": row.get("subitem", "").strip(),
                "subitem_nome": row.get("subitem_nome", "").strip(),
                "nd": row.get("nd_aplicacao_direta", "").strip(),
                "grupo": row.get("grupo", "").strip(),
                "exemplos": row.get("exemplos", "").strip(),
                "descricao": row.get("descricao", "").strip(),
                "categoria_geral": row.get("categoria_geral", "").strip(),
            })
    return tuple(linhas)


def naturezas_ativas(caminho: str | None = None) -> list[dict]:
    """Lista curada (usar=S) para alimentar dropdowns/filtros."""
    return list(carregar(caminho, somente_ativos=True))


def elementos_candidatos(tipo_item: str) -> list[str]:
    """Elementos de despesa candidatos para um Tipo (Material/Serviço)."""
    if not tipo_item:
        return []
    return ELEMENTOS_POR_TIPO.get(tipo_item.strip().capitalize(), [])


def subitens_do_elemento(elemento: str, caminho: str | None = None) -> list[dict]:
    return [r for r in carregar(caminho, somente_ativos=True) if r["elemento"] == elemento]


def buscar(elemento: str, subitem: str, caminho: str | None = None) -> dict | None:
    """Registro exato de um subitem (usado pelas regras curadas)."""
    el, sub = str(elemento).strip(), str(subitem).strip().zfill(2)
    for r in carregar(caminho, somente_ativos=True):
        if r["elemento"] == el and r["subitem"] == sub:
            return r
    return None


def sugerir_nd_por_tipo(tipo_item: str, caminho: str | None = None) -> list[dict]:
    """Subitens ativos cujos elementos casam com o tipo do item (p/ seleção)."""
    elems = set(elementos_candidatos(tipo_item))
    if not elems:
        return []
    return [r for r in carregar(caminho, somente_ativos=True) if r["elemento"] in elems]


def resumo() -> str:
    ativos = naturezas_ativas()
    elems = sorted({r["elemento"] for r in ativos})
    return f"{len(ativos)} subitens ativos em {len(elems)} elementos: {', '.join(elems)}"
