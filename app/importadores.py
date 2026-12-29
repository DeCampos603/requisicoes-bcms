# -*- coding: utf-8 -*-
"""Importadores: transformam as fontes do repositório em índices JSON em dados/.

  nes       PDFs de Notas de Empenho (EMPENHOS/Empenhos/<UG>/)         -> dados/nes.json
  ncs       PDFs de Notas de Crédito (EMPENHOS/Notas de Crédito/<UG>/) -> dados/ncs.json
  credito   saldos por NC do Dashboard-Credito-BCMS (site/index.html)  -> dados/credito.json
  pregoes   Consolidado_Pregoes.xlsx (base do dashboard de capacidade) -> dados/pregoes.json
  uasgs     nomes das UASG (NC emitentes + consolidado)                -> dados/uasgs.json

Uso:  py -3 -m app.importadores todos
      py -3 -m app.importadores pregoes --xlsx "caminho\\Consolidado_Pregoes.xlsx"
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import sys
import threading
import time
from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Callable

from . import config
from .dinheiro import ZERO, ValorInvalido, parse_decimal
from .leitor_nc import ler_nc
from .leitor_ne import completar_registro, ler_ne
from .leitor_tg import LayoutTGError, ler_linhas

Progresso = Callable[[str], None]


def _versao(registro: dict) -> int:
    """Versão do documento como número ('009' < '010'; como texto, '999' > '1000')."""
    try:
        return int(registro.get("versao") or 0)
    except (TypeError, ValueError):
        return 0


def _gravar(nome: str, dados: dict) -> Path:
    config.DADOS.mkdir(parents=True, exist_ok=True)
    destino = config.DADOS / nome
    with config.ARQUIVO_LOCK:
        tmp = destino.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(dados, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(destino)  # troca atômica: nunca deixa índice pela metade
    return destino


def _agora() -> str:
    return datetime.now().strftime("%d/%m/%Y %H:%M")


# ----------------------------------------------------------------------------- NE
def _pastas_ne() -> dict[str, list[Path]]:
    pastas: dict[str, list[Path]] = {}
    for ug in config.NE_DIRS:
        pastas[ug] = [
            config.NE_DIRS[ug],
            config.UPLOAD_NE_DIRS[ug],
            config.DADOS_NE_DIRS[ug],
            config.REPO / "Acervo-Empenhos-BCMS-2026" / "Empenhos" / ug,
            config.REPO / "EMPENHOS" / "Empenhos" / ug,
        ]
    return pastas


def _conciliar_planilha_empenhos(nes: dict[str, dict], progresso: Progresso = print) -> int:
    """Lê EMPENHOS/EMPENHO.xlsx (se existir) e enriquece nes com os dados e situações do Tesouro Gerencial."""
    caminho_planilha = config.EMPENHOS_RAIZ / "EMPENHO.xlsx"
    if not caminho_planilha.is_file():
        return 0
    try:
        import openpyxl
        wb = openpyxl.load_workbook(caminho_planilha, data_only=True)
        ws = wb.active
        rows = list(ws.iter_rows(values_only=True))
    except Exception as e:
        progresso(f"  [Aviso] Falha ao ler {caminho_planilha.name}: {e}")
        return 0

    planilha_nes: dict[str, dict] = {}
    try:
        # Toda linha da NE é uma operação, não só a primeira: sem as demais, reforço e anulação somem.
        for linha in ler_linhas(rows, ("ug", "emissao", "ne", "favorecido_doc", "favorecido_nome", "valor",
                                       "nd", "pi", "op_valor", "op_nome", "tipo_codigo")):
            ne_str = linha.texto("ne")
            if not ("16032900001" in ne_str or "16732900001" in ne_str):
                continue
            ug = ne_str[:6]
            chave = ne_str[11:]
            k = f"{ug}:{chave}"
            if k not in planilha_nes:
                planilha_nes[k] = {
                    "ug": ug, "chave": chave, "ano": int(chave[:4]), "numero": int(chave[6:]),
                    "favorecido_codigo": linha.texto("favorecido_doc"),
                    "favorecido_nome": linha.texto("favorecido_nome"),
                    "nd": linha.texto("nd"), "pi": linha.texto("pi"), "dia": linha.texto("emissao"),
                    "tipo": linha.texto("tipo_codigo"), "valor_liquido": linha.decimal("valor"),
                    "inclusoes": ZERO, "reforcos": ZERO, "anulacoes": ZERO,
                }
            reg = planilha_nes[k]
            op = linha.texto("op_nome").upper()
            if "INCLUSA" in op:
                reg["inclusoes"] += linha.decimal("op_valor")
            elif "REFORC" in op:
                reg["reforcos"] += linha.decimal("op_valor")
            elif "ANULA" in op or "CANCEL" in op:
                reg["anulacoes"] += linha.decimal("op_valor")
            else:
                progresso(f"  [Aviso] {caminho_planilha.name}, linha {linha.numero}: operação {op!r} fora da "
                          f"classificação de {chave} (o valor líquido não é afetado).")
    except LayoutTGError as e:
        progresso(f"  *** ATENÇÃO: {caminho_planilha.name} ignorada, nenhuma NE conciliada com o TG. {e}")
        return 0

    novas_sem_pdf = 0
    for k, d in planilha_nes.items():
        v = d["valor_liquido"]
        if v <= ZERO:
            sit = "TOTALMENTE_ANULADO"
            rot = "Totalmente Anulada"
        elif d["reforcos"] > ZERO and d["anulacoes"] > ZERO:
            sit = "MISTO"
            rot = "Reforçada e Parcialmente Anulada"
        elif d["reforcos"] > ZERO:
            sit = "REFORCADO"
            rot = "Reforçada"
        elif d["anulacoes"] > ZERO:
            sit = "PARCIALMENTE_ANULADO"
            rot = "Parcialmente Anulada"
        else:
            sit = "NORMAL"
            rot = "Empenho Inicial"

        if k in nes:
            ne = nes[k]
            ne["saldo_planilha"] = str(v)
            ne["situacao_planilha"] = sit
        else:
            ug = d["ug"]
            chave = d["chave"]
            nes[k] = {
                "ug_pasta": ug,
                "chave": chave,
                "ano": d["ano"],
                "numero": d["numero"],
                "favorecido_codigo": d["favorecido_codigo"],
                "favorecido_nome": d["favorecido_nome"],
                "valor_atual": str(v),
                "valor_incluido": str(d["inclusoes"]),
                "valor_reforcado": str(d["reforcos"]),
                "valor_anulado": str(d["anulacoes"]),
                "situacao": sit,
                "situacao_rotulo": rot,
                "saldo_planilha": str(v),
                "situacao_planilha": sit,
                "data_emissao": d["dia"],
                "nd": d["nd"],
                "pi": d["pi"],
                "tipo_empenho": d["tipo"],
                "versao": "001",
                "tem_pdf": False,
                "caminho": None,
                "itens": [],
                "derivados": {},
                "avisos": ["Documento presente na planilha EMPENHO.xlsx, mas PDF ausente da pasta de empenhos."]
            }
            novas_sem_pdf += 1

    if novas_sem_pdf > 0:
        progresso(f"  Planilha EMPENHO.xlsx: {len(planilha_nes)} NEs conciliadas ({novas_sem_pdf} sem PDF arquivadas)")
    else:
        progresso(f"  Planilha EMPENHO.xlsx: {len(planilha_nes)} NEs conciliadas")
    return novas_sem_pdf


_NE_SIAFI_RE = re.compile(r"^NE_(\d{6})_(202\dNE\d{6})_v(\d+)_([^_]+)_(\d{14})(?:_\d+)?\.pdf$", re.IGNORECASE)
_NC_SIAFI_RE = re.compile(r"^NC_(\d{6})_(202\dNC\d{6})_v(\d+)_(\d{14})(?:_\d+)?\.pdf$", re.IGNORECASE)


def _limpar_snapshots_antigos(
    destino_local: Path,
    pattern: re.Pattern[str],
    chave_grupo: tuple[str, str],
    vencedor: str,
) -> None:
    """Remove cópias locais de snapshots anteriores da mesma chave SIAFI para enxugar dados/."""
    for arq in destino_local.glob("*.pdf"):
        if arq.name == vencedor:
            continue
        m = pattern.match(arq.name)
        if m and (m.group(1), m.group(2)) == chave_grupo:
            try:
                arq.unlink(missing_ok=True)
            except OSError:
                pass


def _sincronizar_copia_local(pdf: Path, destino_local: Path) -> None:
    copia_local = destino_local / pdf.name
    if pdf.parent != destino_local and not copia_local.is_file():
        try:
            shutil.copy2(pdf, copia_local)
        except Exception:
            pass


def _coletar_candidatos_pdf(
    pastas: list[Path] | tuple[Path, ...],
    destino_local: Path,
    pattern: re.Pattern[str],
) -> tuple[dict[tuple[str, str], list[tuple[int, str, int, Path]]], list[Path]]:
    """Agrupa PDFs SIAFI por (ug/emitente, chave) ordenados do mais recente ao mais antigo."""
    grupos: dict[tuple[str, str], list[tuple[int, str, int, Path]]] = defaultdict(list)
    avulsos: list[Path] = []
    nomes_vistos: set[str] = set()
    for pasta in dict.fromkeys(pastas):
        if not pasta.is_dir():
            continue
        for pdf in sorted(pasta.glob("*.pdf")):
            if pdf.name in nomes_vistos:
                continue
            nomes_vistos.add(pdf.name)
            m = pattern.match(pdf.name)
            if m:
                chave_grupo = (m.group(1), m.group(2))
                versao_int = int(m.group(3))
                ts = m.groups()[-1]
                prioridade_oficial = 1 if pasta != destino_local else 0
                grupos[chave_grupo].append((versao_int, ts, prioridade_oficial, pdf))
            else:
                avulsos.append(pdf)
    for lista in grupos.values():
        lista.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
    return grupos, avulsos


def _processar_pdf_ne(pdf: Path, ug: str, nes: dict[str, dict], falhas: list[dict]) -> bool:
    try:
        ne = ler_ne(pdf)
    except Exception as e:  # PDF corrompido não derruba a importação
        falhas.append({"arquivo": pdf.name, "erro": str(e)})
        return False
    if not ne.get("chave"):
        falhas.append({"arquivo": pdf.name, "erro": "NE sem número identificável"})
        return False
    ne["ug_pasta"] = ug
    ne["caminho"] = str(pdf)
    completar_registro(ne)
    chave = f"{ug}:{ne['chave']}"
    antiga = nes.get(chave)
    # se a mesma NE existe mais de uma vez, vale a versão numericamente maior
    if antiga is None or _versao(ne) >= _versao(antiga):
        nes[chave] = ne
    return True


def importar_nes(progresso: Progresso = print) -> dict:
    todas_pastas = [p for pastas in _pastas_ne().values() for p in pastas if p.is_dir()]
    if not todas_pastas:
        raise FileNotFoundError("Pastas de empenhos (NE) não encontradas em EMPENHOS nem em dados/ne.")
    nes: dict[str, dict] = {}
    falhas: list[dict] = []
    for ug, pastas in _pastas_ne().items():
        destino_local = config.DADOS_NE_DIRS[ug]
        destino_local.mkdir(parents=True, exist_ok=True)
        grupos, avulsos = _coletar_candidatos_pdf(pastas, destino_local, _NE_SIAFI_RE)
        for chave_grupo, candidatos in grupos.items():
            for _, _, _, pdf in candidatos:
                if _processar_pdf_ne(pdf, ug, nes, falhas):
                    _sincronizar_copia_local(pdf, destino_local)
                    _limpar_snapshots_antigos(destino_local, _NE_SIAFI_RE, chave_grupo, pdf.name)
                    break
        for pdf in avulsos:
            _sincronizar_copia_local(pdf, destino_local)
            _processar_pdf_ne(pdf, ug, nes, falhas)
        progresso(f"  NE {ug}: {sum(1 for k in nes if k.startswith(ug + ':'))} lidas")
    saida = {"gerado_em": _agora(), "total": len(nes), "falhas": falhas, "nes": nes}
    _conciliar_planilha_empenhos(nes, progresso=progresso)
    saida["total"] = len(nes)
    _gravar("nes.json", saida)
    return {"nes": len(nes), "falhas": len(falhas)}


# ----------------------------------------------------------------------------- NC
def _processar_pdf_nc(
    pdf: Path,
    ug: str,
    ncs: dict[str, dict],
    uasgs: dict[str, str],
    falhas: list[dict],
) -> bool:
    try:
        nc = ler_nc(pdf)
    except Exception as e:
        falhas.append({"arquivo": pdf.name, "erro": str(e)})
        return False
    if not nc.get("chave") or not nc.get("ug_emitente"):
        falhas.append({"arquivo": pdf.name, "erro": "NC sem número ou emitente identificável"})
        return False
    nc["ug_pasta"] = ug
    nc["caminho"] = str(pdf)
    if nc.get("nome_emitente"):
        uasgs[nc["ug_emitente"]] = nc["nome_emitente"]
    for it in nc["itens"]:
        uasgs.setdefault(it["ug_favorecida"], it["nome_favorecida"])
    chave = f"{nc['ug_emitente']}:{nc['chave']}"
    antiga = ncs.get(chave)
    if antiga is None or _versao(nc) >= _versao(antiga):
        ncs[chave] = nc
    return True


def importar_ncs(progresso: Progresso = print) -> dict:
    todas_pastas = [
        p for ug in config.NC_DIRS for p in (
            config.NC_DIRS[ug],
            config.UPLOAD_NC_DIRS[ug],
            config.DADOS_NC_DIRS[ug],
            config.REPO / "Acervo-Empenhos-BCMS-2026" / "Notas de Crédito" / ug,
            config.REPO / "EMPENHOS" / "Notas de Crédito" / ug,
        ) if p.is_dir()
    ]
    if not todas_pastas:
        raise FileNotFoundError("Pastas de notas de crédito (NC) não encontradas em EMPENHOS nem em dados/nc.")
    ncs: dict[str, dict] = {}
    falhas: list[dict] = []
    uasgs: dict[str, str] = {}
    for ug in config.NC_DIRS:
        destino_local = config.DADOS_NC_DIRS[ug]
        destino_local.mkdir(parents=True, exist_ok=True)
        pastas_varredura = (
            config.NC_DIRS[ug],
            config.UPLOAD_NC_DIRS[ug],
            config.DADOS_NC_DIRS[ug],
            config.REPO / "Acervo-Empenhos-BCMS-2026" / "Notas de Crédito" / ug,
            config.REPO / "EMPENHOS" / "Notas de Crédito" / ug,
        )
        grupos, avulsos = _coletar_candidatos_pdf(pastas_varredura, destino_local, _NC_SIAFI_RE)
        for chave_grupo, candidatos in grupos.items():
            for _, _, _, pdf in candidatos:
                if _processar_pdf_nc(pdf, ug, ncs, uasgs, falhas):
                    _sincronizar_copia_local(pdf, destino_local)
                    _limpar_snapshots_antigos(destino_local, _NC_SIAFI_RE, chave_grupo, pdf.name)
                    break
        for pdf in avulsos:
            _sincronizar_copia_local(pdf, destino_local)
            _processar_pdf_nc(pdf, ug, ncs, uasgs, falhas)
        progresso(f"  NC {ug}: {sum(1 for v in ncs.values() if v['ug_pasta'] == ug)} lidas")
    _gravar("ncs.json", {"gerado_em": _agora(), "total": len(ncs), "falhas": falhas, "ncs": ncs})
    _mesclar_uasgs(uasgs, "nc")
    return {"ncs": len(ncs), "falhas": len(falhas)}


# ----------------------------------------------------------------------------- crédito (dashboard)
def _bloco_js(texto: str, nome: str):
    m = re.search(rf"(?:const|var|let)\s+{nome}\s*=\s*", texto)
    if not m:
        raise ValueError(f"Bloco {nome} não encontrado no HTML do dashboard (layout mudou?).")
    return json.JSONDecoder().raw_decode(texto[m.end():])[0]


def _normalizar_posicao_credito(texto: str | None, arquivo: Path) -> str | None:
    if texto:
        m = re.search(r"(\d{2}/\d{2}/\d{4})\s*(?:às\s*)?(\d{2}:\d{2})", texto)
        if m:
            return f"{m.group(1)} {m.group(2)}"
    try:
        return datetime.fromtimestamp(arquivo.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
    except Exception:
        return None


def _carregar_histdata_dashboard(caminho: Path) -> tuple[dict, str | None, Path]:
    if caminho.suffix.lower() != ".json" and caminho.is_file():
        html = caminho.read_text(encoding="utf-8")
        try:
            hist = _bloco_js(html, "HISTDATA")
            m = re.search(r"atualizado em (\d{2}/\d{2}/\d{4}) às (\d{2}:\d{2})", html)
            texto_pos = f"{m.group(1)} {m.group(2)}" if m else None
            return hist, _normalizar_posicao_credito(texto_pos, caminho), caminho
        except ValueError:
            pass

    candidatos_json = [
        caminho if caminho.suffix.lower() == ".json" else None,
        caminho.parent / "data" / "data.json",
        caminho.parent.parent / "data" / "data.json",
    ]
    for arq_json in candidatos_json:
        if arq_json and arq_json.is_file():
            try:
                dados_json = json.loads(arq_json.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            hist = dados_json.get("histdata")
            if isinstance(hist, dict) and "items" in hist:
                gerado_em = str((dados_json.get("metadata") or {}).get("gerado_em") or "")
                return hist, _normalizar_posicao_credito(gerado_em, arq_json), arq_json

    legacy = caminho.parent / "legacy_v1.html"
    if legacy.is_file():
        html_leg = legacy.read_text(encoding="utf-8")
        hist = _bloco_js(html_leg, "HISTDATA")
        m = re.search(r"atualizado em (\d{2}/\d{2}/\d{4}) às (\d{2}:\d{2})", html_leg)
        texto_pos = f"{m.group(1)} {m.group(2)}" if m else None
        return hist, _normalizar_posicao_credito(texto_pos, legacy), legacy

    raise ValueError("Bloco HISTDATA não encontrado no HTML do dashboard (layout mudou?).")


def importar_credito(progresso: Progresso = print) -> dict:
    caminho = config.CREDITO_HTML
    if (
        not caminho.is_file()
        and not (caminho.parent / "data" / "data.json").is_file()
        and not (caminho.parent.parent / "data" / "data.json").is_file()
    ):
        raise FileNotFoundError(f"Dashboard de crédito não encontrado: {caminho}")
    hist, posicao, origem = _carregar_histdata_dashboard(caminho)
    ncs: dict[str, dict] = {}
    for it in hist["items"]:
        if it["fav_cod"] not in ("160329", "167329"):
            continue
        chave = f"{it['emit_cod']}:{it['nc'][-12:]}"  # UG emitente : AAAANC999999
        cel = it.get("itens") or [{"acao": it["acao"], "pi": it["pi"], "nd": it["nd"],
                                    "prov": it["prov"], "emp": it["emp"], "cred": it["cred"]}]
        reg = ncs.setdefault(chave, {
            "emit": it["emit_cod"], "chave": it["nc"][-12:], "dia": it["dia"], "op": it["op"],
            "obj": it.get("obj"), "favorecidas": {},
        })
        reg["favorecidas"][it["fav_cod"]] = {
            "status": it.get("status"),
            "prov": it["prov"], "emp": it["emp"], "cred": it["cred"],
            "celulas": [{"ptres": c["acao"], "pi": c["pi"], "nd": c["nd"], "prov": c["prov"],
                         "emp": c["emp"], "cred": c["cred"]} for c in cel],
        }
    _gravar("credito.json", {"posicao": posicao, "origem": str(origem), "importado_em": _agora(),
                             "total": len(ncs), "ncs": ncs})
    progresso(f"  Crédito: {len(ncs)} NC do BCMS (posição {posicao})")
    return {"ncs": len(ncs), "posicao": posicao}


# ----------------------------------------------------------------------------- pregões
def _num(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return parse_decimal(v)
    except ValorInvalido:
        return None


def _txt_ou_none(v) -> str | None:
    s = str(v or "").strip()
    return s if s and s.lower() not in ("nan", "none") else None


def _data_br(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d")
    s = str(v).strip()
    m = re.fullmatch(r"(\d{2})/(\d{2})/(\d{4})", s)
    return f"{m.group(3)}-{m.group(2)}-{m.group(1)}" if m else None


def importar_pregoes(xlsx: Path | None = None, progresso: Progresso = print) -> dict:
    from openpyxl import load_workbook

    xlsx = Path(xlsx) if xlsx else config.PREGOES_XLSX
    if not xlsx.is_file():
        raise FileNotFoundError(f"Consolidado de pregões não encontrado: {xlsx}")
    uasg_propria = config.unidade()["uasg_propria"]
    papel_de = {c["consolidado"]: c["id"] for c in config.catalogos()["tipos_unidade"]}
    progresso(f"  Lendo {xlsx.name} (pode levar cerca de 1 minuto)...")
    wb = load_workbook(xlsx, read_only=True, data_only=True)
    ws = wb[wb.sheetnames[0]]
    linhas = ws.iter_rows(values_only=True)
    cab = [str(c or "").strip() for c in next(linhas)]
    ix = {c: i for i, c in enumerate(cab)}
    exigidas = ["UASG_Gerenciadora", "Pregão", "Nr Item", "UASG", "Tipo UASG", "Val. Unitário", "Qtd. Saldo"]
    faltam = [c for c in exigidas if c not in ix]
    if faltam:
        raise ValueError(f"Layout do consolidado mudou: colunas ausentes {faltam}")

    def g(r, col):
        i = ix.get(col)
        return r[i] if i is not None and i < len(r) else None

    pregoes: dict[str, dict] = {}
    nomes_uasg: dict[str, str] = {}
    datas_coleta: list[str] = []
    lidas = repetidas = 0
    for r in linhas:
        lidas += 1
        uasg_txt = str(g(r, "UASG") or "")
        m_u = re.match(r"(\d{6})\s*-\s*(.+)", uasg_txt)
        if m_u:
            nomes_uasg.setdefault(m_u.group(1), m_u.group(2).strip())
        if not uasg_txt.startswith(uasg_propria):
            continue
        ugg = str(g(r, "UASG_Gerenciadora") or "").strip()
        numero = str(g(r, "Pregão") or "").replace("_", "/")
        papel = papel_de.get(str(g(r, "Tipo UASG") or "").strip())
        if not (ugg and numero and papel):
            continue
        chave = f"{ugg}:{numero}:{papel}"
        reg = pregoes.setdefault(chave, {
            "id": chave, "ugg": ugg, "numero": numero, "modalidade": "PREGAO",
            "tipo_unidade": papel, "itens": [],
        })
        forn = str(g(r, "Fornecedor") or "")
        m_f = re.match(r"([\d./A-Z-]+?)\s+-\s+(.+)", forn)
        d = _data_br(g(r, "Data_Coleta"))
        if d:
            datas_coleta.append(d)
        linha_item = {
            "item": g(r, "Nr Item"),
            "ata": str(g(r, "Nr Ata") or "").strip() or None,
            "descricao": str(g(r, "Descrição detalhada") or "").strip(),
            "catmat": str(g(r, "CATMAT_CATSER_Codigo") or "").strip() or None,
            "catmat_nome": str(g(r, "CATMAT_CATSER_Nome") or "").strip() or None,
            "catalogo": str(g(r, "Catalogo_Tipo") or "").strip() or None,
            "categoria": str(g(r, "Categoria_Geral") or "").strip() or None,
            "nd_sugerida": str(g(r, "ND_Sugerida") or "").strip() or None,
            "subitem_sugerido": str(g(r, "Subitem_Sugerido") or "").strip() or None,
            "fornecedor_cnpj": m_f.group(1) if m_f else None,
            "fornecedor_nome": m_f.group(2).strip() if m_f else (forn.strip() or None),
            "vigencia_ini": _data_br(g(r, "Início Vig Ata")),
            "vigencia_fim": _data_br(g(r, "Fim Vig Ata")),
            "status": str(g(r, "Status_Ata") or "").strip() or None,
            "valor_unitario": str(_num(g(r, "Val. Unitário"))) if _num(g(r, "Val. Unitário")) is not None else None,
            # Do PNCP (robô, colunas novas em 12/2026). Em maior desconto o
            # valor_unitario continua 1,00 (valor da ata) e o líquido é o preço de empenho.
            "criterio": _txt_ou_none(g(r, "Criterio_Julgamento")),
            "percentual_desconto": str(_num(g(r, "Percentual_Desconto"))) if _num(g(r, "Percentual_Desconto")) is not None else None,
            "valor_liquido": str(_num(g(r, "Val_Unitario_Liquido"))) if _num(g(r, "Val_Unitario_Liquido")) is not None else None,
            "qtd_homologada": str(_num(g(r, "Qtd Homologada"))) if _num(g(r, "Qtd Homologada")) is not None else None,
            "qtd_autorizada": str(_num(g(r, "Qtd. Autorizada"))) if _num(g(r, "Qtd. Autorizada")) is not None else None,
            "qtd_saldo": str(_num(g(r, "Qtd. Saldo"))) if _num(g(r, "Qtd. Saldo")) is not None else None,
            "link": str(g(r, "Link_Item") or "").strip() or None,
        }
        if linha_item in reg["itens"]:  # a planilha repete linhas idênticas (mesmo item/ata/fornecedor/saldo): conta uma vez só
            repetidas += 1
            continue
        reg["itens"].append(linha_item)
    wb.close()
    from .base import sintetizar_objeto_pregao
    for reg in pregoes.values():
        reg["itens"].sort(key=lambda i: (i["item"] if isinstance(i["item"], int) else 10**9))
        reg["n_itens"] = len(reg["itens"])
        fins = [i["vigencia_fim"] for i in reg["itens"] if i["vigencia_fim"]]
        reg["vigencia_fim_min"] = min(fins) if fins else None
        reg["vigencia_fim_max"] = max(fins) if fins else None
        reg["fornecedores"] = sorted({i["fornecedor_nome"] for i in reg["itens"] if i["fornecedor_nome"]})
        obj, cats = sintetizar_objeto_pregao(reg)
        reg["objeto"] = obj
        reg["categorias"] = cats
    posicao = max(datas_coleta) if datas_coleta else None
    _gravar("pregoes.json", {
        "posicao": posicao, "origem": xlsx.name, "importado_em": _agora(),
        "linhas_lidas": lidas, "total": len(pregoes),
        "pregoes": dict(sorted(pregoes.items())),
    })
    _mesclar_uasgs(nomes_uasg, "consolidado")
    progresso(f"  Pregões: {len(pregoes)} (pregão × UASG gerenciadora × papel do BCMS); posição {posicao}"
              + (f"; {repetidas} linha(s) idêntica(s) repetida(s) na planilha ignorada(s)" if repetidas else ""))
    return {"pregoes": len(pregoes), "posicao": posicao, "linhas_repetidas": repetidas}


# ----------------------------------------------------------------------------- UASG
def _mesclar_uasgs(novos: dict[str, str], origem: str) -> None:
    arq = config.DADOS / "uasgs.json"
    atual = json.loads(arq.read_text(encoding="utf-8")) if arq.is_file() else {"uasgs": {}}
    for cod, nome in novos.items():
        reg = atual["uasgs"].setdefault(cod, {})
        # nome completo (NC) tem prioridade sobre a sigla do consolidado
        if origem == "nc":
            reg["nome"] = nome
        else:
            reg.setdefault("sigla", nome)
    atual["atualizado_em"] = _agora()
    _gravar("uasgs.json", atual)


# ----------------------------------------------------------------------------- CLI
def importar_pca_etapa(progresso: Progresso = print) -> dict:
    from . import pca
    return pca.importar_pca(progresso)


def importar_catalogo_etapa(progresso: Progresso = print) -> dict:
    from . import pca
    return pca.importar_catalogo(progresso)


def sincronizar_consulta_acervo(progresso: Progresso = print, atualizar_ponte: bool = True) -> dict:
    """Atualiza Acervo-Empenhos-BCMS-2026/banco_consulta_bcms.json e o mapa na ponte Apps Script."""
    if os.environ.get("REQEMP_SYNC_CONSULTA") == "0":
        return {"ignorado": True, "motivo": "desabilitado"}
    if config.DADOS.resolve() != (config.PROJETO / "dados").resolve():
        return {"ignorado": True, "motivo": "diretorio de dados alternativo"}
    script = config.REPO / "Consulta-Acervo-BCMS" / "scripts" / "gerar_banco_consulta.py"
    if not script.is_file() or not config.EMPENHOS_RAIZ.is_dir():
        return {"ignorado": True, "motivo": "fora do workspace local"}

    spec = importlib.util.spec_from_file_location("consulta_acervo_gerador", script)
    if spec is None or spec.loader is None:
        return {"ignorado": True, "motivo": "falha ao carregar gerador"}
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    saida_banco = config.EMPENHOS_RAIZ / "banco_consulta_bcms.json"
    banco = mod.gerar_banco(
        acervo_dir=config.EMPENHOS_RAIZ,
        req_dados_dir=config.DADOS,
        req_projeto_dir=config.PROJETO,
        dash_json_path=config.REPO / "Dashboard-Credito-BCMS" / "data" / "data.json",
        saida_path=saida_banco,
    )
    totais = banco["meta"]["totais"]
    resumo = {
        "nes": totais["qtd_nes"],
        "ncs": totais["qtd_ncs"],
        "nes_com_pdf": totais["qtd_nes_com_pdf"],
        "ncs_com_pdf": totais["qtd_ncs_com_pdf"],
        "saida": str(saida_banco),
    }
    msg = (
        f"  Consulta Acervo: {totais['qtd_nes']} NEs, {totais['qtd_ncs']} NCs "
        f"salvas em {saida_banco.name}"
    )
    if atualizar_ponte:
        ponte = mod.notificar_ponte_apps_script()
        resumo["ponte_drive"] = ponte
        if ponte.get("ok"):
            msg += f" | Ponte Drive: {ponte.get('arquivos_mapeados')} PDFs mapeados"
        elif ponte.get("erro"):
            msg += f" | Aviso ponte Drive: {ponte.get('erro')}"
    progresso(msg)
    return resumo


ETAPAS = {"nes": importar_nes, "ncs": importar_ncs, "credito": importar_credito, "pregoes": importar_pregoes,
          "pca": importar_pca_etapa, "catalogo": importar_catalogo_etapa,
          "consulta_acervo": sincronizar_consulta_acervo}


def atualizar_tudo(progresso: Progresso = print, xlsx: Path | None = None) -> dict:
    resumo: dict = {}
    # pca e catalogo vêm da API pública (rede): a falha deles não impede o restante
    for nome in ("ncs", "nes", "credito", "pregoes", "pca", "catalogo", "consulta_acervo"):
        t0 = time.time()
        progresso(f"[{nome}]")
        try:
            resumo[nome] = importar_pregoes(xlsx, progresso) if nome == "pregoes" else ETAPAS[nome](progresso)
        except Exception as e:  # uma fonte ausente não impede as demais
            resumo[nome] = {"erro": f"{type(e).__name__}: {e}"}
            progresso(f"  FALHOU: {e}")
        resumo[nome]["segundos"] = round(time.time() - t0, 1)
    return resumo


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("etapa", choices=["todos", *ETAPAS])
    ap.add_argument("--xlsx", help="Consolidado_Pregoes.xlsx alternativo")
    args = ap.parse_args(argv)
    xlsx = Path(args.xlsx) if args.xlsx else None
    if args.etapa == "todos":
        resumo = atualizar_tudo(xlsx=xlsx)
    elif args.etapa == "pregoes":
        resumo = {"pregoes": importar_pregoes(xlsx)}
    else:
        resumo = {args.etapa: ETAPAS[args.etapa]()}
        if args.etapa in ("nes", "ncs", "credito"):
            try:
                resumo["consulta_acervo"] = sincronizar_consulta_acervo()
            except Exception as exc:
                resumo["consulta_acervo"] = {"erro": f"{type(exc).__name__}: {exc}"}
    print(json.dumps(resumo, ensure_ascii=False, indent=1))
    return 1 if any("erro" in v for v in resumo.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
