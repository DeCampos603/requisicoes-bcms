# -*- coding: utf-8 -*-
"""Certidões em lote para os fornecedores do plano de emissão (ou CNPJs avulsos).

Uso:
  py -3 -X utf8 certidoes_lote.py plano.json [--pasta DIR]       # atualiza plano.certidoes.fornecedores[].status
  py -3 -X utf8 certidoes_lote.py --cnpj 18.467.445/0001-41 [--cnpj ...] [--pasta DIR]

TCU consolidada (com CEIS, CNEP, CNIA) e CNJ improbidade saem por rede, com PDF salvo em DIR (padrão: Downloads).
SICAF exige login: fica MANUAL e o script diz o nome de arquivo esperado.
Saída: 0 = TCU e CNJ regulares para todos (falta só o SICAF); 1 = alguma certidão IRREGULAR; 2 = algo a VERIFICAR.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PROJETO = Path(__file__).resolve().parent
if str(PROJETO) not in sys.path:
    sys.path.insert(0, str(PROJETO))

from app import certidoes as ct  # noqa: E402


def _linha(r: dict) -> str:
    tcu, cnj = r["tcu"], r["cnj"]
    det = [f"{i['tipo']}={i['situacao']}" for i in tcu.get("itens") or []]
    extra = "; ".join(x for x in (tcu.get("motivo"), cnj.get("motivo"), *(tcu.get("registros") or [])) if x)
    return (f"| {r['cnpj']} | {tcu['status']} ({', '.join(det) or '-'}) | {cnj['status']}"
            f"{' ctrl ' + cnj['controle'] if cnj.get('controle') else ''} | MANUAL | {r['status']} |"
            + (f" {extra}" if extra else ""))


def main(argv: list[str] | None = None, sessao=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("plano", nargs="?", help="plano_emissao.json gerado por conferir_requisicao.py --plano")
    ap.add_argument("--cnpj", action="append", default=[], help="CNPJ avulso (repetível)")
    ap.add_argument("--pasta", default=str(Path.home() / "Downloads"), help="onde salvar os PDFs (padrão: Downloads)")
    a = ap.parse_args(argv)

    plano = json.loads(Path(a.plano).read_text(encoding="utf-8")) if a.plano else None
    forns = (plano or {}).get("certidoes", {}).get("fornecedores") or [{"cnpj": c, "nome": None} for c in a.cnpj]
    if not forns:
        ap.error("informe o plano.json ou ao menos um --cnpj")

    pasta = Path(a.pasta)
    print("| CNPJ | TCU consolidada | CNJ improbidade | SICAF | Situação |\n|---|---|---|---|---|")
    resultados = []
    for f in forns:
        r = ct.consultar_cnpj(f["cnpj"], pasta, sessao=sessao)
        resultados.append(r)
        f.update({"status": r["status"], "tcu": r["tcu"]["status"], "cnj": r["cnj"]["status"], "sicaf": ct.MANUAL,
                  "registros": r["tcu"].get("registros") or [], "arquivos": r["arquivos"]})
        print(_linha(r))

    if any(r["tcu"].get("aviso") for r in resultados):
        print("\nATENÇÃO — consta registro: " + ct.AVISO_ALCANCE)
    print(f"\nPDFs em {pasta}. SICAF: consultar no navegador ({ct.URL_SICAF}) e salvar como "
          + ", ".join(r["sicaf"]["arquivo_esperado"] for r in resultados) + ".")
    if plano is not None:
        Path(a.plano).write_text(json.dumps(plano, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Status gravado em {a.plano}.")
    sts = {r["status"] for r in resultados}
    return 1 if ct.IRREGULAR in sts else (2 if ct.VERIFICAR in sts else 0)


if __name__ == "__main__":
    sys.exit(main())
