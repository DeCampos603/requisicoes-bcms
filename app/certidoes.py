# -*- coding: utf-8 -*-
"""Certidões do fornecedor antes do empenho, em lote e sem navegador onde a fonte permite.

| Certidão | Fonte | Automática? |
|---|---|---|
| TCU consolidada (Inidôneos TCU, CEIS, CNEP, CNIA/CNJ) | API pública certidoes-apf.apps.tcu.gov.br (JSON + PDF) | sim |
| CNJ improbidade (CNIA) | www.cnj.jus.br/improbidade_adm/certidao.php (PDF, sem captcha) | sim — o CNIA dentro do TCU vive "SISTEMA_INDISPONIVEL" |
| SICAF | consultarSituacaoFornecedor.jsf (exige login gov.br) | não: fica com o usuário/navegador |

Regra de segurança: só é REGULAR o que a fonte afirma por escrito ("NADA_CONSTA" no JSON do TCU; "NÃO CONSTA" + o
CNPJ certo no texto do PDF do CNJ). Qualquer outra coisa vira IRREGULAR (consta) ou VERIFICAR (fonte fora, texto
inesperado) — nunca "nada consta" por omissão. Verificado ao vivo em 01/12/2026: o servidor do CNJ decide o conteúdo
(tipoCertidao N e P devolveram a mesma certidão negativa para empresa limpa).

Rede: os dois hosts resetam a conexão por IPv6 nesta rede; as chamadas forçam IPv4.
"""

from __future__ import annotations

import base64
import io
import re
import socket
from datetime import date
from pathlib import Path

URL_TCU = "https://certidoes-apf.apps.tcu.gov.br/api/rest/publico/certidoes/{cnpj}?seEmitirPDF=true"
URL_CNJ = "https://www.cnj.jus.br/improbidade_adm/certidao.php?tipoCertidao=P&cpfCnpj={cnpj}&tipoPessoa=J"
URL_SICAF = "https://www3.comprasnet.gov.br/sicaf-web/private/geral/consultarSituacaoFornecedor.jsf"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# "CONSTA_REGISTRO" e não "irregular": registro pode não impedir a União (ex.: impedimento municipal) — quem decide é o usuário
REGULAR, IRREGULAR, VERIFICAR, MANUAL = "REGULAR", "CONSTA_REGISTRO", "VERIFICAR", "MANUAL"


def so_digitos(cnpj: str) -> str:
    return re.sub(r"\D", "", cnpj or "")


def cnpj_fmt(cnpj: str) -> str:
    d = so_digitos(cnpj)
    return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}" if len(d) == 14 else cnpj


# ----------------------------------------------------------------------------- interpretação (puras, testáveis)
def interpretar_tcu(dados: dict, cnpj: str) -> dict:
    """JSON da API consolidada → status por cadastro. CNIA indisponível não decide nada (vai para o CNJ direto)."""
    if so_digitos(dados.get("cnpj") or "") != so_digitos(cnpj):
        return {"status": VERIFICAR, "motivo": f"API devolveu outro CNPJ ({dados.get('cnpj')})", "itens": []}
    itens, piores = [], []
    for c in dados.get("certidoes") or []:
        sit = (c.get("situacao") or "").upper()
        tipo = c.get("tipo") or c.get("descricao") or "?"
        if sit == "NADA_CONSTA":
            st = REGULAR
        elif "CONSTA" in sit or "REGISTRO" in sit:  # CONSTA, CONSTAM_REGISTROS (visto ao vivo em 01/12/2026), POSSUI_REGISTRO
            st = IRREGULAR
        else:
            st = VERIFICAR
        itens.append({"tipo": tipo, "emissor": c.get("emissor"), "situacao": sit, "status": st,
                      "link": c.get("linkConsultaManual")})
        if not (tipo == "CNIA" and st == VERIFICAR):
            piores.append(st)
    status = IRREGULAR if IRREGULAR in piores else (VERIFICAR if VERIFICAR in piores or not piores else REGULAR)
    return {"status": status, "razao_social": dados.get("razaoSocial"), "itens": itens,
            "cnia_indisponivel": any(i["tipo"] == "CNIA" and i["status"] == VERIFICAR for i in itens)}


def interpretar_cnj(texto: str, cnpj: str) -> dict:
    """Texto da certidão do CNIA → REGULAR só com 'NÃO CONSTA' e o CNPJ pedido escrito nela."""
    t = re.sub(r"\s+", " ", texto or "")
    if cnpj_fmt(cnpj) not in t and so_digitos(cnpj) not in so_digitos(t):
        return {"status": VERIFICAR, "motivo": "a certidão não traz o CNPJ pedido"}
    controle = re.search(r"n[úu]mero de controle\s+([A-Z0-9.]+)", t, re.I)
    if re.search(r"N[ÃA]O CONSTA", t) and "Negativa" in t:
        return {"status": REGULAR, "controle": controle.group(1) if controle else None}
    if re.search(r"\bCONSTA(M)?\b", t) or "Positiva" in t:
        return {"status": IRREGULAR, "motivo": "a certidão do CNIA aponta registro", "controle": controle.group(1) if controle else None}
    return {"status": VERIFICAR, "motivo": "texto da certidão fora do padrão"}


def registros_no_pdf_tcu(texto: str) -> list[str]:
    """Detalhe dos registros que o JSON não traz: 'Constam Registros <sanção (prazo) - órgão> Para acessar...'."""
    t = re.sub(r"\s+", " ", texto or "")
    return [m.strip() for m in re.findall(r"Constam? Registros?\s+(.+?)\s+Para acessar", t)]


# Impedimento (art. 156, III) só alcança a Administração do ente que sancionou (§ 4º); inidoneidade (IV) alcança todos (§ 5º).
AVISO_ALCANCE = ("Analisar o alcance antes de empenhar: impedimento de licitar e contratar aplicado por Estado ou Município "
                 "não alcança a União (Lei 14.133/2021, art. 156, § 4º); declaração de inidoneidade alcança todos os entes "
                 "(§ 5º). Registrar a análise no processo.")


def texto_pdf(conteudo: bytes) -> str:
    import pypdf
    return " ".join((p.extract_text() or "") for p in pypdf.PdfReader(io.BytesIO(conteudo)).pages)


# ----------------------------------------------------------------------------- rede
def _sessao():
    import requests
    import urllib3.util.connection as conn
    conn.allowed_gai_family = lambda: socket.AF_INET  # IPv4: os hosts resetam por IPv6 nesta rede
    try:
        import truststore
        truststore.inject_into_ssl()
    except ImportError:
        pass
    s = requests.Session()
    s.headers.update({"User-Agent": UA, "Accept": "application/json, application/pdf, */*"})
    return s


def _get(s, url: str, tentativas: int = 2):
    ultimo = None
    for _ in range(tentativas):
        try:
            r = s.get(url, timeout=90)
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            ultimo = e
    raise ultimo


def consultar_cnpj(cnpj: str, pasta: Path, hoje: date | None = None, sessao=None) -> dict:
    """Consulta TCU + CNJ, grava os PDFs em `pasta` e devolve o status de cada fonte (SICAF = MANUAL)."""
    hoje = hoje or date.today()
    s = sessao or _sessao()
    d = so_digitos(cnpj)
    pasta.mkdir(parents=True, exist_ok=True)
    out: dict = {"cnpj": cnpj_fmt(cnpj), "arquivos": []}

    try:
        dados = _get(s, URL_TCU.format(cnpj=d)).json()
        out["tcu"] = interpretar_tcu(dados, d)
        if dados.get("certidaoPDF"):
            arq = pasta / f"ConsultaConsolidada_{d}_{hoje.day}-{hoje.month}-{hoje.year}.pdf"
            pdf = base64.b64decode(dados["certidaoPDF"])
            arq.write_bytes(pdf)
            out["arquivos"].append(str(arq))
            if out["tcu"]["status"] == IRREGULAR:
                try:
                    out["tcu"]["registros"] = registros_no_pdf_tcu(texto_pdf(pdf))
                except Exception:  # noqa: BLE001 — sem o detalhe, o status IRREGULAR continua valendo
                    out["tcu"]["registros"] = []
                out["tcu"]["aviso"] = AVISO_ALCANCE
    except Exception as e:  # noqa: BLE001
        out["tcu"] = {"status": VERIFICAR, "motivo": f"API do TCU falhou: {e}", "itens": []}

    try:
        r = _get(s, URL_CNJ.format(cnpj=d))
        if not r.content.startswith(b"%PDF"):
            raise ValueError("resposta não é PDF")
        out["cnj"] = interpretar_cnj(texto_pdf(r.content), d)
        arq = pasta / f"CertidaoCNJ_{d}_{hoje.isoformat()}.pdf"
        arq.write_bytes(r.content)
        out["arquivos"].append(str(arq))
    except Exception as e:  # noqa: BLE001
        out["cnj"] = {"status": VERIFICAR, "motivo": f"site do CNJ falhou: {e}"}

    out["sicaf"] = {"status": MANUAL, "url": URL_SICAF,
                    "arquivo_esperado": f"consultarSituacaoFornecedor_{d}_{hoje.isoformat()}.pdf"}
    out["status"] = consolidar(out)
    return out


def consolidar(r: dict) -> str:
    """IRREGULAR se qualquer fonte acusa; VERIFICAR se alguma não respondeu; senão REGULAR_SEM_SICAF (o SICAF é manual)."""
    sts = [r.get("tcu", {}).get("status"), r.get("cnj", {}).get("status")]
    if IRREGULAR in sts:
        return IRREGULAR
    if VERIFICAR in sts or None in sts:
        return VERIFICAR
    return "REGULAR_SEM_SICAF"
