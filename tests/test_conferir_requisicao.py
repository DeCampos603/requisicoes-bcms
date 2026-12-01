# -*- coding: utf-8 -*-
"""Conferidor de linha de comando (conferir_requisicao.py): saída, código de saída e roteiro do Compras.gov.br."""

from __future__ import annotations

import json

import conferir_requisicao as cr
from conftest import payload_requisicao


def _caso(tmp_path, **kw):
    arq = tmp_path / "caso.json"
    arq.write_text(json.dumps(payload_requisicao(**kw), ensure_ascii=False), encoding="utf-8")
    return str(arq)


def test_roteiro_traz_os_8_fluxos_com_valores_da_base(repo, tmp_path, capsys):
    cod = cr.main([_caso(tmp_path)])
    saida = capsys.readouterr().out
    assert cod in (0, 2), saida  # sem erro (2 = só alerta sem ciência)
    for n in range(1, 9):
        assert f"FLUXO {n}" in saida
    assert "160329" in saida and "90001/2026" in saida          # Unidade Compra e Número/Ano
    assert "2026NC000100" in saida                              # NC no Fluxo 4
    assert "R$ 1.000,00" in saida                               # 10 × R$ 100,00
    assert "Emitir Empenho SIAFI" in saida


def test_erro_bloqueia_e_nao_imprime_roteiro(repo, tmp_path, capsys):
    cod = cr.main([_caso(tmp_path, fornecedores=[{"cnpj": "29.381.249/0001-76", "nome": "AM21 AUTO PECAS E MOTORES LTDA", "itens": [
        {"item": 1, "si": "39", "descricao": "PECA MECANICA ELETRICA VEICULO AUTOMOTIVO TESTE", "und": "Und", "qtde": "10", "valor_unit": "999,00"}]}])])
    saida = capsys.readouterr().out
    assert cod == 1
    assert "[ERRO]" in saida and "FLUXO 1" not in saida


def test_gerar_recusa_com_pendencia(repo, tmp_path, capsys):
    cod = cr.main([_caso(tmp_path, nup="invalido", cabecalho={"diex": "x"}), "--gerar"])
    assert cod == 1
    assert "Não gerado" in capsys.readouterr().out
