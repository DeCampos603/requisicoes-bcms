# -*- coding: utf-8 -*-
"""Leitor do relatório EMPENHO do Tesouro Gerencial (TG): colunas pelo nome, nunca pela posição.

O relatório já mudou de layout mais de uma vez: contas contábeis novas em 11/2026 e, em 12/2026,
três colunas antes da NE (Núm. Processo, Indicada RP e Modalidade Licitação). Quem lia por índice
fixo passou a ler outra coluna sem erro nenhum.

Duas regras do formato:

1. O título fica na linha "UG Executora" (3ª da planilha). O status de assinatura e o tipo de saldo
   das contas ficam duas linhas abaixo. Título mesclado cobre a coluna do código e a da descrição.
2. Célula em branco NÃO é zero: é valor igual ao de cima, que o TG mescla. A mescla segue a
   hierarquia da esquerda para a direita, então o branco herda de cima só o que está à esquerda da
   primeira célula preenchida da linha. O que está em branco à direita dela está vazio de verdade.

Uso:
    for linha in ler_linhas(csv.reader(arquivo), {"ug", "ne", "valor"}):
        if linha.nova_ne:
            total += linha.centavos("valor")

CÓPIAS: este arquivo é repetido, sem nenhuma diferença, nos projetos que rodam sozinhos no GitHub
Actions ou no Cloud Run (lista em tests/test_leitor_tg.py, que confere se estão iguais). Edite o de
Consulta-Acervo-BCMS/scripts e copie para os outros.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

CENTAVO = Decimal("0.01")

# chave -> (título no relatório, deslocamento dentro do título mesclado)
COLUNAS: dict[str, tuple[str, int]] = {
    "ug": ("UG Executora", 0),
    "ug_nome": ("UG Executora", 1),
    "emissao": ("NE - Dia Emissão", 0),
    "sistema": ("NE - Sistema Origem", 0),
    "processo": ("NE - Núm. Processo", 0),
    "indicada_rp": ("NE - Indicada RP (S/N)", 0),
    "modalidade": ("NE - Modalidade Licitação", 1),
    "ne": ("NE", 0),
    "favorecido_doc": ("Favorecido Doc.", 0),
    "favorecido_nome": ("Favorecido Doc.", 1),
    "valor": ("NE - Valor", 0),
    "nd": ("NE - Natureza Despesa", 0),
    "nd_desc": ("NE - Natureza Despesa", 1),
    "pi": ("NE - PI", 0),
    "pi_desc": ("NE - PI", 1),
    "item_seq": ("NE Item", 0),
    "item_desc": ("NE Item", 1),
    "item_valor": ("NE Item - Valor", 0),
    "op_valor": ("NE Item - Valor Operação", 0),
    "op_nome": ("NE Item - Operação", 0),
    "tipo_codigo": ("NE - Tipo", 0),
    "tipo_nome": ("NE - Tipo", 1),
    "descricao": ("NE - Descrição", 0),
    "status_assinatura": ("NE - Status Geral Assin.", 0),
}

_LINHAS_DE_CABECALHO = 12  # até onde procurar o título; hoje ele está na 3ª linha


class LayoutTGError(ValueError):
    """O relatório não tem o formato esperado. Não use os dados: corrija a leitura ou a exportação."""


def _vazia(valor: object) -> bool:
    return valor is None or not str(valor).strip()


def _texto(valor: object) -> str:
    if valor is None:
        return ""
    if hasattr(valor, "strftime"):
        return valor.strftime("%d/%m/%Y")
    if isinstance(valor, float) and valor.is_integer():
        return str(int(valor))  # o xlsx traz códigos como 1.0 e 622130100.0
    return str(valor).strip().removeprefix("'").strip()


def _normalizar(titulo: object) -> str:
    sem_acento = unicodedata.normalize("NFKD", _texto(titulo)).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\.0$", "", re.sub(r"\s+", " ", sem_acento).strip().upper())


def para_decimal(valor: object) -> Decimal | None:
    """Converte '1.234,56', '1234.56', 1234.56 ou Decimal. Branco devolve None, nunca zero."""
    if _vazia(valor):
        return None
    if isinstance(valor, Decimal):
        return valor
    s = str(valor).replace("R$", "").replace("\xa0", "").replace(" ", "").removeprefix("'")
    if "," in s:
        s = s.replace(".", "").replace(",", ".")
    elif isinstance(valor, str) and re.fullmatch(r"-?\d{1,3}(\.\d{3})+", s):
        s = s.replace(".", "")
    try:
        numero = Decimal(s)
    except InvalidOperation:
        raise LayoutTGError(f"valor não numérico em coluna de dinheiro: {valor!r}") from None
    if not numero.is_finite():
        raise LayoutTGError(f"valor não numérico em coluna de dinheiro: {valor!r}")
    return numero


def parece_html(conteudo: str) -> bool:
    """O Google responde 200 com uma página HTML quando a planilha está indisponível."""
    return conteudo.lstrip("\ufeff \t\r\n")[:1] == "<"


def localizar_colunas(cabecalho: Sequence[Sequence[object]]) -> tuple[int, dict[str, int]]:
    """Devolve (índice da linha de títulos, {chave: índice da coluna}) do que existir no relatório.

    As contas contábeis entram como '622130100:movim' e '622130100:saldo'.
    """
    titulo_ug = _normalizar(COLUNAS["ug"][0])
    pos = next((i for i, linha in enumerate(cabecalho) if any(_normalizar(c) == titulo_ug for c in linha)), None)
    if pos is None:
        raise LayoutTGError(
            "cabeçalho do relatório EMPENHO não encontrado: nenhuma das primeiras "
            f"{len(cabecalho)} linhas tem a coluna 'UG Executora'."
        )
    titulos = [_normalizar(c) for c in cabecalho[pos]]
    # Sublinha: status de assinatura e tipo de saldo das contas. Só vale até começarem os dados.
    sublinhas = []
    for linha in cabecalho[pos + 1:pos + 3]:
        if re.fullmatch(r"\d{6}", _texto(linha[0]) if linha else ""):
            break
        sublinhas.append([_normalizar(c) for c in linha])

    colunas: dict[str, int] = {}
    for chave, (titulo, desloc) in COLUNAS.items():
        alvo = _normalizar(titulo)
        achadas = sorted({i for linha in [titulos, *sublinhas] for i, t in enumerate(linha) if t == alvo})
        if len(achadas) > 1:
            raise LayoutTGError(f"coluna '{titulo}' aparece {len(achadas)} vezes no relatório EMPENHO.")
        if not achadas:
            continue
        i = achadas[0] + desloc
        # A coluna da descrição não tem título próprio; se tiver, ela é outra coisa.
        if desloc and (i >= len(titulos) or titulos[i]):
            continue
        colunas[chave] = i

    conta = ""
    for i, titulo in enumerate(titulos):
        if titulo:
            conta = titulo if re.fullmatch(r"\d{9}", titulo) else ""
        for sub in sublinhas:
            if conta and i < len(sub):
                if sub[i].startswith("MOVIM"):
                    colunas[f"{conta}:movim"] = i
                elif sub[i].startswith("SALDO"):
                    colunas[f"{conta}:saldo"] = i
    return pos, colunas


class LinhaTG:
    """Uma linha do relatório com os brancos já resolvidos."""

    __slots__ = ("numero", "nova_ne", "_colunas", "_valores")

    def __init__(self, numero: int, nova_ne: bool, colunas: dict[str, int], valores: list[object]):
        self.numero = numero      # linha na planilha, a partir de 1
        self.nova_ne = nova_ne    # True só na primeira linha de cada NE
        self._colunas = colunas
        self._valores = valores

    def bruto(self, chave: str) -> object:
        i = self._colunas.get(chave)
        return self._valores[i] if i is not None and i < len(self._valores) else None

    def texto(self, chave: str) -> str:
        """Texto da coluna; '' se ela não existe no layout ou está vazia de verdade."""
        return _texto(self.bruto(chave))

    def decimal(self, chave: str) -> Decimal:
        """Valor em Decimal. Vazio depois do preenchimento é erro: branco nunca vira zero."""
        try:
            numero = para_decimal(self.bruto(chave))
        except LayoutTGError as exc:
            raise LayoutTGError(f"linha {self.numero} do relatório EMPENHO: {exc}") from None
        if numero is None:
            titulo = COLUNAS[chave][0] if chave in COLUNAS else chave
            raise LayoutTGError(
                f"linha {self.numero} do relatório EMPENHO: '{titulo}' vazio na {self.texto('ne') or 'NE ?'} "
                "sem valor acima para repetir."
            )
        return numero.quantize(CENTAVO, rounding=ROUND_HALF_UP)

    def centavos(self, chave: str) -> int:
        return int(self.decimal(chave) * 100)


def ler_linhas(linhas: Iterable[Sequence[object]], obrigatorias: Iterable[str]) -> Iterator[LinhaTG]:
    """Percorre o relatório (csv.reader ou iter_rows(values_only=True)) e devolve as linhas de NE.

    `obrigatorias` são as chaves de COLUNAS sem as quais o chamador não funciona. Se faltar uma,
    levanta LayoutTGError com o nome dela, em vez de devolver dado errado.
    """
    linhas = iter(linhas)
    inicio: list[Sequence[object]] = []
    for linha in linhas:
        inicio.append(linha)
        if len(inicio) == _LINHAS_DE_CABECALHO:
            break
    pos, colunas = localizar_colunas(inicio)

    faltam = [COLUNAS[c][0] for c in COLUNAS if c in {"ug", "ne", *obrigatorias} and c not in colunas]
    if faltam:
        achados = ", ".join(_texto(c) for c in inicio[pos] if not _vazia(c))
        raise LayoutTGError(
            f"o relatório EMPENHO veio sem coluna obrigatória: {', '.join(dict.fromkeys(faltam))}. "
            f"Títulos encontrados: {achados}."
        )

    col_ug, col_ne = colunas["ug"], colunas["ne"]
    anterior: list[object] = []

    def _todas() -> Iterator[Sequence[object]]:
        yield from inicio[pos + 1:]
        yield from linhas

    for numero, linha in enumerate(_todas(), pos + 2):
        primeira = next((i for i, v in enumerate(linha) if not _vazia(v)), None)
        if primeira is None:
            continue
        if not anterior and not re.fullmatch(r"\d{6}", _texto(linha[col_ug]) if len(linha) > col_ug else ""):
            continue  # ainda nas sublinhas do cabeçalho
        if _texto(linha[col_ug]).upper() == "TOTAL":
            break
        # O openpyxl em read_only pode cortar as células vazias do fim: completa para não deslocar nada.
        acima = [*anterior, *[None] * (primeira - len(anterior))]
        valores = [*acima[:primeira], *linha[primeira:]]
        anterior = valores
        if len(valores) > col_ne and not _vazia(valores[col_ne]):
            yield LinhaTG(numero, primeira <= col_ne, colunas, valores)
