# -*- coding: utf-8 -*-
"""Regressão da correção do classificador de ND (C1 a C4).

C1 elementos permitidos pelo fornecedor e por léxico; C2 stopwords de domínio
só em serviço; C3 regra por código de catálogo; C4 confiança com coerência.
Casos tirados do painel de capacidade de empenho de 07/12/2026.
"""

import pytest

from app.robo_nd import classificador_nd as clf

CNPJ = "43.324.338/0001-01 - 43.324.338 EMILLY LOURIANE VALHEIRO"
CPF = "123.456.789-09"

AR_LIMPEZA = "AR CONDICIONADO - MANUTENÇÃO DE SISTEMAS / LIMPEZA"
AR_INSTALACAO = "AR CONDICIONADO - INSTALAÇÃO/MONTAGEM/DESMONTAGEM/REMOÇÃO - (PAREDE / SISTEMAS)"
VEICULOS = "MANUTENÇÃO DE VEÍCULOS LEVES E PESADOS"
PREDIAL = "MANUTENÇÃO / REFORMA PREDIAL"

pytestmark = pytest.mark.skipif(not clf.ref.naturezas_ativas(), reason="referência de ND indisponível")


def _sub(s: dict) -> str:
    return s["Subitem_Sugerido"][:5]


# ----------------------------------------------------------------------------- documento do fornecedor
@pytest.mark.parametrize("valor, esperado", [
    (CNPJ, "PJ"),
    ("43324338000101", "PJ"),
    ("12.ABC.345/01DE-35", "PJ"),          # CNPJ alfanumérico
    (CPF, "PF"),
    ("12345678909", "PF"),
    ("***.456.789-**", "PF"),              # CPF mascarado
    ("123.456.789-09 - FULANO DE TAL", "PF"),
    ("", None),
    (None, None),
    ("FORNECEDOR SEM DOCUMENTO", None),
])
def test_tipo_fornecedor(valor, esperado):
    assert clf.tipo_fornecedor(valor) == esperado


# ----------------------------------------------------------------------------- T1–T4: regra por catálogo
@pytest.mark.parametrize("codigo, descricao, subitem", [
    ("2771", AR_LIMPEZA, "39.17"),         # T1
    ("2020", AR_INSTALACAO, "39.17"),      # T2
    ("3565", VEICULOS, "39.19"),           # T3
    ("1627", PREDIAL, "39.16"),            # T4
    ("03565", VEICULOS, "39.19"),          # zero à esquerda no código
])
def test_regra_catalogo_pendente_sai_media(codigo, descricao, subitem):
    s = clf.sugerir(descricao, "Serviço", fornecedor=CNPJ, codigo_catalogo=codigo)
    assert _sub(s) == subitem
    assert s["Confianca_ND"] == "Média (regra catálogo)"


def test_regra_catalogo_validada_sai_alta(tmp_path, monkeypatch):
    csv = tmp_path / "regras_catalogo.csv"
    csv.write_text("codigo;elemento;subitem;status;observacao\n2771;39;17;validado;teste\n", encoding="utf-8")
    monkeypatch.setattr(clf, "CSV_REGRAS_CATALOGO", str(csv))
    clf._regras_catalogo.cache_clear()
    try:
        s = clf.sugerir(AR_LIMPEZA, "Serviço", fornecedor=CNPJ, codigo_catalogo="2771")
        assert _sub(s) == "39.17" and s["Confianca_ND"] == "Alta (regra catálogo)"
    finally:
        clf._regras_catalogo.cache_clear()


def test_regra_catalogo_com_pf_vira_elemento_36_do_mesmo_assunto():
    s = clf.sugerir(VEICULOS, "Serviço", fornecedor=CPF, codigo_catalogo="3565")
    assert _sub(s) == "36.20"


def test_codigo_sem_regra_cai_na_similaridade():
    s = clf.sugerir(VEICULOS, "Serviço", fornecedor=CNPJ, codigo_catalogo="999999")
    assert "catálogo" not in s["Confianca_ND"] and _sub(s).startswith("39.")


# ----------------------------------------------------------------------------- T5–T9: elementos permitidos
def test_t2_instalacao_de_ar_nunca_vai_para_tic():
    s = clf.sugerir(AR_INSTALACAO, "Serviço", fornecedor=CNPJ)
    assert not _sub(s).startswith("40.")


def test_t5_cpf_so_vai_para_36():
    assert _sub(clf.sugerir(AR_LIMPEZA, "Serviço", fornecedor=CPF)).startswith("36.")


def test_t6_sem_fornecedor_36_sai_baixa():
    s = clf.sugerir(AR_LIMPEZA, "Serviço")
    assert _sub(s)[:2] in {"36", "39"}
    if _sub(s).startswith("36."):
        assert s["Confianca_ND"] == "Baixa"


def test_t7_licenca_de_software_vai_para_40():
    assert _sub(clf.sugerir("Licença de software antivírus, 12 meses", "Serviço", fornecedor=CNPJ)).startswith("40.")


def test_t8_posto_de_vigilancia_vai_para_37():
    s = clf.sugerir("Posto de vigilância armada 12x36, dedicação exclusiva", "Serviço", fornecedor=CNPJ)
    assert _sub(s).startswith("37.")


@pytest.mark.parametrize("descricao", [AR_LIMPEZA, AR_INSTALACAO, VEICULOS, PREDIAL,
                                       "INSTALAÇÃO / MANUTENÇÃO - CÂMARA FRIA",
                                       "INSTALAÇÃO / REMOÇÃO DE DIVISÓRIA / PAINEL / PERSIANA / JANELA / PORTA"])
def test_t9_cnpj_nunca_recebe_36_nem_40_sem_lexico_tic(descricao):
    r = clf.classificar(descricao, "Serviço", top=10, fornecedor=CNPJ)
    assert all(x["elemento"] not in {"36", "40"} for x in r)   # vazio é aceitável: vai para revisão


def test_regra_regex_de_material_nao_captura_servico():
    # antes: "higienização de reservatório" casava com a regra de material laboratorial (30.35)
    s = clf.sugerir("MANUTENÇÃO / HIGIENIZAÇÃO DE RESERVATÓRIO DE ÁGUA POTÁVEL", "Serviço", fornecedor=CNPJ)
    assert not _sub(s).startswith("30.")


# ----------------------------------------------------------------------------- C4 e material
def test_confianca_rebaixa_elemento_incoerente_com_fornecedor():
    r = [{"elemento": "36", "subitem": "22", "score": 30.0, "termos": ["a", "b"], "casou_cabeca": True},
         {"elemento": "39", "subitem": "16", "score": 10.0, "termos": ["a"], "casou_cabeca": True}]
    assert clf._confianca(r, CNPJ) == "Baixa"
    assert clf._confianca(r, CPF) == "Alta"
    r39 = [dict(r[1], score=30.0, termos=["a", "b"]), dict(r[0], score=10.0)]
    assert clf._confianca(r39, CPF) == "Baixa"


def test_t10_material_nao_muda_com_fornecedor():
    desc = "APARELHO AR CONDICIONADO SPLIT 12.000 BTU"
    com = clf.sugerir(desc, "Material", fornecedor=CNPJ)
    assert _sub(com).startswith("52.")
    assert com == clf.sugerir(desc, "Material")
    assert com == clf.sugerir(desc, "Material", fornecedor=CPF)


def test_stopwords_de_servico_nao_afetam_material():
    desc = "KIT REPARO, APLICAÇÃO SISTEMA DE FREIO, MANUTENÇÃO DE VIATURA"
    assert clf.pesos_dos_tokens(desc) != clf.pesos_dos_tokens(desc, clf._STOP_SERVICO)
    assert clf.classificar(desc, "Material", top=3) == clf.classificar(desc, "Material", top=3, fornecedor=CNPJ)
