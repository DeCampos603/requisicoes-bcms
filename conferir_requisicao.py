# -*- coding: utf-8 -*-
"""Conferidor de requisição de empenho por linha de comando (sem abrir o servidor).

Fluxo "foto da requisição → NE":
  1. O Claude lê a foto e transcreve para um JSON no mesmo formato do formulário (ver docs/PROCEDIMENTO-FOTO-PARA-NE.md).
  2. Este script roda o MESMO motor de regras do sistema (app/regras.py) contra as bases reais
     (pregões, NC, crédito, NE) e imprime erros, alertas e informações.
  3. Imprime o roteiro de campos do Compras.gov.br Contratos (Gestão Orçamentária > Minuta Empenho),
     na ordem dos 8 fluxos do manual v1.45.0 (págs. 113-120), já com os valores a digitar.
  4. Com --gerar, regenera o PDF corrigido da requisição (mesmo caminho do botão "Gerar PDF").

Uso:
  py -3 -X utf8 conferir_requisicao.py caso.json
  py -3 -X utf8 conferir_requisicao.py caso.json --tipo reforco
  py -3 -X utf8 conferir_requisicao.py caso.json --gerar --ciente   # só depois de o usuário aprovar

Saída: código 0 sem erros; 1 com erros; 2 com alertas sem ciência (só se não houver erros).
Nada é enviado ao SIAFI nem ao Compras.gov.br: o script só lê e confere.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

PROJETO = Path(__file__).resolve().parent
if str(PROJETO) not in sys.path:
    sys.path.insert(0, str(PROJETO))

from app import base, plano_emissao, regras  # noqa: E402
from app.dinheiro import brl  # noqa: E402

LOCAL_ENTREGA = "Estrada São Pedro de Alcântara, 3506 - Realengo / Vila Militar (BCMS)"  # informado pelo usuário em 01/12/2026

SELO = {"ERRO": "[ERRO]  ", "ALERTA": "[ALERTA]", "INFO": "[info]  "}


def _defasagem() -> list[str]:
    """Bases velhas geram falsa conferência: diz a idade de cada uma."""
    s = base.status()
    avisos = []
    if s["defasagem"]["defasado_pregoes"]:
        avisos.append(f"Pregões com {s['defasagem']['dias_pregoes']} dias (limite 15): rode atualizar_dados.bat.")
    if s["defasagem"]["defasado_credito"]:
        avisos.append(f"Crédito com {s['defasagem']['dias_credito']} dias (limite 7): rode atualizar_dados.bat.")
    return [f"Posição: pregões {s['pregoes']['posicao']} · crédito {s['credito']['posicao']} · "
            f"NE {s['nes']['gerado_em']} · NC {s['ncs']['gerado_em']}"] + avisos


CAMPO_LEGIVEL = {"valor_unit": "Valor unitário", "qtde": "Quantidade", "si": "Subitem", "cnpj": "Fornecedor",
                 "total_informado": "Total", "tipo_empenho": "Tipo de empenho", "item": "Item", "descricao": "Descrição"}
_RE_CAMPO = re.compile(r"^(?:licitacoes_extras\[(\d+)\]\.)?fornecedores\[(\d+)\](?:\.itens\[(\d+)\])?\.(\w+)$")


def _onde(campo: str, dados: dict) -> str:
    """'fornecedores[0].itens[2].valor_unit' → 'LUTHOR … · item 24 · Valor unitário' (lê nome e nº do item no JSON da foto)."""
    m = _RE_CAMPO.match(campo)
    if not m:
        return CAMPO_LEGIVEL.get(campo, campo)
    k, fi, ii, nome_campo = m.groups()
    bloco = dados if k is None else ((dados.get("licitacoes_extras") or [])[int(k)] if int(k) < len(dados.get("licitacoes_extras") or []) else {})
    forns = bloco.get("fornecedores") or []
    f = forns[int(fi)] if int(fi) < len(forns) else {}
    partes = [(f.get("nome") or f"fornecedor {int(fi) + 1}")[:28]]
    if ii is not None:
        itens = f.get("itens") or []
        it = itens[int(ii)] if int(ii) < len(itens) else {}
        partes.append(f"item {it.get('item', int(ii) + 1)}")
    partes.append(CAMPO_LEGIVEL.get(nome_campo, nome_campo))
    return " · ".join(partes)


def tabela_foto_x_correto(av: regras.Avaliacao, dados: dict) -> list[str]:
    """Só os achados que trazem o valor da foto e o valor correto (de/para): é o que muda na requisição corrigida."""
    linhas = [a for a in av.achados if a.de is not None and a.nivel in ("ERRO", "ALERTA")]
    if not linhas:
        return []
    out = ["| Onde | Na foto | Correto | Nível | Motivo |", "|---|---|---|---|---|"]
    for a in linhas:
        out.append(f"| {_onde(a.campo, dados)} | {a.de} | {a.para or '-'} | {a.nivel} | {a.codigo} |")
    return out


def roteiro_comprasgov(av: regras.Avaliacao) -> list[str]:
    """Campos de cada fluxo do manual (Gestão Orçamentária > Minuta Empenho > Adicionar). Só imprime o que a base confirmou."""
    n = av.norm
    L: list[str] = []
    cab = n.get("cabecalho") or {}
    blocos = n.get("licitacoes") or [{"licitacao": n.get("licitacao") or {}, "fornecedores": n.get("fornecedores") or []}]
    for k, bl in enumerate(blocos, 1):
        lic, forns = bl["licitacao"], bl["fornecedores"]
        if len(blocos) > 1:
            L.append(f"=== MINUTA {k} de {len(blocos)} · PE {lic.get('numero')} (UASG {lic.get('ugg')}): uma minuta por pregão; dentro dela, uma NE por fornecedor ===")
        L.append("FLUXO 1 - Tipo da minuta: COMPRA (ata de RP). Atenção: se o pregão tem contrato vinculado, use tipo CONTRATO.")
        L.append(f"   Unidade Compra (UASG que fez a compra) = {lic.get('ugg')} · Modalidade = {lic.get('modalidade')} · Número/Ano = {lic.get('numero')}")
        forns = [f for f in forns if any((i.get("qtde") or 0) - (i.get("ja_empenhada") or 0) > 0 for i in f.get("itens") or [])] or forns
        for f in forns:
            ja_f = any((i.get("ja_empenhada") or 0) > 0 for i in f.get("itens") or [])
            L.append(f"FLUXO 2 - Fornecedor: {f.get('cnpj')} - {f.get('nome')}"
                     + (f"  [já tem NE inicial{' ' + str(f['ne_inicial']) if f.get('ne_inicial') else ''}: o que falta sai por REFORÇO em Alterar Empenho (manual pp. 121-122), não por nova minuta]" if ja_f else ""))
            L.append("FLUXO 3 - Itens (marcar só estes; o sistema oculta item sem saldo ou vigência vencida):")
            for it in f.get("itens") or []:
                ja = it.get("ja_empenhada") or 0
                falta = (it.get("qtde") or 0) - ja
                if ja > 0 and falta <= 0:
                    continue  # item integralmente empenhado na NE inicial
                vu = it.get("valor_unit")
                if ja > 0:
                    L.append(f"   item {it.get('item')} · documento prevê {it.get('qtde')} un.; já empenhadas {ja}; a reforçar {falta} × "
                             f"{brl(vu) if vu is not None else '?'} = {brl(falta * vu) if vu is not None else '?'}")
                else:
                    L.append(f"   item {it.get('item')} · qtde {it.get('qtde')} × {brl(vu) if vu is not None else '?'}"
                             f" = {brl(it['total']) if it.get('total') is not None else '?'}")
        for fo in (n.get("fontes") or ([n["fonte"]] if n.get("fonte") else [])):
            L.append(f"FLUXO 4 - Crédito disponível (UG emitente {fo.get('ug')}): PTRES {fo.get('ptres')} · Fonte {fo.get('fonte_rec')} · "
                     f"ND {fo.get('nd')} · UGR {fo.get('ugr')} · PI {fo.get('pi')}  (NC {fo.get('nc')})")
        L.append("FLUXO 5 - Subelemento e Quantidade/Valor Total por item (valor ≠ qtde × unit gera ER0462: o sistema sugere ajuste e a diferença sai por anulação/reforço irrisório):")
        for f in forns:
            for it in f.get("itens") or []:
                if (it.get("ja_empenhada") or 0) > 0 and (it.get("qtde") or 0) <= it["ja_empenhada"]:
                    continue
                L.append(f"   item {it.get('item')} · subelemento {it.get('si')}")
    te = (n.get("tipo_empenho") or {})
    L.append("FLUXO 6 - Dados do empenho:")
    data_br = cab["data"].strftime("%d/%m/%Y") if cab.get("data") else None
    L.append(f"   Data Emissão = {data_br} (data da requisição; a NE sai com a data de emissão real) · "
             f"Tipo = {te.get('nome') or te.get('id')} · Nº Processo = {cab.get('nup')}")
    L.append("   Amparo Legal = Lei 14.133/2021 (escolher na lista a opção que cite a 14.133; conferir o texto exato na tela) · "
             f"Local de Entrega = {LOCAL_ENTREGA} · "
             "Descrição = objeto do DIEx · Nº Empenho = só se a UG controla a numeração")
    L.append("FLUXO 7 - Passivo Anterior: só se for empenho de passivo anterior (não é o caso de requisição comum).")
    L.append("FLUXO 8 - Finalizar: conferir o resumo. 'Emitir Empenho SIAFI' é ato irreversível: só com aprovação expressa do usuário.")
    return L


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("json", help="JSON da requisição transcrita da foto")
    ap.add_argument("--tipo", default="requisicao", choices=sorted(regras.AVALIADORES))
    ap.add_argument("--gerar", action="store_true", help="regenera o PDF (grava em saida/ e no histórico)")
    ap.add_argument("--plano", metavar="ARQ.json",
                    help="grava o plano de emissão (minutas, NEs, crédito, descrições) para a skill /emitir-ne; só sem erro")
    ap.add_argument("--ciente", action="store_true",
                    help="registra ciência dos alertas atuais (só após o usuário revisá-los)")
    a = ap.parse_args(argv)

    dados = json.loads(Path(a.json).read_text(encoding="utf-8"))
    print("== Bases ==")
    for ln in _defasagem():
        print("  " + ln)

    av = regras.AVALIADORES[a.tipo](dados)
    if a.ciente:
        dados["alertas_ciente"] = sorted({x.chave for x in av.alertas} | set(dados.get("alertas_ciente") or []))
        av = regras.AVALIADORES[a.tipo](dados)

    print(f"\n== Conferência ({a.tipo}) ==")
    for nivel in ("ERRO", "ALERTA", "INFO"):
        for x in (y for y in av.achados if y.nivel == nivel):
            ciente = " (ciente)" if x.nivel == "ALERTA" and x.chave in av.ciente else ""
            print(f"{SELO[nivel]} {x.codigo} · {x.campo}{ciente}\n           {x.mensagem}"
                  + (f"\n           base: {x.base_legal}" if x.base_legal else ""))
    comp = tabela_foto_x_correto(av, dados)
    if comp:
        print("\n== Foto × correto (o que muda na requisição corrigida) ==")
        print("\n".join(comp))
    r = av.to_dict()
    tot = av.norm.get("resumo", {}).get("total_fmt")
    print(f"\nErros {r['n_erros']} · Alertas {r['n_alertas']} ({r['n_alertas_pendentes']} sem ciência) · "
          f"Total {tot or '-'} · pode gerar PDF: {'SIM' if r['pode_gerar'] else 'NÃO'}")

    if a.tipo == "requisicao" and not av.erros:
        print("\n== Roteiro Compras.gov.br Contratos (manual v1.45.0, págs. 113-120) ==")
        print("\n".join(roteiro_comprasgov(av)))

    if a.plano:
        if av.erros:
            print("\nPlano não gravado: a requisição tem erro (corrija e reconfira).")
        else:
            plano = plano_emissao.montar_plano(av)
            Path(a.plano).write_text(json.dumps(plano, ensure_ascii=False, indent=2), encoding="utf-8")
            n_ne = sum(len(m["empenhos"]) for m in plano["minutas"])
            print(f"\nPlano de emissão gravado em {a.plano}: {len(plano['minutas'])} minuta(s), {n_ne} NE/reforço(s)"
                  + (f"; {len(plano['alertas_sem_ciencia'])} alerta(s) sem ciência bloqueiam a emissão" if plano["alertas_sem_ciencia"] else ""))

    if a.gerar:
        if not av.pode_gerar:
            print("\nNão gerado: há erro ou alerta sem ciência.")
            return 1 if av.erros else 2
        from fastapi.testclient import TestClient
        from app import main as app_main
        cli = TestClient(app_main.app, base_url="http://127.0.0.1:8765", headers={"X-Reqemp-Token": app_main.TOKEN})
        resp = cli.post(f"/api/gerar/{a.tipo}", json=dados)
        print(f"\nGerar PDF: HTTP {resp.status_code}")
        print(json.dumps({k: v for k, v in resp.json().items() if k in ("ok", "documento", "completo", "anexos", "erro")},
                         ensure_ascii=False))
        if resp.status_code != 200:
            return 1
    return 1 if av.erros else (2 if av.alertas_sem_ciencia else 0)


if __name__ == "__main__":
    sys.exit(main())
