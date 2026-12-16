# -*- coding: utf-8 -*-
"""Requisição com mais de um pregão (blocos pregão → empresas → pregão → empresas)."""

from __future__ import annotations

import io
import json

import conferir_requisicao as cr
from app import regras, textos, pdf_docs
from conftest import payload_requisicao, codigos

BLOCO_EXTRA = {
    "licitacao": {"pregao_id": "160298:90004/2026:PARTICIPANTE"},
    "fornecedores": [{"cnpj": "29.381.249/0001-76", "nome": "AM21 AUTO PECAS E MOTORES LTDA", "itens": [
        {"item": 1, "si": "39", "descricao": "OUTRO ITEM TESTE", "und": "Und", "qtde": "5", "valor_unit": "100,00"}]}],
}


def _caso(extra=None, **kw):
    return payload_requisicao(licitacoes_extras=[extra or BLOCO_EXTRA], **kw)


def test_total_e_blocos_somam_todos_os_pregoes(repo):
    av = regras.avaliar_requisicao(_caso())
    assert not av.erros, [a.to_dict() for a in av.erros]
    assert av.norm["total"] == regras.Decimal("1500.00")            # 10 × 100 + 5 × 100
    assert [b["licitacao"]["numero"] for b in av.norm["licitacoes"]] == ["90001/2026", "90004/2026"]


def test_texto_e_tabelas_seguem_a_ordem_pregao_empresas(repo):
    av = regras.avaliar_requisicao(_caso())
    doc = textos.montar_requisicao(av.norm)
    assert "90001/2026" in doc["paragrafos"][0] and "90004/2026" in doc["paragrafos"][0]
    assert [t.get("pregao", "")[:15] for t in doc["tabelas"]] == ["PREGÃO Nº 90001", "PREGÃO Nº 90004"]
    assert doc["total_geral"] == "R$ 1.500,00"
    pdf = pdf_docs.gerar_pdf_documento(doc, io.BytesIO())
    assert pdf.getvalue().startswith(b"%PDF")


def test_erro_do_bloco_extra_aponta_o_pregao(repo):
    extra = json.loads(json.dumps(BLOCO_EXTRA))
    extra["fornecedores"][0]["itens"][0]["qtde"] = "5000"
    av = regras.avaliar_requisicao(_caso(extra))
    ach = [a for a in av.erros if a.codigo == "QTDE_ACIMA_SALDO"]
    assert ach and ach[0].campo.startswith("licitacoes_extras[0].fornecedores") and "90004/2026" in ach[0].mensagem


def test_saldo_da_nc_confere_contra_o_total_de_todos_os_pregoes(repo):
    extra = json.loads(json.dumps(BLOCO_EXTRA))
    extra["fornecedores"][0]["itens"][0]["qtde"] = "400"            # 40.000 + 1.000 > 30.000 de crédito
    av = regras.avaliar_requisicao(_caso(extra))
    assert "SALDO_NC_INSUFICIENTE" in codigos(av, "ALERTA")


def test_pregao_adicional_de_adesao_e_recusado(repo):
    extra = {"licitacao": {"pregao_id": "160450:90008/2025:NAO_PARTICIPANTE"}, "fornecedores": BLOCO_EXTRA["fornecedores"]}
    av = regras.avaliar_requisicao(_caso(extra))
    assert "PREGAO_ADICIONAL_NAO_SUPORTADO" in codigos(av, "ERRO")


def _disp(numero, valor):
    return {"modalidade": "DISPENSA", "licitacao": {"numero": numero, "fundamento_dispensa": "ART75_II"},
            "fornecedores": [{"cnpj": "29.381.249/0001-76", "nome": "AM21 AUTO PECAS E MOTORES LTDA", "itens": [
                {"item": 1, "si": "39", "descricao": "ITEM DE DISPENSA TESTE", "und": "Und", "qtde": "1", "valor_unit": valor}]}]}


def _caso_dispensas():
    d1 = _disp("25/2026", "1000,00")
    return payload_requisicao(modalidade="DISPENSA", licitacao=d1["licitacao"], fornecedores=d1["fornecedores"],
                              contrato={"possui": False, "hipotese": "ART95_I"},
                              licitacoes_extras=[_disp("26/2026", "500,00"), _disp("33/2026", "250,00")])


def test_varias_dispensas_da_ug_no_mesmo_diex(repo):
    av = regras.avaliar_requisicao(_caso_dispensas())
    assert "PREGAO_ADICIONAL_NAO_SUPORTADO" not in codigos(av, "ERRO")
    assert [b["licitacao"]["numero"] for b in av.norm["licitacoes"]] == ["25/2026", "26/2026", "33/2026"]
    assert av.norm["total"] == regras.parse_decimal("1750,00")
    doc = textos.montar_requisicao(av.norm)
    assert "por meio das dispensas de licitação" in doc["paragrafos"][0]
    assert [t.get("pregao", "")[:16] for t in doc["tabelas"]] == ["DISPENSA Nº 25/2", "DISPENSA Nº 26/2", "DISPENSA Nº 33/2"]


def test_dispensa_como_bloco_de_requisicao_de_pregao_e_recusada(repo):
    av = regras.avaliar_requisicao(_caso(_disp("26/2026", "500,00")))
    assert "PREGAO_ADICIONAL_NAO_SUPORTADO" in codigos(av, "ERRO")


def test_roteiro_traz_uma_minuta_por_pregao(repo, tmp_path, capsys):
    arq = tmp_path / "caso.json"
    arq.write_text(json.dumps(_caso(), ensure_ascii=False), encoding="utf-8")
    cr.main([str(arq)])
    saida = capsys.readouterr().out
    assert "MINUTA 1 de 2" in saida and "MINUTA 2 de 2" in saida and "160298" in saida


def test_sem_extras_nada_muda(repo):
    av = regras.avaliar_requisicao(payload_requisicao())
    assert "licitacoes" not in av.norm
    assert "pregao" not in textos.montar_requisicao(av.norm)["tabelas"][0]


def test_item_ja_empenhado_confere_saldo_so_do_restante(repo):
    """NE inicial já emitida: 10 un. no documento, 6 já empenhadas e saldo da ata 3 → só 4 un. restam e excedem o saldo."""
    from app import base
    reg = base.pregao("160329:90001/2026:GERENCIADORA")
    reg["itens"][0]["qtd_saldo"] = "4"
    base._carregar  # noqa: B018 - o registro já vem do cache em memória
    p = payload_requisicao()
    it = p["fornecedores"][0]["itens"][0]
    it["ja_empenhada"] = "6"
    p["fornecedores"][0]["ne_inicial"] = "2026NE000100"
    av = regras.avaliar_requisicao(p)
    assert "QTDE_ACIMA_SALDO" not in codigos(av, "ERRO")             # 10 − 6 = 4 ≤ saldo 4
    assert "ITEM_JA_EMPENHADO" in codigos(av, "INFO")
    assert av.norm["total"] == regras.Decimal("1000.00")             # o documento mostra o valor integral
    it["ja_empenhada"] = "11"
    assert "JA_EMPENHADA_INVALIDA" in codigos(regras.avaliar_requisicao(p), "ERRO")
