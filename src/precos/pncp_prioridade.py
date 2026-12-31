"""
Itens cotados SEM preço furam a fila do importador do PNCP.

POR QUE EXISTE (27/12/2026)
---------------------------
Uma cotação de 383 itens terminou com 109 sem preço, e o importador seguia a
ordem do calendário: ~2,4 milhões de contratações na fila, ~48 dias de
trabalho. A busca por termo dos itens sem preço (0043) existia no indexador
antigo e parou com ele, em 13/11/2026. Medido no portal com cinco itens dos
109: perto de 1 em cada 4 pregões achados ainda tinha o que buscar — nunca
lido, ou lido antes de o resultado sair.

O QUE FAZ
---------
Uma pista a mais do serviço (`pncp_integral run`), numa thread:

1. lê as descrições dos itens sem preço, o mexido por último primeiro — a
   cotação em execução vem antes das antigas;
2. busca cada uma no portal do PNCP (texto livre, nacional, pregão com
   resultado) e guarda quando buscou em `precos_pncp_termos`;
3. põe na FRENTE da fila as contratações nunca lidas ou alteradas depois da
   última leitura. Quem lê e grava é a pista de contratações de sempre, com a
   mesma conferência — nada novo escreve preço.

O portal derruba conexões sob uso contínuo (27/12/2026: 38 de 46 chamadas
seguidas). Por isso o orçamento é próprio e lento, a falha volta em minutos,
e a pausa dele NÃO segura as leituras de itens e resultados, que passam por
outro limitador.

Sai daqui para o portal só o termo (três palavras e até dois números), nunca
o órgão, o processo ou quem cotou.
"""

from __future__ import annotations

import re
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from . import pncp_indice, pncp_nacional
from . import pncp_integral as pi

FONTE = "pncp_contratacao"
# menor = antes; `urgente` (dia novo, correção) é -1
PRIORIDADE_AGORA = -20           # item mexido há pouco: a cotação em execução
PRIORIDADE_ITEM = pi.PRIORIDADE_ITEM
JANELA_AGORA = timedelta(hours=2)
DIAS_ITENS = 30
RENOVAR_S = 60.0                 # de quanto em quanto relê os itens sem preço
REQ_POR_S = 0.3
MINIMO_ACHADAS = 10              # abaixo disto, a busca repete sem as medidas
MINIMO_A_LER = 10                # página toda lida: segue para a próxima
PAGINAS_MAX = 3
REBUSCA = timedelta(days=1)
FALHA_MIN, FALHA_MAX = timedelta(minutes=2), timedelta(hours=6)
TERMO_MIN, TERMO_MAX = 3, 120    # o CHECK da 0043
# modalidades da busca: pregão. Dispensa trazia nome de paciente na descrição
MODALIDADES = pncp_indice.MODALIDADES_PADRAO

_ELETRICA = re.compile(r"\b(\d{1,4})\s*\*?\s*(?:MM2|KA|KVA|V|W|A|CV|HP|POL)\b")
# medida e embalagem que o núcleo ainda deixa passar
_RUIDO = {"unidades", "folha", "pol", "polegada", "polegadas", "bivolt", "graus", "aba"}


def termo_de_busca(descricao: str) -> str:
    """
    O nome do item e a medida dele: "Joelho PVC, soldável, 90 graus, 85mm" →
    "joelho pvc soldavel 85". O número vai separado da unidade: "85 mm" achou
    1.099 pregões e "85mm", 642; sem a medida eram 4.401 (27/12/2026). Decimal
    quebrado fica de fora — cada edital o escreve de um jeito.
    """
    texto = str(descricao or "").replace("/", " / ").replace("*", " ")
    # código com letra na frente ("ca50", "s4") nomeia o produto; com o número
    # na frente ("85mm", "12m") é medida, tratada à parte
    palavras = [p for p in pncp_nacional.nucleo(texto, 8).split()
                if p[0].isalpha() and p not in _RUIDO][:3]
    if not palavras:
        return ""
    numeros = [n.removesuffix(".0") for _, n in pncp_indice.medidas(str(descricao))]
    if not numeros:
        numeros = _ELETRICA.findall(
            pncp_nacional._sem_acento(texto).upper())  # noqa: SLF001
    numeros = [n for n in dict.fromkeys(numeros) if n.isdigit()][:2]
    return " ".join([*palavras, *numeros])[:TERMO_MAX].strip()


def _sem_medida(termo: str) -> str:
    return " ".join(p for p in termo.split() if not p.isdigit())


@dataclass
class ItensSemPreco:
    """A pista. Tem a mesma forma de `pncp_integral.Servico` para o processo:
    `fontes`, `dono` e `rodar`."""

    fila: object
    armazem: object
    http: object
    campanha: str
    dono: str
    regulador: object | None = None
    ocioso_s: float = 30.0
    dormir: Callable[[float], None] = time.sleep
    relogio: Callable[[], float] = time.monotonic
    fontes: list = field(default_factory=lambda: ["itens_sem_preco"])
    _lidos_em: float = float("-inf")
    _termos: dict = field(default_factory=dict)      # termo -> prioridade, em ordem

    def _renovar(self) -> None:
        if self.relogio() - self._lidos_em < RENOVAR_S:
            return
        agora = pi._agora()                          # noqa: SLF001
        termos: dict[str, int] = {}
        for descricao, mexido_em in self.armazem.itens_sem_preco(DIAS_ITENS):
            termo = termo_de_busca(descricao)
            if len(termo) < TERMO_MIN:
                continue
            quando = pi._instante(mexido_em)         # noqa: SLF001
            recente = quando is not None and agora - quando <= JANELA_AGORA
            termos.setdefault(termo, PRIORIDADE_AGORA if recente else PRIORIDADE_ITEM)
        novos = [t for t in termos if t not in self._termos]
        if novos:
            self.armazem.registrar_termos(novos)
        self._termos, self._lidos_em = termos, self.relogio()

    def passo(self) -> int:
        """Busca UM termo. Devolve 1 se trabalhou, 0 se não havia o quê."""
        if not self.fila.liderar(self.dono, pi.LEASE_S):
            return 0
        if self.fila.controle().get("pausado"):
            return 0
        if self.regulador is not None and self.regulador.executores() <= 0:
            return 0                                 # pausa por banco ou disco
        self._renovar()
        vencidos = {t["nucleo"]: t for t in self.armazem.termos_vencidos(list(self._termos))}
        termo = next((t for t in self._termos if t in vencidos), None)
        if termo is None:
            return 0
        self._buscar(termo, vencidos[termo], self._termos[termo])
        return 1

    def _buscar(self, termo: str, registro: dict, prioridade: int) -> None:
        agora = pi._agora()                          # noqa: SLF001
        try:
            relato = self._procurar(termo, prioridade)
            amplo = _sem_medida(termo)
            if relato["achadas"] < MINIMO_ACHADAS and amplo != termo \
                    and len(amplo) >= TERMO_MIN:
                for chave, n in self._procurar(amplo, prioridade).items():
                    relato[chave] += n
        except (pi.FalhaTransitoria, pi.RecursoAusente) as erro:
            falhas = int(registro.get("falhas") or 0) + 1
            espera = min(FALHA_MAX, FALHA_MIN * 2 ** min(falhas - 1, 10))
            self.armazem.salvar_termo(termo, falhas=falhas, erro=str(erro)[:200],
                                      proxima_busca=(agora + espera).isoformat())
            pi._log({"evento": "item_sem_preco", "termo": termo,  # noqa: SLF001
                     "erro": str(erro)[:200], "falhas": falhas})
            return
        self.armazem.salvar_termo(termo, falhas=0, erro="", buscado_em=agora.isoformat(),
                                  proxima_busca=(agora + REBUSCA).isoformat(),
                                  contratacoes=relato["achadas"])
        pi._log({"evento": "item_sem_preco", "termo": termo,      # noqa: SLF001
                 "prioridade": prioridade, **relato})

    def _procurar(self, termo: str, prioridade: int) -> dict:
        """As mais recentes primeiro; página já toda importada leva à próxima.
        Cada página entra na fila antes de pedir a outra: a queda no meio não
        perde o que já veio."""
        relato = {"achadas": 0, "novas": 0, "adiantadas": 0, "ja_lidas": 0}
        for pagina in range(1, PAGINAS_MAX + 1):
            try:
                achadas, cheia = self._achadas(termo, pagina)
            except pi.FalhaTransitoria:
                if pagina == 1:
                    raise
                break
            for chave, n in self._enfileirar(achadas, prioridade).items():
                relato[chave] += n
            if not cheia or relato["achadas"] - relato["ja_lidas"] >= MINIMO_A_LER:
                break
        return relato

    def _achadas(self, termo: str, pagina: int) -> tuple[dict[str, dict], bool]:
        """(controle → resultado da busca, a página veio cheia?) — sem o que o
        Compras.gov já traz em lote."""
        desde = date.today() - timedelta(days=pncp_indice.TERMO_PUBLICACAO_DIAS)
        parametros = pncp_nacional.parametros_da_busca(termo, modalidades=MODALIDADES)
        parametros["pagina"] = pagina
        dados = self.http.json(f"{pncp_nacional.BUSCA}?{urllib.parse.urlencode(parametros)}")
        if not isinstance(dados, dict) or not isinstance(dados.get("items"), list):
            raise pi.FalhaTransitoria("a busca do PNCP mudou de formato")
        saida = {}
        for hit in dados["items"]:
            controle = pncp_nacional.controle_aceito(hit, modalidades=MODALIDADES, desde=desde)
            if controle and str(hit.get("usuario_nome") or "") != pi.PLATAFORMA:
                saida.setdefault(controle, hit)
        return saida, len(dados["items"]) >= pncp_nacional.PAGINA_BUSCA

    def _enfileirar(self, achadas: dict[str, dict], prioridade: int) -> dict:
        relato = {"achadas": len(achadas), "novas": 0, "adiantadas": 0, "ja_lidas": 0}
        if not achadas:
            return relato
        lidas = self.fila.lidas(self.campanha, FONTE, list(achadas))
        faltam = []
        for controle, hit in achadas.items():
            alterada = pi._instante(hit.get("data_atualizacao_pncp"), pi.BRASILIA)  # noqa: SLF001
            if controle in lidas and not (
                    alterada and pi._mudou_depois(alterada, lidas[controle])):      # noqa: SLF001
                relato["ja_lidas"] += 1
            else:
                faltam.append(controle)
        if not faltam:
            return relato
        relato["novas"] = self.fila.criar([
            {"campanha": self.campanha, "fonte": FONTE, "particao": c, "faixa": "urgente",
             "prioridade": prioridade,
             "checkpoint": {"cabecalho": pncp_indice.resumo_da_contratacao(
                 pncp_nacional.contratacao_do_resultado(achadas[c]))}} for c in faltam])
        relato["adiantadas"] = self.fila.adiantar(self.campanha, FONTE, faltam, prioridade)
        return relato

    def rodar(self, *, uma_vez: bool = False) -> None:
        while True:
            try:
                feito = self.passo()
            except Exception as erro:  # noqa: BLE001 — banco fora do ar: a pista não morre
                pi._log({"evento": "pista", "fontes": self.fontes,                  # noqa: SLF001
                         "erro": f"{type(erro).__name__}: {str(erro)[:300]}"})
                feito = 0
            if uma_vez:
                return
            if not feito:
                self.dormir(self.ocioso_s)


def montar(fila, armazem, *, campanha: str, dono: str, regulador=None) -> ItensSemPreco:
    """Limitador PRÓPRIO: a conexão que a busca derruba não faz a pista das
    contratações (mesmo host) esperar."""
    return ItensSemPreco(fila=fila, armazem=armazem, campanha=campanha, dono=dono,
                         regulador=regulador,
                         http=pi.ClienteHttp(pi.Limitador(REQ_POR_S)))


__all__ = ["ItensSemPreco", "montar", "termo_de_busca", "PRIORIDADE_ITEM", "PRIORIDADE_AGORA"]
