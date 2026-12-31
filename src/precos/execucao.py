"""
Execução da pesquisa em LOTES REENTRANTES.

O problema, medido na Fase 0: não existe infraestrutura de jobs neste
projeto — nenhuma ocorrência de `threading`, `asyncio`, `celery`, `rq`,
`multiprocessing` ou `concurrent.futures` em `src/`. Tudo roda síncrono
dentro do script run do Streamlit. Com 210 itens e ~1 s por chamada
externa, uma pesquisa completa congelaria a interface por minutos, o que
o §46 proíbe.

A solução escolhida — e o §46 manda escolher explicitamente em vez de
introduzir infraestrutura em silêncio — é a **opção 1 da Fase 0**: cada
script run processa um LOTE PEQUENO de itens, grava o resultado no
banco e devolve o controle. A interface chama `st.rerun()` e o lote
seguinte começa. O progresso não mora em memória: mora no `estado` de
cada item, que já é persistido.

Isso entrega os cinco requisitos do §19 sem servidor novo:

* **checkpoint** — o estado de cada item é a marca d'água; o que já
  concluiu não é refeito;
* **retomada** — reabrir a pesquisa amanhã continua de onde parou,
  inclusive em outra máquina, porque o checkpoint é do banco e não da
  sessão;
* **retry** — item em `error` volta para a fila na rodada seguinte;
* **cancelamento** — é uma transição de estado da pesquisa, não uma
  `thread` a matar;
* **idempotência** — reprocessar o mesmo item faz `upsert` nas
  referências pela chave (item, fonte, id externo). A amostra não dobra.

O custo honesto: é mais lento que paralelizar, e cada lote paga um
rerun. Em troca, nada se perde se o navegador fechar no meio.

Este módulo é **lógica pura**: não importa Streamlit. Quem chama decide
quando rodar o próximo lote — o que o torna testável sem interface e
reutilizável por um worker externo, se um dia existir.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from . import estatistica, matching
from .estados import EstadoItem, EstadoPesquisa, estado_derivado
from .fontes import PAGINA_MAXIMA, Consulta, Desfecho, FontePesquisaPreco
from .modelo import Referencia
from .perfil import PADRAO, PerfilNormativo

# Quantos itens por script run.
#
# Não é número mágico: é o maior lote que ainda devolve a interface em
# tempo aceitável. Cada item custa ~1 s por fonte, então 5 itens × 2
# fontes ≈ 10 s de espera por rerun — perceptível, mas dentro do que uma
# barra de progresso sustenta. Lote maior congela; lote menor multiplica
# reruns e fica mais lento no total.
LOTE_PADRAO = 5

# Janela temporal da consulta: 1 ano, o período que a IN SEGES/ME 65/2021
# (art. 5º, II) admite para contratações similares — o mesmo do Banco de
# Preços. Decisão do dono em 11/11/2026; antes eram 180 dias, a validade
# das cotações adotada pelo órgão em 14/10/2026. É também o TETO: pesquisa
# gravada com janela maior consulta 365. O relatório mostra a janela
# efetiva, não a pedida. A cotação DIRETA com fornecedor segue com 6 meses
# (inciso IV, `cotacao.VALIDADE_DIAS`).
JANELA_PADRAO_DIAS = 365
JANELA_MAXIMA_DIAS = 365


def janela_efetiva(filtros: dict | None) -> int:
    """Dias consultados de fato: o pedido, limitado à validade."""
    pedida = int((filtros or {}).get("janela_dias") or JANELA_PADRAO_DIAS)
    return max(1, min(pedida, JANELA_MAXIMA_DIAS))


TIPOS_DE_CATALOGO = ("CATMAT", "CATSER")


def codigo_de_catalogo(item: dict) -> str | None:
    """
    O código do item SÓ quando ele é código de catálogo.

    A planilha do processo tem uma coluna "código" que muitas vezes é o
    número sequencial do item (1, 2, 3…). Mandar "1" à API como CATMAT
    devolvia zero registros depois de 51 s — e a pesquisa travava. Vale
    como catálogo o código com tipo declarado, ou o que tem a forma de um
    (só dígitos, 5 ou mais).
    """
    codigo = str(item.get("codigo") or "").strip()
    if not codigo:
        return None
    if str(item.get("tipo_catalogo") or "").upper() in TIPOS_DE_CATALOGO:
        return codigo
    return codigo if codigo.isdigit() and len(codigo) >= 5 else None

# Quantas referências pedir por item a cada fonte.
LIMITE_POR_FONTE = 100


@dataclass
class Progresso:
    """
    Retrato da execução, derivado do BANCO e não de memória.

    É o que a tela do §19 mostra ("Item 01 ✓ 8 preços encontrados") e é o
    que permite fechar o navegador sem perder nada.
    """

    total: int = 0
    concluidos: int = 0        # complete
    incompletos: int = 0       # incomplete
    em_revisao: int = 0        # review
    com_erro: int = 0          # error
    pendentes: int = 0         # pending/searching/matching

    @property
    def processados(self) -> int:
        return self.total - self.pendentes

    @property
    def terminou(self) -> bool:
        return self.pendentes == 0

    @property
    def fracao(self) -> float:
        """0.0–1.0 para a barra. Pesquisa sem item não é 0%, é 100%."""
        return 1.0 if not self.total else self.processados / self.total

    def resumo(self) -> str:
        partes = [f"{self.processados} de {self.total}"]
        if self.incompletos:
            partes.append(f"{self.incompletos} incompleto(s)")
        if self.com_erro:
            partes.append(f"{self.com_erro} com erro")
        return " — ".join(partes)


def progresso_de(itens: list[dict]) -> Progresso:
    """Conta os estados dos itens. Uma passada, sem consultar de novo."""
    p = Progresso(total=len(itens))
    for item in itens:
        estado = str(item.get("estado") or EstadoItem.PENDENTE.value)
        if estado == EstadoItem.COMPLETO.value:
            p.concluidos += 1
        elif estado == EstadoItem.INCOMPLETO.value:
            p.incompletos += 1
        elif estado == EstadoItem.EM_REVISAO.value:
            p.em_revisao += 1
        elif estado == EstadoItem.ERRO.value:
            p.com_erro += 1
        else:
            p.pendentes += 1
    return p


# ---------------------------------------------------------------------------
# Fila
# ---------------------------------------------------------------------------
# Estados que a rodada seguinte deve pegar. `error` está aqui porque é o
# RETRY do §19: falha técnica volta para a fila. `incomplete` NÃO está —
# ele já rodou e o mercado não tinha referência bastante; refazer sozinho
# gastaria a API para chegar ao mesmo lugar. Quem decide repetir um
# incompleto é o revisor, com "Buscar mais".
A_PROCESSAR = frozenset({
    EstadoItem.PENDENTE.value, EstadoItem.BUSCANDO.value,
    EstadoItem.CLASSIFICANDO.value, EstadoItem.ERRO.value,
})


MODOS_DE_BUSCA = ("manual", "automatico")


def modo_da_ultima_busca(eventos: list[dict]) -> dict[str, str]:
    """
    item_id → modo ("manual" | "automatico") da busca mais recente.

    `eventos` são linhas da trilha (`busca_concluida`/`busca_falhou`) com
    `item_id`, `criado_em` e `modo`. Vale o `criado_em` maior; empate (ou
    linha sem data) fica com a que veio depois na lista.
    """
    ultimo: dict[str, tuple[tuple[str, int], str]] = {}
    for posicao, linha in enumerate(eventos):
        item, modo = linha.get("item_id"), linha.get("modo")
        if not item or modo not in MODOS_DE_BUSCA:
            continue
        chave = (str(linha.get("criado_em") or ""), posicao)
        if str(item) not in ultimo or chave > ultimo[str(item)][0]:
            ultimo[str(item)] = (chave, str(modo))
    return {item: modo for item, (_, modo) in ultimo.items()}


def precisa_de_busca(item: dict, modo: str = "manual",
                     ultima_busca: str | None = None) -> bool:
    """
    O item entra no lote desta execução?

    Além de `A_PROCESSAR`, a Cotação AUTOMÁTICA pega o item cuja última
    busca foi MANUAL e que ficou sem cesta (nenhuma referência
    considerada, sem preço). A busca manual grava tudo como candidata, e o
    item cai em `incomplete` (cesta vazia não fecha o mínimo) — que o lote
    pulava. "Pesquisar" seguido de "Cotação automática" terminava em
    "0 de 0 itens" com a cesta vazia (produção, 09/11/2026).

    Se a última busca já foi automática, o item fica de fora, como diz
    `A_PROCESSAR`: a regra da cesta já rodou sobre ele e refazer chegaria
    ao mesmo lugar. Item com cesta não é refeito, e a decisão de pessoa
    sobre qualquer referência é preservada pela própria `pesquisar_item`.
    """
    estado = str(item.get("estado") or EstadoItem.PENDENTE.value)
    if estado in A_PROCESSAR:
        return True
    if modo != "automatico" or ultima_busca != "manual" \
            or estado not in (EstadoItem.EM_REVISAO.value, EstadoItem.INCOMPLETO.value):
        return False
    if item.get("preco_estimado") not in (None, ""):
        return False
    gravado = item.get("estatisticas") or {}
    return int(gravado.get("consideradas") or gravado.get("selecionadas") or 0) == 0


def precisa_de_reprocesso(item: dict) -> bool:
    """
    Pendente: o item ainda NÃO tem preço proposto defensável — nunca rodou,
    falhou, ficou incompleto, ou está em revisão sem preço ou com o CV
    reprovado. Item concluído (aceito pelo servidor) nunca é pendente. O
    que já tem preço proposto fica como está: o servidor reabre ou busca o
    item à mão se quiser mudar.
    """
    estado = str(item.get("estado") or EstadoItem.PENDENTE.value)
    if estado == EstadoItem.COMPLETO.value:
        return False
    if estado in A_PROCESSAR or estado == EstadoItem.INCOMPLETO.value:
        return True
    if item.get("preco_estimado") in (None, ""):
        return True
    barreira = (item.get("estatisticas") or {}).get("barreira_cv") or {}
    return isinstance(barreira, dict) and barreira.get("aprovada") is False


# Desfechos de falha TRANSITÓRIA: a fonte não respondeu (toda ou parte).
# Repetir mais tarde pode mudar tudo — o worker tenta de novo, com limite.
TRANSITORIOS = frozenset({"falha_tecnica", "consulta_parcial"})


def ultima_busca_por_item(eventos: list[dict]) -> dict[str, dict]:
    """item_id → a linha da trilha da busca mais recente (com `desfecho` e
    `assinatura`, quando gravados). Empate fica com a que veio depois."""
    ultimo: dict[str, tuple[tuple[str, int], dict]] = {}
    for posicao, linha in enumerate(eventos or []):
        item = linha.get("item_id")
        if not item:
            continue
        chave = (str(linha.get("criado_em") or ""), posicao)
        if str(item) not in ultimo or chave > ultimo[str(item)][0]:
            ultimo[str(item)] = (chave, linha)
    return {item: linha for item, (_, linha) in ultimo.items()}


def reavaliar_pendencia(item: dict, ultima: dict | None, assinatura: str) -> bool:
    """
    A cotação automática volta a um item PENDENTE sozinha quando há dado
    novo aplicável: a última busca falhou de forma transitória, ou foi feita
    com outra assinatura de dados (o item mudou, entrou fonte nova, mudou a
    política de busca ou de equivalência — `cotacoes.assinatura_de_dados`).
    Item aceito nunca entra. Item com preço proposto pela automática volta
    uma vez quando a assinatura muda (a regra que montou a cesta mudou).
    """
    if ultima and ultima.get("adiadas") and \
            str(item.get("estado") or "") != EstadoItem.COMPLETO.value:
        # 14/12/2026: o Compras.gov foi cortado pelo prazo do lote nesta
        # busca — a cesta ainda não viu tudo. Volta na rodada de
        # recuperação (sem prazo), mesmo com preço proposto.
        return True
    if not precisa_de_reprocesso(item):
        # Preço proposto pela AUTOMÁTICA com regra antiga (28/11/2026): a
        # cesta pode ter referência que a equivalência ou a triagem de hoje
        # recusa — em produção, buchas de 40 × 32 mm na cesta de um item de
        # 60 × 50 mm. Volta UMA vez, com a assinatura nova. Concluído não
        # volta; preço de busca manual é do servidor; a decisão de pessoa
        # sobre cada referência continua preservada por `pesquisar_item`.
        if str(item.get("estado") or "") == EstadoItem.COMPLETO.value or not ultima:
            return False
        if str(ultima.get("modo") or "") != "automatico":
            return False
        return bool(ultima.get("assinatura")) and str(ultima.get("assinatura")) != assinatura
    if not ultima:
        return True
    if str(ultima.get("desfecho") or "") in TRANSITORIOS:
        return True
    if fonte_falhou(ultima):
        # 15/12/2026: busca anterior a #256 com fonte fora do ar gravou
        # "sem referência"/"revisar CV" e o item nunca mais voltou — na
        # cotação de 383 itens, 97 dos 251 pendentes (92 com o índice do
        # PNCP em falha). Fonte que não respondeu não é ausência de preço.
        return True
    return str(ultima.get("assinatura") or "") != assinatura


def fonte_falhou(ultima: dict | None) -> bool:
    """Alguma fonte FALHOU na busca registrada (`desfechos` da trilha)?"""
    from .fontes import Desfecho

    desfechos = (ultima or {}).get("desfechos")
    return isinstance(desfechos, dict) and Desfecho.FALHA.value in desfechos.values()


# Prioridade na fila: o que o processo largou no meio, depois o que nunca
# rodou, e a falha técnica POR ÚLTIMO. Antes o `error` entrava pela ordem
# da planilha, à frente dos pendentes: com os itens 1–5 sempre falhando,
# todo lote era [1..5] de novo e uma pesquisa de 210 itens não andava.
_PRIORIDADE = {
    EstadoItem.BUSCANDO.value: 0, EstadoItem.CLASSIFICANDO.value: 0,
    EstadoItem.PENDENTE.value: 1, EstadoItem.ERRO.value: 2,
}


def proximo_lote(itens: list[dict], tamanho: int = LOTE_PADRAO, *,
                 ja_tentados: frozenset[str] | set[str] = frozenset()
                 ) -> list[dict]:
    """
    Os próximos itens a processar: interrompidos, pendentes, falhas.

    Dentro de cada grupo, a ordem da planilha — estável de propósito: o
    servidor acompanha a barra vendo o item 1, 2, 3…

    `ja_tentados` são os itens que FALHARAM nesta execução — inclusive o
    que ficou em `searching` porque nem o registro do erro foi gravado. A
    falha técnica tem uma nova tentativa por execução (por clique em
    "Pesquisar"), não uma por lote. Sem isso, uma fonte fora do ar para
    um item faria a tela repetir a mesma chamada até o fim dos tempos.
    """
    fila = [i for i in itens
            if str(i.get("estado") or EstadoItem.PENDENTE.value) in A_PROCESSAR
            and str(i.get("id")) not in ja_tentados]
    fila.sort(key=lambda i: (
        _PRIORIDADE[str(i.get("estado") or EstadoItem.PENDENTE.value)],
        int(i.get("numero") or 0)))
    return fila[:max(1, tamanho)]


def _decimal(valor) -> Decimal | None:
    if valor is None or valor == "":
        return None
    try:
        return Decimal(str(valor))
    except (InvalidOperation, ValueError, TypeError):
        return None


def consulta_do_item(item: dict, filtros: dict | None = None,
                     termos_alternativos: tuple[str, ...] = ()) -> Consulta:
    """
    Traduz a linha do banco para a `Consulta` que os adapters entendem.

    A janela temporal entra aqui, e não no adapter, porque é decisão da
    PESQUISA (fica gravada em `filtros` e vai para o relatório), não da
    fonte.
    """
    filtros = filtros or {}
    quantidade = _decimal(item.get("quantidade"))
    hoje = filtros.get("data_base") or date.today()
    if isinstance(hoje, str):
        hoje = date.fromisoformat(hoje[:10])
    dias = janela_efetiva(filtros)
    return Consulta(
        descricao=str(item.get("descricao") or ""),
        unidade=item.get("unidade") or None,
        quantidade=float(quantidade) if quantidade is not None else None,
        codigo_catalogo=codigo_de_catalogo(item),
        tipo_catalogo=item.get("tipo_catalogo") or None,
        material_ou_servico=("S" if item.get("tipo_catalogo") == "CATSER"
                             else "M"),
        uf=filtros.get("uf") or None,
        data_inicial=hoje - timedelta(days=dias),
        data_final=hoje,
        limite=int(filtros.get("limite") or LIMITE_POR_FONTE),
        limite_grupo=int(filtros.get("limite_grupo") or PAGINA_MAXIMA),
        termos_alternativos=tuple(termos_alternativos),
    )


@dataclass
class ResultadoItem:
    """
    O que uma rodada produziu para um item.

    Carrega a `Estimativa` E as ocorrências das fontes: o §37 exige que
    "PNCP indisponível" apareça para o usuário em vez de sumir, e o §38
    quer isso na observabilidade.
    """

    item_id: str
    numero: int
    referencias: list[tuple[Referencia, matching.Comparabilidade]] = field(
        default_factory=list)
    estimativa: estatistica.Estimativa | None = None
    ocorrencias: list[str] = field(default_factory=list)
    encontradas: int = 0
    erro: str = ""
    duracao_s: float = 0.0

    # Termos que a camada semântica sugeriu, quando havia motor. Vai ao
    # relatório: o §58 exige poder responder depois "o que a IA fez
    # nesta pesquisa", e a resposta honesta é uma lista de palavras.
    termos_semanticos: list[str] = field(default_factory=list)

    # Desfecho de CADA fonte consultada, por id. É o que permite ao
    # relatório e à tela dizerem "o Compras.gov caiu; o PNCP respondeu"
    # em vez de um "houve problemas" que não ajuda ninguém a decidir se
    # vale repetir a busca.
    desfechos: dict[str, str] = field(default_factory=dict)

    @property
    def falhou(self) -> bool:
        return bool(self.erro)

    @property
    def fontes_de_preco_falharam(self) -> list[str]:
        return [fid for fid, d in self.desfechos.items()
                if d == Desfecho.FALHA.value and fid in self._de_preco]

    # Preenchido por `pesquisar_item`: quais dos ids consultados eram
    # fontes de preço. Sem isso, `desfechos` sozinho não diz se a falha
    # atingiu quem importa.
    _de_preco: frozenset = field(default_factory=frozenset, repr=False)


def pesquisar_item(item: dict, fontes: list[FontePesquisaPreco], *,
                   perfil: PerfilNormativo = PADRAO,
                   filtros: dict | None = None,
                   piso: Decimal | None = None,
                   motor_semantico=None, termos_locais: bool = False,
                   regras: str = estatistica.REGRAS_MEDIA_PADRAO,
                   politica=None, saneamento=None,
                   ja_gravadas: set[tuple[str, str]] = frozenset()
                   ) -> ResultadoItem:
    """
    O pipeline de um item, do zero à estimativa.

    Coletar → deduplicar → normalizar unidade → ranquear por
    comparabilidade → montar cesta → estimar. Nenhuma dessas etapas
    inventa nada: o que não se prova fica `None` com o motivo, e a
    estimativa sai `INCOMPLETO` em vez de sair com preço fabricado.

    **Falha de fonte não derruba o item** (§37). Cada adapter é chamado
    dentro do seu próprio `try`, e uma exceção vira ocorrência
    registrada — a pesquisa segue com as demais fontes. Só se TODAS
    falharem o item vai para `error`.

    `ja_gravadas`: (fonte, id externo) das referências que o item já tem.
    A barrada por atributo que estiver ali volta no resultado mesmo fora
    da amostra, para o status antigo ser reescrito.
    """
    filtros = filtros or {}
    inicio = time.monotonic()
    resultado = ResultadoItem(item_id=str(item.get("id") or ""),
                              numero=int(item.get("numero") or 0))

    # ------------------------------------------------------------------
    # A IA entra AQUI, e some em seguida
    # ------------------------------------------------------------------
    # É o único ponto do fluxo automático em que a camada semântica toca
    # a pesquisa, e o que ela produz são PALAVRAS. Ela não vê preço — o
    # prompt não o carrega —, não pontua referência, não escolhe cesta e
    # não calcula nada. Da linha seguinte em diante tudo é
    # determinístico.
    #
    # O pior estrago que um termo ruim causa é trazer candidato
    # irrelevante, que o matching descarta. Nunca um preço errado.
    #
    # Sem motor a lista sai vazia e o pipeline segue idêntico: a camada é
    # opcional de verdade, não um caminho feliz com fallback improvisado.
    from . import semantica
    if termos_locais:
        from .decisoes import termos_deterministicos
        termos = termos_deterministicos(item)
    else:
        termos = tuple(semantica.sugerir_termos(motor_semantico, item))
    if termos and not termos_locais:
        resultado.termos_semanticos = list(termos)
        resultado.ocorrencias.append(
            "busca ampliada com termos equivalentes sugeridos pela camada "
            f"semântica: {', '.join(termos)}")

    # A COLETA é o serviço único de busca (`busca.coletar`), o mesmo do
    # Banco de Preços manual: fontes, procedência, deduplicação, unidade
    # e comparabilidade não têm segunda implementação.
    from . import busca

    # `politica` = a MESMA da cotação unificada (`cotacoes.politica_automatica`)
    coleta = busca.coletar(item, fontes, filtros=filtros, termos=termos,
                           politica=politica)
    resultado.desfechos.update(coleta.desfechos)
    resultado.ocorrencias.extend(coleta.ocorrencias)
    resultado._de_preco = coleta.de_preco

    # ------------------------------------------------------------------
    # Falha técnica NÃO é amostra insuficiente
    # ------------------------------------------------------------------
    # A versão anterior contava exceções: `falhas == len(fontes)`. Dois
    # buracos, e os dois produziam a mesma mentira na tela.
    #
    # 1. adapter que trata o erro por dentro — e os dois tratam — nunca
    #    levantava exceção. Um HTTP 503 do Compras.gov virava
    #    `ResultadoBusca` vazio, `falhas` continuava 0, e o item saía
    #    `incomplete`: "o mercado não tinha este item". O mercado não
    #    tinha nada a ver com isso;
    # 2. contava TODAS as fontes. Com o PNCP de pé (evidência) e o
    #    Compras.gov fora (preço), `falhas != len(fontes)` e a pesquisa
    #    se dizia bem-sucedida — apesar de nenhuma fonte de preço ter
    #    respondido.
    #
    # A conta certa é sobre as fontes CAPAZES DE FORNECER PREÇO. Se
    # todas elas falharam, é falha técnica: o item volta para a fila e se
    # repete. Se responderam e não trouxeram nada, aí sim é o mercado
    # falando, e repetir amanhã dá o mesmo.
    if coleta.erro:
        resultado.erro = coleta.erro
        resultado.duracao_s = time.monotonic() - inicio
        return resultado

    resultado.encontradas = coleta.unicas
    ranqueadas = coleta.referencias
    resultado.referencias = ranqueadas

    cesta = estatistica.selecionar_cesta(
        ranqueadas, perfil,
        piso if piso is not None else estatistica.PISO_COMPARABILIDADE,
        teto=politica.teto if politica is not None else None,
        saneamento=saneamento, texto_item=str(item.get("descricao") or ""))
    barreira = None
    if politica is not None:
        # a mesma barreira do CV da cotação unificada, antes de gravar
        barreira = estatistica.aplicar_barreira_cv(cesta)
        # grava a cesta, as seguradas pelo CV, a reserva do revisor e as
        # retidas pela triagem (com o motivo técnico); o resto fica contado
        manter = ({id(r) for r in cesta.selecionadas}
                  | {id(r) for r in cesta.em_revisao_cv}
                  | {id(r) for r in (cesta.excedentes
                                     + cesta.atributo_confirmado)[:politica.reserva]}
                  | {id(r) for r in estatistica.retidas_a_gravar(
                      cesta, politica, ja_gravadas)})
        resultado.referencias = [par for par in ranqueadas
                                 if id(par[0]) in manter]
    resultado.estimativa = estatistica.estimar(
        cesta, perfil=perfil,
        metodo=str(filtros.get("metodo") or estatistica.METODO_AUTOMATICO),
        regras=regras)
    if barreira is not None:
        estatistica.registrar_barreira(resultado.estimativa,
                                       barreira.para_registro())
    resultado.duracao_s = time.monotonic() - inicio
    return resultado


# ---------------------------------------------------------------------------
# Rodada — a ponte com a persistência
# ---------------------------------------------------------------------------
def executar_lote(pesquisa: dict, itens: list[dict],
                  fontes: list[FontePesquisaPreco], repositorio, *,
                  perfil: PerfilNormativo = PADRAO,
                  tamanho: int = LOTE_PADRAO,
                  motor_semantico=None, triagem=None,
                  tentados: set[str] | None = None,
                  politica=None, saneamento=None
                  ) -> tuple[Progresso, list[str]]:
    """
    Processa um lote e PERSISTE. Devolve (progresso, linhas do relato).

    `repositorio` é injetado em vez de importado para que o motor possa
    ser exercitado sem banco — e para deixar visível que este módulo não
    conhece Supabase, só a interface do repositório.

    A ordem das escritas importa e não é acidental:

    1. o item vai para `searching` ANTES da chamada externa. Se o
       processo morrer no meio, o checkpoint mostra onde parou;
    2. as referências são gravadas ANTES da estimativa. Uma queda entre
       as duas deixa o item com as referências no banco e o estado ainda
       de trabalho — a rodada seguinte o refaz, e o `upsert` não duplica;
    3. a estimativa e o estado final vão na MESMA escrita
       (`registrar_estimativa`), para não existir item `review` sem
       preço para revisar.
    """
    filtros = dict(pesquisa.get("filtros") or {})
    # `tentados` vive na execução (a tela o guarda na sessão): o item que
    # falhar aqui não volta à fila até o próximo clique em "Pesquisar".
    tentados = tentados if tentados is not None else set()
    lote = proximo_lote(itens, tamanho, ja_tentados=tentados)
    relato: list[str] = []
    por_id = {str(i.get("id")): i for i in itens}

    for item in lote:
        item_id = str(item.get("id"))
        estado_atual = str(item.get("estado") or EstadoItem.PENDENTE.value)
        try:
            repositorio.mover_item(item_id, EstadoItem.BUSCANDO, estado_atual)
            por_id[item_id]["estado"] = EstadoItem.BUSCANDO.value

            # só com a política de amostra há referência barrada que pode
            # ficar de fora; sem ela, tudo é regravado
            ja_gravadas = set() if politica is None else {
                (str(r.get("fonte_id")), str(r.get("id_externo")))
                for r in repositorio.listar_referencias(item_id)}

            resultado = pesquisar_item(
                item, fontes, perfil=perfil, filtros=filtros,
                motor_semantico=motor_semantico,
                termos_locais=triagem is not None,
                # a regra com que a PESQUISA foi criada, não a de hoje
                regras=str(pesquisa.get("versao_regras") or
                           estatistica.REGRAS_LEGADAS),
                politica=politica, saneamento=saneamento,
                ja_gravadas=ja_gravadas)

            if resultado.falhou:
                # `desfechos` e `erro` são gravados junto do estado: sem
                # eles, ao recarregar a pesquisa amanhã ninguém distingue
                # "a fonte de preço caiu" de "o mercado não tinha o
                # item" — e só o primeiro caso justifica repetir a busca.
                repositorio.mover_item(item_id, EstadoItem.ERRO,
                                       EstadoItem.BUSCANDO,
                                       ocorrencias=resultado.ocorrencias,
                                       desfechos=resultado.desfechos,
                                       erro=resultado.erro)
                por_id[item_id]["estado"] = EstadoItem.ERRO.value
                tentados.add(item_id)
                relato.append(
                    f"Item {resultado.numero:02d}  !  {resultado.erro}")
                continue

            if resultado.referencias:
                registradas = repositorio.registrar_referencias(
                    item_id, resultado.referencias)
                if triagem is not None:
                    try:
                        triagem(pesquisa, item, registradas, repositorio)
                        resultado.ocorrencias.append(
                            "confira a análise complementar e revise as fontes")
                    except Exception:
                        resultado.ocorrencias.append(
                            "análise complementar indisponível; revise as referências")

            repositorio.mover_item(item_id, EstadoItem.CLASSIFICANDO,
                                   EstadoItem.BUSCANDO)
            linha = repositorio.registrar_estimativa(
                item_id, resultado.estimativa,
                atual=EstadoItem.CLASSIFICANDO,
                quantidade=_decimal(item.get("quantidade")))
            por_id[item_id].update(linha or {})
            relato.append(_relato(resultado))

        except Exception as exc:  # noqa: BLE001 — um item ruim não para o lote
            try:
                repositorio.mover_item(
                    item_id, EstadoItem.ERRO,
                    por_id[item_id].get("estado") or estado_atual)
                por_id[item_id]["estado"] = EstadoItem.ERRO.value
            except Exception:  # noqa: BLE001 — já estamos no caminho de erro
                pass
            tentados.add(item_id)
            relato.append(
                f"Item {int(item.get('numero') or 0):02d}  !  "
                f"falha ao processar ({type(exc).__name__})")

    return progresso_de(list(por_id.values())), relato


def _relato(resultado: ResultadoItem) -> str:
    """Uma linha no formato do §19: `Item 01  ✓  8 preços encontrados`."""
    estimativa = resultado.estimativa
    selecionadas = len(estimativa.cesta.selecionadas) if estimativa else 0
    if estimativa is not None and estimativa.concluida:
        marca, texto = "✓", (
            f"{resultado.encontradas} referência(s), {selecionadas} na cesta")
    else:
        marca, texto = "!", (
            f"{resultado.encontradas} referência(s), "
            f"{selecionadas} defensável(is) — insuficiente")
    if resultado.ocorrencias:
        texto += f" · {resultado.ocorrencias[0]}"
    return f"Item {resultado.numero:02d}  {marca}  {texto}"


def estado_apos_lote(itens: list[dict]) -> EstadoPesquisa:
    """
    Para onde a pesquisa vai depois da rodada.

    Enquanto houver item na fila ela continua `EXECUTANDO`; quando a fila
    esvazia, o estado é o que os itens disserem — e nunca o que alguém
    digitou.
    """
    return estado_derivado([EstadoItem(str(i.get("estado")
                                           or EstadoItem.PENDENTE.value))
                            for i in itens])
