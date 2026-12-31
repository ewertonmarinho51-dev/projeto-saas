"""
Serviço de Cotações — o orquestrador fino de UMA cotação.

"Cotação" é o nome que o servidor vê; a entidade é a MESMA pesquisa de
preços da migração 0021 (`pesquisas_preco` + itens + referências +
eventos). Não há segunda tabela, segunda busca nem segunda cesta:

    criar_cotacao ─┐
    salvar_item    │  repositorio (JWT do usuário, RLS, idempotência)
    pesquisar_item ┼─ busca.coletar ── cesta.recalcular_e_gravar ── estatistica
    alterar_status │
    concluir_item ─┘

`pesquisar_item` é o mesmo caminho para a busca MANUAL e para a
**Cotação automática**: a única diferença é quem marca a cesta — o
servidor, referência a referência, ou a regra determinística da cesta
automática (comparabilidade ≥ piso, natureza de preço, unidade
comprovada), sempre com revisão humana antes de concluir. Trocar de modo
no meio do trabalho não cria nada novo: as linhas são as mesmas, e a
decisão humana já gravada numa referência NUNCA é desfeita por uma busca
nova (a busca só acrescenta candidatas).

O que este módulo NÃO faz: calcular preço (é `estatistica`), decidir
cesta por IA (o Jev só sugere, ver `seletor`), desenhar tela, chamar
rede fora de `busca.coletar`.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from .. import db, governanca
from . import busca, cesta, estatistica, estados, saneamento, unidades
from . import repositorio as repo
from .estados import EstadoItem, EstadoPesquisa
from .modelo import NATUREZAS_COMPARAVEIS, StatusReferencia
from .perfil import PERFIS
from .perfil import obter as obter_perfil

MAXIMO_NOME = 255
MAXIMO_DESTINATARIO = 200
MAXIMO_RESPONSAVEL = 200
ROTULO_DO_CABECALHO = {"data_base": "Data-base", "responsavel": "Responsável"}
MODOS = ("manual", "automatico")
# Situações que só mudam por ato do revisor (ou já formaram a cesta).
DECIDIDAS = frozenset({"selected", "rejected", "warning"})


class ErroCotacao(ValueError):
    """Pedido recusado — a mensagem diz o que corrigir."""


class CotacaoImutavel(ErroCotacao):
    """Aplicada ou arquivada: mudar exige revisão nova."""


@dataclass
class Contexto:
    """Quem opera. O banco confere de novo pelo JWT (RLS); isto é a trilha."""

    auth_user_id: str
    secretaria_id: str | None = None
    processo_aberto: str | None = None


# ---------------------------------------------------------------------------
# Cotação
# ---------------------------------------------------------------------------
def criar_cotacao(ctx: Contexto, dados: dict, *,
                  idempotency_key: str = "") -> dict:
    """
    Cria a cotação ANTES de qualquer item (a identidade vem primeiro,
    U01). Nome obrigatório; o perfil normativo e a data-base ficam
    gravados e vão para o relatório. Critério percentual é opcional e só
    sinaliza.
    """
    nome = str(dados.get("nome") or "").strip()
    if not nome:
        raise ErroCotacao("dê um nome à cotação")
    if len(nome) > MAXIMO_NOME:
        raise ErroCotacao(f"o nome tem {len(nome)} caracteres; o limite é "
                          f"{MAXIMO_NOME}")
    if not ctx.auth_user_id:
        raise ErroCotacao("sua conta precisa estar vinculada ao login por "
                          "e-mail para criar uma cotação")
    perfil_id = str(dados.get("perfil_normativo") or "lei_14133")
    if perfil_id not in PERFIS:
        raise ErroCotacao("perfil normativo desconhecido")
    from .execucao import JANELA_PADRAO_DIAS, janela_efetiva

    filtros: dict = {"janela_dias": janela_efetiva(
        {"janela_dias": dados.get("janela_dias") or JANELA_PADRAO_DIAS})}
    if dados.get("uf"):
        filtros["uf"] = str(dados["uf"]).strip().upper()
    criterio = dados.get("criterio_percentual")
    if criterio:
        if estatistica.criterio_percentual_da(
                {"criterio_percentual": criterio}) is None:
            raise ErroCotacao("critério percentual inválido: elevado > 0 e "
                              "inexequível entre 0 e 100")
        filtros["criterio_percentual"] = {
            "elevado": str(criterio["elevado"]),
            "inexequivel": str(criterio["inexequivel"])}
    destino_secretaria, destino_externo = destinatario_validado(dados)
    cotacao = repo.criar_pesquisa(
        nome, auth_user_id=ctx.auth_user_id, secretaria_id=ctx.secretaria_id,
        destinatario_secretaria_id=destino_secretaria,
        destinatario_externo=destino_externo,
        processo_id=dados.get("processo_id") or None,
        objeto=str(dados.get("objeto") or "").strip(),
        responsavel=str(dados.get("responsavel") or "").strip(),
        local_referencia=str(dados.get("local_referencia") or "").strip(),
        data_base=dados.get("data_base") or date.today(),
        perfil_normativo=perfil_id, filtros=filtros,
        versao_regras=estatistica.REGRAS_MEDIA_PADRAO,
        idempotency_key=idempotency_key)
    repo.registrar_evento(
        str(cotacao["id"]), "pesquisa_criada", ator=ctx.auth_user_id,
        descricao=nome, payload={"origem": "cotacoes"},
        idempotency_key=f"criada:{idempotency_key}" if idempotency_key else "")
    return cotacao


def destinatario_validado(dados: dict, secretarias: list[dict] | None = None
                          ) -> tuple[str | None, str]:
    """
    (secretaria do município, nome de outro órgão) a gravar — no máximo um
    dos dois (0041). A secretaria tem de ser DESTE município: o gatilho da
    0041 recusa a de outro, e aqui a recusa vem com a frase certa. As duas
    vazias são válidas: o timbrado segue o vínculo de quem emite.
    """
    secretaria = str(dados.get("destinatario_secretaria_id") or "").strip() or None
    externo = " ".join(str(dados.get("destinatario_externo") or "").split())
    if secretaria and externo:
        raise ErroCotacao("escolha uma secretaria do município ou informe "
                          "outro órgão — não os dois")
    if len(externo) > MAXIMO_DESTINATARIO:
        raise ErroCotacao(f"o nome do órgão tem {len(externo)} caracteres; "
                          f"o limite é {MAXIMO_DESTINATARIO}")
    if secretaria:
        lista = (secretarias if secretarias is not None
                 else db.listar_secretarias(incluir_inativas=True))
        if not any(str(s.get("id")) == secretaria for s in lista):
            raise ErroCotacao("a secretaria escolhida não é deste município")
    return secretaria, externo


def definir_destinatario(ctx: Contexto, cotacao_id: str, dados: dict) -> dict:
    """
    Troca o órgão a que o relatório se destina. Não versiona: muda o
    timbrado das próximas emissões, não o valor — e vale também para
    cotação aplicada, porque corrigir o destinatário não muda o processo.
    """
    if not repo.obter_pesquisa(cotacao_id):
        raise ErroCotacao("cotação não encontrada ou fora do seu acesso")
    secretaria, externo = destinatario_validado(dados)
    return repo.atualizar_pesquisa(cotacao_id,
                                   destinatario_secretaria_id=secretaria,
                                   destinatario_externo=externo)


def editar_dados(ctx: Contexto, cotacao_id: str, *, data_base: date,
                 responsavel: str) -> dict:
    """
    Corrige a data-base e o responsável de uma cotação já criada. Não
    versiona nem mexe em preço: a busca corta pela data da execução.

    Aqui a trilha é parte do ato: se o evento não puder ser gravado, a
    edição é desfeita e recusada — nunca fica mudança sem registro.
    """
    atual = _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    responsavel = " ".join(str(responsavel or "").split())
    if len(responsavel) > MAXIMO_RESPONSAVEL:
        raise ErroCotacao(f"o nome do responsável tem {len(responsavel)} "
                          f"caracteres; o limite é {MAXIMO_RESPONSAVEL}")
    if data_base > hoje_da_execucao():
        raise ErroCotacao("a data-base não pode ser futura")
    antes = {"data_base": str(atual.get("data_base") or "")[:10],
             "responsavel": str(atual.get("responsavel") or "")}
    depois = {"data_base": data_base.isoformat(), "responsavel": responsavel}
    mudou = [campo for campo in depois if depois[campo] != antes[campo]]
    if not mudou:
        return atual
    linha = repo.atualizar_pesquisa(cotacao_id,
                                    **{campo: depois[campo] for campo in mudou})
    evento = repo.registrar_evento(
        cotacao_id, "cabecalho_editado", ator=ctx.auth_user_id,
        descricao="; ".join(
            f"{ROTULO_DO_CABECALHO[campo]}: {antes[campo] or 'vazio'} → "
            f"{depois[campo] or 'vazio'}" for campo in mudou),
        payload={"antes": {campo: antes[campo] for campo in mudou},
                 "depois": {campo: depois[campo] for campo in mudou}})
    if evento is None:
        repo.atualizar_pesquisa(cotacao_id, **{
            campo: antes[campo] or (None if campo == "data_base" else "")
            for campo in mudou})
        raise db.ErroBanco("A alteração não foi salva: o histórico está "
                           "indisponível.")
    return linha


def _exigir_editavel(cotacao: dict | None) -> dict:
    if not cotacao:
        raise ErroCotacao("cotação não encontrada ou fora do seu acesso")
    estado = EstadoPesquisa(str(cotacao.get("estado") or "draft"))
    if estado in estados.IMUTAVEIS:
        raise CotacaoImutavel(
            "esta cotação já foi aplicada ao processo ou arquivada; para "
            "mudar, crie uma revisão nova (a anterior fica preservada)")
    return cotacao


def ativos(itens: list[dict]) -> list[dict]:
    """Itens que não foram retirados da cotação, pela ordem do número."""
    return sorted((i for i in itens if not i.get("removido_em")),
                  key=lambda i: int(i.get("numero") or 0))


def proximo_item_para_revisao(itens: list[dict], atual_id: str) -> dict | None:
    """
    Depois de concluir `atual_id`: o próximo item ATIVO e NÃO concluído,
    pela ordem do número — primeiro os que vêm depois do atual, senão o
    primeiro pendente antes dele. `None` quando não sobra nenhum.

    Recebe o estado JÁ relido depois da conclusão (não o que a tela tinha
    antes): item que outra aba concluiu nesse meio-tempo não é sugerido.
    Item difícil não é pulado — se não está concluído, é candidato.
    """
    lista = ativos(itens)
    atual = next((i for i in lista if str(i["id"]) == str(atual_id)), None)
    numero_atual = int((atual or {}).get("numero") or 0)
    pendentes = [i for i in lista
                 if str(i["id"]) != str(atual_id)
                 and str(i.get("estado")) != EstadoItem.COMPLETO.value]
    depois = [i for i in pendentes if int(i.get("numero") or 0) > numero_atual]
    return (depois or pendentes or [None])[0]


@dataclass
class Resumo:
    """Uma linha de Minhas Cotações."""

    id: str
    nome: str
    objeto: str
    estado: str
    versao: int
    itens: int
    com_minimo: int
    pendentes: int
    valor_concluidos: Decimal
    atualizado_em: str
    vinculada: bool

    @property
    def cobertura(self) -> float:
        return 0.0 if not self.itens else self.com_minimo / self.itens


RECORTES = {
    "Em elaboração": {"draft", "queued", "running", "review"},
    "Com pendência": {"partial", "failed"},
    "Concluídas": {"completed", "applied"},
    "Arquivadas": {"archived"},
}


def listar_cotacoes(ctx: Contexto, *, busca_texto: str = "",
                    recorte: str | None = None, limite: int = 200
                    ) -> list[Resumo]:
    """Cotações que o usuário alcança (RLS), com o resumo dos itens."""
    linhas = repo.listar_pesquisas(limite=limite)
    if recorte in RECORTES:
        linhas = [l for l in linhas if str(l.get("estado")) in RECORTES[recorte]]
    elif recorte != "Todas":
        linhas = [l for l in linhas if str(l.get("estado")) != "archived"]
    termo = busca_texto.strip().casefold()
    if termo:
        linhas = [l for l in linhas
                  if termo in str(l.get("nome") or "").casefold()
                  or termo in str(l.get("objeto") or "").casefold()]
    por_cotacao: dict[str, list[dict]] = {}
    for item in repo.itens_de_varias([str(l["id"]) for l in linhas]):
        por_cotacao.setdefault(str(item["pesquisa_id"]), []).append(item)
    saida = []
    for linha in linhas:
        itens = ativos(por_cotacao.get(str(linha["id"]), []))
        minimo = obter_perfil(linha.get("perfil_normativo")).minimo_referencias
        concluidos = [i for i in itens
                      if str(i.get("estado")) == EstadoItem.COMPLETO.value]
        saida.append(Resumo(
            id=str(linha["id"]), nome=str(linha.get("nome") or ""),
            objeto=str(linha.get("objeto") or ""),
            estado=str(linha.get("estado") or ""),
            versao=int(linha.get("versao") or 1), itens=len(itens),
            com_minimo=sum(1 for i in itens
                           if (cesta.na_cesta_do_item(i) or 0) >= minimo),
            pendentes=len(itens) - len(concluidos),
            valor_concluidos=sum(
                (Decimal(str(i["preco_total"])) for i in concluidos
                 if i.get("preco_total") not in (None, "")), Decimal(0)),
            atualizado_em=str(linha.get("atualizado_em") or ""),
            vinculada=bool(linha.get("processo_id"))))
    return saida


def duplicar(ctx: Contexto, cotacao_id: str) -> dict:
    """
    Cópia para uma cotação NOVA, com os mesmos itens e nenhum preço — a
    coleta é refeita na nova data-base. (Revisão é outra coisa: mesma
    cotação lógica, `repositorio.revisar`.)
    """
    origem = repo.obter_pesquisa(cotacao_id)
    if not origem:
        raise ErroCotacao("cotação não encontrada ou fora do seu acesso")
    copia = repo.criar_pesquisa(
        f"{origem.get('nome') or 'Cotação'} (cópia)"[:MAXIMO_NOME],
        auth_user_id=ctx.auth_user_id, secretaria_id=ctx.secretaria_id,
        destinatario_secretaria_id=origem.get("destinatario_secretaria_id") or None,
        destinatario_externo=str(origem.get("destinatario_externo") or ""),
        objeto=str(origem.get("objeto") or ""),
        responsavel=str(origem.get("responsavel") or ""),
        local_referencia=str(origem.get("local_referencia") or ""),
        # a coleta é refeita: a data-base é a de hoje, não a da origem
        data_base=hoje_da_execucao(),
        perfil_normativo=str(origem.get("perfil_normativo") or "lei_14133"),
        filtros=dict(origem.get("filtros") or {}),
        versao_regras=estatistica.REGRAS_MEDIA_PADRAO)
    itens = ativos(repo.listar_itens(cotacao_id))
    if itens:
        repo.salvar_itens(str(copia["id"]), [{
            "numero": posicao, "codigo": i.get("codigo"),
            "tipo_catalogo": i.get("tipo_catalogo"),
            "descricao": i.get("descricao"), "unidade": i.get("unidade"),
            "quantidade": i.get("quantidade"), "lote": i.get("lote"),
            "uf": i.get("uf")} for posicao, i in enumerate(itens, start=1)])
    repo.registrar_evento(str(copia["id"]), "pesquisa_criada",
                          ator=ctx.auth_user_id,
                          descricao=f"duplicada de {origem.get('nome')}",
                          payload={"origem": cotacao_id})
    return copia


def arquivar(ctx: Contexto, cotacao_id: str) -> dict:
    atual = repo.obter_pesquisa(cotacao_id)
    if not atual:
        raise ErroCotacao("cotação não encontrada ou fora do seu acesso")
    linha = repo.mover_pesquisa(cotacao_id, EstadoPesquisa.ARQUIVADA,
                                atual["estado"])
    repo.registrar_evento(cotacao_id, "pesquisa_arquivada",
                          ator=ctx.auth_user_id)
    return linha


# ---------------------------------------------------------------------------
# Estado da cotação — DERIVADO dos itens, por transições declaradas
# ---------------------------------------------------------------------------
def _caminho(origem: EstadoPesquisa, destino: EstadoPesquisa
             ) -> list[EstadoPesquisa]:
    """Menor sequência de transições declaradas de `origem` a `destino`."""
    if origem == destino:
        return []
    fila = [(origem, [])]
    vistos = {origem}
    while fila:
        atual, trilha = fila.pop(0)
        for proximo in estados.TRANSICOES_PESQUISA.get(atual, ()):
            if proximo in (EstadoPesquisa.APLICADA, EstadoPesquisa.ARQUIVADA,
                           EstadoPesquisa.FALHOU):
                continue
            if proximo == destino:
                return trilha + [proximo]
            if proximo not in vistos:
                vistos.add(proximo)
                fila.append((proximo, trilha + [proximo]))
    return []


def estado_da_cotacao(itens: list[EstadoItem]) -> EstadoPesquisa | None:
    """
    O estado que os itens justificam — ou None (não mexer).

    Diferente de `estado_derivado` (que serve ao lote automático) em dois
    pontos: item ainda não pesquisado não faz a cotação "executar" —
    cotação só com itens novos continua como está —, e tudo concluído
    fica EM REVISÃO, porque concluir a cotação é ato humano.
    """
    conjunto = set(itens)
    if not conjunto or conjunto == {EstadoItem.PENDENTE}:
        return None
    if conjunto & {EstadoItem.BUSCANDO, EstadoItem.CLASSIFICANDO}:
        return EstadoPesquisa.EXECUTANDO
    if conjunto & {EstadoItem.EM_REVISAO, EstadoItem.ERRO}:
        return EstadoPesquisa.EM_REVISAO
    if conjunto & {EstadoItem.INCOMPLETO, EstadoItem.PENDENTE}:
        return EstadoPesquisa.PARCIAL
    return EstadoPesquisa.EM_REVISAO


def sincronizar_estado(cotacao_id: str) -> str:
    """
    Leva a cotação ao estado que os itens dizem (`estado_derivado`),
    passando só por transições declaradas. Nunca toca cotação aplicada
    ou arquivada e nunca a declara CONCLUÍDA — concluir é ato humano
    (`concluir_cotacao`).
    """
    cotacao = repo.obter_pesquisa(cotacao_id) or {}
    atual = EstadoPesquisa(str(cotacao.get("estado") or "draft"))
    if atual in estados.IMUTAVEIS:
        return atual.value
    # Só o ESTADO dos itens (consulta leve): em 210 itens, reler as
    # estatísticas de todos a cada passo era o custo dominante (G6).
    alvo = estado_da_cotacao(
        [EstadoItem(str(i.get("estado") or "pending"))
         for i in repo.itens_de_varias([cotacao_id])
         if not i.get("removido_em")])
    if alvo is None:
        return atual.value
    for passo in _caminho(atual, alvo):
        repo.mover_pesquisa(cotacao_id, passo, atual)
        atual = passo
    return atual.value


def concluir_cotacao(ctx: Contexto, cotacao_id: str, *,
                     aceitar_aptas: bool = False) -> dict:
    """
    Todos os itens ativos COMPLETOS → CONCLUÍDA. Senão diz quais faltam.

    `aceitar_aptas` (o "Concluir cotação" da tela): o mesmo ato do servidor
    conclui antes as propostas APTAS (`proposta_apta`), item a item, com o
    evento de cada uma na trilha. O que não é apto continua faltando — e a
    cotação só conclui quando nada falta.
    """
    cotacao = _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    itens = ativos(repo.listar_itens(cotacao_id))
    if aceitar_aptas:
        feitos = repo.confirmar_itens(
            [str(i["id"]) for i in itens if proposta_apta(i)])
        repo.registrar_eventos_dos_itens(
            cotacao_id, "item_concluido", feitos, ator=ctx.auth_user_id,
            descricao="proposta apta aceita na conclusão da cotação")
        for item in itens:
            if str(item["id"]) in feitos:
                item["estado"] = EstadoItem.COMPLETO.value
    faltam = [int(i.get("numero") or 0) for i in itens
              if str(i.get("estado")) != EstadoItem.COMPLETO.value]
    if not itens or faltam:
        raise ErroCotacao(
            "conclua todos os itens antes — faltam: "
            + (", ".join(str(n) for n in faltam) or "nenhum item"))
    sincronizar_estado(cotacao_id)
    cotacao = repo.obter_pesquisa(cotacao_id) or cotacao
    linha = repo.mover_pesquisa(cotacao_id, EstadoPesquisa.CONCLUIDA,
                                cotacao["estado"])
    repo.registrar_evento(cotacao_id, "pesquisa_concluida",
                          ator=ctx.auth_user_id)
    return linha


# ---------------------------------------------------------------------------
# Itens
# ---------------------------------------------------------------------------
def _validar_item(dados: dict) -> dict:
    from .importacao import UFS, quantidade_de

    descricao = " ".join(str(dados.get("descricao") or "").split())
    if len(descricao) < 3:
        raise ErroCotacao("descreva o item (descrição e especificação)")
    unidade = unidades.canonizar(dados.get("unidade"))
    if unidade is None:
        raise ErroCotacao(
            f"unidade '{dados.get('unidade') or ''}' não reconhecida — use "
            "uma das unidades do dicionário (ex.: "
            + ", ".join(unidades.unidades_aceitas()[:8]) + "…)")
    quantidade = quantidade_de(dados.get("quantidade"))
    if quantidade is None or quantidade <= 0:
        raise ErroCotacao("a quantidade precisa ser um número maior que zero")
    uf = str(dados.get("uf") or "").strip().upper()
    if uf and uf not in UFS:
        raise ErroCotacao(f"UF '{uf}' inválida")
    saida = {"descricao": descricao, "unidade": unidade,
             "quantidade": quantidade,
             "codigo": str(dados.get("codigo") or "").strip() or None}
    for campo in ("lote", "uf"):
        if dados.get(campo):
            saida[campo] = uf if campo == "uf" else str(dados[campo]).strip()
    return saida


def salvar_item(ctx: Contexto, cotacao_id: str, dados: dict, *,
                item_id: str | None = None,
                revisao_esperada: int | None = None,
                idempotency_key: str = "") -> dict:
    """
    Inclui (sem `item_id`) ou edita um item, validado. Editar descrição
    ou unidade de item já pesquisado devolve o item à busca — a cesta
    valia para o item antigo; mudar só a quantidade refaz o total.

    `idempotency_key` (só na inclusão): repetir a mesma chave devolve o
    item que ela já incluiu, sem gravar outro (QA-12). A chave fica no
    evento de inclusão, que tem índice único por pesquisa.
    """
    cotacao = _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    campos = _validar_item(dados)
    if item_id is None and idempotency_key:
        ja_incluido = repo.item_da_chave(cotacao_id, idempotency_key)
        if ja_incluido and (existente := repo.obter_item(ja_incluido)):
            return {**existente, "_repetido": True}
    itens = repo.listar_itens(cotacao_id)
    if item_id is None:
        numero = max([int(i.get("numero") or 0) for i in itens] or [0]) + 1
        [novo] = repo.salvar_itens(cotacao_id, [{"numero": numero, **campos}])
        repo.registrar_evento(cotacao_id, "item_editado", ator=ctx.auth_user_id,
                              item_id=str(novo["id"]),
                              descricao=f"item {numero} incluído",
                              idempotency_key=idempotency_key)
        return novo
    atual = next((i for i in itens if str(i["id"]) == str(item_id)), None)
    if atual is None:
        raise ErroCotacao("item não encontrado nesta cotação")
    mudou = [c for c in ("descricao", "unidade", "quantidade", "codigo",
                         "lote", "uf")
             if c in campos and str(campos[c]) != str(atual.get(c) or "")
             and not (c == "quantidade" and Decimal(str(campos[c]))
                      == Decimal(str(atual.get(c) or 0)))]
    if not mudou:
        return atual
    linha = repo.atualizar_item(str(item_id),
                                {c: campos[c] for c in mudou},
                                revisao_esperada=revisao_esperada)
    estado = EstadoItem(str(linha.get("estado") or "pending"))
    if {"descricao", "unidade"} & set(mudou) and estado not in (
            EstadoItem.PENDENTE, EstadoItem.BUSCANDO):
        linha = repo.mover_item(str(item_id), EstadoItem.BUSCANDO, estado,
                                erro="")
    elif "quantidade" in mudou and estado in (
            EstadoItem.EM_REVISAO, EstadoItem.INCOMPLETO, EstadoItem.COMPLETO):
        cesta.recalcular_e_gravar(
            cotacao, linha, repo,
            perfil=obter_perfil(cotacao.get("perfil_normativo")))
        linha = repo.obter_item(str(item_id)) or linha
    repo.registrar_evento(cotacao_id, "item_editado", ator=ctx.auth_user_id,
                          item_id=str(item_id),
                          descricao=f"alterado: {', '.join(mudou)}")
    sincronizar_estado(cotacao_id)
    return linha


def remover_item(ctx: Contexto, cotacao_id: str, item_id: str,
                 motivo: str | None = None) -> dict:
    """
    Retira o item da cotação SEM apagar (a 0021 não concede DELETE): o
    item e as referências ficam no banco e na trilha.

    O motivo é OPCIONAL (pacote Jev, RF-02): retirar da cotação é ato
    operacional, e a auditoria é automática — quem, quando, qual item,
    estado anterior. Texto voluntário é preservado; ausência não é erro.
    """
    _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    item = repo.obter_item(str(item_id))
    if not item or str(item.get("pesquisa_id")) != str(cotacao_id):
        raise ErroCotacao("item não encontrado nesta cotação")
    if item.get("removido_em"):
        return item   # já retirado: repetir o clique não duplica a trilha
    texto = str(motivo or "").strip() or None
    removido_em = datetime.now(timezone.utc).isoformat()
    linha = repo.atualizar_item(str(item_id), {"removido_em": removido_em})
    repo.registrar_evento(
        cotacao_id, "item_removido", ator=ctx.auth_user_id,
        item_id=str(item_id),
        descricao=texto or "item retirado da cotação pelo usuário",
        payload={"operacao": "basket_item_removed", "origem": "user",
                 "user_reason": texto,
                 "estado_anterior": str(item.get("estado") or ""),
                 "revisao": item.get("revisao"),
                 "removido_em": removido_em},
        idempotency_key=f"item_removido:{item_id}:{removido_em}")
    sincronizar_estado(cotacao_id)
    return linha


def mover_item_na_lista(ctx: Contexto, cotacao_id: str, item_id: str,
                        direcao: int) -> None:
    """
    Troca o item de lugar com o vizinho (direção -1/+1), preservando os
    números como identidade da linha: a troca passa por um número
    temporário fora da faixa, porque (pesquisa, número) é chave única.
    """
    _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    lista = ativos(repo.listar_itens(cotacao_id))
    posicao = next((n for n, i in enumerate(lista)
                    if str(i["id"]) == str(item_id)), None)
    if posicao is None:
        raise ErroCotacao("item não encontrado nesta cotação")
    alvo = posicao + (1 if direcao > 0 else -1)
    if not 0 <= alvo < len(lista):
        return
    a, b = lista[posicao], lista[alvo]
    id_a, numero_a = str(a["id"]), int(a["numero"])
    id_b, numero_b = str(b["id"]), int(b["numero"])
    temporario = max(int(i.get("numero") or 0)
                     for i in repo.listar_itens(cotacao_id)) + 1000
    repo.atualizar_item(id_a, {"numero": temporario})
    repo.atualizar_item(id_b, {"numero": numero_a})
    repo.atualizar_item(id_a, {"numero": numero_b})


# ---------------------------------------------------------------------------
# Pesquisa de preços do item — manual e automática no MESMO caminho
# ---------------------------------------------------------------------------
DIAGNOSTICOS = {
    "fonte_indisponivel": "As fontes de preço não responderam — falha "
                          "técnica, não ausência de mercado. Repita mais "
                          "tarde; nada foi apagado.",
    "zero_resultados": "As fontes responderam e não há compra registrada "
                       "para este item no período. Amplie a janela, revise "
                       "a descrição ou registre cotação direta.",
    "sem_comparaveis": "Há resultados, mas nenhum é comparável ao item "
                       "(produto, unidade ou natureza diferentes) — são só "
                       "itens parecidos, e nenhum vira preço.",
    "amostra_insuficiente": "Há preço comparável, mas abaixo do mínimo do "
                            "perfil. Amplie a busca, registre cotação "
                            "direta ou justifique a exceção.",
    "ok": "Amostra suficiente para formar o preço; revise antes de concluir.",
}


@dataclass
class ResultadoPesquisa:
    item_id: str
    modo: str
    diagnostico: str
    brutas: int = 0
    unicas: int = 0
    elegiveis: int = 0
    novas: int = 0
    reaproveitadas: int = 0       # já gravadas, relidas da fonte (`gravadas`)
    preservadas: int = 0
    consideradas: int = 0
    desfechos: dict = field(default_factory=dict)
    ocorrencias: list[str] = field(default_factory=list)
    termos: list[str] = field(default_factory=list)
    duracao_s: float = 0.0
    tempos_s: dict = field(default_factory=dict)      # por fonte, na coleta final
    coleta_s: float = 0.0
    fontes_adiadas: list[str] = field(default_factory=list)   # cortadas pelo prazo do lote
    estimativa: estatistica.Estimativa | None = None
    sugestao: dict | None = None
    # política da cotação automática (vazio = sem teto, o comportamento
    # anterior): o que deixou de ser gravado
    politica: str = ""
    nao_gravadas: int = 0
    rebaixadas: int = 0
    # barreira por atributo: quantas saíram e quantas foram gravadas
    barradas_atributo: dict = field(default_factory=dict)
    # conversão extrema (N-06): quantas saíram e quantas foram gravadas
    retidas_conversao: dict = field(default_factory=dict)
    # cesta coerente (flag `precos_cesta_coerente`): o que a recomposição
    # tentou e achou — vazio quando a cesta passou de primeira ou sem flag
    coerencia: dict = field(default_factory=dict)
    # embalagem sem conteúdo no item (flag `precos_atributo_provado`): o
    # conteúdo adotado e quantas referências ficaram fora por ele
    embalagem: dict = field(default_factory=dict)
    # triagem pré-cesta (flag de saneamento): contagem, série e as retidas
    # com fundamento; vazio = sem saneamento, o comportamento anterior
    saneamento: dict = field(default_factory=dict)
    # barreira do CV da cotação automática (`estatistica.BarreiraCV`):
    # aprovada ou não, com o CV exato e a quantidade — vai para a trilha
    barreira_cv: dict = field(default_factory=dict)
    motor_selecao: str = ""
    # alerta da camada de inteligência (flag `precos_inteligencia_alerta`):
    # o que a fonte contradiz em referência NA cesta — só observação
    inteligencia: dict = field(default_factory=dict)
    # estratégia de expansão (`expansao.Plano.para_registro`): termos por
    # origem, fases e o que cada uma rendeu; e os candidatos por classe de
    # equivalência — ganho de cobertura, não só mais candidatos
    expansao: dict = field(default_factory=dict)
    equivalencias: dict = field(default_factory=dict)
    # dados com que a busca rodou (`assinatura_de_dados`): mudou, o item
    # pendente é reavaliado pela automática
    assinatura: str = ""

    @property
    def mensagem(self) -> str:
        if self.barreira_cv and not self.barreira_cv.get("aprovada", True):
            return str(self.barreira_cv.get("texto") or "")
        return DIAGNOSTICOS.get(self.diagnostico, "")

    @property
    def desfecho(self) -> str:
        """O motivo PRINCIPAL do item depois da busca (`DESFECHOS`) — um só,
        para o resumo do lote contar cada item uma vez."""
        return desfecho_do_resultado(self)[0]

    @property
    def motivos_extras(self) -> list[str]:
        return desfecho_do_resultado(self)[1]


# Desfecho de cada item no lote: o que o servidor precisa fazer a seguir.
# Indisponibilidade de fonte NÃO se confunde com pesquisa concluída sem
# preço: só a primeira justifica "Reprocessar pendentes" sem mudar nada.
DESFECHOS = {
    "pronto_para_revisao": "Pronto para revisão",
    "revisar_similaridade": "Revisar similaridade",
    "revisar_cv": "Revisar CV",
    # cesta com CV aprovado, mas com preço atípico (ou sinalizado pelo
    # critério percentual) aguardando decisão do servidor: nada é retirado
    # sozinho, e o item não conta como pronto (26/11/2026)
    "revisar_atipico": "Revisar preço atípico",
    # o item é por pacote/caixa e não diz quantas unidades vêm: a cesta usa
    # um conteúdo só e o servidor confirma na descrição (22/12/2026)
    "definir_embalagem": "Definir embalagem",
    "amostra_insuficiente": "Amostra insuficiente",
    "sem_referencia_compativel": "Sem referência compatível",
    "consulta_parcial": "Consulta parcial",
    "falha_tecnica": "Falha técnica",
}
PENDENTES = frozenset(DESFECHOS) - {"pronto_para_revisao"}
# Série proposta com menos preços que isto é amostra curta, não dispersão:
# o mínimo dos dois perfis padrão (`perfil.LEI_14133`, `perfil.IN_65_2021`).
MINIMO_PARA_CV = 3


def desfecho_do_resultado(r: "ResultadoPesquisa") -> tuple[str, list[str]]:
    """(motivo principal, motivos adicionais) — distinguíveis e acionáveis."""
    from .fontes import Desfecho

    similares = int((r.equivalencias or {}).get("similar") or 0)
    falhou_alguma = any(d == Desfecho.FALHA.value
                        for d in (r.desfechos or {}).values())
    if r.diagnostico == "fonte_indisponivel":
        return "falha_tecnica", []
    barreira = r.barreira_cv or {}
    curta = (barreira.get("motivo") == estatistica.CV_INDISPONIVEL
             or int(barreira.get("quantidade") or 0) < MINIMO_PARA_CV)
    if barreira and not barreira.get("aprovada", True) and curta:
        # série proposta abaixo do mínimo: o problema é a AMOSTRA, não a
        # dispersão — a ação é ampliar a busca ou cotar direto (26/11/2026)
        principal = "revisar_similaridade" if similares else "amostra_insuficiente"
    elif barreira and not barreira.get("aprovada", True):
        principal = "revisar_cv"
    elif r.diagnostico in ("zero_resultados", "sem_comparaveis"):
        principal = ("revisar_similaridade" if similares
                     else "sem_referencia_compativel")
    elif r.diagnostico == "amostra_insuficiente":
        principal = "revisar_similaridade" if similares else "amostra_insuficiente"
    elif (r.embalagem or {}).get("adotado"):
        principal = "definir_embalagem"
    elif r.estimativa is not None and getattr(r.estimativa, "pendencias", None):
        principal = "revisar_atipico"
    else:
        principal = "pronto_para_revisao"
    extras = []
    if falhou_alguma and principal in ("sem_referencia_compativel", "amostra_insuficiente"):
        # 14/12/2026: no lote de 12/12, 35 dos 39 "sem referência" tinham o
        # índice do PNCP fora do ar (tempo esgotado). Falta de preço com
        # fonte caída NÃO é ausência: vira consulta parcial, que é
        # transitória (`execucao.TRANSITORIOS`) e volta sozinha.
        principal = "consulta_parcial"
    elif falhou_alguma:
        extras.append("consulta_parcial")
    if similares and principal != "revisar_similaridade":
        extras.append("revisar_similaridade")
    return principal, extras


def diagnostico_da_coleta(coleta: busca.Coleta, consideradas: int,
                          minimo: int, piso: Decimal) -> str:
    """Quatro situações que pedem ações diferentes — nunca confundidas."""
    if coleta.erro:
        return "fonte_indisponivel"
    if not coleta.referencias:
        return "zero_resultados"
    if consideradas == 0 and coleta.elegiveis(piso) == 0:
        return "sem_comparaveis"
    if consideradas < minimo:
        return "amostra_insuficiente"
    return "ok"


def assinatura_de_dados(item: dict, fontes, politica: str = "") -> str:
    """O que, mudando, justifica pesquisar de novo um item pendente: a
    descrição e os dados do item, as fontes de preço configuradas e as
    versões da política, da expansão e da equivalência."""
    import hashlib

    from . import equivalencia, expansao

    ids = sorted(str(getattr(getattr(f, "fonte", None), "id", "") or "") for f in fontes or [])
    partes = [str(item.get(k) or "").strip().upper() for k in
              ("descricao", "unidade", "quantidade", "codigo", "tipo_catalogo")]
    from . import saneamento as _saneamento

    partes += ["seletor-v3", ",".join(ids), politica, expansao.VERSAO, equivalencia.VERSAO,
               _saneamento.VERSAO_SINAIS]
    return hashlib.sha256("|".join(partes).encode("utf-8")).hexdigest()[:24]


def _instante(valor) -> datetime | None:
    try:
        momento = datetime.fromisoformat(str(valor or "").replace("Z", "+00:00"))
    except ValueError:
        return None
    return momento if momento.tzinfo else momento.replace(tzinfo=timezone.utc)


# Quanto ANTES da última busca a pergunta "o que entrou?" começa (0065): o
# marco é o instante da escrita, não do commit, e uma transação do
# importador em curso naquela hora pode ter ficado visível depois. A
# gravação das referências é idempotente por `id_externo`.
SOBREPOSICAO_DA_NOVIDADE = timedelta(hours=1)


def novos_desde(ultima: dict | None) -> datetime | None:
    """Desde quando perguntar ao índice o que entrou, para este item."""
    momento = _instante((ultima or {}).get("criado_em"))
    return momento - SOBREPOSICAO_DA_NOVIDADE if momento else None


def sondar_novidade(item: dict, ultima: dict | None, fontes):
    """
    O índice do PNCP ganhou referência PERTINENTE ao item depois da última
    busca dele? Resposta estruturada (`sonda.Resultado`: sim, nao,
    desconhecido, nao_aplicavel — pacote 2.0), com cobertura por grupo,
    páginas, cursor e motivo. Pertinente = passa no filtro de item da busca
    nacional (`pncp_nacional.aceitar_item`).

    Modos, pelas flags (todas OFF = o comportamento de 15/12/2026):
      * sem `precos_busca_indice_novos`: top 20 de relevância da base com a
        data de coleta conferida depois — achar prova; não achar não;
      * com ela: uma página de 20 do que entrou (0065). Lista cheia sem
        indicador de continuação NÃO prova o fim;
      * com ela e `precos_sonda_paginada`: páginas por cursor estável
        (0066), todos os grupos da consulta, até o orçamento.
    Erro, resposta inválida ou ausência de prova viram `desconhecido` —
    nunca `nao`.
    """
    from . import sonda
    from .fontes import Consulta
    from .pncp_indice import PNCPIndice, grupos_da_consulta
    from .pncp_nacional import aceitar_item

    if not any(isinstance(f, PNCPIndice) for f in fontes or []):
        return sonda.Resultado(sonda.NAO_APLICAVEL,
                               motivos=["índice do PNCP fora das fontes da pesquisa"])
    desde = _instante((ultima or {}).get("criado_em"))
    if not ultima or desde is None:
        return sonda.Resultado(sonda.DESCONHECIDO,
                               motivos=["item sem busca anterior registrada"])
    descricao = str(item.get("descricao") or "")
    variantes = tuple(item.get("_termos_aprovados") or ())
    # os mesmos grupos que a fonte consulta: com a busca pela medida, o
    # preço que só casa com "envelope branco 260 360" também é novidade
    grupos = grupos_da_consulta(
        Consulta(descricao=descricao, termos_alternativos=variantes),
        por_medida=repo.flag_lida(governanca.FLAG_BUSCA_POR_MEDIDA))
    filtro = aceitar_item(descricao) or (lambda _d: True)
    delta = repo.busca_dos_novos_ligada()
    paginada = delta and repo.flag_lida(governanca.FLAG_SONDA_PAGINADA)
    visivel_desde = novos_desde(ultima)

    if paginada:
        return sonda.sondar(
            grupos=grupos, pertinente=lambda l: filtro(str(l.get("descricao") or "")),
            buscar_pagina=lambda termos, apos, limite: repo.mudancas_do_indice_pncp(
                termos, visivel_desde=visivel_desde, apos=apos, limite=limite))
    if delta:
        # 0065: uma página por relevância, sem indicador de continuação
        def pagina_unica(termos, apos, limite):
            linhas = repo.buscar_indice_pncp_novos(termos, visivel_desde=visivel_desde,
                                                   limite=limite)
            return {"linhas": linhas, "continua": None} if isinstance(linhas, list) else linhas
        return sonda.sondar(
            grupos=grupos, pertinente=lambda l: filtro(str(l.get("descricao") or "")),
            buscar_pagina=pagina_unica, pagina=20, orcamento_paginas=1,
            orcamento_grupos=1)

    def nova_e_pertinente(linha: dict) -> bool:
        coletada = _instante(linha.get("coletado_em"))
        return (coletada is not None and coletada > desde
                and filtro(str(linha.get("descricao") or "")))
    return sonda.sondar(
        grupos=grupos, buscar_pagina=None, delta_ligado=False,
        pertinente=nova_e_pertinente, pagina=20, orcamento_grupos=1,
        buscar_topo=lambda termos, limite: repo.buscar_indice_pncp(termos, limite=limite))


def novidade_no_indice(item: dict, ultima: dict | None, fontes) -> bool:
    """
    O item volta à fila por novidade do índice? `sim` volta. `desconhecido`
    por cobertura incompleta volta só com `precos_sonda_desconhecido_reabre`
    (sem ela, fica registrado no item — `_sonda` — e não reabre, como
    antes). `nao` e `nao_aplicavel` não voltam. O resultado completo fica em
    `item["_sonda"]`, e `_registrar_sonda` o leva para a trilha.
    """
    from . import sonda

    resultado = sondar_novidade(item, ultima, fontes)
    item["_sonda"] = resultado.para_registro()
    if resultado.novidade == sonda.SIM:
        return True
    return resultado.recuperavel and repo.flag_lida(
        governanca.FLAG_SONDA_DESCONHECIDO_REABRE)


def hoje_da_execucao() -> date:
    """O corte das buscas correntes (e do "Pôr na cesta"): o dia da
    execução. Função própria para as provas fixarem a data."""
    return date.today()


def proposta_apta(item: dict) -> bool:
    """
    Proposta que o aceite do servidor pode concluir junto com a cotação:
    item em revisão, com preço proposto pela regra do perfil (o estado
    `review` já diz que o mínimo foi atingido), CV aprovado e sem pendência
    de análise crítica (que exige justificativa própria).
    """
    if str(item.get("estado")) != EstadoItem.EM_REVISAO.value:
        return False
    if item.get("preco_estimado") in (None, ""):
        return False
    # Fonte que falhou na última busca deixa a proposta PARCIAL: pode estar
    # certa, mas o aceite em lote não a confirma sem pessoa (contrato FL01).
    from .fontes import Desfecho

    if any(str(d) == Desfecho.FALHA.value for d in (item.get("desfechos") or {}).values()):
        return False
    gravado = item.get("estatisticas")
    if not isinstance(gravado, dict):
        gravado = {"pendencias": item.get("pendencias"),
                   "barreira_cv": item.get("barreira_cv")}
    barreira = gravado.get("barreira_cv")
    if isinstance(barreira, dict) and barreira.get("aprovada") is False:
        return False
    return not [p for p in (gravado.get("pendencias") or []) if p]


def _fontes_padrao():
    """
    As fontes de sempre e, com a flag do piloto ligada, o índice do PNCP
    no lugar do adapter de evidência (os dois respondem por `pncp`; o
    adapter não traz preço). Flag ilegível = fonte nova desligada.
    """
    from . import fontes_padrao

    fontes = fontes_padrao()
    from .. import governanca

    def _ligada(flag: str) -> bool:
        try:
            return bool(db.flag_ativa(flag))
        except Exception:  # noqa: BLE001 — leitura de flag nunca liga fonte
            return False

    from .compras_gov import ComprasGovAdapter
    from .pncp import PNCPAdapter

    # mais oferta parecida exige a prova dos atributos: uma sem a outra não
    if _ligada(governanca.FLAG_GRUPO_POR_NOME) and _ligada(governanca.FLAG_ATRIBUTO_PROVADO):
        for fonte in fontes:
            if isinstance(fonte, ComprasGovAdapter):
                fonte.grupo_por_nome = True

    if _ligada(governanca.FLAG_PNCP_NACIONAL):
        # Brasil inteiro, pela busca do portal; o índice regional é um
        # subconjunto dela e responderia pelo mesmo `pncp`
        from .pncp_nacional import PNCPNacional

        fontes = [f for f in fontes if not isinstance(f, PNCPAdapter)]
        fontes.append(PNCPNacional())
    elif _ligada(governanca.FLAG_PNCP_INDICE):
        from .pncp_indice import PNCPIndice

        fontes = [f for f in fontes if not isinstance(f, PNCPAdapter)]
        fontes.append(PNCPIndice(
            repo.buscar_indice_pncp, repo.buscar_indice_pncp_novos,
            por_medida=_ligada(governanca.FLAG_BUSCA_POR_MEDIDA)))

    # BPS: flag + mapeamento conferido + licença aprovada com prova — as
    # três em `fontes_externas`, e ali flag ilegível também não liga
    from . import fontes_externas

    if fontes_externas.habilitada("bps"):
        from .bps import BPSIndice

        fontes.append(BPSIndice(repo.buscar_indice_bps))
    return fontes


def politica_automatica() -> estatistica.PoliticaAmostraAutomatica | None:
    """
    A política da cotação automática, se a flag estiver ligada. Um lugar
    só decide: a rota unificada e a legada perguntam aqui.

    Flag LIDA e desligada continua sendo o rollback (sem teto, como
    antes). Flag que NÃO PÔDE ser lida não é rollback: na API a leitura
    levanta quando o banco não responde, e tratar isso como "desligada"
    gravaria uma cesta sem teto nem barreira do CV. Falha de leitura
    aplica a política (10/11/2026).
    """
    from .. import governanca

    try:
        ligada = db.flag_ativa(governanca.FLAG_TETO_AUTOMATICO)
    except Exception:  # noqa: BLE001 — leitura falhou: os limites valem
        ligada = True
    return estatistica.POLITICA_AUTOMATICA if ligada else None


def politica_saneamento() -> saneamento.PoliticaSaneamento | None:
    """A triagem pré-cesta, se a flag estiver ligada (rota unificada e legada)."""
    from .. import governanca

    try:
        ligada = db.flag_ativa(governanca.FLAG_SANEAMENTO_PRE_CESTA)
    except Exception:  # noqa: BLE001 — sem banco, sem flag
        ligada = False
    return saneamento.POLITICA_PADRAO if ligada else None


def _ao_buscar(item_id: str, atual: EstadoItem) -> None:
    if atual is EstadoItem.CLASSIFICANDO:
        # sobra de uma rodada interrompida: a máquina não volta de
        # CLASSIFICANDO para BUSCANDO; passa por ERRO, que é o que houve
        repo.mover_item(item_id, EstadoItem.ERRO, atual,
                        erro="rodada anterior interrompida")
        atual = EstadoItem.ERRO
    if atual is not EstadoItem.BUSCANDO:
        repo.mover_item(item_id, EstadoItem.BUSCANDO, atual, erro="")


def _releitura_das_gravadas(item_id: str):
    """O `gravadas` de `busca.coletar`: lê as linhas do item e o índice UMA
    vez, e refaz as referências a cada fase da expansão."""
    from . import gravadas
    from .fontes import com_memoria

    linhas = com_memoria(repo.listar_referencias)
    ler_indice = com_memoria(repo.resultados_do_indice_pncp)

    def reler(consulta, fontes, ocorrencias):
        return gravadas.reler(linhas(item_id), consulta, fontes, ler_indice,
                              ocorrencias)

    return reler


def _amostra_fragil(valores: list[Decimal], teto: int) -> bool:
    """Alcança o mínimo legal, mas não dá uma cesta: menos comparáveis que o
    teto, ou nenhum grupo de preços vizinhos abaixo do limite do CV."""
    minimo = estatistica.MINIMO_COERENTE
    return len(valores) < teto or not any(
        estatistica.cv_abaixo_do_limite(valores[i:i + minimo])
        for i in range(len(valores) - minimo + 1))


def pesquisar_item(ctx: Contexto, cotacao_id: str, item_id: str, *,
                   modo: str = "manual", filtros: dict | None = None,
                   termo: str = "", fontes=None, motor_semantico=None,
                   seletor=None, sincronizar: bool = True,
                   cotacao: dict | None = None,
                   triagem=None, cache_de_termos=None,
                   orcamento_ia=None) -> ResultadoPesquisa:
    """
    Busca preços para UM item e grava as candidatas no próprio item.

    * `manual`: as candidatas novas entram como `candidate`; quem marca
      a cesta é o servidor (U03);
    * `automatico`: as novas passam pela regra determinística da cesta
      automática (`estatistica.selecionar_cesta`) — e, se houver
      `seletor` (Jev, G4), recebem uma SUGESTÃO registrada para revisão.
      Nada é aceito pela IA (U04).

    Em ambos: a decisão humana já gravada numa referência é preservada;
    o preço é refeito por `cesta.recalcular_e_gravar`; a busca fica
    registrada na trilha com termo, filtros, fontes e contagens (F077).
    """
    if modo not in MODOS:
        raise ErroCotacao("modo de pesquisa desconhecido")
    inicio = time.monotonic()
    # O lote passa a cotação já lida: reler a cada item custava uma
    # requisição a mais ao banco em cada um dos 210 itens (benchmark G6).
    cotacao = _exigir_editavel(cotacao if cotacao is not None
                               else repo.obter_pesquisa(cotacao_id))
    item = repo.obter_item(item_id)
    if not item or str(item.get("pesquisa_id")) != str(cotacao_id) \
            or item.get("removido_em"):
        raise ErroCotacao("item não encontrado nesta cotação")
    perfil = obter_perfil(cotacao.get("perfil_normativo"))
    # Corte das buscas correntes = a DATA DA EXECUÇÃO (13/11/2026). Antes era
    # a data-base gravada na criação da cotação: uma cotação aberta em 11/11
    # nunca via a homologação publicada depois — "Analisador bioquímico",
    # R$ 8.600, Dom Pedro/MA. A data-base continua da cotação (relatório); a
    # janela que a busca usou de fato vai para a trilha (`janela_efetiva`).
    corte = hoje_da_execucao()
    filtros_efetivos = {**(cotacao.get("filtros") or {}), **(filtros or {}),
                        "data_base": corte.isoformat()}
    from .execucao import janela_efetiva as _dias_efetivos

    dias = _dias_efetivos(filtros_efetivos)
    filtros_efetivos["janela_efetiva"] = {
        "de": (corte - timedelta(days=dias)).isoformat(),
        "ate": corte.isoformat(), "dias": dias,
        "corte": "data da execução",
        "data_base_da_cotacao": str(cotacao.get("data_base") or "")}
    # A estratégia de expansão é UMA (`expansao.Plano`), para o item avulso e
    # para o lote: descrição + termo do servidor primeiro; variantes locais
    # e, por fim, IA só se a amostra elegível ficar abaixo do mínimo. Com
    # "apenas o meu termo" (`literal`), só a primeira fase. A descrição do
    # item continua sendo a régua de comparação: vizinho não vira preço.
    from . import expansao

    plano = expansao.Plano(
        item, termo=termo, literal=bool(filtros_efetivos.get("literal")),
        motor=motor_semantico, cache=cache_de_termos or expansao.CACHE,
        orcamento=orcamento_ia or expansao.Orcamento(1))
    termos = plano.fase_inicial()

    estado = EstadoItem(str(item.get("estado") or "pending"))
    if estado is EstadoItem.COMPLETO:
        raise ErroCotacao("o item está concluído; reabra-o (com motivo) "
                          "antes de pesquisar de novo")
    _ao_buscar(item_id, estado)
    fontes = list(fontes if fontes is not None else _fontes_padrao())
    escolhidas = set(filtros_efetivos.get("fontes") or ())
    if escolhidas:
        fontes = [f for f in fontes
                  if getattr(getattr(f, "fonte", None), "id", "") in escolhidas]
    politica = politica_automatica() if modo == "automatico" else None
    # `triagem` explícita (testes, lote) vale mais que a flag
    politica_triagem = None
    if modo == "automatico":
        politica_triagem = (triagem if triagem is not None
                            else politica_saneamento())
    # O que o item já tem gravado concorre junto com o que a busca trouxer
    # (`gravadas`): sem isto, a referência boa que a busca de hoje não devolve
    # saía da cesta e o item perdia o preço (28/12/2026). "Apenas o meu termo"
    # é pedido expresso do servidor: aí vale só a busca.
    ja_gravadas = None
    if politica is not None and not filtros_efetivos.get("literal"):
        ja_gravadas = _releitura_das_gravadas(item_id)
    coleta = busca.coletar(item, fontes, filtros=filtros_efetivos,
                           termos=termos, politica=politica, gravadas=ja_gravadas)
    piso_auto = estatistica.PISO_COMPARABILIDADE
    plano.registrar_rendimento(coleta.elegiveis_da_busca(piso_auto), coleta.unicas)
    # Amostra curta: a próxima fase, com TODOS os termos até ali. Fica a
    # coleta que rendeu mais elegíveis; falha técnica numa fase extra não
    # apaga o que a anterior trouxe. A amostra que alcança o mínimo mas não
    # sustenta uma cesta também amplia, só com as variantes locais (sem IA).
    while not coleta.erro:
        curta = coleta.elegiveis_da_busca(piso_auto) < perfil.minimo_referencias
        if not curta and not (politica is not None
                              and _amostra_fragil(coleta.valores_elegiveis(piso_auto),
                                                  politica.teto)):
            break
        proximos = plano.proxima_fase(ia=curta)
        if proximos is None:
            break
        ampliada = busca.coletar(item, fontes, filtros=filtros_efetivos,
                                 termos=proximos, politica=politica,
                                 gravadas=ja_gravadas)
        plano.registrar_rendimento(ampliada.elegiveis_da_busca(piso_auto), ampliada.unicas)
        if ampliada.erro:
            break
        if ampliada.elegiveis_da_busca(piso_auto) >= coleta.elegiveis_da_busca(piso_auto):
            coleta, termos = ampliada, proximos
    # A cotação pode ter sido arquivada ENQUANTO as fontes respondiam: nada
    # do que veio é gravado (contrato FL06). O item, que já estava buscando,
    # sai por ERRO com o motivo; referência, preço, cesta e trilha da busca
    # ficam como estavam.
    try:
        _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    except CotacaoImutavel:
        repo.mover_item(item_id, EstadoItem.ERRO, EstadoItem.BUSCANDO,
                        erro="cotação arquivada ou aplicada durante a busca; nada gravado")
        raise
    resultado = ResultadoPesquisa(
        item_id=item_id, modo=modo, diagnostico="", brutas=coleta.brutas,
        unicas=coleta.unicas, reaproveitadas=len(coleta.reaproveitadas),
        elegiveis=coleta.elegiveis(estatistica.PISO_COMPARABILIDADE),
        desfechos=dict(coleta.desfechos), ocorrencias=list(coleta.ocorrencias),
        tempos_s=dict(coleta.tempos_s), coleta_s=round(coleta.duracao_s, 3),
        fontes_adiadas=sorted(coleta.adiadas),
        termos=list(termos), politica=politica.versao if politica else "",
        expansao=plano.para_registro(), equivalencias=coleta.por_equivalencia(),
        assinatura=assinatura_de_dados(item, fontes, politica.versao if politica else ""))

    if coleta.erro:
        repo.mover_item(item_id, EstadoItem.ERRO, EstadoItem.BUSCANDO,
                        desfechos=coleta.desfechos,
                        ocorrencias=coleta.ocorrencias, erro=coleta.erro)
        resultado.diagnostico = "fonte_indisponivel"
        _registrar_busca(ctx, cotacao_id, item_id, resultado, filtros_efetivos,
                         termo, inicio, falhou=True)
        if sincronizar:
            sincronizar_estado(cotacao_id)
        return resultado

    # Decisões já gravadas sobre a CESTA (dentro, fora com motivo, ou
    # sinalizada) valem mais que a busca nova. Candidata solta não é
    # decisão: a Cotação automática pode reavaliá-la pela mesma regra.
    existentes = {(str(r.get("fonte_id")), str(r.get("id_externo"))): r
                  for r in repo.listar_referencias(item_id)}
    # Com a política de teto, "decidida" é decisão de PESSOA (evento de
    # inclusão/exclusão, ou cotação direta). A seleção que a própria
    # automática fez numa rodada anterior também grava `selected`, e
    # tratá-la como decisão deixou em produção cestas de 258 referências
    # depois de o teto estar ligado (17/10/2026): ela é reavaliada aqui.
    humanas = (repo.referencias_decididas_por_humano(cotacao_id, item_id)
               if politica is not None else set())

    def de_pessoa(linha: dict) -> bool:
        return (str(linha.get("id")) in humanas
                or str(linha.get("id_externo")) in humanas
                or str(linha.get("fonte_id")) == "cotacao_direta")

    novas = []
    manter: set[int] = set()
    retidas_chaves: set[tuple[str, str]] = set()
    triagem_feita = None
    for referencia, comparabilidade in coleta.referencias:
        chave = (referencia.fonte.id, referencia.id_externo)
        anterior = existentes.get(chave)
        if politica is not None:
            decidida = anterior is not None and de_pessoa(anterior)
        else:
            decidida = anterior is not None and (
                str(anterior.get("status")) in DECIDIDAS or modo == "manual")
        if decidida:
            referencia.status = StatusReferencia(str(anterior.get("status")))
            for motivo in anterior.get("motivos") or []:
                referencia.com_motivo(str(motivo))
            resultado.preservadas += 1
            manter.add(id(referencia))
        else:
            novas.append((referencia, comparabilidade))
    barreira = None
    escolha = None
    de_pessoa_na_cesta: list[dict] = []
    if modo == "automatico" and novas:
        teto = None
        if politica is not None:
            # o teto é da CESTA do item: as escolhidas por PESSOA contam
            # (mesmo que já passem do teto — aí não sobra vaga), e a
            # reconsulta nunca põe uma além dele
            de_pessoa_na_cesta = cesta.consideradas(
                [l for l in existentes.values() if de_pessoa(l)])
            teto = max(0, politica.teto - len(de_pessoa_na_cesta))
        resultado.motor_selecao = "v2" if politica is not None else "legado_sem_teto"
        escolha = estatistica.selecionar_cesta(
            novas, perfil, teto=teto, saneamento=politica_triagem,
            motor_v2=politica is not None, quantidade_item=item.get("quantidade"),
            texto_item=str(item.get("descricao") or ""),
            prova_estrita=(politica is not None and
                           repo.flag_lida(governanca.FLAG_ATRIBUTO_PROVADO)))
        resultado.embalagem = dict(escolha.embalagem)
        if politica is not None:
            # CV da cesta que RESULTARIA (de pessoa + novas), antes de
            # gravar: reprovada, as novas ficam candidatas para revisão
            barreira = estatistica.aplicar_barreira_cv(
                escolha, [Decimal(str(l["valor_unitario_normalizado"]))
                          for l in de_pessoa_na_cesta],
                coerente=repo.flag_lida(governanca.FLAG_CESTA_COERENTE))
            if escolha.coerencia:
                resultado.coerencia = dict(escolha.coerencia)
            manter |= {id(r) for r in escolha.selecionadas}
            manter |= {id(r) for r in escolha.em_revisao_cv}
            reserva = escolha.excedentes[:politica.reserva]
            manter |= {id(r) for r in reserva}
            # atributo do item provado mas redação distante, e apresentação
            # sem prova: o servidor decide. Dividem a MESMA reserva das
            # excedentes (o teto do que se grava não cresce); o resto fica
            # contado na trilha
            sobra = max(0, politica.reserva - len(reserva))
            para_revisao = escolha.atributo_confirmado + escolha.em_revisao_prova
            manter |= {id(r) for r in para_revisao[:sobra]}
        # as retidas pela triagem são GRAVADAS, com o fundamento: é o que
        # permite revisar e reincluir; das barradas por atributo, uma
        # amostra (o total vai para a trilha)
        retidas = (escolha.retidas if politica is None else
                   estatistica.retidas_a_gravar(escolha, politica, set(existentes)))
        manter |= {id(r) for r in retidas}
        retidas_chaves = {(r.fonte.id, r.id_externo) for r in retidas}
        gravadas = {id(r) for r in retidas}
        if escolha.barradas_atributo:
            resultado.barradas_atributo = {
                "total": len(escolha.barradas_atributo),
                "gravadas": len(gravadas
                                & {id(r) for r in escolha.barradas_atributo})}
        if escolha.retidas_conversao:
            resultado.retidas_conversao = {
                "total": len(escolha.retidas_conversao),
                "gravadas": len(gravadas
                                & {id(r) for r in escolha.retidas_conversao})}
        triagem_feita = escolha.triagem
    else:
        for referencia, _ in novas:
            referencia.status = StatusReferencia.CANDIDATA
            if referencia.valor_unitario_normalizado is None:
                referencia.com_motivo("sem preço na unidade do item — não "
                                      "pode compor a cesta")
            elif referencia.natureza_valor not in NATUREZAS_COMPARAVEIS:
                referencia.com_motivo(f"{referencia.rotulo_da_natureza} — "
                                      "não é preço praticado")
    resultado.novas = len(novas)
    gravar = coleta.referencias
    if politica is not None and modo == "automatico":
        # só o que sustenta a cesta, o que já foi decidido e a reserva do
        # revisor; o restante fica CONTADO na trilha (brutas, únicas,
        # elegíveis), não gravado linha a linha
        gravar = [par for par in coleta.referencias if id(par[0]) in manter]
        resultado.nao_gravadas = len(coleta.referencias) - len(gravar)
    gravadas = (repo.registrar_referencias(item_id, gravar)
                if gravar else [])
    rebaixadas: list[str] = []
    if politica is not None and modo == "automatico":
        # Seleções ANTERIORES da própria automática que não entraram na
        # cesta desta rodada saem dela (voltam a candidatas, sem apagar):
        # sem isso o teto só valia para referência nova.
        na_cesta_agora = {(str(g.get("fonte_id")), str(g.get("id_externo")))
                          for g in gravadas
                          if str(g.get("status")) in cesta.NA_CESTA}
        rebaixadas = [str(linha["id"]) for chave, linha in existentes.items()
                      if str(linha.get("status")) in cesta.NA_CESTA
                      and not de_pessoa(linha)
                      and chave not in na_cesta_agora
                      # a retida já foi gravada com o status da triagem
                      and chave not in retidas_chaves]
        if rebaixadas:
            repo.rebaixar_referencias(rebaixadas)
            for chave, linha in existentes.items():
                if str(linha.get("id")) in rebaixadas:
                    existentes[chave] = {**linha, "status": "candidate"}
        resultado.rebaixadas = len(rebaixadas)
    item = repo.mover_item(item_id, EstadoItem.CLASSIFICANDO,
                           EstadoItem.BUSCANDO, desfechos=coleta.desfechos,
                           ocorrencias=coleta.ocorrencias, erro="") or item
    # Linhas do item = as que já existiam + o que o upsert devolveu, pela
    # mesma chave única do banco — sem reler a tabela.
    por_chave = dict(existentes)
    for gravada in gravadas:
        por_chave[(str(gravada.get("fonte_id")),
                   str(gravada.get("id_externo")))] = gravada
    linhas = list(por_chave.values())
    if modo == "automatico" and seletor is not None:
        # a IA vê o que decide o item (o gravado agora e o decidido por
        # pessoa), não as centenas de candidatas antigas
        para_ia = linhas if politica is None else [
            l for l in linhas
            if (str(l.get("fonte_id")), str(l.get("id_externo")))
            in {(str(g.get("fonte_id")), str(g.get("id_externo")))
                for g in gravadas} or de_pessoa(l)]
        try:
            resultado.sugestao = seletor(cotacao, item, para_ia)
        except Exception as exc:  # noqa: BLE001 — IA fora não para a cotação
            resultado.ocorrencias.append(
                "análise complementar indisponível "
                f"({type(exc).__name__}); seleção determinística mantida")
    pos_jev: list[dict] = []
    if politica_triagem is not None and resultado.sugestao:
        pos_jev = _triagem_com_jev(linhas, triagem_feita, resultado.sugestao,
                                   de_pessoa, politica_triagem)
    if pos_jev and escolha is not None and politica is not None and \
            repo.flag_lida(governanca.FLAG_CESTA_COERENTE):
        refeita = _recompor_apos_jev(
            escolha, linhas, resultado.sugestao, de_pessoa_na_cesta,
            texto_item=str(item.get("descricao") or ""),
            rigor=repo.flag_lida(governanca.FLAG_ATRIBUTO_PROVADO))
        if refeita is not None:
            nova_barreira, trilha = refeita
            barreira = nova_barreira or barreira
            resultado.coerencia = {**(resultado.coerencia or {}),
                                   "apos_jev": trilha}
    if politica_triagem is not None:
        resultado.saneamento = {
            **(triagem_feita.para_registro() if triagem_feita is not None
               else {"versao": politica_triagem.versao}),
            "politica": politica_triagem.para_registro(),
            "pos_jev": pos_jev,
            "resumo": saneamento.resumo_do_item(linhas, coleta.unicas)}
    if barreira is not None:
        resultado.barreira_cv = barreira.para_registro()
    resultado.estimativa = cesta.recalcular_e_gravar(
        cotacao, item, repo, perfil=perfil, linhas=linhas,
        barreira_cv=resultado.barreira_cv or None,
        avisos=_aviso_da_embalagem(resultado.embalagem, linhas))
    resultado.consideradas = len(cesta.consideradas(linhas))
    if modo == "automatico" and repo.flag_lida(governanca.FLAG_INTELIGENCIA_ALERTA):
        resultado.inteligencia = alertas_da_inteligencia(item, linhas)
    resultado.diagnostico = diagnostico_da_coleta(
        coleta, resultado.consideradas, perfil.minimo_referencias,
        estatistica.PISO_COMPARABILIDADE)
    _registrar_busca(ctx, cotacao_id, item_id, resultado, filtros_efetivos,
                     termo, inicio)
    if sincronizar:
        sincronizar_estado(cotacao_id)
    return resultado


VERSAO_ALERTA_INTELIGENCIA = "2026-12-31.inteligencia-alerta.1"


def alertas_da_inteligencia(item: dict, linhas: list[dict]) -> dict:
    """
    Modo de OBSERVAÇÃO da camada de inteligência (#280): para cada
    referência NA cesta, o que a fonte CONTRADIZ no item (`relevancia.veto`).
    Só lê e devolve o diagnóstico para a trilha — não toca status, motivo,
    cesta nem preço. Erro da camada vira contagem, nunca para a cotação.
    """
    from .inteligencia import relevancia

    inicio = time.monotonic()
    descricao = str(item.get("descricao") or "")
    unidade = str(item.get("unidade") or "")
    na_cesta = [l for l in linhas if str(l.get("status")) in cesta.NA_CESTA]
    alertas, falhas = [], 0
    for linha in na_cesta:
        try:
            motivo = relevancia.veto(descricao, str(linha.get("descricao_original") or ""),
                                     unidade_item=unidade,
                                     unidade_fonte=str(linha.get("unidade_original") or ""))
        except Exception:  # noqa: BLE001 — observação não derruba a cotação
            falhas += 1
            continue
        if motivo is not None:
            alertas.append({"referencia": str(linha.get("id")),
                            "atributo": motivo.atributo, "texto": motivo.texto[:300]})
    return {"versao": VERSAO_ALERTA_INTELIGENCIA, "modo": "observacao",
            "na_cesta": len(na_cesta), "alertas": alertas, "falhas": falhas,
            "ms": round((time.monotonic() - inicio) * 1000, 1)}


def _triagem_com_jev(linhas: list[dict], triagem, sugestao: dict, de_pessoa,
                     politica: saneamento.PoliticaSaneamento) -> list[dict]:
    """
    Segundo passo da triagem: a evidência do Jev sobre o que a MÁQUINA
    pôs na cesta. Decisão de pessoa não é tocada. Quem decide é o motor
    (`saneamento.reavaliar_com_jev`): recomendação sozinha → revisão;
    divergência + preço atípico corroborado → desconsiderada.
    Devolve as mudanças, para a trilha; atualiza `linhas` no lugar.
    """
    escolhas = {str(a.get("referencia_id")): str(a.get("escolha") or "")
                for a in (sugestao.get("analises") or [])
                if a.get("escolha")}
    if not escolhas:
        return []
    avaliacoes = triagem.por_id() if triagem is not None else {}
    mudancas = []
    for linha in linhas:
        rid = str(linha.get("id"))
        escolha = escolhas.get(rid, "")
        # a máquina pôs na cesta, deixou de reserva, ou a triagem mandou para
        # revisão: o Jev acrescenta evidência; decisão de pessoa não se toca.
        # A reserva apontada seguia "elegível" na tela (22/12/2026, item 9)
        if not escolha or escolha == "compatible" or de_pessoa(linha) \
                or not (str(linha.get("status")) in (*cesta.NA_CESTA, "candidate")
                        or saneamento.em_revisao_pela_triagem(linha)):
            continue
        chave = f"{linha.get('fonte_id')}:{linha.get('id_externo')}"
        base = avaliacoes.get(chave) or saneamento.Avaliacao(
            chave, saneamento.ELEGIVEL,
            valor=saneamento._decimal(linha.get("valor_unitario_normalizado")))
        nova = saneamento.reavaliar_com_jev(base, escolha, politica)
        if nova.desfecho == saneamento.ELEGIVEL:
            continue
        status = saneamento.status_do_desfecho(nova.desfecho)
        motivo = saneamento.motivo_da_avaliacao(nova, politica.versao)
        repo.reclassificar_referencia(rid, status, motivo)
        linha["status"] = status
        linha["motivos"] = list(linha.get("motivos") or []) + [motivo]
        mudancas.append({**nova.para_registro(), "referencia": rid,
                         "escolha_jev": escolha})
    return mudancas


MOTIVO_ENTROU_APOS_JEV = (
    "elegível, entrou na cesta automática no lugar de preço que o Jev "
    "mandou para revisão — a série segue abaixo do CV de 25%")


def _aviso_da_embalagem(embalagem: dict, linhas: list[dict]) -> list[str]:
    if not embalagem.get("adotado") or not cesta.consideradas(linhas):
        return []
    return ["o item não diz quantas unidades vêm na embalagem; a cesta usa só "
            f"embalagens com {embalagem['adotado']} — confirme o conteúdo na "
            "descrição do item"]


def _aprovadas_na_analise(sugestao: dict) -> set[str]:
    """Ids que podem ENTRAR na cesta depois do Jev: a regra determinística
    deu comparável, ou o próprio Jev respondeu `compatible`. Não analisada
    (teto de consultas, IA fora) não é aprovada: a cesta fica menor."""
    from .seletor import COMPARAVEL

    return {str(a.get("referencia_id")) for a in (sugestao.get("analises") or [])
            if str(a.get("escolha") or "") == "compatible"
            or (not a.get("escolha") and a.get("decisao") == COMPARAVEL)}


def _recompor_apos_jev(escolha, linhas: list[dict], sugestao: dict,
                       de_pessoa_na_cesta: list[dict], *,
                       texto_item: str = "", rigor: bool = False):
    """
    Cesta coerente DEPOIS do Jev (flag `precos_cesta_coerente`). O Jev
    analisa o que foi gravado e pode mandar para revisão preço que a cesta
    escolheu (TESTE de 22/12, item 9: 5 → 3). Aqui a cesta é refeita na
    MESMA ordem técnica, só com o que segue nela e as reservas GRAVADAS que
    a análise aprovou (`_aprovadas_na_analise`) e que passam DE NOVO pela
    barreira por atributo, tentando voltar ao tamanho que tinha. Nada é apagado:
    sai = candidata com motivo; entra = selecionada com motivo. Devolve
    None quando o Jev não tirou nada da cesta; (barreira, trilha) quando
    refez; (None, trilha) quando tentou e não achou — fica o que o Jev
    deixou, como antes da flag.
    """
    def chave(r):
        return (str(r.fonte.id), str(r.id_externo))

    por_chave = {(str(l.get("fonte_id")), str(l.get("id_externo"))): l
                 for l in linhas}
    aprovadas = _aprovadas_na_analise(sugestao)

    def provada(r) -> bool:
        from . import atributos

        return not texto_item or atributos.conflito_da_referencia(
            texto_item, r, rigor=rigor) is None
    ficaram, tiradas = [], 0
    for r in escolha.selecionadas:
        linha = por_chave.get(chave(r))
        if linha is not None and str(linha.get("status")) in cesta.NA_CESTA:
            ficaram.append(r)
        else:
            tiradas += 1
    if not tiradas:
        return None
    candidatas = [r for r in escolha.excedentes
                  if (l := por_chave.get(chave(r))) is not None
                  and str(l.get("status")) == "candidate"]
    reservas = [r for r in candidatas
                if str(por_chave[chave(r)].get("id")) in aprovadas and provada(r)]
    refeita = estatistica.Cesta(selecionadas=list(ficaram),
                                excedentes=list(reservas),
                                sinalizar=dict(escolha.sinalizar))
    preservados = [Decimal(str(l["valor_unitario_normalizado"]))
                   for l in de_pessoa_na_cesta]
    achou = estatistica.recompor_coerente(
        refeita, preservados, alvo=len(escolha.selecionadas))
    trilha = {**refeita.coerencia, "tiradas_pelo_jev": tiradas,
              "reservas": len(reservas),
              "reservas_sem_prova": len(candidatas) - len(reservas)}
    if not achou:
        return None, trilha      # fica o que o Jev deixou, como antes
    novas_na_cesta = {chave(r) for r in refeita.selecionadas}
    for r in ficaram:
        if chave(r) not in novas_na_cesta:
            linha = por_chave[chave(r)]
            repo.reclassificar_referencia(
                str(linha["id"]), "candidate",
                estatistica.MOTIVO_FORA_PELA_COERENCIA)
            linha["status"] = "candidate"
            linha["motivos"] = [*(linha.get("motivos") or []),
                                estatistica.MOTIVO_FORA_PELA_COERENCIA]
    for r in refeita.selecionadas:
        linha = por_chave[chave(r)]
        if str(linha.get("status")) == "candidate":
            repo.reclassificar_referencia(str(linha["id"]), "selected",
                                          MOTIVO_ENTROU_APOS_JEV)
            linha["status"] = "selected"
            linha["motivos"] = [*(linha.get("motivos") or []),
                                MOTIVO_ENTROU_APOS_JEV]
    barreira = estatistica.avaliar_barreira_cv(preservados, refeita.valores)
    return barreira, trilha


def _registrar_busca(ctx, cotacao_id, item_id, resultado: ResultadoPesquisa,
                     filtros: dict, termo: str, inicio: float, *,
                     falhou: bool = False) -> None:
    """Cada busca na trilha — o 'IdLogPesquisa' que reabre a pesquisa."""
    resultado.duracao_s = time.monotonic() - inicio
    repo.registrar_evento(
        cotacao_id, "busca_falhou" if falhou else "busca_concluida",
        ator=ctx.auth_user_id, item_id=item_id,
        descricao=f"{resultado.modo}: {DIAGNOSTICOS[resultado.diagnostico][:120]}",
        payload={"modo": resultado.modo, "termo": termo,
                 "termos_extras": resultado.termos,
                 **({"expansao": resultado.expansao} if resultado.expansao else {}),
                 **({"equivalencias": resultado.equivalencias}
                    if resultado.equivalencias else {}),
                 "filtros": {k: v for k, v in filtros.items()
                             if k in ("janela_dias", "uf", "literal",
                                      "fontes", "data_base",
                                      "janela_efetiva")},
                 "desfechos": resultado.desfechos,
                 "brutas": resultado.brutas, "unicas": resultado.unicas,
                 "elegiveis": resultado.elegiveis, "novas": resultado.novas,
                 "preservadas": resultado.preservadas,
                 "reaproveitadas": resultado.reaproveitadas,
                 "consideradas": resultado.consideradas,
                 "politica": resultado.politica,
                 "nao_gravadas": resultado.nao_gravadas,
                 "rebaixadas": resultado.rebaixadas,
                 **({"barradas_atributo": resultado.barradas_atributo}
                    if resultado.barradas_atributo else {}),
                 **({"retidas_conversao": resultado.retidas_conversao}
                    if resultado.retidas_conversao else {}),
                 **({"embalagem": resultado.embalagem}
                    if resultado.embalagem else {}),
                 **({"coerencia": resultado.coerencia}
                    if resultado.coerencia else {}),
                 **({"saneamento": resultado.saneamento}
                    if resultado.saneamento else {}),
                 **({"barreira_cv": resultado.barreira_cv}
                    if resultado.barreira_cv else {}),
                 **({"motor_selecao": resultado.motor_selecao}
                    if resultado.motor_selecao else {}),
                 **({"inteligencia": resultado.inteligencia}
                    if resultado.inteligencia else {}),
                 "diagnostico": resultado.diagnostico,
                 "desfecho": resultado.desfecho,
                 "motivos_extras": resultado.motivos_extras,
                 "assinatura": resultado.assinatura,
                 "duracao_s": round(resultado.duracao_s, 3),
                 **({"tempos_s": resultado.tempos_s, "coleta_s": resultado.coleta_s}
                    if resultado.tempos_s else {}),
                 **({"fontes_adiadas": resultado.fontes_adiadas}
                    if resultado.fontes_adiadas else {}),
                 "em": datetime.now(timezone.utc).isoformat(
                     timespec="seconds")})


# Consultas ao índice do PNCP em paralelo ao fixar o recorte: cada uma leva
# ~1,4 s em produção (pg_stat_statements, 26/11/2026), e uma cotação com 84
# pendentes já buscados gastava ~2 min só para decidir quem volta.
NOVIDADE_EM_PARALELO = 6


def _novidades_em_paralelo(pares: list[tuple[dict, dict | None]], fontes) -> set[str]:
    """Ids dos itens cujo índice ganhou referência pertinente — as consultas
    correm em paralelo, cada uma no CONTEXTO da requisição (o JWT do usuário
    vive num `contextvar`, que a thread nova não herda sozinha)."""
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    if not pares:
        return set()

    def checar(par):
        item, ultima = par
        return str(item["id"]) if novidade_no_indice(item, ultima, fontes) else None

    with ThreadPoolExecutor(max_workers=min(NOVIDADE_EM_PARALELO, len(pares))) as ex:
        futuros = [ex.submit(contextvars.copy_context().run, checar, par) for par in pares]
        return {f.result() for f in futuros} - {None}


def _preparar_lote(cotacao_id: str, modo: str, item_ids, opcoes: dict, *,
                   recorte_fixo: bool = False):
    """Os itens que a rodada pega (na ordem da planilha) e a cotação. O
    MESMO critério para o passo do lote e para o recorte do job.

    `recorte_fixo`: o recorte JÁ foi decidido na largada do job (`item_ids`
    gravado). O passo só precisa saber se o item ainda pede trabalho — se o
    servidor não o concluiu ou não montou a cesta à mão no meio —, sem
    refazer a pergunta cara de "há dado novo?" para cada pendente. Antes,
    cada passo de UM item consultava o índice do PNCP para todos os
    pendentes já buscados: 2 min por item na cotação de 383 itens
    (produção, 26/11/2026), e o token vencia com 25 itens feitos."""
    from .execucao import (modo_da_ultima_busca, precisa_de_busca,
                           precisa_de_reprocesso, reavaliar_pendencia,
                           ultima_busca_por_item)

    itens = ativos(repo.listar_itens(cotacao_id))
    if item_ids is not None:
        alvo = set(map(str, item_ids))
        itens = [i for i in itens if str(i["id"]) in alvo]
    # A automática olha a trilha: item buscado por último à mão e sem cesta
    # entra no lote (ver `precisa_de_busca`).
    buscas = repo.buscas_da_pesquisa(cotacao_id)
    ultimas = modo_da_ultima_busca(buscas) if modo == "automatico" else {}
    # termos que a IA já sugeriu nesta pesquisa (mesma versão da descrição
    # e da política): o lote não pede de novo
    from . import expansao

    cache = expansao.CacheDeTermos()
    cache.carregar_da_trilha(buscas)
    opcoes.setdefault("cache_de_termos", cache)
    # o orçamento de IA vale para a EXECUÇÃO (o worker passa o mesmo objeto
    # a cada passo); sem ele, um por chamada
    opcoes.setdefault("orcamento_ia", expansao.Orcamento(expansao.ORCAMENTO_IA_POR_LOTE))
    # as fontes uma vez por passo (a flag do índice não é relida por item)
    if opcoes.get("fontes") is None:
        opcoes["fontes"] = _fontes_padrao()
    cotacao = repo.obter_pesquisa(cotacao_id)
    politica = politica_automatica() if modo == "automatico" else None
    por_item = ultima_busca_por_item(buscas) if modo == "automatico" else {}
    # as MESMAS fontes que `pesquisar_item` usará (filtro da pesquisa)
    escolhidas = set(((cotacao or {}).get("filtros") or {}).get("fontes") or ())
    fontes_da_assinatura = [f for f in opcoes["fontes"] if not escolhidas
                            or getattr(getattr(f, "fonte", None), "id", "") in escolhidas]
    if recorte_fixo:
        def ainda_pede(item: dict) -> bool:
            if precisa_de_busca(item, modo, ultimas.get(str(item["id"]))):
                return True
            if modo != "automatico":
                return False
            if precisa_de_reprocesso(item):
                return True
            # preço proposto com regra antiga: segue pedindo até a busca
            # nova gravar a assinatura de hoje (`reavaliar_pendencia`)
            return reavaliar_pendencia(item, por_item.get(str(item["id"])), assinatura_de_dados(
                item, fontes_da_assinatura, politica.versao if politica else ""))

        return _com_ultima_busca([i for i in itens if ainda_pede(i)], por_item), cotacao

    entram: set[str] = set()
    a_conferir: list[tuple[dict, dict | None]] = []
    for item in itens:
        if precisa_de_busca(item, modo, ultimas.get(str(item["id"]))):
            entram.add(str(item["id"]))
            continue
        if modo != "automatico":
            continue
        ultima = por_item.get(str(item["id"]))
        if reavaliar_pendencia(item, ultima, assinatura_de_dados(
                item, fontes_da_assinatura, politica.versao if politica else "")):
            entram.add(str(item["id"]))
        elif precisa_de_reprocesso(item):
            # o índice do PNCP ganhou referência pertinente depois da última
            # busca: o pendente volta, uma vez por atualização (13/11/2026)
            a_conferir.append((item, ultima))
    reabertos = _novidades_em_paralelo(a_conferir, fontes_da_assinatura)
    entram |= reabertos
    _registrar_sonda(cotacao_id, a_conferir, reabertos)
    return _com_ultima_busca([i for i in itens if str(i["id"]) in entram], por_item), cotacao


def _registrar_sonda(cotacao_id: str, conferidos: list[tuple[dict, dict | None]],
                     reabertos: set[str]) -> None:
    """
    A resposta da sonda de novidade vai para a trilha: UM evento
    `busca_registrada` por rodada, com o resumo de cada item conferido
    (novidade, cobertura, motivos, consultas e se reabriu). Sem isto, o
    `não` da sonda não deixava rastro: o item simplesmente não voltava, e só
    o log do banco provava que a consulta existiu (produção, 18/12/2026).

    Um evento por rodada, não por item: leitores da trilha olham as N linhas
    mais recentes (ciência, teto de custo do Jev), e 350 linhas de sonda
    empurrariam para fora o que eles procuram. A chave de idempotência é a
    própria resposta: a mesma resposta, desde a mesma última busca, não se
    repete; resposta nova, sim. Falha de gravação nunca derruba a rodada.
    """
    import hashlib
    import json

    if not conferidos:
        return
    itens, versao = [], ""
    for item, ultima in conferidos:
        registro = item.get("_sonda") or {}
        versao = versao or str(registro.get("versao") or "")
        grupos = registro.get("grupos") or []
        itens.append({
            "item_id": str(item["id"]),
            "desde": str((ultima or {}).get("criado_em") or ""),
            "novidade": registro.get("novidade"),
            "completo": bool(registro.get("completo")),
            "motivos": [str(m) for m in (registro.get("motivos") or [])][:5],
            "chamadas": sum(int(g.get("chamadas") or 0) for g in grupos),
            "vistas": sum(int(g.get("vistas") or 0) for g in grupos),
            "reabre": str(item["id"]) in reabertos,
        })
    itens.sort(key=lambda i: i["item_id"])
    assinatura = hashlib.sha256(json.dumps(
        [(i["item_id"], i["desde"], i["novidade"], i["reabre"]) for i in itens],
        sort_keys=True).encode("utf-8")).hexdigest()[:24]
    reabriu = sum(1 for i in itens if i["reabre"])
    try:
        repo.registrar_evento(
            cotacao_id, "busca_registrada", automatico=True,
            descricao=(f"sonda de novidade do índice do PNCP: {len(itens)} "
                       f"item(ns) conferido(s), {reabriu} reaberto(s)"),
            payload={"sonda": {"versao": versao, "itens": itens}},
            idempotency_key=f"sonda:{cotacao_id}:{assinatura}")
    except Exception:  # noqa: BLE001 — a trilha descreve a rodada; não a derruba
        pass


def _com_ultima_busca(itens: list[dict], por_item: dict) -> list[dict]:
    """Cada item leva o instante da sua última busca (só para o lote saber
    desde quando somar o que entrou no índice; não é gravado)."""
    for item in itens:
        item["_ultima_busca_em"] = (por_item.get(str(item["id"])) or {}).get("criado_em")
    return itens


def recorte_do_lote(cotacao_id: str, *, modo: str, item_ids=None,
                    excluir=None, **opcoes) -> list[str]:
    """Os ids que uma rodada processaria agora — o worker fixa este
    recorte no job na largada (reentrega não muda a rodada).

    `excluir`: itens que NÃO entram na conta (os que o lote já fez). Na
    rodada do fim do lote, sem isso, cada pendente recém-pesquisado voltava
    a consultar o índice do PNCP: ~18 min só para descobrir que não havia
    item novo (produção, 29/11/2026, 350 pendentes)."""
    if excluir:
        fora = set(map(str, excluir))
        todos = ativos(repo.listar_itens(cotacao_id))
        item_ids = [str(i["id"]) for i in todos if str(i["id"]) not in fora
                    and (item_ids is None or str(i["id"]) in set(map(str, item_ids)))]
        if not item_ids:
            return []
    fila, _ = _preparar_lote(cotacao_id, modo, item_ids, opcoes)
    return [str(i["id"]) for i in fila]


def _itens_em_paralelo(funcao, itens: list[dict], paralelo: int) -> list:
    """Itens do passo em paralelo (28/11/2026): cada item é quase só espera
    de rede (fontes externas, índice do PNCP, Jev), e um lote de 383 itens
    em série levava horas. Cada thread roda no CONTEXTO de quem chamou (o
    JWT mora num contextvar; o worker troca o token desse mesmo estado ao
    renovar a sessão do lote). Ordem dos resultados = ordem da planilha."""
    if paralelo <= 1 or len(itens) <= 1:
        return [funcao(i) for i in itens]
    import contextvars
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=min(paralelo, len(itens))) as ex:
        futuros = [ex.submit(contextvars.copy_context().run, funcao, i) for i in itens]
        return [f.result() for f in futuros]


def pesquisar_em_lote(ctx: Contexto, cotacao_id: str, *, modo: str,
                      item_ids: list[str] | None = None, tamanho: int = 1,
                      ja_tentados: set[str] | None = None, paralelo: int = 1,
                      **opcoes) -> tuple[list[ResultadoPesquisa], int]:
    """
    Um passo da pesquisa em lote, REENTRANTE: processa até `tamanho`
    itens que ainda precisam de busca e devolve (resultados, restantes).
    O checkpoint é o estado de cada item no banco — fechar a aba não perde
    nada; 1 e 210 itens usam o mesmo contrato (pacote, 04 §Operação).

    Na automática, o item PENDENTE volta sozinho quando há dado novo
    aplicável (`execucao.reavaliar_pendencia`): falha transitória, ou outra
    assinatura de dados — o item mudou, entrou fonte, mudou a política.
    Item concluído (aceito pelo servidor) nunca entra, e a decisão de pessoa
    sobre referência é preservada por `pesquisar_item`.

    A falha de UM item não fica só no retorno: vai para a trilha
    (`busca_falhou`, desfecho `falha_tecnica`), com o motivo.
    """
    ja_tentados = ja_tentados if ja_tentados is not None else set()
    # com `item_ids`, o recorte é o que o worker fixou na largada
    candidatos, cotacao = _preparar_lote(cotacao_id, modo, item_ids, opcoes,
                                         recorte_fixo=item_ids is not None)
    fila = [i for i in candidatos if str(i["id"]) not in ja_tentados]
    escolhidos = fila[:max(1, tamanho)]
    for item in escolhidos:
        ja_tentados.add(str(item["id"]))

    from .pncp_indice import NOVOS_DESDE

    # a flag é lida uma vez por passo; só a automática soma o que entrou
    novos = modo == "automatico" and repo.busca_dos_novos_ligada()

    def um_item(item: dict) -> ResultadoPesquisa:
        desde = novos_desde({"criado_em": item.get("_ultima_busca_em")}) if novos else None
        marca = NOVOS_DESDE.set(desde)
        try:
            # estado da cotação sincronizado UMA vez por passo, não por item
            return pesquisar_item(ctx, cotacao_id, str(item["id"]),
                                  modo=modo, sincronizar=False,
                                  cotacao=cotacao, **opcoes)
        except CotacaoImutavel:
            # arquivada ou aplicada no meio do lote: o lote PARA, e nada vai
            # para a trilha da cotação que já não aceita escrita (FL06)
            raise
        except (ErroCotacao, db.ErroBanco, estados.TransicaoInvalida) as exc:
            falha = ResultadoPesquisa(
                item_id=str(item["id"]), modo=modo,
                diagnostico="fonte_indisponivel",
                ocorrencias=[f"item não processado: {exc}"])
            try:
                repo.registrar_evento(
                    cotacao_id, "busca_falhou", ator=ctx.auth_user_id,
                    item_id=str(item["id"]),
                    descricao=f"{modo}: item não processado no lote",
                    payload={"modo": modo, "diagnostico": falha.diagnostico,
                             "desfecho": "falha_tecnica",
                             "erro": f"{type(exc).__name__}: {exc}"[:300],
                             "em": datetime.now(timezone.utc).isoformat(
                                 timespec="seconds")})
            except Exception:  # noqa: BLE001 — o retorno ainda leva a falha
                pass
            return falha
        finally:
            NOVOS_DESDE.reset(marca)

    resultados = _itens_em_paralelo(um_item, escolhidos, paralelo)
    if resultados:
        sincronizar_estado(cotacao_id)
    restantes = len([i for i in fila if str(i["id"]) not in ja_tentados])
    return resultados, restantes


# ---------------------------------------------------------------------------
# Cesta: incluir/excluir com controle de versão; concluir item
# ---------------------------------------------------------------------------
# Texto AUTOMÁTICO da retirada sem justificativa: diz o que aconteceu e
# quem fez — não inventa fundamento estatístico para o ato do usuário.
MOTIVO_RETIRADA_AUTOMATICO = "retirada da cesta pelo usuário"
MOTIVO_INCLUSAO_AUTOMATICO = "incluída na cesta pelo usuário"


def alterar_status_referencia(ctx: Contexto, cotacao_id: str, item_id: str,
                              referencia_id: str, *, incluir: bool,
                              motivo: str | None = None,
                              revisao_esperada: int | None = None,
                              lidos: tuple[dict, dict, list[dict]] | None = None
                              ) -> estatistica.Estimativa:
    """
    Põe ou tira UMA referência da cesta e refaz o preço.

    Tirar não exige justificativa (pacote Jev, RF-02): o motivo é opcional
    e a trilha é automática — ator, hora, referência, status anterior e
    posterior, revisão do item, `user_reason` (nulo quando não houve
    texto). Pôr continua exigindo motivo: inclusão muda o preço com base
    no juízo de quem incluiu, e esse juízo vai para a memória de cálculo.
    Reincluir uma referência que a triagem desconsiderou a põe na cesta
    SINALIZADA (`warning`), para que o alerta acompanhe o preço.

    Precondição de versão ANTES de mexer (outra aba mudou o item? recusa
    sem gravar). Se o conflito aparecer na escrita final, a mudança da
    referência é DESFEITA (compensação registrada no motivo) e o
    conflito sobe — nada fica meio gravado.

    `lidos` = (cotação, item, referências) que a tela ACABOU de ler na
    mesma execução do clique (Revisão 02, 07_PERFORMANCE): poupa três
    leituras por clique. Não abre brecha de versão: a escrita final do item
    continua condicionada à revisão esperada.
    """
    if lidos is not None:
        cotacao, item, linhas_lidas = lidos
        _exigir_editavel(cotacao)
    else:
        cotacao = _exigir_editavel(repo.obter_pesquisa(cotacao_id))
        item, linhas_lidas = None, None
    # Inclusão comum SEM justificativa (13/11/2026), como a retirada: a
    # trilha automática registra quem, quando, qual referência e a ação. A
    # compatibilidade do objeto continua barrando (`_impedimento_de_inclusao`)
    # e as exceções formais continuam com justificativa (conclusão com
    # pendência de análise crítica, exceção de mínimo).
    texto = str(motivo or "").strip()
    if item is None:
        item = repo.obter_item(item_id)
    if not item or str(item.get("pesquisa_id")) != str(cotacao_id):
        raise ErroCotacao("item não encontrado nesta cotação")
    if revisao_esperada is not None and \
            int(item.get("revisao") or 1) != int(revisao_esperada):
        raise repo.ConflitoDeVersao(
            "Este item foi alterado em outra aba ou por outra pessoa depois "
            "que você o abriu. Nada foi gravado: recarregue e refaça.")
    linhas = linhas_lidas if linhas_lidas is not None \
        else repo.listar_referencias(item_id)
    alvo = next((r for r in linhas if str(r["id"]) == str(referencia_id)), None)
    if alvo is None:
        raise ErroCotacao("referência não pertence a este item")
    if incluir:
        problema = _impedimento_de_inclusao(alvo, item)
        if problema:
            raise ErroCotacao(problema)
    anterior = str(alvo.get("status"))
    if not incluir and anterior == "rejected":
        # já retirada: repetir o clique não reescreve nem duplica a trilha
        return cesta.recalcular(
            linhas, perfil=obter_perfil(cotacao.get("perfil_normativo")),
            regras=str(cotacao.get("versao_regras") or
                       estatistica.REGRAS_LEGADAS),
            mantidas=cesta.decisoes_do_item(item).get("mantidas") or None)
    if incluir:
        reincluida = saneamento.desconsiderada_pelo_jev(alvo) or \
            saneamento.em_revisao_pela_triagem(alvo)
        novo = "warning" if reincluida else "selected"
    else:
        reincluida = False
        novo = "rejected"
    registro = texto or (MOTIVO_INCLUSAO_AUTOMATICO if incluir
                         else MOTIVO_RETIRADA_AUTOMATICO)
    return _mudar_e_recalcular(
        ctx, cotacao, item, linhas, alvo, novo, registro,
        tipo="referencia_incluida" if incluir else "referencia_excluida",
        operacao=("reinstated" if reincluida else "manual_included")
        if incluir else "manual_removed",
        user_reason=texto or None, revisao_esperada=revisao_esperada)


def _destino_do_item(item: dict, estimativa) -> str:
    """O estado em que `atualizar_estimativa` deixa o item (sem reler)."""
    destino = (EstadoItem.EM_REVISAO if estimativa.concluida
               else EstadoItem.INCOMPLETO)
    return destino.value


def _mudar_e_recalcular(ctx: Contexto, cotacao: dict, item: dict,
                        linhas: list[dict], alvo: dict, novo: str,
                        registro: str, *, tipo: str, operacao: str,
                        user_reason: str | None,
                        revisao_esperada: int | None,
                        decisoes: dict | None = None,
                        extra: dict | None = None) -> estatistica.Estimativa:
    """
    UMA mudança de status na cesta, com o menor caminho até o banco
    (Revisão 02, 07_PERFORMANCE "mutação granular"):

    * a linha alterada é a que já foi lida — sem reler os motivos nem a
      lista de referências do item para recalcular;
    * só o item afetado é recalculado; nenhuma fonte externa, nenhum Jev;
    * a cotação só é sincronizada quando o ESTADO do item muda (concluir,
      ficar incompleto) — retirar um preço de item em revisão não mexe
      no estado da cotação.

    Conflito de versão na escrita final DESFAZ a mudança da referência
    (compensação registrada) e sobe: nada fica meio gravado.
    """
    anterior = str(alvo.get("status"))
    referencia_id = str(alvo["id"])
    motivos = list(alvo.get("motivos") or [])
    repo.reclassificar_referencia(referencia_id, novo, registro,
                                  motivos_atuais=motivos)
    if registro and registro not in motivos:
        motivos.append(registro)
    atualizadas = [({**linha, "status": novo, "motivos": motivos}
                    if str(linha.get("id")) == referencia_id else linha)
                   for linha in linhas]
    item_para_calculo = item
    if decisoes is not None:
        gravado = dict(item.get("estatisticas") or {})
        gravado["decisoes"] = decisoes
        item_para_calculo = {**item, "estatisticas": gravado}
    try:
        estimativa = cesta.recalcular_e_gravar(
            cotacao, item_para_calculo, repo,
            perfil=obter_perfil(cotacao.get("perfil_normativo")),
            linhas=atualizadas, revisao_esperada=revisao_esperada)
    except repo.ConflitoDeVersao:
        repo.reclassificar_referencia(
            referencia_id, anterior,
            "desfeito: conflito de versão com outra aba")
        raise
    repo.registrar_evento(
        str(cotacao["id"]), tipo, ator=ctx.auth_user_id,
        item_id=str(item["id"]), descricao=registro,
        payload={"referencia": referencia_id, "de": anterior, "para": novo,
                 "operacao": operacao, "origem": "user",
                 "user_reason": user_reason,
                 "revisao_anterior": item.get("revisao"),
                 "preco_recalculado": None if estimativa.valor_unitario is None
                 else format(estimativa.valor_unitario, "f"),
                 "metodo": estimativa.metodo,
                 "status_da_cesta": estimativa.status, **(extra or {})})
    if _destino_do_item(item, estimativa) != str(item.get("estado") or ""):
        sincronizar_estado(str(cotacao["id"]))
    return estimativa


MOTIVO_DESFAZER = "retirada desfeita pelo usuário"
MOTIVO_MANTIDA = "mantida na cesta pelo usuário depois do alerta de preço atípico"


def desfazer_retirada(ctx: Contexto, cotacao_id: str, item_id: str,
                      referencia_id: str, *,
                      revisao_esperada: int | None = None
                      ) -> estatistica.Estimativa:
    """
    "Desfazer" da retirada sem justificativa (03_CESTA: "Preço removido
    da cesta. Estimativa atualizada." + Desfazer).

    Só desfaz a retirada que a PRÓPRIA pessoa acabou de fazer: o último
    ato sobre a referência tem de ser `manual_removed` deste ator. A
    referência volta ao status de antes (`de` da trilha) — por isso não
    pede motivo: não é inclusão nova, é o ato anterior anulado, e a trilha
    registra os dois.
    """
    cotacao = _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    item = repo.obter_item(item_id)
    if not item or str(item.get("pesquisa_id")) != str(cotacao_id):
        raise ErroCotacao("item não encontrado nesta cotação")
    sobre_ela = [(str(e.get("criado_em") or ""), posicao, e)
                 for posicao, e in enumerate(
                     repo.listar_eventos(cotacao_id, limite=200))
                 if str((e.get("payload") or {}).get("referencia"))
                 == str(referencia_id)
                 and e.get("tipo") in ("referencia_excluida",
                                       "referencia_incluida")]
    # o mais recente pelo relógio do banco, sem depender da ordem da lista
    ultimo = max(sobre_ela, key=lambda t: (t[0], t[1]))[2] if sobre_ela \
        else None
    payload = (ultimo or {}).get("payload") or {}
    if not ultimo or ultimo.get("tipo") != "referencia_excluida" or \
            payload.get("operacao") != "manual_removed" or \
            str(ultimo.get("ator") or "") != str(ctx.auth_user_id):
        raise ErroCotacao("só dá para desfazer a sua última retirada desta "
                          "referência")
    linhas = repo.listar_referencias(item_id)
    alvo = next((r for r in linhas if str(r["id"]) == str(referencia_id)), None)
    if alvo is None or str(alvo.get("status")) != "rejected":
        raise ErroCotacao("a referência não está mais fora da cesta")
    volta = str(payload.get("de") or "selected")
    if volta not in cesta.NA_CESTA:
        volta = "selected"
    return _mudar_e_recalcular(
        ctx, cotacao, item, linhas, alvo, volta, MOTIVO_DESFAZER,
        tipo="referencia_incluida", operacao="undo_manual_removal",
        user_reason=None, revisao_esperada=revisao_esperada)


def manter_referencia(ctx: Contexto, cotacao_id: str, item_id: str,
                      referencia_id: str, *,
                      revisao_esperada: int | None = None
                      ) -> estatistica.Estimativa:
    """
    "Manter preço" no alerta de preço atípico (04_UX): a decisão sem texto
    de que o preço fica na cesta. Registrada (quem, quando, qual valor) e
    reaplicada a cada recálculo: o atípico mantido deixa de ser pendência
    de conclusão, continua SINALIZADO (o alerta acompanha o preço até a
    emissão) e a memória de cálculo diz que foi mantido por decisão.
    """
    cotacao = _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    item = repo.obter_item(item_id)
    if not item or str(item.get("pesquisa_id")) != str(cotacao_id):
        raise ErroCotacao("item não encontrado nesta cotação")
    if revisao_esperada is not None and \
            int(item.get("revisao") or 1) != int(revisao_esperada):
        raise repo.ConflitoDeVersao(
            "Este item foi alterado em outra aba ou por outra pessoa depois "
            "que você o abriu. Nada foi gravado: recarregue e refaça.")
    linhas = repo.listar_referencias(item_id)
    alvo = next((r for r in linhas if str(r["id"]) == str(referencia_id)), None)
    if alvo is None:
        raise ErroCotacao("referência não pertence a este item")
    if str(alvo.get("status")) not in cesta.NA_CESTA:
        raise ErroCotacao("só um preço que está na cesta pode ser mantido")
    decisoes = cesta.decisoes_do_item(item)
    mantidas = dict(decisoes.get("mantidas") or {})
    chave = estatistica.chave_da_referencia(alvo)
    mantidas[chave] = {"registrado_por": ctx.auth_user_id,
                       "registrado_em": cesta._agora(),  # noqa: SLF001
                       "valor": str(alvo.get("valor_unitario_normalizado")
                                    or "")}
    decisoes["mantidas"] = mantidas
    return _mudar_e_recalcular(
        ctx, cotacao, item, linhas, alvo, "warning", MOTIVO_MANTIDA,
        tipo="referencia_incluida", operacao="kept_after_alert",
        user_reason=None, revisao_esperada=revisao_esperada,
        decisoes=decisoes, extra={"chave": chave})


def _impedimento_de_inclusao(linha: dict, item: dict | None = None) -> str:
    """O servidor decide se a chave pode compor cesta — não o botão.

    A compatibilidade de OBJETO é a mesma regra do automático
    (`equivalencia.conflito_de_objeto`): o que o automático tira da série
    por ser outro objeto (locação mensal, analisador de hematologia na
    compra de analisador bioquímico), o "Pôr na cesta" também recusa."""
    if item is not None:
        from . import equivalencia

        conflito = equivalencia.conflito_de_objeto(
            item.get("descricao"), linha.get("descricao_original"),
            unidade_item=str(item.get("unidade") or ""),
            unidade_fonte=str(linha.get("unidade_original") or ""))
        if conflito:
            return (f"esta referência é de outro objeto ({conflito}) e não "
                    "pode compor a cesta deste item")
        # pacote 2.0: o VETO técnico (requisito, polaridade, conteúdo) vale
        # igual no automático e no manual; "similar" segue para decisão
        # humana, que é justamente o que o clique registra
        classe = equivalencia.classificar(
            str(item.get("descricao") or ""), str(linha.get("descricao_original") or ""),
            unidade_item=str(item.get("unidade") or ""),
            unidade_fonte=str(linha.get("unidade_original") or ""))
        if classe is not None and classe.classe == equivalencia.INCOMPATIVEL:
            return ("esta referência contradiz o pedido ("
                    + "; ".join(classe.divergem[:2]) + ") e não pode compor a cesta")
    if cesta._decimal(linha.get("valor_unitario_normalizado")) is None:
        return ("esta referência não tem preço na unidade do item (unidade "
                "não comprovada) e não pode compor a cesta")
    if not cesta._compoe_cesta(cesta.referencia_da_linha(linha)):
        return ("o valor desta referência não é preço praticado (ex.: "
                "estimativa de outro órgão) e não pode compor a cesta")
    return ""


def concluir_item(ctx: Contexto, cotacao_id: str, item_id: str, *,
                  justificativa: str = "",
                  revisao_esperada: int | None = None) -> dict:
    """REVISÃO → COMPLETO: o ato humano, com as mesmas exigências da cesta."""
    _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    item = repo.obter_item(item_id)
    if not item or str(item.get("pesquisa_id")) != str(cotacao_id):
        raise ErroCotacao("item não encontrado nesta cotação")
    if str(item.get("estado")) != EstadoItem.EM_REVISAO.value:
        raise ErroCotacao("só item em revisão pode ser concluído — item com "
                          "menos preços que o mínimo precisa de mais "
                          "referências ou da exceção formal")
    erro = cesta.validar_conclusao(item, justificativa)
    if erro:
        raise ErroCotacao(erro)
    linha = repo.confirmar_item(item_id, justificativa=justificativa,
                                revisao_esperada=revisao_esperada)
    repo.registrar_evento(cotacao_id, "item_concluido", ator=ctx.auth_user_id,
                          item_id=item_id, descricao=justificativa.strip())
    sincronizar_estado(cotacao_id)
    return linha


def reabrir_item(ctx: Contexto, cotacao_id: str, item_id: str,
                 motivo: str) -> dict:
    """COMPLETO → REVISÃO, com motivo (o revisor mudou de ideia)."""
    _exigir_editavel(repo.obter_pesquisa(cotacao_id))
    if len(str(motivo or "").strip()) < 5:
        raise ErroCotacao("diga por que o item volta para revisão")
    linha = repo.mover_item(item_id, EstadoItem.EM_REVISAO,
                            EstadoItem.COMPLETO)
    repo.registrar_evento(cotacao_id, "item_editado", ator=ctx.auth_user_id,
                          item_id=item_id, descricao=f"reaberto: {motivo}")
    sincronizar_estado(cotacao_id)
    return linha


# ---------------------------------------------------------------------------
# Alertas da cesta (04_UX): o card "Confira este preço"
# ---------------------------------------------------------------------------
def alertas_do_item(item: dict, referencias: list[dict]) -> list[dict]:
    """
    Os preços DA CESTA que merecem conferência, com tudo que o card
    precisa: a mesma régua da emissão (`saneamento.alertas_da_cesta`) mais
    o que o cálculo sinalizou (anomalias gravadas) e as já sinalizadas.
    """
    dentro = cesta.consideradas(referencias)
    if not dentro:
        return []
    alvo: set[str] = {str(a.referencia_id) for a in
                      saneamento.alertas_da_cesta(
                          [item], {str(item["id"]): referencias})}
    anomalias = {(str(a.get("fonte_id")), str(a.get("id_externo")))
                 for a in (item.get("estatisticas") or {}).get("anomalias")
                 or []}
    for linha in dentro:
        if str(linha.get("status")) == "warning" or \
                (str(linha.get("fonte_id")), str(linha.get("id_externo"))) \
                in anomalias:
            alvo.add(str(linha["id"]))
    mantidas = cesta.decisoes_do_item(item).get("mantidas") or {}
    saida = []
    for linha in dentro:
        if str(linha["id"]) not in alvo:
            continue
        outros = [Decimal(str(o["valor_unitario_normalizado"])) for o in dentro
                  if o is not linha and o.get("valor_unitario_normalizado")
                  not in (None, "")]
        saida.append({"linha": linha, "outros": outros,
                      "mantida": mantidas.get(estatistica.chave_da_referencia(
                          linha))})
    return saida
