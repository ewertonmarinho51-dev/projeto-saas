"""
Seleção da cesta SEM consultar preços (pacote de engenharia 2.0, A4).

O seletor recebe uma projeção sem valores monetários: identificador
canônico, estrato comercial `h`, comprador `g`, posição técnica `r` (ordem
definida ANTES de ver o preço) e a máscara de fixadas (escolhas humanas e
reservas preservadas). Escolhe B com |B| = k = min(5, n), minimizando em
ordem lexicográfica:

1. L = Σ_h |D·x_h − k·t_h|   — desvio de composição por estrato;
2. P = Σ_g b_g(b_g − 1)/2     — pares do mesmo comprador;
3. R = Σ_{i∈B} r_i            — posições técnicas;
4. a lista ORDENADA de identificadores, por ponto de código (sem colação).

As fixadas contam em todos os totais e nunca saem. |F| ≥ 5 não adiciona
nem corta; n < 3 é insuficiência do caminho ordinário.

Solucionador: fluxo de custo mínimo (caminhos mínimos sucessivos com
Bellman-Ford, custos inteiros) na rede origem → estrato → comprador →
destino, com J = V·L + W·P + R, W = k(n−1)+1 e V = (k(k−1)/2+1)·W. O
escalar preserva as três primeiras prioridades e não elimina empates:
o desempate fixa o ótimo de J e tenta incluir cada ID em ordem ascendente,
mantendo-o só se ainda houver extensão completa com o mesmo ótimo. Nada de
épsilon flutuante. L, P, R e J são recalculados da lista final.

Nenhuma função aqui recebe preço: a prova de cegueira é a mesma lista com
preços rotacionados (ver o adaptador do contrato).
"""

from __future__ import annotations

from dataclasses import dataclass, field

VERSAO = "2026-12-17.selecao.1"
TETO = 5
MINIMO = 3


@dataclass(frozen=True)
class Candidato:
    id: str
    h: int
    g: int
    r: int


@dataclass
class Selecao:
    ids: list[str]
    L: int | None
    P: int | None
    R: int | None
    J: int | None
    k: int
    situacao: str = "selecionada"         # selecionada | insuficiente | completa_por_fixadas | inviavel
    consultas: int = 0
    motivos: list[str] = field(default_factory=list)

    def para_registro(self) -> dict:
        return {"versao": VERSAO, "ids": list(self.ids), "L": self.L, "P": self.P,
                "R": self.R, "J": self.J, "k": self.k, "situacao": self.situacao,
                "consultas_de_viabilidade": self.consultas, "motivos": list(self.motivos)}


def custos(escolhidos: list[Candidato], pesos: list[int], k: int) -> tuple[int, int, int]:
    """(L, P, R) calculados direto da lista — a conferência independente."""
    D = sum(pesos)
    x = [0] * len(pesos)
    b: dict[int, int] = {}
    for c in escolhidos:
        x[c.h] += 1
        b[c.g] = b.get(c.g, 0) + 1
    L = sum(abs(D * x[h] - k * pesos[h]) for h in range(len(pesos)))
    P = sum(v * (v - 1) // 2 for v in b.values())
    R = sum(c.r for c in escolhidos)
    return L, P, R


def _escalas(k: int, n: int) -> tuple[int, int]:
    W = k * (n - 1) + 1
    V = (k * (k - 1) // 2 + 1) * W
    return V, W


# ---------------------------------------------------------------------------
# Fluxo de custo mínimo
# ---------------------------------------------------------------------------
class _Rede:
    def __init__(self, nos: int) -> None:
        self.adj: list[list[int]] = [[] for _ in range(nos)]
        self.para: list[int] = []
        self.cap: list[int] = []
        self.custo: list[int] = []

    def arco(self, u: int, v: int, cap: int, custo: int) -> None:
        self.adj[u].append(len(self.para)); self.para.append(v)
        self.cap.append(cap); self.custo.append(custo)
        self.adj[v].append(len(self.para)); self.para.append(u)
        self.cap.append(0); self.custo.append(-custo)

    def fluxo(self, s: int, t: int, quanto: int) -> tuple[int, int]:
        """(fluxo enviado, custo) — caminhos mínimos sucessivos. Os custos
        de cada arco paralelo são convexos (crescentes), e o grafo inicial é
        acíclico: o resíduo nunca tem ciclo negativo."""
        total = custo_total = 0
        n = len(self.adj)
        while total < quanto:
            dist = [None] * n
            pai = [-1] * n
            dist[s] = 0
            for _ in range(n):
                mudou = False
                for u in range(n):
                    if dist[u] is None:
                        continue
                    for a in self.adj[u]:
                        if self.cap[a] > 0:
                            v = self.para[a]
                            nd = dist[u] + self.custo[a]
                            if dist[v] is None or nd < dist[v]:
                                dist[v] = nd; pai[v] = a; mudou = True
                if not mudou:
                    break
            if dist[t] is None:
                break
            v = t
            while v != s:
                a = pai[v]
                self.cap[a] -= 1; self.cap[a ^ 1] += 1
                v = self.para[a ^ 1]
            total += 1
            custo_total += dist[t]
        return total, custo_total


def _otimo(livres: list[Candidato], fixadas: list[Candidato], pesos: list[int],
           k: int, V: int, W: int) -> tuple[int, list[Candidato]] | None:
    """O menor J completando `fixadas` com `k − |fixadas|` livres; None se
    inviável. J devolvido é o da lista (recalculado), não o do fluxo."""
    abertas = k - len(fixadas)
    if abertas < 0:
        return None
    if abertas == 0:
        L, P, R = custos(fixadas, pesos, k)
        return V * L + W * P + R, []
    if len(livres) < abertas:
        return None
    D = sum(pesos)
    estratos = len(pesos)
    compradores = sorted({c.g for c in livres})
    idx_g = {g: i for i, g in enumerate(compradores)}
    x0 = [0] * estratos
    b0: dict[int, int] = {}
    for c in fixadas:
        x0[c.h] += 1
        b0[c.g] = b0.get(c.g, 0) + 1
    S, T = 0, 1
    base_h = 2
    base_g = base_h + estratos
    rede = _Rede(base_g + len(compradores))
    for h in range(estratos):
        livres_h = sum(1 for c in livres if c.h == h)
        for j in range(x0[h] + 1, x0[h] + min(abertas, livres_h) + 1):
            inc = V * (abs(D * j - k * pesos[h]) - abs(D * (j - 1) - k * pesos[h]))
            rede.arco(S, base_h + h, 1, inc)
    arcos_ref: list[tuple[int, Candidato]] = []
    for c in livres:
        arcos_ref.append((len(rede.para), c))
        rede.arco(base_h + c.h, base_g + idx_g[c.g], 1, c.r)
    for g in compradores:
        livres_g = sum(1 for c in livres if c.g == g)
        for j in range(b0.get(g, 0) + 1, b0.get(g, 0) + min(abertas, livres_g) + 1):
            rede.arco(base_g + idx_g[g], T, 1, W * (j - 1))
    enviado, _ = rede.fluxo(S, T, abertas)
    if enviado < abertas:
        return None
    escolhidas = [c for a, c in arcos_ref if rede.cap[a] == 0]
    L, P, R = custos(fixadas + escolhidas, pesos, k)
    return V * L + W * P + R, escolhidas


def selecionar(candidatos: list[Candidato], pesos: list[int], *,
               fixadas: frozenset[str] | set[str] = frozenset(),
               teto: int = TETO) -> Selecao:
    """A cesta B. `candidatos` é E (elegíveis, já sem recusadas e
    conflitantes); `fixadas` são os IDs preservados (contam uma vez)."""
    vistos: set[str] = set()
    E: list[Candidato] = []
    for c in candidatos:
        if c.id in vistos:
            continue
        vistos.add(c.id)
        E.append(c)
    n = len(E)
    F = [c for c in E if c.id in fixadas]
    if len(F) >= teto:
        return Selecao(sorted(c.id for c in F), *custos(F, pesos, len(F)), None,
                       k=len(F), situacao="completa_por_fixadas",
                       motivos=["fixadas já ocupam o teto — nada é acrescentado nem cortado"])
    if n < MINIMO:
        return Selecao(sorted(c.id for c in F), None, None, None, None, k=n,
                       situacao="insuficiente",
                       motivos=[f"{n} elegível(is): abaixo do mínimo de {MINIMO}"])
    if not pesos or sum(pesos) <= 0:
        return Selecao(sorted(c.id for c in F), None, None, None, None, k=0,
                       situacao="inviavel", motivos=["composição de estratos sem pesos"])
    k = min(teto, n)
    V, W = _escalas(k, n)
    livres = sorted((c for c in E if c.id not in fixadas), key=lambda c: c.id)
    consultas = 1
    melhor = _otimo(livres, F, pesos, k, V, W)
    if melhor is None:
        return Selecao(sorted(c.id for c in F), None, None, None, None, k=k,
                       situacao="inviavel", consultas=consultas,
                       motivos=["sem extensão viável das fixadas — revisão"])
    alvo = melhor[0]
    forcadas = list(F)
    disponiveis = list(livres)
    for c in list(livres):                  # ordem ascendente de ID
        if len(forcadas) == k:
            break
        disponiveis.remove(c)
        consultas += 1
        tentativa = _otimo(disponiveis, forcadas + [c], pesos, k, V, W)
        if tentativa is not None and tentativa[0] == alvo:
            forcadas.append(c)
        # senão, excluído definitivamente (não volta à disponibilidade)
    if len(forcadas) != k:
        return Selecao(sorted(c.id for c in F), None, None, None, None, k=k,
                       situacao="inviavel", consultas=consultas,
                       motivos=["desempate sem certificado de completude — revisão"])
    L, P, R = custos(forcadas, pesos, k)
    assert V * L + W * P + R == alvo
    return Selecao(sorted(c.id for c in forcadas), L, P, R, V * L + W * P + R, k=k,
                   consultas=consultas)


def por_enumeracao(candidatos: list[Candidato], pesos: list[int], *,
                   fixadas: frozenset[str] = frozenset(), teto: int = TETO
                   ) -> tuple[list[str], tuple[int, int, int]] | None:
    """Oráculo exaustivo para conjuntos PEQUENOS (comparador e provas).
    Nunca no fluxo: em n=50, k=5 são 2.118.760 combinações."""
    from itertools import combinations

    F = [c for c in candidatos if c.id in fixadas]
    livres = [c for c in candidatos if c.id not in fixadas]
    n = len(candidatos)
    if n < MINIMO or len(F) >= teto:
        return None
    k = min(teto, n)
    melhor = None
    for combo in combinations(livres, k - len(F)):
        escolha = F + list(combo)
        chave = (*custos(escolha, pesos, k), sorted(c.id for c in escolha))
        if melhor is None or chave < melhor:
            melhor = chave
    if melhor is None:
        return None
    return melhor[3], melhor[:3]
