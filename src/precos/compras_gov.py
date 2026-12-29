"""
Adapter do Compras.gov.br — Dados Abertos.

Contrato verificado contra o servidor real em 04/09/2026, não deduzido da
documentação. Dois caminhos, e é a existência dos DOIS que permite ao
módulo aceitar CATMAT sem exigi-lo:

1. **com código** — `/modulo-pesquisa-preco/1_consultarMaterial`, que
   exige `tipo` (`codigoItemCatalogo`|`codigoPdm`) e `codigo`. É o
   caminho preferencial: série de preços praticados do item exato, e
   traz `capacidadeUnidadeFornecimento`, que é o único dado capaz de
   autorizar a conversão de caixa para unidade;

2. **sem código** — `/modulo-contratacoes/2_consultarItensContratacoes_PNCP_14133`,
   que exige apenas a janela de datas e devolve, no MESMO registro, a
   descrição em texto livre, a unidade, a quantidade, o preço homologado
   e o código de catálogo quando existe. É o caminho que atende quem
   chega com código interno do município, como as planilhas reais.

Medido em 500 itens de contratações (01–07/08/2025): 100% têm descrição,
98% têm `codItemCatalogo` e 90% têm preço homologado. O corpus federal é
bem catalogado — o descasamento está do lado do usuário, e é ele que o
caminho 2 resolve.

Nenhum endpoint desta API oferece busca textual livre; a filtragem por
descrição é feita aqui, sobre o que a janela devolveu.
"""

from __future__ import annotations

import contextvars
import json
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

from . import origem
from .fontes import (PAGINA_MAXIMA, PAGINA_MINIMA, Consulta,
                     FontePesquisaPreco, ResultadoBusca)
from .modelo import (Fonte, NaturezaValor, Referencia, data_do_resultado, para_data,
                     para_decimal)

BASE = "https://dadosabertos.compras.gov.br"

FONTE_PRECOS = Fonte(
    id="compras_gov_precos",
    nome="Compras.gov.br — Preços Praticados",
    tipo="sistema_oficial",
)
FONTE_ITENS = Fonte(
    id="compras_gov_itens",
    nome="Compras.gov.br — Itens de Contratações (Lei 14.133)",
    tipo="contratacao_similar",
)

# Retentativa curta e com recuo. O objetivo não é insistir até passar — é
# atravessar um 429 ou um 5xx momentâneo sem derrubar a pesquisa inteira.
TENTATIVAS = 3
RECUO_INICIAL_S = 1.0
TIMEOUT_S = 30
# Chamadas SIMULTÂNEAS ao Compras.gov no processo (28/11/2026): o lote passou
# a processar itens em paralelo, e sem teto N itens virariam N rajadas na
# fonte pública. O valor é o medido sem 429 nem aumento de latência
# (docs/pesquisa-precos-2026-11/E_ESTABILIDADE_E_PARALELO.md).
SIMULTANEAS = 4
_VAGAS = threading.BoundedSemaphore(SIMULTANEAS)

# Tempo do Compras.gov POR ITEM na passada principal do lote (14/12/2026):
# medido 52 s de 61 s da busca de um item (índice 1,8 s, BPS 0,4 s). Com a
# flag `precos_compras_gov_prazo_no_lote`, o worker põe o prazo neste
# contexto; o que não couber vira consulta ADIADA e é buscado na rodada de
# recuperação, sem prazo. Fora do lote (ou sem flag) nada muda.
PRAZO_NO_LOTE_S = 15.0
PRAZO_NO_LOTE: contextvars.ContextVar[float | None] = contextvars.ContextVar(
    "compras_gov_prazo_no_lote", default=None)
_LIMITE = threading.local()


def _restante() -> float | None:
    """Segundos que faltam para o prazo do item nesta thread (None = sem prazo)."""
    ate = getattr(_LIMITE, "ate", None)
    return None if ate is None else ate - time.monotonic()

# Busca pela DESCRIÇÃO: quantos grupos do catálogo (PDM) consultar. Uma
# página de 500 compras por PDM sai em ~1,6 s (medido em 14/10/2026: 180
# dias de "papel para impressão formatado" = 1.173 compras; de "clipe",
# 1.498).
PDMS_POR_ITEM = 2
# Textos que inferem grupo do catálogo numa busca: o termo digitado (e
# sinônimos, se houver) mais a descrição. Teto para o custo não crescer.
MAX_TEXTOS_DE_BUSCA = 3


def _sem_acento(texto: str) -> str:
    base = unicodedata.normalize("NFKD", (texto or "").upper())
    return "".join(c for c in base if not unicodedata.combining(c))


def _tokens(texto: str) -> set[str]:
    """
    Palavras significativas de uma descrição.

    Descarta ruído de catálogo ("ESPECIFICAÇÃO", "TIPO") e tokens de 1–2
    letras, que casariam com qualquer coisa. É filtragem grosseira e
    determinística de propósito: o ranqueamento fino é da Fase 2.
    """
    ruido = {"ESPECIFICACAO", "ESPECIFICACOES", "TIPO", "MATERIAL", "COM",
             "SEM", "PARA", "DE", "DA", "DO", "EM", "OU", "E", "A", "O",
             "APLICACAO", "CARACTERISTICAS", "ADICIONAIS", "COR"}
    palavras = _sem_acento(texto).replace(",", " ").replace(";", " ").split()
    return {p.strip(".:") for p in palavras
            if len(p.strip(".:")) > 2 and p.strip(".:") not in ruido}


def _casa(procurados: set[str], do_registro: set[str]) -> bool:
    """
    Metade dos termos significativos presentes basta para ser candidato.

    Piso grosseiro e deliberado: aqui só se decide quem ENTRA na lista.
    O ranqueamento fino, que é quem de fato separa PASTA de PASTA
    CATÁLOGO, é da Fase 2 e continua determinístico.
    """
    if not procurados:
        return False
    return len(procurados & do_registro) * 2 >= len(procurados)


class ComprasGovAdapter(FontePesquisaPreco):
    """Consulta o Compras.gov e devolve referências normalizadas."""

    fonte = FONTE_ITENS

    def __init__(self, abrir_url=None, catalogo=None, *,
                 grupo_por_nome: bool = False) -> None:
        # flag `precos_grupo_por_nome`: ver `nomes_do_catalogo`
        self.grupo_por_nome = grupo_por_nome
        # injetável para que os testes rodem sobre fixtures reais sem
        # depender da internet (§48)
        self._abrir = abrir_url or self._abrir_url
        # resposta por URL, da vida da instância (uma execução do item): a
        # fase seguinte da expansão não repete a consulta da anterior
        self._memoria: dict[str, dict] = {}
        self.reaproveitadas = 0
        # Catálogo da busca por descrição. Com transporte injetado e sem
        # catálogo, o catálogo usa o MESMO transporte e nenhum disco: um
        # teste nunca sai para a internet por um caminho que esqueceu.
        if catalogo is None and abrir_url is not None:
            from .catalogo import Catalogo

            catalogo = Catalogo(abrir_url=abrir_url, arquivo_indice=None)
        self._catalogo = catalogo

    # ------------------------------------------------------------------
    # transporte
    # ------------------------------------------------------------------
    def _abrir_url(self, url: str) -> str:
        requisicao = urllib.request.Request(
            url, headers={"Accept": "application/json",
                          "User-Agent": "GovDocs/pesquisa-precos"})
        restante = _restante()
        espera = TIMEOUT_S if restante is None else max(1.0, min(TIMEOUT_S, restante))
        with urllib.request.urlopen(requisicao, timeout=espera) as resposta:
            return resposta.read().decode("utf-8")

    def _obter(self, caminho: str, parametros: dict,
               resultado: ResultadoBusca) -> dict | None:
        """
        GET com retentativa. Devolve `None` quando desiste — e o motivo
        fica em `resultado.ocorrencias`, nunca numa exceção que sobe para
        a tela.
        """
        limpos = {k: v for k, v in parametros.items() if v not in (None, "")}
        url = f"{BASE}{caminho}?{urllib.parse.urlencode(limpos)}"
        if url in self._memoria:
            self.reaproveitadas += 1
            return self._memoria[url]
        recuo = RECUO_INICIAL_S
        for tentativa in range(1, TENTATIVAS + 1):
            restante = _restante()
            if restante is not None and restante <= 0:
                resultado.adiada = True
                resultado.falhar(
                    f"{self.fonte.nome}: tempo do lote esgotado neste item; "
                    "a consulta segue na rodada de recuperação")
                return None
            try:
                resultado.chamadas += 1
                with _VAGAS:
                    bruto = self._abrir(url)
                dados = json.loads(bruto)
                self._memoria[url] = dados
                return dados
            except urllib.error.HTTPError as erro:
                if erro.code in (429, 500, 502, 503, 504) and \
                        tentativa < TENTATIVAS:
                    time.sleep(recuo)
                    recuo *= 2
                    continue
                resultado.falhar(
                    f"{self.fonte.nome} respondeu HTTP {erro.code} em "
                    f"{caminho}")
                return None
            except TimeoutError:
                # Esgotar o tempo de leitura não é soluço de rede: é a API
                # lenta para ESTA consulta, e repetir multiplicava a espera
                # (3 × 45 s por item). Falha uma vez e segue.
                restante = _restante()
                if restante is not None and restante <= 1.0:
                    resultado.adiada = True
                resultado.falhar(
                    f"{self.fonte.nome} não respondeu em {TIMEOUT_S} s em "
                    f"{caminho}")
                return None
            except (urllib.error.URLError, OSError):
                if tentativa < TENTATIVAS:
                    time.sleep(recuo)
                    recuo *= 2
                    continue
                resultado.falhar(
                    f"{self.fonte.nome} não respondeu em {caminho}")
                return None
            except json.JSONDecodeError:
                # a API devolve texto puro em erro de validação
                resultado.falhar(
                    f"{self.fonte.nome} devolveu resposta não-JSON em "
                    f"{caminho}")
                return None
        return None

    @staticmethod
    def _tamanho_de_pagina(limite: int) -> int:
        """A API recusa fora de 10..500 — respeitar é do adapter."""
        return max(PAGINA_MINIMA, min(limite, PAGINA_MAXIMA))

    # ------------------------------------------------------------------
    # caminhos de busca
    # ------------------------------------------------------------------
    def pesquisar(self, consulta: Consulta) -> ResultadoBusca:
        """A busca do item, com o prazo do lote quando o worker o pôs
        (`PRAZO_NO_LOTE`); o prazo vale para esta thread e esta chamada."""
        prazo = PRAZO_NO_LOTE.get()
        anterior = getattr(_LIMITE, "ate", None)
        _LIMITE.ate = None if prazo is None else time.monotonic() + prazo
        try:
            return self._pesquisar(consulta)
        finally:
            _LIMITE.ate = anterior

    def _pesquisar(self, consulta: Consulta) -> ResultadoBusca:
        """
        Pelo código quando há; pela DESCRIÇÃO e especificação quando não.

        O caminho antigo por descrição pedia TODAS as contratações da
        janela e filtrava o texto aqui — medido em 14/10/2026 a partir do
        VPS, 180 dias passavam de 100 s. O caminho atual usa o catálogo
        oficial como índice: infere da descrição os CATMAT mais aderentes
        e consulta os preços praticados de cada um (~1 s por código). O
        ranqueamento de comparabilidade, depois, confronta cada
        referência com a descrição e a especificação do item.

        Código informado que não traz preço (número da planilha, código
        interno do município) cai também para a descrição.

        Termo digitado pelo servidor (`termos_alternativos`) AMPLIA a
        consulta: o grupo do catálogo passa a ser procurado pelo termo e
        pela descrição, e o código não encerra a busca. Antes o termo só
        era lido por `_por_descricao`, que não roda mais — e a busca saía
        sempre pela descrição do item (produção, 09/11/2026).
        """
        resultado = ResultadoBusca(fonte=self.fonte)
        if consulta.tem_codigo:
            self._por_codigo(consulta, resultado, avisar_vazio=False)
            resultado.codigo_confirmado = bool(resultado.referencias)
            if resultado.houve_falha or (
                    resultado.referencias and not consulta.termos_alternativos):
                return resultado
            if not resultado.referencias:
                resultado.registrar(
                    f"o código {consulta.codigo_catalogo} não trouxe preço "
                    "praticado na janela; a busca seguiu pela descrição")
        self._por_descricao_via_catalogo(consulta, resultado)
        return resultado

    def _pdms_da_consulta(self, catalogo, consulta: Consulta) -> list[dict]:
        """
        Os grupos do catálogo da consulta: primeiro os do termo digitado,
        depois os da descrição, sem repetir — no máximo `PDMS_POR_ITEM`
        por texto e `PDMS_POR_ITEM * MAX_TEXTOS_DE_BUSCA` no total, para
        o custo da busca não crescer com cada sinônimo.
        """
        def limpo(texto) -> str:
            return " ".join(str(texto or "").split())

        descricao = limpo(consulta.descricao)
        textos: list[str] = []
        for texto in map(limpo, consulta.termos_alternativos):
            if texto and texto.casefold() not in {t.casefold() for t in (*textos, descricao)}:
                textos.append(texto)
        # a descrição entra SEMPRE (o termo amplia, não substitui)
        textos = textos[:MAX_TEXTOS_DE_BUSCA - 1] + ([descricao] if descricao else [])
        pdms: list[dict] = []
        vistos: set[str] = set()
        for texto in textos:
            achados = (self._pdms_do_nome(catalogo, texto)
                       or catalogo.pdms_para(texto, PDMS_POR_ITEM))
            for pdm in achados[:PDMS_POR_ITEM]:
                if str(pdm["codigo"]) not in vistos:
                    vistos.add(str(pdm["codigo"]))
                    pdms.append(pdm)
        return pdms

    def _pdms_do_nome(self, catalogo, texto: str) -> list[dict]:
        if not self.grupo_por_nome:
            return []
        from .especificacao import nome_do_item
        from .nomes_do_catalogo import grupos

        return grupos(nome_do_item(_sem_acento(texto)), catalogo.pdms())

    def _por_descricao_via_catalogo(self, consulta: Consulta,
                                    resultado: ResultadoBusca) -> None:
        """
        Descrição → grupo do catálogo (PDM) → compras do grupo inteiro.

        Pedir o GRUPO, e não um CATMAT adivinhado, é o que torna a busca
        pela descrição confiável: vêm todas as compras daquele tipo de
        material na janela, e o ranqueamento de comparabilidade escolhe
        as que batem com a descrição e a especificação (A4, 75 g, 2/0…).
        Adivinhar o CATMAT exato errava em silêncio quando o item certo
        não tinha compra no período.
        """
        from .catalogo import ErroCatalogo, padrao

        catalogo = self._catalogo or padrao()
        try:
            pdms = self._pdms_da_consulta(catalogo, consulta)
        except ErroCatalogo as erro:
            resultado.falhar(f"{self.fonte.nome}: {erro}")
            return
        if not pdms:
            resultado.registrar(
                "nem a descrição nem o termo da busca corresponderam a um "
                "grupo do catálogo oficial (o primeiro termo deve nomear o "
                "material, ex.: \"CANETA esferográfica…\", \"ANALISADOR "
                "químico…\"); ajuste o termo ou informe o CATMAT/CATSER do item")
            return
        resultado.registrar(
            "busca pela descrição: grupo(s) do catálogo oficial — "
            + "; ".join(f"{p['nome']} (PDM {p['codigo']})" for p in pdms))
        resultado.pdms_inferidos.extend(str(p["codigo"]) for p in pdms)
        for pdm in pdms:
            self._por_pdm(consulta, pdm["codigo"], resultado)
        if not resultado.referencias and not resultado.houve_falha:
            resultado.registrar(
                "nenhuma compra registrada para esse tipo de material na "
                "janela consultada")

    def _por_pdm(self, consulta: Consulta, codigo_pdm: str,
                 resultado: ResultadoBusca) -> None:
        """Preços praticados de TODOS os itens de um PDM na janela."""
        caminho = ("/modulo-pesquisa-preco/3_consultarServico"
                   if consulta.material_ou_servico == "S"
                   else "/modulo-pesquisa-preco/1_consultarMaterial")
        dados = self._obter(caminho, {
            "pagina": 1,
            "tamanhoPagina": self._tamanho_de_pagina(consulta.limite_grupo),
            "tipo": "codigoPdm",
            "codigo": codigo_pdm,
            "estado": consulta.uf,
            "codigoMunicipio": consulta.codigo_municipio,
            "dataCompraInicio": _iso(consulta.data_inicial),
            "dataCompraFim": _iso(consulta.data_final),
        }, resultado)
        if not dados:
            return
        resultado.total_disponivel = ((resultado.total_disponivel or 0)
                                      + int(dados.get("totalRegistros") or 0))
        for bruto in dados.get("resultado") or []:
            resultado.referencias.append(
                _referencia_de_preco_praticado(bruto))

    def _por_codigo(self, consulta: Consulta, resultado: ResultadoBusca,
                    avisar_vazio: bool = True) -> None:
        """Preços praticados do item exato — o caminho mais preciso."""
        caminho = ("/modulo-pesquisa-preco/3_consultarServico"
                   if consulta.material_ou_servico == "S"
                   else "/modulo-pesquisa-preco/1_consultarMaterial")
        dados = self._obter(caminho, {
            "pagina": 1,
            "tamanhoPagina": self._tamanho_de_pagina(consulta.limite),
            "tipo": "codigoItemCatalogo",
            "codigo": consulta.codigo_catalogo,
            "estado": consulta.uf,
            "codigoMunicipio": consulta.codigo_municipio,
            "dataCompraInicio": _iso(consulta.data_inicial),
            "dataCompraFim": _iso(consulta.data_final),
        }, resultado)
        if not dados:
            return
        resultado.total_disponivel = ((resultado.total_disponivel or 0)
                                      + int(dados.get("totalRegistros") or 0))
        for bruto in dados.get("resultado") or []:
            resultado.referencias.append(
                _referencia_de_preco_praticado(bruto))
        if avisar_vazio and not resultado.referencias:
            # Zero NÃO é falha da fonte: ou o código não é CATMAT (número
            # da planilha, código interno do município), ou não houve
            # compra no período. Os dois pedem a mesma ação do servidor.
            resultado.registrar(
                f"nenhum preço praticado para o código {consulta.codigo_catalogo} "
                "na janela consultada: confira se ele é o CATMAT/CATSER do "
                "item (ou escolha um dos sugeridos)")

    def _por_descricao(self, consulta: Consulta,
                       resultado: ResultadoBusca) -> None:
        """
        Caminho SEM exigência de código.

        A API não busca por texto: pede-se a janela de datas (com a
        classe, quando conhecida) e a filtragem por descrição acontece
        aqui. É por isso que a janela padrão é curta — pedir um ano
        inteiro devolveria centenas de milhares de itens para filtrar em
        memória.
        """
        fim = consulta.data_final or date.today()
        inicio = consulta.data_inicial or (fim - timedelta(days=30))
        dados = self._obter(
            "/modulo-contratacoes/2_consultarItensContratacoes_PNCP_14133", {
                "pagina": 1,
                "tamanhoPagina": self._tamanho_de_pagina(PAGINA_MAXIMA),
                "dataInclusaoPncpInicial": _iso(inicio),
                "dataInclusaoPncpFinal": _iso(fim),
                "codItemCatalogo": consulta.codigo_catalogo,
                "codigoClasse": consulta.codigo_classe,
                "materialOuServico": consulta.material_ou_servico,
                "temResultado": "true",
            }, resultado)
        if not dados:
            return

        procurados = _tokens(consulta.descricao)
        if not procurados:
            resultado.registrar(
                "descrição do item é curta ou genérica demais para filtrar "
                "por texto — informe o CATMAT/CATSER para uma busca precisa")
            return

        # Sinônimos da camada semântica, quando houve (§8). Eles entram
        # como conjuntos ALTERNATIVOS: casar com qualquer um deles basta
        # para o registro virar candidato. Somá-los aos termos originais
        # faria o oposto do pretendido — o denominador cresceria e a
        # busca ficaria mais restrita a cada sinônimo sugerido.
        alternativos = [t for t in (_tokens(termo) for termo
                                    in consulta.termos_alternativos) if t]

        for bruto in dados.get("resultado") or []:
            texto = (bruto.get("descricaodetalhada")
                     or bruto.get("descricaoResumida") or "")
            tokens_do_registro = _tokens(texto)
            # metade dos termos significativos é um piso grosseiro e
            # deliberado: aqui só se decide quem ENTRA na lista de
            # candidatos; ranquear é trabalho da Fase 2.
            if _casa(procurados, tokens_do_registro) or any(
                    _casa(alt, tokens_do_registro) for alt in alternativos):
                resultado.referencias.append(
                    _referencia_de_item_contratado(bruto))

    def healthcheck(self) -> bool:
        resultado = ResultadoBusca(fonte=self.fonte)
        dados = self._obter("/modulo-material/1_consultarGrupoMaterial",
                            {"pagina": 1, "tamanhoPagina": PAGINA_MINIMA},
                            resultado)
        return bool(dados)


def url_de_verificacao(bruto: dict) -> str | None:
    """
    Link OFICIAL que devolve exatamente este registro de preço praticado.

    A própria API de Dados Abertos aceita filtrar por compra
    (`idCompra`) e código do item: o resultado é o registro da referência,
    com preço, órgão e fornecedor — verificado em 15/10/2026 (1 registro,
    mesmo `idItemCompra`). Serve de evidência reprodutível no relatório;
    `None` quando o registro não traz os dois identificadores.

    Página de `PAGINA_MAXIMA` (500) registros: a auditoria de 20/10/2026
    achou compra com 43 itens do mesmo CATMAT (mocho, `45323005901552026`),
    e o registro da referência ficava fora das 10 linhas que o link pedia.
    """
    compra, codigo = bruto.get("idCompra"), bruto.get("codigoItemCatalogo")
    if not compra or not codigo:
        return None
    caminho = ("3_consultarServico" if bruto.get("codigoServico")
               else "1_consultarMaterial")
    return (f"{BASE}/modulo-pesquisa-preco/{caminho}?pagina=1"
            f"&tamanhoPagina={PAGINA_MAXIMA}&tipo=codigoItemCatalogo"
            f"&codigo={codigo}"
            f"&idCompra={compra}")


def _iso(valor: date | None) -> str | None:
    return valor.isoformat() if valor else None


def _referencia_de_preco_praticado(bruto: dict) -> Referencia:
    """`1_consultarMaterial` → modelo normalizado."""
    decisao = origem.decidir_preco_praticado(bruto)
    referencia = Referencia(
        fonte=FONTE_PRECOS,
        id_externo=str(bruto.get("idCompraItem")
                       or bruto.get("idItemCompra") or ""),
        bruto=bruto,
        descricao_original=(bruto.get("descricaoDetalhadaItem")
                            or bruto.get("descricaoItem") or ""),
        unidade_original=bruto.get("siglaUnidadeFornecimento"),
        quantidade_original=decisao.quantidade,
        # o número e o campo saem da MESMA decisão (`origem`)
        valor_unitario_original=decisao.valor,
        capacidade_embalagem=para_decimal(
            bruto.get("capacidadeUnidadeFornecimento")),
        codigo_catalogo=_texto(bruto.get("codigoItemCatalogo")),
        tipo_catalogo="CATMAT",
        codigo_pdm=_texto(bruto.get("codigoPdm")),
        codigo_classe=_texto(bruto.get("codigoClasse")),
        orgao=bruto.get("nomeOrgao") or bruto.get("nomeUasg"),
        uf=bruto.get("estado"),
        municipio=bruto.get("municipio"),
        fornecedor=bruto.get("nomeFornecedor"),
        ni_fornecedor=_texto(bruto.get("niFornecedor")),
        marca=bruto.get("marca"),
        criterio_julgamento=_texto(bruto.get("criterioJulgamento")),
        modalidade=_texto(bruto.get("modalidade")),
        data_compra=para_data(bruto.get("dataCompra")),
        data_resultado=data_do_resultado(bruto)[0],
        referencia_externa=_texto(bruto.get("idCompra")),
        # O módulo "Preços Praticados" publica o que a Administração
        # efetivamente pagou — é o nome e o propósito do endpoint, e
        # `precoUnitario` é o valor da compra realizada. É a única
        # origem deste projeto cuja natureza não depende de qual campo
        # veio preenchido. Sem número utilizável, `OUTRO`: nada a compor.
        natureza_valor=decisao.natureza,
        origem_valor=decisao.para_registro(),
    )
    for motivo in decisao.motivos:
        referencia.com_motivo(motivo)
    return referencia


def _referencia_de_item_contratado(bruto: dict) -> Referencia:
    """
    `2_consultarItensContratacoes_PNCP_14133` → modelo normalizado.

    **A natureza do valor sai do campo que o preencheu**, e essa é a
    correção mais importante deste adapter.

    A versão anterior fazia `valor_unitario_original = homologado or
    estimado` e seguia adiante: quando a contratação ainda não tinha
    resultado, o `valorUnitarioEstimado` — a expectativa do órgão de
    origem — entrava como referência comum, disputava a cesta em pé de
    igualdade com preço praticado e podia formar o valor estimado da
    contratação. Havia um `motivo` registrado, mas motivo é texto: nada
    no modelo impedia o número de ser usado.

    Agora o campo escolhido carimba a natureza (`HOMOLOGADO` ou
    `ESTIMADO_ORIGEM`), e é a natureza que a cesta consulta. O valor
    estimado continua coletado, listado e auditável — o que ele não faz
    mais é entrar sozinho.
    """
    # Pacote 2.0 (16/12/2026): a natureza e o valor saíam de testes
    # diferentes (`is not None` × `or`), e um resultado de ZERO virava a
    # estimativa com rótulo de homologado. Agora é uma decisão só.
    decisao = origem.decidir_item_contratado(bruto)
    referencia = Referencia(
        fonte=FONTE_ITENS,
        id_externo=str(bruto.get("idCompraItem") or ""),
        bruto=bruto,
        descricao_original=(bruto.get("descricaodetalhada")
                            or bruto.get("descricaoResumida") or ""),
        unidade_original=bruto.get("unidadeMedida"),
        # a quantidade vem do mesmo registro da decisão; a da contratação
        # nunca substitui a do resultado (zero não é "faltou")
        quantidade_original=decisao.quantidade,
        valor_unitario_original=decisao.valor,
        # este endpoint não informa itens por embalagem; sem esse dado a
        # conversão de embalagem para unidade fica bloqueada, por regra
        capacidade_embalagem=None,
        codigo_catalogo=_texto(bruto.get("codItemCatalogo")),
        tipo_catalogo="CATSER" if bruto.get("materialOuServico") == "S"
        else "CATMAT",
        codigo_pdm=_texto(bruto.get("codigoPdm")),
        codigo_classe=_texto(bruto.get("codigoClasse")),
        orgao=_texto(bruto.get("orgaoEntidadeCnpj")),
        fornecedor=bruto.get("nomeFornecedor"),
        ni_fornecedor=_texto(bruto.get("codFornecedor")),
        criterio_julgamento=bruto.get("criterioJulgamentoNome"),
        data_resultado=data_do_resultado(bruto)[0],
        data_compra=para_data(bruto.get("dataInclusaoPncp")),
        referencia_externa=_texto(bruto.get("numeroControlePNCPCompra")),
        natureza_valor=decisao.natureza,
        origem_valor=decisao.para_registro(),
    )
    for motivo in decisao.motivos:
        referencia.com_motivo(motivo)
    return referencia


def _texto(valor) -> str | None:
    """Códigos numéricos viram texto: '5436' e 5436 são o mesmo código."""
    return None if valor in (None, "") else str(valor)
