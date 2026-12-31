"""
Importação nacional contínua para o índice do PNCP (0042), com fila durável
(0045): partições de trabalho com lease, um líder por vez, limitador global
de requisições e checkpoint — a carga sobrevive a queda, reinício e pausa, e
não depende de sessão nenhuma.

FONTES (`precos_pncp_tarefas.fonte`)
  * ``comprasgov_lote`` — um DIA de resultados das contratações conduzidas
    no Compras.gov, pela API de Dados Abertos
    (``3_consultarResultadoItensContratacoes_PNCP_14133``): ~11 mil resultados
    por dia em ~23 páginas, contra uma chamada por item no PNCP. Medido em
    13/11/2026: 27 UFs, mas SÓ quem conduz no Compras.gov — Careaçu/MG, Dom
    Pedro/MA e Santa Helena de Goiás/GO (outras plataformas) não aparecem. É
    a fatia que o coletor antigo excluía (`fora_do_piloto`);
  * ``pncp_descoberta`` / ``pncp_contratacao`` — o restante dos publicadores,
    item a item no PNCP (próximo incremento; a fila já os comporta).

Cada linha passa pela MESMA conferência do índice
(`pncp_indice.linha_do_resultado`): só item homologado, sem julgamento por
desconto, sem pessoa física, total coerente. Mesma chave
(`controle#item#sequencial`) que o coletor do PNCP — a mesma compra vista
pelos dois caminhos conta uma vez.

Este módulo não decide preço nem cesta: só alimenta o índice.
"""
from __future__ import annotations

import argparse
import collections
import http.client
import json
import os
import shutil
import signal
import socket
import ssl
import threading
import time
import urllib.parse
import uuid
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from datetime import date, datetime, timedelta, timezone
from typing import Callable, Iterable, Protocol

from . import pncp_indice

VERSAO = "2026-12-27.pncp-integral.9"
FONTES = ("comprasgov_lote", "pncp_descoberta", "pncp_contratacao")
ESTADOS_FINAIS = ("pendente", "concluida", "parcial", "falha", "quarentena")
DADOS_ABERTOS = "https://dadosabertos.compras.gov.br/modulo-contratacoes"
PAGINA_LOTE = 500
LEASE_S = 600
CONFIRMACOES_RECUSADAS = [0]
TENTATIVAS_MAX = 6
PLATAFORMA = "Compras.gov.br"
# janela útil da cotação (IN 65/2021, art. 5º, II): o último ano vem primeiro
DIAS_RECENTES = 365


# ---------------------------------------------------------------------------
# Rede: limitador global e respostas distinguíveis
# ---------------------------------------------------------------------------
class FalhaTransitoria(Exception):
    """Timeout, 429, 5xx, JSON inválido: tentar de novo mais tarde."""

    def __init__(self, motivo: str, espera_s: float = 0.0, *, status: int = 0) -> None:
        super().__init__(motivo)
        self.espera_s = espera_s
        self.status = status

    @property
    def recusa_definitiva(self) -> bool:
        """4xx que não é 408/429: o pedido em si é inválido para a fonte —
        repetir igual dá a mesma resposta (03/12/2026: o mesmo 400 travava o
        dia 2026-08-06 por 7 tentativas)."""
        return 400 <= self.status < 500 and self.status not in (404, 408, 410, 429)


class RecursoAusente(FalhaTransitoria):
    """404/410 da fonte. Continua transitória para quem não sabe tratar; a
    tarefa da contratação pergunta à API de consulta o que houve."""

    def __init__(self, mensagem: str, *, status: int, corpo: bytes = b"") -> None:
        super().__init__(mensagem, status=status)
        self.corpo = corpo or b""


EXCLUIDA_NO_PNCP = "contratação excluída no PNCP (API de consulta: HTTP 410)"


class RespostaParcial(Exception):
    """A fonte entregou menos do que declarou: nunca vira 'concluída'."""


# quem observa cada falha HTTP por motivo ("429", "503", "rede"…): o regulador
OBSERVADORES_DE_HTTP: list[Callable[[str, str], None]] = []   # (motivo, host)


class Limitador:
    """
    Um orçamento por host para TODO o processo: intervalo mínimo entre
    chamadas e pausa obrigatória quando a fonte pede (`Retry-After`). O
    intervalo de CADA host dobra a cada 429/5xx dele e volta devagar com
    sucesso — o 429 do PNCP não freia o Dados Abertos (medido em produção,
    14/11/2026: o PNCP recusava a 1 req/s, o Dados Abertos não).
    """

    def __init__(self, req_por_s: float = 1.0, relogio=time.monotonic,
                 dormir=time.sleep) -> None:
        self.base = 1.0 / max(0.05, req_por_s)
        self._base_host: dict[str, float] = {}
        self._intervalo: dict[str, float] = {}
        self._proxima: dict[str, float] = {}
        self._trava = threading.Lock()
        self._relogio, self._dormir = relogio, dormir

    def intervalo(self, host: str) -> float:
        base = self._base_host.get(host, self.base)
        return max(base, self._intervalo.get(host, base))

    def definir_ritmo(self, host: str, req_por_s: float) -> None:
        """Orçamento próprio do host (o Compras.gov aceita mais que o PNCP)."""
        with self._trava:
            self._base_host[host] = 1.0 / max(0.05, float(req_por_s))

    def aguardar(self, host: str) -> float:
        """Espera a vez do host; devolve quanto dormiu (métrica)."""
        with self._trava:
            agora = self._relogio()
            vez = max(agora, self._proxima.get(host, 0.0))
            self._proxima[host] = vez + self.intervalo(host)
        if vez > agora:
            self._dormir(vez - agora)
            return vez - agora
        return 0.0

    # 29/11/2026, produção: o intervalo dobrava até 60 s e voltava só 10% por
    # sucesso — depois de uma rajada de 429 a pista do PNCP levava mais de
    # meia hora para sair de 1 chamada/min (contratações passavam do lease).
    # O que o servidor pede vem no Retry-After (`_proxima`, obedecido à
    # parte); o intervalo próprio é só cautela: teto de 15 s.
    # 03/12/2026, produção: voltando à METADE a cada sucesso, o Compras.gov
    # oscilava entre 429 e o ritmo cheio — dias com espera do limitador 3 a 6
    # vezes maior que o tempo de requisição. Volta 20% por sucesso: de 15 s
    # ao ritmo base em ~15 chamadas, sem martelar a fonte que acabou de recusar.
    INTERVALO_MAXIMO_S = 15.0
    RECUPERACAO_POR_SUCESSO = 0.8

    def respeitar(self, host: str, espera_s: float) -> None:
        with self._trava:
            self._proxima[host] = max(self._proxima.get(host, 0.0),
                                      self._relogio() + espera_s)
            self._intervalo[host] = min(self.intervalo(host) * 2, self.INTERVALO_MAXIMO_S)

    def sucesso(self, host: str) -> None:
        with self._trava:
            self._intervalo[host] = max(self._base_host.get(host, self.base),
                                        self.intervalo(host) * self.RECUPERACAO_POR_SUCESSO)


# Conexão persistente (03/12/2026, `scripts/perfil_importador.py`): o
# `urlopen` montava um contexto TLS (~28 ms de CPU, lendo a cadeia de
# certificados) e apertava a mão a CADA chamada — 40,6 ms de CPU por chamada,
# contra 6,3 ms reaproveitando a conexão e 0,32 ms para transformar, validar e
# serializar um preço. No VPS de 1 vCPU, a ~7 chamadas/s, era o TLS que
# saturava a CPU e fazia o regulador cortar. Agora: UM contexto TLS por
# processo e uma conexão viva por thread e por host (`http.client` não é
# seguro entre threads; cada executor tem a sua).
CABECALHOS_HTTP = {"Accept": "application/json", "User-Agent": "GovConect-indexador/1"}
REDIRECIONAMENTOS_MAX = 3
_TLS: list = []
_CONEXOES = threading.local()


def _contexto_tls() -> ssl.SSLContext:
    if not _TLS:
        _TLS.append(ssl.create_default_context())
    return _TLS[0]


def _conexao(esquema: str, host: str, timeout: float):
    pool = getattr(_CONEXOES, "pool", None)
    if pool is None:
        pool = _CONEXOES.pool = {}
    chave = (esquema, host)
    conexao = pool.get(chave)
    if conexao is None:
        if esquema == "https":
            conexao = http.client.HTTPSConnection(host, timeout=timeout, context=_contexto_tls())
        else:
            conexao = http.client.HTTPConnection(host, timeout=timeout)
        pool[chave] = conexao
        ABERTURAS_DE_CONEXAO[0] += 1
    return chave, conexao


def _fechar_conexao(chave) -> None:
    conexao = (getattr(_CONEXOES, "pool", None) or {}).pop(chave, None)
    if conexao is not None:
        conexao.close()


ABERTURAS_DE_CONEXAO = [0]   # conexões abertas pelo processo (medida e prova)


def _uma_ida(url: str, timeout: float) -> tuple[int, dict, bytes]:
    partes = urllib.parse.urlsplit(url)
    caminho = (partes.path or "/") + (f"?{partes.query}" if partes.query else "")
    for tentativa in (0, 1):
        chave, conexao = _conexao(partes.scheme, partes.netloc, timeout)
        reaproveitada = conexao.sock is not None
        try:
            conexao.request("GET", caminho, headers=CABECALHOS_HTTP)
            resposta = conexao.getresponse()
            corpo = resposta.read()
        except (http.client.RemoteDisconnected, ConnectionError,   # reset, aborted, pipe
                http.client.CannotSendRequest, http.client.ResponseNotReady) as erro:
            _fechar_conexao(chave)
            # a conexão viva que o servidor já fechou: GET é idempotente,
            # tenta UMA vez numa conexão nova antes de chamar de falha de rede
            if reaproveitada and tentativa == 0:
                continue
            raise FalhaTransitoria(f"rede: {type(erro).__name__}") from None
        except (OSError, http.client.HTTPException) as erro:   # timeout, DNS, TLS
            _fechar_conexao(chave)
            raise FalhaTransitoria(f"rede: {type(erro).__name__}") from None
        if resposta.will_close:
            _fechar_conexao(chave)
        return resposta.status, dict(resposta.getheaders()), corpo
    raise FalhaTransitoria("rede: conexao")   # inalcançável; o laço sempre devolve


def _abrir(url: str, timeout: float = 90.0) -> tuple[int, dict, bytes]:
    for _ in range(REDIRECIONAMENTOS_MAX + 1):
        status, cabecalhos, corpo = _uma_ida(url, timeout)
        destino = next((v for k, v in cabecalhos.items() if k.lower() == "location"), None)
        if status in (301, 302, 303, 307, 308) and destino:
            url = urllib.parse.urljoin(url, destino)
            continue
        return status, cabecalhos, corpo
    return status, cabecalhos, corpo


# 429/5xx/rede: o cliente tenta de novo, respeitando o Retry-After do host,
# antes de devolver a falha à tarefa — medido em 14/11/2026: sem isso uma
# contratação grande do PNCP nunca terminava (um 429 perdia tudo).
TENTATIVAS_HTTP = 3


class ClienteHttp:
    """
    Uma pista de trabalho (Compras.gov OU PNCP) — o limitador é por host e
    compartilhado; os contadores são desta pista. Mede separadamente a
    espera imposta pelo limitador e o tempo da requisição em si.
    """

    def __init__(self, limitador: Limitador, abrir: Callable = _abrir) -> None:
        self.limitador, self._abrir = limitador, abrir
        self.chamadas = 0
        self.falhas: dict[str, int] = {}
        self.espera_s = 0.0
        self.requisicao_s = 0.0

    def medida(self) -> tuple[int, float, float]:
        return self.chamadas, self.espera_s, self.requisicao_s

    def _falhou(self, motivo: str, host: str = "") -> None:
        self.falhas[motivo] = self.falhas.get(motivo, 0) + 1
        for observar in OBSERVADORES_DE_HTTP:
            observar(motivo, host)

    def json(self, url: str):
        host = urllib.parse.urlsplit(url).netloc
        erro: FalhaTransitoria | None = None
        for _ in range(TENTATIVAS_HTTP):
            self.espera_s += self.limitador.aguardar(host) or 0.0
            self.chamadas += 1
            inicio = time.monotonic()
            try:
                status, cabecalhos, corpo = self._abrir(url)
            except FalhaTransitoria as e:
                self.requisicao_s += time.monotonic() - inicio
                self._falhou("rede", host)
                self.limitador.respeitar(host, 5.0)
                erro = e
                continue
            self.requisicao_s += time.monotonic() - inicio
            if status == 429 or status >= 500:
                espera = _retry_after(cabecalhos) or (30.0 if status == 429 else 10.0)
                self.limitador.respeitar(host, espera)
                self._falhou(str(status), host)
                erro = FalhaTransitoria(f"http {status}", espera, status=status)
                continue
            if status == 204:
                self.limitador.sucesso(host)
                return None
            if status in (404, 410):
                # ausente NÃO é "excluída": quem decide é a pergunta à API de
                # consulta (`PncpItemAItem.situacao`), não o código de resposta
                self._falhou(str(status), host)
                raise RecursoAusente(f"http {status}", status=status, corpo=corpo)
            if status != 200:
                self._falhou(str(status), host)
                # o corpo vai junto (cortado): 01/12/2026, o Compras.gov deu
                # 400 intermitente e a tarefa só guardava "http 400"
                trecho = (corpo or b"")[:160].decode("utf-8", "replace").replace("\n", " ")
                raise FalhaTransitoria(f"http {status}: {trecho}" if trecho else f"http {status}",
                                       status=status)
            try:
                dados = json.loads(corpo.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                self._falhou("json", host)
                raise FalhaTransitoria("json inválido") from None
            self.limitador.sucesso(host)
            return dados
        raise erro  # type: ignore[misc]


def _retry_after(cabecalhos: dict) -> float:
    for chave, valor in cabecalhos.items():
        if chave.lower() == "retry-after":
            try:
                return max(0.0, float(valor))
            except (TypeError, ValueError):
                return 60.0
    return 0.0


# ---------------------------------------------------------------------------
# Compras.gov em lote
# ---------------------------------------------------------------------------
def _url(rota: str, **params) -> str:
    return f"{DADOS_ABERTOS}/{rota}?{urllib.parse.urlencode(params)}"


def _pagina_valida(dados) -> tuple[list, int]:
    if not isinstance(dados, dict) or not isinstance(dados.get("resultado"), list):
        raise FalhaTransitoria("formato inesperado")
    return dados["resultado"], int(dados.get("totalRegistros") or 0)


def _chave_lote(r: dict) -> tuple:
    return (r.get("idContratacaoPNCP"), r.get("numeroItemPncp"), r.get("sequencialResultado"))


# Releituras do dia quando a paginação devolve menos únicas que o total
# declarado — medido em produção (14/11/2026): 9.599 de 9.695 no servidor,
# 9.695 de 9.695 na mesma hora fora dele. A paginação da fonte é instável;
# outra passada completa a união.
PASSADAS_DO_DIA = 3
# cabeçalhos e itens guardados entre tarefas (releitura do mesmo dia e dias
# vizinhos reaproveitam); só os campos que a conversão lê, com teto — o
# contêiner tem 256 MB
CACHE_COMPRAS = 3000
_CAMPOS_CONTRATACAO = ("numeroControlePNCP", "modalidadeIdPncp", "modalidadeNome",
                       "anoCompraPncp", "sequencialCompraPncp", "numeroCompra", "processo",
                       "srp", "dataAtualizacaoPncp", "dataPublicacaoPncp",
                       "situacaoCompraNomePncp", "orgaoEntidadeCnpj",
                       "orgaoEntidadeRazaoSocial", "orgaoEntidadeEsferaId",
                       "orgaoEntidadePoderId", "unidadeOrgaoUfSigla",
                       "unidadeOrgaoMunicipioNome", "unidadeOrgaoCodigoIbge",
                       "unidadeOrgaoNomeUnidade")
_CAMPOS_ITEM = ("numeroItemPncp", "descricaodetalhada", "descricaoResumida", "unidadeMedida",
                "quantidade", "materialOuServico", "codItemCatalogo",
                "criterioJulgamentoNome", "situacaoCompraItem", "situacaoCompraItemNome",
                "valorUnitarioEstimado")


def _guardar(cache: dict, chave: str, valor) -> None:
    if len(cache) >= CACHE_COMPRAS:
        cache.pop(next(iter(cache)))
    cache[chave] = valor


class ComprasGovLote:
    def __init__(self, http: ClienteHttp) -> None:
        self.http = http
        self._contratacoes: dict[str, dict] = {}
        self._itens: dict[str, dict[int, dict]] = {}

    def _pagina(self, dia: date, pagina: int) -> tuple[list[dict], int, int]:
        dados = self.http.json(_url(
            "3_consultarResultadoItensContratacoes_PNCP_14133", pagina=pagina,
            tamanhoPagina=PAGINA_LOTE, dataResultadoPncpInicial=dia.isoformat(),
            dataResultadoPncpFinal=dia.isoformat()))
        resultado, declarado = _pagina_valida(dados)
        return resultado, declarado, int(dados.get("paginasRestantes") or 0)

    def resultados_do_dia(self, dia: date) -> tuple[list[dict], int, int]:
        """
        (resultados únicos, total declarado, linhas recebidas). Lê TODAS as
        páginas que o total declarado implica — página vazia no meio não
        encerra a leitura (medido em 14/11/2026: em produção a leitura parava
        na 1ª vazia e 13/11/2025 vinha com 11.329 de 12.811) — e relê só as
        páginas curtas, até `PASSADAS_DO_DIA`. Linha repetida pela própria
        fonte (145 idênticas em 13/11/2025) não é falta: `recebidas` conta
        linhas, os únicos vêm à parte. Quem chama grava o que veio.
        """
        primeira, declarado, restantes = self._pagina(dia, 1)
        n = 1 + restantes if primeira else max(1, -(-declarado // PAGINA_LOTE))
        paginas = {1: primeira}
        for p in range(2, n + 1):
            paginas[p] = self._pagina(dia, p)[0]
        # o tamanho de página que a fonte pratica (pode cortar o pedido)
        tamanho = max([len(paginas[p]) for p in paginas if p < n] or [declarado])

        def esperado(p: int) -> int:
            return tamanho if p < n else max(0, declarado - tamanho * (n - 1))
        for _ in range(PASSADAS_DO_DIA - 1):
            curtas = [p for p in paginas if len(paginas[p]) < esperado(p)]
            if not curtas:
                break
            for p in curtas:
                nova = self._pagina(dia, p)[0]
                if len(nova) > len(paginas[p]):
                    paginas[p] = nova
        linhas = [r for p in sorted(paginas) for r in paginas[p]]
        unicas: dict[tuple, dict] = {}
        for r in linhas:
            unicas.setdefault(_chave_lote(r), r)
        return list(unicas.values()), declarado, len(linhas)

    def contratacao(self, id_compra: str) -> dict:
        if id_compra not in self._contratacoes:
            dados = self.http.json(_url("1.1_consultarContratacoes_PNCP_14133_Id",
                                        tipo="idCompra", codigo=id_compra))
            bruto = dados.get("resultado") if isinstance(dados, dict) else None
            resultado = bruto if isinstance(bruto, list) else [bruto]
            if not resultado or not isinstance(resultado[0], dict):
                raise RespostaParcial(f"cabecalho: contratação {id_compra} ausente na fonte")
            _guardar(self._contratacoes, id_compra,
                     {k: resultado[0].get(k) for k in _CAMPOS_CONTRATACAO})
        return self._contratacoes[id_compra]

    def itens(self, id_compra: str) -> dict[int, dict]:
        if id_compra not in self._itens:
            dados = self.http.json(_url("2.1_consultarItensContratacoes_PNCP_14133_Id",
                                        tipo="idCompra", codigo=id_compra))
            resultado, total = _pagina_valida(dados)
            if len(resultado) < total:
                raise RespostaParcial(f"itens: {len(resultado)} de {total} itens de {id_compra}")
            _guardar(self._itens, id_compra,
                     {int(i.get("numeroItemPncp") or 0): {k: i.get(k) for k in _CAMPOS_ITEM}
                      for i in resultado})
        return self._itens[id_compra]


def no_formato_do_pncp(contratacao: dict, item: dict, resultado: dict
                       ) -> tuple[dict, dict, dict]:
    """
    As três peças no formato que `pncp_indice.linha_do_resultado` lê — a
    mesma conferência do coletor do PNCP, sem caminho paralelo.
    """
    contr = {
        "numeroControlePNCP": contratacao.get("numeroControlePNCP"),
        "linkSistemaOrigem": None,
        "modalidadeId": contratacao.get("modalidadeIdPncp"),
        "modalidadeNome": contratacao.get("modalidadeNome"),
        "usuarioNome": PLATAFORMA,
        "anoCompra": contratacao.get("anoCompraPncp"),
        "sequencialCompra": contratacao.get("sequencialCompraPncp"),
        "numeroCompra": contratacao.get("numeroCompra"),
        "processo": contratacao.get("processo"),
        "srp": contratacao.get("srp"),
        "dataAtualizacaoGlobal": contratacao.get("dataAtualizacaoPncp"),
        "dataPublicacaoPncp": contratacao.get("dataPublicacaoPncp"),
        "situacaoCompraNome": contratacao.get("situacaoCompraNomePncp"),
        "orgaoEntidade": {"cnpj": contratacao.get("orgaoEntidadeCnpj"),
                          "razaoSocial": contratacao.get("orgaoEntidadeRazaoSocial"),
                          "esferaId": contratacao.get("orgaoEntidadeEsferaId"),
                          "poderId": contratacao.get("orgaoEntidadePoderId")},
        "unidadeOrgao": {"ufSigla": contratacao.get("unidadeOrgaoUfSigla"),
                         "municipioNome": contratacao.get("unidadeOrgaoMunicipioNome"),
                         "codigoIbge": contratacao.get("unidadeOrgaoCodigoIbge"),
                         "nomeUnidade": contratacao.get("unidadeOrgaoNomeUnidade")},
    }
    try:
        situacao = int(item.get("situacaoCompraItem"))
    except (TypeError, ValueError):
        situacao = None
    it = {
        "numeroItem": item.get("numeroItemPncp"),
        "descricao": item.get("descricaodetalhada") or item.get("descricaoResumida"),
        "unidadeMedida": item.get("unidadeMedida"),
        "quantidade": item.get("quantidade"),
        "materialOuServico": item.get("materialOuServico"),
        "catalogoCodigoItem": item.get("codItemCatalogo"),
        "criterioJulgamentoNome": item.get("criterioJulgamentoNome"),
        "situacaoCompraItem": situacao,
        "situacaoCompraItemNome": item.get("situacaoCompraItemNome"),
        "valorUnitarioEstimado": item.get("valorUnitarioEstimado"),
    }
    res = {
        "numeroItem": resultado.get("numeroItemPncp"),
        "sequencialResultado": resultado.get("sequencialResultado"),
        "niFornecedor": resultado.get("niFornecedor"),
        "tipoPessoa": resultado.get("tipoPessoa"),
        "nomeRazaoSocialFornecedor": resultado.get("nomeRazaoSocialFornecedor"),
        "quantidadeHomologada": resultado.get("quantidadeHomologada"),
        "valorUnitarioHomologado": resultado.get("valorUnitarioHomologado"),
        "valorTotalHomologado": resultado.get("valorTotalHomologado"),
        "percentualDesconto": resultado.get("percentualDesconto"),
        "situacaoCompraItemResultadoId": resultado.get("situacaoCompraItemResultadoId"),
        "situacaoCompraItemResultadoNome": resultado.get("situacaoCompraItemResultadoNome"),
        "dataResultado": resultado.get("dataResultadoPncp"),
        "dataCancelamento": resultado.get("dataCancelamentoPncp"),
        "moedaEstrangeira": resultado.get("moedaEstrangeiraId"),
        "porteFornecedorNome": resultado.get("porteFornecedorNome"),
    }
    return contr, it, res


@dataclass
class Totais:
    """
    O que UMA tarefa leu e fez, gravado em `precos_pncp_tarefas.totais` — a
    métrica persistente da carga. `recebidos` é o que a fonte entregou;
    `resultados`, os únicos; cada recusa tem o seu motivo; `gravadas` se
    divide em `inseridas` (linha nova no índice), `atualizadas` (mesma
    chave, conteúdo novo — correção) e `inalteradas` (já estava igual).
    Os tempos separam a espera do limitador, a requisição, a transformação,
    a validação e a gravação: o gargalo se lê aqui, não se supõe.
    """

    resultados: int = 0
    gravadas: int = 0
    recusadas: dict = field(default_factory=dict)
    contratacoes: int = 0
    chamadas: int = 0
    recebidos: int = 0
    declarados: int = 0
    faltantes: int = 0
    inseridas: int = 0
    atualizadas: int = 0
    inalteradas: int = 0
    invalidadas: int = 0
    falhas_gravacao: int = 0
    puladas_por_retomada: int = 0
    repetidas_na_fonte: int = 0
    # v7: compra do dia cujos resultados JÁ estão todos vigentes no índice
    # (trazidos pela pista do PNCP, mesma chave): não pede cabeçalho nem itens
    ja_no_indice: int = 0
    compras_ja_no_indice: int = 0
    tempos: dict = field(default_factory=lambda: {
        "espera_s": 0.0, "requisicao_s": 0.0, "transformacao_s": 0.0,
        "validacao_s": 0.0, "gravacao_s": 0.0})
    # compra que ficou de fora e por quê (diagnóstico; teto em `registro`)
    compras_faltantes: dict = field(default_factory=dict)
    # as linhas do dia dessas compras, para a recuperação dirigida (não vão
    # para `totais`: vão para o checkpoint, ver `executar`)
    recuperar: dict = field(default_factory=dict)
    recuperadas: int = 0
    # 0060: cada registro recusado do Compras.gov, com motivo, vai para
    # `precos_pncp_recusas` junto com a gravação (`gravar`); falha ao
    # registrar nunca é calada: conta em `falhas_registro_recusa`
    tarefa_id: int | None = None
    recusas_pendentes: list = field(default_factory=list)
    recusas_registradas: int = 0
    falhas_registro_recusa: int = 0
    recusas_descartadas: int = 0

    def recusar(self, motivo: str, n: int = 1) -> None:
        self.recusadas[motivo] = self.recusadas.get(motivo, 0) + n

    def recusar_registro(self, motivo: str, r: dict, detalhe: str = "") -> None:
        """Conta a recusa E guarda o registro, para a justificativa individual."""
        self.recusar(motivo)
        self._guardar_recusa(motivo, r, detalhe)

    def _guardar_recusa(self, motivo: str, r: dict, detalhe: str) -> None:
        if len(self.recusas_pendentes) >= RECUSAS_PENDENTES_MAX:
            self.recusas_descartadas += 1     # aparece nos totais; nunca some calado
            return
        item = r.get("numeroItemPncp")
        try:
            numero_item = int(item) if item not in (None, "") else None
        except (TypeError, ValueError):
            numero_item = None
        self.recusas_pendentes.append({
            "fonte": "comprasgov_lote",
            "registro": (f"{r.get('idCompraItem') or r.get('idCompra') or '?'}"
                         f":{r.get('sequencialResultado') or 1}")[:120],
            "numero_controle": str(r.get("idContratacaoPNCP") or "")[:80],
            "numero_item": numero_item, "motivo": str(motivo)[:80],
            "detalhe": str(detalhe or "")[:300], "tarefa_id": self.tarefa_id,
            "versao_coletor": VERSAO})

    def faltou(self, id_compra: str, motivo: str, linhas: list[dict]) -> None:
        """A compra não pôde ser lida agora: conta como falta, guarda o motivo
        e as linhas do dia (sem dado de pessoa física) para tentar de novo só
        ela — não o dia inteiro."""
        recusa = MOTIVO_FALTA.get(motivo.split(":")[0], "contratacao_incompleta_na_fonte")
        self.recusar(recusa, len(linhas))
        for r in linhas:
            self._guardar_recusa(recusa, r, motivo)
        self.faltantes += len(linhas)
        self.compras_faltantes[id_compra] = motivo[:160]
        self.recuperar[id_compra] = [_linha_para_recuperar(r) for r in linhas]

    def rede(self, http: "ClienteHttp", antes: tuple[int, float, float]) -> None:
        chamadas, espera, requisicao = http.medida()
        self.chamadas += chamadas - antes[0]
        self.tempos["espera_s"] += espera - antes[1]
        self.tempos["requisicao_s"] += requisicao - antes[2]

    def registro(self) -> dict:
        return {"resultados": self.resultados, "gravadas": self.gravadas,
                "recusadas": self.recusadas, "contratacoes": self.contratacoes,
                "chamadas": self.chamadas, "recebidos": self.recebidos,
                "declarados": self.declarados, "faltantes": self.faltantes,
                "inseridas": self.inseridas, "atualizadas": self.atualizadas,
                "inalteradas": self.inalteradas, "invalidadas": self.invalidadas,
                "falhas_gravacao": self.falhas_gravacao,
                "puladas_por_retomada": self.puladas_por_retomada,
                "ja_no_indice": self.ja_no_indice,
                "compras_ja_no_indice": self.compras_ja_no_indice,
                "repetidas_na_fonte": self.repetidas_na_fonte,
                # os quatro números da completude, com o nome que a operação usa
                "esperados": self.declarados, "validados": self.gravadas,
                "cobertura": (round(1 - self.faltantes / self.declarados, 4)
                              if self.declarados else None),
                # três medidas que NÃO se confundem (03/12/2026): das compras do
                # dia, quantas foram lidas; dos resultados de item declarados,
                # quantos foram lidos; e, deles, quantos viraram preço válido
                **self.coberturas(),
                "recuperadas": self.recuperadas,
                "compras_faltantes": dict(list(self.compras_faltantes.items())[:50]),
                "recusas_registradas": self.recusas_registradas,
                "falhas_registro_recusa": self.falhas_registro_recusa,
                "recusas_descartadas": self.recusas_descartadas,
                "tempos": {k: round(v, 3) for k, v in self.tempos.items()}}

    def coberturas(self) -> dict:
        lidos = max(0, self.declarados - self.faltantes)
        return {
            "cobertura_compras": (round(1 - len(self.compras_faltantes) / self.contratacoes, 4)
                                  if self.contratacoes else None),
            "cobertura_itens": (round(lidos / self.declarados, 4)
                                if self.declarados else None),
            "precos_validos": self.gravadas,
            "taxa_validos": round(self.gravadas / lidos, 4) if lidos else None}


# motivo da falta (prefixo do erro) -> motivo da recusa nos totais
MOTIVO_FALTA = {"cabecalho": "contratacao_incompleta_na_fonte",
                "itens": "contratacao_incompleta_na_fonte",
                "recusa_da_fonte": "compra_recusada_pela_fonte"}
# só o que `no_formato_do_pncp` lê do resultado; pessoa física sai sem nome nem
# documento (a regra do índice já os descarta — não ficam nem no checkpoint)
_CAMPOS_RESULTADO = ("idCompraItem", "idCompra", "idContratacaoPNCP", "numeroItemPncp",
                     "sequencialResultado", "niFornecedor", "tipoPessoa",
                     "nomeRazaoSocialFornecedor", "quantidadeHomologada",
                     "valorUnitarioHomologado", "valorTotalHomologado", "percentualDesconto",
                     "situacaoCompraItemResultadoId", "situacaoCompraItemResultadoNome",
                     "dataResultadoPncp", "dataCancelamentoPncp", "moedaEstrangeiraId",
                     "porteFornecedorNome")


def _linha_para_recuperar(r: dict) -> dict:
    linha = {k: r.get(k) for k in _CAMPOS_RESULTADO if r.get(k) is not None}
    if str(r.get("tipoPessoa") or "").upper() == "PF":
        linha.pop("niFornecedor", None)
        linha.pop("nomeRazaoSocialFornecedor", None)
    return linha


class FalhaGravacao(FalhaTransitoria):
    """O banco recusou a gravação — nunca calada: vira erro da tarefa e
    `falhas_gravacao` nos totais."""


# quem observa a duração de cada gravação (o regulador, no serviço)
OBSERVADORES_DE_GRAVACAO: list[Callable[[float, int], None]] = []   # (segundos, linhas)
# quem observa cada recusa de gravação (o regulador conta os timeouts)
OBSERVADORES_DE_FALHA_GRAVACAO: list[Callable[[str], None]] = []


RECUSAS_LOTE = 500             # recusas por ida ao banco
RECUSAS_PENDENTES_MAX = 5000   # memória entre idas; acima disto conta e descarta


def registrar_recusas(armazem, totais: Totais) -> None:
    """As recusas guardadas vão para `precos_pncp_recusas` (0060), sem
    repetir a mesma chave no mesmo lote. Nunca derruba a importação do preço:
    falha conta em `falhas_registro_recusa` e sai no log."""
    pendentes, totais.recusas_pendentes = totais.recusas_pendentes, []
    if not pendentes:
        return
    unicas = list({(r["registro"], r["motivo"]): r for r in pendentes}.values())
    gravar_recusas = getattr(armazem, "gravar_recusas", None)
    if gravar_recusas is None:
        totais.falhas_registro_recusa += len(unicas)
        return
    for i in range(0, len(unicas), RECUSAS_LOTE):
        parte = unicas[i:i + RECUSAS_LOTE]
        try:
            gravar_recusas(parte)
            totais.recusas_registradas += len(parte)
        except Exception as erro:  # noqa: BLE001 — diagnóstico não para o preço
            totais.falhas_registro_recusa += len(parte)
            _log({"evento": "recusas_nao_registradas", "linhas": len(parte),
                  "erro": f"{type(erro).__name__}: {str(erro)[:200]}"})


def gravar(armazem, linhas: list[dict], totais: Totais) -> None:
    registrar_recusas(armazem, totais)
    if not linhas:
        return
    inicio = time.monotonic()
    try:
        contagem = armazem.gravar_resultados(linhas)
    except Exception as erro:  # noqa: BLE001 — qualquer recusa do banco conta e sobe
        totais.falhas_gravacao += len(linhas)
        for observar in OBSERVADORES_DE_FALHA_GRAVACAO:
            observar(f"{type(erro).__name__}: {erro}")
        raise FalhaGravacao(f"gravação: {type(erro).__name__}: {str(erro)[:300]}") from erro
    finally:
        duracao = time.monotonic() - inicio
        totais.tempos["gravacao_s"] += duracao
        for observar in OBSERVADORES_DE_GRAVACAO:
            observar(duracao, len(linhas))
    totais.gravadas += len(linhas)
    if isinstance(contagem, dict):
        totais.inseridas += int(contagem.get("inseridas") or 0)
        _somar_incorporadas(int(contagem.get("inseridas") or 0))
        totais.atualizadas += int(contagem.get("atualizadas") or 0)
        totais.inalteradas += int(contagem.get("inalteradas") or 0)


def _converter(totais: Totais, contratacao: dict, item: dict, resultado: dict):
    """Transformação e validação medidas em separado."""
    inicio = time.monotonic()
    pecas = no_formato_do_pncp(contratacao, item, resultado)
    meio = time.monotonic()
    linha, motivo = pncp_indice.linha_do_resultado(*pecas)
    totais.tempos["transformacao_s"] += meio - inicio
    totais.tempos["validacao_s"] += time.monotonic() - meio
    return linha, motivo


def _detalhe_da_recusa(motivo: str, item: dict) -> str:
    """Uma linha que justifica a recusa com o dado da fonte que a causou."""
    if motivo == pncp_indice.ITEM_NAO_HOMOLOGADO:
        return f"situacao do item na fonte: {item.get('situacaoCompraItem')!r}"
    if motivo == pncp_indice.CRITERIO_MAIOR_DESCONTO:
        return f"criterio de julgamento: {item.get('criterioJulgamentoNome') or item.get('criterioJulgamentoId')!r}"
    if motivo in (pncp_indice.evidencia.SEM_DESCRICAO, pncp_indice.evidencia.SEM_UNIDADE):
        return "item sem descricao ou sem unidade de medida na fonte"
    if motivo == pncp_indice.RESULTADO_NAO_CONFERIVEL:
        return "resultado cancelado ou valor total incoerente com quantidade x unitario"
    return ""


def _id_compra(r: dict) -> str:
    return str(r.get("idCompraItem") or "")[:17] or str(r.get("idCompra") or "")


def importar_dia(lote: ComprasGovLote, armazem, dia: date, *,
                 lote_gravacao: int = 500, renovar: Callable[..., object] | None = None,
                 retomar_depois_de: str = "", tarefa_id: int | None = None) -> Totais:
    """
    Um dia inteiro do Compras.gov no índice, gravando a cada
    `lote_gravacao` linhas. As contratações seguem em ordem de id: se a rede
    falhar no meio, o que foi lido já está gravado e a exceção leva
    `progresso` (`compra_feita_ate`) — a tentativa seguinte continua dali.
    Contratação sem cabeçalho ou com itens incompletos é recusada com motivo
    e conta como falta, sem derrubar o dia.
    """
    totais = Totais(tarefa_id=tarefa_id)
    antes = lote.http.medida()
    try:
        resultados, declarado, recebidos = lote.resultados_do_dia(dia)
    finally:
        totais.rede(lote.http, antes)
    totais.recebidos, totais.declarados = recebidos, declarado
    totais.resultados = len(resultados)
    totais.faltantes = max(0, declarado - recebidos)
    totais.repetidas_na_fonte = recebidos - len(resultados)
    por_compra: dict[str, list[dict]] = {}
    for r in resultados:
        por_compra.setdefault(_id_compra(r), []).append(r)
    totais.contratacoes = len(por_compra)
    _gravar_compras(lote, armazem, por_compra, totais, lote_gravacao=lote_gravacao,
                    renovar=renovar, retomar_depois_de=retomar_depois_de)
    return totais


def recuperar_compras(lote: ComprasGovLote, armazem, recuperar: dict[str, list[dict]], *,
                      lote_gravacao: int = 500,
                      renovar: Callable[..., object] | None = None,
                      tarefa_id: int | None = None) -> Totais:
    """
    Só as compras que faltaram na leitura do dia, com as linhas guardadas no
    checkpoint: 2 chamadas por compra em vez das ~500–1.000 do dia inteiro.
    O que voltar a faltar fica em `totais.recuperar` para a próxima tentativa;
    a mesma chave do índice deduplica o que já estava gravado.
    """
    totais = Totais(tarefa_id=tarefa_id)
    totais.declarados = sum(len(v) for v in recuperar.values())
    totais.recebidos = totais.resultados = totais.declarados
    totais.contratacoes = len(recuperar)
    _gravar_compras(lote, armazem, recuperar, totais, lote_gravacao=lote_gravacao,
                    renovar=renovar)
    totais.recuperadas = totais.declarados - totais.faltantes
    return totais


def _id_externo_do_lote(r: dict) -> str | None:
    """A chave do índice (`controle#item#sequencial`, a mesma do PNCP) a
    partir da linha do Compras.gov, sem cabeçalho nem itens."""
    controle, item = r.get("idContratacaoPNCP"), r.get("numeroItemPncp")
    if not controle or item in (None, ""):
        return None
    try:
        item = int(item)
    except (TypeError, ValueError):
        return None
    return f"{controle}#{item}#{r.get('sequencialResultado') or 1}"


CONSULTA_VIGENTES_LOTE = 100   # chaves por consulta (URL do PostgREST)


def _compras_ja_no_indice(armazem, por_compra: dict[str, list[dict]],
                          depois_de: str = "") -> set[str]:
    """
    03/12/2026, produção: dias de setembro relidos pelo Compras.gov davam
    3.665 inalterados e 0 novos, a ~2 chamadas por compra (cabeçalho e
    itens) — 2.600 chamadas por dia, 1 h de requisição e 2 h de espera por
    429, para nada novo: a pista do PNCP já tinha trazido essas compras com
    a mesma chave. Aqui, ANTES de pedir cabeçalho e itens, uma consulta ao
    índice por lote de chaves diz quais compras já estão inteiras, vigentes
    e COM O MESMO valor unitário e quantidade que o Compras.gov publica
    agora; essas são puladas. Basta UMA chave ausente, invalidada, não
    derivável, com valor ou quantidade diferente, ou com cancelamento
    publicado, para a compra ser lida como antes — a correção na fonte
    continua sendo detectada. Sem `vigentes` no armazém ou com falha na
    consulta: lê tudo, como antes.
    """
    vigentes_de = getattr(armazem, "vigentes", None)
    if vigentes_de is None:
        return set()
    chaves_da_compra: dict[str, list[str]] = {}
    for id_compra, linhas in por_compra.items():
        if depois_de and id_compra <= depois_de:
            continue
        chaves = [_id_externo_do_lote(r) for r in linhas]
        if chaves and all(chaves):
            chaves_da_compra[id_compra] = chaves
    todas = sorted({c for chaves in chaves_da_compra.values() for c in chaves})
    vigentes: dict = {}
    try:
        for i in range(0, len(todas), CONSULTA_VIGENTES_LOTE):
            vigentes.update(vigentes_de(todas[i:i + CONSULTA_VIGENTES_LOTE]))
    except Exception as erro:  # noqa: BLE001 — sem a consulta, lê tudo
        _log({"evento": "vigentes_sem_leitura", "erro": f"{type(erro).__name__}: {str(erro)[:200]}"})
        return set()
    cobertas = set()
    for id_compra, chaves in chaves_da_compra.items():
        if all(_mesmo_valor(r, vigentes.get(k))
               for r, k in zip(por_compra[id_compra], chaves)):
            cobertas.add(id_compra)
    return cobertas


def _decimal(valor):
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _digitos(valor) -> str:
    return "".join(c for c in str(valor or "") if c.isdigit())


def _mesmo_valor(r: dict, gravado) -> bool:
    """A linha do Compras.gov bate com a gravada: vigente, sem cancelamento,
    mesmo valor unitário e quantidade (como número), mesma data do resultado
    e mesmo fornecedor. Qualquer dúvida (campo ausente, formato diferente)
    é "não bate": a compra é lida como antes — pular só o que é certo."""
    if not isinstance(gravado, dict) or r.get("dataCancelamentoPncp"):
        return False
    v_fonte, q_fonte = _decimal(r.get("valorUnitarioHomologado")), _decimal(r.get("quantidadeHomologada"))
    if (v_fonte is None or q_fonte is None or v_fonte != _decimal(gravado.get("valor_unitario"))
            or q_fonte != _decimal(gravado.get("quantidade"))):
        return False
    data_fonte = str(r.get("dataResultadoPncp") or "")[:10]
    if not data_fonte or data_fonte != str(gravado.get("data_resultado") or "")[:10]:
        return False
    # pessoa física não guarda documento no índice: nos dois lados, vazio
    fornecedor = "" if str(r.get("tipoPessoa") or "").upper() == "PF" else _digitos(r.get("niFornecedor"))
    return fornecedor == _digitos(gravado.get("fornecedor_cnpj"))


def _gravar_compras(lote: ComprasGovLote, armazem, por_compra: dict[str, list[dict]],
                    totais: Totais, *, lote_gravacao: int,
                    renovar: Callable[..., object] | None,
                    retomar_depois_de: str = "") -> None:
    pendentes: list[dict] = []
    ultima = gravada_ate = retomar_depois_de
    antes = lote.http.medida()
    cobertas = _compras_ja_no_indice(armazem, por_compra, retomar_depois_de)
    try:
        for i, id_compra in enumerate(sorted(por_compra)):
            linhas = por_compra[id_compra]
            if retomar_depois_de and id_compra <= retomar_depois_de:
                totais.puladas_por_retomada += len(linhas)
                continue
            if id_compra in cobertas:
                totais.ja_no_indice += len(linhas)
                totais.compras_ja_no_indice += 1
                ultima = id_compra
                continue
            try:
                contratacao = lote.contratacao(id_compra)
                itens = lote.itens(id_compra)
            except RespostaParcial as erro:
                totais.faltou(id_compra, str(erro), linhas)
                ultima = id_compra
                continue
            except FalhaTransitoria as erro:
                if not (erro.recusa_definitiva or isinstance(erro, RecursoAusente)):
                    raise   # 429/5xx/rede: o dia para e retoma daqui
                # 400 numa compra: o pedido dela é inválido para a fonte. O dia
                # segue; ela fica registrada e volta só na recuperação, com espera
                totais.faltou(id_compra, f"recusa_da_fonte: {erro}", linhas)
                ultima = id_compra
                continue
            for r in linhas:
                item = itens.get(int(r.get("numeroItemPncp") or 0))
                if item is None:
                    totais.recusar_registro("item_ausente", r,
                                            "item do resultado sem cadastro na compra")
                    continue
                linha, motivo = _converter(totais, contratacao, item, r)
                if linha is None:
                    totais.recusar_registro(motivo, r, _detalhe_da_recusa(motivo, item))
                    continue
                linha["versao_coletor"] = VERSAO
                pendentes.append(linha)
            ultima = id_compra
            if len(totais.recusas_pendentes) >= RECUSAS_LOTE:
                registrar_recusas(armazem, totais)
            if len(pendentes) >= lote_gravacao:
                gravar(armazem, pendentes, totais)
                pendentes, gravada_ate = [], ultima
                if renovar:   # o ponto de retomada vai junto com o heartbeat
                    renovar({"compra_feita_ate": gravada_ate})
            elif renovar and i % 20 == 19:
                renovar()
        gravar(armazem, pendentes, totais)
        pendentes, gravada_ate = [], ultima
    except FalhaTransitoria as erro:
        if pendentes and not isinstance(erro, FalhaGravacao):
            try:
                gravar(armazem, pendentes, totais)
                gravada_ate = ultima
            except FalhaGravacao:
                pass
        totais.rede(lote.http, antes)
        erro.progresso = {"compra_feita_ate": gravada_ate} if gravada_ate else {}
        if totais.recuperar:
            # a falta vista ANTES da queda não se perde com a retomada (que pula
            # as compras já passadas): vai junto no checkpoint
            erro.progresso["recuperar"] = dict(totais.recuperar)
        erro.totais = totais.registro()
        raise
    totais.rede(lote.http, antes)


# ---------------------------------------------------------------------------
# PNCP item a item (publicadores fora do Compras.gov)
# ---------------------------------------------------------------------------
PNCP_CONSULTA = "https://pncp.gov.br/api/consulta/v1"
PNCP_API = "https://pncp.gov.br/api/pncp/v1"
PAGINA_DESCOBERTA = 50
PAGINA_ITENS = 500
# catálogo medido em 13/11/2026 (1 a 14 respondem); código novo que apareça
# numa contratação é contado em `totais.modalidades`, nunca descartado calado
MODALIDADES = tuple(range(1, 15))


class PncpItemAItem:
    def __init__(self, http: ClienteHttp) -> None:
        self.http = http

    def pagina_de_publicacao(self, modalidade: int, dia: date, pagina: int, *,
                             rota: str = "publicacao") -> dict:
        """`rota="atualizacao"`: contratações ALTERADAS no dia (correção,
        resultado tardio) — a mesma página, outro filtro de data."""
        dados = self.http.json(
            f"{PNCP_CONSULTA}/contratacoes/{rota}?" + urllib.parse.urlencode({
                "dataInicial": dia.strftime("%Y%m%d"), "dataFinal": dia.strftime("%Y%m%d"),
                "codigoModalidadeContratacao": modalidade, "pagina": pagina,
                "tamanhoPagina": PAGINA_DESCOBERTA}))
        if dados is None:  # 204: dia sem publicação nessa modalidade
            return {"data": [], "totalRegistros": 0, "paginasRestantes": 0}
        if not isinstance(dados, dict) or not isinstance(dados.get("data"), list):
            raise FalhaTransitoria("formato inesperado na publicação")
        return dados

    def itens(self, cnpj: str, ano, sequencial) -> list[dict]:
        base = f"{PNCP_API}/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens"
        itens, pagina = [], 1
        while True:
            lote = self.http.json(f"{base}?pagina={pagina}&tamanhoPagina={PAGINA_ITENS}") or []
            if not isinstance(lote, list):
                raise FalhaTransitoria("formato inesperado nos itens")
            itens.extend(lote)
            if len(lote) < PAGINA_ITENS:
                break
            pagina += 1
        if itens and not any(i.get("situacaoCompraItem") == pncp_indice.SITUACAO_ITEM_HOMOLOGADO
                             for i in itens):
            # nada a gravar e a contratação volta pela revisita (há item sem
            # homologação): a contagem não muda nada. Medido em 03/12/2026: 38%
            # das contratações lidas, ~6% das chamadas do PNCP
            return itens
        declarado = self.http.json(f"{base}/quantidade")
        if isinstance(declarado, int) and len({i.get("numeroItem") for i in itens}) < declarado:
            raise RespostaParcial(f"{len(itens)} de {declarado} itens")
        return itens

    def situacao(self, cnpj: str, ano, sequencial) -> tuple[str, str]:
        """O que a API de CONSULTA do PNCP diz da contratação:
        ("excluida", mensagem) no 410 que declara exclusão, ("existe", situação)
        no 200, ("ausente", "http 404") quando nem ela acha. Medido em
        29/11/2026: as 404 da lista de itens respondiam 410 aqui, com "A
        contratação informada foi excluída e não pode ser consultada"."""
        url = f"{PNCP_CONSULTA}/orgaos/{cnpj}/compras/{ano}/{int(sequencial)}"
        try:
            dados = self.http.json(url) or {}
        except RecursoAusente as erro:
            try:
                mensagem = str(json.loads(erro.corpo.decode("utf-8")).get("message") or "")
            except (ValueError, UnicodeDecodeError, AttributeError):
                mensagem = ""
            if erro.status == 410 and "exclu" in mensagem.lower():
                return "excluida", mensagem[:200]
            return "ausente", f"http {erro.status}"
        return "existe", str(dados.get("situacaoCompraNome") or "")

    def resultados(self, cnpj: str, ano, sequencial, numero) -> list[dict]:
        dados = self.http.json(
            f"{PNCP_API}/orgaos/{cnpj}/compras/{ano}/{sequencial}/itens/{numero}/resultados")
        if dados is None:
            return []
        if not isinstance(dados, list):
            raise FalhaTransitoria("formato inesperado nos resultados")
        return dados


# Releitura SOBREPOSTA: os últimos dias são relidos todo dia mesmo quando já
# trouxeram resultado (publicação tardia, correção, a base em lote que
# atrasa 1–2 dias); depois o intervalo cresce. Reler custa o mesmo que ler.
DIAS_RELIDOS_TODO_DIA = 3


def _revisita(dia: date | None) -> timedelta | None:
    """Quando reler: diário nos últimos 3 dias, semanal no mês, a cada 60
    dias no ano; o histórico não volta (None = leitura final)."""
    idade = (date.today() - dia).days if dia else 0
    if idade < DIAS_RELIDOS_TODO_DIA:
        return timedelta(days=1)
    if idade < 30:
        return timedelta(days=7)
    if idade < DIAS_RECENTES:
        return timedelta(days=60)
    return None


# 22/12/2026, medido em produção: 14.998 releituras de contratação em 24 h,
# 94,5% sem NENHUMA novidade, e elas gastaram 177 mil das 195 mil chamadas do
# PNCP — só 18 contratações foram lidas pela primeira vez, com 2,2 milhões
# esperando. Duas origens, as duas às cegas:
#   * o relógio (diário, semanal) relia sem saber se algo mudou;
#   * a lista de ALTERADAS de um dia é refeita várias vezes (a de 24/11 rodou de
#     novo em 22/12) e devolvia todas à fila, inclusive as já relidas depois da
#     alteração: na amostra de 24/11, 15 de 15.
# Quem diz que mudou é a lista de alteradas, com a data GLOBAL da contratação —
# não a do item: em 4 de 15 correções reais de resultado a `dataAtualizacao` do
# ITEM ficou parada; a global acompanhou as 17 correções consultadas. O relógio
# vira só conferência.
CONFERENCIA_DA_CONTRATACAO = timedelta(days=180)
DIAS_DE_ATUALIZACAO = 30                     # dias da lista de alteradas que o plano garante
FOLGA_DA_LEITURA = timedelta(hours=2)        # relógio e réplica da fonte
FOLGA_DA_LEITURA_ANTIGA = timedelta(days=1)  # `lido_em` é o FIM da leitura, não o início
BRASILIA = timezone(timedelta(hours=-3))


def _instante(texto, fuso=timezone.utc) -> datetime | None:
    """Data ISO; a que vem sem fuso é lida em `fuso`."""
    try:
        quando = datetime.fromisoformat(str(texto or ""))
    except ValueError:
        return None
    return quando if quando.tzinfo else quando.replace(tzinfo=fuso)


def _lida_ate(conferido_em, lido_em) -> datetime | None:
    """Até quando a última leitura vale, já com a folga; None = nunca lida."""
    conferido, lido = _instante(conferido_em), _instante(lido_em)
    if conferido:
        return conferido - FOLGA_DA_LEITURA
    return lido - FOLGA_DA_LEITURA_ANTIGA if lido else None


def _leitura_perdida(versao, recebidos, resultados) -> bool:
    """Lida por versão ANTERIOR do coletor, com resultados recebidos e nenhum
    aproveitado: uma recusa que a versão atual pode não fazer (27/12/2026, a
    data vazia de cancelamento). Relida uma vez, a versão passa a ser a atual."""
    return (versao or "") != VERSAO and int(recebidos or 0) > 0 and int(resultados or 0) == 0


def _mudou_depois(alterada_em: datetime | None, lida_ate: datetime | None) -> bool:
    """Na dúvida (sem data na fonte, nunca lida), relê."""
    return alterada_em is None or lida_ate is None or alterada_em >= lida_ate


def _particao_descoberta(particao: str) -> tuple[str, int, date]:
    """`6:2026-10-29` (publicação) ou `u:6:2026-10-29` (atualização)."""
    partes = particao.split(":")
    rota = "atualizacao" if partes[0] == "u" else "publicacao"
    return rota, int(partes[-2]), date.fromisoformat(partes[-1])


def _lugar_da_contratacao(c: dict, tarefa: dict) -> tuple[str, int]:
    """
    Faixa e prioridade pela idade da PUBLICAÇÃO — o lugar que a contratação
    teria no plano. Medido em 14/11/2026: as alterações de um só dia trazem
    milhares (6.025 só no pregão) e, herdando o `urgente` da descoberta,
    passavam todas na frente com 0 resultado. A descoberta segue urgente
    (é barata); o trabalho que ela gera entra na sua faixa.
    """
    try:
        publicada = date.fromisoformat(str(c.get("dataPublicacaoPncp") or "")[:10])
    except ValueError:
        return tarefa["faixa"], tarefa["prioridade"]
    faixa, prioridade = faixa_e_prioridade(max(0, (date.today() - publicada).days),
                                           fonte="pncp_descoberta")
    if faixa == "atualizacao":
        prioridade += BANDA_ATUALIZACAO   # fatia fixa (0063), não a frente da fila
    return faixa, prioridade


# 05/12/2026, medido em produção: a atualização de ontem devolveu 14 mil
# contratações JÁ LIDAS para "agora". Como a prioridade é a idade, elas
# passaram na frente das novas e a gravação de preço novo parou ~25 min
# (01h40–02h07 UTC) — e quase todas voltaram iguais ("inalteradas"). A
# revisita continua, mas espalhada: a página p de N volta em
# JANELA_REVISITA_S * (p-1)/N. A primeira página volta já.
JANELA_REVISITA_S = 6 * 3600


def _quando_revisitar(pagina: int, restantes: int) -> datetime:
    total = pagina + max(0, restantes)
    return _agora() + timedelta(seconds=JANELA_REVISITA_S * (pagina - 1) / total)


def executar_descoberta(tarefa: dict, *, pncp: PncpItemAItem, fila: "Fila",
                        lease_s: int = LEASE_S) -> dict:
    """
    Uma modalidade num dia: todas as páginas; cada contratação de fora do
    Compras.gov vira tarefa `pncp_contratacao` (o cabeçalho vai no
    checkpoint). Na rota de ATUALIZAÇÃO, a contratação que já estava na fila
    (lida ou esperando revisita) é reagendada para agora — é assim que a
    correção e o resultado tardio entram —, salvo se já foi relida depois da
    alteração. Menos contratações únicas que o
    total declarado = parcial.
    """
    rota, modalidade, dia = _particao_descoberta(tarefa["particao"])
    vistas: set[str] = set()
    totais = {"contratacoes": 0, "comprasgov": 0, "enfileiradas": 0, "reagendadas": 0,
              "ja_relidas": 0, "paginas": 0, "modalidades": {}, "chamadas": 0}
    antes = pncp.http.chamadas
    pagina, declarado = 1, 0
    while True:
        dados = pncp.pagina_de_publicacao(modalidade, dia, pagina, rota=rota)
        declarado = int(dados.get("totalRegistros") or 0)
        totais["paginas"] += 1
        novas, alteradas = [], {}
        for c in dados["data"]:
            controle = str(c.get("numeroControlePNCP") or "")
            if not controle or controle in vistas:
                continue
            vistas.add(controle)
            m = str(c.get("modalidadeId"))
            totais["modalidades"][m] = totais["modalidades"].get(m, 0) + 1
            if str(c.get("usuarioNome") or "") == PLATAFORMA:
                totais["comprasgov"] += 1   # vem em lote, pela outra fonte
                continue
            alteradas[controle] = _instante(c.get("dataAtualizacaoGlobal"), BRASILIA)
            faixa, prioridade = _lugar_da_contratacao(c, tarefa)
            novas.append({"campanha": tarefa["campanha"], "fonte": "pncp_contratacao",
                          "particao": controle, "faixa": faixa, "prioridade": prioridade,
                          "checkpoint": {"cabecalho": pncp_indice.resumo_da_contratacao(c)}})
        totais["enfileiradas"] += fila.criar(novas)
        if rota == "atualizacao" and novas:
            lidas = fila.lidas(tarefa["campanha"], "pncp_contratacao", list(alteradas))
            mudaram = [p for p, em in alteradas.items() if _mudou_depois(em, lidas.get(p))]
            totais["ja_relidas"] += len(alteradas) - len(mudaram)
            totais["reagendadas"] += fila.reagendar(
                tarefa["campanha"], "pncp_contratacao", mudaram,
                quando=_quando_revisitar(pagina, int(dados.get("paginasRestantes") or 0)))
        fila.renovar(tarefa, lease_s)
        if not dados["data"] or int(dados.get("paginasRestantes") or 0) <= 0:
            break
        pagina += 1
    totais["contratacoes"] = len(vistas)
    totais["chamadas"] = pncp.http.chamadas - antes
    if len(vistas) < declarado:
        raise RespostaParcial(f"{len(vistas)} de {declarado} contratações em {tarefa['particao']}")
    return totais


def executar_contratacao(tarefa: dict, *, pncp: PncpItemAItem, armazem,
                         renovar: Callable[..., object] | None = None,
                         lote_gravacao: int = 200) -> dict:
    """
    Todos os itens; resultado só do homologado; mesma conferência do índice.
    Grava a cada `lote_gravacao` linhas e renova o lease no caminho; se a
    rede falhar no meio, o que foi lido fica gravado e a exceção leva
    `progresso` (`item_feito_ate`) — a tentativa seguinte continua dali. Na
    leitura completa (sem retomada), resultado que sumiu da fonte é
    invalidado: correção e cancelamento tardios não ficam vigentes.
    """
    checkpoint = tarefa.get("checkpoint") or {}
    cabecalho = checkpoint.get("cabecalho") or {}
    orgao = (cabecalho.get("orgaoEntidade") or {}).get("cnpj")
    ano, sequencial = cabecalho.get("anoCompra"), cabecalho.get("sequencialCompra")
    if not (orgao and ano and sequencial):
        raise RespostaParcial("cabeçalho incompleto na tarefa")
    retomar = int(checkpoint.get("item_feito_ate") or 0)
    totais = Totais()
    antes = pncp.http.medida()
    try:
        itens = pncp.itens(orgao, ano, sequencial)
    except RecursoAusente:
        # 404 não prova exclusão: pergunta à API de consulta
        situacao, detalhe = pncp.situacao(orgao, ano, sequencial)
        if situacao != "excluida":
            raise FalhaTransitoria(
                f"itens: http 404; consulta: {situacao} {detalhe}".strip()) from None
        controle = str(cabecalho.get("numeroControlePNCP") or tarefa["particao"])
        totais.invalidadas = armazem.invalidar(controle, manter=set(), itens=None,
                                               motivo=EXCLUIDA_NO_PNCP)
        return {**totais.registro(), "itens": 0, "homologados": 0, "sem_homologacao": 0,
                "excluida_no_pncp": True, "detalhe": detalhe}
    finally:
        totais.rede(pncp.http, antes)
    itens.sort(key=lambda i: int(i.get("numeroItem") or 0))
    homologados, sem_homologacao = 0, 0
    linhas: list[dict] = []
    ids: set[str] = set()
    ultimo = feito_ate = retomar
    antes = pncp.http.medida()
    try:
        for n, item in enumerate(itens):
            numero = int(item.get("numeroItem") or 0)
            if item.get("situacaoCompraItem") != pncp_indice.SITUACAO_ITEM_HOMOLOGADO:
                sem_homologacao += 1
                continue
            homologados += 1
            if numero <= retomar:
                continue
            recebidos = pncp.resultados(orgao, ano, sequencial, numero)
            totais.recebidos += len(recebidos)
            for r in recebidos:
                inicio = time.monotonic()
                linha, motivo = pncp_indice.linha_do_resultado(cabecalho, item, r)
                totais.tempos["validacao_s"] += time.monotonic() - inicio
                if linha is None:
                    totais.recusar(motivo)
                    continue
                linha["versao_coletor"] = VERSAO
                linhas.append(linha)
                ids.add(linha["id_externo"])
            ultimo = numero
            if len(linhas) >= lote_gravacao:
                gravar(armazem, linhas, totais)
                linhas, feito_ate = [], ultimo
                if renovar:
                    renovar({"item_feito_ate": feito_ate})
            elif renovar and n % 20 == 19:
                renovar()
        gravar(armazem, linhas, totais)
        linhas, feito_ate = [], ultimo
    except FalhaTransitoria as erro:
        if linhas and not isinstance(erro, FalhaGravacao):
            try:
                gravar(armazem, linhas, totais)
                feito_ate = ultimo
            except FalhaGravacao:
                pass
        totais.rede(pncp.http, antes)
        erro.progresso = {"item_feito_ate": feito_ate} if feito_ate else {}
        erro.totais = {**totais.registro(), "itens": len(itens), "homologados": homologados}
        raise
    totais.rede(pncp.http, antes)
    totais.resultados = totais.recebidos - sum(totais.recusadas.values())
    if not retomar and int(checkpoint.get("leituras") or 0) > 0:
        # releitura completa: o que estava vigente e não veio agora saiu da fonte
        totais.invalidadas = armazem.invalidar(
            str(cabecalho.get("numeroControlePNCP") or tarefa["particao"]), manter=ids,
            itens=None, motivo="releitura: resultado não consta mais no PNCP")
    return {**totais.registro(), "itens": len(itens), "homologados": homologados,
            "sem_homologacao": sem_homologacao}


class Fila(Protocol):
    def liderar(self, dono: str, lease_s: int) -> bool: ...
    def liberar(self, dono: str) -> bool: ...
    def reservar(self, dono: str, fontes: Iterable[str], limite: int, lease_s: int) -> list[dict]: ...
    def reservar_banda(self, dono: str, fontes: Iterable[str], limite: int, lease_s: int,
                       prioridade_minima: int) -> list[dict]: ...
    def renovar(self, tarefa: dict, lease_s: int, checkpoint: dict | None = None) -> bool: ...
    def concluir(self, tarefa: dict, estado: str, *, checkpoint=None, totais=None,
                 erro: str = "", proxima_em: datetime | None = None) -> bool: ...
    def criar(self, tarefas: list[dict]) -> int: ...
    def controle(self) -> dict: ...
    def ajustar_controle(self, **campos) -> None: ...
    def resumo(self, campanha: str | None) -> list[dict]: ...
    def reabrir(self, campanha: str | None, estados: Iterable[str], fonte: str | None) -> int: ...
    def reagendar(self, campanha: str, fonte: str, particoes: list[str],
                  quando: datetime | None = None) -> int: ...
    def lidas(self, campanha: str, fonte: str, particoes: list[str]) -> dict[str, datetime]: ...
    def adiantar(self, campanha: str, fonte: str, particoes: list[str],
                 prioridade: int) -> int: ...
    def itens_na_fila(self) -> tuple[int, int]: ...


def _agora() -> datetime:
    return datetime.now(timezone.utc)


class FilaEmMemoria:
    """A mesma semântica das RPCs da 0045, para as provas."""

    def __init__(self) -> None:
        self.tarefas: list[dict] = []
        self.ctl = {"pausado": False, "motivo_pausa": "", "req_por_s": 1.0,
                    "lider": None, "lider_ate": None}
        self._trava = threading.Lock()

    def liderar(self, dono, lease_s):
        with self._trava:
            c = self.ctl
            if c["lider"] in (None, dono) or (c["lider_ate"] and c["lider_ate"] < _agora()):
                c["lider"], c["lider_ate"] = dono, _agora() + timedelta(seconds=lease_s)
                return True
            return False

    def liberar(self, dono):
        with self._trava:
            if self.ctl["lider"] != dono:
                return False
            self.ctl["lider_ate"] = _agora() - timedelta(seconds=1)   # já vencida
            return True

    def reservar(self, dono, fontes, limite, lease_s):
        return self._reservar(dono, fontes, limite, lease_s, None)

    def reservar_banda(self, dono, fontes, limite, lease_s, prioridade_minima):
        return self._reservar(dono, fontes, limite, lease_s, prioridade_minima)

    def _reservar(self, dono, fontes, limite, lease_s, prioridade_minima):
        with self._trava:
            if self.ctl["pausado"]:
                return []
            agora = _agora()
            minima = float("-inf") if prioridade_minima is None else prioridade_minima
            livres = [t for t in self.tarefas if t["fonte"] in fontes
                      and t["prioridade"] >= minima
                      and t["proxima_em"] <= agora
                      and (t["estado"] in ("pendente", "parcial")
                           or (t["estado"] == "em_execucao" and t["lease_ate"] < agora))]
            livres.sort(key=lambda t: (t["prioridade"], t["proxima_em"], t["id"]))
            saida = []
            for t in livres[:max(1, min(limite or 1, 100))]:
                lease = max(30, min(lease_s or 600, 3600))
                t.update(estado="em_execucao", dono=dono, token=str(uuid.uuid4()),
                         lease_ate=agora + timedelta(seconds=lease),
                         tentativas=t["tentativas"] + 1)
                saida.append(dict(t))
            return saida

    def _achar(self, tarefa):
        return next(t for t in self.tarefas if t["id"] == tarefa["id"])

    def renovar(self, tarefa, lease_s, checkpoint=None):
        with self._trava:
            t = self._achar(tarefa)
            if t["token"] != tarefa["token"] or t["estado"] != "em_execucao":
                return False
            t["lease_ate"] = _agora() + timedelta(seconds=lease_s)
            if checkpoint is not None:
                t["checkpoint"] = checkpoint
            return True

    def concluir(self, tarefa, estado, *, checkpoint=None, totais=None, erro="",
                 proxima_em=None):
        with self._trava:
            t = self._achar(tarefa)
            if (t["token"] != tarefa["token"] or t["estado"] != "em_execucao"
                    or estado not in ESTADOS_FINAIS):
                return False
            t.update(estado=estado, erro=erro, dono=None, token=None, lease_ate=None,
                     proxima_em=proxima_em or _agora())
            if checkpoint is not None:
                t["checkpoint"] = checkpoint
            if totais is not None:
                t["totais"] = totais
            return True

    def criar(self, tarefas):
        with self._trava:
            chaves = {(t["campanha"], t["fonte"], t["particao"]) for t in self.tarefas}
            novas = 0
            for nova in tarefas:
                if (nova["campanha"], nova["fonte"], nova["particao"]) in chaves:
                    continue
                self.tarefas.append({"id": len(self.tarefas) + 1, "estado": "pendente",
                                     "tentativas": 0, "proxima_em": _agora(),
                                     "checkpoint": {}, "totais": {}, "erro": "",
                                     "dono": None, "token": None, "lease_ate": None,
                                     "prioridade": 100, "faixa": "recente", **nova})
                novas += 1
            return novas

    def controle(self):
        return dict(self.ctl)

    def cotacoes_ativas(self) -> int:
        return int(self.ctl.get("cotacoes_ativas", 0))

    def saude_do_banco(self) -> dict:
        return dict(self.ctl.get("saude", {}))

    def ajustar_controle(self, **campos):
        self.ctl.update(campos)

    def resumo(self, campanha):
        return [dict(t) for t in self.tarefas if campanha in (None, t["campanha"])]

    def resumo_completo(self, campanha):
        return self.resumo(campanha)

    def reabrir_uma(self, tarefa):
        t = self._achar(tarefa)
        t.update(estado="pendente", proxima_em=_agora(), tentativas=0,
                 erro="divergência na reconciliação")

    def lidas(self, campanha, fonte, particoes):
        saida = {}
        with self._trava:
            for t in self.tarefas:
                if (t["campanha"], t["fonte"]) == (campanha, fonte) and t["particao"] in particoes:
                    ate = _lida_ate(t["checkpoint"].get("conferido_em"),
                                    t["checkpoint"].get("lido_em"))
                    totais = t.get("totais") or {}
                    if ate and not _leitura_perdida(t["checkpoint"].get("versao"),
                                                    totais.get("recebidos"),
                                                    totais.get("resultados")):
                        saida[t["particao"]] = ate
        return saida

    def reagendar(self, campanha, fonte, particoes, quando=None):
        quando = quando or _agora()
        alvo, n = set(particoes), 0
        with self._trava:
            for t in self.tarefas:
                if (t["campanha"], t["fonte"]) != (campanha, fonte) or t["particao"] not in alvo:
                    continue
                if t["estado"] == "concluida" or (
                        t["estado"] == "pendente" and t["proxima_em"] > quando):
                    t.update(estado="pendente", proxima_em=quando)
                    n += 1
        return n

    def adiantar(self, campanha, fonte, particoes, prioridade):
        alvo, n = set(particoes), 0
        with self._trava:
            for t in self.tarefas:
                if ((t["campanha"], t["fonte"]) == (campanha, fonte) and t["particao"] in alvo
                        and t["estado"] in ("pendente", "parcial", "concluida")):
                    t.update(estado="pendente", prioridade=prioridade, faixa="urgente",
                             proxima_em=_agora())
                    n += 1
        return n

    def itens_na_fila(self):
        agora = _agora()
        estados = [t["estado"] for t in self.tarefas if t["fonte"] == "pncp_contratacao"
                   and t["prioridade"] <= PRIORIDADE_ITEM and t["proxima_em"] <= agora]
        lendo = estados.count("em_execucao")
        return estados.count("pendente") + estados.count("parcial"), lendo

    def reabrir(self, campanha, estados, fonte):
        n = 0
        for t in self.tarefas:
            if (campanha in (None, t["campanha"]) and t["estado"] in estados
                    and fonte in (None, t["fonte"])):
                t.update(estado="pendente", proxima_em=_agora(), erro="", tentativas=0)
                n += 1
        return n


class FilaSupabase:
    """As RPCs da 0045 pela credencial de servidor (PostgREST)."""

    def __init__(self, cliente) -> None:
        self._c = cliente

    def liderar(self, dono, lease_s):
        return bool(self._c.rpc("precos_pncp_liderar",
                                {"p_dono": dono, "p_lease_s": lease_s}).execute().data)

    def liberar(self, dono):
        """Só o próprio líder solta a liderança (parada limpa)."""
        return bool((self._c.table("precos_pncp_controle")
                     .update({"lider_ate": (_agora() - timedelta(seconds=1)).isoformat(),
                              "atualizado_em": _agora().isoformat()})
                     .eq("id", 1).eq("lider", dono).execute()).data)

    def reservar(self, dono, fontes, limite, lease_s):
        return self._c.rpc("precos_pncp_reservar", {
            "p_dono": dono, "p_fontes": list(fontes), "p_limite": limite,
            "p_lease_s": lease_s}).execute().data or []

    _sem_banda = False

    def reservar_banda(self, dono, fontes, limite, lease_s, prioridade_minima):
        """A reserva da 0059 só a partir de `prioridade_minima` (0063). Banco
        sem a 0063: a reserva comum, avisando uma vez (o código pode chegar
        antes da migração)."""
        if not self._sem_banda:
            try:
                return self._c.rpc("precos_pncp_reservar_banda", {
                    "p_dono": dono, "p_fontes": list(fontes), "p_limite": limite,
                    "p_lease_s": lease_s, "p_prioridade_minima": prioridade_minima,
                }).execute().data or []
            except Exception as erro:  # noqa: BLE001 — só a função ausente vira fallback
                if "PGRST202" not in str(erro) and "42883" not in str(erro):
                    raise
                self._sem_banda = True
                _log({"evento": "reserva_sem_banda", "erro": str(erro)[:200]})
        return self.reservar(dono, fontes, limite, lease_s)

    def renovar(self, tarefa, lease_s, checkpoint=None):
        """Heartbeat; com `checkpoint`, grava também o ponto de retomada —
        só o dono do token, só em execução (reinício no meio de um dia não
        relê o que já gravou: medido em 14/11/2026, o dia em curso voltava
        do zero)."""
        vivo = bool(self._c.rpc("precos_pncp_renovar", {
            "p_id": tarefa["id"], "p_token": tarefa["token"],
            "p_lease_s": lease_s}).execute().data)
        if vivo and checkpoint is not None:
            (self._c.table("precos_pncp_tarefas").update({"checkpoint": checkpoint})
             .eq("id", tarefa["id"]).eq("token", tarefa["token"])
             .eq("estado", "em_execucao").execute())
        return vivo

    def concluir(self, tarefa, estado, *, checkpoint=None, totais=None, erro="",
                 proxima_em=None):
        return bool(self._c.rpc("precos_pncp_concluir", {
            "p_id": tarefa["id"], "p_token": tarefa["token"], "p_estado": estado,
            "p_checkpoint": checkpoint, "p_totais": totais, "p_erro": erro,
            "p_proxima_em": proxima_em.isoformat() if proxima_em else None}).execute().data)

    def criar(self, tarefas):
        if not tarefas:
            return 0
        novas = 0
        for i in range(0, len(tarefas), 500):
            resposta = (self._c.table("precos_pncp_tarefas")
                        .upsert(tarefas[i:i + 500], on_conflict="campanha,fonte,particao",
                                ignore_duplicates=True).execute())
            novas += len(resposta.data or [])
        return novas

    def controle(self):
        dados = self._c.table("precos_pncp_controle").select("*").eq("id", 1).execute().data
        return dados[0] if dados else {}

    def cotacoes_ativas(self) -> int:
        """Lotes de cotação vivos (fila ou rodando, com sinal de vida em 5 min):
        o regulador dá preferência a eles."""
        desde = (_agora() - timedelta(minutes=5)).isoformat()
        resposta = (self._c.table("api_jobs").select("id", count="exact")
                    .eq("tipo", "coleta_precos").in_("estado", ["queued", "running"])
                    .gte("atualizado_em", desde).limit(1).execute())
        return int(resposta.count or 0)

    def saude_do_banco(self) -> dict:
        """Contagens e tamanho do banco (`precos_pncp_saude`, 0055)."""
        dados = self._c.rpc("precos_pncp_saude", {}).execute().data
        return dados if isinstance(dados, dict) else {}

    def ajustar_controle(self, **campos):
        self._c.table("precos_pncp_controle").update(
            {**campos, "atualizado_em": _agora().isoformat()}).eq("id", 1).execute()

    def resumo(self, campanha):
        saida, inicio = [], 0
        while True:  # pagina: o PostgREST corta em 1.000 linhas
            consulta = (self._c.table("precos_pncp_tarefas")
                        .select("fonte,faixa,estado,particao,tentativas,totais,erro,campanha")
                        .order("id").range(inicio, inicio + 999))
            if campanha:
                consulta = consulta.eq("campanha", campanha)
            lote = consulta.execute().data or []
            saida.extend(lote)
            if len(lote) < 1000:
                return saida
            inicio += 1000

    def resumo_completo(self, campanha):
        saida, inicio = [], 0
        while True:
            lote = (self._c.table("precos_pncp_tarefas")
                    .select("id,fonte,faixa,estado,particao,totais,checkpoint")
                    .eq("campanha", campanha).in_("fonte", ["comprasgov_lote", "pncp_descoberta"])
                    .order("id").range(inicio, inicio + 999).execute().data or [])
            saida.extend(lote)
            if len(lote) < 1000:
                return saida
            inicio += 1000

    def reabrir_uma(self, tarefa):
        (self._c.table("precos_pncp_tarefas")
         .update({"estado": "pendente", "proxima_em": _agora().isoformat(), "tentativas": 0,
                  "erro": "divergência na reconciliação"})
         .eq("id", tarefa["id"]).neq("estado", "em_execucao").execute())

    def lidas(self, campanha, fonte, particoes):
        """Das partições dadas, até quando vale a última leitura (as nunca
        lidas, e as de `_leitura_perdida`, ficam de fora). Pela chave única,
        100 por consulta."""
        saida = {}
        for i in range(0, len(particoes), 100):
            for t in (self._c.table("precos_pncp_tarefas")
                      .select("particao,conferido_em:checkpoint->>conferido_em,"
                              "lido_em:checkpoint->>lido_em,versao:checkpoint->>versao,"
                              "recebidos:totais->>recebidos,resultados:totais->>resultados")
                      .eq("campanha", campanha).eq("fonte", fonte)
                      .in_("particao", particoes[i:i + 100]).execute().data or []):
                ate = _lida_ate(t.get("conferido_em"), t.get("lido_em"))
                if ate and not _leitura_perdida(t.get("versao"), t.get("recebidos"),
                                                t.get("resultados")):
                    saida[t["particao"]] = ate
        return saida

    def reagendar(self, campanha, fonte, particoes, quando=None):
        """Contratação ALTERADA na fonte volta para a fila em `quando` (padrão:
        agora) — a lida reabre; a que espera revisita só é ADIANTADA, nunca
        adiada; a que está em execução ou em falha não é tocada."""
        quando = (quando or _agora()).isoformat()
        n = 0
        for i in range(0, len(particoes), 100):
            for estado in ("concluida", "pendente"):
                q = (self._c.table("precos_pncp_tarefas")
                     .update({"estado": "pendente", "proxima_em": quando})
                     .eq("campanha", campanha).eq("fonte", fonte)
                     .in_("particao", particoes[i:i + 100]).eq("estado", estado))
                if estado == "pendente":
                    q = q.gt("proxima_em", quando)
                n += len(q.execute().data or [])
        return n

    def adiantar(self, campanha, fonte, particoes, prioridade):
        """Põe as partições na FRENTE da fila (item cotado sem preço,
        `pncp_prioridade`). A que está em execução já está sendo lida; a em
        `falha` segue esperando a reabertura."""
        n = 0
        for i in range(0, len(particoes), 100):
            n += len((self._c.table("precos_pncp_tarefas")
                      .update({"estado": "pendente", "prioridade": prioridade,
                               "faixa": "urgente", "proxima_em": _agora().isoformat()})
                      .eq("campanha", campanha).eq("fonte", fonte)
                      .in_("particao", particoes[i:i + 100])
                      .in_("estado", ["pendente", "parcial", "concluida"])
                      .execute()).data or [])
        return n

    def itens_na_fila(self):
        """(esperando, em leitura): contratações adiantadas por item sem preço
        (`pncp_prioridade`). Pelo índice da fila: 0,7 ms em 27/12/2026. A conta
        para em 200 — ao regulador basta saber se há."""
        linhas = (self._c.table("precos_pncp_tarefas").select("estado")
                  .eq("fonte", "pncp_contratacao").lte("prioridade", PRIORIDADE_ITEM)
                  .in_("estado", ["pendente", "parcial", "em_execucao"])
                  .lte("proxima_em", _agora().isoformat()).limit(200).execute()).data or []
        lendo = sum(linha["estado"] == "em_execucao" for linha in linhas)
        return len(linhas) - lendo, lendo

    def recentes(self, minutos: int) -> list[dict]:
        """Tarefas tocadas na janela, pelo índice `(atualizado_em, id)` da 0062.

        Paginação por chave (keyset), na ordem do índice — nunca `order(id)`
        com `range`: com 2,5 milhões de tarefas, filtrar o tempo e ordenar
        pelo id virava varredura da tabela inteira (3,2 GB) e estourava os
        8 s do `authenticator` (11/12/2026, `ritmo 60`, erro 57014).
        Tarefa atualizada no meio da leitura reaparece adiante (o tempo dela
        andou); fica a versão mais nova, uma vez só.
        """
        desde = (_agora() - timedelta(minutes=minutos)).isoformat()
        por_id: dict = {}
        cursor = None
        while True:
            consulta = (self._c.table("precos_pncp_tarefas")
                        .select("id,fonte,faixa,estado,particao,totais,erro,atualizado_em"))
            if cursor is None:
                consulta = consulta.gte("atualizado_em", desde)
            else:
                tempo, ultimo = cursor
                consulta = (consulta.gte("atualizado_em", tempo)
                            .or_(f'atualizado_em.gt."{tempo}",id.gt.{int(ultimo)}'))
            lote = (consulta.order("atualizado_em").order("id").limit(1000)
                    .execute().data or [])
            for linha in lote:
                por_id[linha["id"]] = linha
            if len(lote) < 1000:
                return list(por_id.values())
            cursor = (lote[-1]["atualizado_em"], lote[-1]["id"])

    def reabrir(self, campanha, estados, fonte):
        consulta = (self._c.table("precos_pncp_tarefas")
                    .update({"estado": "pendente", "proxima_em": _agora().isoformat(),
                             "erro": "", "tentativas": 0})
                    .in_("estado", list(estados)))
        if campanha:
            consulta = consulta.eq("campanha", campanha)
        if fonte:
            consulta = consulta.eq("fonte", fonte)
        return len(consulta.execute().data or [])


# ---------------------------------------------------------------------------
# Plano e execução
# ---------------------------------------------------------------------------
# Orçamento por faixa. A reserva (0045) segue `prioridade`; em vez de pôr uma
# faixa inteira atrás da outra — o histórico esperaria meses e a publicação
# fresca ficava no fim (14/11/2026) —, a prioridade é a POSIÇÃO da partição
# na própria faixa vezes o passo da faixa. Ordenadas juntas, as faixas se
# intercalam: a cada 4 partições recentes, 2 de atualização e 1 histórica.
# Nenhuma faixa fica indefinidamente no fim; `urgente` (dia novo, correção
# publicada) passa na frente e é pequena por construção.
# ---------------------------------------------------------------------------
PASSO_DA_FAIXA = {"urgente": 0, "recente": 1, "atualizacao": 2, "historico": 4}
PRIORIDADE_URGENTE = -1
# contratação que pode ter o preço de um item cotado e sem preço: desta para
# baixo (`pncp_prioridade`; o item da cotação em execução é -20)
PRIORIDADE_ITEM = -10
# Publicação com menos de 30 dias quase nunca tem resultado ainda (a
# homologação vem semanas depois) — medido em produção (14/11/2026): 1.357
# contratações de ontem na frente, 0 gravadas. É a faixa `atualizacao`:
# lida com orçamento próprio e relida até o resultado sair.
DIAS_SEM_RESULTADO = 30
# 12/12/2026 (0063): com o PNCP aceitando ~1–2 req/s, a CONTRATAÇÃO da faixa
# `atualizacao` (relida enquanto houver item sem homologação; 0,05 inserção
# por chamada) tomava o orçamento inteiro — `recente` e `historico` (0,73 por
# chamada) ficaram 3 h sem uma execução. Ela passa a morar numa banda de
# prioridade acima de todas e tem fatia fixa: 1 de cada `FATIA_ATUALIZACAO`
# reservas de cada executor começa pela banda; as demais, pela fila comum.
# Sem trabalho de um lado, a reserva cai no outro — nada fica ocioso.
BANDA_ATUALIZACAO = 1_000_000
FATIA_ATUALIZACAO = 4


def faixa_e_prioridade(idade: int, *, fonte: str) -> tuple[str, int]:
    if idade >= DIAS_RECENTES:
        return "historico", PASSO_DA_FAIXA["historico"] * (idade - DIAS_RECENTES)
    if fonte == "pncp_descoberta" and idade < DIAS_SEM_RESULTADO:
        return "atualizacao", PASSO_DA_FAIXA["atualizacao"] * idade
    return "recente", PASSO_DA_FAIXA["recente"] * idade


def prioridade_pncp(idade: int) -> int:
    return faixa_e_prioridade(idade, fonte="pncp_descoberta")[1]


def plano_comprasgov(campanha: str, *, ate: date, desde: date) -> list[dict]:
    """Um dia por tarefa, do mais recente ao mais antigo. Os últimos 365 dias
    são a faixa `recente` (a janela da cotação); o resto, `historico`,
    intercalado (ver `PASSO_DA_FAIXA`)."""
    tarefas = []
    dia = ate
    while dia >= desde:
        faixa, prioridade = faixa_e_prioridade((ate - dia).days, fonte="comprasgov_lote")
        tarefas.append({"campanha": campanha, "fonte": "comprasgov_lote",
                        "particao": dia.isoformat(), "faixa": faixa,
                        "prioridade": prioridade})
        dia -= timedelta(days=1)
    return tarefas


def plano_pncp(campanha: str, *, ate: date, desde: date,
               modalidades: Iterable[int] = MODALIDADES) -> list[dict]:
    """Uma modalidade por dia por tarefa, com a faixa pela idade."""
    tarefas = []
    dia = ate
    while dia >= desde:
        faixa, prioridade = faixa_e_prioridade((ate - dia).days, fonte="pncp_descoberta")
        for m in modalidades:
            tarefas.append({"campanha": campanha, "fonte": "pncp_descoberta",
                            "particao": f"{m}:{dia.isoformat()}", "faixa": faixa,
                            "prioridade": prioridade})
        dia -= timedelta(days=1)
    return tarefas


def plano_do_dia(campanha: str, *, hoje: date,
                 modalidades: Iterable[int] = MODALIDADES) -> list[dict]:
    """
    O que o serviço cria sozinho todo dia (idempotente): os dias que ainda
    não existiam na fila (a campanha foi planejada até uma data; o tempo
    segue), a publicação de ontem e as ATUALIZAÇÕES de ontem — correções e
    resultados tardios de contratações antigas. Faixa `urgente`. A lista de
    alteradas é o que traz a contratação de volta: os últimos
    `DIAS_DE_ATUALIZACAO` dias são garantidos (serviço parado de 25 a
    27/11/2026 = três dias sem lista, nunca repostos).
    """
    tarefas = []
    for atraso in (1, 2):          # a base em lote atrasa 1–2 dias
        dia = hoje - timedelta(days=atraso)
        tarefas.append({"campanha": campanha, "fonte": "comprasgov_lote",
                        "particao": dia.isoformat(), "faixa": "urgente",
                        "prioridade": PRIORIDADE_URGENTE})
    ontem = (hoje - timedelta(days=1)).isoformat()
    for m in modalidades:
        alteradas = [f"u:{m}:{(hoje - timedelta(days=n)).isoformat()}"
                     for n in range(1, DIAS_DE_ATUALIZACAO + 1)]
        for particao in (f"{m}:{ontem}", *alteradas):
            tarefas.append({"campanha": campanha, "fonte": "pncp_descoberta",
                            "particao": particao, "faixa": "urgente",
                            "prioridade": PRIORIDADE_URGENTE})
    return tarefas


def _espera(tentativas: int) -> timedelta:
    return timedelta(minutes=min(360, 2 ** max(0, tentativas - 1) * 5))


def _dia_da_tarefa(tarefa: dict) -> date | None:
    if tarefa["fonte"] == "comprasgov_lote":
        return date.fromisoformat(tarefa["particao"])
    if tarefa["fonte"] == "pncp_descoberta":
        return _particao_descoberta(tarefa["particao"])[2]
    publicada = ((tarefa.get("checkpoint") or {}).get("cabecalho") or {}).get(
        "dataPublicacaoPncp") or ""
    return date.fromisoformat(publicada[:10]) if publicada[:10] else None


def _log(evento: dict) -> None:
    """Uma linha JSON por tarefa no stdout do contêiner (`docker logs`)."""
    print(json.dumps(evento, ensure_ascii=False, default=str), flush=True)


_RETOMADA = ("compra_feita_ate", "item_feito_ate", "leitura_desde")


def executar(tarefa: dict, *, lote: ComprasGovLote | None, armazem, fila: Fila,
             pncp: PncpItemAItem | None = None, lease_s: int = LEASE_S) -> str:
    """Executa UMA tarefa e confirma com o token. Devolve o estado gravado."""
    inicio = time.monotonic()
    checkpoint = dict(tarefa.get("checkpoint") or {})
    if tarefa["fonte"] == "pncp_contratacao":
        # a leitura retomada vale desde o INÍCIO dela: o que mudou entre a
        # queda e a retomada, num item já passado, ainda precisa ser relido
        if not (checkpoint.get("item_feito_ate") and checkpoint.get("leitura_desde")):
            # retomada gravada ANTES do marcador: não se sabe quando os itens já
            # passados foram lidos, e certificar pela hora de agora calaria uma
            # mudança neles. Recomeça do primeiro item, uma vez só
            checkpoint.pop("item_feito_ate", None)
            checkpoint["leitura_desde"] = _agora().isoformat()
    def renovar(progresso: dict | None = None):
        return fila.renovar(tarefa, lease_s,
                            checkpoint={**checkpoint, **progresso} if progresso else None)
    if tarefa["fonte"] == "comprasgov_lote" and lote is not None:
        def trabalho():
            guardadas = checkpoint.get("recuperar") or {}
            if guardadas and checkpoint.get("modo") == MODO_RECUPERACAO \
                    and not checkpoint.get("compra_feita_ate"):
                return recuperar_compras(lote, armazem, guardadas, renovar=renovar,
                                         tarefa_id=tarefa.get("id"))
            lido = importar_dia(lote, armazem, date.fromisoformat(tarefa["particao"]),
                                renovar=renovar, tarefa_id=tarefa.get("id"),
                                retomar_depois_de=str(checkpoint.get("compra_feita_ate") or ""))
            if checkpoint.get("compra_feita_ate"):
                # retomada da MESMA leitura: a falta vista antes da queda continua
                for id_compra, linhas in guardadas.items():
                    if id_compra not in lido.recuperar:
                        lido.recuperar[id_compra] = linhas
                        lido.faltantes += len(linhas)
                        lido.compras_faltantes.setdefault(id_compra, "vista antes da retomada")
            return lido
    elif pncp is not None and tarefa["fonte"] == "pncp_descoberta":
        def trabalho():
            return executar_descoberta(tarefa, pncp=pncp, fila=fila, lease_s=lease_s)
    elif pncp is not None and tarefa["fonte"] == "pncp_contratacao":
        def trabalho():
            return executar_contratacao({**tarefa, "checkpoint": checkpoint}, pncp=pncp,
                                        armazem=armazem, renovar=renovar)
    else:
        fila.concluir(tarefa, "pendente", erro="fonte sem executor neste serviço",
                      proxima_em=_agora() + timedelta(hours=6))
        return "pendente"

    def falhou(estado: str, erro: Exception, espera: timedelta) -> str:
        progresso = getattr(erro, "progresso", None)
        novo_ck = {**checkpoint, **progresso} if progresso else None
        totais = getattr(erro, "totais", None)
        fila.concluir(tarefa, estado, erro=str(erro), checkpoint=novo_ck, totais=totais,
                      proxima_em=_agora() + espera)
        _log({"evento": "tarefa", "fonte": tarefa["fonte"], "particao": tarefa["particao"],
              "estado": estado, "erro": str(erro)[:300], "progresso": progresso,
              "s": round(time.monotonic() - inicio, 1), "totais": totais})
        return estado

    try:
        totais = trabalho()
        if isinstance(totais, Totais):
            return _concluir_lote(tarefa, totais, fila=fila, checkpoint=checkpoint,
                                  inicio=inicio)
    except RespostaParcial as erro:
        estado = "falha" if tarefa["tentativas"] >= TENTATIVAS_MAX else "parcial"
        return falhou(estado, erro, _espera(tarefa["tentativas"]))
    except FalhaTransitoria as erro:
        # avançou (gravou mais que a tentativa anterior): não "gasta" a
        # fila e volta logo; sem avanço, espera crescente até `falha`
        progresso = getattr(erro, "progresso", None) or {}
        avancou = any(progresso.get(k) != checkpoint.get(k) for k in progresso)
        # 429 é a fonte pedindo calma, não defeito da partição: respeita o
        # Retry-After e espera crescente, mas nunca vira `falha` (03/12/2026:
        # dias inteiros iam para `falha` por 429 em série)
        esgotou = tarefa["tentativas"] >= TENTATIVAS_MAX and not avancou
        estado = "falha" if esgotou and erro.status != 429 else "pendente"
        espera = max(_espera(tarefa["tentativas"]), timedelta(seconds=erro.espera_s))
        if avancou:
            espera = timedelta(seconds=max(60.0, erro.espera_s))
        if erro.recusa_definitiva:
            # 400 na própria partição: repetir em minutos dá o mesmo 400
            espera = max(espera, timedelta(hours=6))
        return falhou(estado, erro, espera)
    # Lida. `concluida` é final; o que precisa ser relido volta `pendente`
    # com data futura e a leitura registrada em `checkpoint.lido_em` (a 0045
    # nunca reentrega `concluida`). Contratação só é relida enquanto tiver
    # item sem homologação. O checkpoint guarda o que havia (o cabeçalho),
    # sem o marcador de retomada — a próxima leitura é completa.
    dia = _dia_da_tarefa(tarefa)
    revisita = _revisita(dia)
    erro = ""
    if tarefa["fonte"] == "pncp_contratacao" and revisita is not None:
        # quem a traz de volta é a lista de alteradas; aqui, só a conferência
        revisita = CONFERENCIA_DA_CONTRATACAO
        if totais.get("homologados", 0) >= totais.get("itens", 0):
            revisita = None
    estado = "concluida" if revisita is None else "pendente"
    proxima = _agora() + revisita if revisita else None
    novo_ck = {k: v for k, v in checkpoint.items() if k not in _RETOMADA}
    novo_ck.update(lido_em=_agora().isoformat(), versao=VERSAO,
                   leituras=int(checkpoint.get("leituras") or 0) + 1)
    if tarefa["fonte"] == "pncp_contratacao":
        novo_ck["conferido_em"] = checkpoint["leitura_desde"]
    confirmado = fila.concluir(tarefa, estado, totais=totais, checkpoint=novo_ck, erro=erro,
                               proxima_em=proxima)
    _log({"evento": "tarefa", "fonte": tarefa["fonte"], "particao": tarefa["particao"],
          "estado": estado if confirmado else "confirmacao_recusada", "erro": erro,
          "s": round(time.monotonic() - inicio, 1), "totais": totais})
    if not confirmado:
        # token perdido (lease vencido e reentregue): o trabalho já está
        # gravado (upsert idempotente); só a confirmação foi recusada
        CONFIRMACOES_RECUSADAS[0] += 1
        return "confirmacao_recusada"
    return estado


# ---------------------------------------------------------------------------
# Dia do Compras.gov com falta (autorizado pelo dono em 03/12/2026): grava o
# que é válido, registra esperado/recebido/validado/faltante, fica `parcial`
# — nunca "concluída" nem "falha" por causa de uma fração ausente — e volta
# para RECUPERAR só as compras que faltaram, com espera crescente.
#
# Medido em produção (03/12/2026): 34 dias em `falha` por 1 a 50 resultados
# ausentes em 6 a 11 mil, a falta vinha de compras (cabeçalho ou itens), não
# da paginação, e cada nova tentativa relia o DIA inteiro (~500–1.000
# chamadas) e voltava em minutos, na frente dos 1.235 dias ainda não lidos.
# ---------------------------------------------------------------------------
MODO_RECUPERACAO = "recuperacao"
# linhas guardadas no checkpoint para a recuperação dirigida; acima disto a
# recuperação relê o dia inteiro (o checkpoint não vira depósito)
LINHAS_RECUPERACAO_MAX = 2000
RECUPERACOES_MAX = 6
_CHAVES_DA_RECUPERACAO = ("recuperar", "modo", "recuperacoes")


def espera_da_recuperacao(n: int) -> timedelta:
    """6 h, 12 h, 1 d, 2 d, 4 d, 7 d; esgotadas as tentativas, 30 d — o dia
    continua `parcial` (honesto) e a releitura por idade ainda o alcança."""
    if n > RECUPERACOES_MAX:
        return timedelta(days=30)
    return min(timedelta(days=7), timedelta(hours=6) * 2 ** max(0, n - 1))


def _concluir_lote(tarefa: dict, lido: Totais, *, fila: Fila, checkpoint: dict,
                   inicio: float) -> str:
    recuperacao = checkpoint.get("modo") == MODO_RECUPERACAO \
        and bool(checkpoint.get("recuperar")) and not checkpoint.get("compra_feita_ate")
    registro = lido.registro()
    novo_ck = {k: v for k, v in checkpoint.items()
               if k not in _RETOMADA and k not in _CHAVES_DA_RECUPERACAO}
    novo_ck.update(versao=VERSAO)
    if recuperacao:
        # os totais do DIA continuam os da leitura; a recuperação soma o que trouxe
        anteriores = dict(tarefa.get("totais") or {})
        declarados = int(anteriores.get("declarados") or anteriores.get("esperados") or 0)
        totais = {**anteriores, "faltantes": lido.faltantes,
                  "recuperadas": int(anteriores.get("recuperadas") or 0) + lido.recuperadas,
                  "compras_faltantes": registro["compras_faltantes"],
                  "cobertura": (round(1 - lido.faltantes / declarados, 4)
                                if declarados else None),
                  "cobertura_itens": (round(1 - lido.faltantes / declarados, 4)
                                      if declarados else None),
                  "cobertura_compras": (
                      round(1 - len(lido.compras_faltantes)
                            / int(anteriores.get("contratacoes")), 4)
                      if anteriores.get("contratacoes") else None),
                  "precos_validos": int(anteriores.get("precos_validos")
                                        or anteriores.get("gravadas") or 0) + lido.gravadas,
                  # a taxa se recalcula com o acumulado: o que virou preço sobre
                  # o que foi lido do dia até agora
                  "taxa_validos": (
                      round((int(anteriores.get("precos_validos")
                                 or anteriores.get("gravadas") or 0) + lido.gravadas)
                            / (declarados - lido.faltantes), 4)
                      if declarados - lido.faltantes > 0 else None),
                  "recusas_registradas": int(anteriores.get("recusas_registradas") or 0)
                  + lido.recusas_registradas,
                  "falhas_registro_recusa": int(anteriores.get("falhas_registro_recusa") or 0)
                  + lido.falhas_registro_recusa,
                  "ultima_recuperacao": {k: registro[k] for k in (
                      "declarados", "gravadas", "inseridas", "faltantes", "chamadas", "tempos",
                      "recusadas")}}
    else:
        totais = registro
        novo_ck.update(lido_em=_agora().isoformat(),
                       leituras=int(checkpoint.get("leituras") or 0) + 1)
    # conta as tentativas de recuperação, dirigida ou relendo o dia
    n = int(checkpoint.get("recuperacoes") or 0) + 1
    falta_da_paginacao = 0 if recuperacao else max(0, lido.declarados - lido.recebidos)
    dia = _dia_da_tarefa(tarefa)
    erro = ""
    if lido.faltantes:
        guardadas = sum(len(v) for v in lido.recuperar.values())
        if not falta_da_paginacao and lido.recuperar and guardadas <= LINHAS_RECUPERACAO_MAX:
            novo_ck.update(recuperar=lido.recuperar, modo=MODO_RECUPERACAO)
        # sem as linhas (falta da paginação ou grande demais) a recuperação
        # relê o dia — com a mesma espera crescente
        novo_ck["recuperacoes"] = n
        estado = "parcial"
        proxima = _agora() + espera_da_recuperacao(n)
        declarados = int(totais.get("declarados") or 0)
        erro = (f"parcial: faltaram {lido.faltantes} de {declarados} resultados "
                f"(cobertura {totais.get('cobertura')}; recuperação {n}/{RECUPERACOES_MAX})")
    else:
        revisita = _revisita(dia)
        if not recuperacao and not lido.resultados and dia and (date.today() - dia).days < 7:
            # a base em lote atrasa 1 a 2 dias (medido em 14/11/2026: o dia 12
            # vazio, o 11 com 8.799): dia recente lido vazio volta amanhã
            revisita = timedelta(days=1)
        estado = "concluida" if revisita is None else "pendente"
        proxima = _agora() + revisita if revisita else None
    confirmado = fila.concluir(tarefa, estado, totais=totais, checkpoint=novo_ck, erro=erro,
                               proxima_em=proxima)
    _log({"evento": "tarefa", "fonte": tarefa["fonte"], "particao": tarefa["particao"],
          "modo": MODO_RECUPERACAO if recuperacao else "dia",
          "estado": estado if confirmado else "confirmacao_recusada", "erro": erro,
          "s": round(time.monotonic() - inicio, 1), "totais": totais})
    if not confirmado:
        CONFIRMACOES_RECUSADAS[0] += 1
        return "confirmacao_recusada"
    return estado


# ---------------------------------------------------------------------------
# Controle adaptativo (29/11/2026): a cotação do usuário vem antes da carga
# nacional. O importador e a busca da cotação dividem o MESMO banco (1 GB de
# RAM); a pausa de 24/11 foi exatamente essa disputa. O regulador lê, a cada
# minuto, se há lote de cotação vivo e a hora em Belém, e devolve quantos
# executores podem trabalhar e quanto do ritmo usar. Gravação lenta no banco
# (sinal de pressão) também reduz, por 10 minutos.
#
# Sinais (29/11/2026, 2ª rodada): cada um devolve None, ("pressao", motivo) ou
# ("pausa", motivo). PAUSA para tudo (0 executores): disco do banco perto do
# limite — no plano Pro o disco cresce sozinho além dos 8 GB e é COBRADO —, ou
# disco local acabando. PRESSÃO reduz a 1 executor e 30% do ritmo: latência de
# uma ida ao banco, conexões perto do máximo, consultas longas, bloqueios, CPU
# e memória do VPS, rajada de 429 e timeouts de gravação.
# ---------------------------------------------------------------------------
MODO_COTACAO, MODO_DIA, MODO_NOITE, MODO_BANCO_LENTO = "cotacao", "dia", "noite", "banco_lento"
MODO_PAUSA = "pausa"
PRESSAO, PAUSA = "pressao", "pausa"
Sinal = Callable[[], "tuple[str, str] | None"]


def sinal_carga_do_host(limite_por_cpu: float = 1.5,
                        carga: Callable[[], float] | None = None,
                        cpus: Callable[[], int] | None = None,
                        nivel: str = PRESSAO) -> Sinal:
    """CPU do VPS (API, worker e importador dividem a máquina): carga de 1 min
    por CPU acima do limite é pressão. Sem `getloadavg` (Windows), cala.
    Com o controle adaptativo, a CPU moderada é dele (`cpu_do_host`); este
    sinal fica só para a saturação GRAVE, com `nivel=PAUSA`."""
    def ler():
        try:
            valor = (carga or (lambda: os.getloadavg()[0]))()
        except (AttributeError, OSError):
            return None
        por_cpu = valor / max(1, (cpus or os.cpu_count)() or 1)
        return (nivel, f"cpu_host {por_cpu:.2f}/cpu") if por_cpu > limite_por_cpu else None
    return ler


def _ler_proc_stat() -> tuple[int, int] | None:
    """(ocioso, total) do /proc/stat — do HOST, mesmo dentro do contêiner."""
    try:
        with open("/proc/stat", encoding="ascii") as f:
            campos = [int(x) for x in f.readline().split()[1:]]
    except (OSError, ValueError):
        return None
    if len(campos) < 4:
        return None
    return campos[3] + (campos[4] if len(campos) > 4 else 0), sum(campos[:8])


def cpu_do_host(ler: Callable[[], "tuple[int, int] | None"] = _ler_proc_stat
                ) -> Callable[[], "float | None"]:
    """Fração da CPU do host ocupada desde a leitura anterior (0–1; `steal`
    conta como ocupada: é CPU que o VPS não entrega). Diferente da carga
    média, não tem o atraso de 1 minuto nem conta thread esperando rede —
    03/12/2026: a carga média atrasada fazia o regulador cortar a 1 executor
    quando a CPU já tinha folga, e voltar a 16 quando já estava cheia."""
    anterior: list = []

    def medir():
        agora = ler()
        if agora is None:
            return None
        if not anterior:
            anterior.append(agora)
            return None
        (ocioso0, total0), (ocioso1, total1) = anterior[0], agora
        anterior[0] = agora
        total = total1 - total0
        if total <= 0:
            return None
        return max(0.0, min(1.0, 1.0 - (ocioso1 - ocioso0) / total))
    return medir


# Preços NOVOS incorporados pelo processo (linha nova no índice): a medida que
# o controle adaptativo maximiza. Atualização e repetição não contam.
INCORPORADAS = [0]
_TRAVA_INCORPORADAS = threading.Lock()


def _somar_incorporadas(n: int) -> None:
    if n > 0:
        with _TRAVA_INCORPORADAS:
            INCORPORADAS[0] += n


@dataclass
class Adaptativo:
    """
    Executores por CPU e vazão, sem oscilar (03/12/2026). Antes, qualquer
    pressão derrubava a 1 executor e o fim dela voltava ao teto inteiro: em
    produção, 16 → 1 → 16 a cada minuto, com a carga média em 2,4/CPU.

      * média móvel exponencial da CPU (`alfa`): uma amostra ruim não decide;
      * histerese: acima de `cpu_alto` desce, abaixo de `cpu_baixo` pode
        subir, entre os dois MANTÉM;
      * intervalo mínimo entre ajustes: desce depois de `descer_apos_s` do
        último ajuste, sobe depois de `subir_apos_s` (a janela que mede a
        vazão do nível atual);
      * passos graduais: desce multiplicando por `fator_descer` (pelo menos
        1), sobe de 1 em 1;
      * busca da vazão máxima: cada janela mede preços NOVOS por hora no
        nível. Se subir um nível rendeu menos que o anterior (por mais que
        `tolerancia`), volta e fica no melhor por `explorar_s` antes de
        tentar de novo — a fonte ou o banco podem ser o limite, não a CPU.
    """

    nivel: int = 0                     # 0 = começa na metade do teto
    minimo: int = 1
    cpu_alto: float = 0.85
    cpu_baixo: float = 0.70
    alfa: float = 0.3
    descer_apos_s: float = 90.0
    subir_apos_s: float = 300.0
    fator_descer: float = 0.75
    tolerancia: float = 0.05
    explorar_s: float = 1800.0
    cpu_media: float | None = None
    medidas: dict = field(default_factory=dict)   # nível -> preços novos por hora
    _ajustado_em: float | None = None
    _janela: tuple | None = None                  # (início, incorporadas no início)
    _plato: tuple | None = None                   # (nível, até quando)

    def amostrar(self, cpu: float | None) -> None:
        if cpu is None:
            return
        self.cpu_media = cpu if self.cpu_media is None else (
            self.alfa * cpu + (1 - self.alfa) * self.cpu_media)

    def melhor(self) -> int | None:
        return max(self.medidas, key=self.medidas.get) if self.medidas else None

    def _mudar(self, novo: int, agora: float, incorporadas: int, motivo: str) -> str:
        anterior, self.nivel = self.nivel, novo
        self._ajustado_em, self._janela = agora, (agora, incorporadas)
        return f"{motivo} {anterior}->{novo}"

    def ajustar(self, agora: float, teto: int, incorporadas: int, *,
                pressao: bool = False, pausa: bool = False) -> str | None:
        """Devolve a descrição do ajuste feito, ou None se manteve."""
        teto = max(self.minimo, teto)
        if self.nivel <= 0 or self._janela is None:
            # primeira chamada: começa na metade do teto (ou no nível dado) e
            # abre a primeira janela de medida
            self.nivel = min(teto, self.nivel) if self.nivel > 0 else max(self.minimo, teto // 2)
            self._ajustado_em, self._janela = agora, (agora, incorporadas)
            return f"inicio {self.nivel}"
        if self.nivel > teto:            # o operador baixou o teto
            return self._mudar(teto, agora, incorporadas, "teto")
        desde = agora - (self._ajustado_em if self._ajustado_em is not None else agora)
        if pausa:
            # crítico: a pausa é do regulador (0 executores, na hora); ao
            # voltar, recomeça da metade — não do nível que levou à pausa
            novo = max(self.minimo, self.nivel // 2)
            return self._mudar(novo, agora, incorporadas, "pausa") if novo != self.nivel else None
        cpu = self.cpu_media
        if pressao or (cpu is not None and cpu > self.cpu_alto):
            if desde < self.descer_apos_s or self.nivel <= self.minimo:
                return None
            novo = max(self.minimo, min(self.nivel - 1, int(self.nivel * self.fator_descer)))
            motivo = "pressao" if pressao else f"cpu {cpu:.2f}"
            if not pressao:
                # o nível que estourou a CPU não é retentado tão cedo; os de
                # baixo dele, sim. 04/12/2026: o platô ficava no nível NOVO e,
                # depois de um aperto no banco, travava a pista em 1 executor
                # por 30 min com a CPU a 10% (o nível 4 rendia 40 mil/h).
                # Pressão do banco é passageira e não é culpa do nível: não
                # cria platô.
                self._plato = (self.nivel - 1, agora + self.explorar_s)
            return self._mudar(novo, agora, incorporadas, motivo)
        if desde < self.subir_apos_s or self._janela is None:
            return None
        inicio, base = self._janela
        vazao = (incorporadas - base) * 3600.0 / max(1.0, agora - inicio)
        antiga = self.medidas.get(self.nivel)
        self.medidas[self.nivel] = vazao if antiga is None else 0.5 * (antiga + vazao)
        self._janela = (agora, incorporadas)
        abaixo = self.medidas.get(self.nivel - 1)
        if abaixo is not None and self.medidas[self.nivel] < abaixo * (1 - self.tolerancia):
            # subir não rendeu: volta ao nível que rendia mais e fica nele
            self._plato = (self.nivel - 1, agora + self.explorar_s)
            return self._mudar(self.nivel - 1, agora, incorporadas, "vazao_menor")
        if cpu is not None and cpu >= self.cpu_baixo:
            self._ajustado_em = agora      # zona morta: mantém e mede de novo
            return None
        if self._plato and self.nivel >= self._plato[0] and agora < self._plato[1]:
            self._ajustado_em = agora
            return None
        if self.nivel >= teto:
            self._ajustado_em = agora
            return None
        novo = self.nivel + 1
        melhor = self.melhor()
        if melhor is not None and melhor > novo:
            # voltando de um aperto: vai direto ao nível que mais rendeu (sem
            # passar do platô nem do teto), em vez de subir 1 a cada 5 min
            limite = self._plato[0] if self._plato and agora < self._plato[1] else teto
            novo = max(novo, min(melhor, limite, teto))
        return self._mudar(novo, agora, incorporadas, "folga")


REAVALIAR_ADAPTATIVO_S = 30.0     # uma amostra de CPU e um passo possível
SATURACAO_GRAVE_POR_CPU = 4.0     # carga média acima disto: pausa na hora


@dataclass
class RitmoAdaptativo:
    """
    Taxa de requisições por fonte, separada da concorrência (03/12/2026).
    429 numa janela: o ritmo do host cai a `fator_descer` (até `minimo`);
    `subir_apos_s` sem 429: sobe `passo`, até 1,0 do configurado. Antes, a
    rajada de 429 levava o host a 1 executor e 30% do ritmo de uma vez.
    """

    minimo: float = 0.1
    fator_descer: float = 0.7
    passo: float = 0.1
    descer_apos_s: float = 60.0
    subir_apos_s: float = 120.0
    fatores: dict = field(default_factory=dict)    # host -> (fator, último ajuste)

    def fator(self, host: str) -> float:
        return self.fatores.get(host, (1.0, None))[0]

    def ajustar(self, host: str, agora: float, recentes_429: int) -> str | None:
        fator, quando = self.fatores.get(host, (1.0, None))
        desde = float("inf") if quando is None else agora - quando
        if recentes_429:
            if desde < self.descer_apos_s or fator <= self.minimo:
                return None
            novo = max(self.minimo, round(fator * self.fator_descer, 3))
        elif fator < 1.0 and desde >= self.subir_apos_s:
            novo = min(1.0, round(fator + self.passo, 3))
        else:
            return None
        self.fatores[host] = (novo, agora)
        return f"{host} {fator:.2f}->{novo:.2f}"


def _memoria_livre() -> float | None:
    try:
        with open("/proc/meminfo", encoding="ascii") as f:
            campos = {l.split(":")[0]: int(l.split()[1]) for l in f if ":" in l}
        return campos["MemAvailable"] / campos["MemTotal"]
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        return None


def sinal_memoria_do_host(minimo_livre: float = 0.08,
                          livre: Callable[[], float | None] = _memoria_livre,
                          nivel: str = PRESSAO) -> Sinal:
    def ler():
        fracao = livre()
        if fracao is None or fracao >= minimo_livre:
            return None
        return (nivel, f"memoria_host {fracao:.0%} livre")
    return ler


def sinal_disco_local(caminho: str = "/", minimo_gb: float = 1.0,
                      uso: Callable = shutil.disk_usage) -> Sinal:
    def ler():
        try:
            livre = uso(caminho).free / 2**30
        except OSError:
            return None
        return (PAUSA, f"disco_local {livre:.1f} GB livres") if livre < minimo_gb else None
    return ler


# Disco do banco que o dono autorizou (03/12/2026: 24 GB; 08/12/2026: 40 GB,
# com o banco a 20,3 GB e a pausa a 1h dali; 19/12/2026: 90 GB, com a carga
# parada desde 17/12 na pausa de 34 GB; o plano Pro inclui 8 GB e o
# excedente é cobrado por GB-mês). A pausa vem a 85% disto (76,5 GB). O script de
# implantação passa o mesmo valor; este padrão existe para que nenhum caminho
# (rodada manual, `uma-vez`, contêiner recriado sem o script) volte aos 8 GB —
# foi o que fez o alerta de 03/12 ler "pausa a 6,8 GB".
LIMITE_DISCO_PADRAO_GB = 90.0


@dataclass
class AlertaCapacidade:
    """
    Aviso ANTES da pausa por disco (03/12/2026): a pausa a 85% do limite
    protege a fatura, mas chega sem aviso. A cada leitura da saúde do banco,
    guarda (instante, bytes), mede o crescimento por hora numa janela de até
    6 h e avisa no log (`alerta_capacidade`) quando o banco cruza 60%, 70% ou
    80% do limite (cada faixa uma vez; rearma se o banco voltar a baixo) ou
    quando a pausa está a menos de `horas_aviso` — no máximo a cada
    `repetir_s`. Nunca muda o modo: só avisa.
    """

    limite_gb: float
    fracao_pausa: float = 0.85
    faixas: tuple = (0.60, 0.70, 0.80)
    horas_aviso: float = 48.0
    janela_s: float = 6 * 3600
    medir_apos_s: float = 1800
    repetir_s: float = 6 * 3600
    amostras: collections.deque = field(default_factory=collections.deque)
    _avisadas: set = field(default_factory=set)
    _aviso_tempo_em: float = float("-inf")

    def crescimento_gb_h(self) -> float | None:
        if len(self.amostras) < 2:
            return None
        (t0, b0), (t1, b1) = self.amostras[0], self.amostras[-1]
        if t1 - t0 < self.medir_apos_s:
            return None
        return (b1 - b0) / 2**30 / ((t1 - t0) / 3600)

    def observar(self, agora: float, banco_bytes: int) -> dict | None:
        self.amostras.append((agora, banco_bytes))
        while self.amostras and agora - self.amostras[0][0] > self.janela_s:
            self.amostras.popleft()
        gb = banco_bytes / 2**30
        fracao = gb / self.limite_gb if self.limite_gb else 0.0
        ritmo = self.crescimento_gb_h()
        pausa_gb = self.limite_gb * self.fracao_pausa
        horas = (pausa_gb - gb) / ritmo if ritmo and ritmo > 0 else None
        motivo = None
        for faixa in self.faixas:
            if fracao >= faixa and faixa not in self._avisadas:
                self._avisadas.add(faixa)
                motivo = f"faixa {faixa:.0%}"
            elif fracao < faixa:
                self._avisadas.discard(faixa)
        if (motivo is None and horas is not None and horas < self.horas_aviso
                and agora - self._aviso_tempo_em >= self.repetir_s):
            motivo = f"pausa em {horas:.0f} h"
        if motivo is None:
            return None
        if horas is not None:
            self._aviso_tempo_em = agora
        evento = {"evento": "alerta_capacidade", "motivo": motivo,
                  "banco_gb": round(gb, 2), "limite_gb": self.limite_gb,
                  "pausa_em_gb": round(pausa_gb, 2), "fracao": round(fracao, 3),
                  "crescimento_gb_h": None if ritmo is None else round(ritmo, 3),
                  "horas_ate_pausa": None if horas is None else round(horas, 1)}
        _log(evento)
        return evento


def sinal_saude_do_banco(fila, *, limite_disco_gb: float, fracao_pausa: float = 0.85,
                         fracao_conexoes: float = 0.85, longas: int = 3,
                         bloqueios: int = 5, alerta: AlertaCapacidade | None = None,
                         relogio: Callable[[], float] = time.monotonic) -> Sinal:
    """Pela `precos_pncp_saude()` (0055). Sem a função (não aplicada) ou sem
    leitura, cala: falta de métrica não pode parar a carga para sempre."""
    def ler():
        try:
            saude = fila.saude_do_banco() or {}
        except Exception:  # noqa: BLE001
            return None
        if not saude:
            return None
        banco_gb = float(saude.get("banco_bytes") or 0) / 2**30
        if alerta is not None:
            try:
                alerta.observar(relogio(), int(saude.get("banco_bytes") or 0))
            except Exception:  # noqa: BLE001 — aviso quebrado não para a carga
                pass
        if limite_disco_gb and banco_gb >= limite_disco_gb * fracao_pausa:
            return (PAUSA, f"disco_banco {banco_gb:.2f} de {limite_disco_gb:.0f} GB")
        maximo = int(saude.get("max_conexoes") or 0)
        if maximo and int(saude.get("conexoes") or 0) >= maximo * fracao_conexoes:
            return (PRESSAO, f"conexoes {saude['conexoes']}/{maximo}")
        if int(saude.get("consultas_longas") or 0) >= longas:
            return (PRESSAO, f"consultas_longas {saude['consultas_longas']}")
        if int(saude.get("esperando_bloqueio") or 0) >= bloqueios:
            return (PRESSAO, f"bloqueios {saude['esperando_bloqueio']}")
        return None
    return ler


# Cotação rodando E contratações dos itens sem preço na fila (27/12/2026): 1
# executor a 30% do ritmo (1,8 req/s) entregou os preços só depois que a busca
# acabou. Um executor já gastava quase o ritmo inteiro (0,23 s por chamada), por
# isso sobem os DOIS, e só para o PNCP. Os 30% que sobram ficam para a cotação,
# que consulta o mesmo portal. Qualquer sinal de pressão volta a 1 e 30%.
EXECUTORES_NA_COTACAO = 4
FATOR_ITENS_NA_COTACAO = 0.7
HOST_PNCP = urllib.parse.urlsplit(PNCP_API).netloc


@dataclass
class Regulador:
    fila: object
    concorrencia: int = 1
    executores_na_cotacao: int = 1     # >1 acelera os itens sem preço; 1 = regra antiga
    # fator sobre o ritmo configurado, por modo
    fator: dict = field(default_factory=lambda: {
        MODO_COTACAO: 0.3, MODO_BANCO_LENTO: 0.3, MODO_DIA: 1.0, MODO_NOITE: 2.0})
    noite_de: int = 22                 # hora local (Belém, UTC-3)
    noite_ate: int = 6
    reavaliar_s: float = 60.0
    gravacao_lenta_s: float = 5.0      # um lote de gravação acima disto = banco sob pressão
    latencia_lenta_s: float = 1.5      # uma ida simples ao banco acima disto = pressão
    rajada_429: int = 5                # 429 em `janela_429_s` = pressão
    janela_429_s: float = 300.0
    timeouts_gravacao: int = 2         # timeouts de gravação em 10 min = pressão
    timeouts_pausa: int = 3            # ... e a partir deste, pausa
    latencia_pausa_s: float = 4.0      # ida simples ao banco acima disto = pausa
    sinais: list = field(default_factory=list)
    relogio: Callable[[], float] = time.monotonic
    agora: Callable[[], datetime] = _agora
    _modo: str = MODO_DIA
    _motivos: list = field(default_factory=list)
    _teto_controle: int = 0
    _avaliado_em: float = float("-inf")
    _itens: tuple = (0, 0)             # (esperando, em leitura), só com cotação viva
    _lento_ate: float = float("-inf")
    _e429: dict = field(default_factory=dict)      # host -> deque de instantes
    _etimeout: collections.deque = field(default_factory=collections.deque)
    _trava: threading.Lock = field(default_factory=threading.Lock)
    # controle adaptativo (03/12/2026): com ele, a pressão moderada DESCE aos
    # poucos em vez de cair a 1, e a taxa de cada fonte se ajusta à parte. Sem
    # ele (None), o comportamento de antes — as provas antigas valem.
    adaptativo: "Adaptativo | None" = None
    ritmo: "RitmoAdaptativo | None" = None
    cpu: "Callable[[], float | None] | None" = None
    incorporadas: Callable[[], int] = lambda: INCORPORADAS[0]

    def modo(self) -> str:
        with self._trava:
            if self.relogio() - self._avaliado_em >= self.reavaliar_s:
                anterior, antes = self._modo, list(self._motivos)
                self._amostrar_cpu()       # antes: a decisão usa a CPU de agora
                self._modo, self._motivos = self._avaliar()
                self._avaliado_em = self.relogio()
                self._adaptar()
                if (self._modo, self._motivos) != (anterior, antes):
                    _log({"evento": "regulador", "modo": self._modo, "motivos": self._motivos,
                          "executores": self._executores(self._modo),
                          "fator": self.fator.get(self._modo, 0.0 if self._modo == MODO_PAUSA else 1.0)})
            return self._modo

    def _amostrar_cpu(self) -> None:
        if self.adaptativo is None:
            return
        try:
            leitura = self.cpu() if self.cpu else None
        except Exception:  # noqa: BLE001 — sem leitura de CPU, decide sem ela
            leitura = None
        self.adaptativo.amostrar(leitura)

    def _adaptar(self) -> None:
        """Um passo do controle adaptativo, dentro da trava do `modo()`."""
        if self.adaptativo is None:
            return
        agora = self.relogio()
        teto = self.teto()
        try:
            incorporadas = int(self.incorporadas())
        except Exception:  # noqa: BLE001
            incorporadas = 0
        ajuste = None
        if self._modo != MODO_COTACAO:
            # a cotação do usuário fixa 1 executor por regra de produto; o
            # nível adaptativo fica guardado para quando ela acabar
            ajuste = self.adaptativo.ajustar(
                agora, teto, incorporadas, pausa=self._modo == MODO_PAUSA,
                pressao=self._modo == MODO_BANCO_LENTO)
        ritmos = []
        if self.ritmo is not None:
            for host, fila in self._e429.items():
                feito = self.ritmo.ajustar(host, agora, self._recentes(fila, self.reavaliar_s * 2))
                if feito:
                    ritmos.append(feito)
        if ajuste or ritmos:
            a = self.adaptativo
            _log({"evento": "adaptativo", "ajuste": ajuste, "ritmo": ritmos,
                  "nivel": a.nivel, "teto": teto, "modo": self._modo,
                  "cpu_media": None if a.cpu_media is None else round(a.cpu_media, 3),
                  "melhor": a.melhor(),
                  "vazao_por_nivel": {k: round(v) for k, v in sorted(a.medidas.items())},
                  "fatores_ritmo": {h: f for h, (f, _) in self.ritmo.fatores.items()}
                  if self.ritmo else {}})

    def estado(self) -> dict:
        modo = self.modo()
        estado = {"modo": modo, "motivos": list(self._motivos),
                  "executores": self._executores(modo), "fator": self.fator_de_ritmo()}
        if self.adaptativo is not None:
            estado.update(nivel=self.adaptativo.nivel, cpu_media=self.adaptativo.cpu_media,
                          melhor=self.adaptativo.melhor(),
                          vazao_por_nivel=dict(self.adaptativo.medidas))
        return estado

    def _recentes(self, fila: collections.deque, janela: float) -> int:
        limite = self.relogio() - janela
        while fila and fila[0] < limite:
            fila.popleft()
        return len(fila)

    def _avaliar(self) -> tuple[str, list]:
        motivos: list[str] = []
        pausa: list[str] = []
        self._itens = (0, 0)
        for sinal in self.sinais:
            try:
                leitura = sinal()
            except Exception:  # noqa: BLE001 — sinal quebrado não para a carga
                leitura = None
            if leitura:
                (pausa if leitura[0] == PAUSA else motivos).append(leitura[1])
        if pausa:
            return MODO_PAUSA, pausa + motivos
        try:
            self._teto_controle = int((self.fila.controle() or {}).get("concorrencia") or 0)
        except Exception:  # noqa: BLE001 — sem leitura, fica o último teto lido
            pass
        inicio = self.relogio()
        # 01/12/2026: o banco travou (instância de 1 GB sob importação +
        # cotação) e o regulador, sem leitura, seguia com 1 executor. Sem
        # comunicação com o banco, ou com ele respondendo devagar demais, a
        # carga PARA até a próxima avaliação; não insiste num banco caído.
        try:
            ativas = int(self.fila.cotacoes_ativas())
        except Exception:  # noqa: BLE001 — sem leitura, prudência: pausa
            return MODO_PAUSA, ["banco_sem_leitura", *motivos]
        latencia = self.relogio() - inicio
        if latencia > self.latencia_pausa_s:
            return MODO_PAUSA, [f"latencia_banco {latencia:.1f}s", *motivos]
        if latencia > self.latencia_lenta_s:
            motivos.append(f"latencia_banco {latencia:.1f}s")
        if ativas > 0:
            if not motivos:
                self._itens = self._itens_da_cotacao()
            if any(self._itens):
                motivos.append("itens_sem_preco")
            return MODO_COTACAO, [f"cotacoes {ativas}", *motivos]
        if self.relogio() < self._lento_ate:
            motivos.append("gravacao_lenta")
        # 429 NAO entra aqui: e de UMA fonte e freia so a pista dela
        # (`executores(host)`). 29/11/2026: o 429 do Compras.gov punha as duas
        # pistas em 1 executor e o PNCP, sem 429 nenhum, parava junto.
        timeouts = self._recentes(self._etimeout, 600)
        if timeouts >= self.timeouts_pausa:
            return MODO_PAUSA, [f"timeout_gravacao {timeouts}", *motivos]
        if timeouts >= self.timeouts_gravacao:
            motivos.append(f"timeout_gravacao {timeouts}")
        if motivos:
            return MODO_BANCO_LENTO, motivos
        hora = (self.agora() - timedelta(hours=3)).hour
        noturno = hora >= self.noite_de or hora < self.noite_ate
        return (MODO_NOITE if noturno else MODO_DIA), []

    def _itens_da_cotacao(self) -> tuple[int, int]:
        """O que há na fila para os itens sem preço, ou (0, 0) quando não é
        hora de acelerar: banco ou CPU sob pressão, ou o recurso desligado."""
        cpu = self.adaptativo.cpu_media if self.adaptativo is not None else None
        if self.adaptativo is not None and self.cpu is not None and cpu is None:
            return 0, 0        # acabou de subir: a 1ª leitura de CPU não mede nada
        if (self.executores_na_cotacao <= 1
                or self.relogio() < self._lento_ate
                or self._recentes(self._etimeout, 600)
                or (cpu is not None and cpu > self.adaptativo.cpu_alto)):
            return 0, 0
        try:
            return self.fila.itens_na_fila()
        except Exception:  # noqa: BLE001 — sem leitura, a regra antiga
            return 0, 0

    def lendo_itens(self) -> bool:
        """Cotação viva com contratação de item sem preço esperando na fila."""
        return self.modo() == MODO_COTACAO and self._itens[0] > 0

    def executores(self, host: str | None = None, *, contratacoes: bool = False) -> int:
        """`contratacoes`: a pista que lê as contratações, a única acelerada
        durante a cotação."""
        base = self._executores(self.modo())
        if contratacoes and self.lendo_itens():
            nivel = self.adaptativo.nivel if self.adaptativo is not None else 0
            base = max(1, min(self.executores_na_cotacao, self.teto(),
                              nivel or self.concorrencia))
        if self.ritmo is not None:
            # adaptativo: o 429 é da TAXA da fonte (`RitmoAdaptativo`), não
            # da concorrência — não derruba a pista a 1 executor
            return base
        return min(base, 1) if host and self.rajada(host) else base

    def rajada(self, host: str) -> bool:
        """429 em rajada nesta fonte (>= `rajada_429` em `janela_429_s`)."""
        with self._trava:
            fila = self._e429.get(host)
            return bool(fila) and self._recentes(fila, self.janela_429_s) >= self.rajada_429

    def _executores(self, modo: str) -> int:
        if modo == MODO_PAUSA:
            return 0
        if modo == MODO_COTACAO:
            return 1
        if self.adaptativo is not None and self.adaptativo.nivel > 0:
            # pressão moderada (banco lento, CPU) desce o nível aos poucos
            return max(1, min(self.teto(), self.adaptativo.nivel))
        if modo == MODO_BANCO_LENTO:
            return 1
        # dia e noite usam o teto inteiro: quem freia é o USO real (cotação viva,
        # pressão no banco/VPS, 429), não o relógio (29/11/2026: domingo de
        # manhã, sem cotação, metade dos executores parada). A noite só
        # acelera o ritmo (`fator`).
        return self.teto()

    def teto(self) -> int:
        """Executores por pista: o do controle (0058, ajustável sem
        reiniciar), nunca acima das threads que o processo abriu."""
        teto = self._teto_controle or self.concorrencia
        return max(1, min(self.concorrencia, int(teto)))

    def fator_de_ritmo(self, host: str | None = None) -> float:
        modo = self.modo()
        if modo == MODO_PAUSA:
            return 0.0
        if self.adaptativo is not None and modo == MODO_BANCO_LENTO:
            fator = 1.0     # a pressão já desce a concorrência; a taxa é do 429
        else:
            fator = float(self.fator.get(modo, 1.0))
        if modo == MODO_COTACAO and host == HOST_PNCP and any(self._itens):
            # também com a fila vazia e contratações ainda em leitura: sem
            # isto, as últimas se arrastariam a 30%
            fator = max(fator, FATOR_ITENS_NA_COTACAO)
        if self.ritmo is not None:
            return fator * (self.ritmo.fator(host) if host else 1.0)
        if host and self.rajada(host):
            fator = min(fator, float(self.fator.get(MODO_BANCO_LENTO, 0.3)))
        return fator

    def registrar_http(self, motivo: str, host: str = "") -> None:
        if motivo == "429":
            with self._trava:
                fila = self._e429.setdefault(host, collections.deque())
                fila.append(self.relogio())
                if len(fila) == self.rajada_429:
                    _log({"evento": "regulador", "rajada_429": host,
                          "janela_s": self.janela_429_s})

    def registrar_falha_gravacao(self, mensagem: str) -> None:
        texto = mensagem.lower()
        if "timeout" in texto or "57014" in texto or "canceling statement" in texto:
            with self._trava:
                self._etimeout.append(self.relogio())
                self._avaliado_em = float("-inf")

    def registrar_gravacao(self, segundos: float, linhas: int = 0) -> None:
        """Lote de gravação lento: 10 min de ritmo reduzido. O limite cresce
        com o lote (20 ms por linha): 500 linhas com o gatilho da enxuta não
        são banco lento a 6 s (29/11/2026, produção)."""
        if segundos > max(self.gravacao_lenta_s, 0.02 * linhas):
            with self._trava:
                self._lento_ate = self.relogio() + 600
                self._avaliado_em = float("-inf")


# Três grupos de executores (03/12/2026): a descoberta saiu da pista das
# contratações. Juntas, reservavam pela mesma prioridade e a descoberta — 1
# chamada traz 50 contratações; cada contratação custa ~6,6 chamadas — enchia
# a fila mais rápido do que ela era lida (pendentes de 78 mil para 182 mil em
# três dias). Agora a descoberta tem UM executor com teto próprio
# (`DESCOBERTA_REQ_POR_S`) e as contratações, os demais. O orçamento do host
# continua um só (o mesmo `Limitador` por processo): a divisão não aumenta a
# carga sobre o PNCP.
PISTAS = (("comprasgov_lote",), ("pncp_contratacao",), ("pncp_descoberta",))
# 04/12/2026, medido: a API de CONSULTA do PNCP leva 25–46 s por página (de
# 10 ou de 50 contratações), e 4 pedidos simultâneos levaram 31–37 s cada —
# a demora é do servidor, não fila. Com UM executor a descoberta fazia ~90
# páginas/h e as 18 mil partições vencidas levariam meses. Quatro executores
# escondem a latência; o teto da PISTA continua 0,5 req/s (dividido entre eles).
EXECUTORES_DA_PISTA = {"comprasgov_lote": 3, "pncp_descoberta": 4}
DESCOBERTA_REQ_POR_S = 0.5


@dataclass
class Servico:
    """
    Uma PISTA de trabalho: as fontes que ela reserva (`fontes_da_pista`). O
    processo roda uma pista por host em threads separadas (`rodar_pistas`):
    o 429 do PNCP dorme a pista do PNCP e não para o Compras.gov. Um
    escritor só: todas as pistas usam o MESMO `dono`, e só o líder vigente
    (`precos_pncp_liderar`) reserva.
    """

    fila: Fila
    lote: ComprasGovLote | None
    armazem: object
    pncp: PncpItemAItem | None = None
    dono: str = field(default_factory=lambda: f"{socket.gethostname()}:{os.getpid()}")
    ocioso_s: float = 60.0
    dormir: Callable[[float], None] = time.sleep
    fontes_da_pista: tuple | None = None
    campanha: str | None = None      # com campanha, esta pista cria o plano do dia
    req_por_s: float | None = None   # orçamento próprio; None = o do controle
    regulador: "Regulador | None" = None   # controle adaptativo (cotação x madrugada)
    executor: int = 0                # posição deste executor na pista (0 = o primeiro)
    # idas ao banco por tarefa (29/11/2026: 345 contratações/h, 10,4 s cada, só
    # 3,2 s de trabalho; o resto era liderar + controle + reservar UMA, por
    # HTTPS, a cada tarefa): reserva em lote, liderança renovada a cada terço
    # do lease, controle em cache
    reserva: int = 1                 # tarefas por reserva
    teto_req_por_s: float | None = None   # teto PRÓPRIO desta pista, abaixo do host
    controle_s: float = 30.0         # cache do controle (pausa vale em ≤ 30 s)
    relogio: Callable[[], float] = time.monotonic
    _planejado_em: date | None = None
    _lider_ate: float = float("-inf")
    _controle: tuple = (float("-inf"), {})
    _reservas: int = 0

    @property
    def fontes(self) -> list[str]:
        if self.fontes_da_pista:
            return list(self.fontes_da_pista)
        return list(FONTES) if self.pncp is not None else ["comprasgov_lote"]

    def _hosts(self) -> list[str]:
        hosts = []
        if self.lote is not None:
            hosts.append(urllib.parse.urlsplit(DADOS_ABERTOS).netloc)
        if self.pncp is not None:
            hosts.append(urllib.parse.urlsplit(PNCP_API).netloc)
        return hosts

    def _http(self) -> list[ClienteHttp]:
        return [x.http for x in (self.lote, self.pncp) if x is not None]

    def planejar(self, hoje: date | None = None) -> int:
        hoje = hoje or date.today()
        if not self.campanha or self._planejado_em == hoje:
            return 0
        novas = self.fila.criar(plano_do_dia(self.campanha, hoje=hoje))
        self._planejado_em = hoje
        _log({"evento": "plano_do_dia", "campanha": self.campanha, "dia": hoje,
              "novas": novas})
        return novas

    def _liderar(self) -> bool:
        agora = self.relogio()
        if agora < self._lider_ate:
            return True
        if not self.fila.liderar(self.dono, LEASE_S):
            self._lider_ate = float("-inf")
            return False
        self._lider_ate = agora + LEASE_S / 3
        return True

    def _ler_controle(self) -> dict:
        lido_em, controle = self._controle
        # pausado, relê sempre: retomar vale na hora; só a pausa espera o cache
        if controle.get("pausado") or self.relogio() - lido_em >= self.controle_s:
            controle = self.fila.controle()
            self._controle = (self.relogio(), controle)
        return controle

    def passo(self) -> int:
        """Um ciclo: liderar, reservar, executar. Devolve tarefas executadas."""
        if not self._liderar():
            return 0
        controle = self._ler_controle()
        if controle.get("pausado"):
            return 0
        self.planejar()
        fator = 1.0
        if self.regulador is not None:
            # cotação de usuário rodando: menos executores e ritmo menor; de
            # madrugada, todos e mais rápido (o regulador decide, por minuto)
            host = (self._hosts() or [None])[0]
            if self.executor >= self.regulador.executores(
                    host, contratacoes="pncp_contratacao" in self.fontes):
                return 0
            fator = self.regulador.fator_de_ritmo(host)
        proprio = self.req_por_s
        if proprio and controle.get("req_por_s_lote"):
            # 0060: o ritmo do Compras.gov também se ajusta pelo controle, sem
            # reiniciar (a divisão do orçamento entre as fontes é medida)
            proprio = float(controle["req_por_s_lote"])
        if proprio:
            # orçamento fixo da fonte (Compras.gov): a madrugada não o dobra —
            # 03/12/2026, o dobro noturno vinha junto com rajadas de 429
            fator = min(fator, 1.0)
        # ritmo por host: a pista com orçamento próprio (`req_por_s`) usa o
        # dela; as demais, o do controle (ajustável sem reiniciar)
        ritmo = (proprio or controle.get("req_por_s") or 0) * fator
        if ritmo:
            for host in self._hosts():
                for http in self._http():
                    http.limitador.definir_ritmo(host, float(ritmo))
        feitas = 0
        inicio, chamadas = self.relogio(), sum(h.chamadas for h in self._http())
        try:
            feitas = self._executar_reservadas()
        finally:
            if self.teto_req_por_s and feitas:
                # teto próprio: dorme o que faltar para a média da pista não
                # passar dele (o limitador do host segue valendo por cima)
                feitas_chamadas = sum(h.chamadas for h in self._http()) - chamadas
                falta = feitas_chamadas / self.teto_req_por_s - (self.relogio() - inicio)
                if falta > 0:
                    self.dormir(min(falta, 300.0))
        return feitas

    def _reservar(self) -> list[dict]:
        """Fatia da atualização (0063): 1 de cada `FATIA_ATUALIZACAO` reservas
        da pista de contratações começa pela banda; vazia, a fila comum. Nas
        demais, a fila comum (a banda vem por último, pela prioridade)."""
        limite = max(1, self.reserva)
        if "pncp_contratacao" not in self.fontes:
            return self.fila.reservar(self.dono, self.fontes, limite, LEASE_S)
        if self.regulador is not None and self.regulador.lendo_itens():
            # item sem preço na cotação em curso: sem a fatia da atualização, e
            # uma por vez — em lote, a 2ª e a 3ª esperariam a 1ª acabar
            return self.fila.reservar(self.dono, self.fontes, 1, LEASE_S)
        self._reservas += 1
        if (self._reservas - 1) % FATIA_ATUALIZACAO == 0:
            tarefas = self.fila.reservar_banda(self.dono, self.fontes, limite, LEASE_S,
                                               BANDA_ATUALIZACAO)
            if tarefas:
                return tarefas
        return self.fila.reservar(self.dono, self.fontes, limite, LEASE_S)

    def _executar_reservadas(self) -> int:
        feitas = 0
        for tarefa in self._reservar():
            try:
                executar(tarefa, lote=self.lote, armazem=self.armazem, fila=self.fila,
                         pncp=self.pncp)
            except Exception as erro:  # noqa: BLE001 — a pista não morre calada
                mensagem = f"inesperado: {type(erro).__name__}: {str(erro)[:300]}"
                self.fila.concluir(tarefa, "pendente", erro=mensagem,
                                   proxima_em=_agora() + _espera(tarefa["tentativas"]))
                _log({"evento": "tarefa", "fonte": tarefa["fonte"],
                      "particao": tarefa["particao"], "estado": "pendente",
                      "erro": mensagem})
            feitas += 1
        return feitas

    def rodar(self, *, uma_vez: bool = False) -> None:
        while True:
            try:
                feitas = self.passo()
            except Exception as erro:  # noqa: BLE001 — banco fora do ar, etc.
                _log({"evento": "pista", "fontes": self.fontes,
                      "erro": f"{type(erro).__name__}: {str(erro)[:300]}"})
                feitas = 0
            if uma_vez:
                return
            if not feitas:
                self.dormir(self.ocioso_s)


def parar_limpo(fila: Fila, dono: str, sair: Callable[[int], None] = os._exit):
    """
    SIGTERM (`docker stop`): solta a liderança e sai. Medido na promoção de
    14/11/2026: sem isso o contêiner novo esperou o lease do antigo (10 min)
    parado. A tarefa em curso fica com o lease e volta pelo checkpoint — o
    que foi gravado está gravado (upsert idempotente).
    """
    def tratar(_sinal=None, _quadro=None):
        try:
            liberada = fila.liberar(dono)
        except Exception:  # noqa: BLE001 — saindo de qualquer jeito
            liberada = False
        _log({"evento": "parada", "dono": dono, "lideranca_liberada": liberada})
        sair(0)
    return tratar


# Tarefas ao mesmo tempo por pista (28/11/2026). Cada tarefa é quase só
# espera de rede (1–3 s por página), e a pista fazia uma chamada por vez: o
# orçamento de req/s do host ficava ocioso. Com N executores por pista o
# LIMITADOR (um por processo, por host) continua mandando no ritmo: a
# concorrência esconde a latência, não aumenta a carga na fonte. O teto
# protege o banco (cada executor tem a sua conexão) e o VPS de 1 vCPU.
# 03/12/2026 (0060): até 32. O executor é quase só espera de rede (116 MiB e
# 10% da vCPU com 8); quem decide quantos TRABALHAM é o controle, e o
# regulador corta para 1 ou 0 sob pressão no banco, no VPS ou na fonte.
CONCORRENCIA_MAXIMA = 32
RESERVA_PNCP = 3       # 3 × ~6 s de contratação ≪ lease de 600 s


def montar_pistas(fila, armazem, limitador: "Limitador", *, dono: str,
                  campanha: str | None, req_por_s_lote: float, concorrencia: int = 1,
                  novo_banco: Callable[[], tuple] | None = None,
                  regulador: "Regulador | None" = None) -> list[Servico]:
    """As pistas do serviço, cada uma com `concorrencia` executores. O
    primeiro executor usa o banco recebido; os demais, um cliente próprio
    (threads não dividem conexão). Só UM executor planeja o dia."""
    if not 1 <= concorrencia <= CONCORRENCIA_MAXIMA:
        raise ValueError(f"concorrência fora de 1–{CONCORRENCIA_MAXIMA}")
    servicos: list[Servico] = []
    for n, fontes in enumerate(PISTAS):
        # o dia do Compras.gov é longo e o host aceita ~2 req/s: 3 executores
        # escondem a latência (~1,4 s/chamada); mais que isso só deixava dias
        # pela metade disputando o mesmo orçamento. A descoberta tem um.
        executores = min(concorrencia, EXECUTORES_DA_PISTA.get(fontes[0], concorrencia))
        for k in range(executores):
            primeiro = n == 0 and k == 0
            fila_p, armazem_p = (fila, armazem) if primeiro or novo_banco is None                 else novo_banco()
            http = ClienteHttp(limitador)
            servicos.append(Servico(
                fila=fila_p, armazem=armazem_p, dono=dono, fontes_da_pista=fontes,
                lote=ComprasGovLote(http) if "comprasgov_lote" in fontes else None,
                pncp=PncpItemAItem(http) if "comprasgov_lote" not in fontes else None,
                campanha=campanha if primeiro else None,
                req_por_s=req_por_s_lote if "comprasgov_lote" in fontes else None,
                # o dia do Compras.gov é longo (milhares de compras): um por vez;
                # a contratação do PNCP é curta (3 chamadas): três por reserva
                reserva=RESERVA_PNCP if "pncp_contratacao" in fontes else 1,
                teto_req_por_s=(DESCOBERTA_REQ_POR_S / executores
                                if "pncp_descoberta" in fontes else None),
                regulador=regulador, executor=k))
    return servicos


def rodar_pistas(servicos: list[Servico]) -> None:
    threads = [threading.Thread(target=s.rodar, name="+".join(s.fontes), daemon=True)
               for s in servicos]
    for t in threads:
        t.start()
    # a imagem em execução fica no log (o script passa `GOVCONECT_IMAGEM`) e a
    # versão do código, no checkpoint de cada tarefa lida (`versao`)
    _log({"evento": "inicio", "versao": VERSAO, "imagem": os.environ.get("GOVCONECT_IMAGEM"),
          "pistas": {"+".join(s.fontes): sum(x.fontes == s.fontes for x in servicos)
                     for s in servicos},
          "dono": servicos[0].dono if servicos else None})
    for t in threads:
        t.join()


def total_declarado(tarefa: dict, *, lote: ComprasGovLote, pncp: PncpItemAItem) -> int:
    """O total que a fonte declara HOJE para a partição (uma chamada)."""
    if tarefa["fonte"] == "comprasgov_lote":
        dia = tarefa["particao"]
        dados = lote.http.json(_url("3_consultarResultadoItensContratacoes_PNCP_14133",
                                    pagina=1, tamanhoPagina=10,
                                    dataResultadoPncpInicial=dia, dataResultadoPncpFinal=dia))
        return _pagina_valida(dados)[1]
    rota, modalidade, dia = _particao_descoberta(tarefa["particao"])
    return int(pncp.pagina_de_publicacao(modalidade, dia, 1, rota=rota)
               .get("totalRegistros") or 0)


def reconciliar(tarefas: list[dict], *, lote: ComprasGovLote, pncp: PncpItemAItem,
                reabrir: Callable[[dict], None]) -> dict:
    """
    Janela fechada: a partição lida tem de bater com o total que a fonte
    declara agora. Divergência volta para a fila (nunca é forçada a
    fechar); falha da fonte não muda nada e fica contada.
    """
    saida = {"conferidas": 0, "batem": 0, "divergentes": [], "sem_resposta": 0}
    chave = {"comprasgov_lote": "resultados", "pncp_descoberta": "contratacoes"}
    for t in tarefas:
        if t["fonte"] not in chave or not (t.get("checkpoint") or {}).get("lido_em")                 or t["particao"].startswith("u:"):   # atualização não tem total fixo
            continue
        saida["conferidas"] += 1
        try:
            declarado = total_declarado(t, lote=lote, pncp=pncp)
        except (FalhaTransitoria, RespostaParcial):
            saida["sem_resposta"] += 1
            continue
        lido = int((t.get("totais") or {}).get(chave[t["fonte"]]) or 0)
        if declarado == lido:
            saida["batem"] += 1
        else:
            saida["divergentes"].append({"particao": t["particao"], "fonte": t["fonte"],
                                         "lido": lido, "declarado": declarado})
            reabrir(t)
    return saida


_SOMADOS = ("resultados", "recebidos", "gravadas", "inseridas", "atualizadas",
            "inalteradas", "invalidadas", "faltantes", "falhas_gravacao", "chamadas",
            "contratacoes", "itens", "enfileiradas", "reagendadas")


def relatorio(linhas: list[dict]) -> dict:
    """Por fonte/faixa: estados e a soma do que as tarefas registraram —
    recusas por motivo e tempos por fase incluídos."""
    por: dict = {}
    for t in linhas:
        chave = f"{t['fonte']}/{t['faixa']}"
        bloco = por.setdefault(chave, {"total": 0, "estados": {}, "recusadas": {},
                                       "tempos": {}, **{k: 0 for k in _SOMADOS}})
        bloco["total"] += 1
        bloco["estados"][t["estado"]] = bloco["estados"].get(t["estado"], 0) + 1
        if (t.get("checkpoint") or {}).get("lido_em"):
            bloco["lidas"] = bloco.get("lidas", 0) + 1
        totais = t.get("totais") or {}
        for k in _SOMADOS:
            bloco[k] += int(totais.get(k) or 0)
        for motivo, n in (totais.get("recusadas") or {}).items():
            bloco["recusadas"][motivo] = bloco["recusadas"].get(motivo, 0) + int(n)
        for fase, v in (totais.get("tempos") or {}).items():
            bloco["tempos"][fase] = round(bloco["tempos"].get(fase, 0.0) + float(v), 1)
    return por


def ritmo(linhas: list[dict], minutos: int) -> dict:
    """
    O que as tarefas confirmadas na janela fizeram, por fonte, e por minuto.
    `inseridas` é linha NOVA no índice; atualização e repetição vêm à parte.
    Erros da janela ficam listados (gravação recusada não some).
    """
    saida: dict = {"janela_min": minutos, "fontes": {}}
    for t in linhas:
        bloco = saida["fontes"].setdefault(t["fonte"], {
            "tarefas": 0, "estados": {}, "recusadas": {}, "tempos": {}, "erros": {},
            **{k: 0 for k in _SOMADOS}})
        bloco["tarefas"] += 1
        bloco["estados"][t["estado"]] = bloco["estados"].get(t["estado"], 0) + 1
        totais = t.get("totais") or {}
        for k in _SOMADOS:
            bloco[k] += int(totais.get(k) or 0)
        for motivo, n in (totais.get("recusadas") or {}).items():
            bloco["recusadas"][motivo] = bloco["recusadas"].get(motivo, 0) + int(n)
        for fase, v in (totais.get("tempos") or {}).items():
            bloco["tempos"][fase] = round(bloco["tempos"].get(fase, 0.0) + float(v), 1)
        if t.get("erro"):
            chave = str(t["erro"])[:60]
            bloco["erros"][chave] = bloco["erros"].get(chave, 0) + 1
    for bloco in saida["fontes"].values():
        bloco["inseridas_por_min"] = round(bloco["inseridas"] / max(1, minutos), 2)
        bloco["atualizadas_por_min"] = round(bloco["atualizadas"] / max(1, minutos), 2)
        fases = {k: v for k, v in bloco["tempos"].items()}
        bloco["gargalo"] = max(fases, key=fases.get) if fases else None
    return saida


# ---------------------------------------------------------------------------
# CLI — roda no contêiner do worker (`python -m src.precos.pncp_integral ...`)
# ---------------------------------------------------------------------------
def _fila_do_banco():
    from .pncp_indice_servico import armazem_do_banco

    armazem = armazem_do_banco()
    return FilaSupabase(armazem._c), armazem  # noqa: SLF001 — mesmo cliente de servidor


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="pncp_integral", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="acao", required=True)
    s = sub.add_parser("plan", help="cria as partições (idempotente)")
    s.add_argument("--campanha", required=True)
    s.add_argument("--desde", default="2023-01-01")
    s.add_argument("--ate", default=None, help="padrão: ontem")
    s.add_argument("--simular", action="store_true", help="só conta, não grava")
    s.add_argument("--fontes", nargs="+", default=["comprasgov_lote"],
                   choices=["comprasgov_lote", "pncp_descoberta"])
    s = sub.add_parser("run", help="serviço contínuo (líder único, lease, heartbeat)")
    s.add_argument("--uma-vez", action="store_true")
    s.add_argument("--req-por-s", type=float, default=1.0)
    s.add_argument("--campanha", default=None,
                   help="cria sozinho o plano de cada dia novo nesta campanha")
    s.add_argument("--sem-regulador", action="store_true",
                   help="desliga o controle adaptativo (cotação primeiro, madrugada mais rápida)")
    s.add_argument("--sem-adaptativo", action="store_true",
                   help="regulador de antes: pressão cai a 1 executor, sem busca da vazão")
    s.add_argument("--sem-itens", action="store_true",
                   help="não busca no portal os itens cotados que estão sem preço "
                        "(sem eles, a fila segue só a ordem do calendário)")
    s.add_argument("--executores-na-cotacao", type=int, default=EXECUTORES_NA_COTACAO,
                   help="executores que leem as contratações dos itens sem preço enquanto "
                        "uma cotação roda, com o banco folgado; 1 volta à regra antiga")
    s.add_argument("--limite-disco-gb", type=float,
                   default=float(os.environ.get("GOVCONECT_DB_DISCO_LIMITE_GB",
                                                str(LIMITE_DISCO_PADRAO_GB))),
                   help="disco incluído no plano do banco; a carga PAUSA em 85%% dele "
                        "(no Pro o excedente cresce sozinho e é cobrado)")
    s.add_argument("--concorrencia", type=int, default=1,
                   help="tarefas AO MESMO TEMPO por pista (1–%d); o ritmo por host "
                        "continua o do limitador" % CONCORRENCIA_MAXIMA)
    s.add_argument("--req-por-s-lote", type=float, default=2.0,
                   help="orçamento do Compras.gov (medido sem 429 a 2 req/s, 14/11/2026); "
                        "o PNCP segue o `req_por_s` do controle")
    s = sub.add_parser("ritmo", help="o que a janela fez, por fonte e por minuto")
    s.add_argument("--minutos", type=int, default=30)
    s = sub.add_parser("status", help="relatório por fonte/faixa/estado em JSON")
    s.add_argument("--campanha", default=None)
    s = sub.add_parser("pause")
    s.add_argument("--motivo", required=True)
    sub.add_parser("resume")
    s = sub.add_parser("reconcile", help="confere totais lidos x declarados, janela fechada")
    s.add_argument("--campanha", required=True)
    s.add_argument("--desde", required=True)
    s.add_argument("--ate", required=True)
    s.add_argument("--req-por-s", type=float, default=1.0)
    s = sub.add_parser("retry-failed", help="reabre falha/quarentena/parcial (sem reset global)")
    s.add_argument("--campanha", default=None)
    s.add_argument("--fonte", default=None)
    s.add_argument("--estados", nargs="+", default=["falha"],
                   choices=["falha", "quarentena", "parcial"])
    s.add_argument("--todas", action="store_true",
                   help="obrigatório sem --campanha e sem --fonte")
    a = p.parse_args(argv)

    if a.acao == "plan":
        ate = date.fromisoformat(a.ate) if a.ate else date.today() - timedelta(days=1)
        desde = date.fromisoformat(a.desde)
        tarefas = []
        if "comprasgov_lote" in a.fontes:
            tarefas += plano_comprasgov(a.campanha, ate=ate, desde=desde)
        if "pncp_descoberta" in a.fontes:
            tarefas += plano_pncp(a.campanha, ate=ate, desde=desde)
        resumo = {"tarefas": len(tarefas),
                  "recentes": sum(t["faixa"] == "recente" for t in tarefas),
                  "atualizacao": sum(t["faixa"] == "atualizacao" for t in tarefas),
                  "historicas": sum(t["faixa"] == "historico" for t in tarefas)}
        if not a.simular:
            fila, _ = _fila_do_banco()
            resumo["novas"] = fila.criar(tarefas)
        print(json.dumps(resumo, ensure_ascii=False))
        return 0
    if a.acao == "retry-failed" and not (a.campanha or a.fonte or a.todas):
        print("recusado: sem --campanha nem --fonte reabre a fila inteira; use --todas")
        return 2
    fila, armazem = _fila_do_banco()
    if a.acao == "run":
        limitador = Limitador(a.req_por_s)
        dono = f"{socket.gethostname()}:{os.getpid()}"
        regulador = None
        if not a.sem_regulador:
            if a.sem_adaptativo:
                regulador = Regulador(fila, concorrencia=a.concorrencia,
                                      executores_na_cotacao=a.executores_na_cotacao, sinais=[
                    sinal_saude_do_banco(fila, limite_disco_gb=a.limite_disco_gb),
                    sinal_disco_local(),
                    sinal_carga_do_host(),
                    sinal_memoria_do_host(),
                ])
            else:
                # 03/12/2026: CPU moderada é do controle adaptativo; os sinais
                # ficam para a pressão do banco e para o CRÍTICO (pausa na hora)
                regulador = Regulador(
                    fila, concorrencia=a.concorrencia, reavaliar_s=REAVALIAR_ADAPTATIVO_S,
                    executores_na_cotacao=a.executores_na_cotacao,
                    adaptativo=Adaptativo(), ritmo=RitmoAdaptativo(), cpu=cpu_do_host(),
                    sinais=[
                        sinal_saude_do_banco(fila, limite_disco_gb=a.limite_disco_gb,
                                             alerta=AlertaCapacidade(a.limite_disco_gb)),
                        sinal_disco_local(),
                        sinal_carga_do_host(limite_por_cpu=SATURACAO_GRAVE_POR_CPU, nivel=PAUSA),
                        sinal_memoria_do_host(),
                        sinal_memoria_do_host(minimo_livre=0.03, nivel=PAUSA),
                    ])
            OBSERVADORES_DE_GRAVACAO.append(regulador.registrar_gravacao)
            OBSERVADORES_DE_FALHA_GRAVACAO.append(regulador.registrar_falha_gravacao)
            OBSERVADORES_DE_HTTP.append(regulador.registrar_http)
        servicos = montar_pistas(fila, armazem, limitador, dono=dono, campanha=a.campanha,
                                 req_por_s_lote=a.req_por_s_lote,
                                 concorrencia=a.concorrencia, novo_banco=_fila_do_banco,
                                 regulador=regulador)
        if a.campanha and not a.sem_itens:
            from . import pncp_prioridade
            fila_i, armazem_i = _fila_do_banco()   # threads não dividem conexão
            servicos.append(pncp_prioridade.montar(fila_i, armazem_i, campanha=a.campanha,
                                                   dono=dono, regulador=regulador))
        if a.uma_vez:
            for servico in servicos:
                servico.rodar(uma_vez=True)
            return 0
        signal.signal(signal.SIGTERM, parar_limpo(fila, dono))
        rodar_pistas(servicos)
        return 0
    if a.acao == "ritmo":
        print(json.dumps(ritmo(fila.recentes(a.minutos), a.minutos), ensure_ascii=False,
                         indent=2))
        return 0
    if a.acao == "status":
        print(json.dumps({"controle": fila.controle(),
                          "partições": relatorio(fila.resumo(a.campanha))},
                         ensure_ascii=False, default=str, indent=2))
        return 0
    if a.acao == "pause":
        fila.ajustar_controle(pausado=True, motivo_pausa=a.motivo)
        return 0
    if a.acao == "resume":
        fila.ajustar_controle(pausado=False, motivo_pausa="")
        return 0
    if a.acao == "retry-failed":
        print(json.dumps({"reabertas": fila.reabrir(a.campanha, a.estados, a.fonte)}))
        return 0
    if a.acao == "reconcile":
        http = ClienteHttp(Limitador(a.req_por_s))
        alvo = [t for t in fila.resumo_completo(a.campanha)
                if a.desde <= t["particao"].split(":")[-1] <= a.ate]
        resultado = reconciliar(alvo, lote=ComprasGovLote(http), pncp=PncpItemAItem(http),
                                reabrir=fila.reabrir_uma)
        print(json.dumps(resultado, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
