# -*- coding: utf-8 -*-
"""Erros típicos da requisição em papel: tipo de empenho incoerente, total escrito errado, quantidade fracionada,
e a tabela "foto × correto" do conferidor."""

from __future__ import annotations

import json

import conferir_requisicao as cr
from app import regras
from conftest import payload_requisicao, codigos


def _forn(**item):
    it = {"item": 1, "si": "39", "descricao": "PECA MECANICA ELETRICA VEICULO AUTOMOTIVO TESTE", "und": "Und",
          "qtde": "10", "valor_unit": "100,00"}
    it.update(item)
    return [{"cnpj": "29.381.249/0001-76", "nome": "AM21 AUTO PECAS E MOTORES LTDA", "itens": [it]}]


def _achado(av, codigo):
    return next(a for a in av.achados if a.codigo == codigo)


# ------------------------------------------------------------------ tipo de empenho
def test_global_sem_contrato_alerta_e_sugere_ordinario(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="GLOBAL"))
    a = _achado(av, "TIPO_EMPENHO_GLOBAL_SEM_CONTRATO")
    assert a.nivel == "ALERTA" and a.de == "Global" and a.para.startswith("Ordinário")
    assert "2.2 Execução Financeira" in a.base_legal and "p. 22" in a.base_legal


def test_ordinario_em_compra_por_ata_nao_alerta(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO"))
    assert not {c for c in codigos(av) if c.startswith("TIPO_EMPENHO")}


def test_estimativo_em_material_de_valor_certo_alerta(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ESTIMATIVO"))
    assert "TIPO_EMPENHO_ESTIMATIVO_VALOR_CERTO" in codigos(av, "ALERTA")


def test_estimativo_de_combustivel_nao_alerta(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ESTIMATIVO", fornecedores=_forn(si="01")))
    assert "TIPO_EMPENHO_ESTIMATIVO_VALOR_CERTO" not in codigos(av)


# ------------------------------------------------------------------ totais escritos na foto
def test_total_do_item_escrito_errado_e_erro_com_de_para(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", fornecedores=_forn(total_informado="1.100,00")))
    a = _achado(av, "ITEM_TOTAL_INFORMADO_DIVERGE")
    assert a.nivel == "ERRO" and a.de == "R$ 1.100,00" and a.para == "R$ 1.000,00"


def test_total_certo_nao_acusa(repo):
    forn = _forn(total_informado="1.000,00")
    forn[0]["total_informado"] = "1000"
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", fornecedores=forn, total_informado="R$ 1.000,00"))
    assert not {c for c in codigos(av) if "TOTAL_INFORMADO" in c}


def test_subtotal_e_total_geral_errados(repo):
    forn = _forn()
    forn[0]["total_informado"] = "900,00"
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", fornecedores=forn, total_informado="1.010,00"))
    assert {"FORNECEDOR_TOTAL_INFORMADO_DIVERGE", "TOTAL_INFORMADO_DIVERGE"} <= codigos(av, "ERRO")


def test_total_geral_soma_os_pregoes_adicionais(repo):
    extra = {"licitacao": {"pregao_id": "160298:90004/2026:PARTICIPANTE"},
             "fornecedores": [{"cnpj": "29.381.249/0001-76", "nome": "AM21 AUTO PECAS E MOTORES LTDA", "itens": [
                 {"item": 1, "si": "39", "descricao": "OUTRO ITEM TESTE", "und": "Und", "qtde": "5", "valor_unit": "100,00"}]}]}
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", licitacoes_extras=[extra], total_informado="1.500,00"))
    assert "TOTAL_INFORMADO_DIVERGE" not in codigos(av)


def test_total_ilegivel_vira_erro_de_formato(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", total_informado="mil reais"))
    assert any(a.codigo == "VALOR_INVALIDO" and a.campo == "total_informado" for a in av.erros)


# ------------------------------------------------------------------ quantidade
def test_quantidade_fracionada_em_unidade_inteira_alerta(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", fornecedores=_forn(qtde="2,5")))
    assert _achado(av, "QTDE_FRACIONADA").de == "2,5 Und"


def test_quantidade_fracionada_em_kg_nao_alerta(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", fornecedores=_forn(qtde="2,5", und="Kg")))
    assert "QTDE_FRACIONADA" not in codigos(av)


# ------------------------------------------------------------------ de/para nos achados de ata
def test_preco_diferente_da_ata_traz_valor_da_ata(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", fornecedores=_forn(valor_unit="99,00")))
    a = _achado(av, "VU_DIVERGE_ATA")
    assert a.de and a.para and a.de != a.para


def test_de_para_sobrevive_ao_bloco_adicional(repo):
    extra = {"licitacao": {"pregao_id": "160298:90004/2026:PARTICIPANTE"},
             "fornecedores": [{"cnpj": "29.381.249/0001-76", "nome": "AM21", "itens": [
                 {"item": 1, "si": "39", "descricao": "OUTRO ITEM TESTE", "und": "Und", "qtde": "5", "valor_unit": "100,00",
                  "total_informado": "600,00"}]}]}
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho="ORDINARIO", licitacoes_extras=[extra]))
    a = next(x for x in av.achados if x.codigo == "ITEM_TOTAL_INFORMADO_DIVERGE")
    assert a.campo.startswith("licitacoes_extras[0].") and a.de == "R$ 600,00" and a.para == "R$ 500,00"


# ------------------------------------------------------------------ conferidor: tabela foto × correto
def test_conferidor_imprime_tabela_foto_x_correto(repo, tmp_path, capsys):
    arq = tmp_path / "caso.json"
    arq.write_text(json.dumps(payload_requisicao(tipo_empenho="GLOBAL", fornecedores=_forn(total_informado="1.100,00")),
                              ensure_ascii=False), encoding="utf-8")
    cod = cr.main([str(arq)])
    saida = capsys.readouterr().out
    assert cod == 1
    assert "Foto × correto" in saida
    assert "| AM21 AUTO PECAS E MOTORES LT · item 1 · Total | R$ 1.100,00 | R$ 1.000,00 | ERRO | ITEM_TOTAL_INFORMADO_DIVERGE |" in saida
    assert "| Tipo de empenho | Global |" in saida
