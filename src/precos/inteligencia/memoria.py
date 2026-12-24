"""
Memória das equivalências que as pessoas validaram.

Um registro guarda a decisão de UMA pessoa, numa ORGANIZAÇÃO, sobre UM par de
textos: "isto serve" ou "isto não serve" para este item. Regras:

* isolamento: `Memoria` nasce de uma organização e recusa registro de outra.
  Não há consulta global nem estatística entre organizações;
* alcance: vale para o mesmo par de textos e unidades (normalizados). Não
  generaliza, não cria sinônimo, não alimenta o dicionário;
* limite: resolve o que ficou em REVISAR por falta de informação. Nunca
  aprova o que a fonte CONTRADIZ: medida diferente continua diferente;
* revisão: nada é apagado. Revogar grava quem, quando e por quê, e a decisão
  mais nova do par prevalece. Decisões opostas de pessoas diferentes viram
  CONFLITO, que devolve o par à revisão;
* validade: decisão tomada sob outra versão das regras volta a ser
  conferida quando a classificação atual a contradiz.

Este módulo não grava. A tabela proposta está no documento de integração; a
aplicação dela depende de migração revisada, que esta entrega não faz.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Iterable

from .normalizacao import normalizar
from .relevancia import ACEITO, REJEITADO, REVISAR, Classificacao, Motivo

SERVE, NAO_SERVE = "serve", "nao_serve"


class OrganizacaoErrada(ValueError):
    """Registro de uma organização oferecido à memória de outra."""


def chave_do_par(descricao_item: str, descricao_fonte: str, unidade_item: str = "",
                 unidade_fonte: str = "") -> str:
    partes = (normalizar(t) for t in (descricao_item, unidade_item, descricao_fonte, unidade_fonte))
    return hashlib.sha256("\x1f".join(partes).encode()).hexdigest()


@dataclass(frozen=True)
class Registro:
    organizacao: str
    chave: str
    decisao: str                    # SERVE | NAO_SERVE
    autor: str
    em: datetime
    motivo: str = ""
    revogado_por: str = ""
    revogado_em: datetime | None = None
    motivo_da_revogacao: str = ""

    def __post_init__(self) -> None:
        if self.decisao not in (SERVE, NAO_SERVE):
            raise ValueError(f"decisão desconhecida: {self.decisao}")
        if not self.organizacao or not self.autor or not self.chave:
            raise ValueError("registro sem organização, autor ou par")
        if self.em.tzinfo is None:
            raise ValueError("registro sem fuso horário")

    def revogar(self, por: str, em: datetime, motivo: str) -> "Registro":
        if self.revogado_em is not None:
            raise ValueError("registro já revogado")
        if not por or not motivo.strip():
            raise ValueError("a revogação precisa de autor e motivo")
        if em.tzinfo is None or em < self.em:
            raise ValueError("data de revogação inválida")
        return replace(self, revogado_por=por, revogado_em=em, motivo_da_revogacao=motivo)


class Memoria:
    """As decisões vigentes de uma organização."""

    def __init__(self, organizacao: str, registros: Iterable[Registro] = ()) -> None:
        if not organizacao:
            raise ValueError("memória sem organização")
        self.organizacao = organizacao
        self._por_par: dict[str, list[Registro]] = {}
        for registro in registros:
            self.somar(registro)

    def somar(self, registro: Registro) -> None:
        if registro.organizacao != self.organizacao:
            raise OrganizacaoErrada("registro de outra organização")
        do_par = self._por_par.setdefault(registro.chave, [])
        for i, antigo in enumerate(do_par):
            if (antigo.autor, antigo.em, antigo.decisao) == (registro.autor, registro.em,
                                                             registro.decisao):
                # a mesma decisão em outra versão: a revogada prevalece, venha antes ou depois
                if antigo.revogado_em is None:
                    do_par[i] = registro
                return
        do_par.append(registro)

    def vigentes(self, chave: str) -> list[Registro]:
        """A última decisão não revogada de cada pessoa, da mais nova à mais antiga."""
        por_autor: dict[str, Registro] = {}
        for r in sorted(self._por_par.get(chave, ()), key=lambda r: r.em):
            if r.revogado_em is None:
                por_autor[r.autor] = r
        return sorted(por_autor.values(), key=lambda r: r.em, reverse=True)

    def aplicar(self, classe: Classificacao, descricao_item: str, descricao_fonte: str,
                unidade_item: str = "", unidade_fonte: str = "") -> Classificacao:
        """A classificação depois da memória, sempre com o motivo escrito."""
        vigentes = self.vigentes(chave_do_par(descricao_item, descricao_fonte,
                                              unidade_item, unidade_fonte))
        if not vigentes:
            return classe
        if len({r.decisao for r in vigentes}) > 1:
            if classe.decisao == REJEITADO:
                return classe
            return replace(classe, decisao=REVISAR, motivos=(*classe.motivos, Motivo(
                "falta", "memória", "pessoas da organização decidiram de formas opostas")))
        ultima = vigentes[0]
        quando = f"{ultima.em:%d/%m/%Y}"
        if ultima.decisao == NAO_SERVE:
            return replace(classe, decisao=REJEITADO, pontos=0, motivos=(*classe.motivos, Motivo(
                "contradiz", "memória", f"recusado pela organização em {quando}"
                + (f": {ultima.motivo}" if ultima.motivo else ""))))
        if any(m.efeito == "contradiz" for m in classe.motivos):
            # a validação antiga não atravessa medida, cor ou tipo diferente
            return replace(classe, motivos=(*classe.motivos, Motivo(
                "falta", "memória", f"validado em {quando}, mas a fonte contradiz o item: "
                "a validação precisa ser revista")))
        if classe.decisao == ACEITO:
            return classe
        return replace(classe, decisao=ACEITO, motivos=(*classe.motivos, Motivo(
            "confere", "memória", f"validado pela organização em {quando}")))
