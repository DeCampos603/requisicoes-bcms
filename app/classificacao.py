# -*- coding: utf-8 -*-
"""Sugestão de subitem e natureza de despesa (ND) para os itens da requisição.

Reaproveita o classificador do Robô Extrator de Pregões (RoboExtratorPregoes_V2/robo), que usa o
Manual de Classificação da Despesa Pública: regras curadas (regex) + similaridade ponderada, sempre
offline e com rastro dos termos que dispararam a sugestão.

O que este módulo acrescenta ao classificador:
  * restringe a sugestão ao ELEMENTO da ND da Nota de Crédito (ND 339030 → elemento 30);
  * quando a NC vem com ND 00 (ex.: 339000, "aplicações diretas" sem elemento), propõe as NDs de
    destino do detalhamento a partir do tipo do objeto e da descrição dos itens;
  * valida se o subitem informado existe no Manual para aquele elemento.

Se o classificador não for encontrado, o sistema segue funcionando sem sugestões (nada é inventado).
Variável de ambiente CLASSIFICADOR_DIR aponta para a pasta `robo` em outro local.
"""

from __future__ import annotations

import csv
import importlib
import os
import sys
import threading
import types
from functools import lru_cache
from pathlib import Path

from . import config

_trava = threading.Lock()
_mods: dict = {}

# O leque de elementos por tipo/fornecedor vive no classificador (`elementos_permitidos`); não duplicar aqui.


def _pasta_robo() -> Path:
    env = os.environ.get("CLASSIFICADOR_DIR")
    return Path(env) if env else config.REPO / "RoboExtratorPregoes_V2" / "robo"


def _modulos():
    """Carrega classificador_nd e nd_referencia internamente (app.robo_nd) ou pelo robô externo."""
    with _trava:
        if "cls" in _mods:
            return _mods.get("cls"), _mods.get("ref")
        try:
            from .robo_nd import classificador_nd as cls, nd_referencia as ref
            _mods["cls"], _mods["ref"] = cls, ref
            return cls, ref
        except Exception:
            pass
        pasta = _pasta_robo()
        if not (pasta / "classificador_nd.py").is_file():
            _mods["cls"] = _mods["ref"] = None
            return None, None
        try:
            pkg = types.ModuleType("robo_nd")
            pkg.__path__ = [str(pasta)]  # type: ignore[attr-defined]
            sys.modules["robo_nd"] = pkg
            ref = importlib.import_module("robo_nd.nd_referencia")
            cls = importlib.import_module("robo_nd.classificador_nd")
            _mods["cls"], _mods["ref"] = cls, ref
        except Exception:  # classificador quebrado não derruba o sistema
            _mods["cls"] = _mods["ref"] = None
        return _mods["cls"], _mods["ref"]


def disponivel() -> bool:
    return _modulos()[0] is not None


# ----------------------------------------------------------------------------- ND
def elemento_da_nd(nd: str) -> str:
    return nd[4:6]


def nd_indetalhada(nd: str | None) -> bool:
    """ND sem elemento de despesa (…00): 339000, 449000 — precisa de detalhamento antes do empenho."""
    return bool(nd) and len(nd) == 6 and nd[4:6] == "00"


def _fmt_nd(nd: str) -> str:
    return f"{nd[0]}.{nd[1]}.{nd[2:4]}.{nd[4:6]}"


MAPA_ELEMENTOS_PADRAO = {
    ("3", "30"): "MATERIAL DE CONSUMO",
    ("3", "39"): "OUTROS SERVIÇOS DE TERCEIROS - PESSOA JURÍDICA",
    ("3", "36"): "OUTROS SERVIÇOS DE TERCEIROS - PESSOA FÍSICA",
    ("3", "37"): "LOCAÇÃO DE MÃO-DE-OBRA",
    ("3", "40"): "SERVIÇOS DE TECNOLOGIA DA INFORMAÇÃO E COMUNICAÇÃO - PJ",
    ("3", "33"): "PASSAGENS E DESPESAS COM LOCOMOÇÃO",
    ("3", "35"): "SERVIÇOS DE CONSULTORIA",
    ("3", "14"): "DIÁRIAS - CIVIL",
    ("3", "15"): "DIÁRIAS - MILITAR",
    ("3", "92"): "DESPESAS DE EXERCÍCIOS ANTERIORES",
    ("3", "93"): "INDENIZAÇÕES E RESTITUIÇÕES",
    ("3", "52"): "EQUIPAMENTOS E MATERIAL PERMANENTE",
    ("4", "52"): "EQUIPAMENTOS E MATERIAL PERMANENTE",
    ("4", "51"): "OBRAS E INSTALAÇÕES",
    ("4", "39"): "OUTROS SERVIÇOS DE TERCEIROS - PJ (CAPITAL)",
    ("4", "40"): "SERVIÇOS DE TECNOLOGIA DA INFORMAÇÃO E COMUNICAÇÃO - PJ (CAPITAL)",
}


@lru_cache(maxsize=1)
def _referencia_completa() -> tuple[dict, ...]:
    locais = [
        config.DADOS / "referencia_nd_completa.csv",
        Path(__file__).parent.parent / "dados" / "referencia_nd_completa.csv",
        _pasta_robo() / "dados" / "referencia_nd_completa.csv",
    ]
    for pasta in locais:
        if pasta.is_file():
            try:
                with pasta.open("r", encoding="utf-8-sig", newline="") as f:
                    return tuple(csv.DictReader(f, delimiter=";"))
            except Exception:
                continue
    return tuple()


def subitens_do_elemento(nd: str) -> list[dict]:
    """Subitens do Manual para o elemento da ND (grupo = 2º dígito, elemento = 5º e 6º)."""
    grupo, elem = nd[1], elemento_da_nd(nd)
    return [{"subitem": r["subitem"].zfill(2), "nome": r["subitem_nome"], "elemento_nome": r["elemento_nome"]}
            for r in _referencia_completa() if r["grupo"] == grupo and r["elemento"] == elem]


def nome_elemento(nd: str) -> str | None:
    for r in _referencia_completa():
        if r["grupo"] == nd[1] and r["elemento"] == elemento_da_nd(nd):
            return r["elemento_nome"]
    return MAPA_ELEMENTOS_PADRAO.get((nd[1], elemento_da_nd(nd)))


def nds_candidatas(nd_nc: str, objeto: str | None = None) -> list[dict]:
    """NDs de destino possíveis para detalhar uma NC com ND 00."""
    if not nd_indetalhada(nd_nc):
        return []
    pfx = nd_nc[:4]

    if objeto == "MATERIAL":
        if pfx == "4490":
            return [
                {"nd": "449052", "elemento": "52", "nome": "EQUIPAMENTOS E MATERIAL PERMANENTE"},
            ]
        return [
            {"nd": f"{pfx}30", "elemento": "30", "nome": "MATERIAL DE CONSUMO"},
        ]
    elif objeto == "SERVICO":
        elem_serv = ["39", "40", "36", "37", "33", "35", "15", "14", "93"]
        saida = []
        for e in elem_serv:
            nd = f"{pfx}{e}"
            nome = nome_elemento(nd) or f"ELEMENTO DE DESPESA {e}"
            saida.append({"nd": nd, "elemento": e, "nome": nome})
        if pfx == "4490":
            saida.append({"nd": "449051", "elemento": "51", "nome": "OBRAS E INSTALAÇÕES"})
        return saida
    else:
        if pfx == "4490":
            return [
                {"nd": "449052", "elemento": "52", "nome": "EQUIPAMENTOS E MATERIAL PERMANENTE"},
                {"nd": "449039", "elemento": "39", "nome": "OUTROS SERVIÇOS DE TERCEIROS - PJ (CAPITAL)"},
                {"nd": "449040", "elemento": "40", "nome": "SERVIÇOS DE TECNOLOGIA DA INFORMAÇÃO E COMUNICAÇÃO - PJ (CAPITAL)"},
                {"nd": "449051", "elemento": "51", "nome": "OBRAS E INSTALAÇÕES"},
            ]
        return [
            {"nd": f"{pfx}30", "elemento": "30", "nome": "MATERIAL DE CONSUMO"},
            {"nd": f"{pfx}39", "elemento": "39", "nome": "OUTROS SERVIÇOS DE TERCEIROS - PESSOA JURÍDICA"},
            {"nd": f"{pfx}40", "elemento": "40", "nome": "SERVIÇOS DE TECNOLOGIA DA INFORMAÇÃO E COMUNICAÇÃO - PJ"},
            {"nd": f"{pfx}36", "elemento": "36", "nome": "OUTROS SERVIÇOS DE TERCEIROS - PESSOA FÍSICA"},
            {"nd": f"{pfx}37", "elemento": "37", "nome": "LOCAÇÃO DE MÃO-DE-OBRA"},
            {"nd": f"{pfx}33", "elemento": "33", "nome": "PASSAGENS E DESPESAS COM LOCOMOÇÃO"},
            {"nd": f"{pfx}15", "elemento": "15", "nome": "DIÁRIAS - MILITAR"},
            {"nd": f"{pfx}14", "elemento": "14", "nome": "DIÁRIAS - CIVIL"},
            {"nd": f"{pfx}35", "elemento": "35", "nome": "SERVIÇOS DE CONSULTORIA"},
            {"nd": f"{pfx}93", "elemento": "93", "nome": "INDENIZAÇÕES E RESTITUIÇÕES"},
            {"nd": f"{pfx}92", "elemento": "92", "nome": "DESPESAS DE EXERCÍCIOS ANTERIORES"},
        ]


# ----------------------------------------------------------------------------- sugestões
def _tipo(objeto: str | None) -> str | None:
    return {"MATERIAL": "Material", "SERVICO": "Serviço"}.get(objeto or "")


@lru_cache(maxsize=512)
def _classificar(descricao: str, tipo_item: str | None) -> tuple:
    cls, _ = _modulos()
    if cls is None:
        return tuple()
    return tuple(cls.classificar(descricao, tipo_item, top=600))


def _regra(descricao: str):
    cls, _ = _modulos()
    return cls.aplicar_regra(descricao) if cls else None


def _forte(confianca: str | None) -> bool:
    """Alta por regra curada (regex ou catálogo validado) ou por similaridade."""
    return (confianca or "").startswith("Alta")


def _recomendavel(confianca: str | None) -> bool:
    return _forte(confianca) or (confianca or "").startswith("Média")


def sugerir_subitens(descricao: str, nd: str | None, objeto: str | None = None, top: int = 4,
                     fornecedor: str | None = None, codigo_catalogo: str | None = None) -> dict:
    """Sugere subitens para `descricao` dentro do elemento da `nd` (ND da NC ou ND de destino).

    Devolve {disponivel, nd, elemento, sugestoes[], recomendada, global_} onde `global_` é a melhor
    classificação SEM restringir ao elemento (usada para avisar quando o item parece de outra ND).
    `fornecedor` (CNPJ/CPF) separa 36 de 39; `codigo_catalogo` (CATSER/CATMAT) aciona a regra curada por código.
    """
    cls, _ = _modulos()
    saida: dict = {"disponivel": cls is not None, "nd": nd, "elemento": elemento_da_nd(nd) if nd else None,
                   "sugestoes": [], "recomendada": None, "global_": None}
    if cls is None or not descricao or not descricao.strip():
        return saida
    tipo = _tipo(objeto)
    # melhor classificação global (restrita pelo tipo do objeto e pelo fornecedor)
    glob = cls.sugerir(descricao, tipo, fornecedor=fornecedor, codigo_catalogo=codigo_catalogo)
    if glob.get("ND_Sugerida"):
        nd_g = "".join(ch for ch in glob["ND_Sugerida"] if ch.isdigit())[:6]
        m = glob["Subitem_Sugerido"].split(" - ", 1)
        sub_g = m[0].split(".")[-1] if m and "." in m[0] else None
        saida["global_"] = {"nd": nd_g, "subitem": sub_g, "nome": m[1] if len(m) > 1 else None,
                            "confianca": glob.get("Confianca_ND"), "termos": glob.get("ND_Termos")}
    if not nd or nd_indetalhada(nd):
        return saida
    elem = elemento_da_nd(nd)
    ref_mod = _modulos()[1]
    sugestoes: list[dict] = []
    regra_cat = cls.aplicar_regra_catalogo(codigo_catalogo, fornecedor) if codigo_catalogo else None
    if regra_cat and regra_cat["elemento"] == elem:
        ref_ = ref_mod.buscar(regra_cat["elemento"], regra_cat["subitem"])
        if ref_:
            conf_cat = "Alta (regra catálogo)" if regra_cat["validado"] else "Média (regra catálogo)"
            sugestoes.append({"subitem": ref_["subitem"], "nome": ref_["subitem_nome"], "score": None,
                              "confianca": conf_cat, "termos": [regra_cat["obs"] or f"catálogo {codigo_catalogo}"],
                              "origem": "catalogo"})
    regra = _regra(descricao)
    if regra and regra["elemento"] == elem and not any(x["subitem"] == regra["subitem"].zfill(2) for x in sugestoes):
        ref_ = ref_mod.buscar(regra["elemento"], regra["subitem"])
        if ref_:
            sugestoes.append({"subitem": ref_["subitem"], "nome": ref_["subitem_nome"], "score": None,
                              "confianca": "Alta (regra)", "termos": [regra["obs"] or "regra curada"], "origem": "regra"})
    candidatos = [r for r in _classificar(descricao, None) if r["elemento"] == elem]
    conf = cls._confianca(candidatos[:3], fornecedor) if candidatos else "Baixa"
    for k, r in enumerate(candidatos[:top]):
        if any(s["subitem"] == r["subitem"] for s in sugestoes):
            continue
        sugestoes.append({"subitem": r["subitem"], "nome": r["subitem_nome"], "score": r["score"],
                          "confianca": conf if k == 0 else "Alternativa", "termos": r["termos"], "origem": "similaridade"})
    saida["sugestoes"] = sugestoes[:top]
    if sugestoes and _recomendavel(sugestoes[0]["confianca"]):
        saida["recomendada"] = sugestoes[0]["subitem"]
    return saida


def verificar_subitem(descricao: str, si: str, nd: str, objeto: str | None = None,
                      fornecedor: str | None = None, codigo_catalogo: str | None = None) -> dict:
    """Confere o SI informado: existe no Manual? coincide com a sugestão? o item parece de outra ND?"""
    s = sugerir_subitens(descricao, nd, objeto, fornecedor=fornecedor, codigo_catalogo=codigo_catalogo)
    validos = {x["subitem"] for x in subitens_do_elemento(nd)}
    s["si_existe"] = (si in validos) if validos else None
    s["si_informado"] = si
    rec = s.get("recomendada")
    s["si_diverge"] = bool(rec and rec != si and s["sugestoes"] and _forte(s["sugestoes"][0]["confianca"]))
    g = s.get("global_")
    # só avisa de "outra ND" quando a classificação global é Alta (regra curada ou similaridade forte): com
    # confiança Média o classificador erra com frequência (ex.: serviço de manutenção lido como locação)
    s["nd_diverge"] = bool(g and g.get("nd") and g["nd"] != nd and _forte(g.get("confianca")))
    return s


def nd_de_destino_sugerida(descricoes: list[str], nd_nc: str, objeto: str | None) -> dict | None:
    """Para NC com ND 00: ND de destino mais frequente entre as classificações dos itens (e as alternativas)."""
    candidatas = nds_candidatas(nd_nc, objeto)
    if not candidatas:
        return None
    votos: dict[str, int] = {}
    for d in descricoes:
        s = sugerir_subitens(d, None, objeto)
        g = s.get("global_")
        if g and g.get("nd") and g["nd"][:4] == nd_nc[:4] and (g.get("confianca") or "").startswith("Alta"):
            votos[g["nd"]] = votos.get(g["nd"], 0) + 1
    if votos:
        melhor = max(votos, key=votos.get)
        return {"nd": melhor, "votos": votos, "candidatas": candidatas}
    return {"nd": None, "votos": {}, "candidatas": candidatas}
