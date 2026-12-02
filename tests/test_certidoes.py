# -*- coding: utf-8 -*-
"""Certidões em lote: interpretação das respostas (TCU e CNJ) e CLI com rede simulada (sem acesso à internet)."""

from __future__ import annotations

import base64
import json
from datetime import date

import certidoes_lote as cl
from app import certidoes as ct

CNPJ = "46.613.430/0001-80"
NEG_CNJ = ("Certidão Negativa Certifico que nesta data (01/12/2026 às 22:31) NÃO CONSTA no Cadastro Nacional de Condenações "
           "Cíveis por Ato de Improbidade Administrativa e Inelegibilidade registros ... quanto ao CNPJ nº 46.613.430/0001-80. "
           "Sua autenticidade pode ser por meio do número de controle WO6C.4ATQ.VJ0T.02SO no seguinte endereço")


def _tcu(ceis="NADA_CONSTA", cnia="SISTEMA_INDISPONIVEL", cnpj=CNPJ, pdf=None):
    c = lambda t, s: {"tipo": t, "situacao": s, "emissor": "x", "linkConsultaManual": "u"}  # noqa: E731
    return {"cnpj": cnpj, "razaoSocial": "DM LICITA", "certidaoPDF": pdf,
            "certidoes": [c("Inidôneos", "NADA_CONSTA"), c("CNIA", cnia), c("CEIS", ceis), c("CNEP", "NADA_CONSTA")]}


# ------------------------------------------------------------------ TCU
def test_tcu_tudo_nada_consta_e_cnia_fora_nao_decide():
    r = ct.interpretar_tcu(_tcu(), CNPJ)
    assert r["status"] == ct.REGULAR and r["cnia_indisponivel"]


def test_tcu_constam_registros_e_irregular():
    # situação real devolvida pela API em 01/12/2026 para um CNPJ com impedimento municipal no CEIS
    assert ct.interpretar_tcu(_tcu(ceis="CONSTAM_REGISTROS"), CNPJ)["status"] == ct.IRREGULAR


def test_tcu_situacao_desconhecida_e_verificar():
    assert ct.interpretar_tcu(_tcu(ceis="ERRO_CONSULTA"), CNPJ)["status"] == ct.VERIFICAR


def test_tcu_outro_cnpj_na_resposta_nao_vale():
    assert ct.interpretar_tcu(_tcu(cnpj="11.111.111/0001-11"), CNPJ)["status"] == ct.VERIFICAR


def test_detalhe_do_registro_vem_do_pdf():
    txt = ("Cadastro: Cadastro Nacional de Empresas Inidôneas e Suspensas Resultado da consulta: Constam Registros "
           "Impedimento/proibição de contratar com prazo determinado (11/12/2026) - PREFEITURA DE UBIRATA - PR "
           "Para acessar a certidão original")
    assert ct.registros_no_pdf_tcu(txt) == ["Impedimento/proibição de contratar com prazo determinado (11/12/2026) - PREFEITURA DE UBIRATA - PR"]


# ------------------------------------------------------------------ CNJ
def test_cnj_negativa_com_cnpj_certo():
    r = ct.interpretar_cnj(NEG_CNJ, "46613430000180")
    assert r["status"] == ct.REGULAR and r["controle"] == "WO6C.4ATQ.VJ0T.02SO"


def test_cnj_sem_o_cnpj_pedido_nao_vale():
    assert ct.interpretar_cnj(NEG_CNJ, "18467445000141")["status"] == ct.VERIFICAR


def test_cnj_positiva():
    t = "Certidão Positiva Certifico que CONSTAM registros quanto ao CNPJ nº 46.613.430/0001-80."
    assert ct.interpretar_cnj(t, CNPJ)["status"] == ct.IRREGULAR


def test_cnj_texto_estranho_e_verificar():
    assert ct.interpretar_cnj("Página em manutenção CNPJ 46.613.430/0001-80", CNPJ)["status"] == ct.VERIFICAR


def test_consolidar():
    assert ct.consolidar({"tcu": {"status": ct.REGULAR}, "cnj": {"status": ct.REGULAR}}) == "REGULAR_SEM_SICAF"
    assert ct.consolidar({"tcu": {"status": ct.IRREGULAR}, "cnj": {"status": ct.REGULAR}}) == ct.IRREGULAR
    assert ct.consolidar({"tcu": {"status": ct.REGULAR}, "cnj": {"status": ct.VERIFICAR}}) == ct.VERIFICAR


# ------------------------------------------------------------------ fluxo com rede simulada
class _Resp:
    def __init__(self, conteudo=b"", js=None):
        self.content, self._js = conteudo, js

    def raise_for_status(self):
        pass

    def json(self):
        return self._js


class _Sessao:
    def __init__(self, tcu_js, cnj_pdf=b"%PDF-1.4 fake", falha_cnj=False):
        self.tcu_js, self.cnj_pdf, self.falha_cnj = tcu_js, cnj_pdf, falha_cnj

    def get(self, url, timeout=None):
        if "tcu.gov.br" in url:
            return _Resp(js=self.tcu_js)
        if self.falha_cnj:
            raise ConnectionError("reset")
        return _Resp(conteudo=self.cnj_pdf)


def test_consultar_grava_pdfs_e_le_cnj(tmp_path, monkeypatch):
    monkeypatch.setattr(ct, "texto_pdf", lambda b: NEG_CNJ)
    pdf_tcu = base64.b64encode(b"%PDF-1.6 tcu").decode()
    r = ct.consultar_cnpj(CNPJ, tmp_path, hoje=date(2026, 12, 1), sessao=_Sessao(_tcu(pdf=pdf_tcu)))
    assert r["status"] == "REGULAR_SEM_SICAF"
    nomes = sorted(p.name for p in tmp_path.iterdir())
    assert nomes == ["CertidaoCNJ_46613430000180_2026-12-01.pdf", "ConsultaConsolidada_46613430000180_1-12-2026.pdf"]
    assert r["sicaf"]["status"] == ct.MANUAL


def test_cnj_fora_do_ar_vira_verificar(tmp_path, monkeypatch):
    r = ct.consultar_cnpj(CNPJ, tmp_path, sessao=_Sessao(_tcu(), falha_cnj=True))
    assert r["cnj"]["status"] == ct.VERIFICAR and r["status"] == ct.VERIFICAR


def test_cli_atualiza_plano_e_sai_1_com_registro(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ct, "texto_pdf", lambda b: NEG_CNJ if b.startswith(b"%PDF-1.4") else
                        "Constam Registros Impedimento (11/12/2026) - PREFEITURA X - PR Para acessar")
    pdf_tcu = base64.b64encode(b"%PDF-1.6 tcu").decode()
    plano = tmp_path / "plano.json"
    plano.write_text(json.dumps({"certidoes": {"fornecedores": [{"cnpj": CNPJ, "nome": "DM", "status": "PENDENTE"}]}}), encoding="utf-8")
    cod = cl.main([str(plano), "--pasta", str(tmp_path / "pdf")], sessao=_Sessao(_tcu(ceis="CONSTAM_REGISTROS", pdf=pdf_tcu)))
    out = capsys.readouterr().out
    assert cod == 1 and "art. 156, § 4º" in out and "PREFEITURA X" in out
    f = json.loads(plano.read_text(encoding="utf-8"))["certidoes"]["fornecedores"][0]
    assert f["status"] == ct.IRREGULAR and f["registros"] == ["Impedimento (11/12/2026) - PREFEITURA X - PR"]
