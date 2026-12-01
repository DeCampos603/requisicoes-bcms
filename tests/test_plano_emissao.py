# -*- coding: utf-8 -*-
"""Plano de emissão (minutas/NEs/crédito/descrição) e catálogo de erros da emissão."""

from __future__ import annotations

import json

import pytest

import conferir_requisicao as cr
from app import plano_emissao as pe, regras
from conftest import payload_requisicao

EXTRA = {"licitacao": {"pregao_id": "160298:90004/2026:PARTICIPANTE"},
         "fornecedores": [{"cnpj": "29.381.249/0001-76", "nome": "AM21 AUTO PECAS E MOTORES LTDA", "itens": [
             {"item": 1, "si": "39", "descricao": "OUTRO ITEM TESTE", "und": "Und", "qtde": "5", "valor_unit": "100,00"}]}]}


def _plano(**kw):
    av = regras.avaliar_requisicao(payload_requisicao(**kw))
    assert not av.erros, [a.to_dict() for a in av.erros]
    return pe.montar_plano(av)


# ------------------------------------------------------------------ plano
def test_plano_basico_compra_por_pregao(repo):
    p = _plano()
    assert p["versao"] == 1 and p["requisicao"]["nup"] == "64619.004672/2026-56"
    [m] = p["minutas"]
    assert (m["tipo_minuta"], m["modalidade_opcao"], m["unidade_compra"], m["numero_ano"]) == ("COMPRA", "Pregão", "160329", "90001/2026")
    [e] = m["empenhos"]
    assert e["operacao"] == "NOVA_NE" and e["total"] == "1000.00"
    assert e["itens"] == [{"item": 1, "si": "39", "qtde": "10", "valor_unit": "100.00", "total": "1000.00", "ja_empenhada": None}]
    assert p["credito"][0]["nc"] == "2026NC000100" and p["credito"][0]["ug_emitente"] == "160329"
    assert p["certidoes"]["exigidas"] == ["SICAF", "TCU_CONSOLIDADA", "CNJ_IMPROBIDADE"]
    assert p["certidoes"]["fornecedores"][0]["status"] == "PENDENTE"
    assert p["dados_empenho"]["tipo"] == "Ordinário" and p["dados_empenho"]["processo"] == "64619.004672/2026-56"


def test_descricao_segue_padrao_nd_subitem_diex_compra_nc(repo):
    e = _plano()["minutas"][0]["empenhos"][0]
    assert e["descricao"].startswith("339030 39 AQS DE ")
    assert e["descricao"].endswith("CONFORME DIEX REQUISITORIO 27 COSM PREGAO UGP 90001/2026 160329 2026NC000100")


def test_um_bloco_por_pregao(repo):
    p = _plano(licitacoes_extras=[EXTRA])
    assert [m["numero_ano"] for m in p["minutas"]] == ["90001/2026", "90004/2026"]
    assert [m["k"] for m in p["minutas"]] == [1, 2]
    assert len(p["certidoes"]["fornecedores"]) == 1  # mesmo CNPJ nos dois pregões: uma certidão


def test_item_ja_empenhado_vira_reforco_so_do_que_falta(repo):
    forn = [{"cnpj": "29.381.249/0001-76", "nome": "AM21 AUTO PECAS E MOTORES LTDA", "ne_inicial": "2026NE000120", "itens": [
        {"item": 1, "si": "39", "descricao": "PECA MECANICA ELETRICA VEICULO AUTOMOTIVO TESTE", "und": "Und",
         "qtde": "10", "valor_unit": "100,00", "ja_empenhada": "4"}]}]
    m = _plano(fornecedores=forn)["minutas"][0]
    [e] = m["empenhos"]
    assert e["operacao"] == "REFORCO" and e["ne_inicial"] == "2026NE000120"
    assert e["itens"][0]["qtde"] == "6" and e["total"] == "600.00" and e["itens"][0]["ja_empenhada"] == "4"
    assert any("Alterar Empenho" in x for x in m["precondicoes"])


def test_fornecedor_todo_empenhado_sai_do_plano(repo):
    forn = [{"cnpj": "29.381.249/0001-76", "nome": "AM21 AUTO PECAS E MOTORES LTDA", "itens": [
        {"item": 1, "si": "39", "descricao": "PECA MECANICA ELETRICA VEICULO AUTOMOTIVO TESTE", "und": "Und",
         "qtde": "10", "valor_unit": "100,00", "ja_empenhada": "10"}]}]
    p = _plano(fornecedores=forn, licitacoes_extras=[EXTRA])
    assert [m["numero_ano"] for m in p["minutas"]] == ["90004/2026"]


def test_plano_recusa_requisicao_com_erro(repo):
    av = regras.avaliar_requisicao(payload_requisicao(tipo_empenho=None))
    with pytest.raises(ValueError):
        pe.montar_plano(av)


def test_alerta_sem_ciencia_vai_para_o_plano(repo):
    p = _plano(tipo_empenho="GLOBAL")
    assert "TIPO_EMPENHO_GLOBAL_SEM_CONTRATO" in [a["codigo"] for a in p["alertas_sem_ciencia"]]


def test_minuta_de_contrato_e_dispensa():
    n = {"objeto": "SERVICO", "cabecalho": {"diex": "12-S4/BCMS"}, "contrato": {"possui": True, "numero": "00012/2026"}}
    forn = [{"cnpj": "1", "nome": "X", "itens": [{"item": 1, "si": "17", "qtde": regras.Decimal("1"), "valor_unit": regras.Decimal("50"),
                                                   "ja_empenhada": regras.ZERO}]}]
    fonte = {"nd": "339039", "nc": "2026NC000001"}
    m = pe._minuta(1, {"modalidade": "CONTRATO", "ugg": "160329", "numero": "00012/2026"}, forn, n, fonte)
    assert m["tipo_minuta"] == "CONTRATO" and m["contrato_numero"] == "00012/2026"
    assert "CONTRATACAO DE" in m["empenhos"][0]["descricao"] and "CONTRATO 00012/2026" in m["empenhos"][0]["descricao"]
    m2 = pe._minuta(1, {"modalidade": "DISPENSA", "ugg": "160329", "numero": "90100/2026"}, forn, {**n, "contrato": {"possui": False}}, fonte)
    assert m2["tipo_minuta"] == "COMPRA" and m2["modalidade_opcao"] == "Dispensa"
    assert "DISPENSA UGP 90100/2026 160329" in m2["empenhos"][0]["descricao"]


def test_adesao_tem_precondicao():
    forn = [{"cnpj": "1", "nome": "X", "itens": [{"item": 1, "si": "17", "qtde": regras.Decimal("1"), "valor_unit": regras.Decimal("50"),
                                                   "ja_empenhada": regras.ZERO}]}]
    m = pe._minuta(1, {"modalidade": "PREGAO", "ugg": "158000", "numero": "90001/2026", "tipo_unidade": "NAO_PARTICIPANTE"},
                   forn, {"cabecalho": {}, "contrato": {}}, {"nd": "339030", "nc": "N"})
    assert m["adesao"] and any("Adesão" in x for x in m["precondicoes"])


def test_diex_curto():
    assert pe._diex_curto("88-ALMOX/Cmdo/BCMS") == "88 ALMOX"
    assert pe._diex_curto("27 – Seç Mnt/BCMS") == "27 SEC MNT"


# ------------------------------------------------------------------ catálogo
@pytest.mark.parametrize("texto, codigo", [
    ("Mensagem SIAFI 2026NE000126 Situação EMPENHO EMITIDO", "EMPENHO_EMITIDO"),
    ("Mensagem SIAFI   Situação EM PROCESSAMENTO", "EM_PROCESSAMENTO"),
    ("Compra não encontrada.", "COMPRA_NAO_ENCONTRADA"),
    ("ER0462 - valor total diverge", "ER0462"),
    ("Nenhum registro encontrado", "CREDITO_NAO_ENCONTRADO"),
    ("Situação: AGUARDANDO ANULAÇÃO", "MINUTA_AGUARDANDO_ANULACAO"),
    ("Sua sessão expirou", "SESSAO_EXPIRADA"),
    ("ER1234 falha qualquer", "ERRO_CODIGO_SISTEMA"),
])
def test_diagnosticar(texto, codigo):
    assert codigo in [c["codigo"] for c in pe.diagnosticar(texto)]


def test_ne_emitida_encerra_e_rotulo_mensagem_siafi_nao_e_erro():
    assert [c["codigo"] for c in pe.diagnosticar("Mensagem SIAFI 2026NE000126 EMPENHO EMITIDO ER1234")] == ["EMPENHO_EMITIDO"]
    assert [c["codigo"] for c in pe.diagnosticar("Mensagem SIAFI  EM PROCESSAMENTO")] == ["EM_PROCESSAMENTO"]


def test_er0462_nao_cai_no_generico():
    assert [c["codigo"] for c in pe.diagnosticar("ER0462")] == ["ER0462"]


def test_acoes_seguras():
    acao = {c["codigo"]: c["acao"] for c in pe.CATALOGO_ERROS}
    assert acao["EM_PROCESSAMENTO"] == acao["ERRO_SIAFI"] == "NUNCA_REPETIR"
    assert acao["CREDITO_NAO_ENCONTRADO"] == "AUTO_UMA_VEZ"
    assert acao["SALDO_ITEM_MENOR"] == acao["ER0462"] == "PERGUNTAR"
    assert all(c["origem"] for c in pe.CATALOGO_ERROS)
    assert pe.erro_por_codigo("ITEM_AUSENTE")["fluxo"] == 3 and pe.erro_por_codigo("X") is None


# ------------------------------------------------------------------ CLI
def test_cli_grava_plano(repo, tmp_path, capsys):
    caso, plano = tmp_path / "caso.json", tmp_path / "plano.json"
    caso.write_text(json.dumps(payload_requisicao(), ensure_ascii=False), encoding="utf-8")
    cr.main([str(caso), "--plano", str(plano)])
    assert "Plano de emissão gravado" in capsys.readouterr().out
    assert json.loads(plano.read_text(encoding="utf-8"))["minutas"][0]["empenhos"][0]["total"] == "1000.00"


def test_cli_nao_grava_plano_com_erro(repo, tmp_path, capsys):
    caso, plano = tmp_path / "caso.json", tmp_path / "plano.json"
    caso.write_text(json.dumps(payload_requisicao(tipo_empenho=None), ensure_ascii=False), encoding="utf-8")
    assert cr.main([str(caso), "--plano", str(plano)]) == 1
    assert "Plano não gravado" in capsys.readouterr().out and not plano.exists()
