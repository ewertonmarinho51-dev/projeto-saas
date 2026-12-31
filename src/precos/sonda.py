"""
Sonda de novidade do índice do PNCP — resposta estruturada, nunca booleana.

Até o pacote de engenharia 2.0, `cotacoes.novidade_no_indice` devolvia
`True`/`False`: pedia 20 linhas ao índice, só pela descrição (primeiro
grupo), e erro, payload inesperado e ausência davam o mesmo `False`. Com a
0065 o recorte passou a ser "o que entrou desde a última busca", mas a 21ª
mudança pertinente depois de 20 acessórios continuava invisível, e uma
falha do índice continuava confirmando ausência.

Aqui a pergunta tem quatro respostas:

* `sim` — há mudança pertinente ainda não processada (basta uma; a
  cobertura pode ter sido parcial, e isso fica registrado);
* `nao` — TODOS os grupos necessários (descrição e variantes aprovadas)
  foram examinados até o corte, página a página, sem novidade;
* `desconhecido` — falha, resposta inválida, página cheia sem continuação
  verificável, orçamento esgotado, variante não consultada ou busca
  limitada (delta desligado) sem achado: nada se confirma, o cursor
  durável e a causa ficam registrados;
* `nao_aplicavel` — a fonte não foi escolhida para a pesquisa.

A paginação é por cursor estável da faixa de mudanças (`visivel_em`,
`id_externo`), independente da relevância, com indicador explícito de
continuação (`continua`). Lista cheia sem o indicador não prova fim.
Versões já processadas (mesmo `id_externo`, mesmo hash) não contam como
novidade; nova versão do mesmo registro conta.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

VERSAO = "2026-12-17.sonda.1"

SIM = "sim"
NAO = "nao"
DESCONHECIDO = "desconhecido"
NAO_APLICAVEL = "nao_aplicavel"

# grupo
COMPLETO = "completo"
ACHOU = "achou"
FALHOU = "falhou"
INCOMPLETO = "incompleto"
NAO_CONSULTADO = "nao_consultado"

PAGINA = 50
ORCAMENTO_PAGINAS = 6            # por grupo: até 300 mudanças por variante


@dataclass
class Grupo:
    termos: tuple[str, ...]
    estado: str = NAO_CONSULTADO
    chamadas: int = 0
    vistas: int = 0
    descartadas: int = 0
    ja_processadas: int = 0
    achado: str | None = None
    cursor_inicial: Any = None
    cursor_final: Any = None
    motivo: str = ""

    def para_registro(self) -> dict:
        return {"termos": list(self.termos), "estado": self.estado,
                "chamadas": self.chamadas, "vistas": self.vistas,
                "descartadas": self.descartadas,
                "ja_processadas": self.ja_processadas, "achado": self.achado,
                "cursor_inicial": _serial(self.cursor_inicial),
                "cursor_final": _serial(self.cursor_final),
                "motivo": self.motivo}


def _serial(valor):
    if isinstance(valor, (list, tuple)):
        return [str(v) if v is not None else None for v in valor]
    return None if valor is None else str(valor)


@dataclass
class Resultado:
    novidade: str
    grupos: list[Grupo] = field(default_factory=list)
    motivos: list[str] = field(default_factory=list)
    completo: bool = False

    @property
    def recuperavel(self) -> bool:
        """O item deve voltar à fila? Novidade confirmada, ou cobertura
        incompleta que só se resolve buscando de novo."""
        return self.novidade == SIM or (
            self.novidade == DESCONHECIDO
            and any(g.estado in (INCOMPLETO, NAO_CONSULTADO) for g in self.grupos))

    def para_registro(self) -> dict:
        return {"versao": VERSAO, "novidade": self.novidade,
                "completo": self.completo, "motivos": list(self.motivos),
                "grupos": [g.para_registro() for g in self.grupos]}


def _versao(linha: dict) -> tuple[str, str]:
    return (str(linha.get("id_externo") or ""),
            str(linha.get("hash") or linha.get("raw_hash") or ""))


def sondar(*, grupos: list[list[str]] | list[tuple[str, ...]],
           buscar_pagina: Callable[..., Any] | None,
           pertinente: Callable[[dict], bool],
           processadas: set[tuple[str, str]] | frozenset = frozenset(),
           aplicavel: bool = True,
           delta_ligado: bool = True,
           buscar_topo: Callable[..., Any] | None = None,
           pagina: int = PAGINA,
           orcamento_paginas: int = ORCAMENTO_PAGINAS,
           orcamento_grupos: int | None = None) -> Resultado:
    """
    `buscar_pagina(termos, apos=cursor, limite=n)` → `{"linhas": [...],
    "continua": bool, "cursor": ...}`. `buscar_topo(termos, limite=n)` é a
    busca limitada do índice comum (sem delta). `pertinente(linha)` decide
    se a mudança serve ao item (nome, qualificador, requisito).
    """
    if not aplicavel:
        return Resultado(NAO_APLICAVEL, motivos=["fonte não escolhida para a pesquisa"])
    grupos_ = [Grupo(tuple(g)) for g in grupos if g]
    if not grupos_:
        return Resultado(DESCONHECIDO, motivos=["consulta sem termos para o índice"])
    resultado = Resultado(DESCONHECIDO, grupos_)

    if not delta_ligado:
        # Sem o recorte por instante, a busca do índice comum é LIMITADA
        # (top N de relevância da base inteira): achar prova a novidade;
        # não achar não prova ausência.
        for g in grupos_:
            if buscar_topo is None:
                g.motivo = "busca do índice comum indisponível"
                continue
            try:
                linhas = buscar_topo(list(g.termos), limite=pagina)
            except Exception as exc:  # noqa: BLE001
                g.estado, g.motivo = FALHOU, f"falha: {type(exc).__name__}"
                continue
            g.chamadas += 1
            if not isinstance(linhas, list):
                g.estado, g.motivo = FALHOU, "resposta inesperada do índice"
                continue
            for linha in linhas:
                if _avaliar_linha(g, linha, pertinente, processadas):
                    resultado.novidade = SIM
                    resultado.motivos.append(f"mudança pertinente {g.achado}")
                    return resultado
            g.estado = INCOMPLETO
            g.motivo = ("busca limitada sem o recorte de mudanças: não achar "
                        "não prova ausência")
        resultado.motivos.append("delta desligado: busca limitada sem achado")
        return resultado

    if buscar_pagina is None:
        resultado.motivos.append("consulta de mudanças indisponível")
        return resultado

    for indice, g in enumerate(grupos_):
        if orcamento_grupos is not None and indice >= orcamento_grupos:
            g.motivo = "orçamento de grupos esgotado antes desta variante"
            continue
        cursor = None
        g.cursor_inicial = cursor
        while True:
            if g.chamadas >= orcamento_paginas:
                g.estado = INCOMPLETO
                g.motivo = (f"orçamento de {orcamento_paginas} páginas esgotado "
                            "com mudanças ainda por ler — cursor guardado")
                break
            try:
                resposta = buscar_pagina(list(g.termos), apos=cursor, limite=pagina)
            except Exception as exc:  # noqa: BLE001 — falha vira estado, não "não"
                g.estado, g.motivo = FALHOU, f"falha ao consultar: {type(exc).__name__}"
                break
            g.chamadas += 1
            if not isinstance(resposta, dict) or not isinstance(resposta.get("linhas"), list):
                g.estado, g.motivo = FALHOU, "resposta inválida do índice"
                break
            linhas = resposta["linhas"]
            achou = False
            for linha in linhas:
                if _avaliar_linha(g, linha, pertinente, processadas):
                    achou = True
                    break
            if achou:
                g.estado = ACHOU
                g.cursor_final = cursor
                break
            continua = resposta.get("continua")
            if continua is None:
                if len(linhas) >= pagina:
                    g.estado = INCOMPLETO
                    g.motivo = ("página cheia sem indicador de continuação — "
                                "não prova o fim do recorte")
                    break
                continua = False
            if not continua:
                g.estado = COMPLETO
                g.cursor_final = resposta.get("cursor", cursor)
                break
            novo = resposta.get("cursor")
            if novo is None or novo == cursor:
                g.estado = INCOMPLETO
                g.motivo = "continuação sem cursor verificável"
                break
            cursor = novo
            g.cursor_final = cursor
        if g.estado == ACHOU:
            resultado.novidade = SIM
            resultado.motivos.append(f"mudança pertinente {g.achado}")
            return resultado

    estados = {g.estado for g in grupos_}
    if estados == {COMPLETO}:
        resultado.novidade = NAO
        resultado.completo = True
        resultado.motivos.append("todos os grupos examinados até o corte, "
                                 "sem mudança pertinente nova")
    else:
        resultado.motivos.extend(f"{' '.join(g.termos)}: {g.motivo}"
                                 for g in grupos_ if g.estado != COMPLETO)
    return resultado


def _avaliar_linha(g: Grupo, linha, pertinente, processadas) -> bool:
    if not isinstance(linha, dict):
        g.descartadas += 1
        return False
    g.vistas += 1
    if linha.get("vigente", True) is False:
        g.descartadas += 1
        return False
    if _versao(linha) in processadas:
        g.ja_processadas += 1
        return False
    try:
        ok = bool(pertinente(linha))
    except Exception:  # noqa: BLE001 — filtro com erro não confirma nada
        ok = False
    if not ok:
        g.descartadas += 1
        return False
    g.achado = str(linha.get("id_externo") or "")
    return True
