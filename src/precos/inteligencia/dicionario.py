"""
Dicionário de equivalências por categoria, cada uma com evidência literal.

Quatro seções:

* `entradas` — formas de escrever o mesmo PRODUTO ("PASTA AZ", "PASTA
  REGISTRADORA"). Forma é um conjunto de palavras que precisam aparecer
  juntas: "BAILARINA" sozinha não é colchete;
* `atributos` — formas de escrever a mesma CARACTERÍSTICA (transparente,
  incolor, cristal);
* `especies` — só valem num sentido: a fonte que diz PVC atende ao item que
  pede plástico; a que diz plástico não prova o PVC;
* `armadilhas` — pares que aparecem juntos e NÃO são o mesmo produto. Existem
  para que ninguém os acrescente depois olhando só a contagem.

Só há forma cuja relação foi vista escrita em descrição real de compra. As
linhas ficam em `evidencias`, geradas por
`scripts/bench_inteligencia/minerar_dicionario.py`, e uma prova confere que
continuam no corpus.
"""

from __future__ import annotations

import json
import pathlib
from dataclasses import dataclass
from functools import lru_cache

from .normalizacao import medidas, normalizar, palavras

ARQUIVO = pathlib.Path(__file__).with_name("dicionario.json")
SECOES = ("entradas", "atributos", "especies", "armadilhas")


def _em_ordem(texto: str) -> list[str]:
    n = normalizar(texto)
    saida = palavras(n) + list(medidas(n).codigos)
    return saida + ["1POLO"] if "1 POLO" in n else saida


def chaves(texto: str) -> frozenset[str]:
    """Palavras e códigos (CA50, E27) do texto, na forma do dicionário."""
    return frozenset(_em_ordem(texto))


@dataclass(frozen=True)
class Conceito:
    id: str
    categoria: str
    formas: tuple[frozenset[str], ...]
    textos: tuple[str, ...]         # como escritas, para a busca
    cabecas: frozenset[str]         # palavra que abre cada forma

    def na(self, presentes: frozenset[str], serve=None) -> frozenset[str] | None:
        """A maior forma do conceito contida nas palavras, ou `None`.
        `serve(forma)` recusa a forma que está no texto mas espalhada."""
        achadas = [f for f in self.formas if f <= presentes and (serve is None or serve(f))]
        return max(achadas, key=lambda f: (len(f), sorted(f))) if achadas else None


@lru_cache(maxsize=1)
def _bruto() -> dict:
    return json.loads(ARQUIVO.read_text(encoding="utf-8"))


@lru_cache(maxsize=4)
def secao(nome: str) -> tuple[Conceito, ...]:
    saida = []
    for entrada in _bruto()[nome]:
        em_ordem = [_em_ordem(f) for f in entrada["formas"]]
        saida.append(Conceito(entrada["id"], entrada["categoria"],
                              tuple(frozenset(f) for f in em_ordem),
                              tuple(entrada["formas"]),
                              frozenset(f[0] for f in em_ordem)))
    return tuple(saida)


def conceitos() -> tuple[Conceito, ...]:
    return secao("entradas")


def conceitos_em(presentes: frozenset[str]) -> dict[str, frozenset[str]]:
    """id → palavras da forma encontrada, para cada produto do texto."""
    saida = {}
    for conceito in conceitos():
        forma = conceito.na(presentes)
        if forma:
            saida[conceito.id] = forma
    return saida


def por_id(id_: str) -> Conceito:
    return next(c for c in conceitos() if c.id == id_)


def atende(palavra: str, presentes: frozenset[str], contexto: frozenset[str]) -> str | None:
    """A palavra da fonte que prova a característica pedida com outro nome."""
    for grupo in secao("atributos"):
        minhas = [f for f in grupo.formas if palavra in f and f <= contexto | {palavra}]
        if minhas:
            for forma in grupo.formas:
                if forma not in minhas and forma <= presentes:
                    return " ".join(sorted(forma))
    for especie in secao("especies"):
        if especie.formas[0] == {palavra}:
            for forma in especie.formas[1:]:
                if forma <= presentes:
                    return " ".join(sorted(forma))
    return None
