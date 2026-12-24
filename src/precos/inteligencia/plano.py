"""
Recuperação hierárquica: do que mais prova para o que mais alcança.

    1 código      CATMAT/CATSER informado no item
    2 grupo       grupo do catálogo CONFIÁVEL (`grupos`)
    3 estrita     nome + características + medida
    4 sinônimo    o mesmo com cada outro nome do dicionário
    5 aberta      nome + características, sem a medida
    6 trigrama    palavra que o índice não conhece → a mais parecida que conhece
    7 semântica   motor INJETADO; sem motor, o nível não existe

Cada passo textual é uma lista curta de palavras, no formato que a função
`precos_pncp_buscar_camadas` já recebe: não há consulta nova nem migração. A
execução para no fim do nível em que os ACEITOS bastam; os níveis seguintes,
mais caros e mais ruidosos, só rodam quando faltou candidato.

A ordem final junta a posição do candidato em cada lista (fusão por posto
recíproco) à pontuação técnica. Recuperar por um nível baixo nunca aprova:
quem aprova é `relevancia.classificar`, igual para todos.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable, Iterable, Protocol

from . import dicionario
from .normalizacao import Medida, normalizar, palavras
from .nucleo import RUIDO, VAZIAS, Perfil, perfil
from .relevancia import ACEITO, REJEITADO, Classificacao, classificar

CODIGO, GRUPO, ESTRITA, SINONIMO, ABERTA, TRIGRAMA, SEMANTICA = range(1, 8)
ROTULO = {CODIGO: "código do catálogo", GRUPO: "grupo do catálogo", ESTRITA: "nome e medida",
          SINONIMO: "sinônimo", ABERTA: "nome sem medida", TRIGRAMA: "palavra parecida",
          SEMANTICA: "semântica"}
META_DE_ACEITOS = 15        # folga sobre as 3 a 5 da cesta, que ainda perde por preço e data
MAX_PASSOS = 10
MAX_TERMOS = 8
_K_FUSAO = 60               # constante usual da fusão por posto recíproco


@dataclass(frozen=True)
class Passo:
    nivel: int
    termos: tuple[str, ...] = ()
    codigo: str = ""
    porque: str = ""


# ---------------------------------------------------------------------------
# Montagem
# ---------------------------------------------------------------------------
_ORIGEM_DA_MEDIDA = re.compile(r"[\d.,/]+")


def _numeros(medida: Medida) -> list[str]:
    """Como o número da medida costuma estar escrito, sem a unidade."""
    return [n.strip(".,") for n in _ORIGEM_DA_MEDIDA.findall(medida.texto)]


def _colada(medida: Medida) -> str:
    """"18 MM" → "18mm": o índice guarda como uma palavra só."""
    numero, _, unidade = medida.texto.partition(" ")
    return f"{numero}{unidade}".lower() if unidade.isalnum() else numero


def _medidas_para_busca(p: Perfil) -> tuple[list[str], list[str]]:
    """(coladas, soltas) — as até três medidas que mais identificam."""
    medidas = [m for m in (*p.medidas.exigidas, *p.medidas.opcoes)
               if m.dimensao not in ("tensao", "curto", "angulo", "resistencia")][:3]
    coladas = [_colada(m) for m in medidas]
    soltas = [n for m in medidas for n in _numeros(m)[:1]]
    extra = [f"{v.normalize():f}" for v in p.medidas.sem_unidade[:3]]
    extra += [n for n in p.medidas.numeracao] + [f.lower() for f in p.medidas.formato]
    extra += [c.lower() for c in p.medidas.codigos[:2]]
    return _unicos(coladas + extra), _unicos(soltas + extra)


def _unicos(termos: Iterable[str]) -> list[str]:
    return [t for t in dict.fromkeys(termos) if t]


def _nome(p: Perfil) -> list[str]:
    """Produto, características do nome e as opções que o definem."""
    # o que vem depois da vírgula ("com flanges") confere, mas não filtra a busca
    no_nome = set(palavras(p.nome)) | {"L"}
    nome = [p.cabeca, *(e for e in p.essenciais if e in no_nome)]
    if len(nome) < 3:
        # nome curto: a primeira característica da especificação ajuda a ordenar
        nome += [c for c in p.complementares[:1] if p.medidas == p.medidas_todas]
    return [t.lower() for t in _unicos(nome)][:5]


def montar(descricao: str, *, codigo: str | None = None, grupos: Iterable[str] = (),
           vocabulario: "Vocabulario | None" = None, semantica: "MotorSemantico | None" = None
           ) -> list[Passo]:
    p = perfil(descricao)
    passos: list[Passo] = []
    if codigo:
        passos.append(Passo(CODIGO, codigo=str(codigo), porque="código informado no item"))
    passos += [Passo(GRUPO, codigo=str(g), porque="grupo do catálogo conferido pelo nome")
               for g in grupos]
    if not p.cabeca:
        return passos
    nome = _nome(p)
    coladas, soltas = _medidas_para_busca(p)
    vistos: set[tuple[str, ...]] = set()

    def somar(nivel: int, termos: list[str], porque: str) -> None:
        termos = tuple(_unicos(termos)[:MAX_TERMOS])
        chave = tuple(sorted(termos))
        if termos and chave not in vistos and len(passos) < MAX_PASSOS + 2:
            vistos.add(chave)
            passos.append(Passo(nivel, termos, porque=porque))

    if coladas:
        somar(ESTRITA, nome + coladas, "medida como escrita no item")
        somar(ESTRITA, nome + soltas, "medida com o número separado da unidade")
    for id_, forma in p.conceitos.items():
        conceito = dicionario.por_id(id_)
        if p.cabeca not in conceito.cabecas:
            continue
        resto = [t for t in nome if t.upper() not in forma]
        for texto, outra in zip(conceito.textos, conceito.formas):
            if outra != forma:
                nomes = [t.lower() for t in palavras(normalizar(texto)) if t not in VAZIAS]
                somar(SINONIMO, nomes + resto + soltas,
                      f"\"{texto.lower()}\" é o mesmo produto (dicionário: {id_})")
    somar(ABERTA, nome, "sem a medida, para achar quem a escreve de outro jeito")
    if vocabulario is not None:
        trocadas = {t: vocabulario.parecida(t) for t in nome}
        if any(trocadas.values()):
            somar(TRIGRAMA, [trocadas[t] or t for t in nome] + soltas,
                  "; ".join(f"\"{a}\" não existe no índice; \"{b}\" existe"
                            for a, b in trocadas.items() if b))
    if semantica is not None:
        passos.append(Passo(SEMANTICA, (descricao,), porque="vizinhos por significado"))
    return passos


# ---------------------------------------------------------------------------
# Trigrama — sobre o VOCABULÁRIO do índice, não sobre as linhas
# ---------------------------------------------------------------------------
def _trigramas(palavra: str) -> frozenset[str]:
    """Os mesmos do pg_trgm: dois espaços antes, um depois."""
    texto = f"  {palavra} "
    return frozenset(texto[i:i + 3] for i in range(len(texto) - 2))


class Vocabulario:
    """
    As palavras que existem no índice. Um índice de trigramas sobre dezenas de
    milhões de descrições é caro em disco e devolve linha parecida, não
    produto parecido. As palavras distintas são poucas e crescem devagar:
    corrigir a PALAVRA e buscar por ela custa o mesmo em 10 ou 100 milhões.
    """

    def __init__(self, palavras_do_indice: Iterable[str], minimo: float = 0.55) -> None:
        self._minimo = minimo
        self._palavras = {p.lower() for p in palavras_do_indice if len(p) > 3}
        self._por_trigrama: dict[str, list[str]] = {}
        for p in sorted(self._palavras):
            for t in _trigramas(p):
                self._por_trigrama.setdefault(t, []).append(p)

    def parecida(self, palavra: str) -> str | None:
        """A mais parecida, ou `None` se a palavra já existe ou nada chega perto."""
        palavra = palavra.lower()
        if len(palavra) < 5 or not palavra.isalpha() or palavra in self._palavras:
            return None
        meus = _trigramas(palavra)
        comuns: dict[str, int] = {}
        for t in meus:
            for p in self._por_trigrama.get(t, ()):
                comuns[p] = comuns.get(p, 0) + 1
        melhor, nota = None, self._minimo
        for p, n in comuns.items():
            semelhanca = n / (len(meus) + len(_trigramas(p)) - n)
            if semelhanca > nota or (semelhanca == nota and melhor and p < melhor):
                melhor, nota = p, semelhanca
        return melhor


class MotorSemantico(Protocol):
    """Quem busca por significado. Não há um neste projeto para o índice de
    preços; o contrato existe para poder medir um sem mudar o plano."""

    def vizinhos(self, descricao: str, limite: int) -> list[dict]: ...


# ---------------------------------------------------------------------------
# Execução
# ---------------------------------------------------------------------------
@dataclass
class Candidato:
    chave: str
    linha: dict
    classe: Classificacao
    niveis: list[int] = field(default_factory=list)
    fusao: float = 0.0


@dataclass
class Resultado:
    candidatos: list[Candidato] = field(default_factory=list)
    passos: list[tuple[Passo, int, int]] = field(default_factory=list)   # (passo, linhas, novas)
    falhas: list[str] = field(default_factory=list)

    @property
    def aceitos(self) -> list[Candidato]:
        return [c for c in self.candidatos if c.classe.decisao == ACEITO]


Buscar = Callable[[Passo], list[dict]]


def executar(descricao: str, passos: list[Passo], buscar: Buscar, *, unidade: str = "",
             meta: int = META_DE_ACEITOS, prazo: Callable[[], bool] | None = None) -> Resultado:
    """
    Roda os passos por nível e classifica cada linha uma vez só.

    `buscar(passo)` devolve linhas com `id_externo`, `descricao` e `unidade`.
    Passo que falha fica registrado e não derruba os outros. `prazo()`
    verdadeiro encerra entre um passo e outro, com o que já houver.
    """
    saida = Resultado()
    por_chave: dict[str, Candidato] = {}
    nivel = passos[0].nivel if passos else 0
    for passo in passos:
        if passo.nivel != nivel:
            if sum(c.classe.decisao == ACEITO for c in por_chave.values()) >= meta:
                break
            nivel = passo.nivel
        if prazo is not None and prazo():
            saida.falhas.append("prazo da busca encerrado antes do último nível")
            break
        try:
            linhas = buscar(passo)
        except Exception as erro:  # noqa: BLE001 — um nível fora não derruba os demais
            saida.falhas.append(f"{ROTULO[passo.nivel]}: {type(erro).__name__}")
            continue
        novas = 0
        for posto, linha in enumerate(linhas):
            texto = str(linha.get("descricao") or "")
            chave = str(linha.get("id_externo") or texto)
            candidato = por_chave.get(chave)
            if candidato is None:
                novas += 1
                candidato = por_chave[chave] = Candidato(chave, linha, classificar(
                    descricao, texto, unidade_item=unidade,
                    unidade_fonte=str(linha.get("unidade") or "")))
            candidato.fusao += 1 / (_K_FUSAO + posto + 1)
            if passo.nivel not in candidato.niveis:
                candidato.niveis.append(passo.nivel)
        saida.passos.append((passo, len(linhas), novas))
    ordem = {ACEITO: 0, REJEITADO: 2}
    saida.candidatos = sorted(por_chave.values(), key=lambda c: (
        ordem.get(c.classe.decisao, 1), -c.classe.pontos, -c.fusao, c.chave))
    return saida
