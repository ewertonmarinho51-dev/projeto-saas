"""
Grupo do catálogo (PDM do CATMAT/CATSER) para a descrição — e a detecção de
grupo atribuído errado.

O motor escolhe o grupo cujo nome começa pela mesma palavra do item. Quando o
catálogo não tem grupo com o nome exato, sobra um parente: "BLOCO AUTOADESIVO"
vai para BLOCO DE CONCRETO, "FITA CREPE" para fita de uso cutâneo, "CORDÃO
PARA CRACHÁ" para cordão de vedação. Cotar por ele traz preço autêntico de
outro produto.

Aqui um grupo só é CONFIÁVEL quando tudo que o nome dele afirma está no item.
O que o nome afirma a mais (CONCRETO, CUTÂNEO, VEDAÇÃO) é o motivo da
suspeita. Sem grupo confiável, há duas alternativas, nesta ordem:

1. outro nome do mesmo produto no dicionário (EVA → PAPEL EMBORRACHADO);
2. o grupo dos candidatos que a classificação técnica ACEITOU: se as linhas
   certas do índice estão quase todas num grupo, é ele (`por_votacao`).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from typing import Callable, Iterable

from . import dicionario
from .normalizacao import normalizar, palavras, raiz
from .nucleo import VAZIAS, perfil
from .relevancia import REJEITADO, classificar

CONFIAVEL, SUSPEITO = "confiável", "suspeito"
MINIMO_DE_VOTOS, MAIORIA = 3, 0.6
# no nome do grupo não afirmam nada sobre o produto
_NEUTRAS = frozenset({"USO", "GERAL", "DIVERSO", "DIVERSOS", "COMUM", "TIPO", "MATERIAL",
                      "ESCRITORIO", "EXPEDIENTE", "ESCOLAR", "OUTRO", "MANUAL"})


@dataclass(frozen=True)
class Grupo:
    codigo: str
    nome: str
    situacao: str          # CONFIAVEL | SUSPEITO
    pontos: float
    motivo: str
    origem: str = "nome"   # nome | dicionário | votação


def _do_nome(nome: str) -> list[str]:
    return [p for p in palavras(normalizar(nome)) if len(p) > 1 and p not in VAZIAS]


def avaliar(descricao: str, codigo: str, nome: str) -> Grupo | None:
    """O grupo serve ao item? `None` quando nem o produto é o mesmo."""
    item = perfil(descricao)
    termos = _do_nome(nome)
    if not termos or not item.cabeca:
        return None
    presentes = frozenset(palavras(normalizar(nome)))
    do_nome_do_item = {raiz(p) for p in (item.cabeca, *item.essenciais)}
    todas = {raiz(p) for p in item.presentes}
    # a TINTA para pincel de quadro branco não é do grupo do pincel
    comuns = [c for c in item.conceitos if c in dicionario.conceitos_em(presentes)
              and item.cabeca in dicionario.por_id(c).cabecas]
    equivalentes: frozenset[str] = frozenset()
    origem = "nome"
    if comuns:
        equivalentes = dicionario.conceitos_em(presentes)[comuns[0]]
        origem = "nome" if raiz(termos[0]) == raiz(item.cabeca) else "dicionário"
    elif raiz(termos[0]) != raiz(item.cabeca):
        return None
    sobra = [t for t in termos if raiz(t) not in todas and t not in equivalentes
             and t not in _NEUTRAS
             and not dicionario.atende(t, item.presentes, frozenset(termos))]
    cobre = sum(raiz(t) in do_nome_do_item or t in equivalentes for t in termos)
    # o que só aparece na seção de especificação vale menos que o nome
    na_especificacao = len(termos) - cobre - len(sobra)
    pontos = round(cobre + 0.25 * na_especificacao - len(sobra) + cobre / len(termos), 3)
    if sobra:
        return Grupo(codigo, nome, SUSPEITO, pontos, "o grupo é de "
                     f"\"{' '.join(sobra).lower()}\", que o item não menciona", origem)
    falta = [p for p in item.essenciais if raiz(p) not in {raiz(t) for t in termos}
             and p not in equivalentes]
    motivo = "o nome do grupo está inteiro no item"
    if falta and len(termos) == 1:
        # "PAPEL" serve ao papel contact, mas não o separa dos outros
        motivo = f"grupo genérico: não distingue \"{' '.join(falta).lower()}\""
    return Grupo(codigo, nome, CONFIAVEL, pontos, motivo, origem)


def escolher(descricao: str, catalogo: Iterable[tuple[str, str]], limite: int = 2
             ) -> tuple[list[Grupo], list[Grupo]]:
    """(confiáveis do melhor ao pior, suspeitos) entre os (código, nome)."""
    achados = [g for codigo, nome in catalogo
               if (g := avaliar(descricao, codigo, nome)) is not None]
    achados.sort(key=lambda g: (-g.pontos, g.nome))
    bons = [g for g in achados if g.situacao == CONFIAVEL]
    if bons:
        # o específico afasta o genérico: com PAPEL VERGÊ, "PAPEL" não ajuda
        bons = [g for g in bons if g.pontos >= bons[0].pontos - 1]
    return bons[:limite], [g for g in achados if g.situacao == SUSPEITO][:limite]


def diagnosticar(descricao: str, codigo: str, nome: str,
                 amostra: Iterable[str]) -> tuple[str, str]:
    """
    (situação, motivo) de um grupo já atribuído, pelo CONTEÚDO dele: se quase
    nada do que se comprou no grupo é do mesmo produto, a atribuição está errada.
    """
    linhas = list(amostra)
    pelo_nome = avaliar(descricao, codigo, nome)
    if not linhas:
        if pelo_nome is None:
            return SUSPEITO, "o grupo nomeia outro produto"
        return pelo_nome.situacao, pelo_nome.motivo
    fora = sum(classificar(descricao, linha).decisao == REJEITADO
               and classificar(descricao, linha).motivos[0].efeito == "contradiz"
               for linha in linhas)
    if fora / len(linhas) > MAIORIA:
        return SUSPEITO, (f"{fora} de {len(linhas)} compras do grupo são de outro produto")
    if pelo_nome is not None and pelo_nome.situacao == SUSPEITO:
        return SUSPEITO, pelo_nome.motivo
    return CONFIAVEL, f"{len(linhas) - fora} de {len(linhas)} compras do grupo são do produto"


def por_votacao(aceitos: Iterable[str | None], nome_do_grupo: Callable[[str], tuple[str, str] | None]
                ) -> Grupo | None:
    """
    O grupo dos candidatos aceitos, a partir do CATMAT de cada um.

    `nome_do_grupo` leva o código do item ao (código, nome) do grupo dele.
    Exige `MINIMO_DE_VOTOS` e `MAIORIA`: dois votos soltos não fazem grupo.
    """
    votos: Counter = Counter()
    for codigo in aceitos:
        grupo = nome_do_grupo(codigo) if codigo else None
        if grupo:
            votos[grupo] += 1
    if not votos:
        return None
    (codigo, nome), quantos = votos.most_common(1)[0]
    total = sum(votos.values())
    if quantos < MINIMO_DE_VOTOS or quantos / total < MAIORIA:
        return None
    return Grupo(codigo, nome, CONFIAVEL, float(quantos),
                 f"{quantos} de {total} candidatos aceitos são deste grupo", "votação")
